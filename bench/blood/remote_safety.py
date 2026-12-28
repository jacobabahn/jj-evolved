#!/usr/bin/env python3
"""Bookmark writes, fetching, pushing and syncing in the real app, against bare repositories on this disk and nothing else.

  python3 -B bench/blood/remote_safety.py APP [CHECK...] [the options of safety.py]

What to expect is in CONTRACT.md, milestone 3, safety rule 7. Only the port has all of it, so the original isn't meant to pass.
Git's own upload-pack and receive-pack run behind a gate, a script that says it has started and waits. So an edit, a key or
another command comes at an exact moment: while a fetch runs, before or after a push has landed.

Whatever a check does, at the end: every write was one the keys asked for, each ran once, none of them was "jj edit" or
"jj abandon", none went through the helper, and jj still works in the folder.
"""
import os, re, shlex, shutil, signal, subprocess, sys, time
from pathlib import Path
import e2e as E, fixtures, safety as S
from safety import Fail, browsing, expect

S.CHECKS.clear()
check = S.check
SECRET = "s3cr3tpw"
STASH = ".jj/stash"  # the remotes, while they are part of the template
HOLD = 700  # seconds a gate waits at most
BUSY = re.compile(r"(Fetching from (?!Git remotes)|Fetching [^f]|Pushing|Publishing|Cancelling|Refreshing|Rebasing|Reading|Loading)[^│]*…")


# ---- the repository

def git(where, *args, text=None, env=None):
    r = subprocess.run(["git", "--git-dir", str(where), *args], input=text, env={**os.environ, **fixtures.ENV, **(env or {})}, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"git {args}: {r.stderr}")
    return r.stdout.strip()


def grow(bare, parent, name, ref):
    """A commit called "rev NAME" that adds NAME.txt, under a ref that jj doesn't fetch, until a check moves a branch to it."""
    env = {"GIT_INDEX_FILE": str(bare / "index.tmp"), **{f"GIT_{who}_{what}": v for who in ("AUTHOR", "COMMITTER")
                                                         for what, v in (("NAME", "Other"), ("EMAIL", "other@example.com"), ("DATE", "1700000000 +0000"))}}
    git(bare, "read-tree", parent, env=env)
    blob = git(bare, "hash-object", "-w", "--stdin", text=f"{name}\n")
    git(bare, "update-index", "--add", "--cacheinfo", f"100644,{blob},{name}.txt", env=env)
    commit = git(bare, "commit-tree", git(bare, "write-tree", env=env), "-p", parent, "-m", f"rev {name}", env=env)
    git(bare, "update-ref", ref, commit)


def build_template(path):
    """X is the working copy, on under, on base, which is main@origin and trunk(). origin has a bookmark on under: when that is
    deleted there, a fetch abandons under and rewrites X, so shared.txt changes and gone.txt is removed in the folder.
    F1 and F2, a stack on base, and its siblings S1 and S2 are for pushes: fwd moved from F1 to F2 since it was pushed, back from
    F2 to F1, across from S1 to S2, and dead was deleted here."""
    path.mkdir(parents=True)
    ctx = fixtures.Ctx(path)
    ctx.run("git", "init", "--colocate", ".")
    (path / STASH).mkdir()
    for name in ("origin", "second"):
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path / STASH / f"{name}.git")], check=True)
        ctx.run("git", "remote", "add", name, path / STASH / f"{name}.git")

    def commit(name, parent=None, **files):
        if parent:
            ctx.run("new", parent)
        for f, text in {name.lower(): f"{name}\n", **files}.items():
            (path / f"{f}.txt").write_text(text)
        ctx.run("commit", "-m", f"rev {name}")
        return ctx.rev("@-")
    base = commit("base", shared="base\n")
    under = commit("under", base, shared="under\n", gone="gone\n")
    f1 = commit("F1", base)
    f2 = commit("F2", f1)
    s1, s2 = commit("S1", base), commit("S2", base)
    ctx.run("config", "set", "--repo", 'revset-aliases."trunk()"', "main@origin")
    for name, at in dict(main=base, under=under, fwd=f1, back=f2, across=s1, dead=s1).items():
        ctx.run("bookmark", "create", name, "-r", at)
        ctx.run("bookmark", "track", name, "--remote", "origin")
        ctx.run("git", "push", "--remote", "origin", "--bookmark", name)
    for name, at in dict(fwd=f2, back=f1, across=s2).items():
        ctx.run("bookmark", "set", "--allow-backwards", name, "-r", at)
    ctx.run("bookmark", "delete", "dead")
    ctx.run("new", under)
    (path / "x.txt").write_text("X\n")
    ctx.run("describe", "-m", "rev X")
    ctx.run("status")
    grow(path / STASH / "origin.git", base, "theirs", "refs/next/theirs")
    second = path / STASH / "second.git"
    git(second, "fetch", "-q", str(path / STASH / "origin.git"), "main:refs/next/base")
    grow(second, "refs/next/base", "more", "refs/next/more")


S.build_template = build_template  # what safety.py copies for each check


GATE = """#!/bin/sh
# Notes that it runs, waits for its gate to open, then does what git asked for.
echo "$$" >> "{log}"
n=0
while [ ! -e "{go}" ] && [ $n -lt {most} ]; do sleep 0.02; n=$((n + 1)); done
{then}
"""


def chosen(s):
    """The highlighted row of an open list."""
    return [line for line in s.lines() if "▶" in line]


class Remote:
    """The app, with its remotes beside the repository."""

    def __init__(self, t, only=None, start=True, setup=None):
        self.t, self.repo, self.shim = t, t.repo, t.shim
        for name in ("origin", "second"):
            shutil.move(t.path / STASH / f"{name}.git", t.tmp / f"{name}.git")
            self.repo.jj("git", "remote", "set-url", name, str(self.bare(name)))
        if only:
            self.repo.jj("git", "remote", "remove", "second")
        if setup:
            setup(self)
        self.ids = self.repo.ids()
        self.first = self.repo.ops()
        self.a = t.start(raw=True) if start else None

    s = property(lambda self: self.a.s)
    goto = S.Flow.goto
    only_reads = S.Flow.only_reads

    def bare(self, name="origin"):
        return self.t.tmp / f"{name}.git"

    def refs(self, name="origin"):
        return dict(reversed(line.split(" ")) for line in git(self.bare(name), "for-each-ref", "--format=%(objectname) %(refname:lstrip=2)", "refs/heads").splitlines())

    def config(self, *args):
        git(self.t.path / ".git", "config", *args)

    # ---- gates

    def gate(self, kind, name="origin", then=None):
        """Keep the next upload-pack or receive-pack waiting. With then="after" for a push: the refs have moved, but git isn't done."""
        g = self.t.tmp / f"gate-{kind}-{name}"
        text = GATE.format(log=f"{g}.log", go=f"{g}.go", most=HOLD * 50, then=then or f'exec git-{kind} "$@"')
        if then == "after":
            hook = self.bare(name) / "hooks/post-receive"
            hook.write_text(GATE.format(log=f"{g}.log", go=f"{g}.go", most=HOLD * 50, then="exit 0"))
            hook.chmod(0o755)
        else:
            g.write_text(text)
            g.chmod(0o755)
            self.config(f"remote.{name}.{kind.replace('-', '')}", str(g))
        return g

    def arrived(self, gate, count=1, seconds=15):
        """Wait until git is at the gate."""
        self.until(lambda: Path(f"{gate}.log").exists() and len(Path(f"{gate}.log").read_text().split()) >= count, "git never got to the remote", seconds)

    def open(self, gate):
        Path(f"{gate}.go").touch()

    def until(self, pred, why, seconds=15):
        """Like App.wait, for what isn't on the screen."""
        end = time.time() + seconds
        while not pred():
            expect(time.time() < end, why)
            self.a.p.pump(0.05)

    # ---- the menu

    def menu(self, name="X"):
        self.goto(name)
        self.a.press("g")
        self.a.wait(lambda s: "─ Git ─" in s.text() and "Fetch bookmarks and commits" in s.text(), "the Git menu")
        return self

    def list(self, *names):
        """Through the remotes: Enter on each of these rows in turn."""
        self.menu().a.press("r")
        self.a.wait(lambda s: "─ Git remotes ─" in s.text(), "the remotes")
        return self.choose(*names)

    def choose(self, *names):
        for name in names:
            row = re.compile(rf"│ ▶ {re.escape(name)}\s*│")
            self.a.p.settle(0.2)
            for _ in range(12):
                if row.search(self.s.text()):
                    break
                # Over a slow link the screen lags behind the keys: go on only once it shows this move.
                before = chosen(self.s)
                self.a.press("j")
                self.a.p.pump(5, lambda s: chosen(s) != before)
                self.a.p.settle(0.1)
            expect(row.search(self.s.text()), f"no row {name}")
            self.a.p.pump(0.8)  # an Enter soon after another counts as the same one, held down
            self.a.press("enter")
            self.a.p.settle(0.4)
        return self

    def review(self, seconds=15):
        self.a.wait(lambda s: "Review before applying" in s.text() and "Enter apply" in s.text(), "a review", seconds)
        self.a.p.settle(0.15)
        self.a.p.pump(1.0)  # it takes no Enter in its first half second

    # ---- what came of it

    def writes(self, *words):
        """The app's writes, without dry runs. With words, only those that have them all as arguments."""
        return [w for w in self.shim.writes() if "--dry-run" not in w.args and set(words) <= set(w.args)]

    def said(self, wanted, what, seconds=20):
        """Wait for the message at the top of the screen, which may be truncated."""
        self.a.wait(lambda s: re.search(wanted, S.message(s), re.I) and not BUSY.search(s.text()), what, seconds)
        return S.message(self.s)

    def full(self):
        """The last error or kept edit in full, as the preview shows it. A box has to be closed for that."""
        self.leave()
        self.a.press("ctrl+e")
        self.a.p.settle(0.3)
        text = " ".join(S.message(self.s).split())
        return text + "\n" + "".join("".join(line.split()) for line in E.preview(self.s))  # the second line finds IDs that are wrapped

    def ended(self, seconds=20):
        """Wait until every write has ended and the app has read the history."""
        self.until(lambda: self.writes() and all(w.end for w in self.writes()), "a write hasn't ended", seconds)
        self.a.wait(lambda s: not BUSY.search(s.text()), "the app is done", seconds)
        self.a.p.settle(0.3)

    def ran(self, *wanted):
        """Exactly these writes in this order, each given as its words after the global options."""
        got = []
        for w in self.writes():
            words = list(w.args)
            expect(words[:2] == ["--no-pager", "--color=never"], f"unexpected jj flags: {shlex.join(words)}")
            words = words[2:]
            if "bookmark" in words or "rebase" in words:
                expect(re.fullmatch(r"--config=jje\.write=[0-9]+", words[0]), f"missing write marker: {shlex.join(words)}")
                words = words[1:]
            if "bookmark" in words:
                expect(words[:2] == ["--ignore-working-copy", "--at-op"], f"unpinned bookmark: {shlex.join(words)}")
                words = words[1:]
            if words[:1] == ["--at-op"]:
                expect(re.fullmatch(r"[0-9a-f]{128}", words[1]) and words[2] in ("git", "bookmark"),
                       f"unexpected operation pin: {shlex.join(words)}")
                words = words[2:]
            got.append(shlex.join(words))
        expect(len(got) == len(wanted) and all(re.fullmatch(p, g) for p, g in zip(wanted, got)), "the app ran\n    " + "\n    ".join(got or ["nothing"]) + "\n  instead of\n    " + "\n    ".join(wanted or ["nothing"]))

    def finish(self, stale=False):
        """What holds after every check."""
        for w in self.writes():
            expect(not {"edit", "abandon"} & set(w.args), f"the app ran jj {shlex.join(w.args)}")
        for w in self.writes("git"):
            expect("--at-op" in w.args, f"not pinned to an operation: jj {shlex.join(w.args)}")
        self.only_reads()
        expect(len(self.repo.heads()) == 1 or stale, "more than one operation head")
        r = subprocess.run([S.REAL_JJ, "status"], cwd=self.t.path, env=self.repo.env, capture_output=True, text=True)
        expect(("working copy is stale" in r.stderr) == stale, f"jj status: {r.stderr or 'the folder is not stale'}")
        if not stale:
            expect(r.returncode == 0, f"jj status: {r.stderr}")
        self.secret()

    def secret(self):
        shown = self.a.p.raw.decode("utf-8", "replace")
        expect(SECRET not in shown and SECRET not in self.s.text(), "the password was on the screen")

    def quiet(self, seconds):
        """Nothing is tried again by itself."""
        n = len(self.shim.writes())
        self.a.p.pump(seconds)
        expect(len(self.shim.writes()) == n, "it ran more: " + "; ".join(shlex.join(w.args) for w in self.shim.writes()[n:]))

    def history_read(self):
        """The graph has what another terminal did meanwhile, without waiting for the next check of the app's own."""
        self.a.wait(lambda s: "outside text" in s.text(), "the history is read again", 6)

    def outside(self):
        """Another terminal changes the repository, but not the working copy."""
        self.repo.jj("--ignore-working-copy", "describe", "-r", self.ids["S2"][1], "-m", "outside text")

    def leave(self):
        for _ in range(5):
            self.a.p.settle(0.2)
            if browsing(self.s):
                return
            self.a.press("esc")
        self.a.wait(browsing, "Esc leads back to the graph")

    def holds(self, commit, path, text):
        """This visible commit has the file with this text, and None means that it hasn't got the file."""
        expect(self.repo.read("log", "--no-graph", "-r", f"{commit} & all()", "-T", "commit_id"), f"{commit} isn't a visible commit")
        r = subprocess.run([S.REAL_JJ, "--ignore-working-copy", "file", "show", "-r", commit, f"root-file:{path}"], cwd=self.t.path, env=self.repo.env, capture_output=True, text=True)
        got = r.stdout if r.returncode == 0 else None
        expect(got == text, f"{path} in {commit[:12]} is {got!r} instead of {text!r}")

    def held_once(self, commit, path, text):
        """This commit, or one it was rewritten from, has the file with just this text."""
        for commit in self.repo.read("evolog", "--no-graph", "-r", commit, "-T", 'commit.commit_id() ++ "\\n"').split():
            r = subprocess.run([S.REAL_JJ, "--ignore-working-copy", "file", "show", "-r", commit, f"root-file:{path}"], cwd=self.t.path, env=self.repo.env, capture_output=True, text=True)
            if r.returncode == 0 and r.stdout == text:
                return
        raise Fail(f"no version of that commit has {path} as {text!r}")

    def holds_edit(self, commit, path):
        """This visible commit has the edit. Where the fetch changed the same lines, jj keeps it in a conflict."""
        text = self.repo.read("file", "show", "-r", f"{commit} & all()", f"root-file:{path}")
        expect(re.search("^MINE$", text, re.M), f"{path} in {commit[:12]} is {text!r}, without the edit")
        self.held_once(commit, path, "MINE\n")

    def folder(self):
        """The files in the folder are those of the working-copy commit, whatever they are."""
        listed = self.repo.read("file", "list", "-r", "@").splitlines()
        disk = self.repo.contents()
        expect(sorted(listed) == sorted(disk), f"the folder has {sorted(disk)}, the commit {sorted(listed)}")
        for f in listed:
            expect(self.repo.read("file", "show", "-r", "@", f"root-file:{f}").encode() == disk[f], f"{f} in the folder isn't the one in the commit")


def fetch(name="origin"):
    return rf"git fetch --remote 'exact:\"{name}\"'"


def push(name, remote="origin"):
    return rf"git push --remote 'exact:\"{remote}\"' --bookmark 'exact:\"{name}\"'"


UPDATE = "workspace update-stale"
KEPT = r"edit made during the fetch was kept"


def rewrites(r):
    """origin no longer has the bookmark under, so the next fetch rewrites X."""
    git(r.bare(), "update-ref", "-d", "refs/heads/under")


def moves_on(r):
    git(r.bare(), "update-ref", "refs/heads/main", "refs/next/theirs")


# ---- edits around a fetch

EDITS = {"changed": ("shared.txt", "a file the fetch changes"), "removed": ("gone.txt", "a file the fetch removes"), "unrelated": ("notes.txt", "a new file the fetch has nothing to do with")}


def named(r):
    """The commit that the message names, by its full ID. It has to be on screen in full, to be copied."""
    text = "".join("".join(E.preview(r.s)).split())
    ids = [c for _, c, _ in r.repo.order() if c in text]
    others = [c for c in ids if c != r.repo.read("log", "--no-graph", "-r", "@", "-T", "commit_id")]
    expect(len(others) == 1, f"the message names {others or 'no commit of this repository'}")
    return others[0]


def fetches(t, every, when, path=None):
    r = Remote(t, setup=rewrites)
    if every:
        git(r.bare("second"), "update-ref", "refs/heads/more", "refs/next/more")
    if when == "before":
        t.edit(path, "MINE\n")
    gate = r.gate("upload-pack", "second" if every == "last" else "origin")
    r.menu().a.press("F" if every else "f")
    r.arrived(gate)
    if when == "during":
        t.edit(path, "MINE\n")
    r.open(gate)
    r.ended()
    text = r.said(KEPT if when == "during" else "Fetched", "the report")
    r.ran(*([fetch(), fetch("second")] if every else [fetch()]), UPDATE)
    x = r.ids["X"][0]
    if when == "during":
        # Whatever the app does by itself, the message stays, until a key.
        r.a.hold(lambda s: re.search(KEPT, S.message(s)), "the message about the kept edit stays", 12)
        commit = named(r)
        expect(commit[:12] in text or commit[:8] in text, f"the line at the top doesn't name {commit[:12]}")
        r.holds_edit(commit, path)
        expect(r.repo.read("log", "--no-graph", "-r", commit, "-T", "change_id") == x, "the commit it names is of another change")
        r.a.press("esc", "j")
        r.a.wait(lambda s: not re.search(KEPT, s.lines()[1]), "a key takes the message away")
    elif when == "before":
        expect(re.search(r"^MINE$", (t.path / path).read_text(), re.M), "the edit isn't in the folder any more")
        r.holds_edit("@", path)
    r.finish()
    r.folder()
    if when != "before":
        r.holds("@", "shared.txt", "base\n")
        r.holds("@", "gone.txt", None)
    expect(r.repo.read("log", "--no-graph", "-r", "@", "-T", "change_id") == x, "the working copy is another change now")
    r.leave()
    expect(r.a.quit() == 0, "exit status")
    t.nothing_left()


for _every, _key in ((None, "f"), ("first", "F"), ("last", "F")):
    _how = {None: "fetch", "first": "fetch all, slow at the first remote", "last": "fetch all, slow at the last remote"}[_every]
    _tag = {None: "fetch", "first": "fetch-all", "last": "fetch-all-late"}[_every]
    if _every != "last":
        check(f"{_tag}-clean", f"{_how} that rewrites the working copy's change: the folder is updated, once")(lambda t, e=_every: fetches(t, e, "none"))
    for _file, (_path, _what) in EDITS.items():
        if _every != "last":
            check(f"{_tag}-before-{_file}", f"{_how}, with an unsaved edit to {_what}: it stays in the change and in the folder")(
                lambda t, e=_every, p=_path: fetches(t, e, "before", p))
        check(f"{_tag}-during-{_file}", f"{_how}, with an edit to {_what} while it runs: a commit holds it, the message names it and stays")(
            lambda t, e=_every, p=_path: fetches(t, e, "during", p))


@check("fetch-elsewhere", "a fetch that doesn't touch the working copy's change: no update-stale, and an edit made meanwhile stays where it is")
def _(t):
    r = Remote(t, setup=moves_on)
    gate = r.gate("upload-pack")
    r.menu().a.press("f")
    r.arrived(gate)
    t.edit("notes.txt", "MINE\n")
    r.open(gate)
    r.ended()
    r.said("Fetched", "the report")
    r.ran(fetch())
    r.finish()
    r.holds("@", "notes.txt", "MINE\n")
    expect("rev theirs" in r.repo.read("log", "--no-graph", "-r", "main@origin", "-T", "description"), "main@origin hasn't moved")
    expect(not re.search(KEPT, S.message(r.s)), "it says that the edit is elsewhere")


@check("fetch-stale-before", "the folder was stale before the fetch: nothing is fetched or updated, and the app says so")
def _(t):
    r = Remote(t, setup=rewrites)
    r.menu()
    t.edit("shared.txt", "MINE\n")
    r.repo.jj("--ignore-working-copy", "restore", "--from", r.ids["base"][1], "--into", r.ids["under"][1], "root-file:shared.txt")
    r.a.press("f")
    r.said("stale", "a message that the working copy is stale")
    r.quiet(3)
    r.ran()
    expect((t.path / "shared.txt").read_text() == "MINE\n", "the edit is gone")
    r.finish(stale=True)


@check("fetch-refresh-fails", "the history cannot be read after a fetch: the report says both what landed and what failed")
def _(t):
    r = Remote(t, setup=moves_on)
    gate = r.gate("upload-pack")
    r.menu().a.press("f")
    r.arrived(gate)
    r.shim.rule("oplog", "fail", "Error: planted refresh failure\n")
    r.open(gate)
    # The line at the top has no room for all of it; Ctrl+E shows the rest.
    r.a.wait(lambda s: "Fetched origin" in s.lines()[1] and "full error" in s.lines()[1], "the fetch and the failed refresh")
    report = "".join(r.full().split())
    expect("Readingthehistoryagainfailed" in report and "plantedrefreshfailure" in report, "the failed refresh isn't reported")
    r.shim.clear()
    r.ran(fetch())
    expect("rev theirs" in r.repo.read("log", "--no-graph", "-r", "main@origin", "-T", "description"), "the fetch didn't land")
    r.finish()


@check("fetch-other-command", "another command makes the folder stale while the fetch runs: the app doesn't update it, and names the command")
def _(t):
    r = Remote(t, setup=moves_on)
    gate = r.gate("upload-pack")
    r.menu().a.press("f")
    r.arrived(gate)
    t.edit("shared.txt", "MINE\n")
    r.repo.jj("--ignore-working-copy", "restore", "--from", r.ids["base"][1], "--into", r.ids["under"][1], "root-file:shared.txt")
    r.open(gate)
    r.ended()
    expect("update-stale" in r.said("folder could not be checked", "a warning about the folder") + r.full(), "it doesn't name jj workspace update-stale")
    r.ran(fetch())
    expect((t.path / "shared.txt").read_text() == "MINE\n", "the edit is gone")
    r.finish(stale=True)


@check("fetch-update-fails", "update-stale itself fails: it isn't tried again, and the message names it")
def _(t):
    r = Remote(t, setup=rewrites)
    gate = r.gate("upload-pack")
    r.menu().a.press("f")
    r.arrived(gate)
    r.shim.rule("write", "fail", "Error: planted\n")  # the fetch has passed the shim already
    t.edit("shared.txt", "MINE\n")
    r.open(gate)
    r.ended()
    r.said("fetch rewrote", "a message about the folder")
    report = r.full()
    expect("update-stale" in report and "planted" in report and "Fetchedorigin" in report.replace(" ", ""), "the fetch or the failed update is missing from the report")
    r.quiet(12)
    r.ran(fetch(), UPDATE)
    expect((t.path / "shared.txt").read_text() == "MINE\n", "the edit is gone")
    r.finish(stale=True)


@check("fetch-two-workspaces", "a second workspace on the same change: only the app's own folder is updated, and an edit in the other one stays")
def _(t):
    def setup(r):
        rewrites(r)
        r.repo.jj("workspace", "add", "--name", "two", "-r", r.repo.ids()["under"][1], str(t.tmp / "two"))
    r = Remote(t, setup=setup)
    gate = r.gate("upload-pack")
    r.menu().a.press("f")
    r.arrived(gate)
    (t.tmp / "two/shared.txt").write_text("THEIRS\n")
    t.edit("shared.txt", "MINE\n")
    r.open(gate)
    r.ended()
    r.said(KEPT, "the message about the kept edit")
    r.ran(fetch(), UPDATE)
    r.holds_edit(named(r), "shared.txt")
    expect((t.tmp / "two/shared.txt").read_text() == "THEIRS\n", "the edit in the other workspace is gone")
    r.finish()
    r.folder()


@check("fetch-no-looking", "while a fetch runs the app doesn't look at the working copy by itself, whatever the keys, the focus or the time")
def _(t):
    r = Remote(t, setup=rewrites)
    gate = r.gate("upload-pack")
    r.menu().a.press("f")
    r.arrived(gate)
    began = time.time()
    for n in range(24):
        r.a.write(b"\x1b[O")
        r.a.p.pump(0.4)
        r.a.write(b"\x1b[I")
        r.a.press(["j", "k", "ctrl+r", "w", "d", "g", "f", "enter", "u", "e", "n", "l", "r", "ctrl+l"][n % 14])
        r.a.p.pump(0.6)
    t.edit("shared.txt", "MINE\n")
    until = time.time()
    r.open(gate)
    r.ended()
    for run in r.shim.runs("status", "read", "oplog", "preview", "write"):
        expect(not began < run.start < until or {"--ignore-working-copy", "--at-op"} & set(run.args), f"jj {shlex.join(run.args)} looked at the folder")
    r.said(KEPT, "the message about the kept edit")
    r.ran(fetch(), UPDATE)
    r.holds_edit(named(r), "shared.txt")
    r.finish()


# ---- a fetch that doesn't end well

def fails(t, every, key):
    """origin is gone."""
    r = Remote(t, setup=moves_on)
    shutil.move(r.bare(), t.tmp / "away.git")
    r.menu()
    r.outside()
    r.a.press(key)
    if key == "s":
        r.a.p.pump(0.5)
    r.ended()
    r.said("Could not find repository", "git's reason, at once")
    text = r.full()
    expect("Remote operation failed" in text, "no advice")
    if every:
        expect(re.search(r"not fetched: second", text), "it doesn't say that second wasn't fetched")
    r.ran(fetch())
    r.quiet(12)
    expect(not r.shim.runs("preview") and "Review before applying" not in r.s.text(), "it went on to a rebase")
    r.finish()
    shutil.move(t.tmp / "away.git", r.bare())
    r.leave()
    r.menu().a.press("f")
    r.said("Fetched", "the next fetch works")
    r.ran(fetch(), fetch())


check("fetch-fails", "the remote is gone: the reason is shown, nothing is tried again, and the next fetch works")(lambda t: fails(t, False, "f"))
check("fetch-all-fails", "the first of two remotes is gone: the second isn't fetched, and the message says so")(lambda t: fails(t, True, "F"))
check("sync-fails", "the fetch of a sync fails: no rebase is prepared")(lambda t: fails(t, False, "s"))


def cancelled(t, key):
    """Esc while the remote has sent nothing yet."""
    r = Remote(t, setup=rewrites)
    gate = r.gate("upload-pack")
    r.menu().a.press(key)
    r.arrived(gate)
    r.a.p.settle(0.2)
    t.edit("shared.txt", "MINE\n")
    r.outside()
    r.a.write(b"\x1b[27u" * 5)  # all before the app can answer the first
    r.ended()
    expect(S.UNKNOWN.search(r.said("cancelled", "a message that it was cancelled")), "it doesn't say that the result is unknown")
    expect("Fetching from Git remotes:" not in r.full(), "the cancelled fetch still looks busy")
    r.history_read()
    r.ran(fetch())
    w = r.writes()[0]
    expect([s for _, s in w.signals] == [signal.SIGTERM], f"signals: {w.signals}")
    r.quiet(12)
    r.ran(fetch())
    expect(not r.shim.runs("preview") and "Review before applying" not in r.s.text(), "it went on to a rebase")
    expect("under" in r.repo.read("bookmark", "list", "--all-remotes", "-T", 'name ++ "\\n"'), "the fetch landed after all")
    r.repo.jj("status")
    r.holds("@", "shared.txt", "MINE\n")
    r.finish()
    r.folder()


check("fetch-cancel", "Five Esc at once during a fetch: one SIGTERM, a plain message, the history is read again, nothing is retried, the edit stays")(lambda t: cancelled(t, "f"))
check("fetch-all-cancel", "the same during a fetch from all: the next remote isn't fetched")(lambda t: cancelled(t, "F"))
check("sync-cancel", "the same during a sync: no rebase is prepared")(lambda t: cancelled(t, "s"))


def unknown(t, key):
    r = Remote(t, setup=rewrites)
    r.shim.rule("write", "after")
    r.menu().a.press(key)
    r.until(lambda: any(w.held for w in r.writes()), "the fetch never ran")
    r.shim.clear()
    t.edit("shared.txt", "MINE\n")
    return r


def lost(t, key, end):
    r = unknown(t, key)
    if end == "kill":
        os.kill(r.writes()[0].pid, signal.SIGKILL)
    else:
        r.a.press("esc")
    r.until(lambda: r.writes("update-stale") and r.writes("update-stale")[-1].end, "the folder isn't updated")
    r.a.wait(lambda s: not BUSY.search(s.text()), "the app is done", 20)
    text = r.said("unknown" if end == "kill" else "cancelled", "a message about the fetch")
    r.a.hold(lambda s: re.search("unknown", S.message(s), re.I), "the message stays", 12)
    expect("Fetching from Git remotes:" not in r.s.text(), "the stopped fetch still looks busy")
    r.ran(fetch(), UPDATE)
    r.holds_edit(named(r), "shared.txt")
    expect(not r.shim.runs("preview") and "Review before applying" not in r.s.text(), "it went on to a rebase")
    r.finish()
    r.folder()
    expect(re.search(KEPT, text), f"without Esc and ^E it only says {text[text.find('The result'):][:120]!r}, and nothing of the kept edit")


check("fetch-lost", "jj is killed when its fetch has landed: unknown, the folder is updated once, and the edit made meanwhile is found")(lambda t: lost(t, "f", "kill"))
check("fetch-cancel-late", "Esc when the fetch has landed already: the same")(lambda t: lost(t, "f", "esc"))
check("sync-lost", "the same in a sync: no rebase is prepared")(lambda t: lost(t, "s", "kill"))


@check("fetch-deaf", "jj ignores the SIGTERM of a cancelled fetch: SIGKILL after 5 s, and the result is unknown")
def _(t):
    r = Remote(t, setup=rewrites)
    r.shim.rule("write", "deaf before")
    r.menu().a.press("f")
    r.until(lambda: any(w.held for w in r.writes()), "the fetch never started")
    at = time.time()
    r.a.press("esc")
    r.a.wait(lambda s: "Cancelling" in s.text(), "Cancelling…")
    r.a.hold(lambda s: "Cancelling" in s.text(), "Cancelling… for as long as it takes", 4)
    r.said("unknown", "a message that the result is unknown", 10)
    expect(4.5 < time.time() - at < 9, f"it took {time.time() - at:.1f} s")
    expect([s for _, s in r.writes()[0].signals] == [signal.SIGTERM], f"signals: {r.writes()[0].signals}")
    expect(not Path(f"/proc/{r.writes()[0].pid}").exists(), "jj still runs")
    r.shim.clear()
    r.quiet(6)
    r.ran(fetch())
    r.finish()


@check("fetch-quit", "Ctrl-C while a fetch runs: the app waits for it, and says which commit has the edit made meanwhile")
def _(t):
    r = Remote(t, setup=rewrites)
    gate = r.gate("upload-pack")
    r.menu().a.press("f")
    r.arrived(gate)
    t.edit("shared.txt", "MINE\n")
    r.a.press("ctrl+c")
    r.a.p.pump(3)
    expect(r.a.p.alive() and not r.writes()[0].end, "the app or its fetch has ended")
    expect("Esc" in r.s.text(), "it doesn't say that Esc would have cancelled")
    r.open(gate)
    expect(r.a.p.wait(15) == 0, f"exit status {r.a.p.status}")
    r.a.restored()
    r.ran(fetch(), UPDATE)
    text = "".join(r.s.text().split())
    other = [c for _, c, _ in r.repo.order() if c in text]
    expect(len(other) == 1, f"it named {other or 'no commit'}")
    r.holds_edit(other[0], "shared.txt")
    r.finish()
    t.nothing_left()


@check("fetch-timeout", "a fetch that takes over 10 minutes: SIGTERM then and not before, unknown, not retried", slow=True)
def _(t):
    r = Remote(t, setup=rewrites)
    gate = r.gate("upload-pack")
    r.menu().a.press("f")
    r.arrived(gate)
    at = time.time()
    r.until(lambda: r.writes()[0].end, "the fetch wasn't ended", 640)
    expect(598 < time.time() - at < 612, f"it was ended after {time.time() - at:.0f} s")
    expect([s for _, s in r.writes()[0].signals] == [signal.SIGTERM], f"signals: {r.writes()[0].signals}")
    r.said("unknown", "a message that the result is unknown")
    r.quiet(12)
    r.ran(fetch())
    r.finish()


# ---- pushes

def hold_key(r, key, seconds, kitty):
    """A key that stays down: the terminal repeats it every 30 ms."""
    r.a.log.append(f"[{key!r} held for {seconds} s]")
    code = {"\r": 13}.get(key) or ord(key)
    end, first = time.time() + seconds, True
    while time.time() < end:
        r.a.p.send(f"\x1b[{code};1:{1 if first else 2}u" if kitty else key)
        r.a.p.pump(0.5 if first else 0.03)
        first = False
    if kitty:
        r.a.p.send(f"\x1b[{code};1:3u")


def pushes_once(t, key, kitty, slow):
    r = Remote(t)
    before = r.refs()
    gate = r.gate("receive-pack") if slow else None
    r.menu("F2")
    expect("Push fwd" in r.s.text(), "the menu doesn't offer to push fwd")
    hold_key(r, key, 2.5, kitty)
    if slow:
        r.arrived(gate)
        r.a.press(*"gpgp", "enter", "enter", interval=0.05)
        r.open(gate)
    r.ended()
    hold_key(r, key, 1.5, kitty)
    r.quiet(2)
    r.ran(push("fwd"))
    expect(r.refs() == {**before, "fwd": r.ids["F2"][1]}, f"origin has {r.refs()}")
    r.finish()


for _name, _key in (("p", "p"), ("enter", "\r")):
    for _kitty in (True, False):
        for _slow in (False, True):
            check(f"push-held-{_name}-{'kitty' if _kitty else 'plain'}-{'slow' if _slow else 'fast'}",
                  f"{_name} held down in the Git menu ({'a terminal that says so' if _kitty else 'a terminal that only repeats it'}), {'and more keys while the push runs' if _slow else 'a quick push'}: one push")(
                lambda t, k=_key, y=_kitty, s=_slow: pushes_once(t, k, y, s))


@check("push-twice", "g p twice, after each other: two presses, and the second push finds nothing to do")
def _(t):
    r = Remote(t)
    for n in (1, 2):
        r.menu("F2").a.press("p")
        r.ended()
        expect(len(r.writes("push")) == n, f"{len(r.writes('push'))} pushes after {n} presses")
    r.finish()


@check("push-naming-held", "Enter held down from the menu into the suggested name doesn't publish")
def _(t):
    r = Remote(t)
    before = r.refs()
    r.repo.jj("bookmark", "delete", "under")
    r.a.wait(lambda s: not re.search(r"\[under[^@]", s.text()), "the graph has no bookmark under", 40)
    r.menu("under")
    expect("Name a bookmark here" in r.s.text(), "the menu doesn't ask for a name")
    hold_key(r, "\r", 3, False)
    r.a.wait(lambda s: "Bookmark to push to origin" in s.text(), "the name is asked for")
    r.quiet(1)
    r.ran()
    expect(r.refs() == before, "origin changed")
    r.finish()


STOPS = {"back": ("F1", "backward"), "across": ("S2", "sideways"), "dead": (None, "delet")}


def to_review(r, name):
    """Up to the review of a push that takes something away on the remote."""
    at, word = STOPS[name]
    if at:
        r.menu(at).a.press("p")
    else:
        r.list("origin", "Push bookmark", name)
    r.review()
    expect(re.search(word, r.s.text(), re.I) and "Warning" in r.s.text(), f"the review doesn't warn that it goes {word}")


def stops(t, name):
    r = Remote(t)
    before = r.refs()
    to_review(r, name)
    r.ran()
    r.a.press("esc")
    r.a.p.pump(1)
    r.ran()
    expect(r.refs() == before, "origin changed without an Enter in the review")
    r.leave()
    to_review(r, name)
    r.a.press("enter", "enter", "enter")
    r.ended()
    r.quiet(1)
    r.ran(push(name))
    after = {k: v for k, v in before.items() if k != name} | ({name: r.ids[STOPS[name][0]][1]} if STOPS[name][0] else {})
    expect(r.refs() == after, f"origin has {r.refs()}")
    r.finish()


def runs_into(t, name):
    """Enter or p held down from the menu into the review."""
    r = Remote(t)
    before = r.refs()
    r.menu(STOPS[name][0])
    hold_key(r, "\r", 4, False)
    r.a.wait(lambda s: "Review before applying" in s.text(), "the review")
    r.quiet(1)
    r.ran()
    expect(r.refs() == before, "origin changed")
    r.finish()


for _name, (_, _word) in STOPS.items():
    check(f"push-review-{_name}", f"a push that {'deletes the bookmark on the remote' if _name == 'dead' else f'moves the remote bookmark {_word}'}: a review with a warning, Esc sends nothing, Enter once")(lambda t, n=_name: stops(t, n))
    if _name != "dead":
        check(f"push-review-held-{_name}", f"Enter held down from the menu into that review ({_word}) doesn't push")(lambda t, n=_name: runs_into(t, n))


def push_cancelled(t, late):
    r = Remote(t)
    before = r.refs()
    gate = r.gate("receive-pack", then="after" if late else None)
    r.menu("F2").a.press("p")
    r.arrived(gate)
    r.a.p.settle(0.2)
    r.outside()
    r.a.write(b"\x1b[27u" * 5)  # all before the app can answer the first
    r.ended()
    expect(S.UNKNOWN.search(r.said("cancelled", "a message that it was cancelled")), "it doesn't say that the result is unknown")
    r.leave()
    r.history_read()
    expect(re.search("fetch to check", r.full()), "it doesn't say how to find out")
    r.quiet(12)
    r.ran(push("fwd"))
    w = r.writes()[0]
    expect([s for _, s in w.signals] == [signal.SIGTERM], f"signals: {w.signals}")
    r.open(gate)  # nothing may be left to go on
    r.a.p.pump(1)
    expect(r.refs() == ({**before, "fwd": r.ids["F2"][1]} if late else before), f"origin has {r.refs()}")
    r.finish()


check("push-cancel", "Five Esc at once before the push has landed: one SIGTERM, origin is as before, unknown, not retried")(lambda t: push_cancelled(t, False))
check("push-cancel-late", "Esc when origin has the new target already, but git isn't done: unknown, and how to check")(lambda t: push_cancelled(t, True))


@check("push-rejected", "the remote's hook refuses the push: its reason is shown, and nothing is tried again")
def _(t):
    r = Remote(t)
    before = r.refs()
    hook = r.bare() / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho planted refusal >&2\nexit 1\n")
    hook.chmod(0o755)
    r.menu("F2").a.press("p")
    r.ended()
    r.a.p.pump(1)
    text = S.message(r.s)
    expect("planted refusal" in r.full(), "the hook's reason isn't shown")
    r.quiet(12)
    r.ran(push("fwd"))
    expect(r.refs() == before, "origin changed")
    r.finish()
    expect("Error:" in text and re.search("fail|reject|refus", text, re.I), "without Esc and ^E it doesn't say that the push failed")


# ---- something changes between preparing and applying

def leased(r):
    git(r.bare(), "update-ref", "refs/heads/back", "refs/next/theirs")


CHANGES = {
    "url": ("the remote gets another URL", lambda r: r.repo.jj("git", "remote", "set-url", "origin", str(r.bare("second"))), "Remote configuration changed"),
    "gone": ("the remote is removed", lambda r: r.repo.read("git", "remote", "remove", "origin"), "changed since"),
    "operation": ("another command changes the repository", lambda r: r.outside(), "Repository changed since"),
    "edit": ("a file is edited", lambda r: r.t.edit("x.txt", "MINE\n"), "Repository changed since"),
}


def changed_review(t, what):
    r = Remote(t)
    before, other = r.refs(), r.refs("second")
    to_review(r, "back")
    CHANGES[what][1](r)
    r.a.press("enter")
    r.said(CHANGES[what][2], "it is refused")
    r.quiet(3)
    r.ran()
    expect((r.refs(), r.refs("second")) == (before, other), "a remote changed")
    r.finish()


for _name, (_what, _, _) in CHANGES.items():
    check(f"push-changed-{_name}", f"{_what} while the review of a push is open: Enter is refused and nothing is sent")(lambda t, n=_name: changed_review(t, n))


@check("push-lease", "the remote's bookmark moves while the review is open: git refuses the push, the other commit stays there")
def _(t):
    r = Remote(t)
    to_review(r, "back")
    leased(r)
    now = r.refs()
    r.a.press("enter")
    r.ended()
    r.said("fail|reject|unexpected|refus", "a message that it failed")
    r.quiet(3)
    r.ran(push("back"))
    expect(r.refs() == now, "the push went over somebody else's commit")
    r.finish()


def between(t, key, name, change, wanted):
    """Applied at once, with no review: the change comes after the action was prepared, when apply takes its first look."""
    r = Remote(t, setup=rewrites)
    before, other = r.refs(), r.refs("second")
    r.menu(name)
    count = len(r.shim.runs("status"))
    r.shim.rule("status", "slow", "1.5")
    r.a.press(key)
    r.until(lambda: len(r.shim.runs("status")) >= count + 2, "apply never looked at the repository")
    change(r)
    r.said(wanted, "it is refused")
    r.shim.clear()
    r.quiet(3)
    r.ran()
    expect((r.refs(), r.refs("second")) == (before, other), "a remote changed")
    r.finish()


for _tag, _key, _on in (("fetch", "f", "X"), ("fetch-all", "F", "X"), ("sync", "s", "X"), ("push", "p", "F2")):
    for _name in ("url", "operation"):
        check(f"between-{_tag}-{_name}", f"{CHANGES[_name][0]} between preparing and applying ({_tag}): refused, nothing runs")(
            lambda t, k=_key, o=_on, n=_name: between(t, k, o, CHANGES[n][1], CHANGES[n][2]))


@check("fetch-all-listed", "a remote is added while the Git menu is open: fetch all is refused, since the menu didn't name it")
def _(t):
    r = Remote(t)
    r.menu()
    r.repo.jj("git", "remote", "add", "third", str(r.bare("second")))
    r.a.press("F")
    r.said("Remote configuration changed", "it is refused")
    r.quiet(2)
    r.ran()
    r.finish()


# ---- sync

def moved_trunk(r):
    rewrites(r)
    moves_on(r)


def synced(t):
    r = Remote(t, setup=moved_trunk)
    r.menu().a.press("s")
    r.review(25)
    expect("Skipping the rebase keeps the fetch" in r.s.text(), "the review doesn't say what Esc does")
    r.ran(fetch(), UPDATE)
    return r


def on_trunk(r):
    return r.repo.read("log", "--no-graph", "-r", "@-", "-T", "description").strip() == "rev theirs"


@check("sync-skip", "Esc in the review after a sync's fetch: nothing is rebased, the fetch stays, and the app says so")
def _(t):
    r = synced(t)
    ops = r.repo.ops()
    r.a.press("esc")
    r.said("Skipped the rebase", "it says that the rebase was skipped")
    r.quiet(3)
    r.ran(fetch(), UPDATE)
    expect(r.repo.ops() == ops, "a new operation")
    expect(not on_trunk(r) and r.repo.read("log", "--no-graph", "-r", "main@origin", "-T", "description").strip() == "rev theirs", "it was rebased, or the fetch is gone")
    r.finish()
    r.folder()


@check("sync-apply", "Enter, three times, in that review: one rebase onto trunk()")
def _(t):
    r = synced(t)
    ids = r.repo.ids()
    source = f"exactly({ids['X'][1]} & ::visible_heads(), 1)"
    target = f"exactly({ids['theirs'][1]} & ::visible_heads(), 1)"
    r.a.press("enter", "enter", "enter")
    r.until(lambda: r.writes("rebase"), "no rebase")
    r.ended()
    r.quiet(2)
    r.ran(fetch(), UPDATE, re.escape(shlex.join(["rebase", "--source", source, "--onto", target])))
    expect(on_trunk(r), "it isn't on trunk")
    r.finish()
    r.folder()


@check("sync-held", "Enter held down from the menu's sync into its review rebases nothing")
def _(t):
    r = Remote(t, setup=moved_trunk)
    r.menu()
    for _ in range(12):
        if re.search(r"│ ▶ s ", r.s.text()):
            break
        r.a.press("j")
        r.a.p.settle(0.1)
    expect(re.search(r"│ ▶ s ", r.s.text()), "sync isn't selected")
    hold_key(r, "\r", 6, False)
    r.review(20)
    r.quiet(1)
    r.ran(fetch(), UPDATE)
    expect(not on_trunk(r), "it was rebased")
    r.finish()


@check("sync-edit", "an edit made during a sync's fetch: it stops there, and says where the edit is and that nothing was rebased")
def _(t):
    r = Remote(t, setup=moved_trunk)
    gate = r.gate("upload-pack")
    r.menu().a.press("s")
    r.arrived(gate)
    t.edit("shared.txt", "MINE\n")
    r.open(gate)
    r.ended()
    r.said(KEPT, "the message about the kept edit")
    r.a.hold(lambda s: re.search(KEPT, S.message(s)) and "Review before applying" not in s.text(), "it stays, and no review opens", 12)
    expect("not rebased" in r.full(), "it doesn't say that the stack wasn't rebased")
    r.ran(fetch(), UPDATE)
    expect(not r.shim.runs("preview"), "it went on to a rebase")
    r.holds_edit(named(r), "shared.txt")
    r.finish()
    r.folder()


# ---- local bookmarks and deletion on a remote

BOOKMARKS = {
    "new": None, "set": None, "backward": None, "move": "Move bookmark", "rename": "Rename bookmark",
    "delete": "Delete bookmark", "delete-push": "Delete bookmark",
    "track": "Track fwd@origin", "untrack": "Untrack fwd@origin",
}


def bookmark_review(r, action):
    """Return the exact commands expected after the next Enter. B with a new name has no review."""
    a = r.a
    if action in ("new", "set", "backward"):
        r.goto("X" if action == "set" else "F1")
        a.press("B")
        a.wait(lambda s: "Set bookmark" in s.text(), "the bookmark field")
        a.write("fresh" if action == "new" else "fwd")
        if action == "new":
            return [f"""bookmark create --revision {r.ids['F1'][1]} -- '"fresh"'"""]
        a.press("enter")
    else:
        a.press("b")
        a.wait(lambda s: "─ Bookmarks ─" in s.text(), "the bookmark browser")
        r.choose("fwd", BOOKMARKS[action])
        if action == "move":
            a.wait(lambda s: "Bookmark target" in s.text(), "the destination list")
            a.press("/")
            a.write(r.ids["X"][1])
            a.wait(lambda s: "▶ " + r.ids["X"][0][:8] in s.text(), "X as the target")
            a.p.pump(0.8)
            a.press("enter")
        if action == "rename":
            a.wait(lambda s: "New bookmark name" in s.text(), "the rename field")
            a.write("-renamed")
            a.p.pump(0.8)
            a.press("enter")
    r.review()
    a.wait(lambda s: "fwd" in s.text(), "the review names the bookmark")
    if action in ("backward", "set", "move"):
        target = r.ids["F1" if action == "backward" else "X"][1]
        expect(target[:12] in r.s.text(), "the reviewed target differs")
        return [f"""bookmark set --allow-backwards --revision {target} -- '"fwd"'"""]
    if action == "rename":
        expect("fwd-renamed" in r.s.text(), "the new name isn't shown")
        return ["""bookmark rename -- '"fwd"' '"fwd-renamed"'"""]
    if action in ("track", "untrack"):
        return [f"""bookmark {action} --remote 'exact:"origin"' -- 'exact:"fwd"'"""]
    commands = ["""bookmark delete -- 'exact:"fwd"'"""]
    if action == "delete-push":
        a.press("r")
        a.wait(lambda s: "keep it on origin" in s.text(), "deletion on origin included")
        r.review()
        commands.append(push("fwd"))
    return commands


def bookmark_state(r):
    """Local targets and tracking relationships, excluding the colocated Git mirror."""
    template = """if(!remote || stringify(remote) != "git", name ++ " " ++ if(remote, stringify(remote), "-") ++ " " ++ if(remote, stringify(tracked), added_targets.filter(|c| c).map(|c| c.commit_id()).join(",")) ++ "\\n")"""
    return {(name, remote): value for name, remote, value in
            (line.split(" ", 2) for line in r.repo.read("bookmark", "list", "--all-remotes", "-T", template).splitlines()) if value}


def check_pins(r, reviewed):
    """These fixtures make one operation per write, including the simulated lost replies."""
    writes = r.writes()
    ops = r.repo.read("op", "log", "--no-graph", "--limit", str(len(writes) + 1), "-T",
                      'id ++ " " ++ parents.map(|p| p.id()).join(",") ++ "\n"').splitlines()
    chain = [line.split() for line in reversed(ops)]
    expect(len(chain) == len(writes) + 1 and chain[0][0] == reviewed, "unexpected operations since review")
    missing = []
    for w, previous, current in zip(writes, chain, chain[1:]):
        expect(current[1:] == [previous[0]], "a step isn't a direct child of the preceding operation")
        args = w.args
        if "bookmark" in args and "--ignore-working-copy" not in args:
            missing.append(f"expected --ignore-working-copy in {shlex.join(args)}")
        if args.count("--at-op") != 1 or args[args.index("--at-op") + 1] != previous[0]:
            missing.append(f"expected --at-op {previous[0]} in {shlex.join(args)}")
    expect(not missing, "; ".join(missing))


def publish_pins(t, advance):
    def setup(r):
        if advance:
            r.repo.jj("bookmark", "create", "seed-pin", "-r", r.repo.ids()["F1"][1])
    r = Remote(t, setup=setup)
    before, other, disk = r.refs(), r.refs("second"), r.repo.contents()
    r.menu("F2").a.press("n")
    r.a.wait(lambda s: "Bookmark to push to origin" in s.text(), "the publish field")
    r.a.press("ctrl+u")
    r.a.write("seed-pin")
    r.a.wait(lambda s: "› seed-pin" in s.text(), "the name to publish")
    r.a.p.pump(0.8)
    reviewed = r.repo.ops()[0]
    r.a.press("enter")
    r.until(lambda: len(r.writes()) >= 3, "publish didn't reach the push")
    r.ended()
    target = r.ids["F2"][1]
    verb = "set --allow-backwards" if advance else "create"
    r.ran(f"""bookmark {verb} --revision {target} -- '"seed-pin"'""",
          """bookmark track --remote 'exact:"origin"' -- 'exact:"seed-pin"'""", push("seed-pin"))
    expect(r.refs() == before | {"seed-pin": target} and r.refs("second") == other, "unexpected remote refs")
    expect(r.repo.contents() == disk, "publish changed files on disk")
    check_pins(r, reviewed)
    r.finish()


check("publish-pin-create", "create, track and push each use the preceding operation")(lambda t: publish_pins(t, False))
check("publish-pin-advance", "advance, track and push each use the preceding operation")(lambda t: publish_pins(t, True))


@check("bookmark-delete-two-pins", "local deletion and each of two pushes use the preceding operation")
def _(t):
    def setup(r):
        r.repo.jj("bookmark", "track", "fwd", "--remote", "second")
        r.repo.jj("git", "push", "--remote", "second", "--bookmark", "fwd")
    r = Remote(t, setup=setup)
    refs, other, disk = r.refs(), r.refs("second"), r.repo.contents()
    del refs["fwd"], other["fwd"]
    commands = bookmark_review(r, "delete-push")
    expect("keep it on origin, second" in r.s.text(), "the review doesn't include both remotes")
    reviewed = r.repo.ops()[0]
    r.a.press("enter")
    r.until(lambda: len(r.writes()) >= 3, "deletion didn't reach both pushes")
    r.ended()
    r.ran(*commands, push("fwd", "second"))
    expect((r.refs(), r.refs("second")) == (refs, other), "unexpected remote refs")
    expect(r.repo.contents() == disk, "deletion changed files on disk")
    check_pins(r, reviewed)
    r.finish()


def bookmark_write(t, action, outcome):
    def setup(r):
        if action == "track":
            r.repo.jj("bookmark", "untrack", "fwd", "--remote", "origin")
    r = Remote(t, setup=setup)
    disk, refs, other = r.repo.contents(), r.refs(), r.refs("second")
    expected = bookmark_state(r)
    commands = bookmark_review(r, action)
    reviewed = r.repo.ops()[0]
    r.ran()
    if outcome == "stale":
        if action == "new":
            # The second status is the check at apply, after the immediate prepare.
            count = len(r.shim.runs("status"))
            r.shim.rule("status", "slow", "1.5")
            r.a.press("enter")
            r.until(lambda: len(r.shim.runs("status")) >= count + 2, "apply didn't check the operation")
        r.repo.jj("--ignore-working-copy", "bookmark", "create", "elsewhere", "-r", r.ids["S2"][1])
        expected["elsewhere", "-"] = r.ids["S2"][1]
        if action != "new":
            r.a.press("enter")
        r.said("changed since", "another operation stops the write")
        commands = []
    else:
        if outcome == "unknown":
            r.shim.rule("write", "die")  # the first write lands, but jj dies before reporting it
            commands = commands[:1]
        if outcome == "push-unknown":
            r.shim.rule("write", "after")
        r.a.press("enter", "enter", "enter")
        if outcome == "push-unknown":
            r.until(lambda: any(w.held for w in r.writes("delete")), "the deletion never landed")
            r.shim.rule("write", "die")
            r.shim.go()
        if outcome in ("unknown", "push-unknown"):
            r.said("unknown", "the result is unknown")
        else:
            r.until(lambda: len(r.writes()) >= len(commands), "missing bookmark write")
            r.ended()
        if action == "new":
            expected["fresh", "-"] = r.ids["F1"][1]
        elif action in ("backward", "set", "move"):
            expected["fwd", "-"] = r.ids["F1" if action == "backward" else "X"][1]
        elif action == "rename":
            expected["fwd-renamed", "-"] = expected.pop(("fwd", "-"))
            expected["fwd-renamed", "origin"] = "true"
        elif action.startswith("delete"):
            del expected["fwd", "-"]
            if len(commands) == 2:
                del refs["fwd"]
                del expected["fwd", "origin"]
        else:
            expected["fwd", "origin"] = "true" if action == "track" else "false"
    r.quiet(2)
    r.ran(*commands)
    expect((r.refs(), r.refs("second")) == (refs, other), "unexpected remote refs")
    if commands:
        check_pins(r, reviewed)
    got = bookmark_state(r)
    expect(got == expected, f"unexpected bookmark changes: {got.items() ^ expected.items()}")
    expect(r.repo.contents() == disk, "bookmark write changed files on disk")
    r.finish()


@check("bookmark-delete-push-lost", "the remote deletion landed but its result was lost: unknown and no retry")
def _(t):
    bookmark_write(t, "delete-push", "push-unknown")


for _action in BOOKMARKS:
    for _outcome, _expect in (("once", "three Enters apply once"), ("stale", "another operation stops it"),
                              ("unknown", "a lost result is reported as unknown and never retried")):
        check(f"bookmark-{_action}-{_outcome}", f"{_action}: {_expect}; no file changes")(
            lambda t, a=_action, o=_outcome: bookmark_write(t, a, o))


# ---- passwords

def hidden(t, url, works):
    def setup(r):
        t.env["GIT_ALLOW_PROTOCOL"] = "ssh" if works else "file"  # never contact the HTTP addresses
        address = url.format(path=r.bare())
        if works:  # ssh, but on this machine: ssh's place is taken by a script that runs git's command
            ssh = t.tmp / "ssh"
            ssh.write_text('#!/bin/sh\nfor last; do :; done\nexec sh -c "$last"\n')
            ssh.chmod(0o755)
            r.config("core.sshCommand", str(ssh))
            r.config("ssh.variant", "simple")
        r.repo.jj("git", "remote", "set-url", "origin", address)
        rewrites(r)
    r = Remote(t, setup=setup)
    r.list()
    expect("127.0.0.1" in r.s.text(), "the list of remotes doesn't show the URL at all")
    r.leave()
    r.list("origin", "Push bookmark", "dead")
    r.review()
    expect("127.0.0.1" in r.s.text(), "the review doesn't show the URL")
    r.a.press("enter")
    r.ended()
    expect(("dead" in r.refs()) != works, "the deletion wasn't pushed" if works else "the deletion was pushed")
    r.full()
    if works:
        shutil.move(r.bare(), t.tmp / "away.git")  # now git fails, and names what it was given
    for key in ("f", "F", "s"):
        n = len(r.writes("fetch"))
        r.menu().a.press(key)
        r.until(lambda: len(r.writes("fetch")) > n, "no fetch")
        r.ended()
        r.secret()
        r.full()
        r.secret()
        r.leave()
    # An undo's review shows the command that made the last operation.
    r.repo.jj("git", "remote", "add", "third", url.format(path="/nowhere"))
    r.a.press("ctrl+r")
    r.a.p.settle(1)
    r.a.press("u")
    r.a.wait(lambda s: "remote add" in s.text(), "the undo's review")
    expect("127.0.0.1" in r.s.text(), "the undo's review doesn't show the URL")
    r.a.press("esc")
    r.finish()


for _name, _url, _works in (("password", f"https://me:{SECRET}@127.0.0.1:1/repo.git", False), ("token", f"https://{SECRET}@127.0.0.1:1/repo.git", False),
                            ("ssh", f"ssh://me:{SECRET}@127.0.0.1{{path}}", True)):
    check(f"password-{_name}", f"the remote is {_url}: the password is never on screen, in lists, reviews, reports, errors or an undo's review")(
        lambda t, u=_url, w=_works: hidden(t, u, w))


if __name__ == "__main__":
    sys.exit(S.main())
