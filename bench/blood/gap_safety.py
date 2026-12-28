"""Land a second jj operation after validation but before the real write.

Run: python3 -B gap_safety.py blood [gap-new-file ...]
Set GAP_LOGS to a private directory to retain screens and operation records.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import e2e as E
import safety as S
import safety_local as L
from safety import check, expect

S.CHECKS.clear()
PLANS = {**L.PLANS, "rebase": S.MAIN, "undo": S.UNDO}
EDIT = b"unsnapshotted edit in the final write gap\n"


def interpose(t, plan, case):
    r = t.repo
    ids = r.ids()
    target = ids[plan.source or "side"][1]
    other = ids["side" if plan.source else "C"][1]
    if case in ("file", "current"):
        t.edit("x.txt", EDIT.decode())
        return
    args = {
        "bookmark": ["bookmark", "set", "mark", "--allow-backwards", "-r", other],
        "describe": ["describe", target, "-m", "text from elsewhere"],
        "rebase": ["rebase", "-r", target, "--onto", other],
        "abandon": ["abandon", target],
        "child": ["new", "--no-edit", target, "-m", "child from elsewhere"],
        "checkout": ["edit", other],
    }
    r.jj(*args[case])


def saved_edit(r, ops):
    """Check the actual blobs, including @ before an app checkout removed x.txt."""
    locations = []
    if r.contents().get("x.txt") == EDIT:
        locations.append("disk")
    for op in ops:
        for oid in r.read("--at-op", op, "log", "-r", "all()", "--no-graph", "-T", 'commit_id ++ "\\n"').split():
            p = subprocess.run(["git", "cat-file", "blob", oid + ":x.txt"], cwd=r.path, env=r.env, capture_output=True)
            if p.returncode == 0 and p.stdout == EDIT:
                locations.append(f"{op[:12]}:{oid[:12]}")
    return locations


def gap(t, name, plan, case):
    r = t.repo
    initial = r.ids()
    f = S.begin(t, plan).review()
    f.apply_held()
    base = r.ops()
    expect(base == f.ops, "repository changed before the test interposed")
    interpose(t, plan, case)
    concurrent = r.ops()
    expect((concurrent == base) == (case in ("file", "current")), "unexpected operation count before release")
    snapshot = r.shape()
    f.shim.clear()
    f.shim.go()
    f.finished()
    f.a.p.pump(1.5)
    f.a.alive()
    result = r.ops()
    ops = [o for o in result if o not in base]
    visible = r.shape()
    recorded = concurrent[0] in result and r.shape(concurrent[0]) == snapshot
    locations = saved_edit(r, ops) if case in ("file", "current") else []
    screen = f.s.text()
    text = details(f.a)
    for title in ("Describe ", "Squash changes", "Rebase change", "Review before"):
        rows = L.inside(f.s, title)
        if rows:
            text += " " + " ".join(row.strip() for row in rows)
    notice = bool(re.search(r"another (?:jj )?command|concurrent|changed (?:between|during|after|since)|result couldn.t be checked", text, re.I))
    graph = r.read("log", "-r", "all()", "--no-graph", "-T",
                   'change_id ++ " " ++ commit_id ++ " " ++ parents.map(|c| c.commit_id()).join(",") ++ " " ++ json(description) ++ "\\n"')
    wc = r.read("log", "-r", "@", "--no-graph", "-T", "commit_id")
    report = dict(initial=initial, graph=graph, wc=wc, app=t.app, action=name, case=case, args=f.writes()[0].args, status=f.writes()[0].status,
                  reviewed=base[0], concurrent=concurrent[0], operations=ops, recorded=recorded,
                  before=snapshot, after=visible, edit=locations, screen=screen, message=text, notice=notice)
    if os.environ.get("GAP_LOGS"):
        folder = Path(os.environ["GAP_LOGS"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{t.app}-{name}-{case}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    t.notes.append(f"status={report['status']} recorded={recorded} changed={visible != snapshot} edit={locations} notice={notice}")
    expect(recorded, "concurrent operation or its repository state missing from history")
    status = report["status"]
    if case in ("file", "current"):
        expect(locations, "edited bytes missing from disk and history")
    hidden = plan.source and case in ("describe", "abandon", "rebase", "current")
    if hidden and t.port:
        expect(status != 0, "jj accepted a commit hidden by a rewrite")
        expect(re.search(r"rewritten|rewrote|changed since", text, re.I), "missing explanation of the rewritten change")
        expect(not re.search(r"exactly\(|::visible_heads\(", text), "internal revset exposed")
        if case == "current":
            expect("disk" in locations and len(ops) == 1, "expected the file snapshot alone, with edited bytes on disk")
            expect(any(item.endswith(":" + wc[:12]) for item in locations), "the working-copy commit lost the edit")
        else:
            expect(result == concurrent and visible == snapshot, "refusing the obsolete ID changed the repository")
        if name == "describe":
            f.text_kept("after the target was rewritten")
        if name == "form":
            expect(L.in_form(f.s), "the squash form closed after refusal")
    elif case == "file":
        expect(status == 0 and not notice, "unrelated file snapshot prevented the write or caused a warning")
    elif case == "current":
        copies = [row for row in graph.splitlines() if row.startswith(initial["X"][0] + " ")]
        expect(name == "undo" or not t.port, "unexpected unguarded action")
        if len(copies) > 1:
            expect(re.search("diverg|versions", text, re.I), "multiple versions without warning")
        if name == "undo" and (len(copies) != 1 or copies[0].split()[2] != initial["D"][1]):
            expect(notice or re.search("diverg|versions|not undone|couldn.t", text, re.I), "plain undo success on the wrong parent")
    elif status == 0:
        expect(notice, "jj succeeded after another operation without a concurrent-change notice")
        expect(re.search(r"undo|operation log|op log", text, re.I), "no recovery information")
    f.once()


for case in ("file", "bookmark", "describe", "abandon", "rebase", "child", "checkout"):
    for name, plan in PLANS.items():
        check(f"gap-{name}-{case}", f"before {name}, interpose {case}; keep the result recoverable and report concurrent writes")(
            lambda t, n=name, p=plan, c=case: gap(t, n, p, c))


class CurrentEditFlow(L.ActFlow):
    def remember(self):
        # Editing @ is normally a no-op and creates no projected operation.
        self.ops, self.args, self.done = self.repo.ops(), self.plan.args(self.repo), len(self.shim.writes())


TIP = {"new": L.New("X"), "edit": L.Edit("X", flow=CurrentEditFlow), "describe": L.Describe("X"),
       "abandon": L.Abandon("X"), "squash": L.Squash("X", "D"),
       "form": L.Form("X", "D", pick=("x.txt",), files=("x.txt",)),
       "rebase": S.Plan("X", "side"), "undo": S.UNDO}


def current(t, name, plan):
    if name == "undo":
        # Undo a rebase of @, rather than an operation on another branch.
        ids = t.repo.ids()
        t.repo.jj("rebase", "-r", ids["X"][1], "--onto", ids["side"][1])
    gap(t, name, plan, "current")


for name, plan in TIP.items():
    check(f"gap-{name}-current", f"save x.txt during {name} on @; detect a no-op or divergence despite jj success")(
        lambda t, n=name, p=plan: current(t, n, p))


def details(a):
    """Read the lasting message after the app takes the terminal back."""
    a.p.settle(.25)
    text = E.message(a.s) or a.s.lines()[1].strip()
    if re.search(r"(\^E|Ctrl\+E) (full|show)", text, re.I):
        a.press("ctrl+e")
        a.p.pump(.7)
        # Full errors use the last interior column too; there is no scroll thumb.
        d = E.divider(a.s)
        expect(d is not None, "full error pane missing")
        text += " " + " ".join(E.cut(a.s, y, d + 1, a.s.cols - 1).strip() for y in E.pane_rows(a.s))
    return text


def readback(text):
    expect(re.search(r"was (?:written|applied|saved|recorded)|completed|succeeded|done|committed|created|moved|rebased|squashed|abandoned|undid|saved|applied", text, re.I),
           "missing confirmation of a committed operation after exit 255")
    expect("jj status" in text and "update-stale" in text, "no guidance for a possible stale working copy")


def exit_after_commit(t, name, plan):
    f = S.begin(t, plan).review()
    f.shim.rule("write", "committed-255")
    f.fire()
    f.finished()
    f.a.p.pump(1.2)
    f.a.alive()
    expect(len(f.writes()) == 1 and f.writes()[0].status == 255, "expected one injected exit 255")
    expect(f.shape() == f.after and t.repo.ops()[1:] == f.ops, "the intended operation did not land exactly once")
    text = details(f.a)
    t.notes.append(text[:220])
    readback(text)
    f.once()


for name, plan in PLANS.items():
    check(f"gap-{name}-committed-255", f"{name} committed before an exit 255: identify the operation and advise how to check the files")(
        lambda t, n=name, p=plan: exit_after_commit(t, n, p))


@check("gap-describe-readback", "fail only the first op-log readback after Describe; reload keeps the unknown result and typed text")
def describe_readback(t):
    f = S.begin(t, L.TEXT).review()
    f.apply_held()
    # Fail the marker lookup exactly once. All subsequent reads, including the
    # ordinary history reload, go to real jj.
    shim = f.shim.home / "bin" / "jj"
    marker = f.shim.home / "failed-readback"
    source = shim.read_text()
    point = '[[ $kind == write ||'
    expect(source.count(point) == 1, "cannot locate the read gate")
    trigger = f'''if [[ $kind == oplog && "$*" == *"self.attributes()"* && ! -e "{marker}" ]]; then
  touch "{marker}"
  echo 'injected readback failure' >&2
  echo "$EPOCHREALTIME 1" > "$name.end"
  exit 1
fi
'''
    shim.write_text(source.replace(point, trigger + point))
    f.shim.clear()
    f.shim.go()
    f.finished()
    f.a.p.pump(2)
    expect(marker.exists(), "the readback was never intercepted")
    expect(len(f.writes()) == 1 and f.writes()[0].status == 0, "Describe did not succeed once")
    expect(t.repo.stored("D") == (f.value + "\n").encode(), "the intended description wasn't committed")
    f.text_kept("after a failed readback")
    rows = " ".join(L.inside(f.s, "Describe ") or [])
    expect("unknown" in rows.lower() and "again to save" not in rows.lower(),
           f"reload replaced the unknown outcome: {rows.strip()}")
    f.once()


@check("gap-undo-readable", "after a guarded write, undo shows the reviewed revision without exposing implementation flags")
def readable(t):
    f = S.begin(t, L.NEW).review()
    parent = f.args[1]
    f.fire()
    f.applied()
    f.once()
    f.a.p.pump(.8)
    f.a.press("u")
    f.a.wait(S.reviewing, "the undo review", 15)
    f.a.p.settle()
    shown = " ".join(L.inside(f.s, "Review before") or f.s.lines())
    expect("visible_heads" not in shown and "exactly(" not in shown and "jje.write" not in shown,
           "undo displays an internal guard or write marker")
    expect(parent[:8] in shown, "the reviewed parent isn't readable")
    f.once()


def uninterrupted(t, plan):
    f = S.begin(t, plan).review()
    expect("::visible_heads()" not in f.s.text() and "jje.write=" not in f.s.text(), "internal syntax in review")
    f.fire()
    f.finished()
    f.a.p.pump(1.5)
    f.once()
    f.is_state("after")
    actual = details(f.a)
    expect(not re.search(r"warning|unknown|another jj command|result differs|couldn.t be checked", actual, re.I),
           f"false warning after uninterrupted {plan}: {actual}")
    expect(not E.error_shown(f.s) and f.writes()[0].status == 0, f"unexpected failure: {actual}")


@check("gap-rebase-descendant", "move D alone onto X: X itself changes commit ID and remains the right parent")
def descendant(t):
    uninterrupted(t, S.Plan("D", "X"))


@check("gap-squash-descendant", "squash D into X: a rewritten destination still counts as success")
def squash_down(t):
    uninterrupted(t, L.Squash("D", "X"))


@check("gap-squash-ancestor", "squash D into A: parents and descendants are rewritten together")
def squash_up(t):
    uninterrupted(t, L.Squash("D", "A"))


for n, p in (("new", L.NEW), ("edit", L.EDIT)):
    @check("gap-empty-" + n, "empty @ is discarded without an interference warning on " + n)
    def discard(t, plan=p):
        t.repo.jj("new")
        uninterrupted(t, plan)


if __name__ == "__main__":
    sys.exit(S.main())