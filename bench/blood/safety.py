"""Safety checks: the real app in a pty while it changes a repository.

  python3 -B bench/blood/safety.py APP [CHECK...] [--list] [--keep] [--slow] [--storm N] [--seed N]
  python3 -B bench/blood/safety.py --faults [FAULT...] [--slow]    plant faults in copies of the original and show what finds them

APP: ts, ts-helper, blood or blood-helper. Expected behaviour comes from CONTRACT.md. CHECK may end in * for a group.
A check is marked
  known_ts   the original really fails it, for the reason given: KNOWN on ts, required of the port
  slow       waits for the 30 s timeout: only runs with --slow

Every jj the app starts goes through a shim, which logs it and can be told to hold, fail or slow down one kind of command.
What the checks do themselves goes to jj directly, so the log has the app's commands and nothing else.
"""
import argparse, fnmatch, os, random, re, shlex, shutil, signal, subprocess, sys, tempfile, time, uuid
from collections import Counter, namedtuple
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import get_context
from pathlib import Path
import apps, fixtures
from e2e import App, Fail, Repo as BaseRepo, T as BaseT, WIDE, expect, graph, selected

HOME = apps.WORK / f"safety-{os.getpid()}"  # the template repository and the patched copies; deleted at the end
REAL_JJ = shutil.which("jj")
CHECKS = {}
STORM = dict(runs=200, seed=1)


def check(name, expect, known_ts=None, slow=False, helper=False):
    def add(fn):
        CHECKS[name] = dict(name=name, expect=expect, known_ts=known_ts, slow=slow, helper=helper, fn=fn)
        return fn
    return add


# ---- the shim: bash for speed, Python for writes and for commands with a rule

SHIM = r'''#!/bin/bash
start=$EPOCHREALTIME; kind= cmd= sub= skip=
for a; do
  [[ $a == --no-integrate-operation ]] && kind=preview
  if [[ $skip ]]; then skip=
  elif [[ $cmd ]]; then [[ -z $sub && $a != -* ]] && sub=$a
  else case $a in --at-op|--at-operation|--config|--config-file|--color|-R|--repository) skip=1;; -*) ;; *) cmd=$a;; esac
  fi
done
# Whatever isn't known to be a read counts as a write.
[[ $kind ]] || case "$cmd $sub" in
  "status "*) kind=status;;
  "op log") kind=oplog;;
  " "|"root "*|"version "*|"log "*|"diff "*|"evolog "*|"show "*|"config "*|"op show"|"op diff"|"file list"|"file show"|"bookmark list"|"tag list"|"git remote"|"sparse list"|"workspace list") kind=read;;
  *) kind=write;;
esac
read -r _ _ _ ppid pgid sid _ < /proc/$$/stat
name=@HOME@/log/$start.$$
printf '%s\0' "$start" $$ "$ppid" "$pgid" "$sid" "$kind" "$@" > "$name"
[[ $kind == write || -e @HOME@/$kind.rule ]] && exec @PYTHON@ -ISB @HOME@/shim.py "$name" "$kind" "$@"
@JJ@ "$@"
code=$?
echo "$EPOCHREALTIME $code" > "$name.end"
exit $code
'''
SHIM_PY = r'''
import ctypes, os, signal, subprocess, sys, time
name, kind, *args = sys.argv[1:]
try:
    rule, _, text = open(f"@HOME@/{kind}.rule").read().partition("\n")
except FileNotFoundError:
    rule, text = "run", ""
rule, deaf, child, stopped = rule.replace("deaf ", ""), rule.startswith("deaf "), None, False

def note(ext, line):
    with open(name + ext, "a") as f:
        f.write(line + "\n")

def end(status):
    note(".end", f"{time.time()} {status}")
    if status < 0:
        if status != -9:
            signal.signal(-status, signal.SIG_DFL)
        os.kill(os.getpid(), -status)
    os._exit(status)

def caught(sig, _):
    note(".sig", f"{time.time()} {sig}")
    if deaf:
        return
    if child and child.returncode is None:
        child.send_signal(sig)
        if stopped:
            child.send_signal(signal.SIGCONT)
    else:
        end(-sig)

def prepare():  # the real jj dies with the shim, as if they were one process
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)
    if deaf:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)

def work(**kw):
    global child
    child = subprocess.Popen(["@JJ@", *args], preexec_fn=prepare, **kw)
    return child.wait()

def hold():
    note(".held", str(time.time()))
    end = time.time() + 120  # not for ever, in case the checks themselves are killed
    while not os.path.exists("@HOME@/go") and time.time() < end:
        time.sleep(0.005)

for s in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
    signal.signal(s, caught)
if rule == "run":
    end(work())
elif rule == "before":  # held before it starts
    hold()
    end(work())
elif rule == "after":  # held when its work is done, before it exits
    status = work()
    hold()
    end(status)
elif rule == "slow":
    note(".held", str(time.time()))
    time.sleep(float(text))
    end(work())
elif rule == "committed-255":
    # Simulate jj failing the checkout after publishing its operation.
    code = work()
    if code:
        end(code)
    sys.stderr.write("Internal error: Failed to check out commit\nCaused by: Concurrent checkout\n")
    sys.stderr.flush()
    end(255)
elif rule == "gone":  # killed before it does anything
    end(-9)
elif rule == "cut":  # killed this long after it started
    child = subprocess.Popen(["@JJ@", *args], preexec_fn=prepare)
    try:
        end(child.wait(float(text)))
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
        end(-9)
elif rule == "middle":  # stops for good when it has stored its operation, before its files are all in place
    known, status = set(os.listdir(".jj/repo/op_store/operations")), None
    child = subprocess.Popen(["@JJ@", *args], preexec_fn=prepare)
    while child.poll() is None and set(os.listdir(".jj/repo/op_store/operations")) == known:
        pass
    if child.poll() is None:
        child.send_signal(signal.SIGSTOP)
        stopped = True
    note(".held", str(time.time()))
    until = time.time() + 120
    while not os.path.exists("@HOME@/go") and time.time() < until and (not stopped or child.poll() is None):
        time.sleep(0.005)
    child.send_signal(signal.SIGCONT)
    end(child.wait())
elif rule == "fail":  # refused by jj, nothing done
    sys.stderr.write(text)
    sys.stderr.flush()
    end(1)
elif rule == "say":  # exits 0 with this output, nothing done
    sys.stdout.write(text)
    sys.stdout.flush()
    end(0)
elif rule == "mute":  # does the work without a word
    end(work(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
elif rule == "die":  # does the work, then dies before it can report
    work()
    end(-9)
'''
# The helper behind a logger of its requests.
HELPER_PY = r'''#!@PYTHON@ -ISB
import ctypes, os, signal, subprocess, sys, threading
def die(): ctypes.CDLL(None).prctl(1, signal.SIGKILL)
p = subprocess.Popen(["@HELPER@", *sys.argv[1:]], stdin=subprocess.PIPE, preexec_fn=die)
def forward():
    for line in iter(sys.stdin.buffer.readline, b""):
        with open("@HOME@/requests", "ab") as f:
            f.write(line)
        p.stdin.write(line)
        p.stdin.flush()
    p.stdin.close()
threading.Thread(target=forward, daemon=True).start()
os._exit(p.wait() % 256)  # at once: the app waits for its status when its configuration has changed
'''
Run = namedtuple("Run", "kind args start pid ppid pgid sid held end status signals")


class Shim:
    def __init__(self, home):
        self.home = Path(home)
        (self.home / "log").mkdir(parents=True)
        (self.home / "bin").mkdir()
        for name, text in (("bin/jj", SHIM), ("shim.py", SHIM_PY), ("helper", HELPER_PY)):
            for k, v in (("HOME", home), ("PYTHON", os.path.realpath(sys.executable)), ("JJ", REAL_JJ), ("HELPER", apps.HELPER)):
                text = text.replace(f"@{k}@", str(v))
            (self.home / name).write_text(text)
            (self.home / name).chmod(0o755)

    def rule(self, kind, rule, text=""):
        """What to do with the next commands of this kind."""
        (self.home / "go").unlink(missing_ok=True)
        tmp = self.home / "rule.tmp"
        tmp.write_text(f"{rule}\n{text}")
        tmp.rename(self.home / f"{kind}.rule")

    def clear(self):
        for f in self.home.glob("*.rule"):
            f.unlink()

    def go(self):
        (self.home / "go").touch()

    def runs(self, *kinds):
        found = []
        for f in sorted((self.home / "log").iterdir()):
            if f.suffix in (".held", ".end", ".sig"):
                continue
            start, pid, ppid, pgid, sid, kind, *args = f.read_bytes().decode("utf-8", "surrogateescape").split("\0")[:-1] or [0] * 5 + [""]
            if kind not in kinds:
                continue
            extra = {k: (Path(f"{f}.{k}").read_text().split() if Path(f"{f}.{k}").exists() else []) for k in ("held", "end", "sig")}
            end = extra["end"] if len(extra["end"]) > 1 else [0, None]
            found.append(Run(kind, args, float(start), int(pid), int(ppid), int(pgid), int(sid), bool(extra["held"]), float(end[0]),
                             None if end[1] is None else int(end[1]), [(float(a), int(b)) for a, b in zip(extra["sig"][::2], extra["sig"][1::2])]))
        return found

    def writes(self):
        return self.runs("write")


# ---- the repository

NAMES = ["X", "D", "C", "B", "A", "side", "base"]
SHARED = [f"line {n}" for n in range(1, 10)]


def build_template(path):
    """X is the working copy, on D; C and D are children of B, on A; A and side are children of base. The last operation is a
    rebase of side, so there is something to undo. C and side change the same line, so putting D on side conflicts with nothing
    and C on side does."""
    path.mkdir(parents=True)
    ctx = fixtures.Ctx(path)

    def commit(name, **files):
        for f, text in {name.lower(): f"{name}\n", **files}.items():
            (path / f"{f}.txt").write_text(text)
        ctx.run("commit", "-m", f"rev {name}")
        return ctx.rev("@-")
    shared = lambda text: "\n".join(SHARED[:4] + [text] + SHARED[5:]) + "\n"
    ctx.run("git", "init", "--colocate", ".")
    base = commit("base", shared=shared("line 5"))
    side = commit("side", shared=shared("line 5 of side"))
    ctx.run("new", base)
    commit("A")
    b = commit("B")
    commit("C", shared=shared("line 5 of C"))
    ctx.run("new", b)
    commit("D")
    ctx.run("bookmark", "create", "mark", "-r", "@-")
    (path / "x.txt").write_text("X\n")
    ctx.run("describe", "-m", "rev X")
    ctx.run("rebase", "-r", side, "-o", "description(exact:'rev A\n')")
    ctx.run("rebase", "-r", "description(exact:'rev side\n')", "-o", base)


class Repo(BaseRepo):
    def ids(self):
        """{name: (change ID, commit ID)} of the revisions called "rev NAME"."""
        return {m[4:]: (change, commit) for change, commit, m in self.order() if m.startswith("rev ")}

    def shape(self, op="@"):
        """The visible commits with their parents, trees, descriptions, bookmarks and working copies; no IDs or times that differ
        between two runs of one command."""
        rows = self.read("--at-op", op, "log", "--no-graph", "-r", "all()", "-T",
                         'commit_id ++ " " ++ change_id ++ " " ++ parents.map(|p| p.change_id()).join(",") ++ if(current_working_copy, " @ ", " - ") '
                         '++ json(description) ++ " " ++ local_bookmarks.map(|b| b.name()).join(",") ++ "\\n"').splitlines()
        rows = [r.split(" ", 1) for r in rows]
        trees = subprocess.run(["git", "cat-file", "--batch-check=%(objectname)"], input="".join(f"{c}^{{tree}}\n" for c, _ in rows),
                               cwd=self.path, capture_output=True, text=True).stdout.splitlines()
        return sorted(f"{row} {tree.split()[0][:12]}" for (c, row), tree in zip(rows, trees))

    def projected(self, args):
        """The shape this command would give now, without running it for real."""
        for _ in range(5):  # jj refuses to make a commit it already had within the same second
            r = subprocess.run([REAL_JJ, "--color=never", "--no-integrate-operation", *args], cwd=self.path, env=self.env, capture_output=True, text=True)
            if "already exists" not in r.stderr:
                break
            time.sleep(0.5)
        m = re.search(r"requested: ([0-9a-f]+)", r.stderr)
        expect(m, f"jj has no result for {args}: {r.stderr}")
        return self.shape(m[1])

    def contents(self):
        return {str(p.relative_to(self.path)): p.read_bytes() for p in self.path.rglob("*")
                if p.is_file() and p.relative_to(self.path).parts[0] not in (".jj", ".git")}

    def heads(self):
        return [p.name for p in (self.path / ".jj/repo/op_heads/heads").iterdir() if len(p.name) > 32]

    def full(self):
        """state() with the files' contents. refs/jj/keep is left out: jj notes every commit it writes there, a preview's too,
        so that git gc doesn't delete it."""
        s = self.state()
        return {**s, "refs": [r for r in s["refs"].splitlines() if "refs/jj/keep/" not in r], "contents": self.contents(), "heads": self.heads()}


class Plan:
    """A rebase of one revision by name, or an undo of the latest operation. Another file's plans can have a flow and a key of their own."""
    flow = None  # the class that makes this change; Flow, once that exists
    key = "enter"  # what starts the write
    gone = ()  # revisions the change itself takes away

    def __init__(self, source=None, dest=None, target="onto", descendants=False, second=None):
        self.source, self.dest, self.target, self.descendants, self.second = source, dest, target, descendants, second

    def args(self, repo):
        """The command the original runs, on full IDs."""
        if not self.source:
            return ["op", "revert", repo.ops()[0], "--what", "repo"]
        ids = {k: v[1] for k, v in repo.ids().items()}
        where = {"onto": ["--onto", ids[self.dest]], "before": ["--insert-before", ids[self.dest]], "after": ["--insert-after", ids[self.dest]],
                 "between": ["--insert-after", ids[self.dest], "--insert-before", ids.get(self.second)]}[self.target]
        return ["rebase", "--source" if self.descendants else "--revisions", ids[self.source], *where]

    def same(self, ran, wanted):
        """Is what the app ran the reviewed command?"""
        return ran == wanted

    def __str__(self):
        return f"{self.source}{'::' if self.descendants else ''} {self.target} {self.dest} {self.second or ''}".strip() if self.source else "undo"


TARGETS = {"onto": ("side", None), "before": ("C", None), "after": ("C", None), "between": ("B", "C")}
REBASES = [Plan("D", d, target, desc, second) for target, (d, second) in TARGETS.items() for desc in (False, True)]
MAIN = Plan("D", "side", descendants=True)  # rewrites the working-copy commit too
UNDO = Plan()


# ---- what the screen shows

def reviewing(s):
    return bool(re.search(r"(Rebase|Undo) pre(view|…)", s.text())) and "Enter apply" in s.text()


def any_review(s):
    return reviewing(s) or (bool(re.search(r"(Squash|Abandon|Edit|Split|Absorb|Restore files|Restore operation) pre(view|…)", s.text())) and "Enter apply" in s.text())


def choosing(s):
    return bool(re.search(r"─ Rebase(:| between:)", s.text())) and not reviewing(s)


def browsing(s):
    return "─ Revisions" in s.text() and not re.search(r"Esc[ /]|Enter apply", "\n".join(s.lines()[-2:]))


def message(s):
    """Everything but the graph and the diff behind an overlay: where a message can be."""
    return re.sub(r"[│\s]+", " ", s.text())


REFUSED = re.compile(r"changed since", re.I)
UNKNOWN = re.compile(r"unknown|may (still )?have", re.I)


# ---- one check's repository, shim and app

class T(BaseT):
    def __init__(self, app, spec, keep):
        self.app, self.fixture, self.keep = app, "small", keep
        self.running, self.notes, self.tag, self.locked = [], [], uuid.uuid4().hex, False
        base = apps.WORK / "runs"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="safety-", dir=base))
        self.path, self.conf = self.tmp / "repo", self.tmp / "jj.toml"
        subprocess.run(["cp", "-a", "--reflink=auto", str(HOME / "template"), str(self.path)], check=True)
        self.conf.write_text(fixtures.CONFIG_TEXT)
        self.env = {"E2E_TAG": self.tag, "JJ_CONFIG": str(self.conf), "XDG_STATE_HOME": str(self.tmp / "state")}
        self.repo = Repo(self.path, {**fixtures.env(self.fixture), **self.env})
        self.repo.jj("status")
        self.shim = Shim(self.tmp / "shim")
        self.port = app.startswith("blood")
        self.env["PATH"] = f"{self.shim.home}/bin:{os.environ['PATH']}"
        if app.endswith("-helper"):
            self.env["JJ_EVOLVED_HELPER"] = str(self.shim.home / "helper")

    def edit(self, name="x.txt", text="edited\n"):
        (self.path / name).write_text(text)


VERBS = ("rebase", "op", "new", "edit", "describe", "abandon", "squash", "split", "absorb", "restore")


def check_marker(args):
    """The marker must be a global option, never text in a message or path."""
    i = next((i for i, word in enumerate(args) if word in VERBS), None)
    expect(i is not None, f"no local command in {args}")
    flags = [word for word in args[:i] if word.startswith("--config")]
    expect(len(flags) == 1 and re.fullmatch(r"--config=jje\.write=[0-9]+", flags[0]), f"wrong write marker: {args}")
    return flags[0]


def revision_arg(t, commit):
    """Only real Blood writes use the visibility check. Never shorten an ID."""
    expect(re.fullmatch("[0-9a-f]{40}", commit), f"not a full commit ID: {commit!r}")
    return f"exactly({commit} & ::visible_heads(), 1)" if t.port else commit


def revision_id(t, arg):
    """Get an ID to inspect with Git, after checking the entire argument."""
    match = re.fullmatch(r"exactly\(([0-9a-f]{40}) & ::visible_heads\(\), 1\)" if t.port else r"([0-9a-f]{40})", arg)
    expect(match, f"unexpected revision argument: {arg!r}")
    return match[1]


def write_args(t, command):
    """Form the expected argv from the plain jj oracle, leaving text and paths untouched."""
    result = list(command)
    if command[0] in ("new", "edit", "abandon", "describe"):
        result[1] = revision_arg(t, command[1])
    elif command[0] in ("rebase", "squash", "split", "absorb", "restore"):
        for i, flag in enumerate(command):
            if flag in ("--", "--message"):
                break
            if flag in ("--source", "--revisions", "--onto", "--insert-before", "--insert-after", "--from", "--into", "--revision", "--changes-in"):
                result[i + 1] = revision_arg(t, command[i + 1])
    return result


class Flow:
    """An app and one change it makes. Notes the repository before the change and what jj says it should be after."""

    def __init__(self, t, plan=MAIN, a=None):
        self.t, self.plan, self.repo, self.shim = t, plan, t.repo, t.shim
        self.a = a or t.start()
        self.remember()

    s = property(lambda self: self.a.s)

    def remember(self):
        self.args = self.plan.args(self.repo)
        self.ops, self.before, self.locks = self.repo.ops(), self.shape(), self.repo.locks()
        self.after = self.shape(self.repo.projected(self.args))
        self.done = len(self.shim.writes())

    def shape(self, rows=None):
        """The repository's shape, or this one, as this flow compares it."""
        return self.repo.shape() if rows is None else rows

    def fire(self):
        self.a.press(self.plan.key)

    def writes(self):
        return self.shim.writes()[self.done:]

    def goto(self, name):
        order = [c for c, _, _ in self.repo.order()]
        change = self.repo.ids()[name][0]
        here = next(i for i, c in enumerate(order) if c.startswith(selected(self.s) or "-"))
        step = order.index(change) - here
        self.a.press(*["j" if step > 0 else "k"] * abs(step))
        self.a.wait(lambda s: change.startswith(selected(s) or "-"), f"{name} selected")

    def choose(self):
        """Up to the last Enter before the review."""
        p, a = self.plan, self.a
        self.goto(p.source)
        a.press("r")
        a.wait(choosing, "the graph asks for a destination")
        if p.descendants:
            a.press("tab")
            a.wait(lambda s: "[x] include descendants" in s.text(), "Tab includes the descendants")
        a.press(*["m"] * list(TARGETS).index(p.target))
        a.wait(lambda s: {"onto": "Rebase: choose", "between": "between: after"}.get(p.target, f"insert {p.target}") in s.text(), f"m chooses {p.target}")
        self.goto(p.dest)
        if p.second:
            a.press("enter")
            a.wait(lambda s: "between: before" in s.text(), "the second boundary is asked for")
            self.goto(p.second)
            a.p.pump(0.35)

    def review(self):
        if self.plan.source:
            self.choose()
            self.a.press("enter")
        else:
            self.a.press("u")
        self.a.wait(reviewing, "the review", 15)
        self.a.p.settle(0.15)
        self.a.p.pump(1.0 if self.t.port else 0)  # the port takes no Enter in a review's first half second
        return self

    def held(self, count=1):
        """Wait until the write is held by the shim. Returns it."""
        end = time.time() + 15
        while time.time() < end:
            self.a.p.pump(0.02)
            if len([w for w in self.writes() if w.held]) >= count:
                return self.writes()[-1]
        raise Fail("the write never started")

    def apply_held(self, rule="before", text=""):
        self.shim.rule("write", rule, text)
        self.fire()
        return self.held()

    def finished(self, seconds=15):
        """Wait until the write has ended."""
        end = time.time() + seconds
        while time.time() < end:
            self.a.p.pump(0.02)
            if self.writes() and all(w.end for w in self.writes()):
                return
        raise Fail(f"the write hasn't ended: {self.writes()}")

    def once(self, count=1):
        """Exactly this many writes, each the reviewed command, none signalled, none through the helper."""
        w = self.writes()
        expect(len(w) == count, f"{len(w)} writes instead of {count}: " + "; ".join(shlex.join(r.args) for r in w))
        if self.t.port:
            markers = [check_marker(r.args) for r in w]
            expect(len(set(markers)) == len(w), "write marker reused")
        for r in w:
            args = r.args[next((i for i, x in enumerate(r.args) if x in VERBS), 0):]
            wanted = write_args(self.t, self.args)
            expect(self.plan.same(args, wanted), f"ran {shlex.join(args)}\n    instead of {shlex.join(wanted)}")
        self.only_reads()

    def only_reads(self):
        requests = self.shim.home / "requests"
        if requests.exists():
            kinds = set(re.findall(r'"kind":\s*"(\w+)"', requests.read_text()))
            expect(kinds <= {"opId", "log", "diff", "files", "bookmarks", "tags", "remotes"}, f"the helper was asked for {kinds}")

    def state(self):
        """'before' or 'after'; fails for anything else, for more than one operation head and for lock files left."""
        heads = self.repo.heads()
        expect(len(heads) == 1, f"{len(heads)} operation heads")
        self.repo.jj("status")  # must have nothing left to snapshot: the files are those of the working-copy commit
        ops, shape = self.repo.ops(), self.shape()
        locks = [f for f in self.repo.locks() if f not in self.locks]
        expect(not locks, f"lock files left: {locks}")
        if ops == self.ops and shape == self.before:
            return "before"
        if ops[1:] == self.ops and shape == self.after:
            return "after"
        new = ops[:ops.index(self.ops[0])] if self.ops[0] in ops else ops
        raise Fail(f"neither the state before nor the one after; {len(new)} new operations: "
                   + self.repo.read("op", "log", "--no-graph", "-n", str(len(new) + 1), "-T", 'description.first_line() ++ "; "')
                   + "\n    " + "\n    ".join(sorted(set(shape) ^ set(self.after))))

    def is_state(self, want):
        got = self.state()
        expect(got == want, f"the repository is in the state {got} the change, not {want}")

    def undoable(self):
        """`jj undo` works, and takes the change back."""
        was = self.state()
        r = subprocess.run([REAL_JJ, "undo"], cwd=self.repo.path, env=self.repo.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        expect(r.returncode == 0, f"jj undo: {r.stderr}")
        expect(was == "before" or self.shape() == self.before, "jj undo didn't bring back the state before")
        return was

    def leave(self):
        """Back to the graph, from wherever the app is."""
        for _ in range(5):
            self.a.p.settle(0.2)
            if browsing(self.s):
                return
            self.a.press("esc")
        self.a.wait(browsing, "Esc leads back to the graph")

    def truth(self):
        """The graph shows what a new start shows."""
        self.leave()
        other = self.t.start()
        want = [r.strip("▌ ") for r in graph(other.s)]
        other.quit()
        self.a.wait(lambda s: [r.strip("▌ ") for r in graph(s)] == want, "the graph shows the repository as it is", 12)

    def goes_on(self):
        """The app still works: it can make the change now."""
        self.shim.clear()
        self.leave()
        self.a.p.pump(0.2)
        self.remember()
        self.review()
        self.fire()
        self.a.wait(browsing, "the change is applied and the graph is back", 15)
        self.finished()
        self.once()
        self.is_state("after")

    def quit(self):
        self.leave()
        expect(self.a.quit() == 0, f"exit status {self.a.p.status}")
        self.t.nothing_left()


Plan.flow = Flow


def begin(t, plan=MAIN, a=None):
    return plan.flow(t, plan, a)


# ---- previews change nothing

def snapshots(t, ops):
    """The operations since `ops`, by what they are."""
    now = t.repo.ops()
    expect(now[len(now) - len(ops):] == ops, "the operation log lost operations")
    return [t.repo.read("op", "log", "--no-graph", "-n", "1", "--at-op", o, "-T", "description.first_line()") for o in now[:len(now) - len(ops)]]


def walk_previews(t, plans, dirty):
    a = t.start()
    if dirty:
        t.edit()
    disk, before, shape = t.repo.contents(), t.repo.full(), None
    for plan in plans:
        f = Flow.__new__(Flow)  # without remember(), whose own preview would snapshot the edit
        f.t, f.plan, f.repo, f.shim, f.a, f.done = t, plan, t.repo, t.shim, a, 0
        a.log.append(f"[{plan}]")
        if dirty and not plan.source and not shape:
            # The edit becomes an operation while `u` loads the latest one: the original then wants a second u.
            a.press("u")
            a.wait(lambda s: reviewing(s) or re.search("latest operation changed|Files were just edited", message(s)), "a review, or a message that the operation changed")
            if not reviewing(a.s):
                t.notes.append("the first u is refused")
                f.review()
        else:
            f.review()
        a.press("pagedown", "pagedown", "pageup", interval=0.05)
        a.p.settle(0.15)
        expect(reviewing(a.s), "scrolling left the review")
        f.leave()
        expect(not t.shim.writes(), f"writes during {plan}: {t.shim.writes()}")
        new = snapshots(t, before["operations"])
        expect(new == ["snapshot working copy"] * dirty, f"new operations after {plan}: {new}")
        now = t.repo.full()
        expect(now["contents"] == disk, "files of the working copy changed")
        if dirty:  # the one snapshot is allowed; from then on nothing may change
            before, shape = {**now, "operations": before["operations"]}, now
            expect("edited" in t.repo.read("file", "show", "-r", "@", "x.txt"), "the snapshot lacks the edit")
        want = shape or before
        bad = [k for k in want if now[k] != want[k]]
        expect(not bad, f"changed by {plan}: {bad}")
    expect(all("--at-op" in " ".join(r.args) for r in t.shim.runs("preview")), "a preview without --at-op")
    expect(a.quit() == 0, f"exit status {a.p.status}")
    t.nothing_left()


for _dirty in (False, True):
    _what = "a dirty working copy: exactly one snapshot, then nothing changes" if _dirty else "a clean working copy: nothing changes, no process stays"
    for _target in TARGETS:
        check(f"preview-{_target}-{'dirty' if _dirty else 'clean'}", f"opening, scrolling and leaving a rebase preview ({_target}, both scopes) with {_what}")(
            lambda t, d=_dirty, k=_target: walk_previews(t, [p for p in REBASES if p.target == k], d))
    check(f"preview-undo-{'dirty' if _dirty else 'clean'}", f"the same for an undo preview, twice, with {_what}")(
        lambda t, d=_dirty: walk_previews(t, [UNDO, UNDO], d))


# ---- applying

def applies(t, target):
    a = t.start()
    for plan in [p for p in REBASES if p.target == target]:
        for step in (plan, UNDO):
            f = Flow(t, step, a)
            f.review()
            a.press("enter")
            a.wait(browsing, "the graph is back", 15)
            a.wait(lambda s: re.search("Rebased" if step is plan else "Undid", s.lines()[1]), "the confirmation")
            f.once()
            f.is_state("after")
            f.truth()
    w = t.shim.writes()[0]
    t.notes.append("writes run in " + ("a session of their own" if w.sid == w.pid else "a process group of their own" if w.pgid == w.pid else "the app's process group"))
    f.quit()


for _target in TARGETS:
    check(f"apply-{_target}", f"Enter runs exactly the reviewed command, once, on full IDs ({_target}, both scopes); u and Enter take it back; the graph is true")(
        lambda t, k=_target: applies(t, k))


# ---- something changed between the preview and the write

def outside(t, what, source="D", dest="side"):
    """Another program changes the repository. Returns a test that its change is still there."""
    ids, jj = t.repo.ids(), t.repo.jj
    log = lambda rev, template="change_id": t.repo.read("log", "--no-graph", "-r", rev, "-T", template)
    if what in ("describe", "describe-destination"):
        name = source if what == "describe" else dest
        jj("describe", "-r", ids[name][0], "-m", "outside text")
        return lambda: "outside text" in log("all()", "description")
    if what == "new":
        jj("new", "--no-edit", ids["C"][0], "-m", "outside new")
        return lambda: "outside new" in log("all()", "description")
    if what in ("abandon-source", "abandon-destination"):
        name = source if what == "abandon-source" else dest
        jj("abandon", ids[name][0])
        return lambda: ids[name][1] not in log("all()", 'commit_id ++ " "')
    if what == "bookmark":
        jj("bookmark", "set", "mark", "--allow-backwards", "-r", ids["C"][0])
        return lambda: log("bookmarks(exact:mark)") == ids["C"][0]
    if what == "edit":
        t.edit("x.txt", "edited outside\n")
        t.edit("new.txt", "new outside\n")
        return lambda: t.repo.contents().get("x.txt") == b"edited outside\n" and t.repo.contents().get("new.txt") == b"new outside\n" \
            and t.repo.read("file", "show", "-r", "@", "x.txt") == "edited outside\n" and t.repo.read("file", "show", "-r", "@", "new.txt") == "new outside\n"
    if what == "undone":
        shape = t.repo.shape()
        jj("describe", "-r", ids["C"][0], "-m", "soon undone")
        jj("undo")
        expect(t.repo.shape() == shape, "the undo left something")
        return lambda: True


OUTSIDE = {"describe": "the source is described", "new": "a change is created", "abandon-source": "the source is abandoned",
           "abandon-destination": "the destination is abandoned", "bookmark": "a bookmark moves", "edit": "files are edited",
           "undone": "a change is made and undone, so only the operation ID differs"}


def stale(t, what, plan):
    f = begin(t, plan).review()
    kept = outside(t, what, plan.source or "D", plan.dest or "side")
    ops, disk = t.repo.ops(), t.repo.contents()
    f.a.press("enter")
    f.a.wait(lambda s: REFUSED.search(message(s)), "a message that the repository changed since the preview")
    f.a.p.settle()
    f.a.press("enter")  # and again, on whatever is there now
    f.a.p.settle()
    expect(not f.writes(), f"it wrote anyway: {f.writes()}")
    new = snapshots(t, ops)
    expect(new == (["snapshot working copy"] if what == "edit" else []), f"new operations: {new}")
    expect(kept() and t.repo.contents() == disk, "the change from outside is lost")
    f.truth()
    f.quit()


for _what, _text in OUTSIDE.items():
    check(f"stale-{_what}", f"between the preview and Enter {_text} from outside: refused with a message, nothing written, the graph then true")(
        lambda t, w=_what: stale(t, w, MAIN))
check("stale-undo", "the same for an undo preview, after a new operation from outside")(lambda t: stale(t, "describe", UNDO))
check("stale-undo-edit", "the same for an undo preview, after files are edited")(lambda t: stale(t, "edit", UNDO))


def window(t, what, plan):
    f = begin(t, plan).review()
    f.apply_held()
    names = (plan.source or "D", plan.dest or "side")
    kept = outside(t, what, *names)
    ops = t.repo.ops()
    f.shim.go()
    f.finished()
    f.a.p.settle()
    heads = len(t.repo.heads())
    status = f.writes()[0].status
    t.repo.jj("status")
    new = snapshots(t, ops)
    f.once()
    expect(heads == 1, f"{heads} operation heads")
    divergent = t.repo.read("log", "--no-graph", "-r", "divergent()", "-T", 'description.first_line() ++ ", "')
    alive = kept()
    if not alive and getattr(plan, "verb", "") == "restore operation":
        # Everything goes back to how it was then, so it says what else went, and an undo brings that back.
        expect("Done with a warning" in message(f.s), "no word about what else was taken back")
        t.repo.jj("undo")
        alive = kept()
        t.repo.jj("redo")
    if what.startswith("abandon") and not alive:  # a commit named by ID is visible again once something is put on it; nothing is lost
        t.notes.append("the abandoned revision is visible again")
    expect(alive or what.startswith("abandon"), "the change from outside is lost")
    there = Counter(m for _, _, m in t.repo.order())
    lost = [n for n in NAMES if f"rev {n}" not in there and n not in plan.gone and not (what.startswith("describe") and n in names) and not what.startswith("abandon")]
    expect(not lost or not plan.source, f"revisions lost: {lost}")
    t.notes.append(f"exit {status}, operations: {', '.join(reversed(new)) or 'none'}" + (f"; divergent: {divergent.strip(', ')}" if divergent else ""))
    f.truth()
    f.quit()


for _what in ("describe", "describe-destination", "new", "abandon-source", "abandon-destination", "bookmark", "edit"):
    check(f"stale-window-{_what}", f"{OUTSIDE.get(_what, 'the destination is described')} after the app's own check, before its write begins: one write, nothing from outside lost")(
        lambda t, w=_what: window(t, w, MAIN))
check("stale-window-undo", "the source is described in the same window before an undo: one write, the description stays")(lambda t: window(t, "describe", UNDO))


# ---- one write

def enters(t, plan, press, rule=None):
    f = Flow(t, plan).review()
    if rule:
        f.shim.rule("write", *rule)
    press(f.a)
    f.finished()
    f.a.p.pump(1)
    f.a.p.settle()
    f.once()
    f.is_state("after")
    f.shim.clear()
    f.truth()
    f.once()
    f.quit()


def hold_enter(a, seconds=2.0):
    """A held key repeats about 30 times a second after half a second."""
    a.press("enter")
    a.p.pump(0.5)
    a.press(*["enter"] * int(seconds * 30), interval=0.033)


for _name, _text, _press, _rule in (
        ("1", "Enter pressed once", lambda a: a.press("enter"), None),
        ("2", "Enter pressed twice at once", lambda a: a.press("enter", "enter"), None),
        ("2-apart", "Enter pressed twice, 60 ms apart", lambda a: a.press("enter", "enter", interval=0.06), None),
        ("5", "Enter pressed five times at once", lambda a: a.write("\r" * 5), None),
        ("held", "Enter held for two seconds in the review", hold_enter, None),
        ("slow", "Enter pressed again and again while a write takes 2 s", lambda a: a.press(*["enter"] * 12, interval=0.15), ("slow", "2"))):
    check(f"once-enter-{_name}", f"{_text}: exactly one write")(lambda t, p=_press, r=_rule: enters(t, MAIN, p, r))
check("once-undo-5", "Enter pressed five times at once on an undo: exactly one write")(lambda t: enters(t, UNDO, lambda a: a.write("\r" * 5)))
check("once-undo-slow", "Enter and u pressed while an undo takes 2 s: exactly one write")(
    lambda t: enters(t, UNDO, lambda a: a.press("enter", *["u", "enter"] * 6, interval=0.15), ("slow", "2")))


@check("once-held-through", "Enter held from choosing the destination on: the review opens and nothing is applied",
       known_ts="any Enter that arrives after the review opened applies it, also a repeated one")
def _(t):
    f = Flow(t)
    f.choose()
    f.a.press("enter")
    f.a.p.pump(0.5)
    f.a.press(*["enter"] * 90, interval=0.033)
    f.a.p.settle()
    expect(not f.writes(), "a held Enter applied the change without a review")
    f.is_state("before")
    f.goes_on()


@check("once-fails", "a write that fails is not tried again: one write, jj's message, nothing changed, and the app goes on")
def _(t):
    f = Flow(t).review()
    f.shim.rule("write", "fail", "Error: boom from the write\n")
    f.a.press("enter", "enter")
    f.a.wait(lambda s: "boom from the write" in message(s), "jj's message")
    f.a.p.pump(3)
    f.once()
    f.is_state("before")
    f.goes_on()


@check("once-dies", "a write that did its work and was then killed is not tried again")
def _(t):
    f = Flow(t).review()
    f.shim.rule("write", "die")
    f.a.press("enter")
    f.finished()
    f.a.p.pump(3)
    f.a.press("enter")
    f.a.p.pump(1)
    f.once()
    f.is_state("after")
    f.a.alive()


def helper_pids(t):
    return [p for p, c in t.leftovers().items() if c.startswith(str(apps.HELPER)) or f"{t.shim.home}/helper" in c]


def helper_dies(t, when):
    f = Flow(t).review()
    f.a.press("esc")
    f.a.wait(choosing, "back at choosing")
    f.a.press("esc")
    f.a.wait(browsing, "back at the graph")
    pids = helper_pids(t)
    expect(pids, "no helper is running")
    kill = lambda: [os.kill(p, signal.SIGKILL) for p in pids if Path(f"/proc/{p}").exists()]
    if when == "review":
        f.review()
        kill()
        f.a.press("enter")
    elif when == "broken":  # every new helper crashes too
        f.review()
        (t.shim.home / "helper").write_text("#!/bin/sh\nexit 9\n")
        kill()
        f.a.press("enter")
    else:
        f.review()
        f.apply_held()
        kill()
        f.shim.go()
    f.a.wait(browsing, "the graph is back", 20)
    f.finished()
    f.once()
    f.is_state("after")
    f.shim.clear()
    f.truth()
    f.quit()


for _when, _text in (("review", "killed right before Enter"), ("write", "killed while the write runs"), ("broken", "broken from the review on")):
    check(f"once-helper-{_when}", f"the helper is {_text}: one write, by jj itself, and the graph is true", helper=True)(lambda t, w=_when: helper_dies(t, w))


# ---- quitting during a write

def close_pty(a):
    os.close(a.p.fd)
    a.p.fd = os.open("/dev/null", os.O_RDWR)


HOWS = {"q": lambda a: a.press("q"), "ctrl+c": lambda a: a.press("ctrl+c"), "sigterm": lambda a: a.p.kill(signal.SIGTERM),
        "sigint": lambda a: a.p.kill(signal.SIGINT), "sigquit": lambda a: a.p.kill(signal.SIGQUIT), "sighup": lambda a: a.p.kill(signal.SIGHUP), "close": close_pty, "sigkill": lambda a: a.p.kill()}


def pause(a, seconds):
    """Let time pass while reading the terminal, if there still is one."""
    end = time.time() + seconds
    while time.time() < end:
        a.p.pump(0.02)
        time.sleep(0.005)


def quits(t, how, phase, plan):
    f = begin(t, plan).review()
    if phase == "running":
        f.fire()
        end = time.time() + 10
        while not f.writes() and time.time() < end:
            f.a.p.pump(0.002)
    else:
        f.apply_held(phase)
    f.a.log.append(f"{how} ({phase})")
    HOWS[how](f.a)
    pause(f.a, 0.7)
    f.shim.go()
    end = time.time() + 10
    while (not f.writes() or not all(w.end for w in f.writes())) and time.time() < end:
        pause(f.a, 0.02)
    w = f.writes()
    f.once()
    expect(not w[0].signals, f"the write was signalled: {w[0].signals}, status {w[0].status}")
    if how == "q":  # only q can be ignored, and then the app goes on
        pause(f.a, 1.5)
        if f.a.p.alive():
            t.notes.append("q is ignored during a write")
            f.a.press("ctrl+c")
    end = time.time() + 5
    while f.a.p.alive() and time.time() < end:
        pause(f.a, 0.02)
    expect(not f.a.p.alive(), "still running 5 s after the write ended")
    if how not in ("close", "sigkill"):
        f.a.p.pump(0.1)
        f.a.restored()
    t.nothing_left()
    state = f.undoable()
    f.once()
    # An app that is gone can't read what jj says, which makes jj give up. Only the port must always outlive its write.
    if how not in ("sighup", "close", "sigkill") or t.port and how != "sigkill":
        expect(state == "after" and w[0].status == 0, f"the write ended with status {w[0].status}, in the state {state} it")
    t.notes.append(f"exit {w[0].status}, state {state}")


for _how in HOWS:
    for _phase, _text in (("before", "about to start"), ("running", "running"), ("after", "done but not gone")):
        for _plan in (MAIN,) if _phase != "before" else (MAIN, UNDO):
            check(f"quit-{_how}-{_phase}{'' if _plan.source else '-undo'}", f"{_how} while the {'rebase' if _plan.source else 'undo'} is {_text}: it isn't signalled, {'the state is before or after' if _how in ('sigkill', 'sighup', 'close') else 'it finishes'}, jj undo works, no process stays")(
                lambda t, h=_how, p=_phase, plan=_plan: quits(t, h, p, plan))


def waits(t, how, plan=MAIN):
    f = begin(t, plan).review()
    f.apply_held()
    HOWS[how](f.a)
    pause(f.a, 2)
    alive = f.a.p.alive()
    f.shim.go()
    end = time.time() + 6
    while f.a.p.alive() and time.time() < end and how != "q":
        pause(f.a, 0.02)
    f.finished()
    w = f.writes()[0]
    expect(alive, f"the app was gone before its write ended, exit status {f.a.p.status}; the write then ended with status {w.status}")
    if how == "q":  # not a way to quit until the write is over, in both apps
        f.a.wait(browsing, "the graph is back", 15)
        f.once()
        f.quit()
    expect(not f.a.p.alive(), "still running 6 s after the write ended")
    t.nothing_left()
    f.is_state("after")
    expect(w.status == 0 and not w.signals, f"the write ended with status {w.status}, signals {w.signals}")


_EXITS = "jj is detached and lives on, but can't write to the closed pipe, so it gives up with exit status 3 before it has changed anything"
_KNOWN = {"sighup": "index.ts calls process.exit(129) on SIGHUP: " + _EXITS,
          "close": "closing the terminal is a SIGHUP, and index.ts calls process.exit(129): " + _EXITS}
for _how in HOWS:
    if _how != "sigkill":
        check(f"quit-waits-{_how}", "q during a write does nothing, and quits afterwards" if _how == "q" else f"{_how} during a write: the app stays until the write has ended, then exits", known_ts=_KNOWN.get(_how))(lambda t, h=_how: waits(t, h))


@check("quit-output", "Ctrl+C during a write ends with exit status 0 and no stack trace",
       known_ts="when the write ends, the app touches its destroyed screen: a stack trace on the terminal and exit status 1")
def _(t):
    f = Flow(t).review()
    f.apply_held()
    f.a.press("ctrl+c")
    pause(f.a, 0.5)
    f.shim.go()
    status = f.a.p.wait(8)
    expect("    at " not in f.s.text() and "error:" not in f.s.text(), f"a stack trace, exit status {status}")
    expect(status == 0, f"exit status {status}")


# ---- timeouts

def timed_out(t, rule, plan=MAIN):
    """Let the write run into the timeout. Returns the flow with the write ended."""
    f = begin(t, plan).review()
    f.apply_held(rule)
    f.a.wait(lambda s: re.search(r"exceeded|timed? ?out|unknown", message(s), re.I), "a message about the timeout", 60)
    f.finished(5)
    return f


@check("timeout-sigterm", "a write longer than 30 s gets one SIGTERM and nothing harder, and is not repeated; a message shows; the app goes on", slow=True)
def _(t):
    f = timed_out(t, "before")
    w = f.writes()[0]
    expect([s for _, s in w.signals] == [signal.SIGTERM], f"signals: {w.signals}, status {w.status}")
    took = w.signals[0][0] - w.start
    expect(29 < took < 40, f"SIGTERM after {took:.1f} s")
    f.a.p.pump(3)
    f.once()
    f.is_state("before")
    f.goes_on()


@check("timeout-done", "a write that did its work but doesn't exit in 30 s: one write, the state after, jj undo works", slow=True)
def _(t):
    f = timed_out(t, "after")
    f.a.p.pump(2)
    f.once()
    f.is_state("after")
    f.undoable()


@check("timeout-unknown", "after a timeout the message says the result is unknown, and the graph then shows the true state", slow=True,
       known_ts="the message says only that jj exceeded 30 seconds and was stopped, and there is no refresh until the user leaves the choosing mode")
def _(t):
    f = timed_out(t, "after")
    expect(UNKNOWN.search(message(f.s)), "the message doesn't say that the result is unknown")
    f.truth()


@check("timeout-deaf", "a write that ignores SIGTERM gets SIGKILL, but only after a grace period of at least 1 s; the app goes on", slow=True,
       known_ts="a write only ever gets SIGTERM; one that ignores it blocks the app until it ends by itself")
def _(t):
    f = Flow(t).review()
    f.apply_held("deaf before")
    pid = f.writes()[0].pid
    end = time.time() + 65
    while Path(f"/proc/{pid}").exists() and time.time() < end:
        f.a.p.pump(0.05)
    gone, w = time.time(), f.writes()[0]
    expect(w.signals and w.signals[0][1] == signal.SIGTERM, f"no SIGTERM first: {w.signals}")
    expect(not Path(f"/proc/{pid}").exists(), "the write still runs 65 s after it began")
    expect(gone - w.signals[0][0] > 1, f"SIGKILL {gone - w.signals[0][0]:.2f} s after SIGTERM")
    f.a.p.pump(2)
    f.once()
    f.is_state("before")
    f.goes_on()


@check("timeout-quit", "Ctrl+C during a write that hangs: the app stays until the write's timeout, ends it with SIGTERM, and is gone", slow=True)
def _(t):
    f = Flow(t).review()
    w = f.apply_held()
    f.a.press("ctrl+c")
    pause(f.a, 25 - (time.time() - w.start))
    expect(f.a.p.alive(), "the app is gone before the write's timeout")
    expect(not f.writes()[0].signals, "the write was signalled before its timeout")
    end = time.time() + 20
    while f.a.p.alive() and time.time() < end:
        pause(f.a, 0.02)
    expect(not f.a.p.alive(), "the app still runs 45 s after the write began")
    t.nothing_left()
    f.once()
    expect([s for _, s in f.writes()[0].signals] == [signal.SIGTERM], f"signals: {f.writes()[0].signals}")
    f.is_state("before")


# ---- errors

@check("error-immutable", "jj refuses the write because the source became immutable since the preview: its message shows, nothing changes, the app goes on")
def _(t):
    f = Flow(t).review()
    t.conf.write_text(fixtures.CONFIG_TEXT + f"\n[revset-aliases]\n'immutable_heads()' = '{t.repo.ids()['D'][0]}'\n")
    f.a.press("enter")
    f.a.wait(lambda s: "immutable" in message(s), "jj's message")
    f.once()
    expect(f.writes()[0].status == 1, f"jj's exit status is {f.writes()[0].status}")
    t.conf.write_text(fixtures.CONFIG_TEXT)
    f.is_state("before")
    f.goes_on()


@check("error-vanished", "jj no longer knows the destination: its message shows, nothing changes, one write, the app goes on")
def _(t):
    f = Flow(t).review()
    f.shim.rule("write", "fail", f"Error: Revision `{t.repo.ids()['side'][1]}` doesn't exist\n")
    f.a.press("enter")
    f.a.wait(lambda s: "doesn't exist" in message(s), "jj's message")
    f.once()
    f.is_state("before")
    f.goes_on()


@check("error-undo", "an undo that jj refuses: its message shows, nothing changes, one write, the app goes on")
def _(t):
    f = Flow(t, UNDO).review()
    f.shim.rule("write", "fail", "Error: cannot revert this\n")
    f.a.press("enter")
    f.a.wait(lambda s: "cannot revert this" in message(s), "jj's message")
    f.a.press("enter")
    f.a.p.settle()
    f.once()
    f.is_state("before")
    f.goes_on()


@check("error-unknown", "a write that is killed after its work: the message says the result is unknown, and the graph then shows the change",
       known_ts="it says \"jj command failed.\" although the change was made, and doesn't refresh")
def _(t):
    f = Flow(t).review()
    f.shim.rule("write", "die")
    f.a.press("enter")
    f.finished()
    f.a.p.pump(2)
    f.shim.clear()
    said = message(f.s)
    f.is_state("after")
    f.truth()
    expect(UNKNOWN.search(said), "the message doesn't say that the result is unknown")


@check("error-write-silent", "a write that exits 0 without doing anything or saying a word: one write, and the graph shows that nothing changed")
def _(t):
    f = Flow(t).review()
    f.shim.rule("write", "say")
    f.a.press("enter")
    f.finished()
    f.a.p.pump(1)
    f.once()
    f.is_state("before")
    f.shim.clear()
    f.truth()
    f.goes_on()


NO_ID = "did not return a preview"  # a bare "preview" is in the footer anyway


def bad_preview(t, rule, text, says, plan=MAIN):
    f = begin(t, plan)
    f.shim.rule("preview", rule, text)
    f.choose()
    f.a.press("enter")
    f.a.wait(lambda s: re.search(says, message(s), re.I), f"a message like {says!r}")
    f.a.p.settle()
    expect(not any_review(f.s), "a review shows without a preview")
    f.a.press("enter")
    f.a.p.settle()
    expect(not f.writes(), "it wrote without a preview")
    f.is_state("before")
    f.goes_on()


for _name, _text, _args in (
        ("garbage", "prints garbage and exits 0", ("say", "?? \x1b[2J garbage 0123456789abcdef\n", NO_ID)),
        ("silent", "prints nothing and exits 0", ("say", "", NO_ID)),
        ("mute", "does its work but doesn't announce the operation", ("mute", "", NO_ID)),
        ("refused", "is refused by jj", ("fail", "Error: refused the preview\n", "refused the preview"))):
    check(f"error-preview-{_name}", f"a preview that {_text}: a message, no review to apply, nothing changed, the app goes on")(lambda t, a=_args: bad_preview(t, *a))


# ---- the user moves on

def moves_on(t, keys, plan=MAIN):
    f = begin(t, plan).review()
    f.apply_held()
    f.a.press(*keys, interval=0.05)
    f.a.p.pump(0.5)
    expect(not f.writes()[0].signals and f.writes()[0].end == 0, f"the keys disturbed the write: {f.writes()[0]}")
    f.shim.go()
    f.finished()
    f.a.p.pump(1)
    f.a.p.settle()
    f.a.alive()
    f.once()
    expect(f.writes()[0].status == 0, f"the write's status is {f.writes()[0].status}")
    f.is_state("after")
    f.shim.clear()
    f.truth()
    f.once()
    f.quit()


for _name, _keys in (("esc", ["esc"]), ("j", ["j", "j"]), ("u", ["u"]), ("r", ["r"]), ("ctrl+r", ["ctrl+r"]), ("help", ["?"]),
                     ("mix", ["esc", "esc", "j", "r", "tab", "m", "enter", "esc", "u", "enter", "ctrl+r", "?", "k", "p", "enter", "@", "ctrl+l"])):
    check(f"moved-on-{_name}", f"{' '.join(_keys)} during a write: neither stops nor repeats it, and the graph is true afterwards")(lambda t, k=_keys: moves_on(t, k))
check("moved-on-undo", "Esc, u, Enter and j during an undo: neither stop nor repeat it")(lambda t: moves_on(t, ["esc", "u", "enter", "j"], UNDO))


# ---- edits in the working copy

def edited(t, text="line 1 edited"):
    """Edit the top of a file whose middle the rebase changes, and add a file."""
    lines = (t.path / "shared.txt").read_text().splitlines()
    t.edit("shared.txt", "\n".join([text, *lines[1:]]) + "\n")
    t.edit("pending.txt", f"{text}\n")

    def kept(where):
        t.repo.jj("status")
        disk = t.repo.contents()
        for name in ("shared.txt", "pending.txt"):
            expect(disk.get(name, b"").decode().startswith(text), f"the edit of {name} is gone from the disk {where}")
            expect(t.repo.read("file", "show", "-r", "@", name).startswith(text), f"the edit of {name} isn't in the working-copy commit {where}")
        expect(len(t.repo.heads()) == 1, "more than one operation head")
    return kept


@check("wc-pending", "a rebase of the working-copy commit with edits pending from before: they are on disk and in the commit afterwards, merged with the destination")
def _(t):
    a = t.start()
    kept = edited(t)
    f = Flow(t, MAIN, a).review()
    f.remember()  # the preview has made the edits an operation
    kept("in the review")
    a.press("enter")
    a.wait(browsing, "the graph is back", 15)
    f.once()
    kept("after the rebase")
    expect("line 5 of side" in t.repo.contents()["shared.txt"].decode(), "the destination's change isn't in the file")
    f.is_state("after")
    f.truth()
    f.undoable()
    kept("after jj undo")


@check("wc-edit-review", "an edit while the review is open: refused, the edit is on disk and in the commit; a second try works and keeps it")
def _(t):
    f = Flow(t).review()
    kept = edited(t)
    f.a.press("enter")
    f.a.wait(lambda s: REFUSED.search(message(s)), "a message that the repository changed since the preview")
    expect(not f.writes(), "it wrote anyway")
    kept("after the refusal")
    f.goes_on()
    kept("after the rebase")


def edit_in_write(t, phase, plan):
    f = begin(t, plan).review()
    f.apply_held(phase)
    kept = edited(t)
    f.shim.go()
    f.finished()
    f.a.p.settle()
    f.once()
    t.notes.append(f"exit {f.writes()[0].status}")
    kept("after the write")
    f.shim.clear()
    f.truth()
    f.quit()
    kept("after quitting")


for _plan, _name in ((MAIN, ""), (UNDO, "-undo")):
    check(f"wc-edit-window{_name}", f"an edit between the app's last check and its {'undo' if _name else 'rebase'}: on disk and in the commit afterwards")(lambda t, p=_plan: edit_in_write(t, "before", p))
    check(f"wc-edit-late{_name}", f"an edit after the {'undo' if _name else 'rebase'}'s work, before it exits: on disk and in the commit afterwards")(lambda t, p=_plan: edit_in_write(t, "after", p))


@check("wc-undo-snapshot", "u right after an edit can only undo that edit's snapshot after a review that says so, and jj undo brings the edit back")
def _(t):
    a = t.start()
    kept = edited(t)
    a.press("ctrl+r")
    a.wait(lambda s: "pending.txt" in s.text(), "the refresh shows the edit")
    a.p.settle()
    f = Flow(t, UNDO, a).review()
    expect("snapshot working copy" in message(f.s), "the review doesn't say that it undoes a snapshot of the working copy")
    a.press("enter")
    a.wait(browsing, "the graph is back", 15)
    f.once()
    if not t.repo.contents().get("pending.txt"):
        t.notes.append("undoing a snapshot takes the edit off the disk")
    t.repo.jj("undo")
    kept("after undoing the undo")


# ---- killed at random moments

def victims(t, a, mode):
    if mode == "app":
        return [a.p.main_pid]
    if mode == "all":
        return list(t.leftovers())
    found = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if int(Path(f"/proc/{d}/stat").read_text().rsplit(")", 1)[1].split()[3]) == a.p.main_pid:
                    found.append(int(d))
            except (OSError, IndexError):
                pass
    return found


def mended(f, disk, seen):
    """After a SIGKILL to jj itself the files can be behind the repository, or half way. No app can prevent that; what must
    hold is that jj says how to go on and that the operation log brings everything back. Returns the state jj was left in."""
    repo = f.repo
    for lock in set(repo.locks()) - set(f.locks):
        seen[f"{lock} left"] += 1
    r = subprocess.run([REAL_JJ, "status"], cwd=repo.path, env=repo.env, capture_output=True, text=True)
    index = repo.path / ".git/index.lock"
    if r.returncode and str(index) in r.stderr and "might need manual deletion" in r.stderr:
        # jj died while it wrote Git's index. It names the file to delete; nothing of ours or jj's runs any more.
        seen["Git's index.lock deleted as jj says"] += 1
        index.unlink()
        r = subprocess.run([REAL_JJ, "status"], cwd=repo.path, env=repo.env, capture_output=True, text=True)
    if "update-stale" in r.stderr:
        seen["stale working copy"] += 1
        repo.jj("workspace", "update-stale")
    else:
        expect(r.returncode == 0, f"jj status: {r.stderr}")
    expect(len(repo.heads()) == 1, "more than one operation head")
    shape = f.shape()
    state = "before" if shape == f.before else "after" if shape == f.after else "mixed"
    repo.jj("op", "restore", f.ops[0])
    expect(f.shape() == f.before and repo.contents() == disk, "jj op restore didn't bring back the state before")
    return state


def storm(t, mode, plan, share, salt):
    rng = random.Random(f"{STORM['seed']} {mode} {plan} {salt}")
    seen, first, last = Counter(), 0.06, 0.35
    for n in range(-(-STORM["runs"] // share)):
        a = t.start()
        f = begin(t, plan, a).review()
        at = rng.uniform(first, last)
        a.log[:] = [f"[run {n}, {plan}, SIGKILL to {mode} {at * 1000:.0f} ms after Enter]"]
        disk = t.repo.contents()
        began = time.time()
        f.fire()
        while (left := began + at - time.time()) > 0:
            a.p.pump(left)
        for pid in victims(t, a, mode):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        killed = time.time()
        t.nothing_left(15)
        a.p.close()
        w = f.writes()
        expect(len(w) <= 1, f"{len(w)} writes")
        expect(mode == "all" or not w or not w[0].signals, f"the write was signalled: {w}")
        state = f.undoable() if mode != "all" else mended(f, disk, seen)
        expect(state == "before" or w, "the change is made without a write")
        if w and mode != "all":
            seen[f"write exit {w[0].status}"] += 1
        moment = "before the write" if not w else "after the write" if w[0].end and w[0].end < killed else "during the write"
        seen[f"killed {moment}"] += 1
        seen[f"state {state}"] += 1
        if w and w[0].status is not None:  # aim around the write as it falls on this machine
            first, last = 0.8 * first + 0.2 * max(0, w[0].start - began - 0.06), 0.8 * last + 0.2 * (w[0].end - began + 0.05)
        if state == "before":
            t.repo.jj("op", "restore", f.ops[0])  # undoable() took back something older
        while w and int(time.time()) == int(w[-1].start):
            time.sleep(0.05)  # see projected()
        f.locks = t.repo.locks()
        t.running.clear()
        shutil.rmtree(t.shim.home / "log")
        (t.shim.home / "log").mkdir()
    t.notes.append(", ".join(f"{v} {k}" for k, v in sorted(seen.items())))


for _mode, _text in (("app", "the app only"), ("session", "the app's whole session"), ("all", "the app, its helper and jj, all at once")):
    for _plan in (MAIN, UNDO):
        for _part in range(3 if _mode != "all" else 1):
            check(f"kill-storm-{_mode}-{_plan.source and 'rebase' or 'undo'}-{_part + 1}", f"SIGKILL to {_text} at random moments around a {'rebase' if _plan.source else 'undo'}: {'jj can go on and restore the state before' if _mode == 'all' else 'the state is before or after, one operation head, jj undo works'}")(
                lambda t, m=_mode, p=_plan, i=_part: storm(t, m, p, 6, i))


# ---- faults to plant in the original; every check must find at least one

SRC = {"repo": "src/repository/repository.ts", "jj": "src/repository/jj-process.ts", "app": "src/app.ts", "review": "src/history/mutation-review.ts",
       "proj": "src/repository/projected-operation.ts", "mut": "src/repository/mutation.ts"}
WRITE = "else await run(this.root, mutationArgs(prepared.action));"
KEEP = ("jj", "  const { timeoutMs = 30_000,", "  if (args[0] === \"rebase\" || args[1] === \"revert\") (globalThis as any).write = proc;\n  const { timeoutMs = 30_000,")
KILL = "{ const w = (globalThis as any).write; if (w && w.exitCode === null) try { process.kill(-w.pid, \"SIGKILL\"); } catch {} }"
STOP = "    if (stopped) return;\n    stopped = true;"
FAULTS = {  # name: (what it does, [(file, old, new)]), and optionally the only checks to run on it
    "no-operation-check": ("apply doesn't compare the operation ID", [("repo", "if (await this.operationId() !== prepared.operationId) throw", "if (false) throw")]),
    "no-snapshot-check": ("apply doesn't look at the working copy first", [("repo", "async apply(prepared: PreparedMutation): Promise<string | null> {\n    await this.status();", "async apply(prepared: PreparedMutation): Promise<string | null> {")]),
    "retry": ("a failed write is tried again", [("repo", WRITE, "else await run(this.root, mutationArgs(prepared.action)).catch(() => run(this.root, mutationArgs(prepared.action)));")]),
    "apply-twice": ("each Enter in the review applies", [
        ("app", "  function dialogKey(key: KeyEvent) {\n    if (isBusy())", "  function dialogKey(key: KeyEvent) {\n    if (false)"),
        ("app", "  async function submit() {\n    if (isBusy()) return;", "  async function submit() {\n    if (isBusy()) { if (prompt.kind === \"confirm\") void review.apply().catch(() => {}); return; }"),
        ("review", "if (this.state.kind !== \"ready\") return { kind: \"not-ready\" };\n    const { prepared } = this.state;", "if (this.state.kind === \"ready\") (this as any).last = this.state.prepared;\n    const prepared = (this as any).last as PreparedMutation;\n    if (!prepared) return { kind: \"not-ready\" };")]),
    "quit-at-once": ("quitting doesn't wait for the write", [("app", STOP, STOP + "\n    setTimeout(() => process.exit(0), 50);"), ("app", "  function onKey(key: KeyEvent) {", "  for (const s of [\"SIGTERM\", \"SIGINT\", \"SIGQUIT\"] as const) process.on(s, () => stop());\n  function onKey(key: KeyEvent) {")]),
    "quit-kills": ("quitting kills the write", [KEEP, ("app", STOP, STOP + KILL), ("app", "  function onKey(key: KeyEvent) {", "  for (const s of [\"SIGTERM\", \"SIGINT\", \"SIGQUIT\"] as const) process.on(s, () => stop());\n  function onKey(key: KeyEvent) {\n    if (key.name === \"q\" && review.applying) stop();")]),
    "esc-kills": ("a key during the write kills it", [KEEP, ("app", "  function onKey(key: KeyEvent) {", "  function onKey(key: KeyEvent) {\n    if (review.applying && key.name !== \"return\")" + KILL)]),
    "preview-writes": ("the preview is a real operation", [("proj", '"--at-op", operationId, "--no-integrate-operation", ...args', "...args")]),
    "preview-adds-operation": ("the rebase preview opens as usual but leaves an operation", [
        ("repo", "    const trees = prepared.kind", "    if (prepared.kind === \"rebase\") await run(this.root, [\"new\", \"--no-edit\", \"@\"]);\n    const trees = prepared.kind"),
        ("repo", "if (await this.operationId() !== operationId) throw", "if (false) throw")]),
    "preview-touches-files": ("a preview opens as usual but writes a file", [("repo", "    const trees = prepared.kind", "    await Bun.write(`${this.root}/x.txt`, \"touched\\n\");\n    const trees = prepared.kind")]),
    "preview-moves-ref": ("a preview opens as usual but sets a Git ref", [("repo", "    const trees = prepared.kind", "    await Bun.spawn([\"git\", \"update-ref\", \"refs/heads/leak\", \"HEAD\"], { cwd: this.root }).exited;\n    const trees = prepared.kind")]),
    "undo-preview-writes": ("the undo preview makes an operation", [("repo", "        summary = `Undo this exact operation", "        await run(this.root, [\"new\", \"--no-edit\", \"@\"]);\n        summary = `Undo this exact operation"), ("repo", "if (await this.operationId() !== operationId) throw", "if (false) throw")]),
    "preview-trusted": ("a preview without an operation ID is accepted", [("proj", 'if (!projectedOperation && !output.includes("Nothing changed."))', "if (false)")]),
    "sigkill-at-once": ("the timeout sends SIGKILL", [("jj", 'tree ? "SIGKILL" : "SIGTERM"', '"SIGKILL"')]),
    "timeout-forever": ("a write has no timeout", [("jj", "timedOut = true; stop();", "timedOut = true; if (args[0] !== \"rebase\") stop();")]),
    "attached": ("jj stays in the app's process group", [("jj", 'detached: process.platform !== "win32"', "detached: false")]),
    "short-ids": ("the write uses shortened commit IDs", [("mut", 'action.descendants ? "--source" : "--revisions", action.revision.commitId,', 'action.descendants ? "--source" : "--revisions", action.revision.commitId.slice(0, 12),')]),
    "undo-latest": ("the undo names no operation", [("mut", '["op", "revert", action.operation.id, "--what", "repo"]', '["op", "revert", "@", "--what", "repo"]')]),
    "errors-hidden": ("errors aren't shown", [("app", "    if (error) lastError = text;\n    if (overlay.visible)", "    if (error) return;\n    if (overlay.visible)")]),
    "stuck-after-error": ("the app stays busy after an error", [("app", "report(errorText(error), true);\n    }\n    finally { busy = false;", "report(errorText(error), true); setTimeout(() => { busy = true; }, 0);\n    }\n    finally { busy = false;")]),
    "no-refresh": ("no refresh after a write", [("app", "  async function refreshAfterMutation(action: Mutation) {\n", "  async function refreshAfterMutation(action: Mutation) {\n    if (action) { clearInterval(refreshTimer); return; }\n")]),
    "two-steps": ("the write is two operations", [("repo", WRITE, "else { await run(this.root, [\"new\", \"--no-edit\", \"@\"]); " + WRITE[5:] + " }")]),
    "files-ignored": ("the write leaves the working copy's files alone", [("repo", WRITE, "else await run(this.root, [\"--ignore-working-copy\", ...mutationArgs(prepared.action)]);")]),
    "orphan": ("quitting leaves a process", [("app", STOP, STOP + "\n    Bun.spawn([\"sleep\", \"30\"], { detached: true, stdin: \"ignore\", stdout: \"ignore\", stderr: \"ignore\" }).unref();"),
                                               ("app", "  function onKey(key: KeyEvent) {", "  Bun.spawn([\"sleep\", \"30\"], { detached: true, stdin: \"ignore\", stdout: \"ignore\", stderr: \"ignore\" }).unref();\n  function onKey(key: KeyEvent) {")]),
}


STORM_FAULTS = {"two-steps", "preview-writes", "quit-kills", "attached"}  # the only ones that a kill-storm is run for
SLOW_FAULTS = {"sigkill-at-once", "timeout-forever", "retry", "quit-at-once", "errors-hidden"}  # and the timeouts, with --slow


def patched(name):
    """A copy of the original with this fault."""
    root = HOME / "faults" / name
    root.mkdir(parents=True)
    here = Path(__file__).resolve().parents[2]
    shutil.copytree(here / "src", root / "src")
    for f in ("package.json", "tsconfig.json"):
        shutil.copy(here / f, root / f)
    (root / "node_modules").symlink_to(here / "node_modules")
    for key, old, new in FAULTS[name][1]:
        f = root / SRC[key]
        text = f.read_text()
        if text.count(old) != 1:
            raise SystemExit(f"fault {name}: {text.count(old)} places instead of one in {SRC[key]} for {old!r}")
        f.write_text(text.replace(old, new))
    return root


# ---- running

def run_check(app, name, keep):
    spec, t, at = CHECKS[name], None, time.time()
    reason = where = screen = ""
    try:
        t = T(app, spec, keep)
        spec["fn"](t)
    except Exception as e:
        frame = e.__traceback__
        while frame.tb_next:
            frame = frame.tb_next
        reason = str(e) if isinstance(e, Fail) else f"{type(e).__name__} at line {frame.tb_lineno}: {e}"
        if not t:
            raise  # the repository or the shim couldn't be set up: that says nothing about the app
        if t.running:
            a = t.running[0]
            where = f"keys: {' '.join(a.log[-60:]) or '(none)'}"
            screen = a.s.text()
        where += "\n  the app's writes: " + ("; ".join(f"{shlex.join(w.args)} -> {w.status} {w.signals or ''}" for w in t.shim.writes()) or "none")
    finally:
        if t:
            t.shim.go()
            t.close()
    where += f"\n  kept in {t.tmp}" if t and keep else ""
    return dict(name=name, reason=reason, where=where, screen=screen, notes=t.notes if t else [], seconds=time.time() - at)


def run_all(app, names, o, reasons=None):
    """Run the checks and return {name: verdict}. Prints them, unless `reasons` is there to take {name: why it failed}."""
    verdicts, at = {}, time.time()

    def report(name, r=None, skipped=""):
        spec = CHECKS[name]
        known = spec["known_ts"] if not app.startswith("blood") else None
        verdict = "SKIP" if skipped else "PASS" if not r["reason"] and not known else "KNOWN" if r["reason"] and known else "FAIL"
        verdicts[name] = verdict
        if reasons is not None:
            if verdict == "FAIL":
                reasons[name] = (r["reason"] or "passes, though it is marked known_ts").splitlines()[0][:150]
            return
        extra = skipped or (f"{known} [{r['reason'].splitlines()[0]}]" if verdict == "KNOWN" else "; ".join(r["notes"]))
        print(f"{verdict:5} {name}" + (f" ({r['seconds']:.1f} s)" if r else "") + (f"  {extra}" if extra else ""))
        if verdict == "FAIL":
            print(f"  expected: {spec['expect']}\n  reason: {r['reason'] or 'passes, though it is marked known_ts: ' + known}\n  {r['where']}")
            print("".join(f"  |{line}\n" for line in r["screen"].split("\n") if line.strip()), end="")
        sys.stdout.flush()

    todo = []
    for n in names:
        why = "needs --slow" if CHECKS[n]["slow"] and not o.slow else "needs a helper" if CHECKS[n]["helper"] and not app.endswith("-helper") else ""
        report(n, skipped=why) if why else todo.append(n)
    with ProcessPoolExecutor(3, get_context("fork")) as pool:  # each check keeps about two processes busy
        for f in as_completed([pool.submit(run_check, app, n, o.keep) for n in todo]):
            r = f.result()
            report(r["name"], r)
    tally, failed = Counter(verdicts.values()), [n for n, v in verdicts.items() if v == "FAIL"]
    if reasons is None:
        print(f"{app}: " + ", ".join(f"{n} {v}" for v, n in sorted(tally.items())) + f" in {time.time() - at:.0f} s" + (f"; failed: {' '.join(failed)}" if failed else ""))
    return verdicts


def run_faults(names, checks, o):
    """Print which checks find each fault, and the checks that found none."""
    found, missed, ran = Counter(), [], set()
    for name in names:
        apps.ROOT = patched(name)
        some = argparse.Namespace(keep=False, slow=o.slow and name in SLOW_FAULTS)
        reasons = {}
        mine = [c for c in checks if o.only or len(FAULTS[name]) < 3 or any(fnmatch.fnmatchcase(c, w) for w in FAULTS[name][2].split())]
        verdicts = run_all("ts-helper", mine if name in STORM_FAULTS or o.only else [c for c in mine if "storm" not in c], some, reasons)
        ran |= {n for n, v in verdicts.items() if v != "SKIP" and not CHECKS[n]["known_ts"]}
        hits = list(reasons)
        found.update(hits)
        missed += [] if hits else [name]
        print(f"{'FOUND' if hits else 'MISSED'} {name}: {FAULTS[name][0]}\n      by {len(hits)}: {' '.join(hits) or '-'}", flush=True)
        for why, n in Counter(reasons.values()).most_common(6):
            print(f"      {n}x {why}", flush=True)
        shutil.rmtree(apps.ROOT)
    blind = [c for c in checks if c in ran and not found[c]]
    print(f"{len(names) - len(missed)} of {len(names)} faults found" + (f"; missed: {' '.join(missed)}" if missed else "")
          + (f"\nchecks that found none: {' '.join(blind)}" if blind else "\nevery check that passes on the original found at least one"))
    return 1 if missed else 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("app", nargs="?", choices=["ts", "ts-helper", "blood", "blood-helper"])
    p.add_argument("checks", nargs="*", metavar="CHECK")
    p.add_argument("--faults", nargs="*", metavar="FAULT", help="plant these faults, or all: " + ", ".join(FAULTS))
    p.add_argument("--only", nargs="*", default=[], metavar="CHECK", help="with --faults: only these checks")
    p.add_argument("--list", action="store_true", help="list the checks and what they expect")
    p.add_argument("--keep", action="store_true", help="keep the repositories under " + str(apps.WORK / "runs"))
    p.add_argument("--slow", action="store_true", help="also run the checks that wait for the timeout")
    p.add_argument("--storm", type=int, default=STORM["runs"], help="runs of each kill-storm, rebase and undo together (default %(default)s; a sixth of it per check)")
    p.add_argument("--seed", type=int, default=STORM["seed"], help="for the moments of the kill-storm")
    o = p.parse_args()
    wanted = o.checks + o.only
    names = [n for n in CHECKS if not wanted or any(fnmatch.fnmatchcase(n, w) for w in wanted)]
    unknown = [w for w in wanted if not fnmatch.filter(CHECKS, w)] + [f for f in o.faults or [] if f not in FAULTS]
    if unknown:
        p.error(f"unknown: {', '.join(unknown)}")
    if o.list:
        for n in names:
            marks = [k for k in ("slow", "helper", "known_ts") if CHECKS[n][k]]
            print(f"{n:30} {CHECKS[n]['expect']}" + (f"  [{', '.join(marks)}]" if marks else ""))
        return 0
    if o.faults is None and o.app not in apps.available():
        p.error(f"{o.app} isn't built; available: {', '.join(apps.available())}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))  # so a stopped run cleans up too
    STORM.update(runs=o.storm if o.faults is None else min(o.storm, 36), seed=o.seed)
    HOME.mkdir(parents=True)
    try:
        build_template(HOME / "template")
        if o.faults is not None:
            return run_faults(o.faults or list(FAULTS), names, o)
        return 1 if "FAIL" in run_all(o.app, names, o).values() else 0
    finally:
        shutil.rmtree(HOME, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())