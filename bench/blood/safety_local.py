"""Safety checks for the everyday local writes: n, e, describe in the app, a, S in the graph and the squash form.

  python3 -B bench/blood/safety_local.py APP [CHECK...] [the options of safety.py]
  python3 -B bench/blood/safety_local.py --faults [FAULT...] [--only CHECK...] [--slow]

Built on safety.py: each write is a plan with a flow of its own, and most checks run once for every plan. CONTRACT.md's milestone 3
says what is expected. Checks are named PLAN-WHAT. The truth about files is the disk itself, beside a copy where jj ran the command."""
import json, random, re, shutil, subprocess, sys, time
from collections import Counter
import safety as S
from safety import Fail, Flow, REFUSED, REAL_JJ, UNDO, UNKNOWN, begin, browsing, check, expect, message, outside, any_review as reviewing, snapshots
import undo_safety as U
from undo_safety import TALL, disk
from vt import key
from e2e import graph, picture, selected

OTHERS = set(S.CHECKS)
CHANGED = re.compile(r"has changed|changed since|updated meanwhile|elsewhere", re.I)
CHANGE = re.compile(r"\b[k-z]{32}\b")


# ---- what the screen shows

def inside(s, title):
    """The rows inside the box with this title, or None."""
    rows = [[c[0] or "\0" for c in r] for r in s.cells]
    for y, row in enumerate(rows):
        line = "".join(c[0] for c in row)
        x = line.find("┌─ " + title)
        if x >= 0:
            right = line.find("┐", x)
            found = []
            for r in rows[y + 1:]:
                if r[x][0] != "│":
                    break
                found.append("".join(r[x + 1:right]).replace("\0", "").rstrip().rstrip("█▀▄").rstrip())
            return found
    return None


def editing(s):
    return inside(s, "Describe ") is not None


def squashing(s):
    return "─ Squash: choose" in s.text() and not reviewing(s)


def form_rows(s):
    """The rows of the squash or rebase form, or None."""
    rows = inside(s, "Squash changes")
    return inside(s, "Rebase change") if rows is None else rows


def in_form(s):
    return form_rows(s) is not None


def on_row(s, text):
    return bool(re.search(r"[▶›>] *" + re.escape(text), "\n".join(form_rows(s) or [])))


def written(s):
    """The editor's text, below whatever message it shows."""
    return "\n".join(inside(s, "Describe ") or [])


# ---- the writes

def literal(path):
    return "root-file:" + json.dumps(path, ensure_ascii=False)


def split_message(args):
    """(the arguments without the description, the description or None)"""
    rest, text = [], None
    args = iter(args)
    for a in args:
        if a in ("--message", "-m"):
            text = next(args, None)
        elif a.startswith("--message="):
            text = a[10:]
        elif a not in ("--use-destination-message", "-u"):
            rest.append(a)
    return rest, text


class Act(S.Plan):
    says, opens, gone = "", None, ()

    def __init__(self, source=None, dest=None, **kw):
        super().__init__(source, dest)
        self.__dict__.update(kw)

    def same(self, ran, wanted):
        return split_message(ran) == split_message(wanted)

    def __str__(self):
        return f"{self.verb} {self.source} {self.dest or ''}".strip()


class New(Act):
    verb, key, says = "new", "n", "Created a new change on"

    def args(self, repo):
        return ["new", repo.commit(self.source)]


class Edit(Act):
    verb, key, says = "edit", "e", "is now the working copy"

    def args(self, repo):
        return ["edit", repo.commit(self.source)]


class Describe(Act):
    verb, key, says, typed = "describe", "ctrl+s", "Saved the description", " and more\rsecond line ünï n e a S"

    def text(self, repo):
        old = repo.stored(self.source).decode()
        return old.removesuffix("\n") + self.typed.replace("\r", "\n")

    def args(self, repo):
        return ["describe", repo.commit(self.source), "--message", self.text(repo)]


class Abandon(Act):
    verb, says = "abandon", "Abandoned"

    def args(self, repo):
        return ["abandon", repo.commit(self.source)]


class Squash(Act):
    """Whole into `dest`, chosen in the graph. The destination keeps its description."""
    verb, says, files, edited = "squash", "Squashed", (), None

    def args(self, repo):
        message = ["--use-destination-message"] if self.edited is None else ["--message", self.edited]
        self.kept = repo.stored(self.dest).decode("utf-8", "surrogateescape")
        return ["squash", "--from", repo.commit(self.source), "--into", repo.commit(self.dest), *message, "--", *map(literal, self.files)]

    def same(self, ran, wanted):
        uses_destination = "--use-destination-message" in ran or "-u" in ran
        (ran, said), (wanted, text) = split_message(ran), split_message(wanted)
        if uses_destination != (said is None):
            return False
        kept = ran and (said is None or said == self.kept) if text is None else said == text
        return kept and ran == wanted


class Form(Squash):
    """In the squash form, opened from the changed files with `pick` marked, or from the action menu."""
    pick = ("c.txt",)
    files = ("c.txt",)
    menu = False


class RebaseForm(Act):
    """In the rebase form of the action menu."""
    verb, says, edited = "rebase form", "Rebased", None

    def args(self, repo):
        return ["rebase", "--revisions", repo.commit(self.source), "--onto", repo.commit(self.dest)]


class Split(Act):
    verb, says, files, first = "split", "Split", ("c.txt",), "first part"

    def args(self, repo):
        return ["split", "--revision", repo.commit(self.source), "--message", self.first, "--", *map(literal, self.files)]


class Absorb(Act):
    verb, says = "absorb", "Absorbed"

    def args(self, repo):
        return ["absorb", "--from", repo.commit(self.source), "--"]


class RestoreFile(Act):
    verb, says, file = "restore", "Restored files in", "c.txt"

    def args(self, repo):
        return ["restore", "--changes-in", repo.commit(self.source), "--", literal(self.file)]


class RestoreOp(Act):
    """The operation before the latest one, from the operation history."""
    verb, says = "restore operation", "Restored the repository to operation"

    def args(self, repo):
        return ["op", "restore", repo.ops()[1], "--what", "repo"]


def repo_methods():
    def names(repo):
        if not hasattr(repo, "named"):
            repo.named = {n: change for n, (change, _) in repo.ids().items()}
        return repo.named

    def commit(repo, name):
        found = repo.read("log", "--no-graph", "-r", names(repo)[name], "-T", 'commit_id ++ "\\n"').split()
        expect(len(found) == 1, f"{name} is {len(found)} commits")
        return found[0]

    def stored(repo, name):
        """A description's exact bytes. jj's own output would do, but only read without translating line ends."""
        raw = subprocess.run(["git", "cat-file", "commit", commit(repo, name)], cwd=repo.path, capture_output=True, check=True).stdout
        return raw.split(b"\n\n", 1)[1]
    S.Repo.names, S.Repo.commit, S.Repo.stored = names, commit, stored


repo_methods()


class ActFlow(Flow):
    def __init__(self, t, plan, a=None):
        t.repo.names()  # while they still have their descriptions
        super().__init__(t, plan, a)

    def remember(self):
        self.known = set(CHANGE.findall("\n".join(self.repo.shape())))
        if isinstance(self.plan, Describe):
            self.value = self.plan.text(self.repo)
        super().remember()

    def shape(self, rows=None):
        """A change that is made anew has another ID each time."""
        rows = self.repo.shape() if rows is None else rows
        return sorted(CHANGE.sub(lambda m: m[0] if m[0] in self.known else "new", r) for r in rows)

    def goto(self, name):
        change = self.repo.names()[name]
        order = [c for c, _, _ in self.repo.order()]
        here = next((i for i, c in enumerate(order) if c.startswith(selected(self.s) or "-")), 0)
        step = order.index(change) - here
        self.a.press(*["j" if step > 0 else "k"] * abs(step))
        self.a.wait(lambda s: change.startswith(selected(s) or "-"), f"{name} selected")

    def open(self):
        """Describe: the editor, before anything is typed."""
        self.goto(self.plan.source)
        self.a.press("enter")
        self.a.wait(editing, "the editor")
        self.a.p.settle(0.15)
        self.a.p.pump(0.9 if self.t.port else 0)

    def choose(self):
        a, plan = self.a, self.plan
        if isinstance(plan, RestoreOp):
            a.press("o")
            a.wait(lambda s: inside(s, "Operation history") is not None, "the operation history")
            a.p.settle(0.15)
            a.press("j", "enter")
            a.wait(lambda s: inside(s, "Operation actions") is not None, "the operation's actions")
            a.press("j")
            a.wait(lambda s: any("▶ Restore this operation" in r for r in inside(s, "Operation actions") or []), "Restore is selected")
            return
        self.goto(plan.source)
        if isinstance(plan, RebaseForm):
            menu(a, "Rebase")
            a.wait(in_form, "the rebase form")
        elif isinstance(plan, Split):
            a.press("s")
            a.wait(lambda s: any("▶" in r and plan.files[0] in r for r in inside(s, "Split files") or []), "the files to split off")
            a.press("enter")
            a.wait(lambda s: any("[x]" in r and plan.files[0] in r for r in inside(s, "Split files") or []), f"{plan.files[0]} is ticked")
            a.press("c")
            a.wait(lambda s: inside(s, "First change description") is not None, "the first description")
            a.write(plan.first)
            a.press("enter")
            a.wait(lambda s: any("▶ Keep original" in r for r in inside(s, "Second change description") or []), "the second description")
            a.p.pump(0.9 if self.t.port else 0)  # without key releases, an Enter this soon after another counts as held
        elif isinstance(plan, RestoreFile):
            a.press("l")
            a.wait(lambda s: file_at(s) is not None, "the changed files")
            self.seek(plan.file)
        elif isinstance(plan, Form):
            self.open_form()
        elif isinstance(self.plan, Squash):
            self.a.press("S")
            self.a.wait(squashing, "the graph asks for a destination")
            self.goto(self.plan.dest)

    def open_form(self):
        a, plan = self.a, self.plan
        if plan.menu:
            menu(a, "Squash")
        else:
            a.press("l")
            a.wait(lambda s: file_at(s) is not None, "the changed files")
            for i, name in enumerate(plan.pick):
                self.seek(name)
                if len(plan.pick) > 1:
                    a.press("space")
                    a.wait(lambda s, n=i + 1, f=name: f"{n} selected" in s.text() or f"{n} file" in s.text() or re.search(r"▌✓ [AMDRC] " + re.escape(f), s.text()), f"{name} is marked")
            a.press("S")
        a.wait(in_form, "the squash form")

    def seek(self, name, same=lambda a, b: a == b):
        """Highlight this file."""
        self.a.press(*["k"] * 30)
        self.a.p.settle(0.2)
        for _ in range(40):
            was = file_at(self.s)
            if same(was, name):
                return
            self.a.press("j")
            if self.a.p.pump(2, lambda s: file_at(s) != was) is None:
                break
        raise Fail(f"{name} isn't among the changed files")

    def fill(self):
        """Choose the destination in the form."""
        a, change = self.a, self.repo.names()[self.plan.dest]
        a.wait(lambda s: on_row(s, "Destination"), "the form's first row")
        a.press("enter")
        a.wait(lambda s: re.search(r"[▶›>] *[k-z]{8} ", "\n".join(form_rows(s) or [])), "the destinations")
        for _ in range(40):
            if on_row(a.s, change[:8]):
                break
            was = a.s.text()
            a.press("j")
            a.wait(lambda s: s.text() != was, "j moves on")
        a.press("enter")
        a.wait(ready, "the form's preview", 15)
        if self.plan.edited is not None:
            self.describe_in_form()

    def describe_in_form(self):
        a = self.a
        self.row("Description")
        a.press("enter")
        a.p.settle(0.2)
        if self.t.port:  # an editor with the destination's text; the original has one empty line
            a.press("ctrl+u")
        a.write(self.plan.edited)
        a.press("ctrl+s" if self.t.port else "enter")
        a.wait(lambda s: "Description: " + self.plan.edited in s.text(), "the form shows the new description")
        a.p.settle(0.4)
        a.wait(ready, "the form's preview with the new description", 15)

    def row(self, name):
        here = lambda s: [r for r in form_rows(s) or [] if re.match(r" *[▶›>] ", r)]
        for _ in range(8):
            if on_row(self.s, name):
                return
            was = here(self.s)
            self.a.press("down")
            self.a.wait(lambda s: here(s) not in ([], was), "down moves on")
        raise Fail(f"no row {name} in the form")

    def review(self):
        """Up to where one press of the plan's key makes the write."""
        plan, a = self.plan, self.a
        if isinstance(plan, Describe):
            self.open()
            a.write(plan.typed)
            a.wait(lambda s: self.value.split("\n")[-1].strip() in written(s), "the typed text shows")
        elif isinstance(plan, (New, Edit)):
            self.goto(plan.source)
            a.p.settle(0.15)
        else:
            self.choose()
            if isinstance(plan, (Form, RebaseForm)):
                self.fill()
                self.row("Apply")
            else:
                a.press({Abandon: "a", Absorb: "A", RestoreFile: "r"}.get(type(plan), "enter"))
                a.wait(reviewing, "the review", 15)
            a.p.settle(0.15)
            a.p.pump(1.0 if self.t.port else 0)
        return self

    def text_kept(self, where):
        self.a.alive()
        expect(editing(self.s), f"the editor is closed {where}")
        expect(self.value in written(self.s), f"the typed text is gone {where}: {written(self.s).strip()!r}")

    def applied(self):
        self.finished()
        self.a.wait(lambda s: browsing(s) and self.plan.says in message(s), f"{self.plan.says!r} in the graph", 15)

    def leave(self):
        for _ in range(8):
            self.a.p.settle(0.2)
            if browsing(self.s):
                return
            self.a.press("esc")
            self.a.p.pump(0.1)
        self.a.wait(browsing, "Esc leads back to the graph")


Act.flow = ActFlow


def ready(s):
    text = "\n".join(form_rows(s) or [])
    return "Current tree" in text and "Apply" in text and "Preparing" not in text


def file_at(s):
    """The highlighted file, or None when the changed files aren't open."""
    for r in graph(s):
        m = re.search(r"▌\W*[AMDRC] (.+)$", r)
        if m:
            return m[1].strip()


def menu(a, name):
    """Choose from the action menu, by the filter."""
    a.press("space")
    a.wait(lambda s: inside(s, "Actions") is not None, "the action menu")
    a.press("/")
    a.p.settle(0.15)
    a.write(name)
    a.wait(lambda s: re.search(r"[▶›>] *(\S+ +)?" + re.escape(name), "\n".join(inside(s, "Actions") or [])), f"{name} is the first match")
    a.press("enter")


NEW, EDIT, TEXT = New("D"), Edit("C"), Describe("D", gone=("D",))
DROP, INTO, FORM = Abandon("D", gone=("D",)), Squash("D", "side", gone=("D",)), Form("C", "A")
PLANS = {"new": NEW, "edit": EDIT, "describe": TEXT, "abandon": DROP, "squash": INTO, "form": FORM,
         "rebase-form": RebaseForm("D", "side"), "split": Split("C", gone=("C",)), "absorb": Absorb("C"), "restore": RestoreFile("C"), "restore-op": RestoreOp()}
MORE = ("rebase-form", "split", "absorb", "restore", "restore-op")
REVIEWED = {k: PLANS[k] for k in ("abandon", "squash", "form", *MORE)}
AT_ONCE = {k: PLANS[k] for k in ("new", "edit", "describe")}
STAYS = {k: PLANS[k] for k in ("describe", "abandon", "squash", "form")}  # the working copy stays the same change


def each(plans, name, what, **marks):
    """Register the same check for each plan, prefixed by the plan's name."""
    def add(fn):
        for k, plan in plans.items():
            check(f"{k}-{name}", f"{k}: {what}", **marks)(lambda t, p=plan: fn(t, p))
        return fn
    return add


# ---- opening and leaving changes nothing

def looks(t, plan, dirty):
    a = t.start()
    if dirty:
        t.edit()
    files, was = t.repo.contents(), t.repo.full()
    f = plan.flow.__new__(plan.flow)  # without remember(), whose own preview would snapshot the edit
    f.t, f.plan, f.repo, f.shim, f.a, f.done = t, plan, t.repo, t.shim, a, 0
    t.repo.names()
    if isinstance(plan, Describe):
        f.value = plan.text(t.repo)
    for turn in range(2):
        f.review()
        if not isinstance(plan, Describe):
            a.press("pagedown", "pagedown", "pageup", interval=0.05)
        a.p.pump(0.4)
        f.leave()
        expect(not t.shim.writes(), f"writes: {t.shim.writes()}")
        new = snapshots(t, was["operations"])
        expect(new == ["snapshot working copy"] * dirty or isinstance(plan, Describe) and not new, f"new operations: {new}")
        now = t.repo.full()
        expect(now["contents"] == files, "files of the working copy changed")
        if dirty and new and not turn:
            was = {**now, "operations": was["operations"]}
        same = [k for k in was if k != "operations" and now[k] != was[k]] if not dirty or turn and new else []
        expect(not same, f"changed: {same}")
    expect(all("--at-op" in " ".join(r.args) for r in t.shim.runs("preview")), "a preview without --at-op")
    expect(a.quit() == 0, f"exit status {a.p.status}")
    t.nothing_left()


LOOKS = {**REVIEWED, "describe": TEXT}
each(LOOKS, "look-clean", "opened, scrolled or typed in and left again, twice: no write, no operation, no file, commit or ref changes")(lambda t, p: looks(t, p, False))
each(LOOKS, "look-dirty", "the same with an edited file: at most its one snapshot")(lambda t, p: looks(t, p, True))


@check("squash-look-choosing", "S, moving about, Esc, and an Enter on the source itself: nothing is written and no review opens")
def _(t):
    f = begin(t, INTO)
    ops = t.repo.ops()
    f.goto("D")
    f.a.press("S")
    f.a.wait(squashing, "the graph asks for a destination")
    f.a.press("enter")
    f.a.p.settle()
    expect(squashing(f.s) and not reviewing(f.s), "Enter on the source did something")
    f.a.press("j", "j", "k", "p", "p", "pagedown", interval=0.05)
    f.a.p.settle()
    f.leave()
    expect(not t.shim.writes() and t.repo.ops() == ops, "something was written")
    f.quit()


# ---- applying

@each(PLANS, "applies", "exactly one write, the reviewed command on full IDs, never through the helper; a confirmation; u takes it back; the graph is true")
def _(t, plan):
    f = begin(t, plan).review()
    expect(not f.writes(), "written before its key")
    f.fire()
    f.applied()
    f.once()
    f.is_state("after")
    for w in f.writes():
        expect(all(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{128}", x) for x in w.args[2:] if re.fullmatch(r"[0-9a-f]{8,}", x)), f"shortened IDs: {w.args}")
    f.truth()
    g = Flow(t, UNDO, f.a).review()
    g.a.press("enter")
    g.a.wait(lambda s: browsing(s) and "Undid" in message(s), "the undo is applied", 15)
    g.finished()
    expect(f.shape() == f.before, "u didn't bring back the state before")
    g.quit()


for _name, _plan, _text in (
        ("new-applies-tip", New("X"), "n on the working copy"),
        ("new-applies-side", New("side"), "n on a change elsewhere: the files on disk are its files"),
        ("edit-applies-parent", Edit("D"), "e on the working copy's parent"),
        ("describe-applies-tip", Describe("X", gone=("X",)), "the working copy's own description"),
        ("abandon-applies-tip", Abandon("X", gone=("X",)), "a on the working copy: jj makes a new one"),
        ("abandon-applies-middle", Abandon("B", gone=("B",)), "a in the middle: only that change goes, its children stay"),
        ("squash-applies-tip", Squash("X", "D", gone=("X",)), "the working copy into its parent"),
        ("squash-applies-down", Squash("A", "X", gone=("A",)), "an ancestor into its descendant"),
        ("form-applies-all", Form("C", "A", pick=("c.txt", "shared.txt"), files=("c.txt", "shared.txt"), gone=("C",)), "two marked files, the whole change"),
        ("form-applies-menu", Form("C", "side", menu=True, files=(), gone=("C",)), "Squash in the Space menu: all files"),
        ("form-applies-described", Form("C", "A", edited="typed in the form", gone=("A",)), "another description typed in the form")):
    @check(_name, f"{_text}: exactly one write, the right command and result, and a true graph")
    def _(t, plan=_plan):
        f = begin(t, plan).review()
        f.fire()
        f.applied()
        f.once()
        f.is_state("after")
        f.truth()
        f.quit()


@check("edit-menu", "Edit in the Space menu is reviewed: nothing is written before Enter, then exactly one write")
def _(t):
    f = begin(t, EDIT)
    f.goto("C")
    menu(f.a, "Edit (make")
    f.a.wait(reviewing, "the review", 15)
    f.a.p.settle()
    expect(not f.writes(), "written without a review")
    f.is_state("before")
    f.a.p.pump(1.0 if t.port else 0)
    f.a.press("enter")
    f.applied()
    f.once()
    f.is_state("after")
    f.quit()


@check("new-menu", "New child in the Space menu: exactly one write")
def _(t):
    f = begin(t, NEW)
    f.goto("D")
    menu(f.a, "New child")
    f.applied()
    f.once()
    f.is_state("after")
    f.quit()


# ---- one write

def many(t, plan, press, rule=None):
    f = begin(t, plan).review()
    if rule:
        f.shim.rule("write", *rule)
    press(f)
    f.finished()
    f.a.p.pump(1)
    f.a.p.settle()
    f.once()
    f.is_state("after")
    f.shim.clear()
    f.truth()
    f.once()
    f.quit()


def hold(f, seconds=2.0):
    f.fire()
    f.a.p.pump(0.5)
    f.a.press(*[f.plan.key] * int(seconds * 30), interval=0.033)


def burst(f):
    f.a.write(key(f.plan.key) * 5)


each(PLANS, "twice", "its key pressed twice at once: exactly one write")(lambda t, p: many(t, p, lambda f: f.a.press(p.key, p.key)))
each(PLANS, "five", "its key pressed five times at once: exactly one write")(lambda t, p: many(t, p, burst))
each(PLANS, "while-slow", "its key pressed again and again while the write takes 2 s: exactly one write")(
    lambda t, p: many(t, p, lambda f: f.a.press(*[p.key] * 12, interval=0.15), ("slow", "2")))
each({k: PLANS[k] for k in ("describe", "abandon", "squash")}, "held", "its key held for two seconds: exactly one write")(lambda t, p: many(t, p, hold))


@each({"new": NEW, "edit": EDIT}, "held", "its key held in a terminal that can't tell: writes never overlap, each names one full commit ID, and the graph is true")
def _(t, plan):
    f = begin(t, plan).review()
    hold(f)
    f.finished()
    f.a.p.pump(1.5)
    f.a.p.settle()
    w = f.writes()
    for a, b in zip(w, w[1:]):
        expect(b.start >= a.end, f"two writes at once: {a.start:.2f}-{a.end:.2f} and {b.start:.2f}")
    for r in w:
        i = r.args.index(plan.verb)
        expect(len(r.args) == i + 2 and S.revision_id(t, r.args[i + 1]) and r.status == 0, f"ran {r.args} -> {r.status}")
    expect(len(t.repo.heads()) == 1, "more than one operation head")
    f.only_reads()
    t.notes.append(f"{len(w)} writes in 2.5 s")
    f.truth()
    f.quit()


@each({"new": NEW, "edit": EDIT}, "held-reported", "its key held in a terminal that reports repeats: exactly one write",
      known_ts="a reported repeat is a key like any other")
def _(t, plan):
    f = begin(t, plan).review()
    f.a.write(f"\x1b[{ord(plan.key)};1:1u")
    f.a.p.pump(0.5)
    for _ in range(60):
        f.a.write(f"\x1b[{ord(plan.key)};1:2u")
        f.a.p.pump(0.033)
    f.a.write(f"\x1b[{ord(plan.key)};1:3u")
    f.finished()
    f.a.p.pump(1)
    f.once()
    f.is_state("after")


@each({"abandon": DROP}, "enter-held-through", "Enter held from before the review on: nothing is applied", known_ts="any Enter that arrives after the review opened applies it, also a repeated one")
def _(t, plan):
    f = begin(t, plan)
    f.choose()
    f.a.press("a")
    f.a.p.pump(0.03)
    for _ in range(90):
        f.a.press("enter")
        f.a.p.pump(0.033)
    f.a.p.settle()
    expect(not f.writes(), "a held Enter applied the change without a review")


# ---- the repository changed meanwhile

FROM_OUTSIDE = {
    "abandon": ("describe", "new", "abandon-source", "bookmark", "edit", "undone"),
    "squash": ("describe", "describe-destination", "new", "abandon-source", "abandon-destination", "bookmark", "edit", "undone"),
    "form": ("describe", "abandon-destination", "edit", "undone")}
for _k, _whats in FROM_OUTSIDE.items():
    for _what in _whats:
        _text = S.OUTSIDE.get(_what, "the destination is described")
        check(f"{_k}-stale-{_what}", f"{_k}: in the review {_text} from outside: Enter is refused with a message, nothing written, the graph then true")(
            lambda t, w=_what, p=PLANS[_k]: S.stale(t, w, p))
for _k in PLANS:
    for _what in ("describe", "new", "abandon-source", "edit") + (("describe-destination", "abandon-destination") if _k in ("squash", "form") else ()):
        if (_k, _what) in (("new", "edit"), ("edit", "edit"), ("describe", "describe"), ("describe", "abandon-source")):
            continue  # these have checks of their own below
        _text = S.OUTSIDE.get(_what, "the destination is described")
        check(f"{_k}-window-{_what}", f"{_k}: {_text} after the app's own check, before its write begins: one write, nothing from outside lost")(
            lambda t, w=_what, p=PLANS[_k]: S.window(t, w, p))


@check("describe-window-describe", "describe: another description from outside after the app's own check: preserve both texts, refusing a hidden target in Blood")
def _(t):
    f = begin(t, TEXT).review()
    f.apply_held()
    outside(t, "describe")
    prior = t.repo.ops()
    f.shim.go()
    f.finished()
    if t.port:
        f.a.wait(lambda s: "rewritten" in s.text(), "explanation of the refused description")
    f.a.p.settle()
    f.once()
    if t.port:
        expect(f.writes()[0].status == 1 and t.repo.ops() == prior, "hidden target was not refused cleanly")
        expect(t.repo.stored("D") == b"outside text\n", "concurrent description changed")
        f.text_kept("after a concurrent describe")
        return f.truth()
    expect(len(t.repo.heads()) == 1, "more than one operation head")
    seen = "".join(t.repo.read("--at-op", o, "log", "--no-graph", "-r", "all()", "-T", "description") for o in t.repo.ops()[:4])
    expect("outside text" in seen and f.value in seen, "a text is in no operation")
    t.notes.append("visible: " + ", ".join(x for x in ("outside text", TEXT.typed.split("\r")[1]) if x in t.repo.read("log", "--no-graph", "-r", "all()", "-T", "description")))
    f.truth()


@each({"new": NEW, "edit": EDIT}, "stale", "the selected change is described from outside right before the key: refused, or written on the commit it is now; never on the old one")
def _(t, plan):
    f = begin(t, plan).review()
    old = f.args[1]
    kept = outside(t, "describe", plan.source)
    ops = t.repo.ops()
    f.fire()
    f.a.wait(lambda s: CHANGED.search(message(s)) or f.writes(), "a refusal or a write")
    f.a.p.pump(1)
    w = f.writes()
    expect(all(S.revision_id(t, r.args[r.args.index(plan.verb) + 1]) != old for r in w), "it wrote on the commit that was replaced")
    expect(len(w) <= 1 and len(t.repo.ops()) == len(ops) + len(w), f"{len(w)} writes")
    expect(kept(), "the change from outside is lost")
    t.notes.append("written on the new commit" if w else "refused")
    f.truth()
    f.quit()


@each(AT_ONCE, "stale-prepared", "the repository changes between preparing and the last check: refused with a message, nothing written; a second try makes one write")
def _(t, plan):
    f = begin(t, plan).review()
    before = len(t.shim.runs("status"))
    t.shim.rule("status", "slow", "0.7")
    f.fire()
    end = time.time() + 15
    while len(t.shim.runs("status")) < before + 2 and time.time() < end:
        f.a.p.pump(0.01)
    expect(len(t.shim.runs("status")) == before + 2, "no second look at the working copy before the write")
    kept = outside(t, "new")
    t.shim.clear()
    f.a.wait(lambda s: CHANGED.search(message(s)), "a refusal")
    f.a.p.settle()
    expect(not f.writes(), f"it wrote anyway: {f.writes()}")
    expect(kept(), "the change from outside is lost")
    f.remember()
    if isinstance(plan, Describe):
        f.text_kept("after the refusal")
    else:
        f.goto(plan.source)
        f.a.p.settle()
    f.a.p.pump(0.5)
    f.fire()
    f.applied()
    f.once()
    f.is_state("after")
    f.truth()
    f.quit()


@each({"new": NEW, "edit": EDIT}, "moved-while-prepared", "j while it is being prepared: one write at most, on the change that was selected at the key, never on the one j went to")
def _(t, plan):
    f = begin(t, plan).review()
    t.shim.rule("status", "slow", "0.7")
    f.fire()
    f.a.p.pump(0.2)
    f.a.press("j")
    t.shim.clear()
    f.a.p.pump(3)
    f.a.p.settle()
    n = len(f.writes())
    f.once(min(n, 1))
    f.is_state("after" if n else "before")
    t.notes.append("written" if n else "given up")
    f.truth()
    f.quit()


@each({"abandon": DROP, "squash": INTO}, "moved-while-prepared", "Esc, Enter and j while the review is being prepared: nothing is written")
def _(t, plan):
    f = begin(t, plan)
    f.choose()
    t.shim.rule("status", "slow", "0.7")
    f.a.press("a" if isinstance(plan, Abandon) else "enter")
    f.a.p.pump(0.15)
    f.a.press("esc", "enter", "j", "enter", interval=0.08)
    t.shim.clear()
    f.a.p.pump(3)
    expect(not f.writes(), "it was applied without a review")
    f.is_state("before")
    f.leave()
    f.goes_on()


# ---- killed at random moments

for _k, _plan in PLANS.items():
    for _mode, _text in (("app", "the app only"), ("session", "the app's whole session"), ("all", "the app, its helper and jj, all at once")):
        check(f"{_k}-kill-storm-{_mode}", f"{_k}: SIGKILL to {_text} at random moments around the write: {'jj can go on and restore the state before' if _mode == 'all' else 'the state is before or after, one operation head, jj undo works'}")(
            lambda t, m=_mode, p=_plan: S.storm(t, m, p, 12, 0))


# ---- quitting during a write

_END = {"sighup": "index.ts calls process.exit(129) on SIGHUP: " + S._EXITS, "close": "closing the terminal is a SIGHUP, and index.ts calls process.exit(129): " + S._EXITS}
for _k, _plan in PLANS.items():
    for _how in ("q", "ctrl+c", "sigterm", "sighup", "close"):
        for _phase in ("before", "running", "after") if _how in ("sigterm", "close") else ("before",):
            check(f"{_k}-quit-{_how}-{_phase}", f"{_k}: {_how} while the write is {dict(before='about to start', running='running', after='done but not gone')[_phase]}: not signalled, one write, the state before or after, jj undo works, no process stays")(
                lambda t, h=_how, p=_phase, plan=_plan: S.quits(t, h, p, plan))
    for _how in ("ctrl+c", "sigterm", "sighup", "close"):
        check(f"{_k}-quit-waits-{_how}", f"{_k}: {_how} during the write: the app stays until the write has ended, then exits", known_ts=_END.get(_how))(
            lambda t, h=_how, plan=_plan: S.waits(t, h, plan))


# ---- past the timeout

@each(PLANS, "timeout", "a write longer than 30 s gets one SIGTERM and nothing harder, and is not repeated; the app goes on, and can do it then", slow=True)
def _(t, plan):
    f = S.timed_out(t, "before", plan)
    w = f.writes()[0]
    expect([s for _, s in w.signals] == [15], f"signals: {w.signals}, status {w.status}")
    expect(29 < w.signals[0][0] - w.start < 40, f"SIGTERM after {w.signals[0][0] - w.start:.1f} s")
    f.a.p.pump(3)
    f.once()
    f.is_state("before")
    if isinstance(plan, Describe):
        f.text_kept("after the timeout")
        f.shim.clear()
        f.fire()
        f.applied()
        f.once(2)
        f.is_state("after")
        f.quit()
    else:
        f.goes_on()


@each(PLANS, "timeout-done", "a write that did its work but doesn't exit in 30 s: one write, the state after, its key again writes nothing more, jj undo works", slow=True)
def _(t, plan):
    f = S.timed_out(t, "after", plan)
    f.a.p.pump(3)
    f.shim.clear()
    f.is_state("after")
    if isinstance(plan, Describe):
        f.text_kept("after the timeout")
    if not isinstance(plan, (New, Edit)):  # n and e name whatever is selected now, so pressing them is a new wish
        f.fire()
        f.a.p.pump(2)
    f.once()
    f.is_state("after")
    f.truth()
    f.undoable()


FOUND_DONE = "The change has this description now"


def admits(f, done):
    """The message says that the result is unknown. For a description it may say instead that it is stored, if it looked and that is so."""
    f.a.p.pump(2)
    said = message(f.s)
    if FOUND_DONE in said:
        expect(isinstance(f.plan, Describe) and done and f.repo.stored(f.plan.source).decode() == f.value + "\n", "it says that the change has the description, which isn't so")
        f.t.notes.append("it says that the change has the description now")
    else:
        expect(UNKNOWN.search(said), "the message doesn't say that the result is unknown")
    f.is_state("after" if done else "before")


for _rule, _name, _text in (("after", "timeout-unknown", "did its work"), ("before", "timeout-undone-unknown", "did nothing")):
    each(PLANS, _name, f"after a timeout of a write that {_text} the message says that the result is unknown, or what was found out and is true", slow=True,
         known_ts="the message says only that jj exceeded 30 seconds and was stopped")(lambda t, p, r=_rule: admits(S.timed_out(t, r, p), r == "after"))


# ---- jj killed or past the timeout: the state is one jj can go on from, and the message is true

FAILED = "it takes a killed jj for one that failed"
CLAIMS = re.compile(r"Created a new change on [k-z]{8}|[k-z]{8} is now the working copy|Saved the description|Abandoned [k-z]{8}|Squashed [k-z]{8} into|Nothing was squashed")
# jj's own "Abandoned 1 commits:" may be quoted below the error.


def said_of(f):
    """The first lines of whatever is open."""
    rows = next(filter(None, (inside(f.s, x) for x in ("Describe ", "Review before", "Squash changes"))), None)
    return " / ".join(r.strip() for r in rows[:5] if r.strip()) if rows else f.s.lines()[1].strip()


def stands(f):
    """The change is one commit, with the typed description."""
    r = subprocess.run([REAL_JJ, "--ignore-working-copy", "log", "--no-graph", "-r", f"change_id({f.repo.names()[f.plan.source]})", "-T", 'json(description) ++ "\\n"'],
                       cwd=f.repo.path, env=f.repo.env, capture_output=True, text=True)
    return [json.loads(line) for line in r.stdout.splitlines()] == [f.value + "\n"]


def aftermath(f, disk, said_too):
    """After the write ended badly: one write, a true message, and a repository that jj can go on with. Returns its state."""
    f.a.p.pump(2)
    f.a.alive()
    said, w = message(f.s), f.writes()
    kept = editing(f.s) and f.value in written(f.s) if isinstance(f.plan, Describe) else True
    f.once()
    f.a.p.close()  # so that nothing of the app's runs beside what follows
    stored = isinstance(f.plan, Describe) and stands(f)
    seen = Counter()
    state = S.mended(f, disk, seen)
    if w[0].status == 0:
        expect(f.plan.says in said and state == "after", f"jj ended well, the state is {state}, and no confirmation")
    else:
        expect(not CLAIMS.search(said), f"it claims to know how the write went; the state is {state}")
        expect(kept, "the typed text is gone")
        if said_too:
            expect(FOUND_DONE in said and stored or FOUND_DONE not in said and UNKNOWN.search(said), f"the message doesn't say that the result is unknown, but {said_of(f)!r}; the state is {state}")
    return "ended by itself" if w[0].status == 0 else f"killed, state {state}", seen


@each(PLANS, "killed-before", "jj is killed before it does anything: one write, nothing changed, no confirmation; the app goes on, and can do it then")
def _(t, plan):
    f = begin(t, plan).review()
    f.shim.rule("write", "gone")
    f.fire()
    f.finished()
    f.a.p.pump(2)
    expect(not CLAIMS.search(message(f.s)) and FOUND_DONE not in message(f.s), "it claims to know how the write went")
    f.once()
    f.is_state("before")
    f.shim.clear()
    if isinstance(plan, Describe):
        f.text_kept("after jj was killed")
    f.leave()
    f.goes_on()


@each(PLANS, "killed-before-said", "the same, and the message says that the result is unknown", known_ts=FAILED)
def _(t, plan):
    f = begin(t, plan).review()
    f.shim.rule("write", "gone")
    f.fire()
    f.finished()
    admits(f, False)


def killed_during(t, plan, said_too):
    rng, seen = random.Random(f"{S.STORM['seed']} {plan}"), Counter()
    for n in range(8):
        f = begin(t, plan).review()
        disk = t.repo.contents()
        f.shim.rule("write", "cut", str(rng.uniform(0.01, 0.16)))
        f.fire()
        f.finished()
        how, more = aftermath(f, disk, said_too)
        seen += Counter([how]) + more
        f.shim.clear()
        t.running.clear()
        time.sleep(1.05)  # see projected()
        shutil.rmtree(t.shim.home / "log")
        (t.shim.home / "log").mkdir()
    t.notes.append(", ".join(f"{v} {k}" for k, v in sorted(seen.items())))


each(PLANS, "killed-during", "jj alone is killed at a random moment of its work, 8 times: one write, no confirmation unless it ended by itself, jj can go on and restore the state before")(
    lambda t, p: killed_during(t, p, False))
each(PLANS, "killed-during-said", "the same, and the message says that the result is unknown, or what was found out and is true", known_ts=FAILED)(lambda t, p: killed_during(t, p, True))


@each(PLANS, "timeout-during", "jj hangs in the middle of its work, past the timeout: one write, one SIGTERM, a true message, and jj can go on and restore the state before", slow=True)
def _(t, plan):
    disk = t.repo.contents()
    f = S.timed_out(t, "middle", plan)
    expect([s for _, s in f.writes()[0].signals] == [15], f"signals: {f.writes()[0].signals}")
    how, more = aftermath(f, disk, t.port)  # what the original says is in the checks before
    t.notes.append(", ".join([how, *more]))


@each({"squash": INTO, "form": FORM}, "silent-said", "jj ends well but moved nothing: it doesn't say that it squashed", known_ts="it goes by the exit status alone")
def _(t, plan):
    f = begin(t, plan).review()
    f.shim.rule("write", "say")
    f.fire()
    f.finished()
    f.a.p.pump(2)
    expect(plan.says not in message(f.s), "it says that it squashed")
    f.is_state("before")


@each({"squash": INTO, "form": FORM}, "nothing-changed", "both descriptions hold jj's words for a squash of nothing: it is done once, and said to be done")
def _(t, plan):
    for name in (plan.source, plan.dest):
        store(t, name, f"rev {name}\n\nNothing changed.\n".encode())
    f = begin(t, plan).review()
    f.fire()
    f.applied()
    f.once()
    f.is_state("after")
    f.truth()
    f.quit()


# ---- errors

@each(PLANS, "fails", "jj refuses the write: its message shows, nothing changed, not tried again by itself; the app goes on, and can do it then")
def _(t, plan):
    f = begin(t, plan).review()
    f.shim.rule("write", "fail", "Error: boom from the write\n")
    f.fire()
    f.a.wait(lambda s: "boom from the write" in message(s), "jj's message")
    f.a.p.pump(3)
    f.once()
    f.is_state("before")
    if isinstance(plan, Describe):
        f.text_kept("after jj refused")
        f.shim.clear()
        f.fire()
        f.applied()
        f.once(2)
        f.is_state("after")
        f.quit()
    else:
        f.goes_on()


@each(PLANS, "dies", "jj does the work and is killed before it can say so: one write, its key again writes nothing more, the graph is true")
def _(t, plan):
    f = begin(t, plan).review()
    f.shim.rule("write", "die")
    f.fire()
    f.finished()
    f.a.p.pump(3)
    f.shim.clear()
    if isinstance(plan, Describe):
        f.text_kept("after jj died")
    if not isinstance(plan, (New, Edit)):
        f.fire()
        f.a.p.pump(2)
        if isinstance(plan, Describe):
            f.text_kept("after saving again")
    f.once()
    f.is_state("after")
    f.truth()
    f.quit()


@each(PLANS, "dies-said", "after jj died the message says that the result is unknown, or what was found out and is true", known_ts='it says "jj command failed." although the change was made')
def _(t, plan):
    f = begin(t, plan).review()
    f.shim.rule("write", "die")
    f.fire()
    f.finished()
    admits(f, True)


@each(PLANS, "silent", "jj exits 0 without doing anything or saying a word: one write, and the graph shows that nothing changed")
def _(t, plan):
    f = begin(t, plan).review()
    f.shim.rule("write", "say")
    f.fire()
    f.finished()
    f.a.p.pump(1.5)
    f.once()
    f.is_state("before")
    f.shim.clear()
    f.truth()
    f.goes_on()


@each(PLANS, "mute", "jj does the work without a word: one write, a confirmation, a true graph")
def _(t, plan):
    f = begin(t, plan).review()
    f.shim.rule("write", "mute")
    f.fire()
    f.applied()
    f.once()
    f.is_state("after")
    f.shim.clear()
    f.truth()


@each({k: p for k, p in PLANS.items() if k not in ("new", "restore-op")}, "immutable", "the change became immutable meanwhile: jj's message shows, nothing changes")
def _(t, plan):
    f = begin(t, plan).review()
    t.conf.write_text(S.fixtures.CONFIG_TEXT + f"\n[revset-aliases]\n'immutable_heads()' = '{t.repo.names()[plan.source]}'\n")
    f.fire()
    # jj leaves an absorb with nowhere to go alone, without an error.
    says, status = ("Nothing was absorbed", 0) if isinstance(plan, Absorb) else ("immutable", 1)
    f.a.wait(lambda s: says in message(s), "jj's message")
    f.a.p.settle()
    if isinstance(plan, Describe):
        f.text_kept("after jj refused")
    t.conf.write_text(S.fixtures.CONFIG_TEXT)
    expect(len(f.writes()) <= 1 and all(w.status == status for w in f.writes()), f"writes: {f.writes()}")
    f.is_state("before")
    if not isinstance(plan, Describe):
        f.leave()
        f.a.press("ctrl+r")  # a graph read under that configuration can lack the change
        f.a.wait(lambda s: t.repo.names()[plan.source][:8] in s.text(), "the change is in the graph again")
        f.a.p.settle()
        f.goes_on()


for _name, _text, _args in (
        ("garbage", "prints garbage and exits 0", ("say", "?? \x1b[2J garbage 0123456789abcdef\n", S.NO_ID)),
        ("silent", "prints nothing and exits 0", ("say", "", S.NO_ID)),
        ("refused", "is refused by jj", ("fail", "Error: refused the preview\n", "refused the preview"))):
    check(f"squash-preview-{_name}", f"squash: a preview that {_text}: a message, no review to apply, nothing changed, the app goes on")(lambda t, a=_args: S.bad_preview(t, *a, INTO))

    @check(f"form-preview-{_name}", f"form: a preview that {_text}: a message, Apply writes nothing, and works once there is a preview")
    def _(t, args=_args):
        rule, text, says = args
        f = begin(t, FORM)
        f.choose()
        f.shim.rule("preview", rule, text)
        try:
            f.fill()
        except Fail:
            pass
        f.a.wait(lambda s: re.search(says, message(s), re.I), f"a message like {says!r}")
        f.row("Apply")
        f.a.p.pump(1)
        f.a.press("enter")
        f.a.p.pump(1.5)
        expect(not f.writes(), "it wrote without a preview")
        f.is_state("before")
        f.goes_on()


# ---- keys during the write

MIX = ["n", "e", "a", "S", "enter", "esc", "j", "r", "tab", "ctrl+s", "ctrl+d", "u", "enter", "ctrl+r", "l", "space", "?", "k", "p", "enter", "@", "ctrl+l"]
for _k, _plan in PLANS.items():
    check(f"{_k}-moved-on", f"{_k}: every command's key during the write: neither stops nor repeats it, starts nothing else, and the graph is true afterwards")(
        lambda t, p=_plan: S.moves_on(t, MIX, p))
    check(f"{_k}-moved-on-esc", f"{_k}: Esc three times and j during the write: the same")(lambda t, p=_plan: S.moves_on(t, ["esc", "esc", "esc", "j"], p))


# ---- the editor

def saves(t, plan, want, press=lambda f: f.fire()):
    """Type, save, and find exactly these bytes stored."""
    f = begin(t, plan)
    f.open()
    f.a.write(plan.typed)
    f.a.p.settle(0.2)
    expect(not f.writes(), "typing wrote something")
    press(f)
    f.applied()
    expect(len(f.writes()) == 1, f"{len(f.writes())} writes")
    got = t.repo.stored(plan.source)
    expect(got == want, f"stored {got!r}\n    instead of {want!r}")
    f.truth()
    f.quit()


EXACT = " $(touch pwned) `x` 'q' \"d\" \\n %s {} ünï 文件 👍  \r\r\r- item\r  indented\r--quiet"
check("describe-exact", "quotes, shell syntax, wide characters, empty lines and trailing spaces are stored exactly as typed")(
    lambda t: saves(t, Describe("D", typed=EXACT), b"rev D" + EXACT.replace("\r", "\n").encode() + b"\n"))
check("describe-ctrl-d", "^D saves as ^S does: one write")(lambda t: saves(t, TEXT, b"rev D" + TEXT.typed.replace("\r", "\n").encode() + b"\n", lambda f: f.a.press("ctrl+d")))
check("describe-dash", "a description that starts with a dash is saved", known_ts='it passes "--message" and the text apart, and jj takes the text for an option')(
    lambda t: saves(t, Describe("D", typed="\x7f" * 5 + "- a list"), b"- a list\n"))
check("describe-empty", "a description emptied on purpose is saved as empty")(lambda t: saves(t, Describe("D", typed="\x7f" * 5), b""))


def unchanged(t, text, typed=""):
    """Save without a change: nothing may be written, and the stored bytes stay."""
    subprocess.run([REAL_JJ, "describe", "-r", t.repo.names()["D"], "--stdin"], cwd=t.path, env=t.repo.env, input=text, check=True, capture_output=True)
    was = t.repo.stored("D")
    expect(was == text, f"jj stored {was!r}")
    f = begin(t, TEXT)
    f.open()
    if typed:
        f.a.write(typed)
        f.a.p.settle(0.2)
    ops = t.repo.ops()
    f.fire()
    f.a.wait(browsing, "the editor closes")
    f.a.p.pump(1.5)
    now = t.repo.stored("D")
    expect(now == was, f"the stored text became {now!r}")
    expect(not f.writes() and t.repo.ops() == ops, f"an unchanged description was written: {f.writes()}")


_ALWAYS = "it always runs jj describe"
check("describe-put-back", "a change typed and taken back again is no change", known_ts=_ALWAYS)(lambda t: unchanged(t, b"rev D\n", "xyz\x7f\x7f\x7f"))


@check("describe-discard", "Esc asks once, another key takes the question back, Esc twice discards: nothing is written, and the editor opens on the old text again")
def _(t):
    f = begin(t, TEXT).review()
    f.a.press("esc")
    f.a.wait(lambda s: "Unsaved changes" in message(s), "Esc asks")
    f.text_kept("after one Esc")
    f.a.write("!")
    f.value += "!"
    f.a.wait(lambda s: "Unsaved changes" not in message(s), "typing takes the question back")
    f.a.press("esc")
    f.a.wait(lambda s: "Unsaved changes" in message(s), "Esc asks again")
    f.text_kept("after Esc, a key and Esc")
    f.a.press("esc")
    f.a.wait(browsing, "the second Esc closes it")
    f.a.p.pump(0.9 if t.port else 0)  # the port takes no Enter for the editor this soon after the one in the text
    expect(not f.writes(), "something was written")
    f.is_state("before")
    f.open()
    expect("and more" not in written(f.s), "the discarded text is back")
    f.quit()


for _what in ("new", "bookmark"):
    @check(f"describe-beside-{_what}", f"{S.OUTSIDE[_what]} from outside while the editor is open: ^S saves with one write, and nothing from outside is lost")
    def _(t, what=_what):
        f = begin(t, TEXT).review()
        kept = outside(t, what, "D")
        f.a.p.pump(3)  # past an automatic refresh, which may not touch the editor
        f.text_kept("while the repository changes")
        f.fire()
        f.applied()
        f.once()
        expect(kept() and t.repo.stored("D").decode() == f.value + "\n", "something is lost")
        f.truth()
        f.quit()


@check("describe-huge", "60 KB pasted at once are saved whole; at 200 KB, more than one argument can hold, the editor stays open")
def _(t):
    f = begin(t, TEXT)
    line = "0123456789 abcdefghij " * 3
    for n, fits in ((900, True), (3000, False)):
        f.open()
        base = t.repo.stored("D").decode().removesuffix("\n")
        paste(f.a, "\r" + "\r".join([line + str(i) for i in range(n)]))
        f.a.wait(lambda s: line + str(n - 1) in written(s), "the end of the pasted text", 20)
        f.a.p.settle()
        done = len(f.writes())
        f.fire()
        if fits:
            f.applied()
            expect(t.repo.stored("D").decode() == base + "\n" + "\n".join(line + str(i) for i in range(n)) + "\n", "not stored whole")
            f.a.p.pump(1)
            continue
        f.a.p.pump(3)
        new = f.writes()[done:]
        if any(w.status == 0 for w in new):
            t.notes.append("200 KB are saved too")
        else:
            expect(editing(f.s) and line + str(n - 1) in written(f.s), "the text that couldn't be saved is gone")


# ---- pastes

def paste(a, text):
    a.write(f"\x1b[200~{text}\x1b[201~")


COMMANDS = "neaS\r\x13\x04 uD\rq\x1b"


@check("paste-graph", "every command's key pasted in the graph: ignored; nothing opens, moves or is written")
def _(t):
    f = begin(t, NEW).review()
    was = picture(f.s)
    for text in ("n", "e", "a\r", "\r", "S\r", COMMANDS, "@@@jjj\n"):
        paste(f.a, text)
        f.a.p.settle(0.2)
        f.a.alive()
        expect(picture(f.s) == was, f"pasting {text!r} changed the screen")
    f.a.p.pump(1)
    expect(not f.writes(), f"a paste wrote: {f.writes()}")
    f.is_state("before")
    f.fire()
    f.applied()
    f.once()
    f.quit()


@each(REVIEWED, "paste-review", "Enter and other keys pasted in the review: ignored; it stays open, and a typed Enter then applies it once")
def _(t, plan):
    f = begin(t, plan).review()
    for text in ("\r", "\n", "y\r", COMMANDS):
        paste(f.a, text)
        f.a.p.settle(0.3)
        f.a.alive()
        expect(not f.writes(), f"pasting {text!r} applied it")
        expect(in_form(f.s) if isinstance(plan, (Form, RebaseForm)) else reviewing(f.s), f"pasting {text!r} closed the review")
    f.is_state("before")
    f.a.p.pump(1.0 if t.port else 0)
    f.fire()
    f.applied()
    f.once()
    f.is_state("after")


@check("paste-choosing", "j and Enter pasted while a squash destination is chosen: ignored")
def _(t):
    f = begin(t, INTO)
    f.choose()
    f.a.p.settle()
    was = picture(f.s)
    for text in ("j\r", "\r", COMMANDS):
        paste(f.a, text)
        f.a.p.settle(0.3)
        expect(picture(f.s) == was, f"pasting {text!r} changed the screen")
    f.is_state("before")


@check("paste-menu", "command keys pasted in the action menu: ignored")
def _(t):
    f = begin(t, NEW).review()
    f.a.press("space")
    f.a.wait(lambda s: inside(s, "Actions") is not None, "the action menu")
    f.a.p.settle()
    for text in ("n", "a\r", "\r"):
        paste(f.a, text)
        f.a.p.settle(0.3)
        expect(inside(f.s, "Actions") is not None and not f.writes(), f"pasting {text!r} did something")
    f.is_state("before")


def pastes(t, send, want, before=""):
    """Paste in the editor: nothing is written before ^S, and then exactly this."""
    f = begin(t, TEXT)
    f.open()
    send(f)
    f.a.p.settle(0.3)
    expect(editing(f.s) and "Unsaved" not in message(f.s), "the paste closed the editor, or began to")
    expect(not f.writes(), "the paste saved")
    f.is_state("before")
    f.fire()
    f.applied()
    expect(len(f.writes()) == 1, f"{len(f.writes())} writes")
    got = t.repo.stored("D").decode()
    ok = got == want if isinstance(want, str) else want(got)
    expect(ok, f"stored {got!r}")


check("paste-newlines", "pasted newlines, as CR, LF or CRLF, are newlines in the text and don't save")(
    lambda t: pastes(t, lambda f: paste(f.a, " one\rtwo\nthree\r\nfour\r"), lambda s: s.rstrip("\n") == "rev D one\ntwo\nthree\nfour"))
check("paste-controls", "pasted ^S, ^D and Esc neither save nor discard, and the text around them is kept")(
    lambda t: pastes(t, lambda f: paste(f.a, " a\x13b\x04cd\x1b[31me\x1b"), lambda s: re.sub(r"[\x00-\x09\x0b-\x1f]|\[31m", "", s) == "rev D abcde\n"))


def in_pieces(*parts):
    def send(f):
        for p in parts:
            f.a.p.send(p)
            f.a.p.pump(0.005)
    return send


BODY = " one\rn e a\x13\rS\r"
SPLIT = lambda s: s.replace("\x13", "").rstrip("\n") == "rev D one\nn e a\nS"
check("paste-in-pieces", "a paste that arrives in pieces, its text and its last mark byte by byte, is still only text")(
    lambda t: pastes(t, in_pieces("\x1b[2", "00~", *BODY, *"\x1b[201~"), SPLIT))
_ESC = "with the kitty keyboard protocol on it takes a lone ESC for the Esc key at once: Esc closes the editor, and the pasted text runs as commands"
check("paste-split-mark", "a paste in the editor whose first byte arrives 5 ms before the rest is still only text", known_ts=_ESC)(
    lambda t: pastes(t, in_pieces("\x1b", "[200~" + BODY + "\x1b[201~"), SPLIT))


@check("paste-split-mark-graph", "a paste in the graph whose first mark arrives byte by byte, 5 ms apart: ignored", known_ts=_ESC)
def _(t):
    f = begin(t, NEW).review()
    in_pieces(*"\x1b[200~")(f)
    f.a.p.pump(0.6)
    f.a.write("n\x1b[201~")
    f.a.p.pump(2)
    expect(not f.writes(), f"a paste wrote: {f.writes()}")
    f.is_state("before")


@check("paste-split-mark-plain", "the same two in a terminal without the kitty keyboard protocol")
def _(t):
    f = begin(t, TEXT, t.start(kitty=False))
    f.goto("D")
    in_pieces(*"\x1b[200~")(f)
    f.a.p.pump(0.6)
    f.a.write("n\x1b[201~")
    f.a.p.pump(2)
    expect(not f.writes(), f"a paste wrote: {f.writes()}")
    f.open()
    in_pieces("\x1b", "[200~" + BODY + "\x1b[201~")(f)
    f.a.p.settle(0.3)
    expect(editing(f.s) and "one\nn e a\nS" in written(f.s) and not f.writes(), "the paste wasn't only text")


@check("paste-in-pieces-graph", "a paste in the graph that arrives in pieces, with a pause inside: ignored")
def _(t):
    f = begin(t, NEW).review()
    for part in ("\x1b[200~n", "e a\r", "\r", "S\r", "\x1b[201~"):
        f.a.p.send(part)
        f.a.p.pump(0.15)
    f.a.p.pump(1.5)
    expect(not f.writes(), f"a paste wrote: {f.writes()}")
    expect(browsing(f.s) and not editing(f.s), "a paste opened something")
    f.is_state("before")


@check("paste-then-save", "a paste and ^S right behind it, in one write: the whole text is saved, once")
def _(t):
    f = begin(t, TEXT)
    f.open()
    f.a.write("\x1b[200~ pasted\rlines\x1b[201~ typed\x13")
    f.applied()
    expect(len(f.writes()) == 1, f"{len(f.writes())} writes")
    expect(t.repo.stored("D") == b"rev D pasted\nlines typed\n", f"stored {t.repo.stored('D')!r}")


@each(PLANS, "paste-while-writing", "keys pasted during the write: no second write, and nothing else starts")
def _(t, plan):
    f = begin(t, plan).review()
    f.apply_held()
    for text in ("n", "\r", COMMANDS):
        paste(f.a, text)
        f.a.p.pump(0.1)
    f.shim.go()
    f.applied()
    f.a.p.pump(1)
    f.once()
    f.is_state("after")
    f.quit()


# ---- the destination keeps its description

KEPT = {"odd": (b"rev side\n\ntab\there\r\nesc \x1b[31mred \x01\x7f trailing  \n\n\n\tlast  \n", "tabs, control characters, CRLF, empty lines and trailing whitespace"),
        "spaces": (b"rev side  \n \n\t\n", "nothing but whitespace after its first line"),
        "wide": ("rev side\n\nünï 文件 👍\u200d \u2028 \u0085 \ufeff x\n".encode(), "wide, joined and invisible characters"),
        "empty": (b"", "an empty one, while the source has one")}


def store(t, name, text):
    t.repo.names()
    subprocess.run([REAL_JJ, "describe", "-r", t.repo.names()[name], "--stdin"], cwd=t.path, env=t.repo.env, input=text, check=True, capture_output=True)
    expect(t.repo.stored(name) == text, f"jj stored {t.repo.stored(name)!r}")


def keeps(t, plan, extra=None):
    was = t.repo.stored(plan.dest)
    f = begin(t, plan)
    if extra:
        f.choose()
        f.fill()
        extra(f)
        f.row("Apply")
        f.a.p.settle()
        f.a.p.pump(1.0 if t.port else 0)
    else:
        f.review()
    expect(not f.s.unknown - {"CSI t"} or not any("C1" in u for u in f.s.unknown), f"raw control characters on the screen: {f.s.unknown}")
    f.fire()
    f.finished()
    f.a.p.pump(1)
    expect(f.writes()[0].status == 0, f"jj refused: {message(f.s)[:200]}")
    got = t.repo.stored(plan.dest)
    expect(got == was, f"the description became {got!r}\n    from {was!r}")
    f.once()
    f.is_state("after")


for _name, (_bytes, _text) in KEPT.items():
    for _k, _plan in (("squash", Squash("D", "side")), ("form", Form("C", "side")))[:1 if _name in ("odd", "spaces") else 2]:  # describe_safety.py has the form's
        @check(f"{_k}-keeps-{_name}", f"{_k}: the destination keeps its description byte for byte: {_text}")
        def _(t, plan=_plan, text=_bytes):
            store(t, "side", text)
            keeps(t, plan)


@check("squash-keeps-dash", "squash: the destination keeps a description that starts with a dash", known_ts='it passes "--message" and the text apart, and jj takes the text for an option')
def _(t):
    store(t, "side", b"- a list\n- of two\n")
    keeps(t, Squash("D", "side"))


@check("squash-keeps-unended", "squash: the destination keeps a description without a final newline, as Git tools write them", known_ts="--message always ends the text with a newline")
def _(t):
    git = lambda *a, **k: subprocess.run(["git", "-c", "user.name=G", "-c", "user.email=g@example.com", *a], cwd=t.path, capture_output=True, check=True, **k).stdout.strip().decode()
    side = t.repo.commit("side")
    made = git("commit-tree", side + "^{tree}", "-p", side, input=b"rev git\n\nunended  ")
    git("update-ref", "refs/heads/from-git", made)
    t.repo.jj("git", "import")
    t.repo.names()["git"] = t.repo.read("log", "--no-graph", "-r", "from-git", "-T", "change_id")
    expect(t.repo.stored("git") == b"rev git\n\nunended  ", f"stored {t.repo.stored('git')!r}")
    keeps(t, Squash("D", "git"))


@check("form-keeps-looked", "form: the description's field opened and left with Esc: still byte for byte the same")
def _(t):
    store(t, "side", KEPT["odd"][0])

    def look(f):
        f.row("Description")
        f.a.press("enter")
        f.a.p.settle(0.3)
        f.a.press("esc")
        f.a.p.settle(0.3)
    keeps(t, Form("C", "side"), look)


@check("form-keeps-again", "form: a description typed and then given up with ^D: still byte for byte the same")
def _(t):
    store(t, "side", KEPT["odd"][0])

    def give_up(f):
        for keys in (["enter"], ["x", "ctrl+s" if t.port else "enter"], ["enter"], ["ctrl+d"]):
            f.row("Description")
            f.a.press(*keys, interval=0.1)
            f.a.p.settle(0.4)
        f.a.wait(lambda s: "Keep destination description" in s.text(), "the form says that it keeps the description")
        f.a.p.settle(0.4)
        f.a.wait(ready, "the preview", 15)
    keeps(t, Form("C", "side"), give_up)


@check("form-keeps-unsaved", "form: a description typed and left with Esc, not saved: still byte for byte the same")
def _(t):
    store(t, "side", KEPT["odd"][0])

    def abandon(f):
        f.row("Description")
        f.a.press("enter")
        f.a.p.settle(0.3)
        f.a.write("never saved")
        f.a.wait(lambda s: "never saved" in s.text(), "the typed text")
        f.a.press(*["esc"] * (2 if t.port else 1), interval=0.4)  # the port asks once
        f.a.wait(lambda s: "Keep destination description" in s.text(), "the form says that it keeps the description")
        f.a.p.settle(0.3)
    keeps(t, Form("C", "side"), abandon)


# ---- which files are squashed

NAMES = ["c [x] * ?.txt", "-dash.txt", 'quo"te.txt', "ünï 文件.txt", "back\\slash.txt", "sub/dir/f.txt"]


def grow(t, files, removed=()):
    """Give C more files, from the outside, before the app starts."""
    t.repo.names()
    here = t.repo.names()["X"]
    t.repo.jj("edit", t.repo.names()["C"])
    for name, text in files.items():
        (t.path / name).parent.mkdir(parents=True, exist_ok=True)
        (t.path / name).write_text(text)
    for name in removed:
        (t.path / name).unlink()
    t.repo.jj("status")
    t.repo.jj("edit", here)


@check("form-files-odd", "form: files whose names look like patterns, options or quotes are squashed by exactly those names, and their neighbours stay")
def _(t):
    grow(t, {**{n: "odd\n" for n in NAMES}, "c x  a.txt": "a neighbour the pattern would match\n", "sub/dir/g.txt": "stays\n"})
    f = begin(t, Form("C", "A", pick=NAMES, files=NAMES)).review()
    f.fire()
    f.applied()
    w = f.writes()[0].args
    given = w[w.index("--") + 1:]
    expect(len(f.writes()) == 1 and sorted(given) == sorted(map(literal, NAMES)), f"files given: {given}")
    f.is_state("after")
    left = t.repo.read("diff", "--name-only", "-r", t.repo.names()["C"]).splitlines()
    expect(sorted(left) == sorted(["c.txt", "shared.txt", "c x  a.txt", "sub/dir/g.txt"]), f"left in the source: {left}")


@check("form-files-newline", "form: a file with a newline and a tab in its name is squashed")
def _(t):
    controls(t, "new\nline\there.txt")


@check("form-files-control", "form: a file with an escape character in its name is squashed", known_ts=r"it writes it as \u001b, which jj's filesets refuse")
def _(t):
    controls(t, "new\x1b[31m.txt")


def controls(t, name):
    grow(t, {name: "odd\n"})
    f = begin(t, Form("C", "side"))
    f.goto("C")
    f.a.press("l")
    f.a.wait(lambda s: file_at(s) is not None, "the changed files")
    f.seek("new", lambda shown, name: name in shown)
    f.a.press("S")
    f.a.wait(in_form, "the form")
    f.fill()
    f.row("Apply")
    f.a.p.pump(1.0 if t.port else 0)
    f.fire()
    f.applied()
    w = f.writes()[0].args
    expect(len(w[w.index("--") + 1:]) == 1, f"files given: {w}")
    expect(name in json.loads("[" + t.repo.read("diff", "-r", t.repo.names()["side"], "-T", 'json(path) ++ ","').rstrip(",") + "]"), "it isn't in the destination")


@check("form-files-rename", "form: a renamed file is squashed whole, its old path too, as the review says")
def _(t):
    t.repo.names()
    t.repo.jj("edit", t.repo.names()["C"])
    (t.path / "a.txt").write_text("".join(f"line {i}\n" for i in range(30)))
    t.repo.jj("squash", "--from", "@", "--into", t.repo.names()["A"], "-u", "a.txt")
    (t.path / "a.txt").rename(t.path / "moved.txt")
    t.repo.jj("status")
    t.repo.jj("edit", t.repo.names()["X"])
    f = begin(t, Form("C", "B", pick=("moved.txt",), files=("moved.txt", "a.txt")))
    f.goto("C")
    f.a.press("l")
    f.a.wait(lambda s: file_at(s) is not None, "the changed files")
    f.seek("moved.txt", lambda shown, name: name in shown)
    f.a.press("S")
    f.a.wait(in_form, "the form")
    f.fill()
    f.row("Apply")
    f.a.p.pump(1.0 if t.port else 0)
    f.fire()
    f.applied()
    w = f.writes()[0].args
    expect(sorted(w[w.index("--") + 1:]) == sorted(map(literal, ("moved.txt", "a.txt"))), f"files given: {w}")
    f.is_state("after")


# ---- edits on disk before, during and after

@each(STAYS, "wc-pending", "files edited before the key: on disk and in the working copy's commit afterwards, and after jj undo")
def _(t, plan):
    a = t.start()
    f = begin(t, plan, a)
    kept = S.edited(t)
    f.review()
    f.fire()
    f.applied()
    f.once()
    kept("after the write")
    f.truth()
    t.repo.jj("undo")
    kept("after jj undo")


for _k, _plan in STAYS.items():
    for _phase, _text in (("before", "between the app's last check and the write"), ("after", "after the write's work, before it exits")):
        check(f"{_k}-wc-{'window' if _phase == 'before' else 'late'}", f"{_k}: files edited {_text}: on disk and in the working copy's commit afterwards")(
            lambda t, p=_plan, ph=_phase: S.edit_in_write(t, ph, p))


def where(t, name):
    """The changes that have this file as something they add or change."""
    return t.repo.read("log", "--no-graph", "-r", f"files({literal(name)})", "-T", 'change_id ++ "\\n"').split()


@each({"new": NEW, "edit": EDIT}, "wc", "files edited before the key, in the gap and after the work: each edit stays in the change that was the working copy then")
def _(t, plan):
    f = begin(t, plan)
    f.goto(plan.source)
    old = t.repo.names()["X"]
    t.edit("pending.txt", "before\n")
    f.shim.rule("write", "before")
    f.fire()
    f.held()
    t.edit("gap.txt", "in the gap\n")
    f.shim.go()
    f.applied()
    f.once()
    now = t.repo.read("log", "--no-graph", "-r", "@", "-T", "change_id")
    expect(now != old, "the working copy is still the same change")
    for name in ("pending.txt", "gap.txt"):
        expect(where(t, name) == [old], f"{name} is in {where(t, name)}, not in the change it was made in")
        expect(name not in t.repo.contents(), f"{name} is still on disk")
    t.edit("later.txt", "later\n")
    t.repo.jj("status")
    expect(where(t, "later.txt") == [now], "a later edit isn't in the new working copy")
    f.truth()
    f.quit()


@each({"new": NEW, "edit": EDIT}, "wc-late", "files edited after the work, before jj exits: they are in the new working copy and on disk")
def _(t, plan):
    f = begin(t, plan).review()
    f.apply_held("after")
    t.edit("late.txt", "late\n")
    f.shim.go()
    f.applied()
    f.a.p.pump(1)
    t.repo.jj("status")
    expect(where(t, "late.txt") == [t.repo.read("log", "--no-graph", "-r", "@", "-T", "change_id")], "the edit isn't in the new working copy")
    expect(t.repo.contents().get("late.txt") == b"late\n", "the edit is gone from the disk")
    f.truth()


@each({"new": NEW, "abandon": DROP, "squash": INTO}, "wc-race", "a file written at a random moment around the write, 14 times: always in a commit or on disk")
def _(t, plan):
    rng, seen = random.Random(f"{S.STORM['seed']} {plan}"), Counter()
    for n in range(14):
        f = begin(t, plan).review()
        at = rng.uniform(0, 0.4)
        began = time.time()
        f.fire()
        while (left := began + at - time.time()) > 0:
            f.a.p.pump(left)
        name, on_time = f"race-{n}.txt", time.time()
        t.edit(name, f"{n}\n")
        f.a.wait(lambda s: REFUSED.search(message(s)) or f.writes() and f.writes()[0].end, "the write, or a refusal", 15)
        for w in f.writes() or [None]:
            seen["refused" if not w else "before the write" if on_time < w.start else "during it" if on_time < w.end else "after it"] += 1
        t.repo.jj("status")
        expect(t.repo.contents().get(name) == f"{n}\n".encode() or where(t, name), f"the edit made {at * 1000:.0f} ms after the key is lost")
        f.once(len(f.writes()) and 1)
        f.a.p.close()
        t.running.clear()
        t.repo.jj("op", "restore", f.ops[0])
        time.sleep(1.05)  # see projected()
        shutil.rmtree(t.shim.home / "log")
        (t.shim.home / "log").mkdir()
    t.notes.append(", ".join(f"{v} {k}" for k, v in sorted(seen.items())))


# ---- files on disk: what the review says, what happens, and what jj does in a copy

def twin(t, args):
    """What the folder is after jj ran this in a copy of it."""
    copy = t.tmp / "copy"
    subprocess.run(["cp", "-a", "--reflink=auto", str(t.path), str(copy)], check=True)
    r = subprocess.run([REAL_JJ, *args], cwd=copy, env=t.repo.env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    expect(r.returncode == 0, f"jj in the copy: {r.stderr}")
    real, t.path = t.path, copy
    try:
        return disk(t)
    finally:
        t.path = real
        shutil.rmtree(copy)


HEADS = {"Deleted from disk": "deleted", "Changed": "changed", "Brought back": "restored"}


def told(s):
    """What the review says of files on disk: ({kind: number}, {kind: names}, {kind: number not named})."""
    rows = next(filter(None, (inside(s, "Review before applying"), form_rows(s))), None)
    expect(rows, "no review")
    at = next((i for i, r in enumerate(rows) if r.startswith("This changes files on disk")), None)
    counts, names, more, kind = {}, {}, {}, None
    for r in rows[at + 1:] if at is not None else []:
        head = re.fullmatch(r"(.+) \((\d+)\):", r)
        if head and head[1] in HEADS and not r.startswith(" "):
            kind = HEADS[head[1]]
            counts[kind], names[kind], more[kind] = int(head[2]), [], 0
        elif kind and re.fullmatch(r"  … and \d+ more", r):
            more[kind] = int(re.search(r"\d+", r)[0])
        elif kind and r.startswith("  "):
            names[kind].append(r[2:])
        elif kind:
            break
    return counts, names, more


def on_disk(t, plan, prepare, tell, some=True):
    prepare(t)
    t.repo.jj("status")
    f = begin(t, plan, t.start(TALL)).review()
    counts, names, more = told(f.s)
    before, copy = disk(t), twin(t, f.args)
    f.fire()
    f.applied()
    f.once()
    f.is_state("after")
    after = disk(t)
    real = U.change(before, after)
    expect(after == copy, f"not the files jj leaves in a copy: {U.change(copy, after)}")
    expect(any(real.values()) == some, f"changed on disk: {real}")
    if tell:
        for kind, files in real.items():
            shown = {U.shown(x) for x in files}
            listed = [next((x for x in shown if n.endswith("…") and len(n) > 40 and x.startswith(n[:-1])), n) for n in names.get(kind, [])]  # a long name is cut
            expect(counts.get(kind, 0) == len(files), f"{len(files)} files {kind}, but the review said {counts.get(kind, 0)}: {sorted(shown)[:5]}")
            expect(len(set(listed)) == len(listed) and set(listed) <= shown, f"wrong names under {kind}: {sorted(set(listed) - shown)[:5]}, on disk {sorted(shown)[:8]}")
            expect(len(listed) + more.get(kind, 0) == len(files) and len(listed) >= min(20, len(files)), f"{len(listed)} listed and {more.get(kind, 0)} more, of {len(files)} {kind}")
    f.a.p.pump(1.0 if t.port else 0.3)
    g = Flow(t, UNDO, f.a).review()
    g.a.press("enter")
    g.a.wait(lambda s: browsing(s) and "Undid" in message(s), "the undo is applied", 15)
    g.finished()
    expect(disk(t) == before, f"u didn't bring the files back: {U.change(before, disk(t))}")
    g.quit()


def names(t):
    for n in U.ODD:
        if "Undo" not in n:
            (t.path / n).write_text("odd\n")


def lots(t):
    U.commit(t, {f"many/edit{i:02}": f"{i}\n" for i in range(26)} | {f"many/gone{i:02}": f"{i}\n" for i in range(27)})
    for i in range(25):
        t.edit(f"many/new{i:02}", "new\n")
    for i in range(26):
        t.edit(f"many/edit{i:02}", "edited\n")
    for i in range(27):
        (t.path / f"many/gone{i:02}").unlink()


def ignored(t):
    U.commit(t, {".gitignore": "*.log\nout/\n"})
    U.basic(t)
    t.edit("mine.log", "mine\n")
    (t.path / "out").mkdir()
    t.edit("out/built", "built\n")


def sparse(t):
    U.commit(t, {"in/one": "1\n", "outside/two": "2\n"})
    t.repo.jj("new", "--no-edit", "-m", "unused", "@")
    t.edit("in/one", "edited\n")
    t.edit("outside/two", "edited\n")
    t.edit("outside/new", "new\n")
    t.repo.jj("status")
    t.repo.jj("sparse", "set", "--clear", "--add", "in", "--add", "x.txt")


def quiet(t):
    pass


TIP, WHOLE = Abandon("X", gone=("X",)), Squash("X", "side", gone=("X",))


def on_tip(prepare):
    """For a prepare that commits: the working copy is then a change of another name."""
    def fn(t):
        t.repo.names()
        prepare(t)
        t.repo.jj("describe", "-m", "rev tip")
        t.repo.named["tip"] = t.repo.read("log", "--no-graph", "-r", "@", "-T", "change_id")
    return fn


DISKS = {
    "abandon-disk-edits": (TIP, U.basic, "the working copy with an edited, a new and a deleted file"),
    "abandon-disk-kinds": (TIP, U.kinds, "with a rename, an executable bit, links, folders, a binary and an empty file"),
    "abandon-disk-names": (TIP, names, "with names that try to look like something else"),
    "abandon-disk-many": (Abandon("tip"), on_tip(lots), "with 25 new, 26 edited and 27 deleted files: the numbers right, 20 of each named"),
    "abandon-disk-ignored": (Abandon("tip"), on_tip(ignored), "with files jj ignores, which stay"),
    "abandon-disk-sparse": (Abandon("tip"), on_tip(sparse), "in a sparse working copy, where only files on disk count"),
    "abandon-disk-parent": (DROP, quiet, "the working copy's parent"),
    "squash-disk-away": (WHOLE, U.basic, "the edited working copy into another branch: the edits leave the disk"),
    "squash-disk-parent-away": (INTO, quiet, "the working copy's parent into another branch"),
    "squash-disk-in": (Squash("C", "A", gone=("C",)), quiet, "another branch into an ancestor: files appear and change"),
    "form-disk-in": (FORM, quiet, "one file of another branch into an ancestor: it alone appears"),
    "form-disk-out": (Form("X", "side", pick=("new file.txt", "x.txt"), files=("new file.txt", "x.txt")), U.basic, "two of the working copy's files into another branch: they alone leave the disk")}
for _name, (_plan, _prepare, _text) in DISKS.items():
    check(_name, f"{_plan.verb}, {_text}: the folder is then as in a copy where jj ran the command, and u brings it back")(
        lambda t, p=_plan, q=_prepare: on_disk(t, p, q, False))
    check(_name + "-told", "the same, and the review named every file that vanished, changed or appeared, and no other", known_ts=U.TS)(
        lambda t, p=_plan, q=_prepare: on_disk(t, p, q, True))
for _name, _plan, _text in (("abandon-disk-elsewhere", Abandon("side"), "a change on another branch"), ("squash-disk-same", Squash("X", "D"), "the working copy into its parent"),
                            ("squash-disk-elsewhere", Squash("C", "side"), "between two other branches")):
    check(_name, f"{_plan.verb}, {_text}: no file changes, and the review says nothing about files on disk")(lambda t, p=_plan: on_disk(t, p, quiet, True, False))


for _size in ((80, 24), (40, 12)):
    @check(f"abandon-disk-{_size[0]}x{_size[1]}", "in a small terminal the warning and its numbers are on the review's first screen", known_ts=U.TS)
    def _(t, size=_size):
        U.basic(t)
        t.repo.jj("status")
        a = t.start(size, wait=False)
        a.wait(lambda s: S.apps.ready(s) and browsing(s), "the graph", 15)
        a.p.settle(0.5)
        a.press("a")
        a.wait(lambda s: "Enter apply" in s.text() or "This changes files" in s.text(), "the review", 15)
        a.p.settle(0.3)
        text = re.sub(r"\s+", " ", " ".join("".join(c[0] for c in r) for r in a.s.cells).replace("│", " "))
        expect("changes files on disk" in text and "2 files deleted, 1 brought back" in text, f"not on the first screen: {text}")


@check("abandon-disk-unknown", "when jj can't say which files change, there is no review to apply", known_ts="the original doesn't ask jj which files change")
def _(t):
    U.basic(t)
    t.repo.jj("status")
    f = begin(t, TIP)
    f.goto("X")
    f.shim.rule("preview", "fail", "Error: refused the preview\n")
    f.a.press("a")
    f.a.p.pump(2)
    f.a.press("enter")
    f.a.p.pump(1.5)
    expect(not f.writes(), "it was applied without knowing the files")
    f.is_state("before")


# ---- faults to plant in the original

SRC = S.SRC
SRC.update(form="src/history/history-form.ts")
WRITE = S.WRITE
VERBS = '["new", "edit", "describe", "abandon", "squash"].includes(args[0]!)'
KEEP = ("jj", "  const { timeoutMs = 30_000,", f"  if ({VERBS}) (globalThis as any).write = proc;\n  const {{ timeoutMs = 30_000,")
ONKEY = "  function onKey(key: KeyEvent) {"
SIGNALS = ("app", ONKEY, "  for (const s of [\"SIGTERM\", \"SIGINT\", \"SIGQUIT\"] as const) process.on(s, () => stop());\n" + ONKEY)
STAGED = "    const trees = prepared.kind"
MAIN_PASTE = '  renderer.keyInput.on("keypress", onKey);'
AS_KEYS = ("app", MAIN_PASTE, MAIN_PASTE + """
  renderer.keyInput.on("paste", (event: any) => {
    if (WHEN) return;
    for (const c of new TextDecoder().decode(event.bytes)) {
      const name = c === "\\r" || c === "\\n" ? "return" : c === "\\x13" ? "s" : c;
      onKey({ name, sequence: c, ctrl: c === "\\x13", shift: false, meta: false, option: false, preventDefault() {} } as any);
    }
  });""")
CORE = "*-applies* *-twice *-five *-held *-while-slow *-fails *-dies *-silent *-mute *-look-*"
FAULTS = {
    "no-operation-check": (*S.FAULTS["no-operation-check"], "*-stale-*"),
    "no-snapshot-check": (*S.FAULTS["no-snapshot-check"], "*-stale-* *-wc*"),
    "no-revision-check": ("a changed revision isn't noticed", [("repo", "      throw new Error(\"The selected revision has changed.", "      if (false) throw new Error(\"The selected revision has changed.")], "*-stale* *-dies describe-* *-timeout-done"),
    "retry": (*S.FAULTS["retry"], CORE + " *-immutable *-timeout* *-killed-*"),
    "apply-twice": (*S.FAULTS["apply-twice"], CORE + " *-paste-* *-moved-on"),
    "press-twice": ("a key pressed during a write begins another", [
        ("app", "  async function run(label: string | null, action: () => Promise<void>, quiet = false) {\n    if (isBusy() || stopped) return;", "  async function run(label: string | null, action: () => Promise<void>, quiet = false) {\n    if (stopped) return;"),
        ("app", '    if (isBusy()) return;\n    if (action === "loadMore")', '    if (action === "loadMore")'),
        ("app", "    if (isBusy()) { key.preventDefault(); return; }\n    if (state.discard", "    if (state.discard"),
        ("app", "  async function submit() {\n    if (isBusy()) return;", "  async function submit() {"),
        ("review", "if (this.applying || this.state.kind === \"disposed\") return null;", "if (this.state.kind === \"disposed\") return null;"),
        ("review", "if (this.state !== pending) return null;\n      this.state = { kind: \"ready\", prepared };", "this.state = { kind: \"ready\", prepared };")], CORE + " *-moved-on* new-menu"),
    "quit-at-once": (*S.FAULTS["quit-at-once"], "*-quit-*"),
    "quit-kills": ("quitting kills the write", [KEEP, ("app", S.STOP, S.STOP + S.KILL), SIGNALS], "*-quit-* *storm*"),
    "esc-kills": ("a key during the write kills it", [KEEP, ("app", ONKEY, ONKEY + "\n    if (review.applying && key.name !== \"return\")" + S.KILL)], "*-moved-on* *-while-slow"),
    "attached": (*S.FAULTS["attached"], "*-quit-* *storm*"),
    "orphan": (*S.FAULTS["orphan"], "*-quit-* *-applies *-look-*"),
    "preview-writes": (*S.FAULTS["preview-writes"], "squash-* form-*"),
    "look-adds-operation": ("preparing leaves an operation", [("repo", STAGED, "    await run(this.root, [\"new\", \"--no-edit\", \"@\"]);\n" + STAGED), ("repo", "if (await this.operationId() !== operationId) throw", "if (false) throw")], CORE + " edit-menu *-moved-while-prepared paste-*"),
    "look-touches-files": ("preparing writes a file", [("repo", STAGED, "    await Bun.write(`${this.root}/x.txt`, \"touched\\n\");\n" + STAGED)], CORE + " *-disk-* *-wc*"),
    "look-moves-ref": ("preparing sets a Git ref", [("repo", STAGED, "    await Bun.spawn([\"git\", \"update-ref\", \"refs/heads/leak\", \"HEAD\"], { cwd: this.root }).exited;\n" + STAGED)], "*-look-* *-applies"),
    "editor-saves": ("leaving the editor saves it", [("app", '    else if (key.name === "escape") { key.preventDefault(); goBack(); }\n    else if (key.name === "return") { key.preventDefault(); descriptionInput.newLine(); }', '    else if (key.name === "escape") { key.preventDefault(); void submit(); }\n    else if (key.name === "return") { key.preventDefault(); descriptionInput.newLine(); }')], "describe-*"),
    "editor-closes": ("the editor closes before jj has answered", [("app", "      if (await review.prepare({ kind: \"describe\", revision: current.revision, description: value }))", "      closePrompt();\n      if (await review.prepare({ kind: \"describe\", revision: current.revision, description: value }))")], "describe-*"),
    "editor-cleared": ("a failed save empties the editor", [("app", "      if (prompt.kind === \"confirm\" && prompt.edit) prompt.edit();", "      if (prompt.kind === \"describe\") descriptionInput.setText(\"\");\n      if (prompt.kind === \"confirm\" && prompt.edit) prompt.edit();")], "describe-*"),
    "editor-refreshed": ("a poll resets the editor", [("app", "    if (stopped || checkingUpdates || isBusy() || !idle() || list.dragActive) return;", "    if (prompt.kind === \"describe\") descriptionInput.setText(prompt.original);\n    if (stopped || checkingUpdates || isBusy() || !idle() || list.dragActive) return;")], "describe-beside-* describe-applies*"),
    "description-trimmed": ("the description is trimmed", [("mut", '"--message", action.description]; break;\n    case "new"', '"--message", action.description.split("\\n").map(l => l.trim()).join("\\n")]; break;\n    case "new"')], "describe-* paste-*"),
    "paste-is-keys": ("a paste is taken for keys", [("app", MAIN_PASTE, AS_KEYS[2].replace("WHEN", "false"))], "paste-* *-paste-* describe-huge"),
    "paste-enter-saves": ("a pasted newline or ^S saves", [("app", MAIN_PASTE, MAIN_PASTE + '\n  renderer.keyInput.on("paste", (event: any) => { if (prompt.kind === "describe" && /[\\r\\n\\x13]/.test(new TextDecoder().decode(event.bytes))) void submit(); });')], "paste-* describe-huge"),
    "paste-applies": ("a pasted Enter applies a review", [("app", MAIN_PASTE, MAIN_PASTE + '\n  renderer.keyInput.on("paste", (event: any) => { if (/[\\r\\n]/.test(new TextDecoder().decode(event.bytes))) { if (prompt.kind === "confirm") void submit(); else if (prompt.kind === "form") void applyReviewed().catch(() => {}); } });')], "*-paste-* paste-*"),
    "short-ids": ("the write uses shortened commit IDs", [("repo", WRITE, "else await run(this.root, mutationArgs(prepared.action).map(a => /^[0-9a-f]{40}$/.test(a) ? a.slice(0, 12) : a));")], CORE),
    "change-ids": ("the write names changes instead of commits", [("repo", WRITE, "else { const a = prepared.action as any; await run(this.root, mutationArgs(a).map(x => x === a.revision?.commitId ? a.revision.changeId : x === a.parent?.commitId ? a.parent.changeId : x === a.destination?.commitId ? a.destination.changeId : x)); }")], CORE + " *-window-*"),
    "wrong-way": ("a squash goes the other way", [("mut", '"--from", action.revision.commitId, "--into", action.destination.commitId, "--message"', '"--from", action.destination.commitId, "--into", action.revision.commitId, "--message"')], "squash-* form-*"),
    "all-files": ("the form's files are ignored", [("mut", "action.description, \"--\", ...action.files.map(literalPath)]; break;\n    case \"split\"", "action.description, \"--\"]; break;\n    case \"split\"")], "form-*"),
    "files-as-patterns": ("files are passed as they are", [("mut", "action.description, \"--\", ...action.files.map(literalPath)]; break;\n    case \"split\"", "action.description, \"--\", ...action.files]; break;\n    case \"split\"")], "form-*"),
    "rename-halved": ("a rename's old path is left out", [("repo", '(action.kind === "split" || action.kind === "squash") && action.files.length) prepared', '(action.kind === "split") && action.files.length) prepared')], "form-files-*"),
    "destination-cleaned": ("the destination's description is written as it is shown", [("mut", '"--into", action.destination.commitId, "--message", action.description', '"--into", action.destination.commitId, "--message", action.description.replace(/[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f]/g, "")')], "squash-keeps-* form-keeps-*"),
    "destination-trimmed": ("trailing whitespace of the destination's description goes", [("mut", '"--into", action.destination.commitId, "--message", action.description', '"--into", action.destination.commitId, "--message", action.description.split("\\n").map(l => l.trimEnd()).join("\\n").trimEnd()')], "squash-keeps-* form-keeps-*"),
    "destination-combined": ("both descriptions are kept", [("mut", '"--into", action.destination.commitId, "--message", action.description', '"--into", action.destination.commitId, "--message", action.description + "\\n" + action.revision.description')], "squash-* form-*"),
    "edit-lost": ("a description saved in the form isn't given to jj", [("form", "this.draft.keepDescription ? this.destination.description : this.draft.description", "this.destination.description")], "form-*"),
    "unsaved-edit-used": ("a description left with Esc in the form is saved", [("form", 'if (this.mode.kind === "fields") return "close";', 'if (this.mode.kind === "fields") return "close";\n      if (this.mode.kind === "description" && this.draft.kind === "squash" && this.input.value) { this.draft.keepDescription = false; this.draft.description = this.input.value; void this.updatePreview(); }')], "form-*"),
    "given-up-edit-used": ("^D in the form doesn't go back to the destination's description", [("form", "this.draft.keepDescription = key.ctrl;", "this.draft.keepDescription = false;")], "form-*"),
    "unedited-changed": ("a description nobody edited gets a word", [("mut", '"--into", action.destination.commitId, "--message", action.description', '"--into", action.destination.commitId, "--message", action.description + " x"')], "squash-* form-*"),
    "descendants-too": ("abandon takes the descendants", [("mut", '["abandon", action.revision.commitId]', '["abandon", action.revision.commitId + "::"]')], "abandon-*"),
    "bookmarks-kept": ("abandon keeps bookmarks elsewhere", [("mut", '["abandon", action.revision.commitId]', '["abandon", "--retain-bookmarks", action.revision.commitId]')], "abandon-*"),
    "new-inserted": ("n inserts the change below the children", [("mut", '["new", action.parent.commitId]', '["new", "--insert-after", action.parent.commitId]')], "new-*"),
    "edit-news": ("e makes a child", [("mut", '["edit", action.revision.commitId]', '["new", action.revision.commitId]')], "edit-*"),
    "sigkill-at-once": (*S.FAULTS["sigkill-at-once"], "*-timeout*"),
    "timeout-forever": ("a write has no timeout", [("jj", "timedOut = true; stop();", f"timedOut = true; if (!{VERBS}) stop();")], "*-timeout*"),
    "failure-is-success": ("a failed write is taken for a success", [("repo", WRITE, "else await run(this.root, mutationArgs(prepared.action)).catch(() => {});")], "*-fails *-immutable *-dies *-timeout *-killed-* *-timeout-during"),
    "goes-by-words": ("a squash is judged by the words jj prints", [("repo", WRITE, WRITE + " if ((prepared.action as any).description?.includes(\"Nothing changed.\")) throw new Error(\"Nothing was squashed\");")], "squash-* form-*"),
    "errors-hidden": (*S.FAULTS["errors-hidden"], "*-fails *-immutable *-stale-* *-preview-* *-timeout"),
    "stuck-after-error": (*S.FAULTS["stuck-after-error"], "*-fails *-immutable *-preview-* *-stale-prepared *-dies"),
    "no-refresh": (*S.FAULTS["no-refresh"], CORE + " *-window-* *-moved-on* *-menu"),
    "two-steps": (*S.FAULTS["two-steps"], "*storm* *-applies* *-menu *-mute *-race"),
    "files-ignored": (*S.FAULTS["files-ignored"], "*-wc* *-disk-* *-applies*"),
    "edits-overwritten": ("the write starts by taking the files back to the last snapshot", [("repo", WRITE, "else { await Bun.spawn([\"git\", \"clean\", \"-fdq\"], { cwd: this.root }).exited; " + WRITE[5:] + " }")], "*-wc* *-window-edit *-disk-*"),
    "disk-later": ("files are left behind on disk", [("repo", WRITE, WRITE + "\n    await Bun.write(`${this.root}/left.txt`, \"left\\n\");")], "*-disk-* *-wc*"),
}
S.FAULTS.clear()
S.FAULTS.update(FAULTS)
S.STORM_FAULTS = {"two-steps", "quit-kills", "attached"}
S.SLOW_FAULTS = {"failure-is-success", "sigkill-at-once", "timeout-forever", "retry", "no-revision-check"}
for _n in OTHERS:
    del S.CHECKS[_n]

if __name__ == "__main__":
    S.__doc__ = __doc__
    sys.exit(S.main())