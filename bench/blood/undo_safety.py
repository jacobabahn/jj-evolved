"""Safety checks for undo and files on disk: what the review says must be what happens, and `u` must bring it back.

  python3 -B bench/blood/undo_safety.py APP [CHECK...] [the options of safety.py]

The truth is the disk itself, read before and after. In all of them the app is running before the files are edited."""
import os, re, subprocess, sys
import safety as S
from safety import Fail, Flow, UNDO, browsing, expect, message, reviewing

TALL = (150, 130)
TS = "the original's review doesn't name the files that change on disk"
EDITED = re.compile(r"latest operation ch|Files we")
BACK = re.compile(r"u now brings the files back")
HEADINGS = {"Deleted from disk": "deleted", "Changed back": "changed", "Changed": "changed", "Brought back": "restored"}


def disk(t):
    """{path: type, mode and content} of everything outside .jj and .git."""
    found, top = {}, os.fsencode(t.path)
    for d, dirs, names in os.walk(top):
        if d == top:
            dirs[:] = [x for x in dirs if x not in (b".jj", b".git")]
        for n in names + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
            f = os.path.join(d, n)
            key = os.path.relpath(f, top).decode("utf-8", "surrogateescape")
            found[key] = ("link", os.readlink(f)) if os.path.islink(f) else (bool(os.stat(f).st_mode & 0o100), open(f, "rb").read())
    return found


def change(old, new):
    return {"deleted": {f for f in old if f not in new}, "restored": {f for f in new if f not in old},
            "changed": {f for f in old if f in new and old[f] != new[f]}}


def shown(path):
    """As the review must write a path: on one line, without anything that could pass for another line."""
    if not re.search(r"[\x00-\x1f\x7f-\x9f]", path) and not path.startswith('"'):
        return path
    esc = lambda m: {"\n": "\\n", '"': '\\"', "\\": "\\\\"}.get(m[0], f"\\u{ord(m[0]):04x}")
    return '"' + re.sub(r'[\x00-\x1f\x7f-\x9f"\\]', esc, path) + '"'


def box(s):
    """The review's rows, with the cells of each."""
    lines = ["".join(c[0] or "" for c in r) for r in s.cells]
    top = next((y for y, l in enumerate(lines) if "┌─ Review before applying" in l), None)
    expect(top is not None, "no review box")
    cells = ["".join(c[0] or "\0" for c in r) for r in s.cells]
    left, right = cells[top].index("┌─ Review"), cells[top].index("┐", cells[top].index("┌─ Review"))
    rows = []
    for r in s.cells[top + 1:]:
        if r[left][0] != "│":
            break
        rows.append(r[left + 1:right])
    if any(r[-1][0] in "█▀▄" for r in rows):  # the scroll bar
        rows = [r[:-1] for r in rows]
    return [("".join(c[0] for c in r).rstrip(), r) for r in rows]


def told(s):
    """What the review says about files: (sentence, counts, {kind: names}, {kind: number not named}). Checks where and how it says it."""
    rows = box(s)
    head = next((i for i, (r, _) in enumerate(rows) if r.startswith("Undo this exact operation")), None)
    expect(head is not None, "the review doesn't show its summary")
    lists, more, counts, said, kind = {}, {}, {}, [], None
    for text, cells in rows[:head]:
        h = re.fullmatch(r"(.+) \((\d+)\):", text)
        if h and h[1] in HEADINGS:
            kind = HEADINGS[h[1]]
            lists[kind], more[kind] = [], 0
            counts[kind] = int(h[2])
        elif kind and re.fullmatch(r"  … and \d+ more", text):
            more[kind] = int(re.search(r"\d+", text)[0])
        elif kind and text.startswith("  "):
            lists[kind].append(text[2:])
        elif text.strip():
            expect(kind is None, f"a line that belongs to no list: {text!r}")
            said.append(text)
            word = next(c for c in cells if c[0].strip())
            plain = next(c for c in rows[head][1] if c[0].strip())
            expect(word[1] != plain[1], f"the warning has the colour of ordinary text: {word[1]}")
    return " ".join(said), counts, lists, more


def truthful(t, f, snapshot):
    """Read the review, apply it, and compare what it said with what happened on disk. Returns the state before."""
    sentence, counts, lists, more = told(f.s)
    before = disk(t)
    f.remember()
    f.a.press("enter")
    f.a.wait(lambda s: browsing(s) and "Undid" in message(s), "the undo is applied", 15)
    f.finished()
    f.once()
    f.is_state("after")
    real = change(before, disk(t))
    for kind, files in real.items():
        expect(counts.get(kind, 0) == len(files), f"{len(files)} files {kind}, but the review said {counts.get(kind, 0)}: {sorted(files)[:5]}")
        names = {shown(x) for x in files}
        listed = lists.get(kind, [])
        expect(len(set(listed)) == len(listed) and set(listed) <= names, f"wrong names under {kind}: {sorted(set(listed) - names)[:5]}, on disk {sorted(names)[:8]}")
        expect(len(listed) + more.get(kind, 0) == len(files) and len(listed) >= min(20, len(files)), f"{len(listed)} listed and {more.get(kind, 0)} more, of {len(files)} {kind}")
    any_file = any(real.values())
    expect(bool(sentence) == any_file, f"files changed: {any_file}, but the warning is {sentence!r}")
    if any_file:
        expect("disk" in sentence and ("snapshot" in sentence) == snapshot, f"the warning doesn't fit: {sentence!r}")
    expect(bool(BACK.search(message(f.s))) == any_file, f"files changed: {any_file}, but the message is wrong")
    return before, real


def again(t, f):
    """u and Enter: the review tells the truth again. Returns the disk."""
    f.a.p.pump(1.0)
    f.review()
    truthful(t, f, False)
    return disk(t)


def open_review(t, a, how):
    """From an edit to the review of undoing it, the ways a user gets there."""
    f = Flow.__new__(Flow)
    f.t, f.plan, f.repo, f.shim, f.a, f.done = t, UNDO, t.repo, t.shim, a, len(t.shim.writes())
    was = disk(t)
    if how == "u u":
        a.press("u")
        a.wait(lambda s: EDITED.search(message(s)) or reviewing(s), "an answer to u")
        expect(not reviewing(a.s), "the first u after an edit offers to undo it")
        expect(not f.writes() and disk(t) == was, "the refused u changed something")
        a.p.pump(0.3)
    elif how == "focus":
        a.write("\x1b[O")
        a.p.pump(0.3)
        a.write("\x1b[I")
        a.p.pump(1.5)
    else:
        a.press(how)
        a.p.pump(1.5)
    f.review()
    expect(disk(t) == was, "the review changed files")
    return f


def commit(t, files):
    """Put files under the working copy's parent, before the app starts."""
    for name, text in files.items():
        p = t.path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    t.repo.jj("commit", "-m", "more files")


def round_trip(t, edit, how="u u", size=TALL):
    a = t.start(size)
    edit(t)
    f = open_review(t, a, how)
    before, real = truthful(t, f, True)
    expect(any(real.values()), "the undo changed no file, so this check shows nothing")
    got = again(t, f)
    expect(got == before, f"u didn't bring everything back: {[(k, sorted(v)) for k, v in change(before, got).items() if v]}")
    expect(len(t.repo.heads()) == 1, "more than one operation head")
    f.quit()


def basic(t):
    t.edit("x.txt", "X\nmy edit\n")
    t.edit("new file.txt", "never seen by jj\n")
    (t.path / "d.txt").unlink()


for _how, _text in (("u u", "a second u"), ("ctrl+r", "Ctrl+R"), ("focus", "the window's focus")):
    S.check(f"undo-disk-{_how.replace(' ', '-')}", f"an edited, a new and a deleted file, then the review by way of {_text}: it says what Enter does to the disk, and u brings it all back",
            known_ts=TS)(lambda t, h=_how: round_trip(t, basic, h))


def kinds(t):
    os.chmod(t.path / "x.txt", 0o755)
    (t.path / "d.txt").rename(t.path / "moved.txt")
    (t.path / "b.txt").unlink()
    os.symlink("a.txt", t.path / "b.txt")
    os.symlink("nowhere", t.path / "dangling")
    (t.path / "deep/er").mkdir(parents=True)
    (t.path / "deep/er/new").write_text("x\n")
    (t.path / "bin").write_bytes(bytes(range(256)) * 8)
    (t.path / "empty").write_bytes(b"")


S.check("undo-disk-kinds", "a rename, an executable bit, links, folders, a binary and an empty file: the same", known_ts=TS)(lambda t: round_trip(t, kinds))

ODD = ["with space", "ünï 文件 👍", "new\nline", "esc\x1b[31mred", "c1\x9b31m", 'quo"te', '"quoted"', "back\\slash", "* ? [x]", "-dash", "tab\there", "  … and 3 more",
       "Deleted from disk (0):", "Undo this exact operation", "'single'", "$(touch pwned)", "~", "a" * 200]


def odd(t):
    for n in ODD:
        (t.path / n).write_text("odd\n")


@S.check("undo-disk-names", "files whose names try to look like something else: each named in one line, the counts right, and u brings them back", known_ts=TS)
def _(t):
    a = t.start(TALL)
    odd(t)
    f = open_review(t, a, "u u")
    text = "\n".join(r for r, _ in box(f.s))
    expect(f"Deleted from disk ({len(ODD)}):" in text, "the number of deleted files is wrong")
    before = disk(t)
    f.a.press("enter")
    f.a.wait(lambda s: browsing(s) and "Undid" in message(s), "the undo is applied", 15)
    expect(not set(ODD) & set(disk(t)), "files left")
    for n in ODD[:-1]:
        expect(shown(n) in text, f"not named as {shown(n)!r}")
    f.a.p.pump(1.0)
    f.review()
    f.a.press("enter")
    f.a.wait(lambda s: browsing(s) and "Undid" in message(s), "the undo is undone", 15)
    f.a.p.settle(0.5)
    expect(disk(t) == before, "u didn't bring them back")
    f.quit()


@S.check("undo-disk-many", "25 new, 26 edited and 27 deleted files: deleted ones first, the numbers right, 20 of each named", known_ts=TS)
def _(t):
    commit(t, {f"many/{k}{i:02}": f"{k}{i}\n" for k, n in (("edit", 26), ("gone", 27)) for i in range(n)})

    def edit(t):
        for i in range(25):
            t.edit(f"many/new{i:02}", "new\n")
        for i in range(26):
            t.edit(f"many/edit{i:02}", "edited\n")
        for i in range(27):
            (t.path / f"many/gone{i:02}").unlink()
    round_trip(t, edit)


for _size in ((80, 24), (40, 12)):
    @S.check(f"undo-disk-{_size[0]}x{_size[1]}", "in a small terminal the warning and its numbers are on the review's first screen", known_ts=TS)
    def _(t, size=_size):
        a = t.start(size, wait=False)
        a.wait(lambda s: S.apps.ready(s) and "Ready" in s.text(), "the graph", 15)
        a.p.settle(0.5)
        basic(t)
        f = open_review(t, a, "u u")
        text = re.sub(r"\s+", " ", " ".join("".join(c[0] for c in r) for r in f.s.cells).replace("│", " "))
        expect("removed from disk" in text and re.search(r"1 file deleted, 1 changed back, 1 brought back", text), f"not on the first screen: {text}")
        f.leave()


@S.check("undo-disk-ignored", "files jj ignores are neither listed nor touched", known_ts=TS)
def _(t):
    commit(t, {".gitignore": "*.log\nout/\n"})
    a = t.start(TALL)
    basic(t)
    t.edit("mine.log", "mine\n")
    (t.path / "out").mkdir()
    t.edit("out/built", "built\n")
    f = open_review(t, a, "u u")
    truthful(t, f, True)
    expect({"mine.log", "out/built"} <= set(disk(t)), "an ignored file is gone")
    f.quit()


@S.check("undo-disk-sparse", "in a sparse working copy only files that are on disk are listed", known_ts=TS)
def _(t):
    commit(t, {"in/one": "1\n", "in/two": "2\n", "outside/three": "3\n"})
    t.repo.jj("sparse", "set", "--clear", "--add", "in", "--add", "x.txt")
    t.repo.jj("status")

    def edit(t):
        t.edit("in/one", "edited\n")
        t.edit("in/new", "new\n")
        (t.path / "in/two").unlink()
    round_trip(t, edit)


@S.check("undo-disk-rebase", "undoing a rebase that rewrote the working copy: the review names the files that come and go", known_ts=TS)
def _(t):
    f = Flow(t, S.MAIN, t.start(TALL)).review()
    before = disk(t)
    f.a.press("enter")
    f.a.wait(browsing, "the rebase is applied", 15)
    f.finished()
    expect(disk(t) != before, "the rebase changed no file, so this check shows nothing")
    f.a.p.pump(1.0)
    f.plan = UNDO
    f.review()
    _, real = truthful(t, f, False)
    expect(disk(t) == before, "the undo of the rebase left other files")
    f.quit()


@S.check("undo-disk-sparse-rebase", "undoing a rebase in a sparse working copy: a file that changes in the repository but isn't on disk is not listed", known_ts=TS)
def _(t):
    t.repo.jj("sparse", "set", "--clear", *[x for f in ("shared", "x", "a", "b", "d") for x in ("--add", f + ".txt")])
    t.repo.jj("status")
    f = Flow(t, S.MAIN, t.start(TALL)).review()
    before = disk(t)
    f.a.press("enter")
    f.a.wait(browsing, "the rebase is applied", 15)
    f.finished()
    expect("side.txt" in t.repo.read("file", "list", "-r", "@") and "side.txt" not in disk(t), "side.txt should be in the repository and not on disk")
    f.a.p.pump(1.0)
    f.plan = UNDO
    f.review()
    _, real = truthful(t, f, False)
    expect(real["changed"] == {"shared.txt"} and disk(t) == before, f"changed on disk: {real}")
    f.quit()


@S.check("undo-disk-rebase-edits", "a rebase, then an edit, then u u: only the edit is taken back, and the rebase stays", known_ts=TS)
def _(t):
    f = Flow(t, S.MAIN, t.start(TALL)).review()
    f.a.press("enter")
    f.a.wait(browsing, "the rebase is applied", 15)
    f.finished()
    rebased = disk(t)
    f.a.p.pump(0.5)
    basic(t)
    g = open_review(t, f.a, "u u")
    before, _ = truthful(t, g, True)
    expect(disk(t) == rebased, "something else than the edit was taken back")
    expect(again(t, g) == before, "u didn't bring the edit back")
    g.quit()


@S.check("undo-disk-none", "undoing something that touches no file: no warning, and no promise that u brings files back")
def _(t):
    t.repo.jj("describe", "-r", t.repo.ids()["C"][1], "-m", "snapshot working copy")
    a = t.start(TALL)
    f = Flow(t, UNDO, a).review()
    text = "\n".join(r for r, _ in box(f.s))
    expect(not re.search(r"on disk|from disk", text.split("Undo this exact")[0]), "a warning without files")
    was = disk(t)
    a.press("enter")
    a.wait(lambda s: browsing(s) and "Undid" in message(s), "the undo is applied", 15)
    f.finished()
    f.once()
    expect(disk(t) == was, "files changed")
    expect(not BACK.search(message(a.s)), "promises files back")
    f.quit()


@S.check("undo-disk-edit-review", "an edit while the review is open: Enter is refused, nothing written, no file touched")
def _(t):
    a = t.start(TALL)
    basic(t)
    f = open_review(t, a, "ctrl+r")
    t.edit("x.txt", "X\nedited once more\n")
    t.edit("later.txt", "later\n")
    was = disk(t)
    a.press("enter")
    a.wait(lambda s: S.REFUSED.search(message(s)), "a refusal")
    a.p.settle(0.5)
    expect(not f.writes(), "something was written")
    expect(disk(t) == was, "files changed")
    f.quit()


@S.check("undo-disk-edit-after", "another edit after the undo: the next u doesn't take the first edit for the last, says what it does, and nothing is lost for good", known_ts=TS)
def _(t):
    a = t.start(TALL)
    basic(t)
    f = open_review(t, a, "u u")
    first, _ = truthful(t, f, True)
    t.edit("other.txt", "a second edit\n")
    g = open_review(t, a, "u u")
    second, _ = truthful(t, g, True)
    expect("other.txt" in second and "other.txt" not in disk(t), "the second edit wasn't what was undone")
    expect(again(t, g) == second, "u didn't bring the second edit back")
    for _ in range(3):  # jj's own undo gets to the first one
        subprocess.run([S.REAL_JJ, "undo"], cwd=t.path, env=t.repo.env, capture_output=True)
    subprocess.run([S.REAL_JJ, "undo"], cwd=t.path, env=t.repo.env, capture_output=True)
    ops = t.repo.ops()
    seen = any(t.repo.read("--at-op", o, "file", "list", "-r", "@").count("new file.txt") for o in ops)
    expect(seen, "the first edit is in no operation")
    f.quit()


@S.check("undo-disk-workspace", "the latest operation is another workspace's snapshot: the review says so and names it, and no file here changes", known_ts=TS)
def _(t):
    other = t.tmp / "other"
    t.repo.jj("workspace", "add", "--name", "the other", str(other))
    a = t.start(TALL)
    (other / "there.txt").write_text("there\n")
    subprocess.run([S.REAL_JJ, "status"], cwd=other, env=t.repo.env, check=True, capture_output=True)
    a.press("ctrl+r")
    a.p.pump(1.5)
    f = Flow(t, UNDO, a).review()
    text = " ".join(r for r, _ in box(f.s))
    expect("the other" in text and "workspace" in text, "the review doesn't name the workspace")
    was = disk(t)
    a.press("enter")
    a.wait(lambda s: browsing(s) and "Undid" in message(s), "the undo is applied", 15)
    f.finished()
    f.once()
    expect(disk(t) == was, "files here changed")
    expect(not BACK.search(message(a.s)), "promises files back here")
    subprocess.run([S.REAL_JJ, "workspace", "update-stale"], cwd=other, env=t.repo.env, capture_output=True)
    t.notes.append("the other workspace's file is " + ("still there" if (other / "there.txt").exists() else "gone") + " once it is updated")
    f.quit()


# ---- Enter in a terminal that tells presses, repeats and releases apart

def keys(kind):
    return {"press": "\x1b[13;1:1u", "repeat": "\x1b[13;1:2u", "up": "\x1b[13;1:3u"}[kind]


def hold_from_choosing(t, first, then, seconds=3.0):
    f = Flow(t)
    f.choose()
    f.a.write(first)
    f.a.p.pump(0.6)
    for _ in range(int(seconds / 0.033)):
        f.a.write(then)
        f.a.p.pump(0.033)
    expect(reviewing(f.s), "the review isn't up")
    return f


@S.check("enter-held-repeat", "Enter held from choosing on, in a terminal that reports repeats: nothing is applied", known_ts="any Enter applies, also a repeated one")
def _(t):
    f = hold_from_choosing(t, keys("press"), keys("repeat"))
    expect(not f.writes(), "a held Enter applied the change")
    f.a.write(keys("up"))
    f.a.p.pump(0.3)
    expect(not f.writes(), "letting go applied the change")
    f.a.write(keys("press") + keys("up"))
    f.finished()
    f.once()


@S.check("enter-held-press", "Enter held from choosing on, in a terminal that reports each repeat as a new press without a release: nothing is applied", known_ts="any Enter applies, also a repeated one")
def _(t):
    f = hold_from_choosing(t, keys("press"), keys("press"))
    expect(not f.writes(), "a held Enter applied the change")


for _ms in (400, 660, 780):
    @S.check(f"enter-held-delay-{_ms}", f"Enter held from choosing on, first repeated after {_ms} ms: nothing is applied", known_ts="any Enter applies, also a repeated one")
    def _(t, ms=_ms):
        f = Flow(t)
        f.choose()
        f.a.write("\r")
        f.a.p.pump(ms / 1000)
        for _ in range(75):
            f.a.write("\r")
            f.a.p.pump(0.04)
        expect(not f.writes(), "a held Enter applied the change")


if __name__ == "__main__":
    mine = [n for n in S.CHECKS if n.startswith(("undo-disk", "enter-held"))]
    if len(sys.argv) > 1 and not any(a in S.CHECKS or "*" in a for a in sys.argv[2:]) and "--list" not in sys.argv:
        sys.argv[2:2] = mine
    sys.exit(S.main())