"""The apps under test, how to start each one, and process measurements.

  ts            the TypeScript app, jj through its CLI only
  ts-helper     the TypeScript app with its Rust helper (JJ_EVOLVED_HELPER_BIN)
  blood         the port (BLOOD_BIN), jj through its CLI only
  blood-helper  the port with the Rust helper
"""
import os, shutil, tempfile
from contextlib import contextmanager
from pathlib import Path
import fixtures
from vt import PtyApp

ROOT = Path(__file__).resolve().parents[2]
WORK = fixtures.ROOT
BLOOD = Path(os.environ.get("BLOOD_BIN", WORK / "bin/jj-evolved-blood"))
HELPER = Path(os.environ.get("JJ_EVOLVED_HELPER_BIN", WORK / "bin/jj-evolved-helper"))
BUN = shutil.which("bun")


def available():
    return [a for a in ("ts", "ts-helper", "blood", "blood-helper")
            if (HELPER.exists() or "helper" not in a) and (BLOOD.exists() or "blood" not in a)]


def command(app, *args):
    if app.startswith("blood"):
        return [str(BLOOD), *args]
    return [BUN, "run", str(ROOT / "src/index.ts"), *args]


def environment(app, fixture="small", extra=None):
    """The variables of one start. XDG_STATE_HOME holds the recent revsets, so callers that start apps give each its own in `extra`."""
    env = {**fixtures.env(fixture), "JJ_EVOLVED_HELPER": str(HELPER) if app.endswith("-helper") else "off", **(extra or {})}
    return env


class Started(PtyApp):
    """An app with a state directory of its own, which goes when the app is closed."""

    def __init__(self, argv, cols, rows, env, **options):
        base = WORK / "runs"
        base.mkdir(parents=True, exist_ok=True)
        self.state = tempfile.mkdtemp(prefix="state-", dir=base)
        super().__init__(argv, cols, rows, {**env, "XDG_STATE_HOME": self.state}, **options)

    def close(self):
        super().close()
        shutil.rmtree(self.state, ignore_errors=True)


def start(app, repo, fixture="small", cols=150, rows=40, env=None, colors=True, args=()):
    """Launch an app on a repository path. The working directory is /, so nothing depends on it. The recent revsets it
    reads and writes are private to this start, unless `env` says where they are."""
    kind = PtyApp if "XDG_STATE_HOME" in (env or {}) else Started
    return kind(command(app, *args, str(repo)), cols, rows, environment(app, fixture, env), cwd="/", colors=colors)


@contextmanager
def repo_copy(fixture, tag="r"):
    """A throwaway copy of a fixture. Paths differ between apps only in `tag`, which has a fixed length."""
    base = WORK / "runs"
    base.mkdir(parents=True, exist_ok=True)
    top = Path(tempfile.mkdtemp(prefix=f"{tag}-", dir=base))
    try:
        yield fixtures.copy(fixture, top / "repo")
    finally:
        shutil.rmtree(top, ignore_errors=True)


def ready(screen):
    """The graph is up: a revisions pane with at least one node, and the diff is no longer loading."""
    text = screen.text()
    return "Revisions" in text and "Loading" not in text and any(c in text for c in "@○◆×")


def children(pid):
    """Every live descendant of pid as {pid: comm}."""
    parents, names = {}, {}
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                stat = Path(f"/proc/{d}/stat").read_text()
            except OSError:
                continue
            a, b = stat.index("("), stat.rindex(")")
            names[int(d)] = stat[a + 1:b]
            parents.setdefault(int(stat[b + 2:].split()[1]), []).append(int(d))
    found, todo = {}, [pid]
    while todo:
        for c in parents.get(todo.pop(), []):
            found[c] = names[c]
            todo.append(c)
    return found


def pss_kb(pid, field="Pss"):
    """Pss leaves out swapped pages; ask for SwapPss too before trusting it."""
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if line.startswith(field + ":"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def peak_rss_kb(pid):
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    return 0


def cpu_seconds(pid):
    """(own CPU, CPU of children already waited for), in seconds. jj processes count once they have exited."""
    stat = Path(f"/proc/{pid}/stat").read_text()
    f = stat[stat.rindex(")") + 2:].split()
    tick = os.sysconf("SC_CLK_TCK")
    return (int(f[11]) + int(f[12])) / tick, (int(f[13]) + int(f[14])) / tick


def tree_cpu(pid):
    """(own CPU, CPU of every child so far, living or reaped), in seconds. Unlike cpu_seconds this counts a running helper."""
    own, reaped = cpu_seconds(pid)
    for child in children(pid):
        try:
            # In nanoseconds: a helper answers a few diffs in less than one 10 ms tick of /proc/PID/stat.
            reaped += sum(int(t.read_text().split()[0]) for t in Path(f"/proc/{child}/task").glob("*/schedstat")) / 1e9
            reaped += cpu_seconds(child)[1]
        except OSError:
            pass
    return own, reaped


def load():
    return os.getloadavg()[0]