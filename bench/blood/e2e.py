"""End-to-end behaviour checks of one app in a real pty.

  python3 -B bench/blood/e2e.py APP [CHECK...] [--list] [--keep] [--slow] [--force]
  APP: ts, ts-helper, blood or blood-helper. CHECK may end in * for every check that starts with it.

Expected behaviour comes from CONTRACT.md and, for everything exact, from src/. A check is marked
  contract_only  the contract asks for it and the original doesn't have it: skipped for ts
  known_ts       the original really fails it, for the reason given: KNOWN on ts, required of the port
  KnownBatchOne  only the observed early thumb contact and Blood Files ^L message are deferred
  slow           only runs with --slow
  cli_only       fakes `jj log`, which the Rust helper doesn't call: skipped for ts-helper and blood-helper
  alone          depends on timing, so nothing else runs beside it
"""
import argparse, json, os, re, shutil, signal, subprocess, sys, tempfile, termios, threading, time, uuid
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import get_context
from pathlib import Path
import apps, fixtures
from vt import PtyApp, cell_width, key

os.environ.pop("JJ_EDITOR", None)  # it would win over the ui.editor a check sets
CHECKS = {}
WIDE, MID, SMALL = (150, 40), (100, 30), (80, 24)
GRAPH_ID = re.compile(r"[k-z]{8,}")
ERROR = re.compile(r"fail|error|exit code|not complete|immutable|no jj repo|denied|exceeded", re.I)
LOADING = re.compile(r"Loading (history|diff|repository|more)")


class Fail(AssertionError):
    pass


class KnownBatchOne(Fail):
    """An explicitly deferred symptom; other failures of the same check still fail."""


def check(name, expect, fixture="small", alone=False, contract_only=None, known_ts=None, slow=False, cli_only=False):
    def add(fn):
        if name in CHECKS:
            raise ValueError(f"two checks are called {name}")
        CHECKS[name] = dict(name=name, expect=expect, fixture=fixture, alone=alone, contract_only=contract_only,
                            known_ts=known_ts, slow=slow, cli_only=cli_only, fn=fn)
        return fn
    return add


def expect(ok, why):
    if not ok:
        raise Fail(why)


# ---- reading the screen; columns are cells, so wide characters don't shift anything

def cut(s, y, a, b):
    return "".join(c[0] for c in s.cells[y][a:b]).rstrip()


def top(s):
    """The row of the panes' top border: 2, or 4 below the two hint lines while a destination is chosen."""
    return 4 if s.rows > 4 and s.cells[2][0][0] != "┌" and s.cells[4][0][0] == "┌" else 2


def divider(s):
    """The column where the preview starts, or None while it's hidden."""
    return next((x for x in range(1, s.cols - 1) if s.cells[top(s)][x][0] == "┬"), None) if s.rows > 3 else None


def pane_rows(s):
    """The screen rows between the panes' top and bottom borders."""
    bottom = next((y for y in range(s.rows - 1, top(s), -1) if s.cells[y][0][0] == "└"), s.rows)
    return range(top(s) + 1, bottom)


def graph(s):
    """The graph's text, without the scrollbar column."""
    end = divider(s) or s.cols - 1
    return [cut(s, y, 1, end - 1) for y in pane_rows(s)]


def preview(s):
    """The preview's text, without the scrollbar column."""
    d = divider(s)
    return [] if d is None else [cut(s, y, d + 1, s.cols - 2) for y in pane_rows(s)]


def selected(s):
    """The change ID on the selected revision's first row, or ''."""
    rows = graph(s)
    at = next((i for i, r in enumerate(rows) if r.startswith("▌")), None)
    if at is None:
        return ""
    # A change marked ● has the cursor's bar on its second row only.
    if at and rows[at - 1].startswith("●"):
        at -= 1
    m = GRAPH_ID.search(rows[at])
    return m[0] if m else ""


def previewed(s):
    m = re.search(r"^Change\s+([k-z]{32})", "\n".join(preview(s)), re.M)
    return m[1] if m else ""


def count(s):
    m = re.search(r"(\d+) revisions", s.lines()[1])
    return int(m[1]) if m else -1


def shown_path(path):
    """A path as the header writes it, from ~ when it is inside the home directory."""
    return re.sub(f"^{re.escape(os.path.expanduser('~'))}(?=/|$)", "~", str(path))


def error_shown(s):
    return bool(ERROR.search(s.lines()[1])) if s.rows > 1 else False


def focused(s):
    return "Change preview (focused)" in s.lines()[top(s)]


def help_shown(s):
    return "─ Help" in s.text()


def modes_on(s):
    return {m for m, on in s.modes.items() if on}


def picture(s):
    """What can be seen of each cell: a blank has no foreground."""
    return [[(c, None if c == " " else f, b, a & {"underline", "reverse", "strike"} if c == " " else a) for c, f, b, a in row] for row in s.cells]


# ---- one check's repository, scratch directory and running apps

class Repo:
    def __init__(self, path, env):
        self.path, self.env = Path(path), {**os.environ, **env}

    def jj(self, *args, ok=True):
        r = subprocess.run(["jj", "--no-pager", "--color=never", *args], cwd=self.path, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if ok and r.returncode:
            raise RuntimeError(f"jj {args}: {r.stderr}")
        return r.stdout

    def read(self, *args):
        return self.jj("--ignore-working-copy", *args)

    def order(self, limit=200):
        """[(change ID, commit ID, first line)] as the graph shows them, top first."""
        out = self.read("log", "--config", "ui.log-word-wrap=false", "--limit", str(limit), "-T",
                        '"#" ++ change_id ++ " " ++ commit_id ++ " " ++ description.first_line() ++ "\\n"')
        return re.findall(r"#([k-z]{32}) ([0-9a-f]{40}) ?(.*)", out)

    def ops(self):
        return self.read("op", "log", "--no-graph", "-T", 'id ++ "\\n"').split()

    def subject(self, change):
        return self.read("log", "--no-graph", "-r", change, "-T", "description").rstrip("\n")

    def state(self, previews=False):
        """Everything browsing must not change. With `previews`, without the refs/jj/keep refs: jj makes one for each commit
        of a preview's detached operation, and they are invisible in jj and Git's log."""
        git = lambda *a: subprocess.run(["git", *a], cwd=self.path, capture_output=True, text=True).stdout
        work = sorted(str(p.relative_to(self.path)) for p in self.path.rglob("*") if p.relative_to(self.path).parts[0] not in (".jj", ".git"))
        return {"operations": self.ops(), "commits": self.read("log", "--no-graph", "-r", "all()", "-T", 'commit_id ++ "\\n"'),
                "refs": git("for-each-ref", *["--exclude=refs/jj/keep"] * previews) + git("rev-parse", "HEAD"), "files": work, "locks": self.locks()}

    def locks(self):
        return sorted(str(p.relative_to(self.path)) for d in (".jj", ".git") for p in (self.path / d).rglob("*.lock"))

    def long_change(self, name="long"):
        """Commit a change with a diff of 300 numbered lines below the working copy. Returns its change ID."""
        (self.path / f"{name}.txt").write_text("".join(f"row {n:04d}\n" for n in range(1, 301)))
        self.jj("commit", "-m", f"{name} preview")
        return self.read("log", "--no-graph", "-r", "@-", "-T", "change_id")


class App:
    """A running app that logs what was typed, so a failure can say how to repeat it."""

    def __init__(self, t, argv, size, env, raw=False, kitty=True):
        self.t, self.log, self.size = t, [], size
        self.p = PtyApp(argv, *size, env=env, cwd="/")
        self.p.keep_raw = raw
        if not kitty:  # a terminal that doesn't know the kitty keyboard protocol ignores its sequences
            csi = self.s.csi
            self.s.csi = lambda prefix, args, inter, final: None if prefix and final == "u" else csi(prefix, args, inter, final)
        t.running.append(self)

    s = property(lambda self: self.p.screen)

    def press(self, *names, interval=0.0):
        self.log += names
        self.p.press(*names, interval=interval)

    def write(self, data):
        self.log.append(repr(data))
        self.p.send(data)

    def resize(self, cols, rows):
        self.log.append(f"resize {cols}x{rows}")
        self.p.resize(cols, rows)

    def wait(self, pred, what, seconds=10):
        if not pred(self.s) and self.p.pump(seconds, pred) is None:
            gone = "" if self.p.alive() else f" (the app is gone, exit status {self.p.status})"
            raise Fail(f"not within {seconds} s: {what}{gone}")

    def hold(self, pred, what, seconds=0.5):
        """Fail if pred stops holding within `seconds`."""
        bad = not pred(self.s) or self.p.pump(seconds, lambda s: not pred(s)) is not None
        expect(not bad, f"didn't stay true for {seconds} s: {what}")

    def ready(self, seconds=20):
        self.wait(lambda s: apps.ready(s) and selected(s) and (divider(s) is None or previewed(s)), "graph, selection and preview up", seconds)
        self.p.settle()
        return self

    def follow(self, change, seconds=10):
        """The selection and the preview are both on this change, with its diff loaded."""
        self.wait(lambda s: selected(s) and change.startswith(selected(s)) and previewed(s) == change and not LOADING.search(s.text()),
                  f"{change[:8]} selected and previewed", seconds)

    def alive(self):
        expect(self.p.alive(), f"the app died, exit status {self.p.status}")

    def quit(self, how="q"):
        """Leave, and require the terminal back as it was. Returns the exit status."""
        self.press(how)
        status = self.p.wait(5)
        expect(status is not None, f"still running 5 s after {how}")
        self.restored()
        return status

    def restored(self):
        s = self.s
        left = modes_on(s) - {7, 12, 25}
        expect(s.alt is None and not left, f"terminal modes left on: {sorted(left)}, alternate screen: {s.alt is not None}")
        expect(s.modes.get(25, True), "the cursor is still hidden")
        expect(s.kitty == 0, "the kitty keyboard mode wasn't popped")
        expect(self.p.termios_restored(), "termios differs from before the start")


class T:
    def __init__(self, app, spec, keep):
        self.app, self.fixture, self.keep = app, spec["fixture"], keep
        self.running, self.notes, self.tag, self.locked = [], [], uuid.uuid4().hex, False
        base = apps.WORK / "runs"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-", dir=base))
        self.env = {"E2E_TAG": self.tag}
        self.path = Path(fixtures.copy(self.fixture, self.tmp / "repo"))
        self.repo = Repo(self.path, {**fixtures.env(self.fixture), **self.env})
        self.repo.jj("status")  # so the copy's file times are known and the working copy is clean

    def start(self, size=WIDE, env=None, path=None, raw=False, kitty=True, wait=True):
        a = self.launch([str(path or self.path)], size, env, raw, kitty)
        return a.ready() if wait else a

    def launch(self, args, size=WIDE, env=None, raw=False, kitty=True):
        """Each start has a state directory of its own, so no recent revset reaches another. Pass `recent`'s to share or preset one."""
        env = {"XDG_STATE_HOME": str(self.tmp / f"state{len(self.running)}"), **(env or {})}
        return App(self, apps.command(self.app, *args), size, apps.environment(self.app, self.fixture, {**self.env, **(env or {})}), raw, kitty)

    def script(self, name, body, shell="/bin/sh"):
        p = self.tmp / name
        p.parent.mkdir(exist_ok=True)
        p.write_text(f"#!{shell}\n{body}\n")
        p.chmod(0o755)
        return str(p)

    def fake_jj(self, body):
        """A PATH whose jj runs `body` first; $real is the real one."""
        real = shutil.which("jj")
        self.script("fake/jj", f"real={real}\nargs=\" $* \"\n{body}\nexec \"$real\" \"$@\"")
        return {"PATH": f"{self.tmp}/fake:{os.environ['PATH']}"}

    def recent(self, *revsets, text=None):
        """An environment whose saved recent revsets are these for this repository, or whose file has this text."""
        file = self.tmp / "recent/jj-evolved/revset-history.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        root = self.repo.read("root").removesuffix("\n")
        file.write_text(json.dumps({"repositories": {root: list(revsets), "/another/repository": ["mine() & elsewhere"]}}) if text is None else text)
        return {"XDG_STATE_HOME": str(self.tmp / "recent")}

    def config(self, text):
        """The environment with this added to jj's user configuration."""
        extra = self.tmp / "extra.toml"
        extra.write_text(text)
        old = fixtures.env(self.fixture).get("JJ_CONFIG")
        return {"JJ_CONFIG": f"{old}:{extra}" if old else str(extra)}

    def leftovers(self):
        """Processes the app started that still run, wherever they were reparented to."""
        found = {}
        for d in Path("/proc").iterdir():
            if d.name.isdigit():
                try:
                    if self.tag.encode() in (d / "environ").read_bytes() and (d / "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
                        found[int(d.name)] = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
                except OSError:
                    pass
        return found

    def nothing_left(self, seconds=3):
        end = time.time() + seconds
        while (left := self.leftovers()) and time.time() < end:
            time.sleep(0.05)
        expect(not left, f"processes left {seconds} s after the exit: {left}")

    def close(self):
        for a in self.running:
            a.p.close()
        for pid in self.leftovers():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass  # it has ended since
        if self.locked:
            subprocess.run(["chmod", "-R", "u+w", str(self.path)])
        if not self.keep:
            shutil.rmtree(self.tmp, ignore_errors=True)


# ---- keys

def walk(t, down, up):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    a.follow(order[0])
    a.press(up)
    a.hold(lambda s: order[0].startswith(selected(s) or "-"), f"{up} at the top keeps the first revision selected")
    for c in order[1:4]:
        a.press(down)
        a.follow(c)
    a.press(up)
    a.follow(order[2])
    a.press(*[down] * (len(order) + 5))
    a.follow(order[-1])
    a.press(down)
    a.hold(lambda s: order[-1].startswith(selected(s) or "-"), f"{down} at the bottom keeps the last revision selected")
    a.press(up)
    a.follow(order[-2])


@check("keys-jk", "j and k move one revision, and stop at both ends")
def _(t):
    walk(t, "j", "k")


@check("keys-arrows", "Down and Up move one revision, and stop at both ends")
def _(t):
    walk(t, "down", "up")


@check("keys-g", "G does nothing, and g opens the Git menu", contract_only="the original has no G")
def _(t):
    a = t.start()
    a.press("j", "j")
    a.p.settle()
    before = picture(a.s)
    a.press("G")
    a.p.settle(0.15)
    a.alive()
    expect(picture(a.s) == before, "G changed the screen")
    a.press("g")
    a.wait(lambda s: "No Git remotes are configured" in "".join(s.lines()), "what g found", 20)  # the fixture has none
    a.press("esc")
    a.wait(browsing, "Esc closes it")


@check("keys-graph-home-end", "with the graph focused, End and Home scroll it to its ends; the selection and preview stay, and j goes on from the selection")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start(SMALL)
    a.press("j")
    a.follow(order[1])
    a.p.settle()
    before = picture(a.s)
    graph = lambda s: "\n".join(cut(s, y, 0, divider(s)) for y in pane_rows(s))
    expect(order[-1][:8] not in graph(a.s), "the graph fits, so this proves nothing")
    a.press("end")
    a.wait(lambda s: order[-1][:8] in graph(s) and "▌" not in graph(s), "the last revision shows and the selected one has scrolled away")
    expect(previewed(a.s) == order[1], "End changed the preview")
    a.press("home")
    a.wait(lambda s: picture(s) == before, "Home brings back the first screen")
    a.press("end", "j")
    a.follow(order[2])


@check("keys-preview-home-end", "with the preview focused, End shows the diff's end and Home its start; the selection stays")
def _(t):
    change = t.repo.long_change()
    a = t.start()
    a.press("j")
    a.follow(change)
    a.press("tab", "end")
    a.wait(lambda s: "row 0300" in s.text(), "the last line of the diff shows")
    expect(change.startswith(selected(a.s)), "End moved the selection")
    a.press("home")
    a.follow(change)


@check("keys-page", "PageDown and PageUp scroll the preview by its height less 3 (one row overlaps), whichever pane has focus")
def _(t):
    change = t.repo.long_change()
    a = t.start()
    a.press("j")
    a.follow(change)
    a.p.settle()
    for focus in ("list", "preview"):
        top = preview(a.s)
        a.press("pagedown")
        a.wait(lambda s: preview(s)[0] == top[-1] and preview(s) != top, f"PageDown puts the last row first ({focus} focused)")
        expect(change.startswith(selected(a.s)), "PageDown moved the selection")
        a.p.settle()
        second = preview(a.s)
        a.press("pagedown")
        a.wait(lambda s: preview(s)[0] == second[-1] and preview(s) != second, f"a second PageDown goes on ({focus} focused)")
        a.press("pageup", "pageup", "pageup")
        a.wait(lambda s: preview(s) == top, "PageUp goes back to the top and stops there")
        a.press("tab")
        a.p.settle()


@check("keys-tab", "Tab focuses the preview: j/k scroll it by a line and leave the selection; Tab goes back")
def _(t):
    change = t.repo.long_change()
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    a.press("j")
    a.follow(change)
    a.p.settle()
    top = preview(a.s)
    a.press("tab")
    a.wait(focused, "the preview's title says (focused)")
    for down, up in (("j", "k"), ("down", "up")):
        a.press(down, down)
        a.wait(lambda s: preview(s)[:-2] == top[2:], f"{down} twice scrolls the preview by two lines")
        expect(change.startswith(selected(a.s)), f"{down} moved the selection")
        a.press(up)
        a.wait(lambda s: preview(s)[:-1] == top[1:], f"{up} scrolls it back by one")
        a.press(up, up)
        a.wait(lambda s: preview(s) == top, f"{up} stops at the top")
    a.press("tab")
    a.wait(lambda s: not focused(s), "Tab focuses the graph again")
    a.press("j")
    a.follow(order[order.index(change) + 1])


@check("keys-hide-preview", "p hides the preview and widens the graph; Tab while hidden keeps the graph focused; p shows it again")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    hidden = lambda s: divider(s) is None and "Change preview" not in s.text() and s.cells[2][s.cols - 1][0] == "┐"
    a = t.start()
    a.press("p")
    a.wait(hidden, "the preview is gone and the graph spans the screen")
    a.press("tab", "j", "j")
    a.wait(lambda s: order[2].startswith(selected(s) or "-"), "j moves the selection after Tab with the preview hidden")
    expect(hidden(a.s), "Tab showed the hidden preview")
    a.press("p")
    a.follow(order[2])
    expect(not focused(a.s), "the preview came back focused")
    a.press("tab")
    a.wait(focused, "Tab focuses the shown preview")
    a.press("p")
    a.wait(hidden, "p hides the focused preview")
    a.press("j")
    a.wait(lambda s: order[3].startswith(selected(s) or "-"), "hiding the focused preview gives the graph focus")


@check("keys-working-copy", "@ jumps back to the working copy from far away and shows it", fixture="large")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    wc = t.repo.read("log", "--no-graph", "-r", "@", "-T", "change_id")
    a = t.start()
    a.press(*["j"] * 150)
    a.follow(order[150])
    a.press("@")
    a.follow(wc)
    a.press("@")
    a.hold(lambda s: wc.startswith(selected(s) or "-"), "@ on the working copy stays there")


@check("keys-refresh", "Ctrl+R shows an edited file at once, on the same revision")
def _(t):
    a = t.start()
    wc = selected(a.s)
    a.press("j", "k")
    a.p.settle()
    (t.path / "fresh.txt").write_text("written before refresh\n")
    a.press("ctrl+r")
    a.wait(lambda s: "fresh.txt" in "\n".join(preview(s)), "the new file is in the preview", 5)
    expect(selected(a.s) == wc and not error_shown(a.s), "the refresh moved the selection or left an error")


@check("keys-load-more", "Ctrl+L adds 200 revisions and keeps the selection, the graph's scroll and the preview", fixture="large")
def _(t):
    order = [c for c, _, _ in t.repo.order(600)]
    a = t.start()
    expect(count(a.s) == 200, f"{count(a.s)} revisions at the start instead of 200")
    a.press(*["j"] * 199)
    a.follow(order[199])
    before = graph(a.s)
    for n in (400, 600):
        a.press("ctrl+l")
        a.wait(lambda s: count(s) == n and not LOADING.search(s.text()), f"{n} revisions")
        a.follow(order[199])
    a.p.settle()
    at = next(i for i, r in enumerate(before) if r.startswith("▌"))
    expect(graph(a.s)[:at + 2] == before[:at + 2], "the graph scrolled")
    a.press("j")
    a.follow(order[200])


@check("keys-load-more-end", "Ctrl+L with everything loaded changes nothing")
def _(t):
    a = t.start()
    before = (count(a.s), graph(a.s), preview(a.s))
    a.press("ctrl+l")
    a.hold(lambda s: (count(s), graph(s), preview(s)) == before and not error_shown(s), "same revisions, no error", 1.5)


@check("keys-load-more-message", "Ctrl+L with everything loaded says that all revisions are loaded",
       known_ts="loadMoreHistory reports it, but run() replaces it with \"Ready.\" before a frame is drawn")
def _(t):
    a = t.start()
    a.press("ctrl+l")
    a.wait(lambda s: re.search(r"[Aa]ll revisions.* loaded", s.lines()[1]), "a message that everything is loaded", 3)


@check("keys-help", "? opens help; j and PageDown scroll it; q leaves it open; Esc and ? close it with nothing moved")
def _(t):
    a = t.start(SMALL)
    before = (graph(a.s), preview(a.s), a.s.lines()[0])
    for close in ("esc", "?"):
        a.press("?")
        a.wait(help_shown, "help opens")
        a.p.settle()
        top = a.s.text()
        a.press("j")
        a.wait(lambda s: s.text() != top, "j scrolls the help")
        a.press("k")
        a.wait(lambda s: s.text() == top, "k scrolls it back")
        a.press("pagedown")
        a.wait(lambda s: s.text() != top, "PageDown scrolls the help")
        a.press("q")
        a.hold(help_shown, "q in help does nothing")
        a.alive()
        a.press(close)
        a.wait(lambda s: not help_shown(s), f"{close} closes help")
        a.wait(lambda s: (graph(s), preview(s), s.lines()[0]) == before, "the screen is as before help")


@check("keys-quit", "q quits with status 0, from the graph and from a focused preview")
def _(t):
    for keys in ((), ("tab",)):
        a = t.start()
        a.press(*keys)
        expect(a.quit() == 0, f"exit status {a.p.status}")
    t.nothing_left()


@check("keys-ctrl-c", "Ctrl+C quits with status 0, from the graph and from help")
def _(t):
    for keys in ((), ("?",)):
        a = t.start()
        a.press(*keys)
        if keys:
            a.wait(help_shown, "help opens")
        expect(a.quit("ctrl+c") == 0, f"exit status {a.p.status}")
    t.nothing_left()


SLOW_JJ = 'case "$args" in *" log "*) sleep 2;; esac'


@check("keys-quit-loading", "Ctrl+C and q give the terminal back at once while the first history is still loading, and leave no process")
def _(t):
    env = t.fake_jj(SLOW_JJ)
    for how in ("ctrl+c", "q"):
        a = t.start(env=env, wait=False)
        a.wait(lambda s: s.alt is not None and "Loading" in s.text(), "a loading screen")
        a.press(how)
        a.wait(lambda s: s.alt is None and not modes_on(s) - {7, 12, 25}, f"the terminal is back after {how}", 1)
        expect(a.p.wait(8) == 0, f"exit status {a.p.status} after {how}")
        a.restored()
    t.nothing_left(6)


@check("keys-quit-loading-exit", "Ctrl+C while a jj command runs also ends the process within 2 s",
       known_ts="the terminal is back at once, but the process waits for the jj commands it has running")
def _(t):
    a = t.start(env=t.fake_jj(SLOW_JJ), wait=False)
    a.wait(lambda s: s.alt is not None and "Loading" in s.text(), "a loading screen")
    a.press("ctrl+c")
    expect(a.p.wait(2) == 0, "still running 2 s after Ctrl+C")


@check("keys-burst", "keys written in one burst are all handled, in order")
def _(t):
    change = t.repo.long_change()
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    at = 0
    burst = ["k", "k", *["j"] * 6, "k", "down", "down", "up", *["j"] * 40, "k", "k", "k", "up", "j"]
    for k in burst:
        at = max(0, min(len(order) - 1, at + (1 if k in ("j", "down") else -1)))
    a.write("".join(map(key, burst)))
    a.follow(order[at])
    a.write("k" * 40 + "j")
    a.follow(change)
    a.p.settle()
    top = preview(a.s)
    a.write("\tjj" + key("down") + "k?jj?j\t")  # focus, 3 down, 1 up, through help, 1 down, back
    a.wait(lambda s: preview(s)[:-3] == top[3:] and not focused(s) and not help_shown(s), "the preview scrolled by three lines, help closed, graph focused")
    a.write("pjjp?")
    a.wait(help_shown, "help open after the last key")
    a.write("?")
    a.follow(order[order.index(change) + 2])


def split_escapes(t, kitty, cutoffs):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start(kitty=kitty)
    at = 0
    for cutoff in cutoffs:
        for name, step in (("down", 1), ("down", 1), ("up", -1)):
            seq = key(name)
            a.write(seq[:cutoff])
            time.sleep(0.005)
            a.write(seq[cutoff:])
            at += step
            a.follow(order[at], 5)


@check("keys-split-escape", "an escape sequence that arrives in two writes 5 ms apart is still one key", alone=True)
def _(t):
    split_escapes(t, False, (1, 2))
    split_escapes(t, True, (2,))


@check("keys-split-escape-kitty", "the same, split right after ESC, in a terminal with the kitty keyboard protocol", alone=True,
       known_ts="with the protocol on, a read that ends in ESC counts as the Escape key at once and the rest is dropped")
def _(t):
    split_escapes(t, True, (1,))


@check("keys-unknown", "unbound keys and pasted text do nothing")
def _(t):
    a = t.start()
    ops = t.repo.ops()
    a.press("j", "k")
    a.p.settle()
    before = picture(a.s)
    for data in ("z", "x", "Z", "0", "\x1b[24~", "\x1b[15~", "\x1b[2~", "\x1b[3~", "\x1bq", "\x1bj", "é", "漢", "\x1b[200~q\nD\n\x1b[201~", "\x1b[200~jjj?p\x1b[201~", "\x1b[99;99~"):
        a.write(data)
        a.p.settle(0.15)
        a.alive()
        expect(picture(a.s) == before, f"{data!r} changed the screen")
    a.hold(lambda s: picture(s) == before, "the screen stays the same", 1)
    a.alive()
    expect(t.repo.ops() == ops, "the operation log changed")
    a.press("j")
    a.follow(t.repo.order()[1][0])


# ---- selection and preview

@check("preview-follows", "on every revision the preview shows that change, its commit and the start of its own diff")
def _(t):
    a = t.start((150, 60))
    for i, (change, commit, _) in enumerate(t.repo.order()):
        if i:
            a.press("j")
        a.follow(change)
        diff = t.repo.read("diff", "-r", commit, "--git").split("\n")[0]
        want = diff[:60] or "Empty change. No file differences."
        a.wait(lambda s: want in "\n".join(preview(s)), f"{want!r} in the preview of {change[:8]}")
        text = "\n".join(preview(a.s))
        expect(commit[:12] in text, f"commit {commit[:12]} isn't in the preview of {change[:8]}")
        expect(text.count("diff --git") <= 1 or t.repo.read("diff", "-r", commit, "--git").count("diff --git") > 1, "another diff is in the preview")


@check("preview-fast-moves", "after a fast run of moves the preview ends on the selected revision and stays there", fixture="large")
def _(t):
    order = t.repo.order()
    a = t.start()
    at = 0
    for steps, interval in ((60, 0.008), (-25, 0.03), (40, 0.0), (-10, 0.09), (3, 0.16)):
        a.press(*["j" if steps > 0 else "k"] * abs(steps), interval=interval)
        at += steps
        a.follow(order[at][0])
        want = t.repo.read("diff", "-r", order[at][1], "--git").split("\n")[0]
        a.wait(lambda s: want in "\n".join(preview(s)), f"the diff {want!r}")
        a.hold(lambda s: previewed(s) == order[at][0] and want in "\n".join(preview(s)), "no other revision's diff arrives later", 1)


@check("preview-big-diff", "a 12 MB diff doesn't block: moving off it shows the next revision, and it opens and scrolls", fixture="bigdiff")
def _(t):
    order = t.repo.order()
    big = next(i for i, (_, _, subject) in enumerate(order) if "case-bigdiff" in subject)
    near = big + 1 if big + 1 < len(order) else big - 1
    there, back = ("k", "j") if near > big else ("j", "k")
    a = t.start()
    a.press(*["j"] * near)
    a.follow(order[near][0], 30)
    for pause in (0, 0.05, 0.3, 1):
        a.press(there)
        a.p.pump(pause)
        a.press(back)
        a.follow(order[near][0], 30)
    a.hold(lambda s: previewed(s) == order[near][0], "the big diff doesn't arrive after leaving it", 3)
    a.press(there)
    a.follow(order[big][0], 60)
    a.wait(lambda s: "diff --git" in "\n".join(preview(s)), "the big diff shows", 60)
    top = preview(a.s)
    a.press("tab", *["pagedown"] * 200)
    a.wait(lambda s: preview(s) != top and not previewed(s), "PageDown scrolls the big diff", 30)
    a.press("tab", back)
    a.follow(order[near][0], 30)


@check("preview-starts-at-top", "another revision's preview starts at its top, also between two long diffs read before")
def _(t):
    changes = {t.repo.long_change("long"): "long preview", t.repo.long_change("other"): "other preview"}
    lower, upper = changes
    a = t.start()
    a.press("j")
    a.follow(upper)
    for change, step in ((lower, "j"), (upper, "k"), (lower, "j"), (upper, "k")):
        a.press("pagedown", "pagedown")
        a.wait(lambda s: not previewed(s) and "row 0060" in s.text(), "the preview scrolled")
        a.press(step)
        a.follow(change)
        expect(preview(a.s)[0] == changes[change], f"the preview starts with {preview(a.s)[0]!r}")


@check("preview-keeps-scroll", "reloading the same change keeps the scroll: Ctrl+R, and a new description from outside")
def _(t):
    change = t.repo.long_change()
    a = t.start()
    a.press("j")
    a.follow(change)
    a.press("pagedown", "pagedown")
    a.wait(lambda s: "row 0060" in s.text(), "the preview scrolled")
    a.p.settle()
    before = preview(a.s)
    a.press("ctrl+r")
    a.hold(lambda s: preview(s) == before, "Ctrl+R keeps the preview where it was, without a flash", 2)
    t.repo.jj("describe", "-r", change, "-m", "renamed outside")
    a.wait(lambda s: any("renamed outside" in r for r in graph(s)), "the new description is in the graph")
    a.hold(lambda s: preview(s) == before, "the reload keeps the preview where it was", 2)
    a.press("pageup", "pageup", "pageup")
    a.follow(change)
    expect(preview(a.s)[0] == "renamed outside", "the reloaded preview has the old description")


# ---- refresh

@check("refresh-describe", "a description changed outside shows in the graph and the preview; the selection stays on the change")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    a.press("j", "j")
    a.follow(order[2])
    for change, text in ((order[2], "described outside"), (order[1], "another outside")):
        t.repo.jj("describe", "-r", change, "-m", text)
        a.wait(lambda s: any(text in r for r in graph(s)), f"{text!r} in the graph")
        a.follow(order[2])
        commit = next(c for ch, c, _ in t.repo.order() if ch == order[2])
        a.wait(lambda s: "described outside" == preview(s)[0] and commit[:12] in "\n".join(preview(s)), "the preview has the new description and commit")
    expect(not error_shown(a.s), "an error is left")


@check("refresh-new", "jj new outside adds a revision on top; the selection stays on its change, the scroll on its row")
def _(t):
    a = t.start()
    old = t.repo.order()[0][0]
    t.repo.jj("new", "-m", "new outside")
    a.wait(lambda s: any("new outside" in r for r in graph(s)), "the new revision")
    a.follow(old)
    a.press("k")
    a.follow(t.repo.order()[0][0])


@check("refresh-bookmark", "a bookmark created outside shows on its revision's row, and goes when deleted")
def _(t):
    a = t.start()
    change = t.repo.order()[2][0]
    on_row = lambda s: any(change[:8] in r and "[e2e-mark" in r for r in graph(s))
    t.repo.jj("bookmark", "create", "e2e-mark", "-r", change)
    a.wait(on_row, "the bookmark's label")
    t.repo.jj("bookmark", "delete", "e2e-mark")
    a.wait(lambda s: "e2e-mark" not in s.text(), "the label is gone")


@check("refresh-abandon-undo", "abandoning the selected revision outside selects the one now on its row; undo brings it back")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    a.press("j", "j", "j")
    a.follow(order[3])
    t.repo.jj("abandon", order[3])
    a.wait(lambda s: order[3][:8] not in "\n".join(graph(s)), "the abandoned revision is gone")
    after = [c for c, _, _ in t.repo.order()]
    a.follow(after[3])
    t.repo.jj("undo")
    a.wait(lambda s: order[3][:8] in "\n".join(graph(s)), "undo brings the revision back")
    a.follow(after[3])
    expect(count(a.s) == len(order) and not error_shown(a.s), "wrong count or an error after undo")


@check("refresh-edit-input", "a file edited outside shows within seconds of the first key after 2 s without input", alone=True)
def _(t):
    a = t.start()
    wc = t.repo.order()[0][0]
    a.p.pump(2.6)
    (t.path / "edited.txt").write_text("edited outside\n")
    a.press("k")
    a.wait(lambda s: "edited.txt" in "\n".join(preview(s)), "the edited file in the preview", 8)
    a.follow(wc)


@check("refresh-edit-idle", "a file edited outside shows without any input within about 30 s")
def _(t):
    a = t.start()
    (t.path / "edited.txt").write_text("edited outside\n")
    a.wait(lambda s: "edited.txt" in "\n".join(preview(s)), "the edited file in the preview", 45)


@check("refresh-storm", "30 quick jj commands from outside while keys are pressed: no crash, no error left, final state right", alone=True)
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    mutable = order[:9]
    a = t.start((200, 240))

    created = set()

    def outside(n):
        for i in range(n, 30, 5):
            args = ("describe", "-r", mutable[i % 9], "-m", f"storm {i}") if i % 3 == 2 else ("bookmark", "create", f"s{i:02d}", "-r", mutable[i % 9])
            for _ in range(5):  # jj gives up when another one holds the Git lock, and for good once the change is divergent
                if subprocess.run(["jj", *args], cwd=t.path, env=t.repo.env, stdin=subprocess.DEVNULL, capture_output=True).returncode == 0:
                    if args[0] == "bookmark":
                        created.add(args[2])
                    break
    threads = [threading.Thread(target=outside, args=(n,)) for n in range(5)]
    for th in threads:
        th.start()
    n = 0
    while any(th.is_alive() for th in threads):
        a.press("jjjkkjk"[n % 7])
        a.p.pump(0.03)
        n += 1
    a.alive()
    t.repo.jj("status")  # merges the operations that ran at the same time
    marks = re.findall(r"\bs\d\d\b", t.repo.read("bookmark", "list"))
    expect(len(created) >= 5 and set(marks) == created, f"jj created {sorted(created)} but lists {sorted(set(marks))}")
    # Concurrent commands leave divergent changes and conflicted bookmarks, so a new start is the reference for the rows.
    want = [r.strip("▌ ") for r in graph(t.start((200, 240)).s)]
    expect(all(f"[{m}" in "\n".join(want) for m in marks) and all(c[:8] in "\n".join(want) for c, _, _ in t.repo.order()), "a new start lacks a bookmark or a change")
    a.wait(lambda s: not error_shown(s) and [r.strip("▌ ") for r in graph(s)] == want, "the graph of a new start, without an error", 20)
    a.press("j", "k")
    a.wait(lambda s: previewed(s).startswith(selected(s) or "-"), "the preview shows the selection")


@check("refresh-broken-repo", "a repository that becomes invalid shows an error; once restored the error goes and refreshing works", alone=True)
def _(t):
    a = t.start()
    (t.path / ".jj").rename(t.path / "gone")
    a.wait(error_shown, "an error in the status message", 15)
    a.alive()
    expect(selected(a.s), "the graph was cleared")
    (t.path / "gone").rename(t.path / ".jj")
    a.wait(lambda s: not error_shown(s), "the error goes away", 15)
    t.repo.jj("describe", "-m", "back again")
    a.wait(lambda s: any("back again" in r for r in graph(s)), "refreshes work again")


# ---- side effects

BROWSING = ["j", "j", "k", "down", "up", "tab", "j", "k", "pagedown", "pageup", "end", "home", "tab", "p", "tab", "p", "ctrl+r", "?", "j", "esc",
            "?", "?", "home", "end", "@", "ctrl+l", "j", "j", "j", "pagedown", "ctrl+r"]


def browse(t, a, seconds):
    """All the contract's keys but D, over and over."""
    keys = BROWSING + (["G", "G"] if t.app.startswith("blood") else [])
    end, n = time.time() + seconds, 0
    while time.time() < end:
        a.press(keys[n % len(keys)])
        a.p.pump(0.06)
        n += 1
    while n % len(keys):  # stop with help closed and the preview shown
        a.press(keys[n % len(keys)])
        a.p.pump(0.06)
        n += 1
    a.p.settle()
    a.alive()


def own_xdg(t):
    """Private XDG directories that start with what the fixture's have, so new files in them can be seen."""
    env, old = {}, fixtures.env(t.fixture)
    for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR"):
        env[var] = str(t.tmp / "xdg" / var)
        if var in old and Path(old[var]).is_dir():
            shutil.copytree(old[var], env[var])
        else:
            Path(env[var]).mkdir(parents=True, mode=0o700)
    t.repo.env.update(env)
    t.repo.jj("status")  # jj keeps its own per-repository files in these
    return env


def files_under(path):
    return sorted(str(p.relative_to(path)) for p in Path(path).rglob("*"))


@check("side-effects-clean", "browsing a clean working copy leaves operations, commits, Git refs, files, locks and XDG directories alone")
def _(t):
    env = own_xdg(t)
    before, xdg = t.repo.state(), files_under(t.tmp / "xdg")
    a = t.start(env=env)
    browse(t, a, 8)
    a.quit()
    t.nothing_left()
    after = t.repo.state()
    for k in before:
        expect(after[k] == before[k], f"{k} changed from {before[k]!r} to {after[k]!r}")
    # All the original leaves here is the empty cache directories of its syntax highlighter.
    new = [f for f in files_under(t.tmp / "xdg") if f not in xdg and not re.fullmatch("XDG_DATA_HOME/opentui(/tree-sitter(/languages|/queries)?)?", f)]
    expect(not new, f"new files in the XDG directories: {new}")


# Operations the original makes: one snapshot for the edit found at the start, one for the edit made while it ran.
DIRTY_OPS = (1, 1)


@check("side-effects-dirty", "each edit of the working copy makes exactly one operation, however long one browses")
def _(t):
    ops = len(t.repo.ops())
    (t.path / "dirty.txt").write_text("dirty before the start\n")
    a = t.start()
    browse(t, a, 5)
    first = len(t.repo.ops())
    a.p.pump(2.5)
    (t.path / "dirty.txt").write_text("dirty again\n")
    a.press("ctrl+r")
    browse(t, a, 5)
    a.quit()
    t.nothing_left()
    made = (first - ops, len(t.repo.ops()) - first)
    expect(made == DIRTY_OPS, f"operations made: {made}, the original makes {DIRTY_OPS}")


# ---- the description editor

READY = "EDITOR READY"
PROBE = f"""
import json, os, sys, termios
a = termios.tcgetattr(0)
print("\\r\\n{READY}", flush=True)
line = input()
json.dump(dict(size=list(os.get_terminal_size(0)), iflag=a[0], oflag=a[1], lflag=a[3], front=os.tcgetpgrp(0) == os.getpgrp(), line=line), open(OUT, "w"))
open(sys.argv[1], "w").write(line + "\\n")
"""


def main_screen(s):
    return s.alt is None and not modes_on(s) - {7, 12, 25} and s.modes.get(25, True) and s.kitty == 0


class Handoff:
    """Selects the second revision, presses D, and afterwards checks that the app has the terminal back."""

    def __init__(self, t, body, shell="/bin/sh", env=None, size=WIDE):
        self.t, self.change = t, t.repo.order()[1][0]
        self.before, self.ops = t.repo.subject(self.change), t.repo.ops()
        self.a = t.start(size, env=env or {"JJ_EDITOR": t.script("editor", body, shell)})
        self.a.press("j")
        self.a.follow(self.change)
        self.a.p.settle()
        self.modes, self.kitty = modes_on(self.a.s), self.a.s.kitty
        self.termios = termios.tcgetattr(self.a.p.slave)
        self.a.press("D")

    def editing(self):
        self.a.wait(lambda s: s.alt is None and READY in s.text(), "the editor on the main screen")
        expect(main_screen(self.a.s), f"the editor starts with modes {sorted(modes_on(self.a.s))}, kitty {self.a.s.kitty}")

    def back(self, seconds=10):
        a, s = self.a, self.a.s
        a.wait(lambda s: s.alt is not None and apps.ready(s) and "Opening" not in s.lines()[1], "the app is back", seconds)
        a.follow(self.change)
        a.p.settle()
        expect(modes_on(s) == self.modes and s.kitty == self.kitty, f"modes {sorted(modes_on(s))}, kitty {s.kitty}; before the editor {sorted(self.modes)}, {self.kitty}")
        expect(termios.tcgetattr(a.p.slave) == self.termios, "termios isn't what it was before the editor")

    def keys_work(self):
        self.a.press("j", "k", "j")
        self.a.follow(self.t.repo.order()[2][0])
        self.a.press("?")
        self.a.wait(help_shown, "help opens after the editor")
        self.a.press("esc")
        self.a.wait(lambda s: not help_shown(s), "help closes after the editor")
        self.a.quit()
        self.t.nothing_left()

    def unchanged(self):
        expect(self.t.repo.subject(self.change) == self.before and self.t.repo.ops() == self.ops, "the repository changed")


@check("editor-success", "D edits the description with $JJ_EDITOR: the new text shows, the selection stays, keys work")
def _(t):
    h = Handoff(t, 'printf "edited subject\\n\\nedited body\\n" > "$1"')
    h.a.wait(lambda s: any("edited subject" in r for r in graph(s)), "the new description in the graph")
    h.back()
    expect(preview(h.a.s)[:3] == ["edited subject", "", "edited body"], "the preview lacks the new description")
    expect(t.repo.subject(h.change) == "edited subject\n\nedited body", "jj has another description")
    expect(not error_shown(h.a.s), "an error is shown")
    h.keys_work()


@check("editor-config", "D uses jj's ui.editor, with its arguments")
def _(t):
    editor = t.script("my editor", 'printf "%s\\n" "$1 by config" > "$2"')
    h = Handoff(t, "", env={**t.config(f'ui.editor = ["{editor}", "written"]\n'), "VISUAL": "false", "EDITOR": "false"})
    h.a.wait(lambda s: any("written by config" in r for r in graph(s)), "the new description in the graph")
    h.back()
    h.keys_work()


@check("editor-terminal", "the editor gets the main screen, a cooked terminal with echo, the real size and every key typed")
def _(t):
    out = t.tmp / "probe.json"
    h = Handoff(t, f"OUT = {str(out)!r}\n{PROBE}", sys.executable, size=(130, 37))
    h.editing()
    h.a.write("jjq?D typed")
    h.a.wait(lambda s: "jjq?D typed" in s.text(), "the typed text is echoed")
    h.a.p.pump(1)
    h.a.write("\x7f\x7fEND\r")
    h.back()
    got = json.loads(out.read_text())
    expect(got["line"] == "jjq?D typEND", f"the editor read {got['line']!r}")
    expect(got["size"] == [130, 37], f"the editor saw the size {got['size']}")
    expect(got["front"], "the editor isn't in the terminal's foreground process group")
    want = h.a.p.termios0
    expect([got["iflag"], got["oflag"], got["lflag"]] == [want[0], want[1], want[3]], "the editor's termios isn't the terminal's original one")
    expect(t.repo.subject(h.change) == "jjq?D typEND", "jj has another description")
    h.keys_work()


@check("editor-resize", "a terminal resized while the editor runs: the app comes back at the new size")
def _(t):
    h = Handoff(t, f'printf "\\r\\n{READY}\\n"; read x; stty size > "{t.tmp}/size"')
    h.editing()
    h.a.resize(*MID)
    h.a.p.pump(0.3)
    h.a.write("\n")
    h.back()
    expect((t.tmp / "size").read_text().split() == ["30", "100"], "the editor didn't see the new size")
    s = h.a.s
    expect(s.cells[2][s.cols - 1][0] == "┐" and s.cells[max(pane_rows(s)) + 1][s.cols - 1][0] == "┘", "the panes don't fill the new size")
    h.keys_work()


@check("editor-fails", "an editor that exits 1: an error is shown, the repository is unchanged, keys work")
def _(t):
    h = Handoff(t, "exit 1")
    h.a.wait(error_shown, "an error in the status message")
    h.back()
    expect(error_shown(h.a.s), "the error is gone when the app is back")
    h.unchanged()
    h.keys_work()


@check("editor-unchanged", "an editor that leaves the text alone: no error, no new operation")
def _(t):
    h = Handoff(t, f'printf "\\r\\n{READY}\\n"')
    h.a.wait(lambda s: s.alt is None, "the terminal is handed over")
    h.back()
    expect(not error_shown(h.a.s), "an error is shown")
    h.unchanged()
    h.keys_work()


@check("editor-ctrl-c", "Ctrl+C typed in the editor kills the editor, not the app, which takes the terminal back")
def _(t):
    h = Handoff(t, f'printf "\\r\\n{READY}\\n"; exec sleep 60')
    h.editing()
    h.a.write("\x03")
    h.back()
    h.a.alive()
    expect(error_shown(h.a.s), "no error is shown")
    h.unchanged()
    h.keys_work()


@check("editor-slow", "an editor that takes 5 s keeps the terminal to itself all the while")
def _(t):
    h = Handoff(t, f'printf "\\r\\n{READY}\\n"; sleep 5; echo "slow edit" > "$1"')
    h.editing()
    h.a.p.settle()
    n = h.a.p.bytes_out
    h.a.p.pump(4)
    expect(h.a.p.bytes_out == n and h.a.s.alt is None, f"the app wrote {h.a.p.bytes_out - n} bytes while the editor ran")
    h.back()
    expect(t.repo.subject(h.change) == "slow edit", "the edit was lost")
    h.keys_work()


@check("editor-immutable", "D on an immutable revision: jj refuses, the editor never runs, the error is shown")
def _(t):
    change = t.repo.order()[1][0]
    env = {**t.config(f'revset-aliases."immutable_heads()" = "{change}"\n'), "JJ_EDITOR": t.script("editor", f'touch "{t.tmp}/ran"; echo no > "$1"')}
    t.repo.env.update(env)  # the default revset depends on what's immutable
    h = Handoff(t, "", env=env)
    h.a.wait(error_shown, "an error in the status message")
    h.back()
    expect(not (t.tmp / "ran").exists(), "the editor ran")
    h.unchanged()
    h.keys_work()


@check("editor-twice", "D works again after an editor that failed")
def _(t):
    h = Handoff(t, f'if [ -e "{t.tmp}/once" ]; then echo "second time" > "$1"; else touch "{t.tmp}/once"; exit 1; fi')
    h.a.wait(error_shown, "an error in the status message")
    h.back()
    h.a.press("D")
    h.a.wait(lambda s: any("second time" in r for r in graph(s)), "the second edit in the graph")
    h.back()
    expect(not error_shown(h.a.s), "the first error is still shown")
    h.keys_work()


@check("describe-joiners", "editing another line preserves the exact bytes of families, modifiers and variation selectors")
def _(t):
    text = "family 👨‍👩‍👧‍👦 · 👩🏽‍💻 · ✈️ ✈︎ 👍🏿\n\nlast"
    t.repo.jj("describe", "@", "-m", text)
    change = t.repo.order()[0][0]
    before = described(t, change).encode()
    expect(before == (text + "\n").encode(), "the fixture lost bytes")
    a = t.start()
    describe(t, a, change)
    a.write(" edited")
    a.wait(lambda s: "last edited" in inside(s), "edit on the other line")
    a.press("ctrl+s")
    a.wait(lambda s: browsing(s) and "Saved" in message(s), "confirmation", 20)
    got = described(t, change).encode()
    expect(got == before[:-1] + b" edited\n", f"stored bytes: {got!r}")


def thumb(track, start, end, label, errors):
    # A lower half in the first row doesn't touch the top. The reverse holds at the bottom.
    edges = track[0] in ("█", "▀"), track[-1] in ("█", "▄")
    if not set(track).intersection("█▀▄") or edges != (start, end):
        early = not start and not end and edges in ((True, False), (False, True))
        errors.append((early, f"{label}: {''.join(track)!r} touches {edges}, expected {(start, end)}"))


def check_endpoints(errors):
    if errors:
        why = "; ".join(reason for _, reason in errors)
        # Only early contact is deferred. A missing thumb or a wrong actual endpoint still fails.
        if all(early for early, _ in errors):
            raise KnownBatchOne(why)
        raise Fail(why)


def check_bar(a, view):
    errors = []
    def read(label, start=False, end=False):
        a.p.settle(0.3)
        s = a.s
        rows, x = pane_rows(s), s.cols - 2
        if view == "graph":
            x = divider(s) - 1
        if view == "files":
            x = divider(s) - 2
            rows = [y for y in rows if "many/file" in cut(s, y, 1, x)]
            expect(len(rows) >= 3, "files missing")
        thumb([s.cells[y][x][0] for y in rows], start, end, label, errors)
        if view == "files":
            return [int(re.search(r"many/file(\d+)", s.lines()[y])[1]) for y in rows]
        return graph(s) if view == "graph" else preview(s)

    first = read("start", True)
    if view == "files":
        a.press(*["j"] * len(first))
        second = read("one down")
        a.press(*["j"] * 60)
        last = read("last", False, True)
        a.press(*["k"] * len(first))
        prior = read("one up")
        expect((first[0], second[0], last[-1], prior[-1]) == (1, 2, 60, 59), f"rows {first}, {second}, {last}, {prior}")
    elif view == "graph":
        a.press(*["j"] * (len(first)//2))
        down = read("one down")
        body = lambda rows: [row[3:] for row in rows]
        expect(body(first[1:]) == body(down[:-1]) and first != down, "graph didn't advance one row")
        a.press("j")
        second = read("scroll")
        a.press("end")
        last = read("End", False, True)
        expect(first[0][3:] != second[0][3:] and a.t.repo.order()[-1][0][:8] in "\n".join(last), "graph didn't scroll to last revision")
    else:
        expect("scroll sample" in " ".join(first), f"missing subject: {first[:3]}")
        a.press("j")
        second = read("Home j")
        expect(first[1:] == second[:-1] and first != second, "j didn't advance one row")
        a.press("end")
        a.wait(lambda s: "end-last" in s.text(), "last line", 35)
        last = read("End", False, True)
        a.press("k")
        prior = read("End k")
        expect(last[:-1] == prior[1:] and prior != last, "k didn't go back one row")
    return errors


def preview_bar(t, size, count, width):
    lines = [f"row {i:05} " + "wrapped " * width + f"end{i:05}\n" for i in range(count)]
    (t.path / "zz-rows.txt").write_text("".join(lines) + "end-last\n")
    t.repo.jj("commit", "-m", "scroll sample")
    a = t.start()
    a.press("j")
    a.follow(t.repo.order()[1][0], 40)
    a.wait(lambda s: "diff --git" in s.text(), "the diff", 40)
    a.resize(*size)
    a.press("tab", "home")
    errors = check_bar(a, "preview")
    check_endpoints(errors)


for _kind, _size, _count, _width in (("short", (100, 24), 22, 0), ("wrapped", (80, 16), 34, 9), ("long", (80, 16), 5000, 7)):
    check("bar-preview-" + _kind, "the preview thumb reaches either edge precisely with the content, including one row from it",
          slow=_kind == "long")(lambda t, size=_size, count=_count, width=_width: preview_bar(t, size, count, width))


@check("bar-graph", "the graph thumb leaves the top as the graph scrolls and reaches the bottom at End", fixture="large")
def _(t):
    a = t.start((100, 24))
    errors = check_bar(a, "graph")
    # With an odd height, revealing the last heading leaves just its subject below the pane.
    a.quit()
    a = t.start((100, 23))
    a.press(*["j"] * 210)
    a.p.settle(0.5)
    before = graph(a.s)
    track = [a.s.cells[y][divider(a.s) - 1][0] for y in pane_rows(a.s)]
    thumb(track, False, False, "one above End", errors)
    a.press("end")
    a.p.settle(0.4)
    after = graph(a.s)
    expect(before[1:] == after[:-1] and before != after, "End didn't advance one row")
    thumb([a.s.cells[y][divider(a.s) - 1][0] for y in pane_rows(a.s)], False, True, "odd End", errors)
    check_endpoints(errors)


@check("bar-files", "the inner list thumb reaches the ends exactly with the first and last files", fixture="files")
def _(t):
    a = t.start((100, 24))
    open_files(t, a, subject(t, "files: sixty"))
    errors = check_bar(a, "files")
    check_endpoints(errors)


@check("bar-review", "the wrapped review thumb reaches each edge only on the corresponding page")
def _(t):
    a = t.start()
    order = [c for c, _, _ in t.repo.order()]
    choose(t, a, order[4], scope=True)
    cursor(t, a, order[8])
    preview_it(a)
    a.resize(80, 16)
    a.p.settle(0.4)
    pages, errors = [], []
    for _ in range(100):
        o = overlay(a.s)
        expect(o is not None, "review vanished")
        if pages and pages[-1][0] == review(a.s):
            break
        x = next(x for x in range(o[3], a.s.cols) if a.s.cells[o[2]][x][0] == "┐")
        pages.append((review(a.s), [a.s.cells[y][x-1][0] for y in range(o[2]+4, o[2]+len(o[1]))]))
        a.press("pagedown")
        a.p.settle(0.25)
    else:
        raise Fail("never reached the last page")
    expect(len(pages) > 1, "review did not scroll")
    for i, (_, track) in enumerate(pages):
        thumb(track, i == 0, i == len(pages)-1, f"page {i+1}", errors)
    check_endpoints(errors)

@check("bar-review-long", "a review above 256 KiB reaches its bottom exactly on the last page", slow=True)
def _(t):
    # Supply only the long body of `jj op show`; the repository, operation ID and inverse are real.
    body = t.tmp / "long-review"
    body.write_text("".join(f"{i:05} " + "wide " * 28 + "\n" for i in range(2000)) + "review-end\n")
    expect(body.stat().st_size > 256 * 1024, "review is too short")
    env = t.fake_jj(f'case "$args" in *" op show "*" --git -p "*) cat "{body}"; exit 0;; esac')
    t.repo.jj("describe", "@", "-m", "review to undo")
    a = t.start(env=env)
    a.press("u")
    review_it(a, "Undo preview")
    a.wait(lambda s: "00000 wide" in s.text(), "first numbered row")
    errors = []

    def check_page(label, start=False, end=False):
        a.p.settle(0.35)
        _, rows, y, x = overlay(a.s)
        right = next(i for i in range(x, a.s.cols) if a.s.cells[y][i][0] == "┐")
        thumb([a.s.cells[i][right - 1][0] for i in range(y + 2, y + len(rows))], start, end, label, errors)

    check_page("first", start=True)
    a.press("pagedown")
    a.wait(lambda s: "00000 wide" not in s.text(), "second page")
    check_page("second")
    a.press(*["pagedown"] * 200)
    a.wait(lambda s: "review-end" in s.text(), "last numbered page", 45)
    check_page("last", end=True)
    a.press("pageup")
    a.wait(lambda s: "review-end" not in s.text(), "previous page")
    check_page("previous")
    check_endpoints(errors)

# ---- leaving

def leaves(t, how, restore=True):
    """The app is gone 2 s after how(app), with nothing left behind. Notes the exit status."""
    a = t.start()
    a.press("j")
    a.p.settle()
    at = time.time()
    how(a)
    while a.p.alive() and time.time() - at < 5:
        a.p.pump(0.02) if restore else time.sleep(0.02)
    took = time.time() - at
    expect(not a.p.alive(), "still running after 5 s")
    t.notes.append(f"exit status {a.p.status} after {took:.2f} s")
    expect(took < 2, f"took {took:.1f} s to exit")
    if restore:
        a.p.pump(0.1)
        a.restored()
    t.nothing_left()


for _name, _sig in (("sigterm", signal.SIGTERM), ("sigint", signal.SIGINT), ("sighup", signal.SIGHUP)):
    check(f"exit-{_name}", f"{_name.upper()} from outside: exits within 2 s with the terminal restored and no process left", alone=True)(
        lambda t, sig=_sig: leaves(t, lambda a: (a.log.append(sig.name), a.p.kill(sig))))
for _name in ("q", "ctrl+c"):
    check(f"exit-{_name}", f"{_name} exits within 2 s with the terminal restored and no process left", alone=True)(
        lambda t, k=_name: leaves(t, lambda a: a.press(k)))


@check("exit-closed-pty", "closing the terminal ends the app within 2 s, with no process left", alone=True)
def _(t):
    def close(a):
        a.log.append("close the pty")
        os.close(a.p.fd)
        a.p.fd = os.open("/dev/null", os.O_RDWR)
    leaves(t, close, restore=False)


# ---- sizes

SIZES = [(200, 60), (150, 40), (80, 24), (60, 15), (40, 10), (20, 5), (10, 3), (2, 1), (1, 1), (150, 40)]


def quiet(t, a):
    """No output and no running jj for a while; tiny screens show nothing else to wait for."""
    end = time.time() + 15
    while time.time() < end:
        n = a.p.bytes_out
        a.p.pump(0.6)
        if a.p.bytes_out == n and n and not any(c == "jj" for c in apps.children(a.p.main_pid).values()):
            return
    raise Fail("never settles")


def fresh(t, size, keys=("j", "j"), then=()):
    """The screen of a new start at this size, after these keys and then each group of keys in `then`."""
    a = t.start(size, wait=False)
    a.wait(lambda s: s.alt is not None, "the alternate screen")
    quiet(t, a)
    for group in (keys, *then):
        a.press(*group)
        quiet(t, a)
    if then == REVIEWING and size[0] >= 20 and size[1] >= 5:
        # The helper can be preparing a review without a jj child or terminal output.
        a.wait(lambda s: "┌─ Review before" in s.text(), f"fresh review at {size}", 20)
        quiet(t, a)
    a.alive()
    want = picture(a.s)
    a.quit("ctrl+c" if then else "q")
    return want


def same(a, want, what, text_only=False):
    got = picture(a.s)
    if text_only:
        got, want = ([[(c[0],) for c in row] for row in p] for p in (got, want))
    if got != want:
        y, x = next((y, x) for y, row in enumerate(want) for x, c in enumerate(row) if got[y][x] != c)
        line = lambda p: "".join(c[0] for c in p[y])
        raise Fail(f"{what} differs from a fresh start, first at row {y} column {x}: {got[y][x]} instead of {want[y][x]}\n  got   {line(got)}\n  fresh {line(want)}")


@check("size-start", "starts, takes keys and quits at every size from 200x60 down to 1x1")
def _(t):
    for size in SIZES[:-1]:
        fresh(t, size)
    t.nothing_left()


@check("size-resize", "resized step by step, the screen at each size equals a fresh start at that size")
def _(t):
    a = t.start()
    a.press("j", "k")  # as in the fresh starts, where the first key may come before the graph
    a.p.settle()
    for size in SIZES:
        want = fresh(t, size, ("j", "k"))
        a.resize(*size)
        quiet(t, a)
        a.alive()
        same(a, want, f"{size[0]}x{size[1]}")
    a.quit()


@check("size-keeps-selection", "a revision further down stays selected and in view when the terminal gets smaller",
       known_ts="a resize doesn't scroll the graph, so the selection can end up below its last row until the next move")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    a.press(*["j"] * 8)
    a.follow(order[8])
    a.resize(100, 14)
    a.wait(lambda s: s.cells[2][s.cols - 1][0] == "┐", "the panes at the new size")
    a.wait(lambda s: order[8].startswith(selected(s) or "-"), "the selected row is in view", 3)


@check("size-resize-fast", "resized through all sizes within milliseconds, the last size is drawn as after a fresh start", alone=True)
def _(t):
    # On the first row: the port scrolls to keep the selection in view at a tiny size, and stays scrolled after it.
    a = t.start()
    a.press("j", "k")
    a.follow(t.repo.order()[0][0])
    for pause in (0, 0.005, 0.04):
        for last in (SMALL, WIDE):
            for size in [*SIZES, last]:
                a.resize(*size)
                a.p.pump(pause)
            quiet(t, a)
            a.alive()
            same(a, fresh(t, last, ("j", "k")), f"{last[0]}x{last[1]} after a burst of resizes with {pause * 1000:.0f} ms between")
    a.press("j")
    a.follow(t.repo.order()[1][0])


# ---- start-up

def refuses(t, args, message, env=None, status=1, seconds=10):
    """Exits with a message on the normal screen."""
    a = t.launch(args, env=env)
    a.log.append("start with " + " ".join(args))
    got = a.p.wait(seconds)
    expect(got is not None, f"still running after {seconds} s with {args}")
    a.p.pump(0.1)
    text = " ".join(a.s.text().split())
    expect(got == 0 if status == 0 else got not in (0, None) and got > 0, f"exit status {got} with {args}")
    expect(re.search(message, text, re.I), f"no message like /{message}/ with {args}")
    expect("Traceback" not in text and "    at " not in a.s.text(), "a stack trace instead of a message")
    a.restored()
    t.notes.append(f"{got}: {text[:90]}")
    t.nothing_left()


@check("start-not-a-repo", "a directory that isn't a repository: a message and a failing exit status")
def _(t):
    plain = t.tmp / "plain"
    plain.mkdir()
    refuses(t, [str(plain)], "no jj repo")


@check("start-missing-path", "a path that doesn't exist: a message and a failing exit status")
def _(t):
    refuses(t, [str(t.tmp / "missing")], "no such file|not found|does ?n.t exist|does not exist|missing")


@check("start-file-path", "a file instead of a directory: a message and a failing exit status")
def _(t):
    f = t.tmp / "a-file"
    f.write_text("text\n")
    refuses(t, [str(f)], "not a directory|ENOTDIR|a-file")


@check("start-two-paths", "two paths: a message and a failing exit status")
def _(t):
    refuses(t, [str(t.path), str(t.path)], "at most one|too many|one repository|usage")


@check("start-unknown-option", "an unknown option: a message naming it and a failing exit status")
def _(t):
    refuses(t, ["--no-such-option", str(t.path)], "no-such-option")


@check("start-help", "--help prints the usage and exits 0, without needing a repository or jj")
def _(t):
    (t.tmp / "empty-bin").mkdir()
    for flag in ("--help", "-h"):
        refuses(t, [flag], "usage", {"PATH": str(t.tmp / "empty-bin")}, status=0)


@check("start-no-jj", "jj missing from PATH: a message that jj isn't installed")
def _(t):
    (t.tmp / "empty-bin").mkdir()
    refuses(t, [str(t.path)], "jj is not installed|jj.*(not found|not on)", {"PATH": str(t.tmp / "empty-bin")})


@check("start-old-jj", "a jj older than 0.47.0 is refused, naming both versions; 0.47.0 itself is accepted")
def _(t):
    version = lambda v: t.fake_jj(f'case "$args" in *" --version "*) echo "jj {v}"; exit 0;; esac')
    for old in ("0.46.0", "0.9.9"):
        refuses(t, [str(t.path)], rf"{re.escape(old)}.*0\.47\.0", version(old))
    for new in ("0.47.0", "0.100.0", "1.0.0-abcdef"):
        t.start(env=version(new)).quit()


@check("start-odd-version", "a jj whose version can't be read, such as a custom build, is let through")
def _(t):
    for body in ('echo "?? garbage \x1b[31m"; exit 0', "exit 0", "echo broken >&2; exit 3"):
        a = t.start(env=t.fake_jj(f'case "$args" in *" --version "*) {body};; esac'))
        a.press("j")
        a.follow(t.repo.order()[1][0])
        a.quit()


@check("start-log-fails", "a jj that fails on log: its error is shown, the app stays up and quits normally", cli_only=True)
def _(t):
    a = t.start(env=t.fake_jj('case "$args" in *" log "*) case "$args" in *" op "*) ;; *) echo "Error: boom from log" >&2; exit 1;; esac;; esac'), wait=False)
    a.wait(lambda s: "boom from log" in s.lines()[1], "jj's error in the status message")
    a.press("j", "k", "tab", "@", "pagedown")
    a.p.settle()
    a.alive()
    a.quit()
    t.nothing_left()


@check("start-log-hangs", "a jj log that hangs is stopped after 30 s with an error, and leaves no process", slow=True, cli_only=True)
def _(t):
    a = t.start(env=t.fake_jj('case "$args" in *" log "*) case "$args" in *" op "*) ;; *) sleep 600; exit 1;; esac;; esac'), wait=False)
    a.wait(lambda s: s.alt is not None and "Loading" in s.text(), "a loading screen")
    a.wait(lambda s: "exceeded 30 seconds" in s.lines()[1], "an error that jj was stopped", 40)
    a.quit()
    t.nothing_left(5)


@check("start-subdirectory", "a subdirectory opens the repository's root")
def _(t):
    sub = t.path / "some" / "where"
    sub.mkdir(parents=True)
    a = t.start(path=sub)
    a.follow(t.repo.order()[0][0])
    expect(a.s.lines()[0].endswith(shown_path(t.path)), f"the header shows {a.s.lines()[0]!r}")


@check("start-symlink", "a symlinked path opens the repository under the root jj reports")
def _(t):
    link = t.tmp / "link"
    link.symlink_to(t.path)
    root = subprocess.run(["jj", "root"], cwd=link, env=t.repo.env, capture_output=True, text=True).stdout.strip()
    a = t.start(path=link)
    a.follow(t.repo.order()[0][0])
    expect(a.s.lines()[0].endswith(shown_path(root)), f"the header shows {a.s.lines()[0]!r}, jj root says {root}")


@check("start-empty-repo", "a new, empty repository shows its working copy and the root, and takes keys", fixture="empty")
def _(t):
    order = t.repo.order()
    a = t.start()
    for i, (change, _, _) in enumerate(order):
        if i:
            a.press("j")
        a.follow(change)
        expect("Empty change. No file differences." in a.s.text(), "the preview doesn't say the change is empty")
    expect(count(a.s) == len(order), f"{count(a.s)} revisions instead of {len(order)}")
    a.press("j", "@", "tab", "j", "pagedown", "p", "p")
    a.p.settle()
    a.quit()


@check("start-config-revset", "the graph starts with the configured revsets.log", fixture="config-revset")
def _(t):
    revset = t.repo.read("config", "get", "revsets.log").strip()
    order = t.repo.order()
    a = t.start()
    expect(f"revset: {revset}  ·  {len(order)} revisions" in a.s.lines()[1], f"row 1 is {a.s.lines()[1]!r}, expected {revset!r} and {len(order)}")
    a.press(*["j"] * len(order))
    a.follow(order[-1][0])


@check("start-read-only", "a repository without write permission: an error is shown, no hang, q quits")
def _(t):
    t.locked = True
    subprocess.run(["chmod", "-R", "a-w", str(t.path)], check=True)
    a = t.start(wait=False)
    a.wait(lambda s: s.alt is not None and error_shown(s), "an error in the status message", 20)
    a.press("j", "tab")
    a.p.settle()
    a.alive()
    a.quit()
    t.nothing_left()


# ---- rebase and undo: reading the modes

TALL = (150, 84)  # a whole review fits, so nothing hides below its edge
TARGETS = ("onto", "before", "after", "between")
TITLES = {"onto": "Rebase: choose destination", "before": "Rebase: insert before", "after": "Rebase: insert after", "between": "Rebase between: after"}
NAMES = {"onto": "onto", "before": "insert before", "after": "insert after", "between": "between two revisions"}


def choosing(s):
    return s.rows > 4 and s.lines()[2].startswith("Rebase from ●") and not covered(s)


def browsing(s):
    return s.rows > 4 and s.cells[2][0][0] == "┌" and "─ Revisions ─" in s.lines()[2] and not covered(s)


def covered(s):
    """Something with a frame of its own lies over the panes: a review, help, or one of the original's menus."""
    return sum(c[0] == "┌" for row in s.cells for c in row) > 1


def hint(s):
    return s.lines()[2:4]


def pane_title(s):
    return cut(s, top(s), 1, divider(s) or s.cols - 1).strip("─ ")


def message(s):
    """What the status line says to the right of the revset and the number of revisions."""
    m = re.search(r"\d+ revisions(?:  ·  \S+ load 200 more)?\s{2,}(\S.*)$", s.lines()[1])
    return m[1] if m else ""


def marked(s, mark="●"):
    """The IDs on the graph rows that start with this mark."""
    return {m[0] for r in graph(s) if r.startswith(mark) and (m := GRAPH_ID.search(r))}


def review(s):
    """The review's rows, its title first, or [] while there is none. The scrollbar is cut off."""
    for y in range(s.rows):
        chars = [c[0] or "\0" for c in s.cells[y]]
        x = "".join(chars).find("┌─ Review before")
        if x >= 0:
            right = chars.index("┐", x)
            end = next((n for n in range(y + 1, s.rows) if s.cells[n][x][0] == "└"), s.rows)
            return [cut(s, y, x, right).strip("┌─ ")] + [re.sub(r" *[█▀▄]?$", "", cut(s, n, x + 1, right)) for n in range(y + 1, end)]
    return []


def trees(s):
    """The review's two graphs as rows of text, without their frames."""
    rows = review(s)
    at = next((i for i, r in enumerate(rows) if "─ Current tree ─" in r), None)
    if at is None:
        return [], []
    middle, sides = rows[at].index("┬"), ([], [])
    for r in rows[at + 1:]:
        if r.startswith("└"):
            return tuple(re.sub(r"\n+$", "", "\n".join(side)).split("\n") for side in sides)
        sides[0].append(r[1:middle].rstrip())
        sides[1].append(r[middle + 1:].removesuffix("│").rstrip())
    raise Fail("the trees have no bottom border: they don't fit the review")


def ids(rows, mark=""):
    """The change IDs in a review's graph, in order, or only those with this mark before them."""
    return [m[1] for r in rows if (m := re.search(rf"^[^\w(]*?{mark}{' ' if mark else ''}([k-z]{{8,}})(?: |$)", r))]


# ---- rebase and undo: the repository, and what jj itself makes of the same command

def changes_state(repo):
    """Every visible commit by change: parents, description, bookmarks, conflict and Git tree. No commit IDs, which hold the time."""
    out = repo.read("log", "--no-graph", "-r", "all()", "-T", 'change_id ++ "\\t" ++ parents.map(|p| p.change_id()).join(",") ++ "\\t" ++ json(description)'
                    ' ++ "\\t" ++ local_bookmarks ++ "\\t" ++ conflict ++ "\\t" ++ working_copies ++ "\\t" ++ commit_id ++ "\\n"')
    rows = [line.split("\t") for line in out.splitlines()]
    asked = "".join(f"{r[-1]}^{{tree}}\n" for r in rows)
    sizes = subprocess.run(["git", "cat-file", "--batch-check=%(objectname)"], cwd=repo.path, input=asked, capture_output=True, text=True).stdout.split("\n")
    return sorted((*r[:-1], "root" if set(r[-1]) == {"0"} else tree) for r, tree in zip(rows, sizes))


def twin(t, *args):
    """A copy of the repository in which jj ran this command. The app must reach the same state."""
    path = t.tmp / f"twin{len(list(t.tmp.glob('twin*')))}"
    shutil.copytree(t.path, path, symlinks=True)
    r = Repo(path, t.repo.env)
    r.jj(*args)
    return r


def conflicts(repo):
    return set(repo.read("log", "--no-graph", "-r", "conflicts()", "-T", 'change_id ++ "\\n"').split())


def commit(t, change):
    return t.repo.read("log", "--no-graph", "-r", change, "-T", "commit_id")


def descendants(t, change):
    return set(t.repo.read("log", "--no-graph", "-r", f"{change}::", "-T", 'change_id ++ "\\n"').split())


def drawn(repo, shown, moving=(), following=()):
    """The graph of these changes as jj draws it, with the review's template."""
    among = lambda group: f'"{" ".join(group)}".contains(change_id)' if group else "false"
    template = (f'if({among(moving)}, "● ", if({among(following)}, "↳ ", "")) ++ change_id.shortest(8) ++ " " ++ local_bookmarks.map(|b| "[" ++ b.name() ++ if(b.conflict(), "!") ++ "]").join(" ")'
                ' ++ if(conflict, " ! conflict") ++ "\\n" ++ coalesce(description.first_line(), "(no description)") ++ "\\n"')
    out = repo.read("log", "--config", "ui.log-word-wrap=false", "--limit", "40", "-r", " | ".join(shown), "-T", template)
    return [line.rstrip() for line in out.rstrip().split("\n")]


def grow(t):
    """main─A─B─C, B─D─E and main─X─Y with the working copy on Y. Each adds a file of its own, so nothing conflicts. {name: change ID}"""
    made = {"main": t.repo.read("log", "--no-graph", "-r", "main", "-T", "change_id")}
    for name, parent in (("A", "main"), ("B", "A"), ("C", "B"), ("D", "B"), ("E", "D"), ("X", "main"), ("Y", "X")):
        t.repo.jj("new", "-m", f"grown {name}", made[parent])
        (t.path / f"{name}.txt").write_text(f"file of {name}\n")
        t.repo.jj("status")
        made[name] = t.repo.read("log", "--no-graph", "-r", "@", "-T", "change_id")
    return made


def logged(t, body=""):
    """An environment whose jj logs every call, and a function that returns the calls that write to the visible repository."""
    log = t.tmp / "calls"
    log.touch()
    env = t.fake_jj(f"printf '%s\\n' \"$args\" >> {log}\n{body}")
    return env, lambda: [c.strip() for c in log.read_text().split("\n") if re.search(r" (rebase|undo|op(eration)? (revert|undo|restore)) ", c) and "--no-integrate-operation" not in c]


def on_write(action):
    """A fake jj's body that does this only for a command that really rebases or reverts, not for its preview."""
    return f'case "$args" in *" --no-integrate-operation "*) ;; *" rebase "*|*" op revert "*) {action};; esac'


# ---- rebase and undo: driving

def cursor(t, a, change):
    """Move the selection to this change with j and k."""
    order = [c for c, _, _ in t.repo.order()]
    here = next(i for i, c in enumerate(order) if c.startswith(selected(a.s) or "-"))
    steps = order.index(change) - here
    a.press(*["j" if steps > 0 else "k"] * abs(steps))
    a.follow(change)


def choose(t, a, source, target="onto", scope=False):
    """r on this change, then m and Tab to the target and scope."""
    cursor(t, a, source)
    a.press("r")
    a.wait(choosing, "r starts choosing a destination")
    a.press(*["m"] * TARGETS.index(target), *["tab"] * scope)
    a.wait(lambda s: pane_title(s) == TITLES[target] and hint(s)[1].startswith("[x]" if scope else "[ ]") and hint(s)[1].endswith("target: " + NAMES[target]), f"target {target}, scope {scope}")
    a.p.settle(0.15)


def preview_it(a, title="Rebase preview"):
    """Enter, until the review is up."""
    a.press("enter")
    a.wait(lambda s: review(s)[:1] and title in review(s)[0], f"a review titled {title!r}", 20)
    a.p.settle()


def apply_it(a, says):
    """Enter in the review once it has been up for a while, as the port asks, until the confirmation shows."""
    a.p.pump(0.9)
    a.press("enter")
    a.wait(lambda s: browsing(s) and message(s) == says, f"the graph again with the message {says!r}", 20)
    a.p.settle(0.15)  # the frame can arrive in two parts


def undo_review(a):
    a.press("u")
    a.wait(lambda s: review(s)[:1] and "Undo preview" in review(s)[0], "the review of an undo", 20)
    a.p.settle()


def refused(a, why):
    """An error in the status line, still choosing."""
    a.wait(lambda s: choosing(s) and re.search(why, s.lines()[1]), f"an error like /{why}/ while still choosing", 20)


def rebase(t, a, calls, source, target, dest, second=None, scope=False):
    """The whole way: choose, review, apply. Everything shown is checked against jj, and the result against jj's own."""
    repo, before, state = t.repo, t.repo.ops(), t.repo.state(True)
    args = ["rebase", "--source" if scope else "--revisions", commit(t, source)]
    args += {"onto": ["--onto"], "before": ["--insert-before"], "after": ["--insert-after"], "between": ["--insert-after"]}[target] + [commit(t, dest)]
    args += ["--insert-before", commit(t, second)] if second else []
    done = twin(t, *args)
    moving = descendants(t, source) if scope else {source}
    anchor = second or dest
    following = set() if target == "onto" else descendants(t, anchor) - moving - ({anchor} if target == "after" else set())

    choose(t, a, source, target, scope)
    expect({m for m in moving if m[:8] in marked(a.s)} == moving and len(marked(a.s)) == len(moving), f"● on {marked(a.s)} instead of {moving}")
    cursor(t, a, dest)
    where = {"onto": dest[:8], "between": f"after {dest[:8]}, then choose one to go before"}.get(target, f"insert {target} {dest[:8]}")
    a.wait(lambda s: hint(s)[0] == f"Rebase from ● {source[:8]} → {where}", f"the hint says → {where}")
    if second:
        a.press("enter")
        a.wait(lambda s: pane_title(s) == "Rebase between: before", "the second boundary is asked for")
        cursor(t, a, second)
        a.wait(lambda s: hint(s)[0].endswith(f"→ after {dest[:8]}, before {second[:8]}"), "the hint names both boundaries")
    title = "Rebase preview" + ("" if target == "onto" else " · " + NAMES[target])
    preview_it(a, title)
    rows, text = review(a.s), "\n".join(review(a.s))
    expect(rows[0] == f"Review before applying · {title}", f"the review's title is {rows[0]!r}")
    expect(rows[1] == f"Source {source[:8]} / {commit(t, source)[:12]}", f"the source line is {rows[1]!r}")
    new = conflicts(done) - conflicts(repo)
    want = f"! Creates conflicts in {len(new)} change{'' if len(new) == 1 else 's'}" if new else None
    expect((want in rows) if want else "Creates conflicts" not in text, f"the review should say {want!r}")
    left, right = trees(a.s)
    for side, of, name in ((left, repo, "current"), (right, done, "proposed")):
        full = [next(c for c, _, _ in repo.order() if c.startswith(i)) for i in ids(side) + ids(side, "●") + ids(side, "↳")]
        expect(moving | {dest, anchor} <= set(full), f"the {name} graph lacks a change that takes part")
        expect(side == drawn(of, full, moving, following), f"the {name} graph differs from jj's:\n" + "\n".join(drawn(of, full, moving, following)))
    label = lambda c: f"{c[:8]} / {commit(t, c)[:12]} {repo.subject(c).split(chr(10))[0] or '(no description)'}"
    lines = {"onto": [f"Onto {label(dest)}"], "between": ["Target: between two revisions", f"After  {label(dest)}", f"Before {label(anchor)}"]}.get(target, [f"Target: insert {target} {label(dest)}"])
    lines += [f"Rebase {label(source)}", "Scope: " + ("selected revision and descendants" if scope else "selected revision only; descendants fill the gap")]
    lines += [f"● {label(m)}" for m in moving] if scope else []
    lines += [f"↳ {label(f)}" for f in following]
    lines += [f"● Will rebase {len(moving)} changes, including the source:"] if scope else []
    if target != "onto":
        of = f"Descendants of {anchor[:8]}" if target == "after" else f"{anchor[:8]} and its descendants"
        lines += [f"{of} also move onto the rebased changes ({len(following)}):" if following else f"{of}: none move."]
    for line in lines:
        expect(line in rows, f"the summary lacks {line!r}")
    expect(repo.state(True) == state and not calls(), "the preview changed the repository")

    words = {"onto": f"onto {dest[:8]}", "between": f"between {dest[:8]} and {anchor[:8]}"}.get(target, f"{target} {dest[:8]}")
    apply_it(a, f"Rebased {source[:8]}{' and its descendants' if scope else ''} {words}.")
    a.follow(source)
    expect(not marked(a.s), "● is left in the graph")
    expect(changes_state(repo) == changes_state(done), "the repository isn't what jj makes of the same command")
    expect(len(repo.ops()) == len(before) + 1, f"{len(repo.ops()) - len(before)} operations instead of 1")
    made = calls()
    if t.app.startswith("blood"):
        args = [f"exactly({x} & ::visible_heads(), 1)" if re.fullmatch("[0-9a-f]{40}", x) else x for x in args]
        expect(len(made) == 1 and len(re.findall(r"--config=jje\.write=\d+ rebase ", made[0])) == 1, f"no single write marker in {made}")
    expect(len(made) == 1 and made[0].endswith(" ".join(args)), f"jj was called as {made}, not once as {' '.join(args)}")
    a.p.settle()
    rows = [r for r in graph(a.s) if GRAPH_ID.search(r)]
    order = repo.order()
    expect(all(o[0].startswith(GRAPH_ID.search(r)[0]) for r, o in zip(rows, order)) and count(a.s) == len(order), "the graph doesn't show the new order")


# ---- rebase: choosing

@check("rebase-start", "r marks the source ●, names the mode in the title and two hint lines, recolours the pane, shows the mode's keys and changes nothing in the repository")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    a.press("j", "j")
    a.follow(order[2])
    a.p.settle()
    before, state = (graph(a.s), preview(a.s), a.s.cells[2][0][1]), t.repo.state(True)
    a.press("r")
    a.wait(choosing, "r starts choosing")
    a.p.settle()
    s = a.s
    expect(hint(s) == [f"Rebase from ● {order[2][:8]} → choose a destination", "[ ] include descendants (3 changes) · target: onto"], f"the hint is {hint(s)}")
    expect(pane_title(s) == TITLES["onto"], f"the title is {pane_title(s)!r}")
    expect(marked(s) == {order[2][:8]} and order[2].startswith(selected(s)), "the source isn't marked, or the cursor has left it")
    expect(s.cells[4][0][1] != before[2] and s.cells[4][0][1] == s.cells[max(pane_rows(s)) + 1][0][1], "the pane's border isn't in the mode's colour")
    expect(preview(s) == before[1][:len(preview(s))] and message(s) == "", "the preview changed, or a message is shown")
    foot = s.lines()[-1]
    for k in ("j/k", "Tab", "m target: onto", "Enter preview", "Esc cancel"):
        expect(k in foot, f"the footer lacks {k!r}: {foot!r}")
    expect(s.cells[s.rows - 2][0][0] == "└", "the footer isn't one line, with the panes grown by the other")
    a.press("esc")
    a.wait(lambda s: browsing(s) and message(s) == "Cancelled.", "Esc cancels")
    a.p.settle()
    expect((graph(a.s), preview(a.s), a.s.cells[2][0][1]) == before, "the screen isn't as before r")
    expect(t.repo.state(True) == state, "the repository changed")


@check("rebase-move", "while choosing, j/k and arrows move the cursor, stop at both ends and preview what they are on; the source keeps its ●")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start(MID)
    choose(t, a, order[2])
    for keys, at in ((["j"], 3), (["down", "down"], 5), (["k"], 4), (["up"], 3), (["k"] * 9, 0), (["up"], 0), (["j"] * 40, len(order) - 1), (["down"], len(order) - 1), (["k"] * 40 + ["j", "j"], 2)):
        a.press(*keys)
        a.follow(order[at])
        name = order[at][:8] if at != 2 else "choose a destination"
        a.wait(lambda s: hint(s)[0].endswith("→ " + name), f"the hint says → {name}")
    expect(marked(a.s) == {order[2][:8]}, f"● is on {marked(a.s)}")
    a.press(*["j"] * 40)
    a.follow(order[-1])
    expect(selected(a.s), "the cursor isn't in view at the end")


@check("rebase-other-keys", "while choosing, @ ? q u r g Ctrl+R, digits, Home, End, Left, Right and pasted text do nothing, and Ctrl+C still quits")
def _(t):
    order, state = [c for c, _, _ in t.repo.order()], t.repo.state(True)
    a = t.start()
    choose(t, a, order[3])
    cursor(t, a, order[5])
    a.p.settle()
    before = picture(a.s)
    for data in ("@", "?", "q", "u", "r", "g", "0", "z", key("ctrl+r"), key("home"), key("end"), key("left"), key("right"), "\x1b[200~\r\r\x1b[201~", "\x1b[200~jjm\t\x1b\x1b[201~"):
        a.write(data)
        a.p.settle(0.3)
        a.alive()
        expect(picture(a.s) == before, f"{data!r} changed the screen")
    a.press("j")
    a.follow(order[6])
    expect(t.repo.state(True) == state, "the repository changed")
    expect(a.quit("ctrl+c") == 0, f"exit status {a.p.status}")
    t.nothing_left()


@check("rebase-pages", "while choosing, PageDown and PageUp scroll the preview and p hides and shows it; the destination stays")
def _(t):
    change = t.repo.long_change()
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    choose(t, a, order[3])
    cursor(t, a, change)
    a.p.settle()
    first, asked = preview(a.s), hint(a.s)
    a.press("pagedown")
    a.wait(lambda s: preview(s)[0] == first[-1] and preview(s) != first, "PageDown puts the last row first")
    a.press("pageup")
    a.wait(lambda s: preview(s) == first, "PageUp goes back")
    a.press("p")
    a.wait(lambda s: divider(s) is None and choosing(s) and pane_title(s) == TITLES["onto"], "p hides the preview")
    a.press("tab", "m", "j", "j", "j")
    a.wait(lambda s: hint(s) == [f"Rebase from ● {order[3][:8]} → insert before {order[4][:8]}", "[x] include descendants (4 changes) · target: insert before"], "the mode's keys work without the preview")
    a.press("p")
    a.follow(order[4])
    expect(choosing(a.s) and not focused(a.s), "p left the mode or focused the preview")


@check("rebase-load-more", "while choosing, Ctrl+L loads 200 more revisions and keeps source, scope, target and destination", fixture="large")
def _(t):
    order = [c for c, _, _ in t.repo.order(500)]
    a = t.start()
    a.press(*["j"] * 3)
    a.follow(order[3])
    choose(t, a, order[3], "after", True)
    a.press(*["j"] * 9)
    a.follow(order[12])
    a.p.settle()
    before = (hint(a.s), graph(a.s), preview(a.s))
    a.press("ctrl+l")
    a.wait(lambda s: count(s) == 400, "400 revisions")
    a.p.settle()
    expect((hint(a.s), graph(a.s), preview(a.s)) == before, "Ctrl+L changed more than the count")
    a.press(*["j"] * 250)
    a.wait(lambda s: hint(s)[0].endswith("insert after " + order[262][:8]), "a revision of the second 200 as the destination", 20)


@check("rebase-scope", "Tab includes the descendants: their count, a ● on each, and [x]; Tab again leaves only the source")
def _(t):
    g = grow(t)
    a = t.start(TALL)
    for name, tree in (("B", "BCDE"), ("X", "XY"), ("Y", "Y"), ("A", "ABCDE")):
        choose(t, a, g[name])
        for on in (True, False, True):
            a.press("tab")
            want = {g[n][:8] for n in (tree if on else name)}
            a.wait(lambda s: marked(s) == want and hint(s)[1] == f"[{'x' if on else ' '}] include descendants ({len(tree)} changes) · target: onto", f"● on {tree if on else name}")
        expect(not focused(a.s), "Tab focused the preview")
        a.press("esc")
        a.wait(lambda s: browsing(s) and not marked(s), "Esc takes every ● away")
    choose(t, a, g["B"])
    expect(hint(a.s)[1].startswith("[ ]"), "the scope of the last time is still on")


@check("rebase-scope-outside", "the scope counts moving changes that the graph's revset leaves out, and says how many", fixture="config-revset")
def _(t):
    main = t.repo.read("log", "--no-graph", "-r", "main", "-T", "change_id")
    wc = t.repo.order()[0][0]
    for n in range(2):
        t.repo.jj("new", "--no-edit", "-m", f"unseen {n}", main)
    a = t.start()
    expect("unseen" not in "\n".join(graph(a.s)), "the graph shows them, so this proves nothing")
    choose(t, a, main)
    expect(hint(a.s)[1] == "[ ] include descendants (4 changes) · target: onto", f"without the scope the hint is {hint(a.s)[1]!r}")
    a.press("tab")
    a.wait(lambda s: hint(s)[1] == "[x] include descendants (4 changes) · 2 outside view · target: onto", "4 changes, 2 outside view")
    expect(marked(a.s) == {main[:8], wc[:8]}, f"● on {marked(a.s)}")


@check("rebase-targets", "m goes through onto, before, after, between and back to onto; title, hint and footer name it, scope and cursor stay")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    choose(t, a, order[4], scope=True)
    for target in (*TARGETS[1:], "onto"):  # on the source there is nothing to name yet
        a.press("m")
        asks = {"onto": "choose a destination", "between": "after (choose a revision), then choose one to go before"}.get(target, f"insert {target} (choose a revision)")
        a.wait(lambda s: hint(s)[0].endswith("→ " + asks), f"the hint asks {asks!r}")
    cursor(t, a, order[6])
    at = order[6][:8]
    for target in (*TARGETS[1:], "onto"):
        a.press("m")
        says = {"onto": at, "between": f"after {at}, then choose one to go before"}.get(target, f"insert {target} {at}")
        a.wait(lambda s: hint(s) == [f"Rebase from ● {order[4][:8]} → {says}", f"[x] include descendants (5 changes) · target: {NAMES[target]}"], f"the hint for {target}")
        expect(pane_title(a.s) == TITLES[target] and selected(a.s) == at, f"title {pane_title(a.s)!r}, cursor on {selected(a.s)}")
        foot = a.s.lines()[-1]
        expect(f"m target: {target}" in foot and ("Enter next" if target == "between" else "Enter preview") in foot, f"the footer for {target} is {foot!r}")


@check("rebase-between-steps", "between asks for two boundaries; Esc goes from the second back to the first, and both choices are remembered until m or the end")
def _(t):
    g, state = grow(t), None
    a = t.start(TALL)
    state = t.repo.state(True)
    choose(t, a, g["X"], "between")
    cursor(t, a, g["D"])
    a.press("enter")
    a.wait(lambda s: pane_title(s) == "Rebase between: before" and hint(s)[0].endswith(f"→ after {g['D'][:8]}, before {g['D'][:8]}"), "the second boundary, with the cursor still on the first")
    expect("Enter preview" in a.s.lines()[-1] and "Esc back" in a.s.lines()[-1], f"the footer is {a.s.lines()[-1]!r}")
    cursor(t, a, g["C"])
    a.press("esc")
    a.wait(lambda s: pane_title(s) == TITLES["between"], "Esc goes back to the first boundary")
    a.follow(g["D"])
    cursor(t, a, g["B"])
    a.press("enter")
    a.wait(lambda s: hint(s)[0].endswith(f"→ after {g['B'][:8]}, before {g['B'][:8]}"), "nothing was chosen as the second yet")
    cursor(t, a, g["C"])
    preview_it(a, "between two revisions")
    a.press("esc")
    a.wait(lambda s: choosing(s) and hint(s)[0].endswith(f"→ after {g['B'][:8]}, before {g['C'][:8]}"), "Esc in the review goes back to the second boundary")
    a.press("esc")
    a.follow(g["B"])
    a.press("enter")  # C was previewed, so it is remembered
    a.follow(g["C"])
    a.wait(lambda s: hint(s)[0].endswith(f"→ after {g['B'][:8]}, before {g['C'][:8]}"), "Enter on the first goes straight to the second chosen before")
    a.press("m")
    a.wait(lambda s: pane_title(s) == TITLES["onto"] and hint(s)[0].endswith("→ " + g["C"][:8]), "m leaves the second step for onto")
    a.press("esc")
    a.wait(lambda s: browsing(s) and message(s) == "Cancelled.", "Esc cancels")
    a.follow(g["C"])
    expect(t.repo.state(True) == state, "the repository changed")


@check("rebase-escape", "Esc in the review returns to the same destination, target and scope; Esc again cancels, leaves the cursor there, and changes nothing")
def _(t):
    g = grow(t)
    a, state = t.start(), t.repo.state(True)
    for target in ("onto", "before", "after"):
        choose(t, a, g["X"], target, True)
        cursor(t, a, g["B"])
        a.p.settle()
        before = picture(a.s)
        preview_it(a)
        a.press("esc")
        a.wait(choosing, "Esc closes the review")
        a.p.settle()
        same(a, before, "choosing after Esc in the review")
        a.press("esc")
        a.wait(lambda s: browsing(s) and message(s) == "Cancelled." and not marked(s), "Esc cancels")
        a.follow(g["B"])
    a.press("esc")
    a.hold(browsing, "Esc while browsing does nothing")
    a.press("j", "k")
    a.follow(g["B"])
    expect(t.repo.state(True) == state, "the repository changed")


@check("rebase-itself", "Enter on the source, or with the scope on one of its descendants, asks for another destination and starts nothing")
def _(t):
    g = grow(t)
    env, calls = logged(t)
    a, state = t.start(TALL, env=env), t.repo.state(True)
    for target in TARGETS:
        choose(t, a, g["B"], target, True)
        for name in "BCE":
            cursor(t, a, g[name])
            expect("choose a" in hint(a.s)[0].lower(), f"the hint takes {name}: {hint(a.s)[0]!r}")
            a.press("enter")
            refused(a, "Choose another destination")
            a.hold(choosing, "no review follows")
        a.press("esc")
        a.wait(browsing, "Esc cancels")
    choose(t, a, g["X"], "between")  # the second boundary can't be the source either
    cursor(t, a, g["B"])
    a.press("enter")
    cursor(t, a, g["X"])
    a.press("enter")
    refused(a, "Choose another destination")
    expect(pane_title(a.s) == "Rebase between: before", "the second step was left")
    expect(t.repo.state(True) == state and not calls(), "the repository changed")


# ---- rebase: the whole way, for each target and scope

WAYS = {"onto": ("B", None), "before": ("D", None), "after": ("B", None), "between": ("B", "C")}
for _target, (_dest, _second) in WAYS.items():
    for _scope in (False, True):
        def _(t, target=_target, dest=_dest, second=_second, scope=_scope):
            g = grow(t)
            env, calls = logged(t)
            rebase(t, t.start(TALL, env=env), calls, g["X"], target, g[dest], second and g[second], scope)
        check(f"rebase-{_target}{'-tree' if _scope else ''}", f"{NAMES[_target]}{' with descendants' if _scope else ''}: review and result are jj's own for the same command, run once on full commit IDs; the change is selected and confirmed")(_)


@check("rebase-relatives", "onto an ancestor, onto a descendant (the gap closes first), onto the root, and before a parent: as jj does it, conflicts included")
def _(t):
    g = grow(t)
    env, calls = logged(t)
    root = "z" * 32
    for source, target, dest, scope in ((g["E"], "onto", g["A"], False), (g["A"], "onto", g["C"], False), (g["X"], "onto", root, True), (g["C"], "before", g["B"], False), (t.repo.order()[-3][0], "onto", root, False)):
        t.repo.jj("status")
        (t.tmp / "calls").write_text("")
        a = t.start(TALL, env=env)
        rebase(t, a, calls, source, target, dest, None, scope)
        a.quit()


@check("rebase-conflicts", "a rebase that conflicts: the count of newly conflicting changes, ! conflict in the proposed graph only, then × in the graph; one change is counted in the singular")
def _(t):
    env, calls = logged(t)
    order = [c for c, _, _ in t.repo.order()]
    a = t.start(TALL, env=env)
    rebase(t, a, calls, order[4], "onto", order[8])
    expect(len(conflicts(t.repo)) > 1, "nothing conflicted, so this proves nothing")
    a.wait(lambda s: any("× " in r and "! conflict" in r for r in graph(s)), "× and ! conflict in the graph")
    old = conflicts(t.repo)
    (t.tmp / "calls").write_text("")
    rebase(t, a, calls, order[7], "onto", order[9])  # rewrites the conflicted changes too, which don't count again
    expect(old & conflicts(t.repo) and conflicts(t.repo) - old, "this needs both old and new conflicts to prove anything")
    a.quit()
    t.repo.jj("undo")
    t.repo.jj("undo")
    (t.tmp / "calls").write_text("")
    t.repo.jj("abandon", order[0])  # leaves an empty working copy, so what is on top conflicts alone
    t.repo.jj("new", "--no-edit", "-m", "elsewhere", order[5])
    top_change = order[1]
    t.repo.jj("rebase", "-r", "@", "--onto", order[5])
    a = t.start(TALL, env=env)
    rebase(t, a, calls, top_change, "onto", order[6])
    a.quit()


@check("rebase-loop", "a pair of boundaries that jj refuses: its error in the status line, both choices and the scope kept, nothing changed")
def _(t):
    g = grow(t)
    a, state = t.start(TALL), t.repo.state(True)
    choose(t, a, g["X"], "between", True)
    cursor(t, a, g["C"])
    a.press("enter")
    a.wait(lambda s: pane_title(s) == "Rebase between: before", "the second boundary")
    cursor(t, a, g["B"])
    a.press("enter")
    refused(a, "Refusing to create a loop")
    expect(hint(a.s) == [f"Rebase from ● {g['X'][:8]} → after {g['C'][:8]}, before {g['B'][:8]}", "[x] include descendants (2 changes) · target: between two revisions"], f"the hint is {hint(a.s)}")
    a.press("esc")
    a.follow(g["C"])
    cursor(t, a, g["B"])
    a.press("enter")
    a.follow(g["B"])
    cursor(t, a, g["D"])
    preview_it(a, "between two revisions")
    expect(t.repo.state(True) == state, "the repository changed")


@check("rebase-immutable", "an immutable source, and an insert before an immutable change: jj's refusal while still choosing, nothing changed")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env = t.config(f'revset-aliases."immutable_heads()" = "{order[5]}"\n')
    t.repo.env.update(env)  # the default revset depends on what's immutable
    order = [c for c, _, _ in t.repo.order()]
    a, state = t.start(env=env), t.repo.state(True)
    fixed = next(c for c in order if t.repo.read("log", "--no-graph", "-r", c, "-T", "immutable") == "true")
    choose(t, a, fixed)
    a.press("k")
    a.press("enter")
    refused(a, "immutable")
    a.press("esc")
    a.wait(browsing, "Esc cancels")
    choose(t, a, order[1], "before")
    cursor(t, a, fixed)
    a.press("enter")
    refused(a, "immutable")
    a.press("m", "m", "m")
    a.wait(lambda s: pane_title(s) == TITLES["onto"], "the target is onto again")
    preview_it(a)
    expect(t.repo.state(True) == state, "the repository changed")


# ---- the review

@check("review-scroll", "PageDown and PageUp scroll the whole review to its end and back; j, k, Tab, @, ?, q, u, Home, End and pasted Enters do nothing in it")
def _(t):
    order, state = [c for c, _, _ in t.repo.order()], t.repo.state(True)
    a = t.start(MID)
    choose(t, a, order[4], scope=True)
    cursor(t, a, order[8])
    preview_it(a)
    first = picture(a.s)
    a.p.pump(0.9)
    for data in ("j", "k", "\t", "@", "?", "q", "u", "r", "m", " ", key("down"), key("home"), key("end"), key("ctrl+l"), "\x1b[200~\r\n\r\x1b[201~", "\x1b[200~p\r\x1b[201~"):
        a.write(data)
        a.p.settle(0.3)
        a.alive()
        expect(picture(a.s) == first, f"{data!r} changed the review")
    seen, last = [], None
    while review(a.s) != last:
        last = review(a.s)
        seen += last
        expect(last[:3] == review(a.s)[:3], "the source lines scrolled away")
        a.press("pagedown")
        a.p.settle()
        expect(len(seen) < 2000, "PageDown never ends")
    expect(any("Descendants may be rewritten and conflicts may result." in r for r in last), "the end of the summary doesn't show")
    for line in ("! Creates conflicts in", "─ Current tree ─", "─ After rebase ─", "● Will rebase 5 changes"):
        expect(any(line in r for r in seen), f"{line!r} was scrolled past without showing")
    a.press(*["pageup"] * 12)
    a.wait(lambda s: picture(s) == first, "PageUp goes back to the top")
    expect(t.repo.state(True) == state, "the repository changed")


@check("review-frame", "at every width the two graphs stand side by side inside whole borders (in the port: stacked below 80 columns), over dimmed panes from 120 columns and across the screen below that")
def _(t):
    g = grow(t)
    a = t.start((200, 60))
    choose(t, a, g["X"], "after", True)
    cursor(t, a, g["B"])
    preview_it(a)
    for size in ((200, 60), (150, 50), (120, 60), (119, 60), (100, 40), (80, 40), (60, 40)):
        a.resize(*size)
        a.p.settle()
        s = a.s
        y, x = next((y, x) for y in range(s.rows) for x in range(s.cols) if s.cells[y][x][0] == "┌" and "".join(c[0] for c in s.cells[y][x:x + 9]) == "┌─ Review")
        expect((x == 0) == (size[0] < 120), f"the review starts at column {x} at {size[0]} columns")
        right, bottom = s.cols - 1 - x, next(n for n in range(y + 1, s.rows) if s.cells[n][x][0] == "└")
        bad = [n for n in range(y + 1, bottom) if (s.cells[n][x][0], s.cells[n][right][0]) != ("│", "│")]
        expect(not bad and (s.cells[y][right][0], s.cells[bottom][right][0]) == ("┐", "┘"), f"broken frame at {size}, rows {bad}")
        rows = review(s)
        at = next(r for r in rows if "Current tree" in r)
        if t.app.startswith("blood") and size[0] < 80:  # the port puts them one above the other where halves would be too narrow
            boxes = [r for r in rows if r.startswith("┌─ ")]
            expect("After rebase" not in at and [r[3:12] for r in boxes] == ["Current t", "After reb"] and all(r.rstrip().endswith("┐") for r in boxes), f"the graphs aren't stacked at {size}: {boxes}")
            continue
        expect("After rebase" in at and abs(at.index("┬") * 2 - len(at)) <= 3, f"the graphs aren't side by side in halves at {size}: {at!r}")
        mids = {r[at.index("┬")] for r in rows[rows.index(at) + 1:] if not r.startswith("└") and r.startswith("│") and len(r) >= len(at) - 1}
        expect(mids == {"│"}, f"the line between the graphs is broken at {size}: {mids}")
        expect("Enter apply" in s.lines()[-1] and "Esc" in s.lines()[-1], f"the footer is {s.lines()[-1]!r}")


@check("review-dirty", "a file edited while choosing: the review snapshots it in one operation of its own, the rebase applies on top, and the edit survives")
def _(t):
    g = grow(t)
    a = t.start(TALL)
    choose(t, a, g["X"])
    cursor(t, a, g["C"])
    ops = len(t.repo.ops())
    (t.path / "late.txt").write_text("late edit\n")
    preview_it(a)
    expect(len(t.repo.ops()) == ops + 1, f"{len(t.repo.ops()) - ops} operations for the snapshot")
    apply_it(a, f"Rebased {g['X'][:8]} onto {g['C'][:8]}.")
    expect(len(t.repo.ops()) == ops + 2, f"{len(t.repo.ops()) - ops} operations in all")
    expect((t.path / "late.txt").read_text() == "late edit\n" and "late.txt" in t.repo.read("diff", "-r", "@", "--name-only"), "the edit is lost")


@check("review-stale", "the repository changed since the review: Enter applies nothing and says so, back at the destination (the port: at the graph); a new review applies")
def _(t):
    g = grow(t)
    env, calls = logged(t)
    a = t.start(TALL, env=env)
    choose(t, a, g["X"], "after")
    cursor(t, a, g["B"])
    preview_it(a)
    a.p.pump(0.9)
    t.repo.jj("bookmark", "create", "outside", "-r", g["E"])
    ops = t.repo.ops()
    a.press("enter")
    refused(a, "Repository changed since this preview")
    expect(hint(a.s)[0].endswith("→ insert after " + g["B"][:8]), f"the hint is {hint(a.s)}")
    expect(t.repo.ops() == ops and not calls(), "something was applied")
    if t.app.startswith("blood"):  # what was chosen may be gone, so it goes back to the graph; the message stays
        a.wait(lambda s: browsing(s) and "Repository changed since this preview" in message(s), "the graph, with the reason")
        a.p.pump(0.9)
        choose(t, a, g["X"], "after")
        cursor(t, a, g["B"])
    preview_it(a)
    apply_it(a, f"Rebased {g['X'][:8]} after {g['B'][:8]}.")
    expect(len(t.repo.ops()) == len(ops) + 1 and len(calls()) == 1, "not applied exactly once")
    a.wait(lambda s: any("[outside" in r for r in graph(s)), "the outside bookmark shows")


@check("review-stale-edit", "a file edited after the review counts as a change of the repository: Enter applies nothing")
def _(t):
    g = grow(t)
    env, calls = logged(t)
    a = t.start(TALL, env=env)
    choose(t, a, g["X"])
    cursor(t, a, g["B"])
    preview_it(a)
    a.p.pump(0.9)
    before = changes_state(t.repo)
    (t.path / "late.txt").write_text("late edit\n")
    a.press("enter")
    refused(a, "Repository changed since this preview")
    after = changes_state(t.repo)
    expect(not calls() and [r[:3] for r in after] == [r[:3] for r in before], "something was applied")
    expect((t.path / "late.txt").exists(), "the edit is lost")


@check("review-refresh", "p in the review prepares it again on the repository as it is now, and Enter then applies")
def _(t):
    g = grow(t)
    env, calls = logged(t)
    a = t.start(TALL, env=env)
    choose(t, a, g["X"])
    cursor(t, a, g["B"])
    preview_it(a)
    t.repo.jj("bookmark", "create", "outside", "-r", g["B"])
    expect("[outside]" not in "\n".join(review(a.s)), "the review changed by itself")
    a.press("p")
    a.wait(lambda s: "[outside]" in "\n".join(review(s)), "p shows the outside bookmark in the review")
    a.p.settle()
    expect("p refresh" in a.s.lines()[-1], "the footer doesn't name p")
    ops = len(t.repo.ops())
    apply_it(a, f"Rebased {g['X'][:8]} onto {g['B'][:8]}.")
    expect(len(t.repo.ops()) == ops + 1 and len(calls()) == 1, "not applied exactly once")


@check("review-rewritten", "a source or destination rewritten outside is never rebased by its old commit: preparing again says that it has changed")
def _(t):
    g = grow(t)
    env, calls = logged(t)
    for victim in ("X", "B"):
        a = t.start(TALL, env=env)
        choose(t, a, g["X"])
        cursor(t, a, g["B"])
        preview_it(a)
        t.repo.jj("describe", "-r", g[victim], "-m", f"rewritten {victim}")
        ops = t.repo.ops()
        a.press("p")
        refused(a, "revision has changed")
        a.press("enter")
        a.p.settle(1)  # until it has been prepared again; Esc does nothing while it is
        refused(a, "revision has changed")
        expect(t.repo.ops() == ops and not calls(), "something was applied")
        a.press("esc")
        a.wait(lambda s: browsing(s) and any(f"rewritten {victim}" in r for r in graph(s)), "after Esc the graph catches up", 10)
        choose(t, a, g["X"])
        cursor(t, a, g["B"])
        preview_it(a)
        a.quit("ctrl+c")


@check("review-focus", "in a terminal that reports focus, coming back to the review marks it stale: Enter applies nothing until p has refreshed it")
def _(t):
    g = grow(t)
    env, calls = logged(t)
    a = t.start(TALL, env=env)
    if not a.s.modes.get(1004):  # an app that never asks for focus reports can't get one
        t.notes.append("doesn't ask for focus reports, so not checked")
        return
    choose(t, a, g["X"])
    cursor(t, a, g["B"])
    a.write("\x1b[O\x1b[I")
    a.wait(lambda s: choosing(s) and "refresh pending" in message(s), "while choosing, only a note")
    preview_it(a)
    a.write("\x1b[O\x1b[I")
    a.wait(lambda s: "Preview may be stale. Press p to review again." in "\n".join(review(s)), "the review says that it may be stale")
    a.p.pump(0.9)
    ops = t.repo.ops()
    a.press("enter")
    a.wait(lambda s: "Review the action again before applying" in s.text(), "Enter is refused")
    expect(t.repo.ops() == ops and not calls(), "something was applied")
    preview_it(a)
    a.write("\x1b[O\x1b[I")
    a.wait(lambda s: "may be stale" in "\n".join(review(s)), "stale again")
    a.press("p")
    a.wait(lambda s: review(s) and "may be stale" not in "\n".join(review(s)) and "Preparing" not in s.text(), "p refreshes it")
    apply_it(a, f"Rebased {g['X'][:8]} onto {g['B'][:8]}.")
    expect(len(calls()) == 1, "not applied exactly once")


@check("review-no-refresh", "while choosing and reviewing, changes from outside leave the screen alone; after Esc they show")
def _(t):
    g = grow(t)
    a = t.start(TALL)
    choose(t, a, g["X"])
    cursor(t, a, g["B"])
    a.p.settle()
    for state, leave in ((choosing, None), (review, "esc")):
        if state is review:
            preview_it(a)
        before = picture(a.s)
        t.repo.jj("new", "--no-edit", "-m", f"outside {state.__name__}", g["main"])
        a.hold(lambda s: picture(s) == before, f"nothing changes while {state.__name__}", 5)
    a.press("esc")
    a.wait(choosing, "back to choosing")
    expect("outside" not in "\n".join(graph(a.s)), "the graph was replaced under the cursor")
    a.press("esc")
    a.wait(lambda s: all(any(f"outside {n}" in r for r in graph(s)) for n in ("choosing", "review")), "both changes show after Esc", 10)
    a.follow(g["B"])


@check("review-refresh-race", "changes from outside while r, a move and Enter follow each other: the cursor and the review stay on the changes chosen")
def _(t):
    g = grow(t)
    a = t.start(TALL)
    for n in range(4):
        cursor(t, a, g["X"])
        t.repo.jj("new", "--no-edit", "-m", f"race {n}", g["main"])
        a.p.pump(1.6 + n * 0.2)  # around the time the app looks at the operation log
        a.press("r")
        a.wait(choosing, "r starts choosing")
        expect(hint(a.s)[0].startswith(f"Rebase from ● {g['X'][:8]}"), f"another source: {hint(a.s)[0]!r}")
        while not g["B"].startswith(selected(a.s) or "-"):
            a.press("k" if any(g["B"][:8] in r for r in graph(a.s)[:next(i for i, r in enumerate(graph(a.s)) if r.startswith("▌"))]) else "j")
            a.p.settle(0.1)
        preview_it(a)
        rows = review(a.s)
        expect(rows[1].startswith(f"Source {g['X'][:8]}") and any(r.startswith(f"Onto {g['B'][:8]}") for r in rows), "the review is about other changes")
        a.press("esc", "esc", interval=0.1)
        a.wait(browsing, "Esc twice cancels")
        a.wait(lambda s: f"race {n}" in s.text(), "the change from outside")


# ---- applying

@check("apply-once", "Enter, j, Esc, p and q pressed while the rebase runs neither repeat nor stop it")
def _(t):
    g = grow(t)
    env, calls = logged(t, on_write("sleep 1.5"))
    a = t.start(TALL, env=env)
    choose(t, a, g["X"], "after")
    cursor(t, a, g["B"])
    preview_it(a)
    done = twin(t, "rebase", "-r", g["X"], "--insert-after", g["B"])
    ops = len(t.repo.ops())
    a.p.pump(0.9)
    a.press("enter")
    a.p.pump(0.6)
    a.press("enter", "enter", "j", "esc", "p", "enter", "u", "enter", interval=0.05)
    a.wait(lambda s: browsing(s) and message(s) == f"Rebased {g['X'][:8]} after {g['B'][:8]}.", "the confirmation", 20)
    a.follow(g["X"])
    a.p.pump(2)
    a.alive()
    expect(len(calls()) == 1 and len(t.repo.ops()) == ops + 1, f"{calls()} ran, {len(t.repo.ops()) - ops} operations")
    expect(changes_state(t.repo) == changes_state(done), "another result than jj's")


@check("apply-held-enter", "a held Enter goes from choosing to the review and no further", contract_only="the original applies as soon as the review is up")
def _(t):
    g = grow(t)
    env, calls = logged(t)
    a = t.start(TALL, env=env)
    choose(t, a, g["X"])
    cursor(t, a, g["B"])
    a.press(*["enter"] * 100, interval=0.033)
    expect(not calls(), "the held key applied the rebase")
    a.wait(review, "the review")
    apply_it(a, f"Rebased {g['X'][:8]} onto {g['B'][:8]}.")
    expect(len(calls()) == 1, "not applied exactly once")


@check("apply-fails", "a rebase that jj reports as failed: its error shows, back at the destination, and Enter tries again only after a new review")
def _(t):
    g = grow(t)
    env, calls = logged(t, on_write(f'if [ ! -e "{t.tmp}/once" ]; then touch "{t.tmp}/once"; echo "Error: boom from rebase" >&2; exit 1; fi'))
    a, state = t.start(TALL, env=env), t.repo.state(True)
    choose(t, a, g["X"], "before", True)
    cursor(t, a, g["D"])
    preview_it(a)
    a.p.pump(0.9)
    a.press("enter")
    refused(a, "boom from rebase")
    expect(hint(a.s) == [f"Rebase from ● {g['X'][:8]} → insert before {g['D'][:8]}", "[x] include descendants (2 changes) · target: insert before"], f"the hint is {hint(a.s)}")
    a.p.pump(2)
    expect(t.repo.state(True) == state and len(calls()) == 1, f"retried, or changed something: {calls()}")
    preview_it(a)
    apply_it(a, f"Rebased {g['X'][:8]} and its descendants before {g['D'][:8]}.")


@check("apply-hangs", "a rebase that hangs is stopped after 30 s with an error, isn't repeated, and the app goes on", slow=True)
def _(t):
    g = grow(t)
    env, calls = logged(t, on_write("exec sleep 600"))
    a, state = t.start(TALL, env=env), t.repo.state(True)
    choose(t, a, g["X"])
    cursor(t, a, g["B"])
    preview_it(a)
    a.p.pump(0.9)
    a.press("enter")
    a.hold(lambda s: not error_shown(s), "no error for 25 s", 25)
    a.wait(error_shown, "an error that jj was stopped", 20)
    a.p.pump(3)
    expect(len(calls()) == 1 and t.repo.state(True) == state, f"{calls()} ran")
    a.press("esc", "esc", interval=0.1)
    a.wait(browsing, "Esc cancels")
    a.p.pump(0.15)  # the first Esc can be enough, and a key right behind the second would be Alt and that key
    cursor(t, a, g["C"])
    a.quit()
    t.nothing_left(5)


def leaving(t, how):
    """Leave while a rebase runs: the terminal is back at once, the rebase still completes, and only then does the process end.
    Returns the exit status and what the app left on the main screen."""
    g = grow(t)
    env, calls = logged(t, on_write("sleep 2"))
    a = t.start(TALL, env=env)
    choose(t, a, g["X"])
    cursor(t, a, g["B"])
    preview_it(a)
    done, ops = twin(t, "rebase", "-r", g["X"], "--onto", g["B"]), len(t.repo.ops())
    a.p.pump(0.9)
    a.press("enter")
    end = time.time() + 5
    while not calls() and time.time() < end:
        a.p.pump(0.05)
    expect(calls(), "the rebase never started")
    how(a)
    a.wait(lambda s: s.alt is None, "the terminal is back", 1.5)
    got = a.p.wait(10)
    expect(got is not None, "still running 10 s later")
    a.restored()
    expect(len(calls()) == 1 and len(t.repo.ops()) == ops + 1, f"at the exit {calls()} had run and made {len(t.repo.ops()) - ops} operations")
    expect(changes_state(t.repo) == changes_state(done), "the rebase was cut short")
    t.nothing_left()
    return got, a.s.text()


@check("apply-quit", "Ctrl+C while a rebase runs gives the terminal back at once; the rebase completes, once, before the process ends")
def _(t):
    leaving(t, lambda a: a.press("ctrl+c"))


@check("apply-quit-status", "the same ends with status 0 and without a stack trace",
       known_ts="when the rebase ends, run() goes back to choosing on a destroyed screen: a stack trace and status 1")
def _(t):
    status, text = leaving(t, lambda a: a.press("ctrl+c"))
    expect(status == 0 and "    at " not in text, f"exit status {status}, screen: {text.strip()[:300]!r}")


@check("apply-sigterm", "SIGTERM while a rebase runs: the same, whatever the exit status")
def _(t):
    leaving(t, lambda a: a.p.kill(signal.SIGTERM))


@check("apply-refresh-fails", "the rebase works but reading the repository afterwards fails: the message says that it was applied and not to repeat it", cli_only=True)
def _(t):
    g = grow(t)
    env, calls = logged(t, f'case "$args" in *" op "*|*" --at-op "*) ;; *" log "*) if [ -e "{t.tmp}/broken" ]; then echo "Error: boom from log" >&2; exit 1; fi;; esac\n' + on_write(f'touch "{t.tmp}/broken"'))
    a = t.start(TALL, env=env)
    choose(t, a, g["X"])
    cursor(t, a, g["B"])
    preview_it(a)
    ops = len(t.repo.ops())
    a.p.pump(0.9)
    a.press("enter")
    a.wait(lambda s: browsing(s) and "Operation succeeded, but refresh failed" in s.lines()[1], "that the operation succeeded and the refresh failed", 15)
    expect(len(calls()) == 1 and len(t.repo.ops()) == ops + 1, "not applied exactly once")
    (t.tmp / "broken").unlink()
    a.press("ctrl+r")
    a.wait(lambda s: any(r.startswith("▌") for r in graph(s)) and not error_shown(s), "Ctrl+R works again")


# ---- undo

@check("undo-review", "u reviews the latest operation: its ID and description, no source line, scrolling with PageDown; Esc closes it with nothing changed")
def _(t):
    g = grow(t)
    t.repo.jj("rebase", "-s", g["B"], "--onto", g["X"])
    a, state = t.start((100, 18)), t.repo.state(True)
    a.press("j")
    a.p.settle()
    before = (graph(a.s), preview(a.s))
    undo_review(a)
    rows = review(a.s)
    expect(rows[0] == "Review before applying · Undo preview", f"the title is {rows[0]!r}")
    expect(not any(r.startswith("Source ") for r in rows), "an undo has no source")
    text = " ".join(" ".join(rows).split())
    expect("Undo this exact operation by applying its inverse:" in text and state["operations"][0][:12] in text, "the operation isn't named")
    expect("rebase commit" in text, "the operation's description is missing")
    expect("Enter apply" in a.s.lines()[-1] and "Esc cancel" in a.s.lines()[-1], f"the footer is {a.s.lines()[-1]!r}")
    a.press("pagedown")
    a.wait(lambda s: review(s) and review(s) != rows, "PageDown scrolls it")
    a.press("pageup", "j", "k", "?", "q")
    a.wait(lambda s: review(s) == rows, "PageUp goes back; other keys do nothing")
    a.press("esc")
    a.wait(browsing, "Esc closes it")
    a.p.settle()
    expect((graph(a.s), preview(a.s)) == before, "the screen isn't as before u")
    expect(t.repo.state(True) == state, "the repository changed")


@check("undo-apply", "undo of a rebase restores every commit, runs jj op revert once on the full ID, selects the working copy and says so; undo of that brings the rebase back")
def _(t):
    g = grow(t)
    env, calls = logged(t)
    commits = lambda: t.repo.read("log", "--no-graph", "-r", "all()", "-T", 'commit_id ++ " " ++ local_bookmarks ++ "\\n"')
    a, first = t.start(TALL, env=env), commits()
    choose(t, a, g["B"], "after", True)
    cursor(t, a, g["X"])
    preview_it(a)
    apply_it(a, f"Rebased {g['B'][:8]} and its descendants after {g['X'][:8]}.")
    second = commits()
    expect(second != first, "nothing was rebased")
    for want in (first, second, first):
        ops = t.repo.ops()
        (t.tmp / "calls").write_text("")
        undo_review(a)
        apply_it(a, "Undid the last operation; u now brings the files back." if t.app.startswith("blood") else "Undid the last operation.")
        a.follow(g["Y"])
        expect(commits() == want, "the commits aren't those from before the operation")
        expect(len(t.repo.ops()) == len(ops) + 1 and [c.split(" op ")[-1] for c in calls()] == [f"revert {ops[0]} --what repo"], f"jj was called as {calls()}")
        expect([c for c, _, _ in t.repo.order()] == [next(c for c, _, _ in t.repo.order() if c.startswith(GRAPH_ID.search(r)[0])) for r in graph(a.s) if GRAPH_ID.search(r)], "the graph doesn't show the result")
    expect(sorted(p.name for p in t.path.glob("?.txt")) == ["X.txt", "Y.txt"], "the working copy's files are wrong")


@check("undo-from-afar", "after an undo the selection goes to the working copy, wherever it was, and the revset and the hidden preview stay")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    t.repo.jj("describe", "-r", order[4], "-m", "described before")
    a = t.start()
    a.press("p", *["j"] * 9)
    a.wait(lambda s: order[9].startswith(selected(s) or "-"), "the tenth revision selected")
    undo_review(a)
    apply_it(a, "Undid the last operation.")
    a.wait(lambda s: order[0].startswith(selected(s) or "-"), "the working copy selected")
    expect(divider(a.s) is None, "the preview is shown again")
    expect("described before" not in "\n".join(graph(a.s)), "the undone description is still shown")


@check("undo-stale", "the repository changed since the undo's review: Enter applies nothing, p says that the latest operation is another one, Esc and u review that one")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = logged(t)
    a = t.start(TALL, env=env)
    undo_review(a)
    a.p.pump(0.9)
    t.repo.jj("bookmark", "create", "outside", "-r", order[3])
    state = t.repo.state(True)
    a.press("enter")
    a.wait(lambda s: "Repository changed since this preview" in "\n".join(review(s)), "the refusal inside the review")
    a.p.pump(0.9)
    a.press("enter")
    a.wait(lambda s: "Press p to refresh the preview" in "\n".join(review(s)), "Enter again asks for p")
    a.press("p")
    a.wait(lambda s: "The latest operation changed" in s.text(), "p can't refresh the undo of an older operation")
    expect(t.repo.state(True) == state and not calls(), "something was undone")
    if review(a.s):
        a.press("esc")
    a.wait(browsing, "Esc closes it")
    undo_review(a)
    expect(state["operations"][0][:12] in " ".join(review(a.s)) and "create bookmark outside" in " ".join(review(a.s)), "the new operation isn't the one reviewed")
    apply_it(a, "Undid the last operation.")
    expect("outside" not in t.repo.read("bookmark", "list") and len(calls()) == 1, "the outside operation wasn't undone once")


@check("undo-dirty", "u with an edit that jj hasn't seen undoes neither: the snapshot makes another operation the latest, and the edit stays")
def _(t):
    t.repo.jj("bookmark", "create", "before", "-r", "@-")
    env, calls = logged(t)
    a = t.start(env=env)
    a.press("j")
    a.p.settle()
    (t.path / "late.txt").write_text("late edit\n")
    a.press("u")
    a.wait(lambda s: browsing(s) and ("Files were just edited. Undo again to review taking that back." if t.app.startswith("blood") else "The latest operation changed") in s.lines()[1], "an error instead of a review")
    expect(not calls() and "before" in t.repo.read("bookmark", "list") and (t.path / "late.txt").exists(), "something was undone")


@check("undo-first", "undoing the first operation, which made the workspace: only the root is left, without a working copy, and keys, another u among them, do no harm; the port refuses it", fixture="empty")
def _(t):
    env, calls = logged(t)
    a, order = t.start(env=env), [c for c, _, _ in t.repo.order()]
    if t.app.startswith("blood"):  # it can't tell which files on disk would change, so it refuses
        state = t.repo.state(True)
        a.press("u")
        a.wait(lambda s: "doesn't have a working-copy commit" in message(s), "the reason why this can't be undone")
        a.press("j", "k", "@")
        a.p.settle(1)
        a.alive()
        expect(not calls() and t.repo.state(True) == state, f"something changed: {calls()}")
        a.quit()
        return
    undo_review(a)
    apply_it(a, "Undid the last operation.")
    a.wait(lambda s: count(s) == 1 and order[-1].startswith(selected(s) or "-"), "the root alone, selected")
    a.press("j", "k", "@", "u")
    a.wait(lambda s: "Error" in "\n".join(s.lines()[:3]), "an error, as jj can't review an undo without a working copy")
    a.press("esc", "ctrl+r")
    a.p.settle(1)
    a.alive()
    expect(count(a.s) == 1, "the graph is wrong after the keys")
    expect(len(calls()) == 1, f"jj was called as {calls()}")
    a.quit()


# ---- help and sizes

@check("rebase-help", "help lists r and u while browsing, and the graph's own keys work after a rebase and an undo")
def _(t):
    g = grow(t)
    a = t.start(TALL)
    a.press("?")
    a.wait(help_shown, "help opens")
    seen = a.s.text()
    while True:
        a.press("pagedown")
        a.p.settle()
        if a.s.text() in seen:
            break
        seen += a.s.text()
    expect(re.search(r"│\s*r\s.*[Rr]ebase", seen) and re.search(r"│\s*u\s.*[Uu]ndo", seen), "help lacks r or u")
    a.press("esc")
    a.wait(browsing, "help closes")
    choose(t, a, g["X"])
    cursor(t, a, g["B"])
    preview_it(a)
    apply_it(a, f"Rebased {g['X'][:8]} onto {g['B'][:8]}.")
    a.press("tab")
    a.wait(focused, "Tab focuses the preview")
    a.press("tab", "?")
    a.wait(help_shown, "help opens after a rebase")
    a.press("esc")
    a.wait(browsing, "help closes")
    a.press("@")
    a.follow(g["Y"])
    a.quit()
    t.nothing_left()


MODE_SIZES = [(200, 60), (80, 24), (60, 15), (40, 10), (20, 5), (10, 3), (1, 1), (150, 40)]


def resized(t, keys, then, text_only=False):
    a = t.start()
    a.press(*keys)
    for group in then:
        quiet(t, a)
        a.press(*group)
    quiet(t, a)
    if then == REVIEWING:
        a.wait(lambda s: "┌─ Review before" in s.text(), "review before resizing", 20)
    for size in MODE_SIZES:
        want = fresh(t, size, keys, then)
        a.resize(*size)
        quiet(t, a)
        a.alive()
        same(a, want, f"{size[0]}x{size[1]}", text_only)
    a.quit("ctrl+c")
    t.nothing_left()


@check("rebase-resize", "choosing, resized through all sizes, looks like a fresh start at each, with target and scope kept")
def _(t):
    resized(t, ("j",), [["r"], ["m", "m", "tab", "k"]])  # this title fits the narrowest pane; the next check is about the others


@check("rebase-resize-title", "a title too long for the pane is cut with … again when the terminal gets narrower",
       known_ts="updateInlineHint cuts it and a resize doesn't call that, so a title that no longer fits disappears until the next key")
def _(t):
    a = t.start()
    choose(t, a, t.repo.order()[1][0])
    a.resize(60, 24)
    a.wait(lambda s: pane_title(s) == "Rebase: choose dest…", "the title, cut", 3)


REVIEWING = [["r"], ["j", "j"], ["enter"]]


@check("review-resize", "a review resized through all sizes has the text of one opened at each")
def _(t):
    resized(t, ("j",), REVIEWING, text_only=True)


@check("review-resize-colours", "and its colours",
       known_ts="paintPanes gives the dimmed revisions pane behind the review its browsing colour on a resize")
def _(t):
    resized(t, ("j",), REVIEWING)


@check("rebase-tiny", "a rebase and its undo work at 20x5 and at 1x1, where nothing can be read")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    for size in ((20, 5), (1, 1)):
        done = twin(t, "rebase", "-r", order[1], "--onto", order[3])
        before = changes_state(t.repo)
        a = t.start(size, wait=False)
        a.wait(lambda s: s.alt is not None, "the alternate screen")
        for keys in (["j"], ["r"], ["j", "j"], ["enter"], ["enter"]):
            quiet(t, a)
            a.press(*keys)
        quiet(t, a)
        expect(changes_state(t.repo) == changes_state(done), f"no rebase at {size}")
        a.press("u")
        quiet(t, a)
        a.press("enter")
        quiet(t, a)
        expect(changes_state(t.repo) == before, f"no undo at {size}")
        a.quit()


# ---- everyday local work: reading its modes, and what jj makes of the same command

OVERLAY = re.compile(r"┌─ (Describe [k-z]{8}|Revset|Actions|Choose [a-z ]+|Squash changes(?: · [k-z]{8})?|Review before applying · .*?|Help · .*?|Squash|Rebase)(?: ─|…)")


def overlay(s):
    """The frame over the panes as (title, rows inside, its row, its left column), or None. The scrollbar is cut off."""
    for y in range(s.rows):
        chars = "".join(c[0] or "\0" for c in s.cells[y])
        m = OVERLAY.search(chars)
        if m:
            x, right = m.start(), chars.index("┐", m.start())
            end = next((n for n in range(y + 1, s.rows) if s.cells[n][x][0] == "└"), s.rows)
            return m[1], [re.sub(r" *[█▀▄]$", "", cut(s, n, x + 1, right)) for n in range(y + 1, end)], y, x
    return None


def titled(title):
    return lambda s: (overlay(s) or ("",))[0].startswith(title)


def inside(s):
    return (overlay(s) or ("", []))[1]


def foot(s):
    return "\n".join(s.lines()[-2:])


def caret(s):
    """Where the terminal's own cursor shows, as (column, row), or None while it's hidden."""
    return (s.x, s.y) if s.modes.get(25, True) else None


def width(text):
    return sum(cell_width(c) for c in text)


def paste(text):
    return f"\x1b[200~{text}\x1b[201~"


def opened(a, steps):
    """Press groups of keys, each once the one before has been answered. A predicate instead of keys is waited for."""
    for step in steps:
        if callable(step):
            a.wait(step, "the mode that these keys open")
            a.p.settle(0.15)
        else:
            a.press(*step)
    a.p.settle(0.2)


def writes(t, body=""):
    """`logged` for the commands of everyday work: an environment, and a function that returns the calls that wrote."""
    log = t.tmp / "calls"
    log.touch()
    kinds = "new|edit|describe|abandon|squash|rebase|undo|restore|split|absorb|op(eration)? (revert|undo|restore)|bookmark [a-z]+"
    env = t.fake_jj(f"printf '%s\\n' \"$args\" >> {log}\n{body}")
    return env, lambda: [c for c in log.read_text().split("\n") if re.match(rf" (--\S+ )*({kinds}) ", c) and "--no-integrate-operation" not in c and " bookmark list " not in c]


def on_command(kind, action):
    """A fake jj's body that does this only for a command of this kind that really writes."""
    return f'case "$args" in *" --no-integrate-operation "*) ;; " --no-pager --color=never {kind} "*|" --"*" {kind} "*) {action};; esac'


def known(state, before):
    """changes_state with the change IDs that weren't there before made the same: jj draws them at random."""
    old = {r[0] for r in before}
    name = lambda c: c if c in old else "new"
    return sorted((name(r[0]), ",".join(map(name, r[1].split(","))), *r[2:]) for r in state)


def equals(t, done, before):
    got, want = (known(changes_state(r), before) for r in (t.repo, done))
    if got != want:
        raise Fail("the repository isn't what jj makes of the same command:\n" + "\n".join([f"  app {r}" for r in got if r not in want] + [f"  jj  {r}" for r in want if r not in got]))
    files = lambda r: {str(p.relative_to(r.path)): p.read_bytes() if p.is_file() else None for p in r.path.rglob("*") if p.relative_to(r.path).parts[0] not in (".jj", ".git")}
    expect(files(t.repo) == files(done), "the files on disk aren't those that jj leaves")


def once(t, a, calls, args, keys, says, selects=None, command=None):
    """Press these keys and require that jj then did what `args` do, once, in one operation, and that the app says so."""
    before, ops = changes_state(t.repo), len(t.repo.ops())
    done = twin(t, *args)
    more = len(done.ops()) - ops
    (t.tmp / "calls").write_text("")
    a.press(*keys)
    a.wait(lambda s: browsing(s) and message(s) == says, f"the graph with the message {says!r}", 20)
    a.p.settle(0.2)
    equals(t, done, before)
    expect(len(t.repo.ops()) == ops + more, f"{len(t.repo.ops()) - ops} operations instead of {more}")
    made = calls()
    expected = command or " ".join(args)
    if t.app.startswith("blood") and args[0] in ("new", "edit", "describe", "abandon", "squash"):
        # `done` above still uses plain IDs. Check both revision operands even when
        # the original log assertion checked only --from.
        def guard(commit):
            expect(re.fullmatch("[0-9a-f]{40}", commit), f"not a full commit ID: {commit}")
            return f"exactly({commit} & ::visible_heads(), 1)"
        expected = (f"squash --from {guard(args[2])} --into {guard(args[4])}" if args[0] == "squash"
                    else f"{args[0]} {guard(args[1])}")
    expect(len(made) == 1 and expected in made[0], f"jj was called as {made}, not once as {expected}")
    order = [c for c, _, _ in t.repo.order()]
    rows = [m[0] for r in graph(a.s) if (m := GRAPH_ID.search(r))]
    expect(count(a.s) == len(order) and all(c.startswith(r) for r, c in zip(rows, order)), "the graph doesn't show the result")
    if callable(selects):
        selects = selects()
    a.follow(selects or t.repo.read("log", "--no-graph", "-r", "@", "-T", "change_id"))


def nothing_done(t, state, calls=lambda: []):
    expect(not calls(), f"jj was called to write: {calls()}")
    now = t.repo.state(True)
    for k in state:
        expect(now[k] == state[k], f"{k} changed from {state[k]!r} to {now[k]!r}")


def working_copy(repo):
    return repo.read("log", "--no-graph", "-r", "@", "-T", "change_id")


def described(t, change):
    """The stored description, exactly."""
    return json.loads(t.repo.read("log", "--no-graph", "-r", change, "-T", "json(description)"))


# ---- n and e: a new child, and another working copy

@check("new-child", "n makes an empty child of the selected change at once, once, by its full commit ID: on the working copy, on a change below it, on the root; the child is selected and is the working copy")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a = t.start(env=env)
    for parent in (order[0], order[4], order[-1]):
        cursor(t, a, parent)
        once(t, a, calls, ["new", commit(t, parent)], ["n"], f"Created a new change on {parent[:8]}.")
    expect(all(t.path.joinpath(f).exists() is False for f in ("README.md", "src")), "the files of the old working copy are still on disk")
    a.quit()


@check("new-dirty", "n with an edit that jj hasn't seen: on another change it works and the edit stays in the change it was made in; on the working copy, which the edit has just rewritten, it is refused, and works once the graph shows the edit")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a, ops = t.start(), len(t.repo.ops())
    cursor(t, a, order[2])
    (t.path / "late.txt").write_text("late edit\n")
    a.press("n")
    a.wait(lambda s: message(s) == f"Created a new change on {order[2][:8]}.", "the confirmation", 20)
    new = working_copy(t.repo)
    a.follow(new)
    expect("late.txt" in t.repo.read("diff", "-r", order[0], "--name-only") and "late.txt" not in t.repo.read("file", "list", "-r", new), "the edit isn't in the old change")
    expect(not (t.path / "late.txt").exists() and len(t.repo.ops()) == ops + 2, f"{len(t.repo.ops()) - ops} operations instead of 2")
    (t.path / "later.txt").write_text("later edit\n")
    a.press("n")
    a.wait(lambda s: "has changed" in message(s), "the refusal", 20)
    expect(working_copy(t.repo) == new and len(t.repo.ops()) == ops + 3 and (t.path / "later.txt").exists(), "more than the edit was recorded")
    a.wait(lambda s: "later.txt" in "\n".join(preview(s)), "the graph catches up", 10)
    a.press("n")
    a.wait(lambda s: message(s) == f"Created a new change on {new[:8]}.", "the confirmation", 20)
    expect("later.txt" in t.repo.read("diff", "-r", new, "--name-only") and (t.path / "later.txt").exists(), "the edit isn't in its change")


@check("edit-change", "e makes the selected change the working copy at once, once, by its full commit ID; its files are on disk, it stays selected; an empty old one goes, as in jj")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a = t.start(env=env)
    for change in (order[3], order[1], order[6]):
        cursor(t, a, change)
        once(t, a, calls, ["edit", commit(t, change)], ["e"], f"{change[:8]} is now the working copy.", change)
    t.repo.jj("new", order[6])
    a.wait(lambda s: any("@" in r[:6] for r in graph(s)) and count(s) == len(t.repo.order()), "the empty change from outside")
    cursor(t, a, order[2])
    once(t, a, calls, ["edit", commit(t, order[2])], ["e"], f"{order[2][:8]} is now the working copy.", order[2])
    a.quit()


@check("edit-working-copy", "e on the working copy makes no operation")
def _(t):
    a, state = t.start(), t.repo.state(True)
    a.press("e")
    a.wait(lambda s: message(s) == f"{working_copy(t.repo)[:8]} is now the working copy.", "the confirmation")
    a.p.settle()
    nothing_done(t, state)


@check("edit-dirty", "e with an edit that jj hasn't seen: the edit stays in the change it was made in")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    cursor(t, a, order[2])
    (t.path / "late.txt").write_text("late edit\n")
    a.press("e")
    a.wait(lambda s: message(s) == f"{order[2][:8]} is now the working copy.", "the confirmation", 20)
    expect("late.txt" in t.repo.read("diff", "-r", order[0], "--name-only") and "late.txt" not in t.repo.read("file", "list", "-r", order[2]), "the edit isn't in the old change")
    expect(not (t.path / "late.txt").exists(), "the edit is on disk in another change")


@check("at-once-immutable", "e on an immutable change: jj's error, nothing changed; n on it works")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    config = t.config(f'revset-aliases."immutable_heads()" = "{order[3]}"\n')
    env, calls = writes(t)
    env |= config
    t.repo.env.update(config)
    order = [c for c, _, _ in t.repo.order()]
    fixed = next(c for c in order if t.repo.read("log", "--no-graph", "-r", c, "-T", "immutable") == "true")
    a, state = t.start(env=env), t.repo.state(True)
    cursor(t, a, fixed)
    a.press("e")
    a.wait(lambda s: browsing(s) and "immutable" in message(s), "jj's refusal in the status line")
    a.p.settle()
    nothing_done(t, state)
    expect(fixed.startswith(selected(a.s)), "the selection moved")
    once(t, a, calls, ["new", commit(t, fixed)], ["n"], f"Created a new change on {fixed[:8]}.")


@check("at-once-burst", "n, e, a, S, Enter, u, j and Esc pressed while an n is running start no other write; a burst of n makes one change; afterwards n works again")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t, on_command("new", "sleep 1"))
    a, ops = t.start(env=env), len(t.repo.ops())
    a.press("j")
    a.follow(order[1])
    a.write("nnn")
    a.p.pump(0.7)
    a.press("n", "e", "a", "S", "enter", "u", "esc", interval=0.03)
    a.wait(lambda s: message(s) == f"Created a new change on {order[1][:8]}.", "the confirmation", 20)
    a.p.pump(1.5)
    expect(browsing(a.s), "a key pressed during the write opened something")
    expect(len(calls()) == 1 and len(t.repo.ops()) == ops + 1, f"{calls()} ran, {len(t.repo.ops()) - ops} operations")
    new = working_copy(t.repo)
    a.follow(new)
    a.press("n")
    a.wait(lambda s: message(s) == f"Created a new change on {new[:8]}.", "a second new change", 20)
    expect(len(calls()) == 2, f"{calls()} ran")


@check("at-once-rewritten", "a change rewritten outside a moment ago is never written by its old commit: n and e say that it has changed, or act on the new one if the graph shows it")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a, refusals = t.start(env=env), 0
    for n, k in enumerate("nenene"):
        cursor(t, a, order[3])
        a.p.settle(0.2)
        (t.tmp / "calls").write_text("")
        t.repo.jj("describe", "-r", order[3], "-m", f"rewritten {n}")
        now, ops = commit(t, order[3]), t.repo.ops()
        a.press(k)
        a.wait(lambda s: "has changed" in message(s) or "Created" in message(s) or "is now" in message(s), "a refusal or the new commit", 20)
        if "has changed" in message(a.s):
            refusals += 1
            expect(not calls() and t.repo.ops() == ops, "something was written")
        else:
            revision = f"exactly({now} & ::visible_heads(), 1)" if t.app.startswith("blood") else now
            expect(len(calls()) == 1 and revision in calls()[0], f"{calls()} ran, on another commit than {now}")
        a.wait(lambda s: any(f"rewritten {n}" in r for r in graph(s)), "the graph catches up", 10)
        a.press("j", "k")
        a.p.settle(0.2)
    expect(refusals >= 2, f"only {refusals} of 6 came before the refresh, so this proves little")


@check("at-once-fails", "an n that jj reports as failed: its error shows, it isn't repeated, and n works afterwards")
def _(t):
    env, calls = writes(t, on_command("new", f'if [ ! -e "{t.tmp}/once" ]; then touch "{t.tmp}/once"; echo "Error: boom from new" >&2; exit 1; fi'))
    a, state = t.start(env=env), t.repo.state(True)
    a.press("n")
    a.wait(lambda s: browsing(s) and "boom from new" in message(s), "jj's error in the status line", 20)
    a.p.pump(2.5)
    nothing_done(t, state)
    expect(len(calls()) == 1, f"{calls()} ran")
    a.press("n")
    a.wait(lambda s: message(s).startswith("Created a new change on"), "n works", 20)
    expect(len(calls()) == 2, f"{calls()} ran")


@check("at-once-quit", "Ctrl+C while an n runs gives the terminal back at once, and the n still completes, once")
def _(t):
    env, calls = writes(t, on_command("new", "sleep 2"))
    a, ops = t.start(env=env), len(t.repo.ops())
    a.press("n")
    end = time.time() + 8
    while not calls() and time.time() < end:
        a.p.pump(0.05)
    a.press("ctrl+c")
    a.wait(lambda s: s.alt is None, "the terminal is back", 1.5)
    expect(a.p.wait(10) is not None, "still running 10 s later")
    a.restored()
    expect(len(calls()) == 1 and len(t.repo.ops()) == ops + 1, f"at the exit {calls()} had run and made {len(t.repo.ops()) - ops} operations")
    t.nothing_left()


@check("at-once-focused", "n and e act on the selected change with the preview focused or hidden")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a = t.start(env=env)
    cursor(t, a, order[2])
    a.press("tab")
    a.wait(focused, "the preview has focus")
    once(t, a, calls, ["edit", commit(t, order[2])], ["e"], f"{order[2][:8]} is now the working copy.", order[2])
    expect(focused(a.s), "the focus moved")
    a.press("p")
    a.wait(lambda s: divider(s) is None, "the preview is hidden")
    a.press("n")
    a.wait(lambda s: message(s) == f"Created a new change on {order[2][:8]}.", "the confirmation", 20)
    expect(divider(a.s) is None, "the preview came back")


# ---- the description editor inside the app

def describe(t, a, change):
    """Enter on this change opens its editor, with the caret after the text."""
    cursor(t, a, change)
    if is_port(a):
        a.p.pump(0.9)  # the port takes an Enter within 0.8 s of another for a held key, and opens nothing
    a.press("enter")
    a.wait(lambda s: titled(f"Describe {change[:8]}")(s) and caret(s), "the description editor with a caret")
    a.p.settle(0.2)


def is_port(a):
    return a.t.app.startswith("blood")


def editor_rows(a, s):
    """The rows of the editor's text. The port keeps the box's first two rows for a message, so the text never moves; the original
    starts at the top and moves the text down when it has something to say."""
    return inside(s)[2:] if is_port(a) else inside(s)


def text_at(a, rows, at, what="the editor"):
    """The editor's first rows and the caret, as (row, text column) among them."""
    above = 2 if is_port(a) else 0

    def right(s):
        o = overlay(s)
        return o and o[1][above:above + len(rows)] == rows and caret(s) == (o[3] + 1 + width(rows[at[0]][:at[1]]), o[2] + 1 + above + at[0])
    try:
        a.wait(right, "", 5)
    except Fail:
        o = overlay(a.s) or ("", [], 0, 0)
        raise Fail(f"{what} has {o[1][:len(rows) + 1]} with the caret at {caret(a.s)} (frame at {o[3], o[2]}), not {rows} with the caret at {at}")


@check("describe-save", "Enter opens the description with the caret at its end; ^S and ^D save it exactly, once, as jj does; the change stays selected and keeps its place")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a = t.start(env=env)
    for change, save, text in ((order[2], "ctrl+s", "more"), (order[0], "ctrl+d", "first words\n\nbody: q?j k/L\n  indented"), (order[5], "ctrl+s", "\n\n- a list\n- of two\n\n\n")):
        old = described(t, change).removesuffix("\n")
        describe(t, a, change)
        rows = old.split("\n")
        text_at(a, rows, (len(rows) - 1, len(rows[-1])))
        expect("^S save" in foot(a.s) and "Enter newline" in foot(a.s) and "Esc cancel" in foot(a.s), f"the footer is {foot(a.s)!r}")
        for n, line in enumerate(text.split("\n")):
            a.press(*["enter"] * bool(n))
            a.write(line)
        full = (old + text).split("\n")
        text_at(a, full, (len(full) - 1, len(full[-1])))
        once(t, a, calls, ["describe", commit(t, change), "--message", old + text], [save], f"Saved the description of {change[:8]}.", change, commit(t, change))
    a.quit()


@check("describe-escape", "Esc closes an unchanged description at once; a changed one asks first, any other key takes the question away, and Esc twice drops the text; nothing is written")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    describe(t, a, order[1])
    a.press("esc")
    a.wait(browsing, "Esc closes it")
    a.follow(order[1])
    a.p.settle()
    before = (graph(a.s), preview(a.s))
    old = described(t, order[1]).rstrip("\n")
    describe(t, a, order[1])
    a.write("X")
    a.press("esc")
    asks = "Unsaved changes. Esc again discards, ^S saves."
    a.wait(lambda s: asks in inside(s), "a question before the text is dropped")
    a.write("Y")
    a.wait(lambda s: asks not in s.text(), "typing on takes the question away")
    text_at(a, [old + "XY"], (0, len(old) + 2))
    a.write("\x7f\x7f")
    text_at(a, [old], (0, len(old)))
    a.press("esc")
    a.wait(browsing, "the text is the old one again, so Esc closes it")
    describe(t, a, order[1])
    text_at(a, [old], (0, len(old)))
    a.write("Z")
    a.press("esc")
    a.wait(lambda s: asks in inside(s), "the question")
    a.p.pump(0.1)
    a.press("esc")
    a.wait(browsing, "the second Esc closes it")
    a.p.settle()
    expect((graph(a.s), preview(a.s)) == before, "the screen isn't as before")
    nothing_done(t, state, calls)
    describe(t, a, order[1])
    text_at(a, [old], (0, len(old)), "a reopened editor")


@check("describe-unchanged", "saving an unchanged description closes the editor and makes no operation; the port doesn't call jj for it")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    t.repo.jj("describe", "-r", order[4], "-m", "subject\n\nbody\n\nend")
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    for change in (order[4], order[0]):
        describe(t, a, change)
        a.write("ab\x7f\x7f")
        a.press("ctrl+s")
        a.wait(browsing, "the editor closes")
        a.p.settle()
        a.follow(change)
    nothing_done(t, state, calls if t.app.startswith("blood") else lambda: [])


@check("describe-unchanged-odd", "the same for a description with characters that can't be shown: they stay", fixture="rich",
       known_ts="the editor holds the text without its control characters, and saving it unchanged writes that")
def _(t):
    change = next(c for c, _, d in t.repo.order() if d.startswith("case-hostile-desc"))
    t.repo.jj("new", "-r", change)
    t.repo.jj("config", "set", "--repo", 'revset-aliases."immutable_heads()"', "root()")
    text = described(t, change)
    a = t.start(TALL, env=writes(t)[0])
    cursor(t, a, change)
    a.press("enter")
    a.wait(titled("Describe"), "the editor")
    a.press("ctrl+s")
    a.wait(browsing, "the editor closes", 20)
    expect(described(t, change) == text, "the stored description lost characters")


@check("describe-empty", "a description can be emptied, and one written for a change without any")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a = t.start(env=env)
    describe(t, a, order[3])
    a.write("\x15")
    text_at(a, [""], (0, 0))
    once(t, a, calls, ["describe", commit(t, order[3]), "--message", ""], ["ctrl+s"], f"Saved the description of {order[3][:8]}.", order[3], commit(t, order[3]))
    a.wait(lambda s: preview(s)[0] == "(no description)", "the preview says that there is none")
    describe(t, a, order[3])
    a.write("again")
    once(t, a, calls, ["describe", commit(t, order[3]), "--message", "again"], ["ctrl+s"], f"Saved the description of {order[3][:8]}.", order[3], commit(t, order[3]))


@check("describe-paste", "a pasted text with line ends of every kind, a tab, wide characters, control characters and the bytes of ^S and ^D goes into the description as text and does nothing else")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    describe(t, a, order[2])
    a.write("\x15")
    a.write(paste("one\r\ntwo 漢字 é 😀\n\tq\x13\x04j red\x07\nlast"))
    text_at(a, ["one", "two 漢字 é 😀", "  qj red", "last"], (3, 4))
    a.p.pump(0.5)
    expect(titled("Describe")(a.s), "the paste closed the editor")
    nothing_done(t, state, calls)
    a.write("\x1b[200~ and sp")
    a.p.pump(0.3)
    a.write("lit\x1b[201~!")
    text_at(a, ["one", "two 漢字 é 😀", "  qj red", "last and split!"], (3, 15))
    text = "one\ntwo 漢字 é 😀\n\tqj red\nlast and split!"
    once(t, a, calls, ["describe", commit(t, order[2]), "--message", text], ["ctrl+s"], f"Saved the description of {order[2][:8]}.", order[2], commit(t, order[2]))


@check("describe-lines", "Up, Down, ^A and ^E in the line, Home and End in the whole text, Backspace and Delete work across the lines of a description, over wide characters too")
def _(t):
    change = t.repo.order()[1][0]
    a = t.start()
    describe(t, a, change)
    a.write("\x15")
    a.write(paste("abc\n漢字xy\n\nlast"))
    for keys, rows, at in ((["up"], None, (2, 0)), (["up"], None, (1, 2)), (["left", "left"], None, (1, 0)), (["left"], None, (0, 3)), (["right"], None, (1, 0)), (["delete"], ["abc", "字xy", "", "last"], (1, 0)),
                           (["bs"], ["abc字xy", "", "last"], (0, 3)), (["enter"], ["abc", "字xy", "", "last"], (1, 0)), (["ctrl+e"], None, (1, 3)), (["delete"], ["abc", "字xy", "last"], (1, 3)), (["ctrl+a"], None, (1, 0)), (["down"], None, (2, 0)), (["home"], None, (0, 0)), (["end"], None, (2, 4)),
                           (["ctrl+u"], ["abc", "字xy", ""], (2, 0)), (["bs"], ["abc", "字xy"], (1, 3))):
        rows = last = rows or last if "last" in locals() else rows or ["abc", "漢字xy", "", "last"]
        for k in keys:
            a.write({"delete": "\x1b[3~", "bs": "\x7f"}.get(k) or key(k))
        text_at(a, rows, at, f"after {keys} the editor")


@check("describe-long", "a description longer than the editor and wider than it scrolls and wraps: the caret stays inside the frame, and all of the text is saved")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a = t.start(SMALL, env=env)
    describe(t, a, order[1])
    lines = [f"line {n:02d} " + "word " * (n % 40) + "x" * (n * 7 % 90) for n in range(1, 61)]
    a.write("\x15" + paste("\n".join(lines)))
    within = lambda s: (o := overlay(s)) and caret(s) and o[3] < s.x < s.cols - 1 and o[2] < s.y <= o[2] + len(o[1])
    a.wait(lambda s: lines[-1][-20:] in s.text() and within(s), "the end of the text with the caret")
    for k in ["up"] * 8 + ["pageup", "pagedown", "home", "end"]:
        a.press(k)
        a.p.settle(0.1)
        expect(within(a.s), f"the caret left the frame after {k}: {caret(a.s)}")
    a.press(*["up"] * 300)
    a.wait(lambda s: editor_rows(a, s)[0].startswith("line 01") and within(s), "the start of the text")
    a.press("ctrl+s")
    a.wait(lambda s: browsing(s) and "Saved" in message(s), "the confirmation", 20)
    expect(described(t, order[1]) == "\n".join(lines).rstrip() + "\n" and len(calls()) == 1, "the text was changed on its way")


@check("describe-twice", "^S pressed again while the first one is being written writes nothing more, and keys pressed then don't reach the text or the graph")
def _(t):
    change = t.repo.order()[1][0]
    env, calls = writes(t, on_command("describe", "sleep 1"))
    a, ops = t.start(env=env), len(t.repo.ops())
    describe(t, a, change)
    a.write(" plus\x13\x13")
    a.p.pump(0.6)
    a.write("\x13x\rn\x04")
    a.wait(lambda s: browsing(s) and message(s) == f"Saved the description of {change[:8]}.", "the confirmation", 20)
    a.p.pump(1.5)
    expect(browsing(a.s) and len(calls()) == 1 and len(t.repo.ops()) == ops + 1, f"{calls()} ran, {len(t.repo.ops()) - ops} operations")
    expect(described(t, change).endswith(" plus\n"), "another text was saved")


@check("describe-fails", "a save that jj reports as failed keeps the editor open with the text and shows the error; saving again works")
def _(t):
    change = t.repo.order()[1][0]
    env, calls = writes(t, on_command("describe", f'if [ ! -e "{t.tmp}/once" ]; then touch "{t.tmp}/once"; echo "Error: boom from describe" >&2; exit 1; fi'))
    a, state = t.start(env=env), t.repo.state(True)
    old = described(t, change).rstrip("\n")
    describe(t, a, change)
    a.write(" kept")
    a.press("ctrl+s")
    a.wait(lambda s: titled("Describe")(s) and "boom from describe" in "\n".join(inside(s)), "the error in the open editor", 20)
    expect(old + " kept" in inside(a.s) and caret(a.s), "the text or the caret is gone")
    a.p.pump(2.5)
    nothing_done(t, state)
    expect(len(calls()) == 1, f"{calls()} ran")
    a.write("!")
    a.wait(lambda s: old + " kept!" in inside(s), "typing goes on")
    a.press("ctrl+s")
    a.wait(lambda s: browsing(s) and message(s) == f"Saved the description of {change[:8]}.", "the confirmation", 20)
    expect(described(t, change) == old + " kept!\n" and len(calls()) == 2, "the second save went wrong")


@check("describe-hangs", "a save that hangs is stopped after 30 s: the editor is still open with the text and an error, and nothing is repeated", slow=True)
def _(t):
    change = t.repo.order()[1][0]
    env, calls = writes(t, on_command("describe", "exec sleep 600"))
    a, state = t.start(env=env), t.repo.state(True)
    describe(t, a, change)
    a.write(" kept")
    a.wait(lambda s: titled("Describe")(s) and " kept" in "\n".join(inside(s)), "the edit before saving")
    a.press("ctrl+s")
    a.hold(lambda s: titled("Describe")(s) and " kept" in "\n".join(inside(s)), "the text shows for 25 s", 25)
    a.wait(lambda s: titled("Describe")(s) and ERROR.search("\n".join(inside(s)[:3])) and " kept" in "\n".join(inside(s)), "an error above the text", 20)
    a.p.pump(3)
    nothing_done(t, state)
    expect(len(calls()) == 1, f"{calls()} ran")
    a.quit("ctrl+c")
    t.nothing_left(5)


@check("describe-stale", "a change rewritten outside while its editor is open: the screen stays, ^S writes nothing and says that it has changed, and the text is kept")
def _(t):
    change = t.repo.order()[2][0]
    env, calls = writes(t)
    a = t.start(env=env)
    describe(t, a, change)
    a.write(" mine")
    a.p.settle()
    before = picture(a.s)
    t.repo.jj("describe", "-r", change, "-m", "theirs")
    a.hold(lambda s: picture(s) == before, "nothing changes in the open editor", 5)
    state = t.repo.state(True)
    a.press("ctrl+s")
    a.wait(lambda s: titled("Describe")(s) and "has changed" in "\n".join(inside(s)), "the refusal in the editor", 20)
    expect(" mine" in "\n".join(inside(a.s)), "the text is gone")
    nothing_done(t, state, calls)
    a.press("esc")
    a.p.pump(0.2)
    a.press("esc")
    a.wait(lambda s: browsing(s) and any("theirs" in r for r in graph(s)), "after Esc the graph catches up", 10)


@check("describe-unrelated", "an outside change elsewhere doesn't stop a save, and the text goes to the change that was opened")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    describe(t, a, order[4])
    a.write(" mine")
    t.repo.jj("new", "--no-edit", "-m", "elsewhere", order[8])
    a.press("ctrl+s")
    a.wait(lambda s: browsing(s) and message(s) == f"Saved the description of {order[4][:8]}.", "the confirmation", 20)
    a.follow(order[4])
    expect(described(t, order[4]).endswith(" mine\n"), "the text is missing")
    a.wait(lambda s: any("elsewhere" in r for r in graph(s)), "the outside change shows", 10)


@check("describe-immutable", "saving a description of an immutable change: jj's refusal in the editor, with the text")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env = t.config(f'revset-aliases."immutable_heads()" = "{order[3]}"\n')
    t.repo.env.update(env)
    fixed = next(c for c, _, _ in t.repo.order() if t.repo.read("log", "--no-graph", "-r", c, "-T", "immutable") == "true")
    a, state = t.start(env=env), t.repo.state(True)
    describe(t, a, fixed)
    a.write(" no")
    a.press("ctrl+s")
    a.wait(lambda s: titled("Describe")(s) and "immutable" in "\n".join(inside(s)), "the refusal in the editor", 20)
    expect(" no" in "\n".join(inside(a.s)), "the text is gone")
    nothing_done(t, state)


# ---- text fields: every one takes every key as text

FORM = [["space"], titled("Actions"), ["/", *"squash"], ["enter"], titled("Squash changes")]
FIELDS = {  # how to open it, the column where its text starts, and what leaves it for the graph
    "describe": ([["enter"], titled("Describe"), ["ctrl+u"]], lambda s: overlay(s)[3] + 1, ["esc", "esc"]),
    "revset": ([["L"], titled("Revset"), ["ctrl+u"]], lambda s: overlay(s)[3] + 3, ["esc"]),
    "search": ([["/"], lambda s: "Type to search" in s.lines()[1]], lambda s: status_field(s), ["esc"]),
    "files": ([["l"], lambda s: "files of" in s.lines()[2], ["/"], lambda s: "Enter keep filter" in foot(s)], lambda s: status_field(s), ["esc", "esc"]),
    "menu": ([["space"], titled("Actions"), ["/"]], lambda s: overlay(s)[3] + 3, ["esc", "esc"]),
    "destination": ([["S"], lambda s: "Squash from" in s.lines()[2], ["/"], titled("Choose destination")], lambda s: overlay(s)[3] + 3, ["esc", "esc", "esc"]),
    "rebase-destination": ([["r"], choosing, ["/"], titled("Choose destination")], lambda s: overlay(s)[3] + 3, ["esc", "esc", "esc"]),
    "form-description": ([*FORM, ["j", "j", "enter"], lambda s: "Enter save description" in foot(s)], lambda s: overlay(s)[3] + 1, ["esc", "esc"]),
    "form-destination": ([*FORM, ["enter"], lambda s: "destinations" in s.text(), ["/"]], lambda s: overlay(s)[3] + 3, ["esc", "esc", "esc"]),
}


# The port edits the destination's whole description there, in an editor of several lines, and so wants a destination first.
PORT_FIELDS = {
    "form-description": ([*FORM, ["enter"], lambda s: "destinations" in s.text(), lambda s: " ▶ " in s.text(), ["enter"], lambda s: "Preview ready." in s.text(), ["j", "j", "enter"], lambda s: "^S keep text" in foot(s), ["ctrl+u"]],
                         lambda s: overlay(s)[3] + 1, ["esc", "esc", "esc"]),
}


def field(app, name):
    return PORT_FIELDS.get(name, FIELDS[name]) if app.startswith("blood") else FIELDS[name]


def status_field(s):
    """The column after the slash of the field in the status line."""
    row = "".join(c[0] or "\0" for c in s.cells[1])
    m = re.search(r"revisions(?: · context view|  ·  \S+ load 200 more)?  /", row)
    return m.end() if m else -9


def holds(a, name, text, at, after):
    """The field's text and the caret's place in it."""
    def right(s):
        if not caret(s) or (name not in ("search", "files") and not overlay(s)):
            return False
        x0 = field(a.t.app, name)[1](s)
        row = cut(s, s.y, x0, s.cols)
        return s.x == x0 + width(text[:at]) and (not text or row.startswith(text) and row[len(text):len(text) + 1] in ("", " ", "│", "█"))
    try:
        a.wait(right, "", 5)
    except Fail:
        raise Fail(f"after {after!r} the field's row is {cut(a.s, a.s.y, 0, a.s.cols)!r} with the caret at {caret(a.s)}, not {text!r} with the caret after {at} characters")


def leave(a, name):
    for k in field(a.t.app, name)[2]:
        a.p.pump(0.15)
        a.press(k)
    a.wait(browsing, "Esc leaves for the graph")
    a.p.settle()


ASCII = "".join(map(chr, range(33, 127)))
EDITS = [("abc def ghi", "abc def ghi", 11), (key("left"), None, 10), ("X", "abc def ghXi", 11), (key("home"), None, 0), ("Y", "Yabc def ghXi", 1), (key("end"), None, 13), ("Z", "Yabc def ghXiZ", 14),
         ("\x7f", "Yabc def ghXi", 13), (key("left") * 2, None, 11), ("\x1b[3~", "Yabc def ghi", 11), ("\x01", None, 0), ("\x06", None, 1), ("\x02", None, 0), ("\x05", None, 12), ("\x17", "Yabc def ", 9),
         (key("left") * 4, None, 5), ("\x0b", "Yabc ", 5), ("\x15", "", 0), ("one two", "one two", 7), ("\x08", "one tw", 6), (key("left") * 3, None, 3), ("\x15", " tw", 0), ("\x05\x15", "", 0)]
PASTES = [("p1 p2q\x07\x13end", "p1 p2qend"), ("j k?q/ ", "j k?q/ "), ("漢字 é 😀", "漢字 é 😀")]
for _name in FIELDS:
    def _(t, name=_name):
        env, calls = writes(t)
        a, state = t.start(env=env), t.repo.state(True)
        a.press("j")
        a.follow(t.repo.order()[1][0])
        a.p.settle()
        before = (graph(a.s), preview(a.s))
        opened(a, field(t.app, name)[0])
        for part in (ASCII[:32], ASCII[32:64], ASCII[64:], "a b  c"):
            a.write(part)
            holds(a, name, part, len(part), part)
            a.write("\x05\x15")
            holds(a, name, "", 0, "^U")
        leave(a, name)
        expect((graph(a.s), preview(a.s)) == before, "the screen isn't as before")
        nothing_done(t, state, calls)
    check(f"field-{_name}-letters", f"field {_name}: every printable character is text in it and does nothing else; Esc then leaves the screen and the repository as they were")(_)

    def _(t, name=_name):
        a = t.start()
        opened(a, field(t.app, name)[0])
        text = ""
        for data, new, at in EDITS:
            text = text if new is None else new
            a.write(data)
            holds(a, name, text, at, data)
        leave(a, name)
    check(f"field-{_name}-editing", f"field {_name}: Left, Right, Home, End, Backspace, Delete and ^A ^E ^B ^F ^K ^U ^W edit as in the original, with the caret in its place")(_)

    if _name == "describe":
        continue  # it takes several lines, so it has checks of its own

    def _(t, name=_name):
        env, calls = writes(t)
        a, state = t.start(env=env), t.repo.state(True)
        opened(a, field(t.app, name)[0])
        for data, text in PASTES:
            a.write(paste(data))
            a.p.settle(0.3)
            holds(a, name, text, len(text), paste(data))
            if text:
                a.write("\x7f")
                holds(a, name, text[:-1], len(text) - 1, "Backspace")
            a.write("\x05\x15")
        a.write("漢字é😀x")
        holds(a, name, "漢字é😀x", 5, "wide characters")
        a.write(key("left") * 2 + "\x7f")
        holds(a, name, "漢字😀x", 2, "Left twice and Backspace")
        a.write("\x05\x15")
        a.write(paste("0123456789" * 30))  # typed, each character would start a jj in the original's destination lists
        a.p.settle(0.4)
        s = a.s
        expect(caret(s) and field(t.app, name)[1](s) < s.x < s.cols and "456789" in cut(s, s.y, 0, s.cols), f"the end of a long text doesn't show at the caret: {cut(s, s.y, 0, s.cols)!r}, {caret(s)}")
        a.write("\x05\x15")
        holds(a, name, "", 0, "^U in a long text")
        leave(a, name)
        nothing_done(t, state, calls)
    check(f"field-{_name}-paste", f"field {_name}: pasted text loses its control characters and triggers nothing; wide characters take two columns; a text longer than the field scrolls")(_)


def pastes(t, names, cases):
    """Paste each text into each of these fields, and name every field that shows something else than expected."""
    env, calls = writes(t)
    a, state, bad = t.start(env=env), t.repo.state(True), []
    for name in names:
        opened(a, field(t.app, name)[0])
        for data, text in cases:
            a.write(paste(data))
            a.p.settle(0.3)
            try:
                holds(a, name, text, len(text), paste(data))
            except Fail as e:
                bad.append(f"{name}: {e}")
            if data == "a\tb":
                a.write("\x7f\x7f")
                try:
                    holds(a, name, "a", 1, "delete b and one tab")
                except Fail as e:
                    bad.append(f"{name}: {e}")
            a.write("\x05\x15")
            holds(a, name, "", 0, "^U")
        leave(a, name)
        a.p.pump(0.9)  # see describe()
    nothing_done(t, state, calls)
    expect(not bad, f"{len(bad)} of {len(names) * len(cases)} pastes came out differently:\n    " + "\n    ".join(bad))


@check("field-line-ends", "a paste into any one-line field loses its line ends, a tab stays and takes two columns, and a text of nothing but line ends adds nothing")
def _(t):
    names = [n for n in FIELDS if n != "describe" and not (n == "form-description" and t.app.startswith("blood"))]  # those take several lines
    # The combined case also checks trailing and all-control pastes. Exercise the
    # separators individually; a tab drawn as two spaces must still edit as one.
    pastes(t, names, [("p1\r\np2\tq\n", "p1p2  q"), ("\r\r\n", ""),
                      ("a\rb", "ab"), ("a\nb", "ab"), ("a\r\nb", "ab"), ("a\tb", "a  b")])


@check("describe-line-ends", "CR, LF and CRLF each insert one newline; a two-column tab saves as one tab byte")
def _(t):
    a = t.start()
    change = t.repo.order()[0][0]
    opened(a, field(t.app, "describe")[0])
    rows = ["A"]
    a.write("A")
    for sep, letter in zip(("\r", "\n", "\r\n"), "BCD"):
        a.write(paste(sep + letter))
        rows.append(letter)
        text_at(a, rows, (len(rows) - 1, 1), repr(sep))
    a.write(paste("\tE"))
    text_at(a, ["A", "B", "C", "D  E"], (3, 4), "tab")
    a.press("ctrl+s")
    a.wait(lambda s: browsing(s) and "Saved" in message(s), "description saved", 20)
    stored = described(t, change).encode()
    expect(stored == b"A\nB\nC\nD\tE\n", f"stored bytes: {stored!r}")


@check("field-tab-value", "a pasted tab occupies two columns but remains one tab in the revset sent to jj", cli_only=True)
def _(t):
    # Recent history is deliberately read-only on Blood. Observe the actual
    # argument to jj instead. The helper reads the log without invoking jj.
    log = t.tmp / "revset-args"
    env = t.fake_jj(f"""printf '%s\\0' "$@" >> "{log}" """)
    a = t.start(env=env)
    opened(a, field(t.app, "revset")[0])
    a.write(paste("main\t|\troot()"))
    holds(a, "revset", "main  |  root()", 15, "two tabs")
    a.press("enter")
    a.wait(browsing, "the revset applied")
    expect(b"main\t|\troot()" in log.read_bytes().split(b"\0"), "jj did not receive literal tabs")


@check("field-paste-id", "an ID pasted into the search with the line end it was copied with finds its change")
def _(t):
    change, a = t.repo.order()[7][0], t.start()
    a.press("/")
    a.wait(searching, "the field")
    a.write(paste(change[:12] + "\n"))
    a.wait(lambda s: s.lines()[1].endswith("1 of 1"), f"one match for {change[:12]}")
    a.follow(change)


@check("field-paste-sequences", "escape sequences in a pasted text are left out whole in every field, the description's editors too, and move nothing")
def _(t):
    pastes(t, list(FIELDS), [("red\x1b[31m and\x1b[0m not", "red and not"), ("j k?q/ \x1b[A\x1b", "j k?q/ ")])


# Each boundary is exercised separately. A tag after each scalar makes loss, duplication
# and reordering visible even for the repeated 3- and 4-byte characters.
UTF8_SPLITS = [(ch, cut_at) for ch in "é漢😀" for cut_at in range(1, len(ch.encode()))]


def split_batch(a, name, gap, pasted):
    """Seven writes and one redraw check for all six splits, in one paste or as keys."""
    chunk = b"\x1b[200~" if pasted else b""
    expected = ""
    for (ch, cut_at), tag in zip(UTF8_SPLITS, "nearSq", strict=True):
        raw = ch.encode()
        a.write(chunk + raw[:cut_at])
        a.p.pump(gap)
        chunk = raw[cut_at:] + tag.encode()
        expected += ch + tag
    a.write(chunk + (b"\x1b[201~" if pasted else b""))
    label = f"{name} {'pasted' if pasted else 'typed'}, {gap:g}s: é/1 漢/1 漢/2 😀/1 😀/2 😀/3"
    holds(a, name, expected, len(expected), label)
    a.write("\x05\x15")
    holds(a, name, "", 0, "^U")


def check_splits(t, names, gaps):
    env, calls = writes(t)
    a, state, bad = t.start(env=env), t.repo.state(True), []
    for name in names:
        opened(a, field(t.app, name)[0])
        for gap in gaps:
            for pasted in (False, True):
                try:
                    split_batch(a, name, gap, pasted)
                except Fail as exc:
                    bad.append(str(exc))
                    a.alive()
                    a.write("\x05\x15")
                    holds(a, name, "", 0, "reset after a lost character")
        leave(a, name)
    nothing_done(t, state, calls)
    expect(not bad, f"{len(bad)} UTF-8 batches failed:\n    " + "\n    ".join(bad))


@check("field-split-character", "typed and bracket-pasted é, 漢 and 😀 in all fields at every byte boundary, 20/100/300 ms gaps")
def _(t):
    check_splits(t, FIELDS, (0.02, 0.1, 0.3))


for _name in FIELDS:
    check(f"field-{_name}-split-slow", f"{_name}: every UTF-8 split typed and pasted across 2.1 s gaps", slow=True)(
        lambda t, name=_name: check_splits(t, [name], (2.1,)))


@check("field-invalid-bytes", "malformed UTF-8 cannot eat the following keys or Esc, leave residue, or run an action")
def _(t):
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    start = selected(a.s)
    for name in FIELDS:
        opened(a, field(t.app, name)[0])
        # Stray continuation, illegal lead, overlong encoding and interrupted 3/4-byte scalars.
        # The following letters are commands outside a field. Every one must arrive as text.
        data = b"\x80n\xffe\xc0\xafa\xe6r\xf0\x9fS\xbfq"
        for part in (b"\x80n", b"\xffe", b"\xc0\xafa", b"\xe6r", b"\xf0\x9fS", b"\xbfq"):
            a.write(part)
            holds(a, name, chr(part[-1]), 1, f"{name}: {part!r}")
            a.write("\x05\x15")
            holds(a, name, "", 0, "^U")
        a.write(b"\x1b[200~" + data + b"\x1b[201~")
        text = data.decode(errors="replace")
        holds(a, name, text, len(text), f"{name}: malformed paste")
        # Interrupt a partial sequence with Esc. Send its late continuation after
        # returning to the graph; it must not become a key in the next mode.
        a.write(b"\xe6\xbc\x1b")
        a.p.pump(0.2)
        for k in field(t.app, name)[2][1:]:
            a.press(k)
            a.p.pump(0.15)
        a.wait(browsing, f"Esc after incomplete UTF-8 in {name}")
        a.p.settle()
        before = picture(a.s)
        a.write(b"\xa2\x80\xbf")
        a.p.pump(0.3)
        a.alive()
        expect(browsing(a.s) and selected(a.s) == start and picture(a.s) == before,
               f"continuations after leaving {name} changed the screen")
        nothing_done(t, state, calls)

@check("field-invalid-burst", "two invalid bytes interleaved with n and e leave both letters in the field",
       known_ts="in a single write of 80 6e ff 65 the original drops the n")
def _(t):
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    opened(a, field(t.app, "revset")[0])
    a.write(b"\x80n\xffe")
    a.p.settle(0.3)
    nothing_done(t, state, calls)
    holds(a, "revset", "ne", 2, "80 6e ff 65")
    leave(a, "revset")


@check("field-paste-interrupt", "a pasted text with the byte of ^C in it goes into every field without that byte, and doesn't quit")
def _(t):
    pastes(t, list(FIELDS), [("one\x03two", "onetwo")])

# ---- a: abandoning a change

def review_it(a, title):
    a.wait(lambda s: review(s)[:1] and title in review(s)[0], f"a review titled {title!r}", 20)
    a.p.settle()


def apply_once(t, a, calls, args, says, selects=None, command=None):
    """Enter in the review, checked as `once` does."""
    a.p.pump(0.9)
    once(t, a, calls, args, ["enter"], says, selects, command)


def moved_on_disk(t, done):
    """The paths, outside jj's own folders, whose files differ between the repository's working copy and that of a twin."""
    def files(r):
        return {str(p.relative_to(r.path)): p.read_bytes() for p in r.path.rglob("*") if p.is_file() and p.relative_to(r.path).parts[0] not in (".jj", ".git")}
    old, new = files(t.repo), files(done)
    return sorted(p for p in old.keys() | new.keys() if old.get(p) != new.get(p))


def on_disk(t, a, *paths):
    """The port's review names the files that change on disk. The original says nothing about them."""
    if not t.app.startswith("blood"):
        return
    seen = "\n".join(review(a.s))
    expect(("This changes files on disk." in seen) == bool(paths), f"files on disk change: {bool(paths)}, but the review says {seen[:300]!r}")
    expect(all(p in seen for p in paths), f"the review doesn't name all of {paths}")


def labelled(t, change):
    return f"{change[:8]} / {commit(t, change)[:12]} {t.repo.subject(change).split(chr(10))[0] or '(no description)'}"


@check("abandon-apply", "a reviews abandoning the selected change with what depends on it; Enter does it once, as jj does: in the middle, at a tip, with a bookmark, with an empty and with a full working copy; see abandon-selects for the selection")
def _(t):
    g = grow(t)
    t.repo.jj("bookmark", "create", "on-d", "-r", g["D"])
    env, calls = writes(t)
    a = t.start(TALL, env=env)
    for name in "BEDXY":
        change = g[name]
        (t.tmp / "calls").write_text("")
        cursor(t, a, change)
        state = t.repo.state(True)
        a.press("a")
        review_it(a, "Abandon preview")
        rows = review(a.s)
        expect(rows[0] == "Review before applying · Abandon preview" and rows[1] == f"Source {change[:8]} / {commit(t, change)[:12]}", f"the review starts with {rows[:2]}")
        for line in [f"Abandon {labelled(t, change)}", "Descendants may be rewritten and conflicts may result.", *(labelled(t, c) for c in descendants(t, change))]:
            expect(line in rows, f"the review lacks {line!r}")
        expect("Enter apply" in foot(a.s) and "Esc cancel" in foot(a.s), f"the footer is {foot(a.s)!r}")
        done = twin(t, "abandon", commit(t, change))
        moved = moved_on_disk(t, done)
        expect(moved == {"X": ["X.txt"], "Y": ["Y.txt"]}.get(name, []), f"the test expects other files than jj changes: {moved}")
        on_disk(t, a, *moved)
        nothing_done(t, state, calls)
        anywhere = lambda: next(c for c, _, _ in t.repo.order() if c.startswith(selected(a.s)))
        apply_once(t, a, calls, ["abandon", commit(t, change)], f"Abandoned {change[:8]}.", anywhere)
        expect(change[:8] not in "\n".join(graph(a.s)), "the change is still in the graph")
    a.quit()


@check("abandon-selects", "after an abandon in the middle of the graph the first revision is selected, and shown")
def _(t):
    change = t.repo.order()[6][0]
    a = t.start()
    cursor(t, a, change)
    a.press("a")
    review_it(a, "Abandon preview")
    a.p.pump(0.9)
    a.press("enter")
    a.wait(lambda s: browsing(s) and message(s) == f"Abandoned {change[:8]}.", "the confirmation", 20)
    a.p.settle()
    a.follow(t.repo.order()[0][0], 3)


@check("abandon-escape", "Esc in the review of an abandon goes back to the graph as it was; a again and p prepare it anew; other keys do nothing in it")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    cursor(t, a, order[4])
    a.p.settle()
    before = (graph(a.s), preview(a.s))
    for _ in range(2):
        a.press("a")
        review_it(a, "Abandon preview")
        first = review(a.s)
        for k in ("a", "n", "e", "S", "j", "k", "tab", "q", "?", "space", "m", "p"):
            a.press(k)
            a.p.settle(0.15)
            a.wait(lambda s: review(s) == first, f"the same review after {k}")
        a.press("esc")
        a.wait(browsing, "Esc closes it")
        a.p.settle()
        a.follow(order[4])
        expect((graph(a.s), preview(a.s)) == before, "the screen isn't as before")
    nothing_done(t, state, calls)


@check("abandon-stale", "the repository changed since the review of an abandon: Enter writes nothing and says so")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a = t.start(env=env)
    cursor(t, a, order[3])
    a.press("a")
    review_it(a, "Abandon preview")
    a.p.pump(0.9)
    t.repo.jj("bookmark", "create", "outside", "-r", order[6])
    state = t.repo.state(True)
    a.press("enter")
    a.wait(lambda s: "Repository changed since this preview" in s.text(), "the refusal", 20)
    a.p.settle()
    nothing_done(t, state, calls)
    if not browsing(a.s):
        a.press("esc")
        a.wait(browsing, "Esc closes it")


@check("abandon-immutable", "abandoning an immutable change: jj's refusal, before or after Enter, and nothing changed")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env = t.config(f'revset-aliases."immutable_heads()" = "{order[3]}"\n')
    t.repo.env.update(env)
    fixed = next(c for c, _, _ in t.repo.order() if t.repo.read("log", "--no-graph", "-r", c, "-T", "immutable") == "true")
    a, state = t.start(env=env), t.repo.state(True)
    cursor(t, a, fixed)
    a.press("a")
    a.wait(lambda s: review(s) or "immutable" in message(s), "a review or a refusal", 20)
    if review(a.s):
        a.p.pump(0.9)
        a.press("enter")
    a.wait(lambda s: "is immutable" in s.text(), "jj's refusal", 20)
    a.p.settle()
    nothing_done(t, state)


@check("abandon-twice", "Enter pressed twice, and a and n behind it, abandon one change")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t, on_command("abandon", "sleep 1"))
    a, ops = t.start(env=env), len(t.repo.ops())
    cursor(t, a, order[3])
    a.press("a")
    review_it(a, "Abandon preview")
    a.p.pump(0.9)
    a.press("enter")
    a.p.pump(0.5)
    a.press("enter", "a", "n", "enter", interval=0.03)
    a.wait(lambda s: browsing(s) and message(s) == f"Abandoned {order[3][:8]}.", "the confirmation", 20)
    a.p.pump(1.5)
    expect(browsing(a.s) and len(calls()) == 1 and len(t.repo.ops()) == ops + 1, f"{calls()} ran, {len(t.repo.ops()) - ops} operations")


# ---- S: squashing a whole change into one chosen in the graph

SQUASHING = "All files · Keep destination description"


def squashing(s):
    return s.rows > 4 and s.lines()[2].startswith("Squash from ●") and not covered(s)


def squash_into(t, a, source, dest):
    cursor(t, a, source)
    a.press("S")
    a.wait(squashing, "S starts choosing a destination")
    a.p.settle(0.15)
    expect(hint(a.s) == [f"Squash from ● {source[:8]} → choose a destination", SQUASHING], f"the hint is {hint(a.s)}")
    expect(pane_title(a.s) == "Squash: choose destination" and marked(a.s) == {source[:8]}, f"title {pane_title(a.s)!r}, ● on {marked(a.s)}")
    cursor(t, a, dest)
    a.wait(lambda s: hint(s) == [f"Squash from ● {source[:8]} → {dest[:8]}", SQUASHING], "the hint names the destination")


@check("squash-start", "S marks the source, names the mode, and takes only the keys that fit it: Tab, m, @, ?, q, n, e, a, Enter on the source and pasted text start nothing; p, PageDown and ^L work; Esc cancels")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    squash_into(t, a, order[2], order[4])
    a.p.settle()
    before = picture(a.s)
    for k in ("j/k destination", "Enter preview", "/ search", "Esc cancel"):
        expect(k in a.s.lines()[-1], f"the footer lacks {k!r}: {a.s.lines()[-1]!r}")
    for data in ("\t", "m", "@", "?", "q", "n", "e", "a", "S", "r", "u", "l", "L", "w", "d", " ", "[", "'", key("ctrl+r"), key("home"), key("end"), paste("\r\r")):
        a.write(data)
        a.p.settle(0.15)
        a.alive()
        expect(picture(a.s) == before, f"{data!r} changed the screen")
    a.press("p")
    a.wait(lambda s: divider(s) is None and squashing(s), "p hides the preview")
    a.press("p", "k", "k")
    a.wait(lambda s: divider(s) and hint(s)[0].endswith("choose a destination"), "back on the source")
    a.press("enter")
    a.wait(lambda s: squashing(s) and "Choose another destination" in s.lines()[1], "the source can't be the destination")
    a.press("esc")
    a.wait(lambda s: browsing(s) and message(s) == "Cancelled." and not marked(s), "Esc cancels")
    a.follow(order[2])
    nothing_done(t, state, calls)


@check("squash-preview-loads", "S pressed right behind a move still shows the selected change's diff", known_ts="choosing drops the diff that is being read and doesn't ask again, so \"Loading diff…\" stays until the next move")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start(env=t.fake_jj('case "$args" in *" diff "*) sleep 0.4;; esac') if not t.app.endswith("-helper") else None)
    a.write("jS")
    a.wait(squashing, "choosing")
    a.follow(order[1], 5)


@check("squash-apply", "squashing into the parent, a child, a change further down, across branches and out of the working copy: the review and the result are jj's own, once, in one operation; the destination keeps its description and is selected")
def _(t):
    g = grow(t)
    t.repo.jj("describe", "-r", g["A"], "-m", "grown A\n\nwith a body\n\n  indented")
    t.repo.jj("describe", "-r", g["C"], "-m", "")
    t.repo.jj("bookmark", "create", "on-e", "-r", g["E"])
    env, calls = writes(t)
    a = t.start(TALL, env=env)
    moves = []
    for source, dest in (("D", "B"), ("B", "E"), ("E", "main"), ("Y", "X"), ("C", "X")):
        source, dest = g[source], g[dest]
        (t.tmp / "calls").write_text("")
        state = t.repo.state(True)
        args = ["squash", "--from", commit(t, source), "--into", commit(t, dest), "--use-destination-message"]
        done = twin(t, *args)
        squash_into(t, a, source, dest)
        a.press("enter")
        review_it(a, "Squash preview")
        rows = review(a.s)
        expect(rows[:2] == ["Review before applying · Squash preview", f"Source {source[:8]} / {commit(t, source)[:12]}"], f"the review starts with {rows[:2]}")
        text = t.repo.subject(dest).split("\n")
        for line in [f"Squash from {labelled(t, source)}", f"Into {labelled(t, dest)}", "Files: all", "The source is abandoned if emptied.", *(("> " + l if is_port(a) else l) for l in text if l)]:
            expect(line in rows, f"the review lacks {line!r}")
        left, right = trees(a.s)
        for side, of, name in ((left, t.repo, "current"), (right, done, "proposed")):
            all_ids = [c for c, _, _ in of.order()]
            full = [next((c for c in all_ids if c.startswith(i)), None) for i in ids(side) + ids(side, "●")]
            if None in full:
                continue  # a new working copy, whose ID jj draws at random
            expect(side == drawn(of, full, {source}), f"the {name} graph differs from jj's:\n" + "\n".join(drawn(of, full, {source})))
        moves.append(moved_on_disk(t, done))
        on_disk(t, a, *moves[-1])
        nothing_done(t, state, calls)
        apply_once(t, a, calls, args, f"Squashed {source[:8]} into {dest[:8]}.", dest, f"--from {commit(t, source)} --into {commit(t, dest)}")
        expect(not marked(a.s), "● is left in the graph")
    expect(sum(map(bool, moves)) == 2 and moves[-1] == ["C.txt"], f"the test needs squashes with and without files changing on disk: {moves}")
    a.quit()


@check("squash-conflicts", "a squash that conflicts says in how many changes, and does what jj does")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a = t.start(TALL, env=env)
    args = ["squash", "--from", commit(t, order[3]), "--into", commit(t, order[7]), "--use-destination-message"]
    n = len(conflicts(twin(t, *args)))
    expect(n > 1, "nothing conflicts, so this proves nothing")
    squash_into(t, a, order[3], order[7])
    a.press("enter")
    review_it(a, "Squash preview")
    expect(f"! Creates conflicts in {n} changes" in review(a.s), "the review doesn't count the conflicts")
    apply_once(t, a, calls, args, f"Squashed {order[3][:8]} into {order[7][:8]}.", order[7], f"--from {commit(t, order[3])}")


@check("squash-odd", "a squash keeps a destination description that ends in blank lines or has control characters exactly as it is stored", fixture="rich")
def _(t):
    t.repo.jj("config", "set", "--repo", 'revset-aliases."immutable_heads()"', "root()")
    dest = next(c for c, _, d in t.repo.order() if d.startswith("case-hostile-desc"))
    source = next(c for c, _, d in t.repo.order() if d.startswith("case-hostile-author"))
    text = described(t, dest)
    a = t.start(TALL)
    squash_into(t, a, source, dest)
    a.press("enter")
    review_it(a, "Squash preview")
    a.p.pump(0.9)
    a.press("enter")
    a.wait(lambda s: browsing(s) and message(s).startswith("Squashed"), "the confirmation", 20)
    expect(described(t, dest) == text, f"the description is now {described(t, dest)!r}")


@check("squash-escape", "Esc in the review returns to the same destination; Esc again cancels; nothing is written")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    squash_into(t, a, order[2], order[5])
    a.p.settle()
    before = picture(a.s)
    for _ in range(2):
        a.press("enter")
        review_it(a, "Squash preview")
        expect("Esc choose destination" in foot(a.s), f"the footer is {foot(a.s)!r}")
        a.press("esc")
        a.wait(squashing, "Esc closes the review")
        a.p.settle()
        same(a, before, "choosing after Esc in the review")
    a.press("esc")
    a.wait(lambda s: browsing(s) and message(s) == "Cancelled." and not marked(s), "Esc cancels")
    a.follow(order[5])
    nothing_done(t, state, calls)


@check("squash-refused", "a squash out of or into an immutable change, and one the repository has overtaken: an error, nothing written; the text of jj's refusal shows")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    config = t.config(f'revset-aliases."immutable_heads()" = "{order[4]}"\n')
    t.repo.env.update(config)
    env, calls = writes(t)
    a, state = t.start(env=env | config), t.repo.state(True)
    fixed = next(c for c, _, _ in t.repo.order() if t.repo.read("log", "--no-graph", "-r", c, "-T", "immutable") == "true")
    for source, dest in ((order[1], fixed), (fixed, order[1])):
        squash_into(t, a, source, dest)
        a.press("enter")
        a.wait(lambda s: squashing(s) and "immutable" in s.lines()[1], "jj's refusal while still choosing", 20)
        a.press("esc")
        a.wait(browsing, "Esc cancels")
    nothing_done(t, state, calls)
    squash_into(t, a, order[1], order[2])
    a.press("enter")
    review_it(a, "Squash preview")
    a.p.pump(0.9)
    t.repo.jj("bookmark", "create", "outside", "-r", order[3])
    state = t.repo.state(True)
    a.press("enter")
    a.wait(lambda s: "Repository changed since this preview" in s.lines()[1], "the refusal", 20)
    a.p.settle()
    nothing_done(t, state, calls)


# ---- / while a destination is chosen

def chosen(s):
    """The name on the highlighted row of the overlay's list, which in the squash form is below its fields."""
    return next((m[1].rstrip() for r in reversed(inside(s)) if (m := re.match(r" ▶ (.*)", r))), "")


@check("destination-search", "/ while choosing lists every other revision; text, a bookmark, an ID or a revset that names one narrows it; ^N and ^P move, Enter takes the cursor there and the choice goes on")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    subject = {c: d for c, _, d in t.repo.order()}
    t.repo.jj("tag", "set", "v1", "-r", order[9])
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    for start, mode in (("S", squashing), ("r", choosing)):
        cursor(t, a, order[2])
        a.press(start)
        a.wait(mode, "choosing starts")
        for query, want in (("change 05", order[8]), ("CHANGE 04", order[9]), ("main", order[1]), ("v1", order[9]), (order[6][:6], order[6]), (commit(t, order[7])[:10], order[7]), (f"{order[4]}-", order[5]), ("latest(::main-)", order[2])):
            a.press("/")
            a.wait(lambda s: titled("Choose destination")(s) and caret(s), "the list with its field")
            expect(chosen(a.s).startswith(order[0][:8]) and order[2][:8] not in "\n".join(inside(a.s)[2:]), "the list doesn't start with every revision but the source")
            a.write(query)
            if want == order[2]:  # the source itself
                a.wait(lambda s: "That is the change being moved. Choose another destination." in inside(s), "the source can't be chosen", 20)
                a.press("enter")
                a.hold(titled("Choose destination"), "Enter chooses nothing")
                a.press("esc")
                a.p.pump(0.15)
                a.press("esc")
                a.wait(mode, "back to choosing")
                continue
            a.wait(lambda s: chosen(s).startswith(want[:8]) and ("Resolves to" in "\n".join(inside(s)) or "destination" in "\n".join(inside(s)[2:5])), f"{want[:8]} listed first for {query!r}", 20)
            a.press("enter")
            a.wait(lambda s: mode(s) and hint(s)[0].endswith("→ " + want[:8]), f"the cursor on {want[:8]} for {query!r}", 20)
            a.follow(want)
            expect(marked(a.s) == {order[2][:8]}, "the source lost its mark")
        a.press("/")
        a.wait(titled("Choose destination"), "the list")
        a.write("change 0")
        a.wait(lambda s: "9 destinations" in "\n".join(inside(s)), "nine matches", 20)
        a.p.settle(0.6)  # the original goes back to the first row when jj has answered what the text is as a revset
        a.press("ctrl+n", "ctrl+n", "down", "up", "ctrl+p", "down")
        a.wait(lambda s: chosen(s).startswith(order[6][:8]), "the third match")
        a.press("enter")
        a.wait(lambda s: mode(s) and hint(s)[0].endswith("→ " + order[6][:8]), "the cursor on the third match")
        a.press("/")
        a.wait(titled("Choose destination"), "the list")
        a.write("nothing has this")
        a.wait(lambda s: "No matching destinations" in s.text(), "that nothing matches", 20)
        a.press("enter")
        a.hold(titled("Choose destination"), "Enter chooses nothing")
        a.press("esc")
        a.wait(lambda s: chosen(s).startswith(order[0][:8]) and not caret(s), "the first Esc clears the search")
        a.press("esc")
        a.wait(lambda s: mode(s) and hint(s)[0].endswith("→ " + order[6][:8]), "the second goes back to the choice, unmoved")
        a.press("esc")
        a.wait(browsing, "the third cancels")
    nothing_done(t, state, calls)


@check("destination-outside", "a destination outside the graph's revset, found with /, is shown in a temporary view, and the rebase and squash go there", fixture="config-revset")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    far = t.repo.read("log", "--no-graph", "-r", 'subject("change 04*")', "-T", "change_id")
    env, calls = writes(t)
    a = t.start(TALL, env=env)
    for start, args in (("S", ["squash", "--from", commit(t, order[2]), "--into", commit(t, far), "--use-destination-message"]),):
        cursor(t, a, order[2])
        a.press(start)
        a.wait(squashing, "choosing starts")
        a.press("/")
        a.wait(titled("Choose destination"), "the list")
        a.write("change 04")
        a.wait(lambda s: chosen(s).startswith(far[:8]) and "Checking" not in s.text(), "the far change", 20)
        a.press("enter")
        a.wait(lambda s: "temporary view" in s.lines()[2] and far[:8] in s.lines()[3], "the temporary view with the destination", 20)
        a.press("enter")
        review_it(a, "Squash preview")
        done, before = twin(t, *args), changes_state(t.repo)
        a.p.pump(0.9)
        a.press("enter")
        a.wait(lambda s: message(s) == f"Squashed {order[2][:8]} into {far[:8]}.", "the confirmation", 20)
        a.p.settle()
        equals(t, done, before)
        expect(len(calls()) == 1 and "temporary view" not in a.s.text(), "not once, or the temporary view is left")


# ---- l: the changed files of a change

FILE_ROW = re.compile(r"([▌▎┃ ])([✓ ]) ([AMDRC?]) (\S.*)$")


def browsing_files(s):
    return s.rows > 4 and "Revisions · files o" in s.lines()[2] and not covered(s)


def file_rows(s):
    """The rows of the open file list as (highlighted, marked, letter, path)."""
    rows = graph(s)
    at = next((i for i, r in enumerate(rows) if r.startswith("▾")), None)
    out = []
    for r in rows[at + 2:] if at is not None else []:
        m = FILE_ROW.search(re.sub(r" *[█▀▄]? *$", "", r))
        if not m or GRAPH_ID.search(r) and not m[4]:
            break
        out.append((m[1] != " ", m[2] == "✓", m[3], m[4]))
    return out


def counted(a, s, n):
    """The footer has the number of marked files. It belongs to the file actions (m), which the port leaves to batch 3; there the marks are counted."""
    return f"{n} selected" in foot(s) if not is_port(a) else sum(r[1] for r in file_rows(s)) == n and ("c clear" in foot(s)) == (n > 0)


def place(s):
    """The row of the highlighted file, or -1, as on a screen that is only half redrawn."""
    return next((i for i, r in enumerate(file_rows(s)) if r[0]), -1)


def highlighted(s):
    return next((r[3] for r in file_rows(s) if r[0]), "")


def shown_name(path, app="ts"):
    """A path as the file list shows it: the original leaves control characters out, the port writes such a name as jj does, in quotes."""
    if app.startswith("blood") and re.search(r"[\x00-\x1f\x7f-\x9f]", path):
        return json.dumps(path, ensure_ascii=False)
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", path)


def files_of(t, change):
    """[(letter, path)] of a change in jj's order."""
    out = t.repo.read("diff", "-r", change, "-T", '"[" ++ json(status) ++ "," ++ json(path) ++ "]\\n"')
    return [({"added": "A", "modified": "M", "removed": "D", "renamed": "R", "copied": "C"}[s], p) for s, p in map(json.loads, out.splitlines())]


def open_files(t, a, change, key="l"):
    cursor(t, a, change)
    a.press(key)
    a.wait(lambda s: browsing_files(s) and any(change.startswith(m) for m in re.findall(r"files of? ?([k-z]*)", pane_title(s))) and file_rows(s) + [r for r in graph(s) if "Empty change" in r], "the changed files open")
    a.p.settle(0.2)


def subject(t, text):
    return next(c for c, _, d in t.repo.order() if d == text)


@check("files-walk", "l opens the changed files with their letters; j and k go through them, whatever their names are, and the preview shows the diff of that one file, as jj does for the literal path; h closes them", fixture="files")
def _(t):
    change = subject(t, "files: every kind")
    t.repo.jj("config", "set", "--repo", 'revset-aliases."immutable_heads()"', "root()")
    t.repo.jj("restore", "--changes-in", change, "--", 'root-file:"ctl\\x1b[31m\\x07.txt"')
    files = files_of(t, change)
    expect({s for s, _ in files} == set("AMDRC") and len(files) >= 13, f"the fixture has only {files}")
    a, state = t.start((200, 70)), t.repo.state(True)
    open_files(t, a, change)
    rows = file_rows(a.s)
    expect([r[2] for r in rows] == [s for s, _ in files] and all(shown_name(p, t.app) == r[3] or len(r[3]) > 40 and shown_name(p, t.app).startswith(r[3].rstrip("…")) for r, (_, p) in zip(rows, files)), f"the rows are {rows}")
    a.press("k")
    for i, (_, path) in enumerate(files):
        if i:
            a.press("j")
        name = json.dumps(path, ensure_ascii=False)
        lines = t.repo.read("diff", "-r", change, "--git", "--", f"root-file:{name}").split("\n")
        added = next((shown_name(l[1:]) for l in lines if re.match(r"[+-][^+-]", l)), "")
        a.wait(lambda s: place(s) == i and shown_name(lines[0])[:60] in "\n".join(preview(s)) and added in "\n".join(preview(s)), f"the diff of {path!r}: {lines[0][:60]!r} and {added!r}")
        text = "\n".join(preview(a.s))
        expect(text.count("diff --git") == 1, f"more than one diff for {path!r}")
        title = a.s.lines()[2][divider(a.s):]
        expect(shown_name(path)[-12:] in title, f"the preview's title is {title!r} for {path!r}")
    a.press("j")
    a.hold(lambda s: file_rows(s)[-1][0], "j at the end stays there")
    a.press("h")
    a.wait(browsing, "h closes them")
    a.follow(change)
    expect(not file_rows(a.s), "file rows are left")
    nothing_done(t, state)


@check("files-control-name", "the diff of a file whose name has control characters shows too", fixture="files", known_ts="it asks jj for the name in JSON's notation (\\u001b), which a fileset doesn't know, so the preview is a syntax error")
def _(t):
    change = subject(t, "files: every kind")
    a = t.start((200, 70))
    open_files(t, a, change)
    a.press(*["j"] * [p.startswith("ctl") for _, p in files_of(t, change)].index(True))
    a.wait(lambda s: "copy to " in "\n".join(preview(s)) and "odd line 14" in "\n".join(preview(s)) and "31m" in s.lines()[2], "its diff", 5)


@check("files-open-close", "l and Right open; h, Left, l, Right and Esc close, back to the change's own diff; the change stays selected")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    cursor(t, a, order[2])
    a.p.settle()
    before = (graph(a.s), preview(a.s))
    for op, cl in (("l", "h"), ("right", "left"), ("l", "l"), ("right", "right"), ("l", "esc")):
        a.press(op)
        a.wait(lambda s: browsing_files(s) and len(file_rows(s)) == 3, f"{op} opens")
        a.press("j")
        a.wait(lambda s: highlighted(s) == "notes.txt" and "b/notes.txt" in preview(s)[0], "the second file")
        a.press(cl)
        a.wait(browsing, f"{cl} closes")
        a.follow(order[2])
        a.p.settle()
        expect((graph(a.s), preview(a.s)) == before, f"the screen isn't as before {op} and {cl}")


@check("files-marks", "Space marks and unmarks files, also many, j passes marked ones; the footer counts them; c clears; closing forgets them", fixture="files")
def _(t):
    change = subject(t, "files: every kind")
    a = t.start((200, 70))
    open_files(t, a, change)
    marks = lambda s: [i for i, r in enumerate(file_rows(s)) if r[1]]
    expect("m actions" not in foot(a.s) and t.app.startswith("blood") or "highlighted file" in foot(a.s), f"the footer is {foot(a.s)!r}")
    a.press("space", "j", "j", "space", "j", "space")
    a.wait(lambda s: marks(s) == [0, 2, 3] and place(s) == 3, "three marks, the highlight on the last")
    a.wait(lambda s: counted(a, s, 3) and "c clear" in foot(s), "the footer counts them")
    a.press("k", "space")
    a.wait(lambda s: marks(s) == [0, 3] and counted(a, s, 2), "Space unmarks")
    a.press("c")
    a.wait(lambda s: marks(s) == [] and "selected" not in foot(s) and "Unselected 2 files." in message(s), "c clears")
    a.press("c")
    a.wait(lambda s: "No files are selected." in message(s), "that nothing was selected")
    a.press("space", "h")
    a.wait(browsing, "h closes")
    open_files(t, a, change)
    expect(marks(a.s) == [] and place(a.s) == 0, "the marks or the highlight of the last time are back")


@check("files-filter", "/ filters by any part of the path, ignoring case and taking every character literally, while it is typed; Enter keeps it, Esc restores the one before, then clears it, then closes; marks survive", fixture="files")
def _(t):
    change = subject(t, "files: every kind")
    paths = [p for _, p in files_of(t, change)]
    a = t.start((200, 70))
    open_files(t, a, change)
    a.press("space")
    want = lambda q: [shown_name(p, t.app)[:30] for p in paths if q.lower() in p.lower()]
    shows = lambda q: lambda s: [r[3][:30].rstrip("…") for r in file_rows(s)] == [w.rstrip() for w in want(q)] and f"{len(want(q))} of {len(paths)} files" in s.lines()[1]
    a.press("/")
    a.wait(lambda s: caret(s) and "Enter keep filter" in foot(s), "the field")
    for q in ("TXT", "glob", "*", "new.txt", "directory/end", "漢字", "a|b", " "):
        a.write(q)
        a.wait(lambda s: "/" + q in s.lines()[1] and shows(q)(s), f"the files with {q!r}: {want(q)}")
        first = next(p for p in paths if q.lower() in p.lower())
        a.wait(lambda s: "diff --git" in preview(s)[0], f"the diff of {first!r}")
        a.write("\x05\x15")
    a.wait(shows(""), "every file again")
    a.write("moved")
    a.press("enter")
    a.wait(lambda s: shows("moved")(s) and not caret(s) and "/moved" in s.lines()[1] and "clear filter" in foot(s), "Enter keeps it")
    a.press("/")
    a.wait(caret, "the field again")
    a.write("\x05\x15copied")
    a.wait(shows("copied"), "another filter")
    a.press("esc")
    a.wait(lambda s: shows("moved")(s) and not caret(s), "Esc goes back to the one before")
    a.press("space")
    a.wait(lambda s: is_port(a) and "c clear" in foot(s) or "2 selected" in foot(s), "the marked file that the filter hides still counts")
    a.press("esc")
    a.wait(lambda s: len(file_rows(s)) == len(paths) and "/moved" not in s.lines()[1], "the next Esc clears it")
    expect(sum(r[1] for r in file_rows(a.s)) == 2, "marks were lost")
    a.press("/")
    a.wait(caret, "the field")
    a.write("no such file")
    a.wait(lambda s: 'No changed files match "no such file".' in "\n".join(preview(s)), "that nothing matches")
    a.press("enter")
    a.p.settle(0.2)
    a.press("c", "space", "j", "k")
    a.p.settle()
    a.alive()
    a.press("h")
    a.wait(lambda s: len(file_rows(s)) == len(paths), "h clears the filter first")
    a.press("h")
    a.wait(browsing, "then closes")


@check("files-long", "a list of sixty files scrolls inside a third of the graph; the highlight stays in view to both ends; a small window too", fixture="files")
def _(t):
    change = subject(t, "files: sixty")
    for size in (WIDE, SMALL, (60, 15)):
        a = t.start(size)
        open_files(t, a, change)
        rows = len(file_rows(a.s))
        expect(3 <= rows <= max(3, len(pane_rows(a.s)) // 3), f"{rows} rows at {size}")
        for n in (1, 2, rows, 30, 60):
            a.press(*["j"] * n)
            a.p.settle(0.2)
            expect(highlighted(a.s), f"the highlight left the view at {size}")
        a.wait(lambda s: "many/file60.txt" in s.lines()[2] and highlighted(s), "the last file")
        a.press(*["k"] * 70)
        a.wait(lambda s: "many/file01.txt" in s.lines()[2] and highlighted(s), "the first file")
        expect(change[:8] in "\n".join(graph(a.s)), "the change left the view")
        a.quit()


@check("files-focus", "Tab and Enter give the preview the focus, where j, k and Space scroll nothing in the list; PageDown, ^D, ^U, ^N and ^P scroll the file's diff from the list too; p hides it and Enter brings it back", fixture="files")
def _(t):
    change = subject(t, "files: every kind")
    a = t.start((150, 50))
    open_files(t, a, change)
    n = next(i for i, (_, p) in enumerate(files_of(t, change)) if p == "New.TXT")
    a.press(*["j"] * n)
    a.wait(lambda s: "b/New.TXT" in preview(s)[0], "the long file")
    a.p.settle()
    first, high = preview(a.s), len(pane_rows(a.s))
    for down, up, by in (("pagedown", "pageup", high + 2 - 3), ("ctrl+d", "ctrl+u", high // 2), ("ctrl+n", "ctrl+p", 1)):
        a.press(down)
        a.wait(lambda s: preview(s)[0] == (first[by] if by < len(first) else preview(s)[0]) and preview(s) != first, f"{down} scrolls by {by}")
        a.press(up)
        a.wait(lambda s: preview(s) == first, f"{up} scrolls back")
    for k in ("tab", "enter"):
        a.press(k)
        a.wait(lambda s: "─ New.TXT (focused) ─" in s.lines()[2], f"{k} focuses the diff")
        a.press("j", "j")
        a.wait(lambda s: preview(s)[0] == first[2] and highlighted(s) == "New.TXT", "j scrolls the diff")
        a.press("k", "k", "tab")
        a.wait(lambda s: "(focused)" not in s.lines()[2] and preview(s) == first, "Tab goes back to the files")
    a.press("p")
    a.wait(lambda s: divider(s) is None and browsing_files(s), "p hides the diff")
    a.press("j", "k", "enter")
    a.wait(lambda s: divider(s) and "(focused)" in s.lines()[2] and preview(s)[0] == first[0], "Enter brings it back with the focus")
    a.press("h")
    a.wait(browsing, "h closes")


@check("files-empty", "a change without files says so, and the keys of the files do no harm", fixture="files")
def _(t):
    a = t.start()
    open_files(t, a, subject(t, "files: none"))
    expect("Empty change. No changed files." in "\n".join(preview(a.s)) and "Empty change." in "\n".join(graph(a.s)), "it doesn't say that the change is empty")
    a.press("j", "k", "space", "c", "enter", "tab", "/")
    a.wait(caret, "the filter's field")
    a.write("x")
    a.press("enter")
    a.p.settle()
    a.alive()
    a.press("esc")
    a.p.pump(0.2)
    a.press("esc")
    a.wait(browsing, "Esc closes")


@check("files-other-keys", "in the files the graph's commands n, e, a, u, @, [, ], L, w, d, D, ' and pasted text do nothing, and q and ? work")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    open_files(t, a, order[2])
    a.press("space")
    a.p.settle()
    before = picture(a.s)
    for data in ("n", "e", "a", "u", "@", "[", "]", "L", "w", "d", "D", "'", '"', "o", "v", "b", "B", "g", "t", "x", key("ctrl+o"), key("ctrl+e"), key("ctrl+r"), paste("jjc \r")):
        a.write(data)
        a.p.settle(0.15)
        a.alive()
        expect(picture(a.s) == before, f"{data!r} changed the screen")
    nothing_done(t, state, calls)
    a.press("?")
    a.wait(help_shown, "help opens")
    a.press("esc")
    a.wait(lambda s: browsing_files(s) and counted(a, s, 1), "help closes back to the files, with their marks")
    expect(a.quit() == 0, f"exit status {a.p.status}")


@check("files-load-more", "^L in the files does nothing, as the graph's other commands")
def _(t):
    a = t.start()
    open_files(t, a, t.repo.order()[2][0])
    a.press("space")
    a.p.settle()
    before = picture(a.s)
    a.press("ctrl+l")
    a.p.settle(0.4)
    after = picture(a.s)
    if is_port(a) and message(a.s) == "All revisions in this revset are loaded." and before[:1] + before[2:] == after[:1] + after[2:]:
        raise KnownBatchOne("^L in Files: " + message(a.s))
    expect(after == before, f"^L changed the screen; the message is {message(a.s)!r}")


@check("files-outside", "changes from outside while the files are open: the list follows its change, a mark whose file is gone goes with a note, and a change that is gone closes the list", fixture="files")
def _(t):
    t.repo.jj("config", "set", "--repo", 'revset-aliases."immutable_heads()"', "root()")
    change = subject(t, "files: every kind")
    a = t.start((200, 70))
    open_files(t, a, change)
    names = [p for _, p in files_of(t, change)]
    at = names.index("edited.txt")
    a.press(*["j"] * at, "space", "j", "space")
    a.wait(lambda s: counted(a, s, 2), "two marks")
    t.repo.jj("new", "--no-edit", "-m", "elsewhere", "root()")
    a.wait(lambda s: "elsewhere" in s.text(), "the outside change shows", 10)
    a.p.settle()
    expect(browsing_files(a.s) and counted(a, a.s, 2) and highlighted(a.s) == shown_name(names[at + 1], t.app), "the list changed with it")
    t.repo.jj("restore", "--changes-in", change, "--", 'root-file:"edited.txt"')
    a.wait(lambda s: len(file_rows(s)) == len(names) - 1, "the file is gone from the list", 10)
    a.wait(lambda s: "1 selected file left the change." in message(s) and counted(a, s, 1), "the note")
    expect(highlighted(a.s) == shown_name(names[at + 1], t.app), f"the highlight went to {highlighted(a.s)!r}")
    t.repo.jj("abandon", change)
    a.wait(lambda s: browsing(s) and "Collapsed changed files: the change left the graph." in message(s), "the list closes, and says why", 10)
    a.press("j")
    a.p.settle()
    a.alive()

# ---- L: typing a revset

def shows_revset(t, a, revset, title=None):
    """The graph shows the revisions of this revset, in jj's order."""
    order = re.findall(r"#([k-z]{32})", t.repo.read("log", "-r", revset, "-T", '"#" ++ change_id ++ "\\n"'))
    a.wait(lambda s: browsing(s) and s.lines()[1].startswith(f"revset: {title or revset}  ·  ") and count(s) == len(order), f"the revset {title or revset!r} with {len(order)} revisions", 20)
    a.p.settle(0.2)
    rows = [m[0] for r in graph(a.s) if (m := GRAPH_ID.search(r))]
    expect(len(rows) == min(len(order), len(rows)) and (rows or not order) and all(c.startswith(r) for r, c in zip(rows, order)), f"the graph has {rows}, jj {[c[:8] for c in order]}")
    return order


def revset_field(t, a):
    a.press("L")
    a.wait(lambda s: titled("Revset")(s) and caret(s), "the revset's field")
    a.p.settle(0.2)


def suggested(s):
    """The names of the suggestions, the one that Tab chose, and the line that counts them."""
    rows = [r for r in inside(s)[1:] if r.strip()]
    end = next((i for i, r in enumerate(rows) if re.match(r"\d+ (suggestion|recent revset)s?$|No suggestions$", r.strip())), len(rows))
    return [re.split(r"\s{2,}", r[2:].strip())[0] for r in rows[:end]], next((re.split(r"\s{2,}", r[2:].strip())[0] for r in rows[:end] if r.startswith("> ")), None), rows[end].strip() if end < len(rows) else ""


@check("revset-apply", "L takes a revset and Enter shows its revisions as jj does, the first of them selected if the old one is gone; an empty field goes back to the repository's own revset")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a, state = t.start(), t.repo.state(True)
    default = re.match(r"revset: (.*?)  ·", a.s.lines()[1])[1]
    for revset in ("all()", "main", "::main & ~root()", 'subject("change 0*")', f"{order[5]}::{order[3]}", "  @-  ", "", "none()", "@ | root()", "   "):
        revset_field(t, a)
        text = inside(a.s)[0]
        expect(text.startswith("› ") and text[2:] == re.match(r"revset: (.*?)  ·", a.s.lines()[1])[1], f"the field starts with {text!r}")
        a.write("\x05\x15" + revset)
        a.press("enter")
        shown = shows_revset(t, a, revset.strip() or default)
        if revset == "main":
            a.follow(order[1])
        if shown and revset:
            expect(selected(a.s), "nothing is selected")
    nothing_done(t, state)
    a.quit()


@check("revset-keeps", "a new revset keeps the selected change if it is in it")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    cursor(t, a, order[4])
    for revset in ("::main", "all()"):
        revset_field(t, a)
        a.write(revset)
        a.press("enter")
        shows_revset(t, a, revset)
        a.follow(order[4])


@check("revset-prefilled", "the field starts with the revset in use: a typed or pasted character replaces it, Left, Backspace and ^A edit it; Enter alone applies it again")
def _(t):
    a = t.start()
    default = re.match(r"revset: (.*?)  ·", a.s.lines()[1])[1]
    for data, text, at in (("m", "m", 1), (paste("tags()"), "tags()", 6), ("漢", "漢", 1), ("\x7f", default[:-1], len(default) - 1), (key("left"), default, len(default) - 1), ("\x01", default, 0), ("\x01~", "~" + default, 1)):
        revset_field(t, a)
        a.write(data)
        holds(a, "revset", text, at, data)
        a.press("esc")
        a.wait(browsing, "Esc closes the field")
    revset_field(t, a)
    a.press("enter")
    shows_revset(t, a, default)


@check("revset-escape", "Esc leaves the field without applying it; the graph, its selection and the preview are as before; the text is forgotten")
def _(t):
    a, state = t.start(), t.repo.state(True)
    a.press("j", "j")
    a.follow(t.repo.order()[2][0])
    a.p.settle()
    before = (graph(a.s), preview(a.s))
    for data in ("", "main", "\t\t", "nope(", "\x05\x15"):
        revset_field(t, a)
        a.write(data)
        a.p.settle(0.2)
        a.press("esc")
        a.wait(browsing, "Esc closes the field")
        a.p.settle()
        expect((graph(a.s), preview(a.s)) == before, f"the screen isn't as before {data!r}")
    nothing_done(t, state)


@check("revset-bad", "a revset that jj refuses: its error shows below the field, which stays open with the text and the caret; the graph stays; it can be put right; ^E shows the whole error afterwards")
def _(t):
    a = t.start()
    before = count(a.s)
    for bad, says in (("nope(", "Syntax error"), ("no-such-name", "doesn't exist"), ("nofunction()", "doesn't exist"), ("main @", "Syntax error"), ('"', "Syntax error")):
        revset_field(t, a)
        a.write(bad)
        a.press("enter")
        a.wait(lambda s: titled("Revset")(s) and says in "\n".join(inside(s)), f"jj's error {says!r} for {bad!r}", 20)
        a.p.settle(0.2)
        holds(a, "revset", bad, len(bad), bad)
        expect(count(a.s) == before, "the graph changed")
        a.write("\x05\x15main")
        a.wait(lambda s: "main" in inside(s)[0], "typing goes on")
        a.press("esc")
        a.wait(browsing, "Esc closes the field")
    a.press("ctrl+e")
    a.wait(lambda s: "Last error" in s.lines()[2], "^E shows the last error")
    expect("Syntax error" in "\n".join(preview(a.s)), f"the error is {preview(a.s)[:4]}")
    a.press("esc")
    a.wait(lambda s: "Last error" not in s.lines()[2], "Esc brings the diff back")
    a.follow(t.repo.order()[0][0])
    revset_field(t, a)
    a.write("main")
    a.press("enter")
    shows_revset(t, a, "main")


@check("revset-complete", "Tab, Down and ^N go through the suggestions, Shift-Tab, Up and ^P back, around both ends; the choice replaces the word at the caret and Enter applies it")
def _(t):
    t.repo.jj("bookmark", "create", "mainline", "-r", "main-")
    a = t.start()
    revset_field(t, a)
    a.write("main")
    a.wait(lambda s: len(suggested(s)[0]) >= 2 and suggested(s)[0][0] == "main", "the bookmarks that start so")
    names = suggested(a.s)[0]
    total = int(suggested(a.s)[2].split()[0])
    expect("mainline" in names, f"the suggestions are {names}")
    expect(total == len(names), "there are more of them than are shown, so the rest of this check would go wrong")
    at = -1
    for k, by in (("tab", 1), ("tab", 1), ("down", 1), ("ctrl+n", 1), ("up", -1), ("\x1b[Z", -1), ("ctrl+p", -1), ("ctrl+p", -1), ("up", -1), ("tab", 1)):
        a.write(k) if k.startswith("\x1b") else a.press(k)
        at = (at + by) % total
        a.wait(lambda s: suggested(s)[1] == names[at] and inside(s)[0] == "› " + names[at], f"{names[at]} after {k!r}")
    a.write("\x05\x15author(x) & boo")
    a.wait(lambda s: suggested(s)[0][:1] == ["bookmarks([pattern])"] or "bookmarks" in "".join(suggested(s)[0]), "functions for the last word")
    a.press("tab")
    a.wait(lambda s: inside(s)[0].startswith("› author(x) & bookmarks("), "only the word at the caret is replaced")
    a.write("\x05\x15zzzz")
    a.wait(lambda s: suggested(s)[2] == "No suggestions", "that there is none")
    a.press("tab", "up")
    a.p.settle(0.2)
    holds(a, "revset", "zzzz", 4, "Tab without a suggestion")
    a.write("\x05\x15mainl\t")
    a.wait(lambda s: inside(s)[0] == "› mainline", "the completed name")
    a.press("enter")
    shows_revset(t, a, "mainline")


@check("revset-complete-odd", "bookmarks and tags whose names a revset would misread are completed in quotes, and the result works", fixture="files")
def _(t):
    for name in ("odd-name", "plus+b", "漢字"):
        t.repo.jj("bookmark", "create", name, "-r", "tip")
    a = t.start()
    for start, name in (("odd", "odd-name"), ("plus", "plus+b"), ("漢", "漢字"), ("odd/", "odd/name-1"), ("v", "v-1.0")):
        revset_field(t, a)
        a.write(start)
        a.wait(lambda s: name in suggested(s)[0], f"{name!r} suggested")
        a.press(*["tab"] * (suggested(a.s)[0].index(name) + 1))
        a.wait(lambda s: name in inside(s)[0], f"{name!r} completed")
        revset = inside(a.s)[0][2:].strip()
        expect(revset == json.dumps(name, ensure_ascii=False), f"completion not quoted: {revset!r}")
        a.press("enter")
        shows_revset(t, a, revset)
        expect(count(a.s) == 1, f"{revset!r} isn't one revision")


@check("revset-recent", "the revsets used before are suggested first, the newest on top, those of other repositories never; Tab and Enter use one; one used now goes to the top")
def _(t):
    env = t.recent("main", "all()", "::main & ~root()", "heads(all())", "@-", "root()")
    a = t.start(env=env)
    revset_field(t, a)
    a.wait(lambda s: suggested(s) == (["main", "all()", "::main & ~root()", "heads(all())"], None, "6 recent revsets"), f"the recent ones, not {suggested(a.s)}")
    a.press("tab", "tab")
    a.wait(lambda s: inside(s)[0] == "› all()" and suggested(s)[1] == "all()", "the second one in the field")
    a.press(*["tab"] * 3)
    a.wait(lambda s: inside(s)[0] == "› @-" and suggested(s)[0] == ["all()", "::main & ~root()", "heads(all())", "@-"], "the list scrolls")
    a.press("enter")
    shows_revset(t, a, "@-")
    revset_field(t, a)
    a.wait(lambda s: suggested(s)[0][:3] == ["main", "all()", "::main & ~root()"] and suggested(s)[2] == "5 recent revsets", "the others: the one in use isn't suggested")
    a.write("root")
    a.wait(lambda s: "all()" not in suggested(s)[0] and "root()" in suggested(s)[0], "typing narrows them")
    expect("elsewhere" not in a.s.text(), "another repository's revset shows")
    a.write("\x05\x15main")
    a.press("enter")
    shows_revset(t, a, "main")
    revset_field(t, a)
    a.wait(lambda s: suggested(s)[0][:3] == ["@-", "all()", "::main & ~root()"], "the one used before this on top, once")
    a.press("esc")
    a.wait(browsing, "Esc closes the field")
    revset_field(t, a)
    a.write("nope(")
    a.press("enter")
    a.wait(lambda s: "Syntax error" in "\n".join(inside(s)), "an error", 20)
    a.press("esc")
    a.wait(browsing, "Esc closes the field")
    revset_field(t, a)
    expect("nope(" not in "\n".join(suggested(a.s)[0]), "a revset that failed is suggested")


@check("revset-recent-file", "a recent-revsets file that is broken, empty, of another shape, a folder or unreadable costs only the suggestions, and is still there afterwards")
def _(t):
    file = t.tmp / "recent/jj-evolved/revset-history.json"
    root = t.repo.read("root").removesuffix("\n")
    for text in ("", "{", "[]", '{"repositories": 3}', json.dumps({"repositories": {root: "main"}}), json.dumps({"repositories": {root: [1, None, {"a": 1}, "main"]}}), "\0\xff" * 50, None):
        env = t.recent(text=text or "")
        if text is None:
            file.unlink()
            file.mkdir()
        a = t.start(env=env)
        revset_field(t, a)
        a.wait(lambda s: suggested(s)[0], "suggestions")
        a.write("main")
        a.press("enter")
        shows_revset(t, a, "main")
        a.quit()
        if text is None:
            expect(file.is_dir(), "the folder is gone")
            file.rmdir()
        elif t.app.startswith("blood"):
            expect(file.read_text() == text, "the port wrote the file")


@check("revset-recent-unwritten", "the port reads the recent revsets and never writes them, nor anything else in that folder", contract_only="the original writes them")
def _(t):
    env = t.recent("main", "all()")
    folder = t.tmp / "recent"
    files = lambda: {str(p): (p.read_bytes() if p.is_file() else None, p.stat().st_mtime_ns) for p in sorted(folder.rglob("*")) if "/jj/" not in str(p)}
    a, before = t.start(env=env), files()
    revset_field(t, a)
    a.write("root()")
    a.press("enter")
    shows_revset(t, a, "root()")
    a.quit()
    expect(files() == before, "the folder changed")


@check("revset-recent-odd", "recent revsets with control characters, wide ones and long ones don't break the screen")
def _(t):
    env = t.recent("a\x1b[31mred\x07", "漢字" * 40, "x" * 400, "tab\there")
    a = t.start(SMALL, env=env)
    revset_field(t, a)
    a.wait(lambda s: suggested(s)[2] == "4 recent revsets", "the list")
    entries = inside(a.s)[1:5]
    expect(len(entries) == 4 and all(r.rstrip().endswith("  recent") for r in entries)
           and "x" * 35 + "…" in entries[2], f"recent labels overflow their column: {entries}")
    for _ in range(6):
        a.alive()
        rows = [a.s.lines()[y] for y in range(a.s.rows)]
        o = overlay(a.s)
        expect(all(a.s.cells[y][o[3]][0] == "│" and a.s.cells[y][a.s.cols - 1][0] == "│" for y in range(o[2] + 1, o[2] + 1 + len(o[1]))), "the frame is broken:\n" + "\n".join(rows))
        a.press("tab")
        a.p.settle(0.2)


@check("revset-outside", "a change from outside while the field is open: the field and its text stay; the revset then applied shows the new state")
def _(t):
    a = t.start()
    revset_field(t, a)
    a.write("main::")
    a.wait(lambda s: inside(s)[0] == "› main::", "the text")
    t.repo.jj("new", "--no-edit", "-m", "from outside", "main")
    a.hold(lambda s: titled("Revset")(s) and inside(s)[0] == "› main::" and caret(s), "the field stays", 4)
    a.press("enter")
    shows_revset(t, a, "main::")
    expect("from outside" in "\n".join(graph(a.s)), "the outside change is missing")
    t.repo.jj("new", "--no-edit", "-m", "and again", "main")
    a.wait(lambda s: "and again" in "\n".join(graph(s)), "later changes in the new revset show", 10)
    expect(a.s.lines()[1].startswith("revset: main::"), "the revset was dropped")


# ---- / : searching the graph

def searching(s):
    return caret(s) is not None and caret(s)[1] == 1 and "Enter keep" in foot(s)


def search_for(a, text, position):
    a.press("/")
    a.wait(searching, "the search's field")
    a.write("\x05\x15" + text)
    a.wait(lambda s: s.lines()[1].endswith(" " + position) and f"/{text}" in s.lines()[1], f"{position!r} for {text!r}")
    a.p.settle(0.2)


def starred(s):
    return [m[0] for r in graph(s) if r[1:2] == "*" and (m := GRAPH_ID.search(r))]


@check("search-live", "/ goes to the first match while typing: by description in any case, bookmark, tag, and the start of a change or commit ID; it marks all matches; Enter keeps it; ' and \" go through them in the graph's order and around")
def _(t):
    t.repo.jj("config", "set", "--repo", "revsets.log", '"all()"')
    order = [c for c, _, _ in t.repo.order()]
    t.repo.jj("tag", "set", "v1.5", "-r", order[6])
    a, state = t.start(), t.repo.state(True)
    for text, want in (("CHANGE 0", order[4:13]), ("main", [order[1]]), ("v1.5", [order[6]]), (order[7][:9], [order[7]]), (commit(t, order[8])[:9], [order[8]]), ("change 1", order[1:4])):
        search_for(a, text, f"1 of {len(want)}")
        a.follow(want[0])
        expect(starred(a.s) == [c[:8] for c in want], f"* is on {starred(a.s)}")
        a.press("enter")
        a.wait(lambda s: not caret(s) and s.lines()[1].endswith(f"/{text}  1 of {len(want)}"), "Enter keeps it")
        for k, by in (("'", 1), ("'", 1), ('"', -1), ('"', -1), ('"', -1), ("'", 1)):
            at = (want.index(next(c for c in order if c.startswith(selected(a.s)))) + by) % len(want)
            a.press(k)
            a.wait(lambda s: s.lines()[1].endswith(f"{at + 1} of {len(want)}"), f"match {at + 1} after {k}")
            a.follow(want[at])
    a.press("esc")
    a.wait(lambda s: not starred(s) and "/" not in s.lines()[1].split("·")[-1], "Esc clears the search")
    a.press("'", '"')
    a.p.settle(0.3)
    a.follow(order[1])
    nothing_done(t, state)


@check("search-cancel", "Esc while typing puts the selection, the scrolling and the search before it back", fixture="rich")
def _(t):
    a = t.start(SMALL)
    a.press(*["j"] * 25)
    a.p.settle()
    before = picture(a.s)
    a.press("/")
    a.wait(searching, "the field")
    a.write("case")
    a.wait(lambda s: re.search(r"1 of \d+$", s.lines()[1]), "matches")
    a.p.settle()
    expect(picture(a.s) != before, "the search moved nothing, so this proves nothing")
    a.press("esc")
    a.wait(browsing, "Esc cancels")
    a.p.settle()
    same(a, before, "after Esc in the search")
    a.press("/")
    a.wait(searching, "the field")
    a.write("case")
    a.wait(lambda s: re.search(r"1 of \d+$", s.lines()[1]), "matches")
    a.press("enter")
    a.p.settle()
    kept = picture(a.s)
    a.press("/")
    a.wait(searching, "the field")
    expect("/case" in a.s.lines()[1], "the field doesn't start with the search in use")
    a.write("\x05\x15no such text")
    a.wait(lambda s: "No matches" in s.lines()[1], "no match")
    a.press("esc")
    a.p.settle()
    same(a, kept, "after Esc in the second search")


@check("search-none", "a search without a match says so, moves nothing, and ' and \" do nothing; a pasted text searches once; see field-line-ends for its line ends")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    a.press("j", "j")
    a.follow(order[2])
    search_for(a, "nothing has this", "No matches")
    expect(selected(a.s) == order[2][:8], "the selection moved")
    a.press("enter")
    a.wait(lambda s: not caret(s) and s.lines()[1].endswith("No matches"), "Enter keeps it")
    a.press("'", '"')
    a.p.settle(0.4)
    a.follow(order[2])
    a.press("/")
    a.wait(searching, "the field")
    a.write("\x05\x15" + paste("change 05"))
    a.wait(lambda s: "/change 05" in s.lines()[1] and searching(s) and s.lines()[1].endswith("1 of 1"), "the pasted text in the field")
    a.follow(order[8])


@check("search-fast", "Enter right behind the text goes to the first match, and Esc right behind it moves nothing")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    a.press("/")
    a.wait(searching, "the field")
    a.write("change 05\r")
    a.wait(lambda s: browsing(s) and s.lines()[1].endswith("/change 05  1 of 1"), "the search")
    a.follow(order[8])
    a.press("/")
    a.wait(searching, "the field")
    a.write("\x05\x15change 07\x1b")
    a.wait(lambda s: browsing(s) and s.lines()[1].endswith("/change 05  1 of 1"), "the search before it")
    a.p.settle(0.5)
    a.follow(order[8])


@check("search-outside", "after a change from outside the kept search marks what matches now, and its count is right; while typing the field stays")
def _(t):
    a = t.start()
    search_for(a, "change 0", "1 of 9")
    t.repo.jj("new", "--no-edit", "-m", "change 0 again", "main")
    a.hold(lambda s: searching(s) and "/change 0" in s.lines()[1], "the field stays", 3)
    a.press("enter")
    a.wait(lambda s: "change 0 again" in "\n".join(graph(s)), "the outside change", 10)
    a.p.settle()
    if t.app.startswith("blood"):
        expect(len(starred(a.s)) in (9, 10), f"* is on {starred(a.s)}")
    a.press("/")
    a.wait(searching, "the field")
    a.press("enter")
    a.wait(lambda s: browsing(s) and s.lines()[1].endswith("of 10") and len(starred(s)) == 10, "ten matches once searched again")


# ---- @ [ ] and ^O

@check("jump-near", "@ goes to the working copy, [ to the parent and ] to the child; at the ends they say that there is none; nothing is written")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a, state = t.start(), t.repo.state(True)
    for k, at in (("[", 1), ("[", 2), ("[", 3), ("]", 2), ("[", 3), ("@", 0), ("@", 0)):
        a.press(k)
        a.follow(order[at])
    for k, at, says in (("]", 0, "No child."), ("[", -1, "No parent.")):
        cursor(t, a, order[at])
        a.press(k)
        a.wait(lambda s: says in "\n".join(preview(s)), says)
        expect(order[at].startswith(selected(a.s)), "the selection moved")
        a.press("k" if at else "j")
        a.follow(order[at - 1 if at else 1])
    nothing_done(t, state)


@check("jump-several", "a change with several parents or children asks which: every one is listed with its preview; Enter goes there, Esc stays", fixture="files")
def _(t):
    merge, fork, none, kinds = (next(c for c, _, d in t.repo.order() if d.startswith(x)) for x in ("files: merge", "files: fork", "files: none", "files: every kind"))
    children = t.repo.read("log", "--no-graph", "-r", f"children({kinds})", "-T", 'change_id ++ "\\n"').split()
    a, state = t.start(), t.repo.state(True)
    for start, k, title, targets in ((merge, "[", "Choose parent", {fork, none}), (kinds, "]", "Choose child", set(children))):
        expect(len(targets) > 1, "the fixture has only one")
        cursor(t, a, start)
        a.p.settle()
        before = (graph(a.s), preview(a.s))
        a.press(k)
        a.wait(titled(title), "the list")
        a.p.settle(0.2)
        expect({c for c in targets if c[:8] in "\n".join(inside(a.s))} == targets, "not all are listed")
        expect(f"Source {start[:8]}" in inside(a.s)[0], f"the source is {inside(a.s)[0]!r}")
        a.press("esc")
        a.wait(browsing, "Esc closes it")
        a.follow(start)
        a.p.settle()
        expect((graph(a.s), preview(a.s)) == before, "the screen isn't as before")
        for n in range(len(targets)):
            cursor(t, a, start)
            a.press(k)
            if n == 0 and is_port(a):
                # Rule 9: Esc followed by [ or ] may still be a terminal reply.
                a.wait(lambda s: titled(title)(s) or "Waiting for the rest of a terminal sequence" in s.lines()[1], "list or sequence guard")
                if not titled(title)(a.s):
                    expect("Esc clears it" in a.s.lines()[1], "no way to clear the sequence")
                    a.press("esc")
                    a.wait(lambda s: "Waiting for the rest" not in s.lines()[1], "Esc clears the incomplete sequence")
                    a.follow(start)
                    a.p.pump(1.2)  # rule 9: quiet after stopping a reply
                    a.press("k", "j", interval=0.15)  # disambiguate a second Esc followed by a bracket
                    a.p.settle()
                    a.follow(start)
                    a.press(k)
            a.wait(titled(title), "the list")
            a.press(*["j"] * n)
            a.p.settle(0.3)
            want = next(c for c in targets if chosen(a.s).startswith(c[:8]))
            a.wait(lambda s: t.repo.subject(want).split("\n")[0] in "\n".join(inside(s)).split("Selection preview")[-1], "its preview")
            a.press("enter")
            a.wait(browsing, "the list closes")
            a.follow(want)
    nothing_done(t, state)


@check("jump-outside", "a parent, child or working copy that the revset leaves out is shown in a temporary view with a note and a mark; ^L does nothing to it; ^O goes back to where one was", fixture="config-revset")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a, state = t.start(), t.repo.state(True)
    cursor(t, a, order[-1])
    a.p.settle()
    before = (graph(a.s), preview(a.s), a.s.lines()[1])
    out = t.repo.read("log", "--no-graph", "-r", f"{order[-1]}-", "-T", "change_id")
    expect(out not in order, "the parent is in the revset, so this proves nothing")
    a.press("[")
    a.wait(lambda s: "temporary view (up to 40) · + outside filter" in s.lines()[2] and "· context view" in s.lines()[1] and out in s.text(), "the temporary view", 20)
    a.p.settle()
    marks = [l for l in a.s.lines() if out[:8] in l]
    expect("temporary view" in a.s.lines()[2] and any("+" in l.split(out[:8])[0] for l in marks), f"the note or the + is missing: {marks}")
    kept = (graph(a.s), preview(a.s))
    a.press("ctrl+l")
    a.p.settle(0.4)
    expect((graph(a.s), preview(a.s)) == kept, "^L changed the temporary view")
    a.press("ctrl+o")
    a.wait(lambda s: "temporary view" not in s.text(), "^O goes back")
    a.follow(order[-1])
    a.p.settle()
    expect((graph(a.s), preview(a.s)) == before[:2], "it isn't where it was")
    nothing_done(t, state)
    a.press("ctrl+o")
    a.p.settle(0.4)
    a.follow(order[-1])


@check("jump-temporary-write", "n in a temporary view works on the change that is selected there, and leaves the view", fixture="config-revset")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    a = t.start()
    cursor(t, a, order[-1])
    out = t.repo.read("log", "--no-graph", "-r", f"{order[-1]}-", "-T", "change_id")
    a.press("[")
    a.wait(lambda s: "temporary view" in s.lines()[2] and out[:8] in s.text(), "the temporary view", 20)
    a.p.settle()
    a.press("n")
    a.wait(lambda s: message(s) == f"Created a new change on {out[:8]}." and "temporary view" not in s.text(), "the confirmation in the graph", 20)
    expect(t.repo.read("log", "--no-graph", "-r", "@-", "-T", "change_id") == out, "the new change is somewhere else")


# ---- the preview's own keys, w and ^E

@check("preview-keys", "^N ^P scroll the preview by a line, ^D ^U by half of it, from the graph and with the preview focused; they stop at both ends and select nothing", fixture="files")
def _(t):
    change = subject(t, "files: every kind")
    for with_focus in (False, True):
        a = t.start((150, 40))
        cursor(t, a, change)
        if with_focus:
            a.press("tab")
            a.wait(focused, "the preview has focus")
        a.p.settle()
        first, half = preview(a.s), len(pane_rows(a.s)) // 2
        for down, up, by in (("ctrl+n", "ctrl+p", 1), ("ctrl+d", "ctrl+u", half)):
            a.press(down)
            a.wait(lambda s: preview(s)[:-by] == first[by:], f"{down} scrolls by {by}")
            a.press(down, up, up)
            a.wait(lambda s: preview(s) == first, f"{up} twice scrolls back")
        a.press(*["ctrl+d"] * 60)
        a.p.settle()
        last = preview(a.s)
        expect(last != first and any(r.strip() for r in last[-2:]), "the end isn't in view")
        a.press("ctrl+n", "ctrl+d")
        a.hold(lambda s: preview(s) == last, "they stop at the end", 0.3)
        a.press(*["ctrl+u"] * 80)
        a.wait(lambda s: preview(s) == first, "the start again")
        expect(change.startswith(selected(a.s)), "the selection moved")
        a.quit()


@check("preview-past-ends", "scrolling on at an end of the preview isn't owed later: one key the other way moves by its full step", fixture="files", known_ts="its scroll box remembers how far it was pushed past the end, so the next key back moves by that much less")
def _(t):
    a = t.start((150, 40))
    cursor(t, a, subject(t, "files: every kind"))
    a.p.settle()
    first, half = preview(a.s), len(pane_rows(a.s)) // 2
    a.press(*["ctrl+p"] * 4)
    a.p.settle(0.3)
    a.press("ctrl+d")
    a.wait(lambda s: preview(s)[:-half] == first[half:], f"^D scrolls by {half} after ^P at the start", 4)


@check("status-view", "w shows jj's status of the working copy, also of an edit made just now and with the preview hidden; it is kept through changes from outside, and Esc or a move leaves it")
def _(t):
    a, before = t.start(), t.repo.state()
    (t.path / "just now.txt").write_text("x\n")
    a.press("p")
    a.wait(lambda s: divider(s) is None, "the preview is hidden")
    a.press("w")
    a.wait(lambda s: divider(s) and "Working-copy status" in s.lines()[2] and "A just now.txt" in "\n".join(preview(s)), "the status with the edit", 20)
    text = t.repo.read("status")
    for line in text.split("\n")[:2]:
        expect(line in "\n".join(preview(a.s)), f"jj's line {line!r} is missing")
    (t.path / "later.txt").write_text("x\n")
    subprocess.run(["jj", "status"], cwd=t.path, env=t.repo.env, capture_output=True, check=True)
    a.wait(lambda s: "Working-copy status" in s.lines()[2] and "A later.txt" in "\n".join(preview(s)), "it follows a change from outside", 10)
    a.press("esc")
    a.wait(lambda s: "Working-copy status" not in s.lines()[2], "Esc leaves it")
    a.press("w")
    a.wait(lambda s: "Working-copy status" in s.lines()[2], "the status again")
    a.press("j")
    a.follow(t.repo.order()[1][0])
    expect("Working-copy status" not in a.s.lines()[2], "a move keeps it")


@check("last-error", "^E says that there was no error, and later shows the last one in full, with the preview hidden too; Esc or d leaves it")
def _(t):
    env = t.config('revset-aliases."immutable_heads()" = "main"\n')
    t.repo.env.update(env)
    a = t.start(env=env)
    a.press("ctrl+e")
    a.wait(lambda s: message(s) == "No error has been reported.", "that there was none")
    cursor(t, a, t.repo.order()[1][0])
    a.press("e")
    a.wait(lambda s: "immutable" in message(s), "an error", 20)
    a.press("p")
    a.wait(lambda s: divider(s) is None, "the preview is hidden")
    for k in ("esc", "d"):
        a.press("ctrl+e")
        a.wait(lambda s: divider(s) and "Last error" in s.lines()[2] and "is immutable" in "\n".join(preview(s)), "the whole error")
        a.press(k)
        a.wait(lambda s: "Last error" not in s.lines()[2] and "Change " in "\n".join(preview(s)), f"{k} brings the diff back")


# ---- Space: the actions

def menu(t, a, filter=None):
    a.press("space")
    a.wait(titled("Actions"), "the menu")
    if filter:
        a.press("/")
        a.wait(caret, "the filter's field")
        a.write(filter)
        a.wait(lambda s: filter.lower() in " ".join(menu_rows(s)[:1]).lower(), f"an action called {filter!r}, not {menu_rows(a.s)}")
    a.p.settle(0.2)


def menu_rows(s):
    """The names in the menu, the chosen one first."""
    rows = [(m[1], m[2].strip()) for r in inside(s) if (m := re.match(r" ([▶ ]) (?:\S+|—) {1,7}([A-Z].*)$", r)) and "──" not in r]
    return [n for c, n in rows if c == "▶"] + [n for c, n in rows if c != "▶"]


@check("menu-filter", "/ filters the actions by name while it is typed; j k q ? n in it are text; nothing found says so; Esc clears it, then closes the menu, and nothing ran")
def _(t):
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    a.press("j")
    a.follow(t.repo.order()[1][0])
    a.p.settle()
    before = (graph(a.s), preview(a.s))
    menu(t, a)
    first = menu_rows(a.s)
    expect(first[0] == "Describe" and f"Source {t.repo.order()[1][0][:8]}" in inside(a.s)[0], f"the menu starts with {first[:3]}, {inside(a.s)[0]!r}")
    a.press("/")
    a.wait(caret, "the field")
    a.write("NEW ch")
    a.wait(lambda s: menu_rows(s) == ["New child"], "one action")
    a.write("\x05\x15jk?qn")
    a.wait(lambda s: "No matching actions." in s.text() and not menu_rows(s), "that there is none")
    a.press("enter")
    a.hold(titled("Actions"), "Enter runs nothing", 0.4)
    a.press("esc")
    a.wait(lambda s: titled("Actions")(s) and not caret(s) and menu_rows(s) == first, "Esc clears the filter")
    a.press("esc")
    a.wait(browsing, "Esc closes the menu")
    a.p.settle()
    expect((graph(a.s), preview(a.s)) == before, "the screen isn't as before")
    nothing_done(t, state, calls)


@check("menu-keys", "j, k, Up and Down go through the menu and past the headings, around its ends or not as in the original; the letters beside the actions don't run them; the choice is always in view")
def _(t):
    env, calls = writes(t)
    a, state = t.start(SMALL, env=env), t.repo.state(True)
    menu(t, a)
    seen = [menu_rows(a.s)[0]]
    for k in ["j", "down"] * 14:
        a.press(k)
        a.p.settle(0.12)
        now = menu_rows(a.s)
        expect(now and any(r.startswith(" ▶") for r in inside(a.s)), "the choice is out of view")
        seen.append(now[0])
    names = list(dict.fromkeys(seen))
    expect(names[0] == "Describe" and "Abandon" in names and "Squash" in names and len(names) > 7, f"the actions are {names}")
    for k in ("n", "e", "a", "S", "r", "u"):
        a.write(k)
        a.p.settle(0.15)
        expect(titled("Actions")(a.s), f"{k} ran something")
    a.press("esc")
    a.wait(browsing, "Esc closes it")
    nothing_done(t, state, calls)


@check("menu-runs", "each action of the menu does what its key does: describe, new, files, status, undo, abandon, load more; edit asks first in the original")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a, state = t.start(env=env), t.repo.state(True)
    cursor(t, a, order[3])
    for name, opens, closes in (("Describe", titled(f"Describe {order[3][:8]}"), ["esc"]), ("Browse changed", browsing_files, ["esc"]), ("Working-copy status", lambda s: "Working-copy status" in s.lines()[2], ["esc"]),
                                ("Undo", lambda s: "Undo" in "".join(review(s)[:1]), ["esc"]), ("Abandon", lambda s: "Abandon preview" in "".join(review(s)[:1]), ["esc"])):
        menu(t, a, name)
        a.press("enter")
        a.wait(opens, f"{name} opens", 20)
        a.p.settle(0.3)
        a.press(*closes)
        if name in ("Describe", "Undo", "Abandon"):
            a.wait(lambda s: titled("Actions")(s) and menu_rows(s)[0].startswith(name), "Esc goes back to the menu, on the same action")
            a.press("esc")
        a.wait(lambda s: browsing(s) and "Working-copy status" not in s.lines()[2], "Esc goes back to the graph")
        a.follow(order[3])
    nothing_done(t, state, calls)
    menu(t, a, "New child")
    once(t, a, calls, ["new", commit(t, order[3])], ["enter"], f"Created a new change on {order[3][:8]}.")
    cursor(t, a, order[5])
    menu(t, a, "make working")
    text = f"{order[5][:8]} is now the working copy."
    if t.app.startswith("blood"):
        a.press("enter")
        a.wait(lambda s: review(s) or message(s) == text, "a review or the result", 20)
        a.p.pump(0.9)
        if review(a.s):
            a.press("enter")
        a.wait(lambda s: browsing(s) and message(s) == text, "the confirmation", 20)
    else:
        a.press("enter")
        a.wait(lambda s: review(s), "the review", 20)
        once(t, a, calls, ["edit", commit(t, order[5])], ["enter"], text, order[5])
    a.follow(order[5])


# ---- the squash form

def form(t, a, source):
    cursor(t, a, source)
    menu(t, a, "squash")
    expect(menu_rows(a.s)[0] == "Squash", f"the first match is {menu_rows(a.s)[0]!r}")
    a.press("enter")
    title = "Squash changes" + (f" · {source[:8]}" if is_port(a) else "")
    a.wait(titled(title), f"the form for {source[:8]}")
    a.p.settle(0.2)


def field_row(s, name):
    return next((re.sub(r"^ [▶ ] ", "", r) for r in inside(s) if re.match(rf" [▶ ] {name}", r)), "")


def form_goto(a, name):
    for _ in range(5):
        if any(r.startswith(f" ▶ {name}") for r in inside(a.s)):
            return
        a.press("j")
        a.p.settle(0.12)
    raise Fail(f"no field {name} in the form: {inside(a.s)[:8]}")


def form_destination(t, a, dest):
    form_goto(a, "Destination")
    a.press("enter")
    a.wait(lambda s: "search all destinations" in foot(s), "the destinations", 20)
    a.press("/")
    a.wait(caret, "their search")
    a.write(dest[:12])
    a.wait(lambda s: chosen(s).startswith(dest[:8]) and "Resolves" in s.text(), "the destination listed first", 20)
    a.press("enter")
    a.wait(lambda s: field_row(s, "Destination").startswith(f"Destination: {dest[:8]}"), "it in the form")


def form_text(a):
    """Opens the form's description: an empty line in the original, the destination's own text in an editor in the port."""
    form_goto(a, "Description")
    a.press("enter")
    a.wait(lambda s: ("^S keep text" if is_port(a) else "Enter save description") in foot(s) and caret(s), "the description's field")
    if is_port(a):
        a.write("\x15")
        a.p.settle(0.1)


def form_ready(a):
    a.wait(lambda s: "Preview ready." in s.text(), "the preview", 20)
    a.p.settle(0.2)


def form_apply(t, a, calls, args, says, dest, command=None):
    form_goto(a, "Apply squash")
    a.p.pump(0.9)
    once(t, a, calls, args, ["enter"], says, dest, command)


@check("form-apply", "the squash form: all files, some files and a description of one's own; each is squashed once, as jj does it, and the destination is selected")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a = t.start(TALL, env=env)
    source, dest = order[2], order[1]
    form(t, a, source)
    expect([field_row(a.s, n) for n in ("Destination", "Files", "Description", "Apply")] == ["Destination: Choose a revision", "Files: All changed files", "Description: Keep destination description", "Apply squash"], f"the form is {inside(a.s)[:9]}")
    form_destination(t, a, dest)
    form_ready(a)
    form_goto(a, "Files")
    a.press("enter")
    a.wait(lambda s: "Use all files" in s.text(), "the files")
    names = [m[1] for r in inside(a.s) if (m := re.search(r"\[ \] (.*)", r))]
    expect(names == [p for _, p in files_of(t, source)], f"the files are {names}")
    a.press("j", "enter")
    a.wait(lambda s: "Select a file or choose Use all files." in s.text(), "that none is selected")
    a.press("j", "enter", "j", "j", "enter")
    a.wait(lambda s: sum("[x]" in r for r in inside(s)) == 2 and "Use 2 selected files" in s.text(), "two files ticked")
    a.press("k", "k", "k", "enter")
    a.wait(lambda s: field_row(s, "Files") == "Files: 2 selected", "two files in the form")
    form_ready(a)
    args = ["squash", "--from", commit(t, source), "--into", commit(t, dest), "--use-destination-message", "--", *(f'root-file:"{n}"' for n in (names[0], names[2]))]
    form_apply(t, a, calls, args, f"Squashed {source[:8]} into {dest[:8]}.", dest, f"--from {commit(t, source)} --into {commit(t, dest)}")
    source, dest = order[4], order[6]
    form(t, a, source)
    form_destination(t, a, dest)
    form_ready(a)
    form_text(a)
    a.write("my own 漢字 text")
    a.press("ctrl+s" if is_port(a) else "enter")
    a.wait(lambda s: field_row(s, "Description") == "Description: my own 漢字 text", "it in the form")
    form_ready(a)
    args = ["squash", "--from", commit(t, source), "--into", commit(t, dest), "--message", "my own 漢字 text"]
    form_apply(t, a, calls, args, f"Squashed {source[:8]} into {dest[:8]}.", dest, f"--from {commit(t, source)} --into {commit(t, dest)}")
    source, dest = order[7], order[9]
    form(t, a, source)
    form_destination(t, a, dest)
    form_ready(a)
    args = ["squash", "--from", commit(t, source), "--into", commit(t, dest), "--use-destination-message"]
    form_apply(t, a, calls, args, f"Squashed {source[:8]} into {dest[:8]}.", dest, f"--from {commit(t, source)} --into {commit(t, dest)}")


@check("form-files-odd", "the form squashes a file whose name a fileset would misread, and only that one", fixture="files")
def _(t):
    t.repo.jj("config", "set", "--repo", 'revset-aliases."immutable_heads()"', "root()")
    env, calls = writes(t)
    a = t.start((150, 70), env=env)
    dest = subject(t, "files: base")
    for name in ("glob *.txt", 'quote "x" \\ y.txt', "a|b & ~c().txt"):
        source = subject(t, "files: every kind")
        form(t, a, source)
        form_destination(t, a, dest)
        form_goto(a, "Files")
        a.press("enter")
        a.wait(lambda s: "Use all files" in s.text(), "the files")
        a.press(*["j"] * (2 + [p for _, p in files_of(t, source)].index(name)), "enter")
        a.wait(lambda s: any(r.rstrip().endswith("[x] " + name) for r in inside(s)) and re.search("Use 1 selected files?", s.text()), f"{name!r} ticked")
        a.press(*["k"] * 40)
        a.p.settle(0.2)
        while not any(r.startswith(" ▶ Use 1 selected") for r in inside(a.s)):
            a.press("j")
            a.p.settle(0.1)
        a.press("enter")
        form_ready(a)
        args = ["squash", "--from", commit(t, source), "--into", commit(t, dest), "--use-destination-message", "--", "root-file:" + json.dumps(name)]
        form_apply(t, a, calls, args, f"Squashed {source[:8]} into {dest[:8]}.", dest, f"--from {commit(t, source)}")


@check("form-escape", "the squash form: Esc goes back one step at a time, keeping what was chosen; ^D keeps the destination's text; Apply without a destination says what is missing; nothing is written")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a, state = t.start(TALL, env=env), t.repo.state(True)
    form(t, a, order[3])
    form_goto(a, "Apply")
    a.press("enter")
    a.wait(lambda s: "Choose a destination first." in s.text(), "what is missing")
    if is_port(a):  # the text to edit is the destination's, so that comes first
        form_goto(a, "Description")
        a.press("enter")
        a.wait(lambda s: "Choose a destination first" in s.text(), "that the destination is missing")
        form_destination(t, a, order[6])
        form_ready(a)
    form_text(a)
    a.write("dropped")
    a.press("esc")
    if is_port(a):
        a.wait(lambda s: "Esc again" in s.text(), "a question before the text is dropped")
        a.p.pump(0.1)
        a.press("esc")
    a.wait(lambda s: "Enter edit/apply" in foot(s) and "Keep destination" in field_row(s, "Description"), "Esc drops it")
    form_text(a)
    a.write("kept?")
    a.press("ctrl+d")
    a.wait(lambda s: "Enter edit/apply" in foot(s) and "Keep destination" in field_row(s, "Description"), "^D keeps the destination's text")
    form_destination(t, a, order[5])
    form_ready(a)
    form_goto(a, "Destination")
    a.press("enter")
    a.wait(lambda s: "search all destinations" in foot(s), "the destinations", 20)
    a.press("esc")
    a.wait(lambda s: field_row(s, "Destination").startswith(f"Destination: {order[5][:8]}"), "Esc keeps the destination")
    form_goto(a, "Files")
    a.press("enter")
    a.wait(lambda s: "Use all files" in s.text(), "the files")
    a.press("j", "j", "enter")
    a.press("esc")
    a.wait(lambda s: field_row(s, "Files") == "Files: All changed files", "Esc drops the ticks")
    a.press("esc")
    a.wait(browsing, "Esc closes the form")
    a.follow(order[3])
    nothing_done(t, state, calls)


@check("form-description-lines", "the port's form edits the destination's whole description: Enter and a paste add lines, ^S keeps the text and writes nothing yet, and Apply stores all of it, once",
       contract_only="the original's field has one line, and Enter saves it")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a, state = t.start(TALL, env=env), t.repo.state(True)
    form(t, a, order[2])
    form_destination(t, a, order[4])
    form_ready(a)
    form_goto(a, "Description")
    a.press("enter")
    a.wait(lambda s: "^S keep text" in foot(s) and described(t, order[4]).strip() in s.text(), "the destination's own text")
    a.press("enter", "enter")
    a.write("second")
    a.press("enter")
    a.write(paste("- a\r\n- b"))
    a.p.settle(0.3)
    expect("^S keep text" in foot(a.s), "Enter or the paste closed the editor")
    nothing_done(t, state, calls)
    a.press("ctrl+s")
    form_ready(a)
    expect("(4 more lines)" in field_row(a.s, "Description"), f"the form says {field_row(a.s, 'Description')!r}")
    nothing_done(t, state, calls)
    text = described(t, order[4]).strip() + "\n\nsecond\n- a\n- b"
    args = ["squash", "--from", commit(t, order[2]), "--into", commit(t, order[4]), "--message", text]
    form_apply(t, a, calls, args, f"Squashed {order[2][:8]} into {order[4][:8]}.", order[4], f"--from {commit(t, order[2])} --into {commit(t, order[4])}")


@check("form-stale", "the repository changed after the form's preview: Apply writes nothing, and says so; p prepares it again")
def _(t):
    order = [c for c, _, _ in t.repo.order()]
    env, calls = writes(t)
    a = t.start(TALL, env=env)
    form(t, a, order[3])
    form_destination(t, a, order[5])
    form_ready(a)
    form_goto(a, "Apply")
    a.p.pump(0.9)
    t.repo.jj("bookmark", "create", "outside", "-r", order[8])
    state = t.repo.state(True)
    a.press("enter")
    a.wait(lambda s: "changed since this preview" in " ".join(inside(s)), "the refusal", 20)
    a.p.settle()
    nothing_done(t, state, calls)
    a.press("p")
    form_ready(a)
    args = ["squash", "--from", commit(t, order[3]), "--into", commit(t, order[5]), "--use-destination-message"]
    form_apply(t, a, calls, args, f"Squashed {order[3][:8]} into {order[5][:8]}.", order[5], f"--from {commit(t, order[3])}")


# ---- every mode: windows, changes from outside, and quitting

MODES = {
    "describe": [["enter"], titled("Describe")],
    "describe-changed": [["enter"], titled("Describe"), ["x"], ["esc"], lambda s: "Unsaved changes" in s.text()],
    "revset": [["L"], titled("Revset")],
    "revset-error": [["L"], titled("Revset"), ["(", "enter"], lambda s: "Syntax error" in s.text()],
    "search": [["/"], searching, ["c"], lambda s: "1 of" in s.lines()[1]],
    "files": [["l"], browsing_files],
    "files-filter": [["l"], browsing_files, ["/"], caret, ["t"]],
    "menu": [["space"], titled("Actions")],
    "menu-filter": [["space"], titled("Actions"), ["/"], caret, ["n"]],
    "abandon": [["a"], lambda s: "Abandon preview" in s.text() and "Preparing" not in s.text()],
    "squash": [["S"], squashing],
    "squash-review": [["S"], squashing, ["j"], ["enter"], lambda s: "Squash preview" in s.text()],
    "destination": [["S"], squashing, ["/"], titled("Choose destination"), ["c"]],
    "form": [["space"], titled("Actions"), ["/", *"squash"], ["enter"], titled("Squash changes")],
    "form-files": [["space"], titled("Actions"), ["/", *"squash"], ["enter"], titled("Squash changes"), ["j"], ["enter"], lambda s: "Use all files" in s.text()],
    "form-description": None,  # differs between the apps, see field()
    "status": [["w"], lambda s: "Working-copy status" in s.lines()[2]],
}


def enter_mode(t, a, name):
    order = [c for c, _, _ in t.repo.order()]
    a.press("j", "j", "j")
    a.follow(order[3])
    a.p.settle()
    opened(a, MODES[name] or field(t.app, name)[0])
    a.p.settle(0.4)


def around(t, s):
    """The screen. On the original an open frame counts in full and the panes around it only by their text, without the
    preview: resizing under a frame gives the pane's border another colour there, and see windows-preview."""
    if t.app.startswith("blood"):
        return picture(s)
    o, end = overlay(s), next((x for x in range(s.cols) if s.cells[top(s)][x][0] == "┬"), s.cols)
    right = o and next(x for x in range(o[3], s.cols) if s.cells[o[2]][x][0] == "┐")
    rows = []
    for y, row in enumerate(picture(s)):
        framed = o and o[2] <= y <= o[2] + len(o[1]) + 1
        rows.append((row[o[3]:right + 1] if framed else []) + [(c[0],) for c in (row[:o[3]] if framed else row)[:s.cols if y < top(s) or y >= s.rows - 2 else end]])
    return rows


@check("windows-preview", "the preview shows the whole diff again after the window was very small while a search was typed", known_ts="the hunks of the diff stay blank after a tiny window, until the diff is loaded anew")
def _(t):
    a = t.start()
    enter_mode(t, a, "search")
    before = preview(a.s)
    for size in ((80, 24), (40, 10), (20, 5), (12, 3), (1, 1), (300, 100), (30, 60), (150, 40)):
        a.resize(*size)
        a.p.settle(0.25)
    a.wait(lambda s: preview(s) == before, "the same preview", 5)


for _name in MODES:
    def _(t, name=_name):
        env, calls = writes(t)
        a, state = t.start(env=env), t.repo.state(True)
        enter_mode(t, a, name)
        before, at = around(t, a.s), caret(a.s)
        for size in ((80, 24), (40, 10), (20, 5), (12, 3), (1, 1), (300, 100), (30, 60), (150, 40)):
            a.resize(*size)
            a.p.settle(0.25)
            a.alive()
        try:
            a.wait(lambda s: around(t, s) == before and caret(s) == at, "")
        except Fail:
            now = around(t, a.s)
            y = next((y for y in range(len(before)) if now[y] != before[y]), None)
            x = next((x for x in range(len(before[y])) if now[y][x:x + 1] != before[y][x:x + 1]), None) if y is not None else None
            raise Fail(f"back at the first size the caret is at {caret(a.s)}, was {at}; first other row {y}, column {x}, {before[y][x] if y is not None else ''} and now {now[y][x:x + 1] if y is not None else ''}:\n  " + ("" if y is None else "\n  ".join("".join(c[0] for c in p[y]) for p in (before, now))))
        nothing_done(t, state, calls)
        a.press("ctrl+c")
        a.wait(lambda s: s.alt is None, "Ctrl+C gives the terminal back")
        expect(a.p.wait(10) is not None, "still running 10 s later")
        a.restored()
        t.nothing_left()
    check(f"mode-{_name}-windows", f"mode {_name}: windows of many sizes, down to 1x1, and back to the same screen; Ctrl+C then quits, with nothing written")(_)

    def _(t, name=_name):
        env, calls = writes(t)
        a = t.start(env=env)
        enter_mode(t, a, name)
        before = picture(a.s)
        t.repo.jj("new", "--no-edit", "-m", "from outside", t.repo.order()[6][0])
        state = t.repo.state(True)
        overlaid = overlay(a.s) is not None or name in ("search", "squash")
        if overlaid:
            a.hold(lambda s: picture(s) == before, "the screen stays while the mode is open", 4)
        for k in ("esc",) * 4:
            if browsing(a.s) and "Working-copy" not in a.s.lines()[2] and not caret(a.s):
                break
            a.press(k)
            a.p.settle(0.4)
        a.wait(lambda s: browsing(s) and any("from outside" in r for r in graph(s)), "back in the graph the outside change shows", 12)
        nothing_done(t, state, calls)
    check(f"mode-{_name}-outside", f"mode {_name}: a change from outside leaves an open field, list or review alone, and shows once it is closed")(_)

# ---- keys whose actions the port leaves out

# Batch 1 gives these no action in the graph. Enter isn't pressed behind them: it opens the description editor.
OTHER_KEYS = ["c", "m", "H", "R", "f", "ctrl+s", "home", "end"]
# These have one in the graph, but none while a destination is chosen.
GRAPH_KEYS = ["A", "s", "v", "o", "t", "b", "B", "g", "L", "'", '"', "[", "]", "ctrl+o", "D", "e", "S", "a", "n", "space", "l", "right", "h", "left", "d", "w", "ctrl+e", "ctrl+n", "ctrl+p", "ctrl+u", "ctrl+d"]


@check("other-keys-browse", "each key of the original whose action the port leaves out, alone and followed by y, neither changes the repository nor ends the app",
       contract_only="the original's keys open menus and change the repository")
def _(t):
    env, calls = logged(t)
    a, state = t.start(env=env), t.repo.state(True)
    for k in OTHER_KEYS:
        for keys in ([k], [k, "y"]):
            a.press(*keys)
            a.p.settle(0.15)
            a.alive()
            expect(browsing(a.s), f"{' '.join(keys)} left the graph")
        expect(t.repo.state(True) == state, f"{k} changed the repository")
    expect(not calls(), f"jj was called to write: {calls()}")
    a.press("k", "j")
    a.follow(t.repo.order()[1][0])


@check("other-keys-choosing", "while choosing a destination neither those keys nor the commands of the graph leave the choice, move it or write",
       contract_only="the original's / searches for a destination")
def _(t):
    env, calls = logged(t)
    order = [c for c, _, _ in t.repo.order()]
    a, state = t.start(env=env), t.repo.state(True)
    choose(t, a, order[3])
    cursor(t, a, order[5])
    for k in [k for k in OTHER_KEYS if k != "m"] + GRAPH_KEYS:
        a.press(k)
        a.p.settle(0.15)
        a.alive()
        expect(choosing(a.s) and hint(a.s)[0].endswith(order[5][:8]), f"{k} left the choice or moved it")
        expect(t.repo.state(True) == state, f"{k} changed the repository")
    expect(not calls(), f"jj was called to write: {calls()}")
    preview_it(a)


# ---- text from the repository

def borders(s):
    """Problems with the frame, as [(row, text)]. Cells are compared by column, so a wide character can't hide a shift."""
    d, bad = divider(s), []
    rows = pane_rows(s)
    if d is None or s.cells[2][0][0] != "┌" or s.cells[2][s.cols - 1][0] != "┐":
        return [(2, "top border")]
    for y in rows:
        for x in (0, d, s.cols - 1):
            if s.cells[y][x][0] != "│":
                bad.append((y, f"column {x} has {s.cells[y][x][0]!r}: {cut(s, y, 0, s.cols)}"))
    y = rows.stop
    if y >= s.rows or (s.cells[y][0][0], s.cells[y][d][0], s.cells[y][s.cols - 1][0]) != ("└", "┴", "┘"):
        bad.append((y, "bottom border"))
    return bad


def tour(t, size, visit):
    """Select every revision, page through its preview, and call visit(app, change) on each screen."""
    a = t.start(size, raw=True)
    for i, (change, _, subject) in enumerate(t.repo.order()):
        if i:
            a.press("j")
        a.wait(lambda s: change.startswith(selected(s) or "-") and not LOADING.search(s.text()), f"{change[:8]} selected")
        a.p.settle(0.15)
        visit(a, subject)
        for _ in range(4):
            before = preview(a.s)
            a.press("pagedown")
            a.p.settle(0.15)
            visit(a, subject)
            if preview(a.s) == before:
                break
    return a


SEQUENCE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[\]P_^X].*?(?:\x1b\\|\x07)|[ -/]*[0-~])", re.S)


@check("hostile-text", "no control character of the repository's text reaches the terminal, and the frame stays whole", fixture="rich")
def _(t):
    # What the app itself sends besides CSI sequences: anything more comes from the repository.
    plain = t.start(path=fixtures.copy("small", t.tmp / "plain"), raw=True)
    plain.press("j", "tab", "?")
    plain.p.settle()
    strings = lambda a: {q for q in SEQUENCE.findall(a.p.raw.decode("utf-8", "replace")) if q[1] != "["}
    own = strings(plain)
    plain.quit("ctrl+c")
    for size in (WIDE, SMALL):
        seen = set()

        def visit(a, subject):
            bad = borders(a.s)
            expect(not bad, f"broken frame on {subject!r}: {bad[:3]}")
            expect(a.s.alt is not None and a.s.modes.get(1049), f"the alternate screen was left on {subject!r}")
            if "case-hostile" in subject and "PWNED" in "\n".join(preview(a.s)):
                seen.add(subject)
        a = tour(t, size, visit)
        s, raw = a.s, a.p.raw.decode("utf-8", "replace")
        expect(len(seen) >= 4, f"the hostile text showed, as plain text, only on {seen}")
        expect(s.bell == 0, f"{s.bell} bells")
        expect(not [u for u in s.unknown if u.startswith("C1")], f"C1 controls: {s.unknown}")
        expect("\x1b[?1049l" not in raw, "the alternate screen was left for a moment")
        expect(not strings(a) - own, f"sequences the app doesn't send by itself: {sorted(strings(a) - own)[:5]}")
        stray = set(re.findall(r"[\x00-\x07\x0b-\x0c\x0e-\x1f\x7f-\x9f]", SEQUENCE.sub("", raw)))
        expect(not stray, f"control characters outside sequences: {stray}")
        a.quit()


@check("wide-text", "with wide characters, emoji and combining marks every pane border stays in its column", fixture="rich")
def _(t):
    for size in (WIDE, SMALL, (81, 25), (120, 60)):
        columns = set()

        def visit(a, subject):
            columns.add(divider(a.s))
            bad = borders(a.s)
            expect(not bad, f"misaligned on {subject!r}: {bad[:3]}")
        tour(t, size, visit).quit()
        expect(len(columns) == 1, f"the divider moved: {columns}")


# ---- running

def run_check(app, name, keep):
    spec, t, at = CHECKS[name], None, time.time()
    reason = where = screen = ""
    deferred = False
    try:
        t = T(app, spec, keep)
        spec["fn"](t)
    except Exception as e:
        deferred = isinstance(e, KnownBatchOne)
        frame = e.__traceback__
        while frame.tb_next:
            frame = frame.tb_next
        reason = str(e) if isinstance(e, Fail) else f"{type(e).__name__} at line {frame.tb_lineno}: {e}"
        if t and t.running:
            a = t.running[-1] if not isinstance(e, Fail) or len(t.running) == 1 else next((x for x in reversed(t.running) if x.p.pid), t.running[-1])
            where = f"fixture {spec['fixture']}, size {a.size[0]}x{a.size[1]}, keys: {' '.join(a.log[-60:]) or '(none)'}"
            screen = a.s.text()
    finally:
        if t:
            t.close()
    where += f"\n  kept in {t.tmp}" if t and keep else ""
    return dict(name=name, reason=reason, deferred=deferred, where=where, screen=screen, notes=t.notes if t else [], seconds=time.time() - at)


def skip_reason(app, spec, slow):
    if spec["contract_only"] and not app.startswith("blood"):
        return "contract only: " + spec["contract_only"]
    if spec["cli_only"] and app.endswith("-helper"):
        return "the helper reads the log without running jj"
    return "needs --slow" if spec["slow"] and not slow else ""


# ---- faults to plant in the original, for the checks of everyday local work

SRC = {"app": "src/app.ts", "repo": "src/repository/repository.ts", "mut": "src/repository/mutation.ts", "review": "src/history/mutation-review.ts", "form": "src/history/history-form.ts",
       "files": "src/revisions/file-list.ts", "complete": "src/revisions/revset-completion.ts", "recent": "src/revisions/revset-history.ts", "search": "src/ui/revision-search.ts", "keys": "src/ui/keybindings.ts",
       "tree": "src/history/tree-comparison.ts", "view": "src/revisions/history-view.ts", "jj": "src/repository/jj-process.ts"}
RUN = "else await run(this.root, mutationArgs(prepared.action));"
ONKEY = "  function onKey(key: KeyEvent) {\n    if (stopped) return;\n"
STALE = 'if (await this.operationId() !== prepared.operationId) throw new Error("Repository changed since this preview. Review the action again before applying.");'
TYPING = '(prompt.kind === "describe" || prompt.kind === "revset" || searchInput.focused || fileFilterInput.focused || pickerSearch?.active || prompt.kind === "form" && prompt.form.typing)'
FAULTS = {  # name: (what it does, [(file, old, new)], the checks to run on it)
    "new-on-parent": ("n makes a sibling", [("mut", 'args = ["new", action.parent.commitId]', 'args = ["new", action.parent.commitId + "-"]')], "new-* at-once-immutable menu-runs"),
    "new-on-working-copy": ("n ignores the selection", [("mut", 'args = ["new", action.parent.commitId]', 'args = ["new", "@"]')], "new-* at-once-focused jump-temporary-write"),
    "write-twice": ("each write runs twice", [("repo", RUN, "else { await run(this.root, mutationArgs(prepared.action)); await run(this.root, mutationArgs(prepared.action)).catch(() => {}); }")], "new-* edit-* at-once* describe-* abandon-* squash-* form-*"),
    "write-retried": ("a failed write is tried again", [("repo", RUN, "else await run(this.root, mutationArgs(prepared.action)).catch(() => run(this.root, mutationArgs(prepared.action)));")], "at-once-fails describe-fails"),
    "extra-operation": ("a write makes an operation more", [("repo", RUN, "else { await run(this.root, [\"new\", \"--no-edit\", \"@\"]); " + RUN[5:] + " }")], "new-* edit-* at-once* abandon-apply abandon-twice squash-apply squash-conflicts form-apply describe-save describe-empty describe-paste menu-runs"),
    "files-left": ("writes leave the files on disk alone", [("repo", RUN, "else await run(this.root, [\"--ignore-working-copy\", ...mutationArgs(prepared.action)]);")], "new-* edit-* abandon-apply squash-apply"),
    "change-ids": ("n and e name the change, not the commit", [("mut", 'args = ["new", action.parent.commitId]', 'args = ["new", action.parent.changeId]'), ("mut", 'args = ["edit", action.revision.commitId]', 'args = ["edit", action.revision.changeId]')], "new-* edit-* at-once-*"),
    "stale-commit": ("a write doesn't look whether its change was rewritten", [("repo", "    await this.assertCurrent(targets, operationId);\n    let summary", "    let summary")], "at-once-rewritten describe-stale new-dirty"),
    "keys-while-writing": ("keys start actions while a write runs", [("app", "    if (isBusy() || stopped) return;\n    busy = true;", "    if (stopped) return;\n    busy = true;"), ("app", "  function isBusy() {", "  function isBusy() { return false;\n"), ("review", "if (this.applying || this.state.kind === \"disposed\") return null;", "if (this.state.kind === \"disposed\") return null;")], "at-once-burst describe-twice abandon-twice"),
    "quit-kills": ("quitting kills a running write", [("jj", "  const { timeoutMs = 30_000,", "  if (args[0] === \"new\") (globalThis as any).write = proc;\n  const { timeoutMs = 30_000,"),
                   ("app", "    if (stopped) return;\n    stopped = true;", "    if (stopped) return;\n    stopped = true;\n    { const w = (globalThis as any).write; if (w && w.exitCode === null) try { process.kill(-w.pid, \"SIGKILL\"); } catch {} }")], "at-once-quit"),
    "errors-hidden": ("errors aren't shown", [("app", "    if (error) lastError = text;\n    if (overlay.visible)", "    if (error) return;\n    if (overlay.visible)")], "at-once-immutable at-once-fails describe-fails describe-immutable describe-stale revset-bad last-error abandon-immutable squash-refused form-stale"),
    "not-followed": ("after a write the selection stays", [("app", 'const followWorkingCopy = ["new", "edit", "restore", "undo", "split"].includes(action.kind);', "const followWorkingCopy = false;"), ("app", '      if (index >= 0) { list.setSelectedIndex(index); await loadPreview(); }\n    }\n  }\n  /** Applies', "    }\n  }\n  /** Applies")], "new-* edit-* at-once-focused squash-apply form-apply describe-save"),
    "edit-makes-new": ("e makes a new change on an edited one", [("repo", RUN, 'else { await run(this.root, mutationArgs(prepared.action)); if (prepared.action.kind === "edit") await run(this.root, ["new"]); }')], "edit-* at-once-focused"),
    "describe-joiner-loss": ("saving strips joiners", [("mut", '"--message", action.description]; break;\n    case "new"', '"--message", action.description.replaceAll("\\u200d", "")]; break;\n    case "new"')], "describe-joiners"),
    "describe-trims": ("a saved description loses its indentation and blank lines", [("mut", '"--message", action.description]; break;\n    case "new"', '"--message", action.description.split("\\n").map(l => l.trim()).filter(Boolean).join("\\n")]; break;\n    case "new"')], "describe-save describe-paste describe-long describe-fails"),
    "describe-cut": ("a saved description is cut", [("mut", '"--message", action.description]; break;\n    case "new"', '"--message", action.description.slice(0, 1500)]; break;\n    case "new"')], "describe-*"),
    "describe-other": ("the text goes to the working copy", [("mut", 'args = ["describe", action.revision.commitId,', 'args = ["describe", "@",')], "describe-*"),
    "describe-no-question": ("Esc drops a changed text at once", [("app", 'if (key.name === "escape" && !state.discard && descriptionInput.plainText !== state.original)', "if (false)")], "describe-* field-describe-*"),
    "describe-question-stays": ("typing on doesn't take the question back", [("app", 'if (state.discard && key.name !== "escape") { state.discard = false; overlay.report(""); }', "")], "describe-escape"),
    "describe-saves-same": ("an unchanged description is another one", [("app", "const value = current.kind === \"describe\" ? descriptionInput.plainText", "const value = current.kind === \"describe\" ? descriptionInput.plainText + \" .\"")], "describe-unchanged describe-save describe-empty"),
    "caret-at-start": ("the editor opens with the caret at the start", [("app", "      descriptionInput.gotoBufferEnd();\n", "")], "describe-*"),
    "editor-closes": ("a failed save closes the editor", [("app", "      if (prompt.kind === \"confirm\" && prompt.edit) prompt.edit();\n", "      if (prompt.kind === \"confirm\" && prompt.edit) prompt.edit(); else if (prompt.kind === \"describe\") closePrompt();\n")], "describe-fails describe-stale describe-immutable"),
    "no-timeout": ("a write has no timeout", [("jj", "timedOut = true; stop();", "timedOut = true; if (args[0] !== \"describe\") stop();")], "describe-hangs"),
    "letters-lost": ("one letter does nothing in text fields", [("app", ONKEY, ONKEY + f'    if ({TYPING} && key.name === "j") {{ key.preventDefault(); return; }}\n')], "field-* menu-filter describe-save"),
    "letters-act": ("q quits in text fields", [("app", ONKEY, ONKEY + f'    if ({TYPING} && key.name === "q") {{ stop(); renderer.destroy(); return; }}\n')], "field-* describe-save describe-long"),
    "word-delete-lost": ("^W does nothing in text fields", [("app", ONKEY, ONKEY + f'    if ({TYPING} && key.ctrl && key.name === "w") {{ key.preventDefault(); return; }}\n')], "field-*"),
    "vertical-lost": ("Up does nothing in the editor", [("app", "    if (isBusy()) { key.preventDefault(); return; }\n    if (state.discard &&", "    if (isBusy() || key.name === \"up\") { key.preventDefault(); return; }\n    if (state.discard &&")], "describe-lines describe-long"),
    "paste-enters": ("a line end in a paste is Enter", [("app", '  renderer.keyInput.on("keypress", onKey);', '  renderer.keyInput.on("keypress", onKey);\n  renderer.keyInput.on("paste", (event: any) => { if (/[\\r\\n]/.test(new TextDecoder().decode(event.bytes))) setTimeout(() => renderer.stdin.emit("data", Buffer.from("\\r")), 20); });')], "field-* describe-paste search-none"),
    "abandon-at-once": ("a abandons without a review", [("app", 'else if (action === "abandon") confirm({ kind: "abandon", revision });', 'else if (action === "abandon") applyNow({ kind: "abandon", revision });')], "abandon-*"),
    "abandon-lists-nothing": ("the review of an abandon leaves out what depends on it", [("repo", '${affected.map(label).join("\\n")}`', '`')], "abandon-*"),
    "review-any-key": ("n closes a review", [("app", "  function confirmKey(key: KeyEvent, state: Extract<Prompt, { kind: \"confirm\" }>) {\n", "  function confirmKey(key: KeyEvent, state: Extract<Prompt, { kind: \"confirm\" }>) {\n    if (key.name === \"n\") { closePrompt(); return; }\n")], "abandon-escape"),
    "stale-review": ("a review is applied though the repository changed", [("repo", STALE, "")], "abandon-stale squash-refused form-stale"),
    "squash-message": ("a squash takes the source's description", [("app", "files: [], description: destination.description });", "files: [], description: state.source.description });")], "squash-*"),
    "squash-turned": ("a squash goes the other way", [("mut", '"--from", action.revision.commitId, "--into", action.destination.commitId', '"--from", action.destination.commitId, "--into", action.revision.commitId')], "squash-* form-*"),
    "squash-trims": ("a squash trims the description", [("mut", '"--message", action.description, "--", ...action.files.map(literalPath)]; break;\n    case "split"', '"--message", action.description.split("\\n").map(l => l.trim()).join(" "), "--", ...action.files.map(literalPath)]; break;\n    case "split"')], "squash-*"),
    "squash-itself": ("the source can be its own destination", [("app", "    return moving.some(revision => revision.commitId === destination.commitId);", "    return false;")], "squash-*"),
    "squash-esc-leaves": ("Esc in the review gives the choice up", [("app", 'if (!isBusy() && key.name === "escape" && state.back) { key.preventDefault(); state.back(); void loadPreview(); }', 'if (!isBusy() && key.name === "escape" && state.back) { key.preventDefault(); closePrompt(); void loadPreview(); }')], "squash-escape"),
    "choosing-n": ("n works while choosing", [("app", '    if (action === "togglePreview") { setPreviewVisible(!preview.visible); return; }\n    if (isBusy()) return;\n    if (key.name === "escape" && state', '    if (action === "togglePreview") { setPreviewVisible(!preview.visible); return; }\n    if (isBusy()) return;\n    if (key.name === "n") { closePrompt(); createChild(state.source); return; }\n    if (key.name === "escape" && state')], "squash-start"),
    "conflicts-hidden": ("a review doesn't count new conflicts", [("tree", "this.conflicts = trees?.newConflicts ?? 0;", "this.conflicts = 0;")], "squash-conflicts"),
    "search-case": ("searches heed the case", [("search", "  const needle = query.toLowerCase();\n  const targets", "  const needle = query;\n  const targets")], "destination-* search-live"),
    "search-no-ids": ("searches don't find IDs", [("search", "    || revision.changeId.startsWith(needle) || revision.commitId.startsWith(needle)\n", "")], "search-live"),
    "destination-first": ("Enter takes the first destination, whatever is chosen", [("app", "    const choice = prompt.choices[chooser.getSelectedIndex()];\n    if (choice &&", "    const choice = prompt.choices.find(c => !c.header);\n    if (choice &&")], "destination-search jump-several menu-runs"),
    "far-destination": ("a destination outside the graph isn't shown", [("app", "    if (index < 0) {\n      const context = await contextView(", "    if (index < 0) {\n      return;\n      const context = await contextView(")], "destination-outside jump-outside jump-temporary-write"),
    "file-patterns": ("paths are patterns", [("mut", "return `root-file:${JSON.stringify(path)}`;", "return `root-glob:${JSON.stringify(path)}`;")], "files-walk form-files-odd"),
    "file-letters": ("a removed file looks changed", [("files", "    this.files = files;\n    const present", "    files = files.map(f => ({ ...f, status: \"modified\" as any }));\n    this.files = files;\n    const present")], "files-walk"),
    "files-stay-open": ("Esc doesn't close the files", [("app", 'if (key.name === "escape" || action === "back" || action === "files") {\n      key.preventDefault();', 'if (action === "back" || action === "files") {\n      key.preventDefault();')], "files-* menu-runs"),
    "files-one-at-close": ("closing the files selects the next change", [("app", "    if (index >= 0) list.setSelectedIndex(index);\n    closePrompt();", "    if (index >= 0) list.setSelectedIndex(index + 1);\n    closePrompt();")], "files-open-close files-walk"),
    "marks-move": ("a mark is on the row, so the next Space takes it away", [("files", "    if (!this.marks.delete(file.path)) this.marks.add(file.path);", "    this.marks = new Set(this.marks.has(file.path) ? [] : [file.path]);")], "files-marks files-filter files-outside"),
    "filter-case": ("the files\' filter heeds the case", [("files", "path.toLowerCase().includes(filter.toLowerCase())", "path.includes(filter)")], "files-filter"),
    "filter-kept": ("Esc keeps the typed filter", [("app", "    if (cancel) fileList.setFilter(state.typing);\n", "")], "files-filter"),
    "files-unscrolled": ("the files\' highlight leaves the view", [("files", "    this.scrollChildIntoView(row.id);", "")], "files-long"),
    "files-focus-lost": ("j moves in the files with the diff focused", [("app", "      if (focus === \"preview\") preview.scrollBy(direction);\n      else if (direction < 0) fileList.moveUp(); else fileList.moveDown();", "      if (direction < 0) fileList.moveUp(); else fileList.moveDown();")], "files-focus"),
    "files-empty-silent": ("an empty change isn't called empty", [("app", 'show("Empty change. No changed files.", "Changed files");\n  }\n  function fitTitle', 'show("", "Changed files");\n  }\n  function fitTitle'), ("app", "Empty change. No changed files.", "Changed files.")], "files-empty"),
    "files-graph-keys": ("n works in the files", [("app", '    const action = keyAction;\n    if (action === "togglePreview") { key.preventDefault(); setPreviewVisible(!preview.visible); return; }\n    if (key.name === "escape" || action === "back"', '    const action = keyAction;\n    if (key.name === "n") { closeFiles(); createChild(state.revision); return; }\n    if (action === "togglePreview") { key.preventDefault(); setPreviewVisible(!preview.visible); return; }\n    if (key.name === "escape" || action === "back"')], "files-other-keys"),
    "files-forget": ("a reload of the files highlights the first one", [("app", "expandFiles(revision, files, fileList.selectedFile?.path);\n    if (dropped)", "expandFiles(revision, files);\n    if (dropped)")], "files-outside"),
    "revset-empty": ("an empty revset shows everything", [("app", "await refresh(value.trim() || defaultRevset);", 'await refresh(value.trim() || "all()");')], "revset-apply revset-prefilled"),
    "revset-top": ("a new revset selects the first row", [("app", "await refresh(value.trim() || defaultRevset);\n      closePrompt();", "await refresh(value.trim() || defaultRevset);\n      closePrompt(); list.setSelectedIndex(0); await loadPreview();")], "revset-keeps"),
    "revset-appends": ("typing doesn't replace the revset in the field", [("app", "      revsetPrefilled = input.value !== \"\";\n", "      revsetPrefilled = false;\n")], "revset-* field-revset-*"),
    "revset-esc-applies": ("Esc applies the revset", [("app", '    if (key.name === "escape") { key.preventDefault(); goBack(); }\n    else if (key.name === "pageup"', '    if (key.name === "escape") { key.preventDefault(); if (prompt.kind === "revset") void submit(); else goBack(); }\n    else if (key.name === "pageup"')], "revset-escape field-revset-letters"),
    "revset-error-closes": ("a refused revset closes the field", [("app", '    if (current.kind === "revset") await run("Loading revset…", async () => {\n      await refresh', '    if (current.kind === "revset") await run("Loading revset…", async () => {\n      closePrompt();\n      await refresh')], "revset-bad"),
    "complete-one-way": ("Shift-Tab completes forwards", [("app", "completionIndex = (completionIndex + (backwards ? (completionIndex < 0 ? 0 : -1) : 1)", "completionIndex = (completionIndex + 1")], "revset-complete"),
    "complete-all": ("a completion replaces the whole text", [("complete", "return { value: value.slice(0, item.start) + item.text + value.slice(item.end),", "return { value: item.text,")], "revset-complete"),
    "complete-bare": ("completed names aren't quoted", [("complete", "return /^[A-Za-z_][A-Za-z0-9_]*$/.test(name) ? name : JSON.stringify(name);", "return name;")], "revset-complete-odd"),
    "recent-all": ("recent revsets of all repositories are suggested", [("recent", "return (await readHistoryFile(path)).repositories[root]?.slice(0, revsetHistoryLimit) ?? [];", "return Object.values((await readHistoryFile(path)).repositories).flat();")], "revset-recent*"),
    "recent-last": ("a used revset goes to the end", [("recent", "  return [applied, ...entries.filter(entry => entry !== applied)].slice(0, revsetHistoryLimit);", "  return [...entries.filter(entry => entry !== applied), applied];")], "revset-recent"),
    "recent-breaks": ("a broken file of recent revsets ends the app", [("recent", "if (error instanceof SyntaxError) return { repositories: {}, corrupt: true };", "if (error instanceof SyntaxError) process.exit(1);")], "revset-recent*"),
    "recent-raw": ("recent revsets are shown as they are", [("app", "fg(colors.text)(`${first + index === completionIndex ? \">\" : \" \"} ${padText(terminalText(item.label), width, renderer.widthMethod)}  `)", "fg(colors.text)(`${first + index === completionIndex ? \">\" : \" \"} ${item.label}  `)")], "revset-recent*"),
    "refresh-closes": ("a change from outside closes what is open", [("app", 'const idle = () => prompt.kind === "browse" ||', 'const idle = () => { if (prompt.kind !== "browse" && observedOperation) void repository.operationId().then(id => { if (id !== observedOperation && prompt.kind !== "browse") { searchInput.blur(); searchInput.visible = false; closePrompt(); } }); return prompt.kind === "browse"; };\n  const idleBefore = () => prompt.kind === "browse" ||')], "mode-* revset-outside describe-stale search-outside files-outside"),
    "refresh-off": ("changes from outside don't show", [("app", "const refreshInterval = options.refreshIntervalMs ?? 2000;", "const refreshInterval = 0;")], "mode-* revset-outside search-outside files-outside describe-stale status-view describe-unrelated"),
    "search-order": ("matches go the other way", [("app", "function nextMatch(direction: number) {\n", "function nextMatch(direction: number) {\n    direction = -direction;\n")], "search-live"),
    "search-no-wrap": ("' stops at the last match", [("app", ": (index + direction + search.matches.length) % search.matches.length;", ": Math.max(0, Math.min(search.matches.length - 1, index + direction));")], "search-live"),
    "search-esc-stays": ("Esc in a search stays at the match", [("app", "      displayView(state.view);\n    } else {", "    } else {")], "search-cancel search-fast field-search-*"),
    "search-late": ("Enter right behind the text keeps the search before", [("app", "      await updateSearch();\n      if (stopped || prompt !== state) return;", "      if (stopped || prompt !== state) return;")], "search-fast search-outside"),
    "search-none-moves": ("a search without a match goes to the top", [("app", "    const first = search.matches[0];\n    if (first) await navigate(first, request);", "    const first = search.matches[0] ?? revisions[0];\n    if (first) await navigate(first, request);")], "search-none"),
    "jump-turned": ("[ and ] are turned around", [("app", '`${direction === "parent" ? "parents" : "children"}(', '`${direction === "parent" ? "children" : "parents"}(')], "jump-*"),
    "jump-first": ("several parents: the first is taken", [("app", "if (targets.length === 1) { await navigate(target); return; }", "{ await navigate(target); return; }")], "jump-*"),
    "return-top": ("^O goes to the first row", [("app", "if (returnPoint) { const view = returnPoint; returnPoint = null; displayView(view);", "if (returnPoint) { const view = returnPoint; returnPoint = null; displayView({ ...view, index: 0 });")], "jump-outside"),
    "half-is-whole": ("^D scrolls a page", [("app", 'preview.scrollBy(direction * (action === "previewUp" || action === "previewDown" ? 1 : Math.max(1, Math.floor((preview.height - 2) / 2))));\n      return;', 'preview.scrollBy(direction * (action === "previewUp" || action === "previewDown" ? 1 : preview.height - 3));\n      return;')], "preview-keys"),
    "status-old": ("the status isn't of now", [("app", "read: () => repository.status(), errorTitle: \"Status error\", key: \"status\" });\n  }", "read: async () => \"The working copy has no changes.\", errorTitle: \"Status error\", key: \"status\" });\n  }")], "status-view menu-runs"),
    "last-error-short": ("^E shows the start of the error", [("app", "show(`${lastError}\\n\\nEsc", "show(`${lastError.slice(0, 12)}\\n\\nEsc")], "last-error revset-bad"),
    "menu-letters": ("the menu's letters run its actions", [("app", '  function pickerKey(key: KeyEvent, state: Extract<Prompt, { kind: "picker" }>) {\n    if (!isBusy() && pickerSearch?.handleKey(key)) return;\n', '  function pickerKey(key: KeyEvent, state: Extract<Prompt, { kind: "picker" }>) {\n    if (!isBusy() && pickerSearch?.handleKey(key)) return;\n    const hot = state.all.find(c => c.key === key.name); if (hot) { hot.choose(); return; }\n')], "menu-*"),
    "menu-filter-off": ("the menu's filter finds the start of names only", [("app", "choice.name.toLowerCase().includes(needle)", "choice.name.startsWith(query)")], "menu-*"),
    "menu-wrong": ("the menu's new child is another action", [("app", "choose: () => createChild(revision) }", "choose: () => describe(revision) }")], "menu-*"),
    "form-files-all": ("the form squashes all files whatever is ticked", [("form", "this.draft.files = index === 0 ? [] : [...this.mode.selected];", "this.draft.files = [];")], "form-*"),
    "form-text-lost": ("the form keeps the destination's description", [("form", "this.draft.keepDescription = key.ctrl;", "this.draft.keepDescription = true;")], "form-*"),
    "form-esc-closes": ("Esc in a list of the form closes it", [("form", 'if (this.mode.kind === "fields") return "close";', 'return "close";')], "form-* field-form-*"),
    "resize-closes": ("a resize closes what is open", [("app", "  function onResize(width: number) {\n", "  function onResize(width: number) {\n    if (prompt.kind !== \"browse\") { searchInput.blur(); searchInput.visible = false; closePrompt(); }\n")], "mode-*"),
    "resize-clears": ("a resize takes the text away", [("app", "  function onResize(width: number) {\n", "  function onResize(width: number) {\n    input.value = \"\"; descriptionInput.setText(\"\"); searchInput.value = \"\";\n")], "mode-*"),
    "outside-text-lost": ("describing after a change elsewhere is refused", [
        ("app", "  function describe(revision: Revision) {", "  let openedOperation: Promise<string>;\n  function describe(revision: Revision) {\n    openedOperation = repository.operationId();"),
        ("app", 'if (await review.prepare({ kind: "describe",', 'if (await openedOperation !== await repository.operationId()) throw new Error("Repository changed");\n      if (await review.prepare({ kind: "describe",'),
    ], "describe-unrelated"),
}


def patched(name):
    """A copy of the original with this fault."""
    root, here = apps.WORK / "runs" / f"fault{os.getpid()}-{name}", Path(__file__).resolve().parents[2]
    root.mkdir(parents=True)
    shutil.copytree(here / "src", root / "src")
    for f in ("package.json", "tsconfig.json"):
        shutil.copy(here / f, root / f)
    (root / "node_modules").symlink_to(here / "node_modules")
    for where, old, new in FAULTS[name][1]:
        f = root / SRC[where]
        text = f.read_text()
        if text.count(old) != 1:
            raise SystemExit(f"fault {name}: {text.count(old)} places instead of one in {SRC[where]} for {old!r}")
        f.write_text(text.replace(old, new))
    return root


def run_faults(app, names, only, slow, jobs):
    """Plant each fault in turn and print which checks find it, then the checks that ran and found none."""
    found, ran, missed = {}, set(), []
    for name in names:
        what, _, mine = FAULTS[name]
        todo = [n for w in (only or mine.split()) for n in CHECKS if (n == w or w.endswith("*") and n.startswith(w[:-1])) and not skip_reason(app, CHECKS[n], slow or name == "no-timeout") and not CHECKS[n]["known_ts"]]
        apps.ROOT = patched(name)
        try:
            with ProcessPoolExecutor(jobs, get_context("fork")) as pool:
                results = list(pool.map(run_check, *zip(*((app, n, False) for n in dict.fromkeys(todo)))))
        finally:
            shutil.rmtree(apps.ROOT)
        hits = {r["name"]: r["reason"].split("\n")[0][:110] for r in results if r["reason"]}
        ran |= {r["name"] for r in results}
        for n in hits:
            found.setdefault(n, []).append(name)
        missed += [] if hits else [name]
        print(f"{'FOUND ' if hits else 'MISSED'} {name}: {what}; by {len(hits)} of {len(results)}: {' '.join(hits) or '-'}" + "".join(f"\n         {n}: {why}" for n, why in list(hits.items())[:2]), flush=True)
    blind = [n for n in CHECKS if n in ran and n not in found]
    print(f"{len(names) - len(missed)} of {len(names)} faults found" + (f"; missed: {' '.join(missed)}" if missed else "") + f"; {len(found)} of {len(ran)} checks found one" + (f"; none by {' '.join(blind)}" if blind else ""))
    return 1 if missed else 0

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("app", choices=["ts", "ts-helper", "blood", "blood-helper"])
    p.add_argument("checks", nargs="*", metavar="CHECK")
    p.add_argument("--list", action="store_true", help="list the checks and what they expect")
    p.add_argument("--keep", action="store_true", help="keep the repositories under " + str(apps.WORK / "runs"))
    p.add_argument("--slow", action="store_true", help="also run the checks that wait for a timeout")
    p.add_argument("--jobs", type=int, default=3, help="checks at once")
    p.add_argument("--force", action="store_true", help="run skipped checks too, such as contract_only ones on ts to see them fail")
    p.add_argument("--faults", nargs="*", metavar="FAULT", help="plant these faults in the original, or all, and see which checks of everyday local work find them; CHECKs narrow those down")
    o = p.parse_args()
    if o.faults is not None:
        if [f for f in o.faults if f not in FAULTS] or o.app.startswith("blood"):
            p.error(f"faults are for the original, and these exist: {', '.join(FAULTS)}")
        for f in sorted({c["fixture"] for c in CHECKS.values()}):
            fixtures.build(f)
        return run_faults(o.app, o.faults or list(FAULTS), o.checks, o.slow, o.jobs)
    matching = {c: [n for n in CHECKS if n == c or c.endswith("*") and n.startswith(c[:-1])] for c in o.checks}
    unknown = [c for c, found in matching.items() if not found]
    if unknown:
        p.error(f"unknown checks: {', '.join(unknown)}")
    names = list(dict.fromkeys(n for found in matching.values() for n in found)) or list(CHECKS)
    if o.list:
        for n in names:
            c = CHECKS[n]
            marks = [k for k in ("alone", "slow", "cli_only", "contract_only", "known_ts") if c[k]]
            print(f"{n:24} {c['expect']}" + (f"  [{', '.join(marks)}]" if marks else ""))
        return 0
    if o.app not in apps.available():
        p.error(f"{o.app} isn't built; available: {', '.join(apps.available())}")
    at, tally, failed = time.time(), {}, []

    def report(name, r=None, skipped=""):
        known = CHECKS[name]["known_ts"] if not o.app.startswith("blood") else None
        if r and r["deferred"]:
            known = r["reason"]
        verdict = "SKIP" if skipped else "PASS" if not r["reason"] and not known else "KNOWN" if r["reason"] and known else "FAIL"
        tally[verdict] = tally.get(verdict, 0) + 1
        if verdict == "FAIL":
            failed.append(name)
        extra = skipped or (known if verdict == "KNOWN" else "; ".join(r["notes"]))
        print(f"{verdict:5} {name}" + (f" ({r['seconds']:.1f} s)" if r else "") + (f"  {extra}" if extra else ""))
        if verdict == "FAIL":
            print(f"  expected: {CHECKS[name]['expect']}\n  reason: {r['reason'] or 'passes, though it is marked known_ts: ' + known}\n  {r['where']}")
            print("".join(f"  |{line}\n" for line in r["screen"].split("\n")), end="")
        sys.stdout.flush()

    todo = []
    for n in names:
        why = "" if o.force else skip_reason(o.app, CHECKS[n], o.slow)
        report(n, skipped=why) if why else todo.append(n)
    for f in sorted({CHECKS[n]["fixture"] for n in todo}):
        fixtures.build(f)
    with ProcessPoolExecutor(o.jobs, get_context("fork")) as pool:
        for f in as_completed([pool.submit(run_check, o.app, n, o.keep) for n in todo if not CHECKS[n]["alone"]]):
            r = f.result()
            report(r["name"], r)
    for n in todo:
        if CHECKS[n]["alone"]:
            report(n, run_check(o.app, n, o.keep))
    print(f"{o.app}: " + ", ".join(f"{n} {v}" for v, n in sorted(tally.items())) + f" in {time.time() - at:.0f} s" + (f"; failed: {' '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())