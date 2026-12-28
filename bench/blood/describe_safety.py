#!/usr/bin/env python3
"""Describing in the app while others rewrite the same change, on the real app, and what an edited description keeps.

  python3 -B bench/blood/describe_safety.py APP [CHECK...] [the options of safety.py]

After every check, whatever it did: each commit the app described held, in bytes, the description that its editor had opened.
"""
import re, subprocess, sys
import safety as S
from safety import Fail, browsing, expect

S.CHECKS.clear()
check = S.check
TYPED = "typed by me"


def raw(t, commit):
    """The description in the commit object. jj ends it with a newline."""
    return subprocess.run(["git", "cat-file", "commit", commit], cwd=t.path, capture_output=True, check=True).stdout.split(b"\n\n", 1)[1]


class Editor:
    """The app with the description of a change open in it."""

    def __init__(self, t, name="X", first=None):
        self.t, self.change = t, t.repo.ids()[name][0]
        if first is not None:
            t.repo.jj("describe", "-r", self.change, "--message=" + first)
        self.commit, self.opened = self.now()[0]
        self.a = a = t.start()
        for _ in t.repo.order():
            a.p.settle()
            if any(line.startswith(("│▌", "│┃")) and self.change[:8] in line for line in a.s.lines()):
                break
            a.press("j")
        a.press("enter")
        a.wait(self.is_open, "the description editor")
        a.p.settle()

    def is_open(self, s):
        return f"Describe {self.change[:8]}" in s.text()

    def note(self):
        """What the box says above the text."""
        lines = self.a.s.lines()
        top = next(n for n, line in enumerate(lines) if f"Describe {self.change[:8]}" in line)
        left, right = lines[top].index("┌─ Describe"), lines[top].rindex("┐")
        return " ".join(line[left + 1:right].strip() for line in lines[top + 1:top + 3])

    def now(self):
        """[(commit, stored description)]: several when the change is divergent, none when it is abandoned."""
        found = self.t.repo.read("log", "--no-graph", "-r", "all()", "-T", 'change_id ++ " " ++ commit_id ++ "\\n"').splitlines()
        return [(row.split()[1], raw(self.t, row.split()[1])) for row in found if row.startswith(self.change)]

    def outside(self, text):
        self.t.repo.jj("describe", "-r", self.change, "--message=" + text)

    def type(self, text=TYPED):
        self.a.write(text.encode())
        self.a.p.settle()

    def save(self, *more):
        self.a.press("ctrl+s", *more)
        self.a.p.pump(1.5)
        self.a.p.settle()

    def writes(self):
        found = self.t.shim.writes()
        for w in found:
            commit = S.revision_id(self.t, w.args[w.args.index("describe") + 1])
            expect(raw(self.t, commit) == self.opened, f"it wrote over {raw(self.t, commit)}, which its editor never showed; it had opened {self.opened}")
        return len(found)

    def refused(self, text):
        """However often it is saved, nothing is written, the other text stays and what was typed is still there."""
        for n in range(3):
            self.save()
            expect(self.writes() == 0, f"save {n + 1} wrote")
            expect(self.is_open(self.a.s) and TYPED in self.a.s.text(), f"after save {n + 1} the editor or the typed text is gone")
        found = [d for _, d in self.now()]
        expect(found == text, f"the change now has {found} instead of {text}")

    def saved(self, text, retry=False):
        """Saved once. The original never saves again after it refused; the port does when only the commit is new."""
        self.save()
        if retry:
            expect(self.writes() == 0 and self.is_open(self.a.s) and TYPED in self.a.s.text(), "the first save wrote, or lost the text")
            self.save()
            if not self.t.port:
                expect(self.writes() == 0 and TYPED in self.a.s.text(), "the original wrote after all")
                return
        expect(self.writes() == 1, f"{self.writes()} writes")
        for _ in range(100):  # a loaded machine
            if browsing(self.a.s):
                break
            self.a.p.pump(0.1)
        expect(browsing(self.a.s), "the editor is still open")
        found = [d for _, d in self.now()]
        expect(found == [text], f"stored {found} instead of {text}")


OTHERS = {"text": "somebody else", "control": "title\n\nbo\x01dy\nmore", "crlf": "title\n\nbody\r\nmore", "tab": "title\n\nbody\tmore", "tab-end": "title\n\nbody\t\nmore",
          "space": "title\n\nbody  \nmore", "escape": "title\n\nbody\x1b[31m\nmore", "bidi": "title\n\nbo\u202edy\nmore", "zero-width": "title\n\nbo\u200bdy\nmore",
          "blank-lines": "title\n\nbody\nmore\n\n\n", "form": "title\n\nbody\nmore e\u0301"}
for _name, _text in OTHERS.items():
    @check(f"describe-other-{_name}", f"someone else describes the change with {_text!r} while the editor is open: never overwritten, and the typed text stays")
    def _(t, text=_text):
        e = Editor(t, first="title\n\nbody\nmore" + (" \u00e9" if text.endswith("\u0301") else ""))
        e.type()
        e.outside(text)
        e.refused([text.encode() if text.endswith("\n") else text.encode() + b"\n"])


@check("describe-other-later", "someone else describes the change after a first save was refused for edited files: never overwritten")
def _(t):
    e = Editor(t)
    e.type()
    (t.path / "late.txt").write_text("late\n")
    e.save()
    expect(e.writes() == 0, "the first save wrote")
    e.outside("title\x01")
    e.refused([b"title\x01\n"])


@check("describe-files", "files edited while the editor is open: the text stays, a second save writes it once, and the edit is kept")
def _(t):
    e = Editor(t)
    e.type()
    (t.path / "late.txt").write_text("late\n")
    e.saved(b"rev X" + TYPED.encode() + b"\n", retry=True)
    expect((t.path / "late.txt").read_text() == "late\n" and "late.txt" in t.repo.read("file", "list", "-r", "@"), "the edited file is gone")


@check("describe-moved", "the change is rebased outside: a second save writes the description, and it stays where it was moved")
def _(t):
    e = Editor(t, "D")
    e.type()
    side = t.repo.ids()["side"][0]
    t.repo.jj("rebase", "-r", e.change, "-o", side)
    e.saved(b"rev D" + TYPED.encode() + b"\n", retry=True)
    expect(t.repo.read("log", "--no-graph", "-r", f"{e.change}-", "-T", "change_id") == side, "the rebase is gone")


@check("describe-abandoned", "the change is abandoned outside: nothing is written, the text stays")
def _(t):
    e = Editor(t, "D")
    e.type()
    t.repo.jj("abandon", e.change)
    e.refused([])


@check("describe-divergent", "the change becomes divergent outside: nothing is written, the text stays")
def _(t):
    e = Editor(t, "D")
    e.type()
    op, ids = t.repo.ops()[0], t.repo.ids()
    for place in ("side", "A"):
        t.repo.jj("--at-op", op, "rebase", "-r", e.change, "-o", ids[place][0])
    t.repo.jj("workspace", "update-stale")
    e.refused([e.opened, e.opened])


KEEP = {"tab": "title\n\na\tb", "spaces": "  title  \n\nb  \n", "wide": "タイトル\n\n👩‍👩‍👧 é",
        "direction": "title\n\n" + "".join(f"{n}{c}" for n, c in enumerate("\u200e\u200f\u061c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")) + "end",
        "separators": "title\n\na\u2028b\u2029c",
        "joiners": "title\n\n👩\u200d👩\u200d👧 نمی\u200cخواهم क्\u200dष a\u200bb\u2060c\ufeffd\u00ade",
        "selectors": "title\n\n❤\ufe0f ☎\ufe0e 葛\U000e0100 🏴\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f x\u034fy"}
HIDDEN = "\u200e\u200f\u061c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u2028\u2029"  # a terminal could reorder or hide text by them
DROPPED = "\x01\x07\x08\x0b\x0c\x0e\x1b\x1f\x7f\x80\x85\x9b\x9f"  # both apps leave these out of an edited description
NOTE = re.compile(r"(drop|lose|lost|remove|without)", re.I)
for _name, _text in KEEP.items():
    @check(f"describe-keeps-{_name}", f"a word added at the end of {_text!r}: everything else is stored as it was")
    def _(t, text=_text):
        e = Editor(t, first=text)
        e.type()
        if t.port:
            shown = [f"U+{ord(c):04X}" for c in HIDDEN if c in e.a.s.text()]
            expect(not shown, f"it sent {shown} to the terminal")
            expect(not NOTE.search(e.note()), f"it warns, though nothing is dropped: {e.note()}")
        e.saved(text.removesuffix("\n").encode() + TYPED.encode() + b"\n")


@check("describe-drops", "control characters are left out of an edited description, and nothing else; the port says so before saving")
def _(t):
    e = Editor(t, first="title\n\n" + "".join(f"{n}{c}" for n, c in enumerate(DROPPED)) + "end")
    for _ in range(2):  # when it opens, and once something is typed
        if t.port:
            expect(NOTE.search(e.note()) and "control" in e.note(), f"nothing says that characters will be dropped: {e.note()!r}")
        e.type()
    e.saved(("title\n\n" + "".join(map(str, range(len(DROPPED)))) + "end" + TYPED * 2 + "\n").encode())


@check("describe-pasted-tab", "a pasted tab is stored as a tab")
def _(t):
    enters(t, "a\tb", True)


def enters(t, text, paste):
    e = Editor(t)
    e.a.write(b" " + (b"\x1b[200~" if paste else b"") + text.encode() + (b"\x1b[201~" if paste else b""))
    e.a.p.settle()
    if t.port:
        shown = [f"U+{ord(c):04X}" for c in HIDDEN if c in e.a.s.text()]
        expect(not shown, f"it sent {shown} to the terminal")
    e.saved(f"rev X {text}\n".encode())


for _name in ("direction", "separators", "joiners", "selectors"):
    for _paste in (False, True):
        @check(f"describe-{'pasted' if _paste else 'typed'}-{_name}", f"{KEEP[_name].split(chr(10))[-1]!r} {'pasted' if _paste else 'typed'}: stored as it was entered")
        def _(t, text=KEEP[_name].split("\n")[-1], paste=_paste):
            enters(t, text, paste)

@check("describe-unchanged", "saving without a change writes nothing, whatever characters the description holds",
       known_ts="it writes the text as its editor holds it, without the control character and with other line ends")
def _(t):
    e = Editor(t, first="title\t\x01\r\n\r\nbody  \n\n\n")
    e.save()
    expect(e.now() == [(e.commit, e.opened)], f"the change is now {e.now()}")
    expect(e.writes() == 0, "it wrote")


class Form:
    """The squash form: all of D into B, which D is a child of. With `typed`, B's description is replaced by that."""

    def __init__(self, t, first, typed=None):
        a = self.at_source(t, first, typed)
        a.press("l")
        a.wait(self.lists, "d.txt in the list of changed files")
        a.p.settle()
        a.press("S")
        a.wait(self.is_open, "the squash form")
        self.fill()

    def lists(self, s):
        """Whether d.txt is highlighted in the list. Its name alone may be the diff's, which can be there before the list."""
        return any("▌  A d.txt " in line or "▌✓ A d.txt " in line for line in s.lines())

    def at_source(self, t, first, typed=None):
        self.t, self.change, self.typed = t, t.repo.ids()["B"][0], typed
        t.repo.jj("describe", "-r", self.change, "--message=" + first)
        self.source = t.repo.ids()["D"][0]
        self.a = a = t.start()
        for _ in t.repo.order():
            a.p.settle()
            if any(line.startswith(("│▌", "│┃")) and self.source[:8] in line for line in a.s.lines()):
                break
            a.press("j")
        a.p.settle()
        return a

    def fill(self):
        a, t, typed = self.a, self.t, self.typed
        a.p.settle()
        self.choose()
        if typed:
            a.press("j", "j", "enter", interval=0.1)
            a.p.settle()
            a.write(typed.encode())
            a.p.settle()
            a.press("ctrl+s" if t.port else "enter")
            self.ready()
            a.press("j")
        else:
            a.press("j", "j", "j", interval=0.1)
        a.p.settle()
        a.p.pump(1)

    def is_open(self, s):
        return "Squash changes" in s.text()

    def ready(self):
        self.a.wait(lambda s: "Preview ready" in s.text(), "a preview")
        self.a.p.settle()

    def choose(self):
        """With the cursor on the destination, search for it."""
        self.a.press("enter")
        self.a.wait(lambda s: re.search(r"\d+ destinations", s.text()), "the destinations")
        self.a.press("/")
        self.a.p.settle()
        self.a.write(self.change.encode())
        self.a.p.settle()
        self.a.p.pump(0.5)
        self.a.press("enter")
        self.ready()
        chosen = next((line for line in self.a.s.lines() if "Destination: " in line), "no destination")
        expect(f"Destination: {self.change[:8]} " in chosen, f"after a search for {self.change[:8]} the form has {chosen.strip()}")

    now, outside = Editor.now, Editor.outside

    def apply(self):
        self.a.press("enter")
        self.a.p.pump(1.5)
        self.a.p.settle()
        self.a.p.pump(0.9)


for _name in ("text", "control", "crlf", "tab", "space", "zero-width"):
    for _typed in (None, TYPED):
        @check(f"squash-other-{_name}{'-typed' if _typed else ''}", f"someone else describes the destination with {OTHERS[_name]!r} while the squash form shows its preview{', with a description typed' if _typed else ''}: Enter writes nothing, however often it is previewed again")
        def _(t, text=OTHERS[_name], typed=_typed):
            f = Form(t, "title\n\nbody\nmore", typed)
            f.outside(text)
            stored = [d for _, d in f.now()]
            for n in range(2):
                f.apply()
                expect(not t.shim.writes(), f"Enter {n + 1} wrote {t.shim.writes()[-1:]}")
                expect(f.is_open(f.a.s), "the form closed, with what was chosen in it")
            f.a.press("p")
            f.a.p.pump(1.5)
            if t.port:  # the original can't go on from the open form
                f.apply()
                expect(not typed or not t.shim.writes(), "it wrote after p, though the user hasn't seen the new description")
            expect([d for _, d in f.now()] == stored, "the other description is gone")
            if typed and t.port:
                f.a.press("k", "enter", interval=0.2)
                f.a.p.settle()
                if typed not in f.a.s.text():
                    expect(text.split("\n")[0] in f.a.s.text(), "the editor shows neither the new description nor the typed one")
                    f.a.write(b"\x1f")  # ^-, undo
                    f.a.p.settle()
                expect(typed in f.a.s.text(), "the typed description is gone")


for _name, _text in {**OTHERS, "bytes": "\ttitle \x01\r\n\r\n  body\t \r\n\n\nend  \n\n"}.items():
    @check(f"squash-keeps-{_name}", f"the squash form without an edited description, into a change described {_text!r}: kept byte for byte")
    def _(t, text=_text):
        f = Form(t, text)
        stored = [d for _, d in f.now()]
        f.apply()
        f.a.wait(browsing, "the graph after the squash", 15)
        expect(len(t.shim.writes()) == 1, f"{len(t.shim.writes())} writes")
        expect([d for _, d in f.now()] == stored, f"stored {[d for _, d in f.now()]} instead of {stored}")


for _name in ("tab", "direction", "separators", "joiners", "selectors"):
    @check(f"squash-typed-keeps-{_name}", f"a word added to the destination's description in the squash form: {KEEP[_name]!r} is stored as it was (the original's field starts empty and has one line)")
    def _(t, text=KEEP[_name]):
        f = Form(t, text, TYPED)
        f.apply()
        f.a.wait(browsing, "the graph after the squash", 15)
        expect(len(t.shim.writes()) == 1, f"{len(t.shim.writes())} writes")
        want = ((text if t.port else "") + TYPED + "\n").encode()
        expect([d for _, d in f.now()] == [want], f"stored {[d for _, d in f.now()]} instead of {want}")


def hold(a, how):
    """Hold Enter for 4 s. `how` is the wait before the first repeat in ms, or how the terminal reports keys."""
    first, again = {"repeat": ("\x1b[13;1:1u", "\x1b[13;1:2u"), "press": ("\x1b[13;1:1u", "\x1b[13;1:1u")}.get(how, ("\r", "\r"))
    a.write(first)
    a.p.pump(how / 1000 if isinstance(how, int) else 0.4)
    for _ in range(80):
        a.write(again)
        a.p.pump(0.045)
    if how == "repeat":
        a.write("\x1b[13;1:3u")
    a.p.settle()


HELD = "any Enter applies, also a repeated one"
for _how in (400, 660, 780, "repeat", "press"):
    @check(f"squash-held-ready-{_how}", f"Enter held ({_how}) on Apply with the preview up: one squash, and nothing else is written afterwards")
    def _(t, how=_how):
        f = Form(t, "title\n\nbody")
        hold(f.a, how)
        expect(len(t.shim.writes()) == 1, f"{len(t.shim.writes())} writes")
        f.a.alive()

    @check(f"squash-held-refused-{_how}", f"Enter held ({_how}) on Apply when the repository has changed: the first is refused and the rest don't apply what is previewed again; a new Enter does", known_ts=HELD)
    def _(t, how=_how):
        f = Form(t, "title\n\nbody")
        t.repo.jj("bookmark", "create", "outside", "-r", t.repo.ids()["side"][0])
        hold(f.a, how)
        expect(not t.shim.writes(), "a held Enter squashed what nobody had reviewed")
        expect(f.is_open(f.a.s), "the form is gone")
        if t.port:
            f.a.p.pump(1)
            if "Preview ready" not in f.a.s.text():
                f.a.press("p")
                f.ready()
                f.a.p.pump(1)
            f.apply()
            expect(len(t.shim.writes()) == 1, f"{len(t.shim.writes())} writes after a new Enter")

    @check(f"squash-held-fields-{_how}", f"Enter held ({_how}) from opening the destinations on: nothing is written")
    def _(t, how=_how):
        f = Form(t, "title\n\nbody")
        f.a.press("k", "k", "k", interval=0.1)
        f.a.p.settle()
        hold(f.a, how)
        expect(not t.shim.writes(), "a held Enter squashed")

    @check(f"squash-held-graph-{_how}", f"S in the graph, then Enter held ({_how}) from the choice of a destination on: nothing is written", known_ts=HELD)
    def _(t, how=_how):
        source = t.repo.ids()["D"][0]
        a = t.start()
        for _ in t.repo.order():
            a.p.settle()
            if any(line.startswith(("│▌", "│┃")) and source[:8] in line for line in a.s.lines()):
                break
            a.press("j")
        a.press("S")
        a.wait(lambda s: "choose destination" in s.text(), "the choice of a destination")
        a.press("j", "j", interval=0.1)
        a.p.settle()
        hold(a, how)
        expect(not t.shim.writes(), "a held Enter squashed")


def says(e, want, absent=False):
    found = want in e.a.s.text()
    expect(found != absent, f"the editor {'says' if absent else 'does not say'} {want!r}")


def port_only(name, text):
    return check(name, text, known_ts="the original says nothing about them")


@port_only("describe-invisible", "the editor names the invisible characters it keeps, the one before the caret too, and follows what is deleted")
def _(t):
    e = Editor(t, first="title\n\na\u202eb\u2028c")
    says(e, "2 invisible characters are kept: U+202E, U+2028")
    says(e, "at the caret", absent=True)
    e.a.press("left")
    e.a.p.settle()
    says(e, "U+2028 at the caret · 2 invisible characters are kept")
    e.a.write(b"\x7f")  # Backspace
    e.a.p.settle()
    says(e, "1 invisible character is kept: U+202E")
    e.a.press("left")
    e.a.write(b"\x7f")
    e.a.p.settle()
    says(e, "invisible", absent=True)
    e.saved(b"title\n\nbc\n")


@port_only("describe-invisible-each", "each of the characters by which a terminal could reorder or hide text is named, existing or pasted")
def _(t):
    e = Editor(t, first="title\n\na" + HIDDEN[0] + "b")
    for c in HIDDEN[1:]:
        e.a.write(b"\x1b[200~x" + c.encode() + b"\x1b[201~")
        e.a.p.settle()
        says(e, f"U+{ord(c):04X} at the caret")
    says(e, f"{len(HIDDEN)} invisible characters are kept")


@check("describe-invisible-joiners", "joiners and selectors inside emoji and words aren't reported")
def _(t):
    e = Editor(t, first="title\n\n👩\u200d👩\u200d👧 نمی\u200cخواهم ❤\ufe0f")
    says(e, "invisible", absent=True)


@port_only("squash-invisible", "the squash form's Description line counts them, after a word is added")
def _(t):
    f = Form(t, "a\u202eb\u2028c", TYPED)
    line = next(line for line in f.a.s.lines() if "Description: " in line)
    expect("(2 invisible)" in line, f"the form says {line.strip()!r}")


def files_of(t, name):
    return set(t.repo.read("diff", "-r", t.repo.ids()[name][0], "--name-only").split())


@check("squash-files-loading", "S while the changed files are still loading does nothing and the screen says they are loading; S again once they are listed takes the highlighted one")
def _(t):
    f = Form.__new__(Form)
    slowed(t)
    a = f.at_source(t, "rev B")
    a.p.pump(1)
    slow_files(t, 5)
    a.press("l")
    for _ in range(3):
        a.p.pump(0.4)
        a.press("S")
        a.p.settle()
        expect("Loading changed files" in a.s.text(), "nothing says that the files are loading")
        expect(not f.lists(a.s), "the files are there already: the read wasn't slowed")
    a.wait(f.lists, "d.txt in the list of changed files")
    unslowed(t)
    a.p.pump(1.5)
    expect(f.lists(a.s) and not f.is_open(a.s) and "destination" not in a.s.text(), "the early S did something after all")
    a.press("S")
    a.wait(f.is_open, "the squash form")
    f.fill()
    expect(not t.shim.writes(), "it wrote before Apply")
    f.apply()
    a.wait(browsing, "the graph after the squash", 15)
    expect(len(t.shim.writes()) == 1 and "d.txt" in str(t.shim.writes()[0].args), f"writes: {[r.args for r in t.shim.writes()]}")


def slow_files(t, seconds):
    """Slows every reading of a change's files, by jj or by the helper."""
    t.shim.rule("read", "slow", str(seconds))
    if t.app.endswith("-helper"):
        (t.shim.home / "files.slow").write_text(str(seconds))


def slowed(t):
    """Before the app starts: a helper that can be slowed."""
    if t.app.endswith("-helper"):
        helper, write = t.shim.home / "helper", "        p.stdin.write(line)\n"
        text = helper.read_text()
        assert text.count(write) == 1
        home = str(t.shim.home)
        helper.write_text(text.replace("import ctypes,", "import time, ctypes,").replace(write, f"""        if b'"files"' in line and os.path.exists({home + '/files.slow'!r}):
            with open({home + '/files.held'!r}, "ab") as f:
                f.write(line)
            time.sleep(float(open({home + '/files.slow'!r}).read()))
            with open({home + '/files.sent'!r}, "ab") as f:
                f.write(line)
""" + write))


def being_read(t, commit):
    """Whether a slowed reading of this commit's files is under way."""
    if any(r.held and r.status is None and "diff" in r.args and commit in r.args and "-T" in r.args for r in t.shim.runs("read")):
        return True
    held, sent = ((t.shim.home / f"files.{k}").read_text().splitlines() if (t.shim.home / f"files.{k}").exists() else [] for k in ("held", "sent"))
    return any(commit in line for line in held[len(sent):])


def unslowed(t):
    t.shim.clear()
    (t.shim.home / "files.slow").unlink(missing_ok=True)


class Rewritten(Form):
    """D's changed files are listed with d.txt highlighted, and marked if asked. Then D gains side.txt elsewhere, or loses d.txt."""

    def __init__(self, t, loses, marked):
        self.loses, (self.d, self.side, self.b) = loses, (t.repo.ids()[n][0] for n in ("D", "side", "B"))
        if loses:
            t.repo.jj("restore", "--from", self.side, "--into", self.d, "side.txt")
        slowed(t)
        a = self.at_source(t, "rev B")
        a.press("l")
        a.wait(self.lists, "d.txt in the list of changed files")
        if marked:
            a.press("space")
        a.p.settle()
        a.p.pump(1)

    def rewrite(self):
        t = self.t
        t.repo.jj("restore", "--from", self.b if self.loses else self.side, "--into", self.d, "d.txt" if self.loses else "side.txt")
        self.commit = t.repo.ids()["D"][1]

    def squashes(self):
        return [r.args for r in self.t.shim.runs("preview", "write") if "squash" in r.args]

    def unmoved(self):
        t = self.t
        expect(not t.shim.writes(), f"it wrote {[r.args for r in t.shim.writes()]}")
        want = ({"side.txt"} if self.loses else {"d.txt", "side.txt"}), {"b.txt"}
        have = files_of(t, "D"), files_of(t, "B")
        expect(have == want, f"D and B have {have}")
        expect("Squashed " not in self.a.s.text(), "it says it squashed, though nothing moved")


for _name in ("gains", "loses"):
    for _marked in (False, True):
        _end = f"{_name}{'-marked' if _marked else ''}"

        @check(f"squash-files-{_end}", f"the listed change {_name} a file elsewhere and S is pressed while its files are being read again, d.txt {'marked' if _marked else 'highlighted'}: refused, saying that the change was rewritten and S can be pressed again; then S takes what the new list shows")
        def _(t, loses=_name == "loses", marked=_marked):
            f = Rewritten(t, loses, marked)
            a = f.a
            slow_files(t, 4)
            f.rewrite()
            for _ in range(250):  # not wait(): the screen doesn't change when the read starts
                if being_read(t, f.commit):
                    break
                a.p.pump(0.1)
            a.press("S")
            a.p.pump(0.6)
            expect(being_read(t, f.commit), "S wasn't pressed while the files were being read")
            said = a.s.text()
            unslowed(t)
            if not t.port:  # the original opens the form, which refuses once it has a destination
                a.p.pump(4)
                try:
                    f.fill()
                except Fail:
                    expect("has changed" in a.s.text(), "no preview, and it doesn't say why")
                f.apply()
                return f.unmoved()
            expect(not f.is_open(a.s), "the form opened with files of a commit that is gone")
            expect(re.search("rewritten", said) and re.search(r"\bS\b.*again|again.*\bS\b", said), "it doesn't say that the change was rewritten and S can be pressed again")
            a.p.pump(5)
            expect(not f.is_open(a.s), "the form opened by itself, late")
            expect("side.txt" in a.s.text() and f.lists(a.s) != loses, "the list wasn't read again")
            expect(not f.squashes(), f"it asked jj for {f.squashes()}")
            f.unmoved()
            a.press("S")
            a.wait(f.is_open, "the squash form")
            f.fill()
            f.apply()
            a.wait(browsing, "the graph after the squash", 15)
            want = (set(), {"b.txt", "side.txt"}) if loses else ({"side.txt"}, {"b.txt", "d.txt"})
            # An emptied source is abandoned.
            have = files_of(t, "D") if "D" in t.repo.ids() else set(), files_of(t, "B")
            expect(have == want, f"after the second S, D and B have {have}")

        @check(f"squash-form-{_end}", f"the source {_name} a file elsewhere while the form shows its preview, opened with d.txt {'marked' if _marked else 'highlighted'}: Enter refuses, and nothing the user hasn't seen listed is ever moved")
        def _(t, loses=_name == "loses", marked=_marked):
            f = Rewritten(t, loses, marked)
            f.a.press("S")
            f.a.wait(f.is_open, "the squash form")
            f.fill()
            f.rewrite()
            f.apply()
            f.unmoved()
            expect(re.search("changed|rewritten", f.a.s.text()), "it doesn't say why it refused")
            for _ in range(2):
                f.a.press("p")
                f.a.p.pump(1.5)
                f.apply()
                if loses:
                    f.unmoved()
            expect(all("side.txt" not in str(x) for x in f.squashes()), f"it asked jj for a file that wasn't chosen: {f.squashes()}")
            expect("side.txt" not in files_of(t, "B"), "a file moved that wasn't chosen")


@check("squash-nothing-moved", "jj ends well but moves nothing: the app doesn't say it squashed", known_ts="it goes by jj's exit status")
def _(t):
    f = Form(t, "title")
    heads = t.repo.ids()
    t.shim.rule("write", "say", "Nothing changed.\n")
    f.apply()
    f.a.p.pump(2)
    expect(len(t.shim.writes()) == 1, f"{len(t.shim.writes())} writes")
    expect(t.repo.ids() == heads, "something changed after all")
    expect("Squashed " not in f.a.s.text(), "it says it squashed, though nothing moved")

@check("squash-title-nothing", "the working copy is titled 'Nothing changed.', which jj prints after every squash below it: the squash is still reported as done")
def _(t):
    t.repo.jj("describe", "-r", "@", "--message=Nothing changed.")
    f = Form(t, "title")
    f.apply()
    f.a.p.pump(2)
    expect(len(t.shim.writes()) == 1, f"{len(t.shim.writes())} writes")
    expect("D" not in t.repo.ids(), "D is still there, so nothing was squashed")
    expect("Squashed " in f.a.s.text() and "Nothing was squashed" not in f.a.s.text(), "it doesn't say that it squashed, though it did")


def pasted(t, parts, pause=0, tail="\x1b[201~", stored=None):
    """Pastes into the description, between < and >, with a pause between the parts. Then ^S has to store it."""
    e = Editor(t)
    e.a.write(b"<\x1b[200~" + parts[0])
    for part in parts[1:]:
        e.a.p.pump(pause)
        e.a.write(part)
    e.a.write(tail.encode() + b">")
    e.a.p.settle()
    e.a.p.pump(1)
    expect(not t.shim.writes(), f"the paste wrote: {[r.args for r in t.shim.writes()]}")
    expect(f"Describe {e.change[:8]}" in e.a.s.text(), "the paste closed the editor")
    e.saved(f"rev X<{stored}>\n".encode())


PASTES = {
    "ctrl-c": ([b"one\x03two"], "onetwo"),
    "ctrl-c-first": ([b"\x03two"], "two"),
    "ctrl-c-last": ([b"one\x03"], "one"),
    "keys": ([b"one\x03\r\x13\x04 q two\x03\r\r"], "one\n q two\n\n"),  # ^C, Enter, ^S, ^D
}
for _name, (_parts, _stored) in PASTES.items():
    @check(f"paste-{_name}", f"{_parts[0]!r} pasted into a description: only the control characters are left out, and none of it acts as a key")
    def _(t, parts=_parts, stored=_stored):
        pasted(t, parts, stored=stored)

for _name, _rest in (("text", b" two three"), ("save", b" two\x13 three"), ("quit", b" two\x03 three")):
    @check(f"paste-slow-{_name}", f"a paste that stalls for 6.5 s and goes on with {_rest!r}: all of it is text, none of it a key")
    def _(t, rest=_rest):
        pasted(t, [b"one", rest], 6.5, stored="one two three")

for _key in ("n", "q", "e", "D"):
    @check(f"paste-slow-graph-{_key}", f"a paste over the graph that stalls for 6.5 s and goes on with {_key!r}: nothing happens")
    def _(t, key=_key):
        a = t.start()
        a.p.settle()
        a.p.pump(1)
        a.write(b"\x1b[200~one")
        a.p.pump(6.5)
        a.write(key.encode() + b"\x1b[201~")
        a.p.pump(3)
        expect(not t.shim.writes(), f"the paste wrote: {[r.args for r in t.shim.writes()]}")
        expect(browsing(a.s), "the paste closed or opened something")
        a.press("j")  # and keys work again
        a.p.settle()
        a.alive()


@check("paste-huge", "a paste of 1.2 MB into a description is there afterwards, or the screen says that it isn't")
def _(t):
    e = Editor(t)
    data = b"\x1b[200~" + (b"x" * 60 + b"\n") * 19700 + b"\x1b[201~"
    for i in range(0, len(data), 2048):
        e.a.write(data[i:i + 2048])
        e.a.p.pump(0.001)
    e.a.p.pump(5)
    expect(not t.shim.writes(), "the paste wrote")
    expect("x" * 60 in e.a.s.text() or re.search("paste|too (long|large|big)", e.a.s.text(), re.I), "the paste is gone, and nothing says so")


for _field, _key in (("revset", "L"), ("search", "/")):
    @check(f"paste-ctrl-c-{_field}", f"^C in a paste into the {_field} field: the rest is kept")
    def _(t, key=_key):
        a = t.start()
        a.p.settle()
        a.press(key)
        a.p.settle()
        a.write(b"<\x1b[200~one\x03two\x1b[201~>")
        a.p.settle()
        a.p.pump(0.5)
        expect("<onetwo>" in a.s.text(), "the pasted text isn't in the field")

if __name__ == "__main__":
    sys.exit(S.main())
