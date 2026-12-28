"""Run squash in each direction, undo and immediately request abandon.
Run stack_sequence.py blood or ts. The plain-* cases call jj directly.
Use same-second for a separate, forced-timestamp check: the port runs
a detached abandon preview; the original skips it. Restore the clock
before retrying the preview or executing abandon.
No oracle previews: a detached preview itself may affect this test.
"""
import subprocess
import sys
import time

import e2e as E
import safety as S
import safety_local as L
from gap_safety import details
from safety import check, expect

S.CHECKS.clear()


def stack(t):
    r = t.repo
    r.jj("new", "root()", "-m", "bottom")
    for name, child in (("a", "middle"), ("b", "top"), ("c", "")):
        t.edit(name, name + "\n")
        r.jj("new", "-m", child)
    return {name: (change, commit) for change, commit, name in r.order() if name in ("bottom", "top")}


def sequence(t, plain, source, human, same_second=False):
    ids = stack(t)
    r = t.repo
    dest = "top" if source == "bottom" else "bottom"
    clock = t.tmp / "same-second"
    if same_second:
        # Force the middle commit to receive the same timestamp from both
        # rewrites. Do not fabricate a jj error or adjust the terminal clock.
        shim = t.shim.home / "bin/jj"
        point = 'start=$EPOCHREALTIME'
        shim.write_text(shim.read_text().replace(point, f"""
if [[ -f '{clock}' && ( " $* " == *" squash "* || " $* " == *" abandon "* ) ]]; then
    export JJ_TIMESTAMP=2026-11-01T00:00:00+00:00
fi
{point}"""))
        clock.touch()
    a = None if plain else t.start()
    original = r.shape(), r.contents()
    start = time.monotonic()
    for step in ("squash", "undo", "abandon"):
        before = r.ops()
        args = {"squash": ["squash", "--from", ids[source][1], "--into", ids[dest][1], "--use-destination-message", "--"],
                "undo": ["op", "revert", before[0], "--what", "repo"],
                "abandon": ["abandon", ids["bottom"][1]]}[step]
        unchanged = r.state(previews=True), r.contents()
        for attempt in range(2):
            delay = 1.25 if human or attempt else 0
            if plain:
                if delay:
                    time.sleep(delay)
                run = subprocess.run([S.REAL_JJ, "--no-pager", "--color=never", "--at-op", before[0],
                                      "--no-integrate-operation", *args], cwd=r.path, env=r.env, capture_output=True, text=True)
                error = run.stderr if run.returncode else ""
            else:
                if delay:
                    a.p.pump(delay)
                if step == "squash":
                    E.cursor(t, a, ids[source][0])
                    a.press("S")
                    a.wait(L.squashing, "destination picker")
                    E.cursor(t, a, ids[dest][0])
                    a.press("enter")
                elif step == "undo":
                    a.press("u")
                else:
                    E.cursor(t, a, ids["bottom"][0])
                    a.press("a")
                a.wait(lambda s: S.any_review(s) or (not attempt and E.error_shown(s)) or (not attempt and "already exists" in s.text()), "review or refusal", 12)
                error = "" if S.any_review(a.s) else details(a)
            expect((r.state(previews=True), r.contents()) == unchanged, "preparation changed the live repository")
            t.notes.append(f"{step} at {time.monotonic()-start:.3f}s " + (error.strip() or "ready"))
            if not error:
                break
            clock.unlink(missing_ok=True)
            expect("already exists" in error and not attempt, f"unexpected or repeated refusal: {error}")
            if a:
                a.press("esc")
                a.p.pump(.3)
        if same_second and step == "abandon":
            t.notes.append("projected: " + str([(r.args[4:7], r.status) for r in t.shim.runs("preview")]))
            if t.port:
                expect(attempt == 1, "same-second preview did not reproduce the collision")
            clock.unlink(missing_ok=True)
        if plain:
            if human:
                time.sleep(1.25)
            r.jj(*args)
        else:
            a.p.pump(1.25 if human else .85 if t.port else .08)
            a.press("enter")
            a.wait(lambda s: {"squash": "Squashed", "undo": "Undid", "abandon": "Abandoned"}[step] in E.message(s),
                   f"{step} completed", 15)
        expect(r.ops()[1:] == before, f"{step} didn't write exactly once")
        if step == "undo":
            expect((r.shape(), r.contents()) == original, "undo failed to restore the stack")
    if a:
        expect(len(t.shim.writes()) == 3, "unexpected write count")


@check("same-second", "force identical rewrite timestamps, inspect jj's refusal and retry with the normal clock")
def collision(t):
    sequence(t, False, "bottom", False, True)


for mode in ("plain", "app"):
    for src in ("bottom", "top"):
        for speed in ("fast", "human"):
            for i in range(5):
                check(f"{mode}-{src}-{speed}-{i}", "one squash, undo, abandon; no write from a refused preview")(
                    lambda t, p=mode == "plain", s=src, h=speed == "human": sequence(t, p, s, h))


if __name__ == "__main__":
    sys.exit(S.main())