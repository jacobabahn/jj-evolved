"""Side-by-side performance of the apps: python3 -B bench/blood/perf.py [--apps ts,blood] [--runs N] [--only NAME,...]

While an app is being timed its output is only read and stamped (PtyApp.record); the screen is worked out afterwards.
Start-up is the exception, because the terminal's queries need answers; the emulator's share of it is reported.
Every wait that fails is kept as a failure and shown in the table."""
import argparse, json, os, platform, random, re, shutil, statistics, subprocess, sys, threading, time
from collections import namedtuple
from contextlib import ExitStack, contextmanager
import apps, fixtures
from vt import key

COLS, ROWS = 150, 40
MISSING = float("inf")
BIG = "case-bigdiff"
SHIM = apps.WORK / "perf-shim"
SCENARIOS = {}  # name -> (function, metrics, launches per run or a fixed number of runs)
State = namedtuple("State", "marked change loaded preview")
Trace = namedtuple("Trace", "sent chunks states ok")  # states: [(time, State)], one per burst of output


def scenario(name, metrics, runs=lambda n: n):
    def add(f):
        SCENARIOS[name] = (f, metrics, runs)
        return f
    return add


class Disturbed(Exception):
    """The machine, not the app, spoiled this sample; it is kept in the file, left out of the table and repeated."""


# Waiting for a quiet machine

def busy(load, free_mb):
    """Why the machine is too busy to measure, or None."""
    memory = {l.split(":")[0]: int(l.split()[1]) // 1024 for l in open("/proc/meminfo")}
    stalled = float(re.search(r"some avg10=([\d.]+)", open("/proc/pressure/memory").read())[1])
    if apps.load() > load:
        return f"load {apps.load():.1f}"
    if memory["MemAvailable"] < free_mb:
        return f"{memory['MemAvailable']} MB free"
    return f"memory pressure {stalled}%" if stalled > 1 else None


def wait_quiet(calm, load, free_mb, deadline):
    """Return once it has been quiet for `calm` seconds on end, or False at the deadline."""
    since, said = None, None
    while time.time() < deadline:
        why = busy(load, free_mb)
        if why:
            since = None
            if not said or time.time() - said > 600:
                said = time.time()
                print(f"{time.strftime('%H:%M:%S')} waiting: {why}", file=sys.stderr, flush=True)
        elif since is None:
            since = time.time()
        if since and time.time() - since >= calm:
            return True
        time.sleep(5)
    return False


# Reading the screen

def look(screen):
    """What the screen shows: the short change ID on the selection marker's first row, and the preview's state."""
    lines = screen.lines()
    marked = None
    for line in lines[3:]:
        if line[1:2] == "▌":
            found = re.search(r"(?<!\S)[k-z]{8,}(?!\S)", line[2:])
            marked = found and found[0][:8]
            break
    top = next((i for i, line in enumerate(lines) if "Change preview" in line), None)
    if top is None:
        return State(marked, None, False, ())
    left = max(lines[top].rfind(c, 0, lines[top].index("Change preview")) for c in "┬┌╭┏")
    preview = tuple("".join(c[0] for c in row[left + 1:screen.cols - 1]).rstrip() for row in screen.cells[top + 1:])
    change = next((m[1] for m in (re.match(r"Change\s+([k-z]{32})\b", line) for line in preview) if m), None)
    # The heading of a diff has to be there too: a preview without "Loading" may simply not be drawn yet.
    loaded = change is not None and not any("Loading" in line for line in preview) and \
        any(line.startswith(("diff --git ", "Empty change.")) for line in preview)
    return State(marked, change, loaded, preview)


def graph_shown(screen):
    """A node with its change ID is up; the diff may still be loading."""
    return any(re.match(r".[▌ ][^k-z]*[@○◆×]\s+[k-z]{8,}", line) for line in screen.lines()[3:])


def shows(state, change):
    return state.loaded and state.change == change


def shows_big(state, change):
    """Lines of the big diff are up, not only its file's heading."""
    return shows(state, change) and any(line.startswith("@@ ") for line in state.preview)


def selected_diff(screen):
    """The selected revision's own diff is up."""
    s = look(screen)
    return bool(s.marked and s.loaded and s.change.startswith(s.marked))


def states(p, chunks):
    """Replay chunks and look at the screen after each burst, so a frame that took several reads is judged whole.
    A burst ends at a 2 ms pause, or after 16 ms, but not inside a synchronized update (mode 2026)."""
    out, start = [], None
    for i, (at, data) in enumerate(chunks):
        p.replay([(at, data)])
        start = at if start is None else start
        last = i + 1 == len(chunks)
        if last or (chunks[i + 1][0] - at > 0.002 or at - start > 0.016) and not p.screen.modes.get(2026):
            out.append((at, look(p.screen)))
            start = None
    return out


def observe(p, done=None, script=(), quiet=1.0, limit=20):
    """Send the script and record until output has been quiet for `quiet` seconds and `done(state)` holds."""
    sent, chunks = p.record((script[-1][0] if script else 0) + 0.02, script)
    begin, seen, new = time.perf_counter(), [], chunks
    chunks = []
    while True:
        while time.perf_counter() - max(p.last_output, begin) < quiet and time.perf_counter() - begin < limit:
            new += p.record(0.1)[1]
        seen += states(p, new)
        chunks += new
        new = []
        if done is None or done(look(p.screen)):
            return Trace([at for at, _ in sent], chunks, seen, time.perf_counter() - max(p.last_output, begin) >= quiet)
        if time.perf_counter() - begin >= limit:
            return Trace([at for at, _ in sent], chunks, seen, False)
        new = p.record(0.1)[1]


def first(trace, after, test, before=MISSING):
    """Milliseconds from `after` until `test(state)` first held, or MISSING."""
    return next(((at - after) * 1000 for at, s in trace.states if after <= at < before and test(s)), MISSING)


def spread(out, name, values):
    """Median, p95 and max of a list in which a wait that never succeeded counts as endless."""
    v = sorted(values)
    for label, x in (("median", statistics.median(v)), ("p95", v[max(0, -(-len(v) * 95 // 100) - 1)]), ("max", v[-1])):
        out.value(f"{name} {label} [ms]", x)
    missed = sum(x == MISSING for x in v)
    if missed:
        out.fail(f"{name} max [ms]", f"{missed} of {len(v)} never seen")


# Repositories and launches

def jj(repo, fixture, *args):
    env = {**os.environ, **fixtures.env(fixture)}
    return subprocess.run([shutil.which("jj"), "--no-pager", "--color=never", "--ignore-working-copy", *args],
                          cwd=repo, env=env, check=True, capture_output=True, text=True).stdout


def graph_order(repo, fixture, limit=200):
    """[(change ID, subject)] from top to bottom of the graph. Without the graph jj's order can differ."""
    revset = jj(repo, fixture, "config", "get", "revsets.log").strip() or "all()"
    out = jj(repo, fixture, "log", "--config", "ui.log-word-wrap=false", "-r", revset, "--limit", str(limit),
             "-T", '"\\x01" ++ change_id ++ " " ++ description.first_line() ++ "\\n"')
    order = [tuple(line.split("\x01", 1)[1].partition(" ")[::2]) for line in out.splitlines() if "\x01" in line]
    if len({c[:8] for c, _ in order}) != len(order):
        raise AssertionError(f"{fixture}: change IDs aren't unique on screen, so the marker can't be followed")
    return order


class Out:
    """The results of one run of one scenario on one app."""

    def __init__(self):
        self.values, self.fails, self.detail = {}, {}, {}

    def value(self, metric, x):
        if x == MISSING:
            self.fail(metric, "never seen")
        else:
            self.values[metric] = round(x, 3)

    def fail(self, metric, why):
        self.fails[metric] = why


class Bench:
    """One app's repositories. Launches reuse a copy, except where a scenario changes it."""

    def __init__(self, app, tag, stack):
        self.app, self.tag, self.stack, self.repos, self.show = app, tag, stack, {}, False

    def repo(self, fixture):
        if fixture not in self.repos:
            self.repos[fixture] = self.stack.enter_context(apps.repo_copy(fixture, self.tag))
        return self.repos[fixture]

    @contextmanager
    def launch(self, fixture, repo=None, shim=False, pages=0):
        """Start the app and wait for the first diff; with `pages`, load that many times 200 more revisions."""
        env = {}
        if shim:
            log = SHIM / "log"
            log.write_bytes(b"")
            env = {"PATH": f"{SHIM}:{fixtures.env(fixture).get('PATH', os.environ['PATH'])}", "PERF_JJ_LOG": str(log)}
        with apps.start(self.app, repo or self.repo(fixture), fixture, COLS, ROWS, env) as p:
            p.wait_for(selected_diff, 60)
            p.settle(0.5)
            for n in range(pages):
                p.press("ctrl+l")
                p.wait_for(lambda s: f"·  {200 * (n + 2)} revisions" in s.lines()[1], 60)
                p.settle(0.5)
            yield p
            if self.show:
                print(f"--- {self.app} {fixture}\n{p.screen.text()}", file=sys.stderr)
            p.press("q")  # lets it stop its own children
            if p.wait(5) is None:
                print(f"{self.app} {fixture}: still running 5 s after q, killed", file=sys.stderr)


def jj_starts():
    return (SHIM / "log").read_bytes().count(b"\0")


def make_shim():
    SHIM.mkdir(parents=True, exist_ok=True)
    (SHIM / "jj").write_text(f"#!/bin/sh\nprintf '%s\\0' \"$*\" >> \"$PERF_JJ_LOG\"\nexec {shutil.which('jj')} \"$@\"\n")
    (SHIM / "jj").chmod(0o755)


def long_lived(p, seconds=5):
    """Descendants present in every sample over `seconds`; jj processes come and go."""
    alive = None
    for _ in range(10):
        now = set(apps.children(p.main_pid))
        alive = now if alive is None else alive & now
        p.pump(seconds / 10, None)
    return alive & set(apps.children(p.main_pid))


# Scenarios

def startup(fixture):
    @scenario(f"startup-{fixture}", ["graph on screen [ms]", "diff on screen [ms]"], lambda n: max(15, n))
    def run(b, out, r):
        repo = b.repo(fixture)
        with apps.start(b.app, repo, fixture, COLS, ROWS) as p:
            feed, spent = p.screen.feed, [0.0]

            def timed(data):
                t = time.perf_counter()
                feed(data)
                spent[0] += time.perf_counter() - t
            p.screen.feed = timed
            out.value("graph on screen [ms]", (p.wait_for(graph_shown, 60) - p.t0) * 1000)
            out.value("diff on screen [ms]", (p.wait_for(selected_diff, 60) - p.t0) * 1000)
            out.detail["emulator_ms"] = round(spent[0] * 1000, 2)
            if b.show:
                print(f"--- {b.app} {fixture}\n{p.screen.text()}", file=sys.stderr)
            p.press("q")
            p.wait(5)


for _f in ("small", "rich", "large"):
    startup(_f)


def measure_memory(p, out, label):
    kids = long_lived(p)
    names = apps.children(p.main_pid)
    swapped = sum(apps.pss_kb(k, "SwapPss") for k in [p.main_pid, *kids])
    out.detail[f"{label}: swap_pss_kb"] = swapped
    if swapped > 512:
        raise Disturbed(f"{swapped} kB were swapped out")
    out.value(f"{label}: app PSS [MiB]", apps.pss_kb(p.main_pid) / 1024)
    out.value(f"{label}: long-lived children PSS [MiB]", sum(map(apps.pss_kb, kids)) / 1024)
    out.value(f"{label}: app peak RSS [MiB]", apps.peak_rss_kb(p.main_pid) / 1024)
    out.detail[label] = {"children": {str(k): names.get(k) for k in kids},
                         "children_peak_kb": sum(map(apps.peak_rss_kb, kids))}


def memory_metrics(*labels):
    return [f"{label}: {what} [MiB]" for label in labels for what in ("app PSS", "long-lived children PSS", "app peak RSS")]


@scenario("memory-small", memory_metrics("8 s after ready"))
def memory_small(b, out, r):
    with b.launch("small") as p:
        p.pump(3)
        measure_memory(p, out, "8 s after ready")


@scenario("memory-large", memory_metrics("200 revisions", "1000 revisions"))
def memory_large(b, out, r):
    with b.launch("large") as p:
        p.pump(3)
        measure_memory(p, out, "200 revisions")
    with b.launch("large", pages=4) as p:
        p.pump(3)
        measure_memory(p, out, "1000 revisions")


def go_to_big(b, p):
    """Select the revision above the big change. Return the change IDs of the big one, the one below it or None, and the one above."""
    order = graph_order(b.repo("bigdiff"), "bigdiff")
    ids = [c for c, _ in order]
    big = next(i for i, (_, subject) in enumerate(order) if BIG in subject)
    at = ids.index(look(p.screen).change)
    if big == 0:
        raise AssertionError("the big change is at the top, so j can't reach it")
    while at != big - 1:
        at += 1 if at < big - 1 else -1
        p.press("j" if at > ids.index(look(p.screen).change) else "k")
        p.wait_for(lambda s: shows(look(s), ids[at]), 60)
    p.settle(1)
    return ids[big], ids[big + 1] if big + 1 < len(ids) else None, ids[big - 1]


def open_big(b, p):
    big, _, _ = go_to_big(b, p)
    p.press("j")
    p.wait_for(lambda s: shows_big(look(s), big), 90)
    p.settle(1, 60)


@scenario("memory-bigdiff", memory_metrics("diff open", "after 300 PageDown"))
def memory_bigdiff(b, out, r):
    with b.launch("bigdiff") as p:
        open_big(b, p)
        p.pump(3)
        measure_memory(p, out, "diff open")
        before = look(p.screen).preview
        t = observe(p, script=[(i / 30, key("pagedown")) for i in range(300)], limit=60)
        if not t.ok or look(p.screen).preview == before:
            raise AssertionError("scrolling through the diff didn't move it or never settled")
        measure_memory(p, out, "after 300 PageDown")


def idle(fixture):
    @scenario(f"idle-{fixture}", ["app CPU [% core]", "reaped children CPU [% core]", "long-lived children CPU [% core]", "terminal output [bytes/min]"], lambda n: min(n, 3))
    def run(b, out, r):
        with b.launch(fixture) as p:
            p.record(10)
            kids = set(apps.children(p.main_pid))
            before, t0, sent = apps.cpu_seconds(p.main_pid), time.perf_counter(), p.bytes_out
            kid_cpu = {k: sum(apps.cpu_seconds(k)) for k in kids if os.path.exists(f"/proc/{k}")}
            chunks = []
            for _ in range(12):
                chunks += p.record(5)[1]
                kids &= set(apps.children(p.main_pid))
            after, took = apps.cpu_seconds(p.main_pid), time.perf_counter() - t0
            out.value("app CPU [% core]", (after[0] - before[0]) / took * 100)
            out.value("reaped children CPU [% core]", (after[1] - before[1]) / took * 100)
            out.value("long-lived children CPU [% core]", sum(sum(apps.cpu_seconds(k)) - kid_cpu[k] for k in kids) / took * 100)
            out.value("terminal output [bytes/min]", (p.bytes_out - sent) / took * 60)
            p.replay(chunks)

    # Counting starts goes through a shell script, so it never shares a run with the CPU timing.
    @scenario(f"idle-{fixture}-jj", ["jj processes started [per min]"], lambda n: 1)
    def count(b, out, r):
        with b.launch(fixture, shim=True) as p:
            p.record(10)
            before = jj_starts()
            p.replay(p.record(60)[1])
            out.value("jj processes started [per min]", jj_starts() - before)


for _f in ("small", "large"):
    idle(_f)


def walk(ids, at, n):
    """n steps down the graph, turning around at either end: [(key, expected index)]."""
    steps, d = [], 1
    for _ in range(n):
        if not 0 <= at + d < len(ids):
            d = -d
        at += d
        steps.append(("j" if d > 0 else "k", at))
    return steps


def latency(name, fixture, pages):
    parts = ("marker", "preview heading", "preview diff")
    @scenario(f"key-latency-{name}", [f"{part} {q} [ms]" for part in parts for q in ("median", "p95", "max")])
    def run(b, out, r):
        ids = [c for c, _ in graph_order(b.repo(fixture), fixture, 200 * (pages + 1))]
        with b.launch(fixture, pages=pages) as p:
            steps = walk(ids, ids.index(look(p.screen).change), 40)
            rng, at, script = random.Random(r), 0.5, []  # the same spacing for every app in a run
            for k, _ in steps:
                script.append((at, k))
                at += rng.uniform(0.25, 0.45)
            t = observe(p, lambda s: shows(s, ids[steps[-1][1]]), script)
            seen = {part: [] for part in parts}
            for i, (_, want) in enumerate(steps):
                # A later press may lead back to the same revision; what shows after that isn't this press's work.
                again = next((t.sent[j] for j in range(i + 1, len(steps)) if steps[j][1] == want), MISSING)
                seen["marker"].append(first(t, t.sent[i], lambda s: s.marked == ids[want][:8], again))
                seen["preview heading"].append(first(t, t.sent[i], lambda s: s.change == ids[want], again))
                seen["preview diff"].append(first(t, t.sent[i], lambda s: shows(s, ids[want]), again))
            for part in parts:
                spread(out, part, seen[part])
            out.detail.update(turned=len({k for k, _ in steps}) > 1, presses={k: [None if x == MISSING else round(x, 2) for x in v] for k, v in seen.items()})


def hold(name, pages):
    fixture = "large"

    def go(b, p):
        ids = [c for c, _ in graph_order(b.repo(fixture), fixture, 200 * (pages + 1))]
        goal = ids[ids.index(look(p.screen).change) + 150]
        p.settle(0.5)
        before = apps.tree_cpu(p.main_pid)
        t = observe(p, lambda s: shows(s, goal), [(i / 30, "j") for i in range(150)])
        after = apps.tree_cpu(p.main_pid)
        return goal, t, [a - z for a, z in zip(after, before)]

    @scenario(f"hold-j-{name}", ["marker right after last key [ms]", "preview complete after last key [ms]", "app CPU [s]", "jj and helper CPU [s]"])
    def run(b, out, r):
        with b.launch(fixture, pages=pages) as p:
            goal, t, cpu = go(b, p)
            out.value("marker right after last key [ms]", first(t, t.sent[-1], lambda s: s.marked == goal[:8]))
            out.value("preview complete after last key [ms]", first(t, t.sent[-1], lambda s: shows(s, goal)))
            for metric, x in zip(("app CPU [s]", "jj and helper CPU [s]"), cpu):
                out.value(metric, x) if t.ok else out.fail(metric, "never settled")
            out.detail["keys_took_s"] = round(t.sent[-1] - t.sent[0], 3)
            out.detail["bytes"] = sum(len(d) for _, d in t.chunks)

    @scenario(f"hold-j-{name}-jj", ["jj processes started [count]"])
    def count(b, out, r):
        with b.launch(fixture, pages=pages, shim=True) as p:
            before = jj_starts()
            _, t, _ = go(b, p)
            n = jj_starts() - before
            out.value("jj processes started [count]", n) if t.ok else out.fail("jj processes started [count]", "never settled")


latency("small", "small", 0)
latency("large-200", "large", 0)
latency("large-1000", "large", 4)
hold("large-200", 0)
hold("large-1000", 4)


def quiet_after(chunks, start, gap=0.5):
    """When output that began at or after `start` first paused for `gap` seconds; the recording ends in such a pause."""
    times = [at for at, _ in chunks if at >= start]
    if not times:
        return MISSING
    return next((a for a, z in zip(times, times[1:]) if z - a >= gap), times[-1])


@scenario("diff-open", ["marker [ms]", "first diff lines [ms]", "output quiet after key [ms]"])
def diff_open(b, out, r):
    with b.launch("bigdiff") as p:
        big, _, _ = go_to_big(b, p)
        t = observe(p, lambda s: shows_big(s, big), [(0, "j")], limit=60)
        out.value("marker [ms]", first(t, t.sent[0], lambda s: s.marked == big[:8]))
        lines = first(t, t.sent[0], lambda s: shows_big(s, big))
        out.value("first diff lines [ms]", lines)
        end = quiet_after(t.chunks, t.sent[0] + lines / 1000) if t.ok and lines != MISSING else MISSING
        out.value("output quiet after key [ms]", (end - t.sent[0]) * 1000 if end != MISSING else MISSING)


@scenario("diff-open-busy", ["marker, key 100 ms after the diff [ms]"])
def diff_open_busy(b, out, r):
    metric = "marker, key 100 ms after the diff [ms]"
    with b.launch("bigdiff") as p:
        big, below, above = go_to_big(b, p)
        p.press("j")
        shown = p.wait_for(lambda s: shows_big(look(s), big), 90)
        k, goal = ("j", below) if below else ("k", above)
        late = time.perf_counter() - shown  # what working out the screen took
        t = observe(p, lambda s: s.marked == goal[:8], [(max(0, 0.1 - late), k)], limit=60)
        out.value(metric, first(t, t.sent[0], lambda s: s.marked == goal[:8]))
        out.detail.update(key=k, sent_after_diff_ms=round((t.sent[0] - shown) * 1000, 1))


def scrolling(name, k):
    fast, single = f"100 {name} at 30/s", f"one {name}"
    @scenario(f"diff-scroll-{name}", [f"{fast}: still after last key [ms]", f"{fast}: output [KiB]"] + [f"{single} {q} [ms]" for q in ("median", "p95", "max")])
    def run(b, out, r):
        with b.launch("bigdiff") as p:
            open_big(b, p)
            p.press("tab")
            p.settle(0.5)
            before = look(p.screen).preview
            t = observe(p, script=[(i / 30, key(k)) for i in range(100)], limit=60)
            preview = look(p.screen).preview
            still = quiet_after(t.chunks, t.sent[-1]) if t.ok and preview != before else MISSING
            out.value(f"{fast}: still after last key [ms]", (still - t.sent[-1]) * 1000 if still != MISSING else MISSING)
            out.value(f"{fast}: output [KiB]", sum(len(d) for at, d in t.chunks if at >= t.sent[0]) / 1024)
            out.detail["top_line"] = [before[0], preview[0]]
            last = preview
            t = observe(p, script=[(0.3 + 0.3 * i, key(k)) for i in range(20)], limit=60)
            seen = []
            for i, at in enumerate(t.sent):
                end = t.sent[i + 1] if i + 1 < len(t.sent) else MISSING
                last = next((s.preview for when, s in reversed(t.states) if when < at), last)
                seen.append(first(t, at, lambda s: s.preview != last, end))
            spread(out, single, seen)
            out.detail["presses"] = [None if x == MISSING else round(x, 2) for x in seen]


scrolling("PageDown", "pagedown")
scrolling("line", "j")


def refresh(fixture):
    @scenario(f"refresh-{fixture}", ["new text after jj exits median [ms]", "new text after jj exits p95 [ms]", "new text after jj exits max [ms]"])
    def run(b, out, r):
        rng, seen = random.Random(r), []
        with apps.repo_copy(fixture, b.tag) as repo, b.launch(fixture, repo) as p:
            for n in range(5):
                # Checks run on a timer, so changes come at different points of its period.
                p.replay(p.record(2.5 + rng.uniform(0, 2))[1])
                text, ended = f"perf-refresh-{r}-{n}.", []

                def change():
                    jj(repo, fixture, "describe", "-m", text, "@")
                    ended.append(time.perf_counter())
                worker = threading.Thread(target=change)
                worker.start()
                chunks, hit, limit = [], None, time.perf_counter() + 45
                while hit is None and time.perf_counter() < limit:
                    new = p.record(0.25)[1]
                    hit = p.replay(new, lambda s: text in s.text())
                worker.join()
                seen.append((hit - ended[0]) * 1000 if hit and ended else MISSING)
        spread(out, "new text after jj exits", seen)
        out.detail["changes"] = [None if x == MISSING else round(x, 1) for x in seen]


for _f in ("small", "large"):
    refresh(_f)


# Running and reporting

def version(*argv):
    return subprocess.run(argv, capture_output=True, text=True).stdout.strip()


def metadata(names, runs):
    cpu = re.search(r"model name\s*: (.*)", open("/proc/cpuinfo").read())
    return {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "cols": COLS, "rows": ROWS, "apps": names, "runs": runs,
            "jj": version("jj", "--version"), "bun": version(apps.BUN, "--version"), "python": platform.python_version(),
            "source": version("git", "-C", str(apps.ROOT), "rev-parse", "--short", "HEAD"),
            "binaries": {n: [f.stat().st_size, int(f.stat().st_mtime)] for n, f in (("ts-helper", apps.HELPER), ("blood", apps.BLOOD)) if n in names},
            "cpu": cpu and cpu[1], "cores": os.cpu_count(), "kernel": platform.release()}


def sample(b, name, r):
    """Run one scenario once on one app."""
    f, metrics, _ = SCENARIOS[name]
    out, t0, before = Out(), time.time(), apps.load()
    disturbed = None
    try:
        f(b, out, r)
    except Disturbed as e:
        disturbed = str(e)
    except Exception as e:  # the sample is a failure, the other apps still get their turn
        why = f"{type(e).__name__}: {e}"
        print(f"{name} {b.app} run {r}: {why}", file=sys.stderr)
        for m in metrics:
            if m not in out.values:
                out.fails.setdefault(m, why.splitlines()[0])
        out.detail["error"] = why
    return {"scenario": name, "app": b.app, "run": r, "time": t0, "seconds": round(time.time() - t0, 2), "load_before": before,
            "load": apps.load(), "disturbed": disturbed, "values": out.values, "fails": out.fails, "detail": out.detail}


def run_all(names, runs, only, out_file, show, quiet, hours):
    """Every scenario in turn. With `quiet`, only while the machine is quiet, and until `hours` have passed."""
    data, end = {"meta": {**metadata(names, runs), "quiet": quiet}, "samples": []}, time.time() + hours * 3600
    save = lambda: out_file.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    make_shim()
    if quiet and not wait_quiet(180, 2.5, 3000, end):
        print("no quiet window", file=sys.stderr)
        save()
        return data
    with ExitStack() as stack:
        benches = [Bench(app, f"p{i}", stack) for i, app in enumerate(names)]
        for name in only:
            for r in range(SCENARIOS[name][2](runs)):
                for i in range(len(benches)):
                    b = benches[(r + i) % len(benches)]
                    b.show = show and r == 0
                    for attempt in range(4):
                        if quiet and busy(3.5, 2000) and not wait_quiet(60, 2.5, 2000, end) or time.time() > end:
                            print("out of time", file=sys.stderr)
                            save()
                            return data
                        s = sample(b, name, r)
                        if quiet and not s["disturbed"]:
                            s["disturbed"] = busy(4, 1000)
                        data["samples"].append(s)
                        save()
                        if not s["disturbed"]:
                            break
                print(f"{time.strftime('%H:%M:%S')} {name} run {r + 1}/{SCENARIOS[name][2](runs)}, load {apps.load():.1f}", file=sys.stderr, flush=True)
    data["meta"]["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save()
    return data


def number(x):
    return f"{x:.0f}" if abs(x) >= 100 else f"{x:.1f}" if abs(x) >= 10 else f"{x:.2f}".rstrip("0").rstrip(".")


def cell(samples, metric):
    """Median (min–max) of the runs that gave a value, N, and every failure."""
    if not samples:
        return "not run"
    v = [s["values"][metric] for s in samples if metric in s["values"]]
    text = [f"{number(statistics.median(v))} ({number(min(v))}–{number(max(v))}), N={len(v)}"] if v else []
    fails = [s["fails"][metric] for s in samples if metric in s["fails"]]
    silent = sum(metric not in s["values"] and metric not in s["fails"] for s in samples)
    if fails or silent:
        text.append(f"**{len(fails) + silent} of {len(samples)} FAILED**: {'; '.join(sorted(set(fails)) or ['no value'])}"[:200].replace("|", "/"))
    return " ".join(text)


def report(data):
    meta, every = data["meta"], data["samples"]
    samples = [s for s in every if not s.get("disturbed")]
    if not samples:
        return print(f"No usable samples; {len(every)} disturbed.")
    print("| Metric | " + " | ".join(meta["apps"]) + " |\n|" + "---|" * (len(meta["apps"]) + 1))
    for name in dict.fromkeys(s["scenario"] for s in samples):
        for metric in SCENARIOS[name][1]:
            what, unit = metric[:-1].rsplit(" [", 1)
            print(f"| {name}: {what}, {unit} | " + " | ".join(
                cell([s for s in samples if s["scenario"] == name and s["app"] == app], metric) for app in meta["apps"]) + " |")
    loads = [s["load"] for s in samples]
    emulator = [s["detail"]["emulator_ms"] for s in samples if "emulator_ms" in s["detail"]]
    print(f"\nMedian (min–max) over runs. {meta['cols']}x{meta['rows']}, {meta['jj']}, bun {meta['bun']}, source {meta['source']}, {meta['cpu']}, "
          f"{meta['cores']} threads. Load average {min(loads):.1f}–{max(loads):.1f}, median {statistics.median(loads):.1f}. "
          f"{meta['started']} to {meta.get('finished', 'unfinished')}.")
    if len(every) > len(samples):
        print(f"{len(every) - len(samples)} samples were disturbed by other work on the machine; they were repeated and are left out.")
    if emulator:
        print(f"Start-up times include up to {max(emulator):.1f} ms (median {statistics.median(emulator):.1f}) of terminal emulation in Python; no other time does.")


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--apps", help="comma-separated; default: every app that is built")
    a.add_argument("--runs", type=int, default=5, help="runs per scenario; start-up always gets at least 15")
    a.add_argument("--only", help="scenarios, or prefixes of them: " + ", ".join(SCENARIOS))
    a.add_argument("--out", default=str(apps.WORK / "perf.json"))
    a.add_argument("--report", metavar="FILE.json", help="print the table of a saved run")
    a.add_argument("--show", action="store_true", help="print each scenario's last screen of the first run")
    a.add_argument("--quiet", action="store_true", help="wait for a quiet machine first and between samples, and repeat disturbed samples")
    a.add_argument("--hours", type=float, default=24, help="stop after this long, keeping what there is")
    o = a.parse_args()
    if o.report:
        return report(json.load(open(o.report)))
    wanted = o.only.split(",") if o.only else [""]
    only = list(dict.fromkeys(s for w in wanted for s in SCENARIOS if s.startswith(w)))  # in the order asked for
    names = o.apps.split(",") if o.apps else apps.available()
    unknown = [w for w in wanted if not any(s.startswith(w) for s in SCENARIOS)] + [n for n in names if n not in apps.available()]
    if unknown:
        a.error(f"unknown or not built: {', '.join(unknown)}")
    report(run_all(names, o.runs, only, apps.Path(o.out), o.show, o.quiet, o.hours))


if __name__ == "__main__":
    main()