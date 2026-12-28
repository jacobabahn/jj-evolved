"""External D editor checks. Only jj started by the private editor fixture can be interrupted."""
import json
import os
from pathlib import Path
import re
import sys

import e2e as E
import safety as S
from gap_safety import details, readback
from safety import check, expect

S.CHECKS.clear()
TYPED = "typed in the external editor"
EDIT = "file saved while editing a description\n"
EDITOR = r'''
import os, sys, signal
from pathlib import Path
target = Path(sys.argv[1]).resolve()
root = Path(__file__).parent
(root / "opened").write_text(str(target))
print("EDITOR READY", flush=True)
action = input()
if action != "unchanged":
    target.write_text("" if action == "empty" else "typed in the external editor\n")
if action == "fail":
    sys.exit(1)
if action == "killed":
    # Assert this is the real jj spawned in this check, not a shell or the app.
    pid = os.getppid()
    proc = Path("/proc") / str(pid)
    assert (proc / "exe").resolve() == Path(os.environ["TEST_JJ"]).resolve()
    assert (proc / "cwd").resolve() == (root / "repo").resolve()
    assert b"describe" in (proc / "cmdline").read_bytes().split(b"\0")
    assert ("E2E_TAG=" + os.environ["E2E_TAG"]).encode() in (proc / "environ").read_bytes().split(b"\0")
    os.kill(pid, signal.SIGKILL)
    (root / "interrupted").touch()
'''


def exercise(t, case):
    r = t.repo
    change, commit = r.ids()["X"]
    before = r.ops()
    editor = t.script("gap-editor", EDITOR, sys.executable)
    tmp = t.tmp / "editor-tmp"
    tmp.mkdir(mode=0o700)
    if case == "committed-255":
        t.shim.rule("write", "committed-255")
    a = t.start(env={"TMPDIR": str(tmp), "JJ_EDITOR": editor, "TEST_JJ": S.REAL_JJ}, raw=True)
    a.follow(change)
    a.press("D")
    a.wait(lambda s: s.alt is None and E.READY in s.text(), "external editor running", 15)
    path = Path((t.tmp / "opened").read_text())
    if case in ("file", "status"):
        t.edit("x.txt", EDIT)
        if case == "status":
            r.jj("status")
    elif case == "describe":
        r.jj("describe", commit, "-m", "changed by someone else")
    elif case == "abandon":
        r.jj("abandon", commit)
    intervening = r.ops()
    a.write(case + "\r")
    a.wait(lambda s: s.alt is not None and E.apps.ready(s) and "Opening" not in s.lines()[1], "back in the graph", 20)
    a.p.pump(1)
    a.alive()
    ops = r.ops()
    rows = r.read("log", "-r", "all()", "--no-graph", "-T", 'change_id ++ " " ++ commit_id ++ " " ++ json(description) ++ "\\n"')
    copies = {i: json.loads(m) for c, i, m in (line.split(" ", 2) for line in rows.splitlines()) if c == change}
    writes = t.shim.writes()
    screen = a.s.text()
    full = details(a)
    retained = path.exists() and TYPED in path.read_text()
    if os.environ.get("GAP_LOGS"):
        folder = Path(os.environ["GAP_LOGS"])
        folder.mkdir(parents=True, exist_ok=True)
        report = dict(case=case, change=change, commit=commit, copies=copies, status=[w.status for w in writes],
                      args=[w.args for w in writes], full=full, screen=screen, path=str(path), retained=retained,
                      ops=ops[:len(ops)-len(before)], raw=a.p.raw.hex(), disk=r.contents().get("x.txt", b"").decode())
        (folder / f"{t.app}-D-{case}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    t.notes.append(f"{len(copies)} visible, retained={retained}; {a.s.lines()[1].strip()}")
    expect(len(writes) == 1 and "describe" in writes[0].args, "expected exactly one external describe")
    expect(intervening[0] in ops, "lost intervening operation")
    warning = re.search(r"diverg|versions|another (?:jj )?command|concurrent|changed (?:while|during|between)", full, re.I)
    if case in ("unchanged", "fail", "killed"):
        expect(ops == before and copies == {commit: "rev X\n"}, "unsuccessful editor changed history")
        if case == "killed":
            expect((t.tmp / "interrupted").exists(), "fixture failed to interrupt jj")
        if case == "unchanged":
            expect(not E.error_shown(a.s) and not warning, "false warning on unchanged text")
        else:
            expect(re.search("failed|unknown|killed|did not complete|interrupted", full, re.I), "editor failure missing from app")
            expect(retained and path.read_bytes() == (TYPED + "\n").encode(), "retained file doesn't contain the exact edit")
            expect(str(path) in "".join(full.split()), "missing full recovery path after redraw and Ctrl+E")
    else:
        if case in ("file", "status"):
            expect(r.contents().get("x.txt") == EDIT.encode(), "file saved in editor missing from disk")
        if case == "describe":
            expect("changed by someone else\n" in copies.values(), "concurrent description not visible")
        expect(("" if case == "empty" else TYPED + "\n") in copies.values(), "edited description missing")
        if len(copies) > 1 or case == "abandon":
            expect(warning, "no lasting warning when external edit raced another operation")
            expect(all(i[:8] in full for i in copies), "missing commit IDs for visible versions")
        elif case in ("file", "empty", "normal"):
            expect(not warning and not E.error_shown(a.s), "spurious warning")
    if case == "committed-255":
        expect(writes[0].status == 255 and ops[1:] == before, "expected exit 255 after exactly one new operation")
    if writes[0].status == 255:
        readback(full)
    if t.port:
        expect(S.revision_arg(t, commit) in writes[0].args, f"unguarded external target {writes[0].args}")


for case in ("unchanged", "empty", "fail", "killed", "file", "status", "describe", "abandon", "normal", "committed-255"):
    check("gap-editor-" + case, "D: " + case + " while the external editor owns the terminal; verify the repository and redrawn message")(
        lambda t, c=case: exercise(t, c))


if __name__ == "__main__":
    sys.exit(S.main())