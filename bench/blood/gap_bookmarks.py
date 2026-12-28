"""Inject a local bookmark move just before jj starts a reviewed command.

Only the generated bare repositories from remote_safety are used. For each
local step compare both operation histories, the on-screen advice, the two
remotes and all recorded transport calls.
"""
import re
import sys

import e2e as E
import input_remote as I
import input_safety as keys
import remote_safety as R
import safety as S
from safety import check, expect

S.CHECKS.clear()


def pin(args):
    for i, arg in enumerate(args):
        if arg in ("--at-op", "--at-operation"):
            return args[i+1]
        if arg.startswith(("--at-op=", "--at-operation=")):
            return arg.split("=", 1)[1]
    return None


def targets(repo, op, name):
    template = 'if(!remote, name ++ " " ++ added_targets.filter(|c| c).map(|c| c.commit_id()).join(",") ++ "\\n")'
    lines = repo.read("--at-op", op, "bookmark", "list", "-T", template).splitlines()
    return {v for row in lines if row.startswith(name + " ") for v in row.split(" ", 1)[1].split(",") if v}


def race(t, action):
    publishing = action.startswith("publish-")
    many = action == "delete-many"
    name = "seed-race" if publishing else "fresh" if action == "new" else "fwd"
    step = action.split("-")[-1] if publishing else {
        "new": "create", "backward": "set", "delete-push": "delete", "delete-many": "delete",
    }.get(action, action)

    def setup(r):
        if many:
            r.repo.jj("bookmark", "track", "fwd", "--remote", "second")
            r.repo.jj("git", "push", "--remote", "second", "--bookmark", "fwd")
        I.setup(r, "race" if action == "publish-set" else "publish" if publishing else action)

    r = R.Remote(t, setup=setup)
    refs, disk = I.bare_refs(r), r.repo.contents()
    if publishing:
        I.visit(r, "publish")
        r.a.write(keys.START + b"-race" + keys.END)
        I.shown(r, name)
        r.a.p.pump(.9)
    else:
        R.bookmark_review(r, "delete-push" if many else action)
        if many:
            expect("second" in r.s.text(), "second remote missing from the review")
    # The preceding create must run normally when we exercise the tracking step.
    shim = r.shim.home / "shim.py"
    hook = 'if rule == "run":'
    source = shim.read_text()
    expect(source.count(hook) == 1, "cannot locate the write gate")
    shim.write_text(source.replace(hook, f'if rule == "before" and {step!r} not in args: rule = "run"\n' + hook))
    r.shim.rule("write", "before")
    r.a.press("enter")
    r.until(lambda: any(w.held for w in r.writes("bookmark", step)), f"no {step} step")
    prior = r.repo.ops()[0]
    if step == "track" and publishing:
        expect(prior != r.first[0] and len(r.writes()) == 2, "track must follow create")
    else:
        expect(prior == r.first[0], "operation changed before injection")
    previous = targets(r.repo, prior, name)
    other = r.ids["S1"][1]
    r.repo.jj("--ignore-working-copy", "bookmark", "set", "--allow-backwards", name, "-r", other)
    outside = r.repo.ops()[0]
    got = targets(r.repo, outside, name)
    expect(outside != prior and got == {other}, f"fixture move expected {other}, saw {got}")
    r.shim.clear()
    r.shim.go()
    r.ended()
    r.quiet(1)
    text = S.message(r.s)
    t.notes.append("before Ctrl+E: " + r.s.lines()[1].strip())
    r.full()
    d = E.divider(r.s)
    if d is not None:
        text += " " + " ".join(E.cut(r.s, y, d + 1, r.s.cols - 1).strip() for y in E.pane_rows(r.s))
    expect(not I.contacts(r) and I.bare_refs(r) == refs, "a remote was contacted or changed")
    expect(r.repo.contents() == disk, "working files changed")
    expect(len(r.writes()) == 1 + int(publishing and step == "track"), "unexpected follow-up write")
    ops = r.repo.ops()
    expect({prior, outside} <= set(ops), "history lost an operation")
    expect(targets(r.repo, prior, name) == previous and targets(r.repo, outside, name) == {other},
           "history no longer contains both bookmark states")
    errors = []
    for run, op in zip(r.writes(), [r.first[0], prior]):
        flags = run.args[:run.args.index("bookmark")]
        if len(flags) != 6 or not re.fullmatch(r"--config=jje\.write=\d+", flags[2]) or flags[3:] != ["--ignore-working-copy", "--at-op", op]:
            errors.append(f"expected a numeric marker and pinned local flags, saw {flags}")
        if pin(run.args) != op or "--ignore-working-copy" not in run.args:
            errors.append(f"expected --ignore-working-copy --at-op {op[:12]}, saw {run.args}")
    if not re.search(r"conflict", text, re.I) or not all(phrase in "".join(text.split()) for phrase in ("jjbookmarklist", "jjoplog")):
        errors.append("missing conflict or recovery guidance")
    if step in ("create", "set"):
        wanted = r.ids["F2" if publishing else "F1"][1]
        if not any(wanted in targets(r.repo, op, name) for op in ops[:ops.index(prior)]):
            errors.append("intended bookmark target missing from operation history")
    t.notes.append(f"prior={prior[:12]} concurrent={outside[:12]} current={targets(r.repo, '@', name)}")
    r.finish()
    expect(not errors, "; ".join(errors))


for action in ("publish-create", "publish-set", "publish-track", "delete-push", "delete-many",
               "new", "backward", "rename", "delete", "track", "untrack"):
    check("gap-bookmark-" + action, "a concurrent move survives in the operation log; no push; explain how to inspect both targets")(
        lambda t, a=action: race(t, a))


if __name__ == "__main__":
    sys.exit(S.main())