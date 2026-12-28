"""The same check through a real terminal: run both apps in tmux and compare what tmux says is on screen.

tmux has its own parser, width tables and key encoding, so it catches mistakes that vt.py would share or hide.
Only the server on our own socket is used and stopped."""
import os, re, shlex, subprocess, sys, time
import apps, fixtures

SOCKET = "bloodverify"


def tmux(*args):
    return subprocess.run(["tmux", "-L", SOCKET, "-f", "/dev/null", *args], capture_output=True, text=True)


def run(app, tag, fixture, steps, cols=150, rows=40):
    repo = fixtures.copy(fixture, apps.WORK / "runs" / f"tmux-{tag}" / "repo")
    env = [f"{k}={v}" for k, v in apps.environment(app, fixture).items()]
    name = f"v{tag}"
    # The shell stays after the app, so what the app leaves behind can be read.
    line = "env " + shlex.join([*env, *apps.command(app, str(repo))]) + "; echo EXIT=$?; stty -a | tr ';' '\\n' | grep -o -e '-\\?icanon' -e '-\\?echo ' ; exec sleep 60"
    tmux("new-session", "-d", "-s", name, "-x", str(cols), "-y", str(rows), "sh", "-c", line)
    shots = []
    try:
        for keys in steps:
            for k in keys:
                tmux("send-keys", "-t", name, k)
            last, still, end = None, time.time(), time.time() + 20
            while time.time() < end and (time.time() - still < 0.6 or "Loading" in last or len(last.strip()) < 80):
                now = tmux("capture-pane", "-p", "-t", name).stdout
                if now != last:
                    last, still = now, time.time()
                time.sleep(0.03)
            shots.append(last.replace(f"tmux-{tag}", "tmux-*"))
        tmux("send-keys", "-t", name, "q")
        time.sleep(1)
        shots.append(tmux("capture-pane", "-p", "-t", name).stdout.strip())
        modes = tmux("display-message", "-p", "-t", name, "#{alternate_on} #{cursor_flag} #{mouse_any_flag} #{keypad_flag}").stdout.strip()
        shots.append(f"alternate cursor mouse keypad = {modes}")
    finally:
        tmux("kill-session", "-t", name)
        subprocess.run(["rm", "-rf", str(repo.parent)])
    return shots


if __name__ == "__main__":
    a, b = (sys.argv[1:] + ["ts", "blood"][len(sys.argv) - 1:])[:2]
    bad = 0
    for fixture, steps in [("rich", [[]] + [["j"]] * 45 + [["PPage"], ["Tab"], ["j"], ["p"], ["?"], ["Escape"]]), ("small", [[], ["Down"], ["NPage"], ["C-r"], ["C-l"], ["@"]])]:
        sa, sb = run(a, "1", fixture, steps), run(b, "2", fixture, steps)
        for i, (x, y) in enumerate(zip(sa, sb)):
            if x != y:
                bad += 1
                print(f"{fixture} step {i} {steps[i] if i < len(steps) else 'after q'}:")
                for p, q in list(zip(x.splitlines(), y.splitlines())) + [(x.count("\n"), y.count("\n"))]:
                    if p != q:
                        print(f"   {a}: {p}\n   {b}: {q}")
        print(f"{fixture}: {len(sa)} screens compared; after q: {sb[-2]!r} {sb[-1]}")
    sys.exit(bad > 0)