"""Compare two apps' screens cell by cell over the same keys, on identical copies of a repository.

  parity.py [--a ts] [--b blood] [--only TEXT] [--show N] [--jobs N] [--json FILE]      apps as in apps.py

Differences are counted per region (header, status, hint, graph, preview, footer and the frames over them) and as characters,
colours and attributes apart, with the text cursor's place on its own, so an accepted difference in one place can't hide another. `--a ts --b ts` measures the
noise of the method and must report none. Ends with status 1 if any visible cells or the text cursor differ.
For the original against the port every differing screen gets its causes, see CAUSES; then only the intended ones end with 0.
Every row of the port's is looked up in what the original shows on that fixture, so a part of the scenarios needs --seen."""
import argparse, collections, fcntl, json, os, pickle, re, shutil, tempfile, subprocess, sys, time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from multiprocessing import get_context
import apps, fixtures

SIZES = [(150, 40), (80, 24), (220, 60)]
J, PAGE = ["j"], ["pagedown"]
# jj puts these into every commit and operation it makes, so both apps get the same IDs, times and durations.
FIXED = {"JJ_TIMESTAMP": "2024-01-02T03:04:05+00:00", "JJ_OP_TIMESTAMP": "2024-01-02T03:04:05+00:00", "JJ_RANDOMNESS_SEED": "4711"}
# What has to show after steps labelled like this, or the scenario compares something else than it says.
PROOF = {": review": "┌─ Review", ": list": "┌─ Choose", ": apply": "Rebased|Undid t", ": refused": "Error", ": done": "Create(d|…)|Saved t|Abandon(ed|…)|Squashe"}
BUSY = re.compile(r"Loadin|Prepari|Applyin|Searching…|Finding [rm]|Creatin|Switching w|Navigating")  # a narrow status line cuts them to eight columns
# The frames over the panes, by the start of their titles, and the region that each one is.
BOXES = {"Review": "review", "Describe": "editor", "Revset": "revset field", "Actions": "menu", "Choose": "list", "Squash changes": "form", "Help": "help"}


def scenarios():
    """(name, fixture, size, colours answered, steps). A step is (label, keys); the screen is compared after each.
    "ts:KEY" and "blood:KEY" are pressed in that app only.
    Besides keys, "pause" waits until the port accepts Enter in a review, and "size:80x24" resizes ("size:": as at first)."""
    count = {f: len(changes(f)) for f in ("small", "rich", "config-revset", "bigdiff")}
    walk = lambda f: [("start", [])] + [(f"j{i}", J) for i in range(1, count[f])]
    for size in SIZES:
        yield "walk", "rich", size, True, walk("rich")
    yield "walk", "rich", (150, 40), False, walk("rich")
    yield "walk", "small", (150, 40), True, walk("small")
    yield "walk", "config-revset", (100, 30), True, walk("config-revset")
    yield "start", "empty", (100, 30), True, [("start", [])]
    # Every diff in the fixture to its end, so wrapping, gutters and window edges are all compared.
    yield "pages", "rich", (150, 40), True, [("start", [])] + [s for i in range(1, count["rich"]) for s in ((f"j{i}", J), (f"j{i} page1", PAGE), (f"j{i} page2", PAGE), (f"j{i} page6", PAGE * 4))]
    yield "lines", "small", (80, 24), True, [("j", J), ("tab", ["tab"])] + [(f"line {i}", J) for i in range(1, 30)] + [("up 3", ["k"] * 3), ("back", ["tab"]), ("k", ["k"])]
    yield "keys", "rich", (120, 35), True, [
        ("down 5", ["down"] * 5), ("up 2", ["up"] * 2), ("hide", ["p"]), ("hidden j", J), ("hidden tab", ["tab"]), ("show", ["p"]),
        ("tab", ["tab"]), ("hide focused", ["p"]), ("show again", ["p"]), ("@", ["@"]), ("bottom", J * 200), ("past the end", J),
        ("page up", ["pageup"]), ("top", ["k"] * 200), ("refresh", ["ctrl+r"]), ("load more", ["ctrl+l"])]
    yield "help", "small", (150, 40), True, [("?", ["?"]), ("scroll", J * 5), ("close", ["esc"]), ("again", ["?", "?"])]
    yield "help", "small", (80, 24), True, [("?", ["?"])]
    yield "ends", "rich", (120, 35), True, [("j2", J * 2), ("end", ["end"]), ("home", ["home"]), ("end j", ["end", "j"]), ("end k", ["end", "k"]), ("tab end", ["tab", "end"]), ("up", ["k"]), ("home", ["home"]), ("tab", ["tab"])]
    yield "ends", "small", (80, 24), True, [("j", J), ("tab end", ["tab", "end"]), ("page up", ["pageup"]), ("home", ["home"]), ("tab end", ["tab", "end"]), ("home", ["home"]), ("help end", ["?", "end"]), ("home", ["home"]), ("close", ["esc"])]
    yield "large", "large", (150, 40), True, [("start", []), ("j60", J * 60), ("more", ["ctrl+l"]), ("j250", J * 250), ("k30", ["k"] * 30), ("@", ["@"])]
    big = next(i for i, c in enumerate(changes("bigdiff")) if "case-bigdiff" in c)
    yield "bigdiff", "bigdiff", (150, 40), True, [("open", J * big)] + [(f"page {n}", PAGE * 10) for n in range(10, 101, 10)] + [("back up", ["pageup"] * 5)]
    for size in [(60, 15), (40, 10), (26, 8), (20, 5), (10, 3)]:
        yield "tiny", "rich", size, True, [("start", []), ("j3", J * 3), ("page", PAGE)]
    for fixture in ("small", "rich", "large"):
        for name, steps in rebasing(fixture).items():
            for size, colors in [*((size, True) for size in SIZES), ((40, 10), True), ((150, 40), False)]:
                yield f"rebase {name}", fixture, size, colors, steps
    for fixture in ("small", "rich", "large", "files"):
        for name, steps in everyday(fixture).items():
            for size, colors in [*((size, True) for size in SIZES), ((40, 10), True), ((150, 40), False)]:
                yield f"local {name}", fixture, size, colors, steps


def rebasing(fixture):
    """The tours through rebase and undo on one fixture, as {name: steps}. Rows are found by subject; the cursor is tracked."""
    subjects = [json.loads(c) for c in changes(fixture)]
    row = lambda text: 0 if text == "@" else len(subjects) - 1 if text == "root" else next(i for i, s in enumerate(subjects) if s.startswith(text))
    at = [0]

    def to(text, start=None):
        """Move the cursor to this subject's row, from where the last move left it or from `start`."""
        n, at[0] = row(text) - (row(start) if start else at[0]), row(text)
        return (f"to {text}", J * n if n > 0 else ["k"] * -n)

    # source, then what to put it onto, before, after, and between; the second of a pair is a child of the first
    source, onto, before, after, between = {
        "small": ("change 07", "change 04", "change 05", "change 03", ("change 02", "change 03")),
        "rich": ("case-conflict-left", "case-hostile-desc", "case-merge-two", "case-side-branch-2", ("case-side-branch-0", "case-merge-two")),
        "large": ("@", "commit 9995", "commit 9990", "side branch 199", ("commit 9993", "commit 9994")),
    }[fixture]

    def review(label, scrolls=2):
        if fixture == "large" and "onto" not in label:  # all but the working copy is immutable there, so jj refuses
            return [(f"{label}: refused", ["enter"])]
        return [(f"{label}: review", ["enter"])] + [(f"{label}: page {n + 1}", PAGE) for n in range(scrolls)] + [(f"{label}: back up", ["pageup"] * (scrolls + 1)), (f"{label}: esc", ["esc"])]

    choose = [to(source), ("r", ["r"]), ("itself", ["enter"]), ("tab", ["tab"]), ("m before", ["m"]), ("m after", ["m"]), ("m between", ["m"]), ("m onto", ["m"]),
              to(onto), ("before", ["m"]), ("after", ["m"]), ("between", ["m"]), ("second", ["enter"]), to(before), ("back to the first", ["esc"]), ("onto", ["m"]), ("no scope", ["tab"]),
              ("page", PAGE), ("page up", ["pageup"]), ("ignored", ["@", "?", "q", "r", "u", "home", "end"]), ("hide", ["p"]), ("hidden down", J), ("show", ["p"]),
              ("smaller", ["size:100x30"]), ("tiny", ["size:30x9"]), ("as before", ["size:"]), ("load more", ["ctrl+l"]), ("to the top", ["k"] * 60), ("to the root", J * 60), ("cancel", ["esc"])]
    at[0] = 0
    reviews = [to(source), ("r", ["r"]), to(onto), *review("onto"), ("scope", ["tab"]), *review("onto, tree"), ("before", ["m"]), to(before), *review("before, tree"), ("no scope", ["tab"]), *review("before"),
               ("after", ["m"]), to(after), *review("after"), ("scope", ["tab"]), *review("after, tree"), ("between", ["m"]), to(between[0]), ("second", ["enter"]), to(between[1]), *review("between, tree"),
               ("no scope", ["tab"]), *review("between"), ("back to the first", ["esc"]), ("onto again", ["m"]), to(onto, between[0]), ("last: review", ["enter"]), ("refreshed: review", ["p"]),
               ("ignored: review", ["j", "k", "tab", "@", "?", "q", "u"]), ("smaller: review", ["size:100x30"]), ("as before: review", ["size:"]), ("back", ["esc"]), ("cancel", ["esc"])]

    def applying(keys, *rows):
        at[0] = 0
        first = [to(source), ("r", ["r"]), ("target", keys), to(rows[0])]
        return first + ([("second", ["enter"]), to(rows[1])] if len(rows) > 1 else []) + [("rebase: review", ["enter"]), ("rebase: apply", ["pause", "enter"])]

    undo = lambda label: [(f"{label}: review", ["u"]), (f"{label}: apply", ["pause", "enter"])]
    tours = {"choose": choose, "review": reviews,
             "apply onto": applying(["tab"], onto) + [("move", J), ("undo: review", ["u"]), ("undo, page: review", PAGE), ("undo: esc", ["esc"]), *undo("undo"), *undo("undo the undo"), ("move again", J), *undo("and back")]}
    if fixture != "large":
        tours |= {"apply before": applying(["m"], before) + undo("undo"), "apply after": applying(["m", "m"], after) + undo("undo"),
                  "apply between": applying(["m"] * 3 + ["tab"], *between) + [("help", ["?"]), ("close", ["esc"])]}
    return tours


def everyday(fixture):
    """The tours through the keys of everyday local work on one fixture, as {name: steps}."""
    subjects = [json.loads(c) for c in changes(fixture)]
    row = lambda text: 0 if text == "@" else next(i for i, s in enumerate(subjects) if s.startswith(text))
    go = lambda text: (f"to {text}", J * row(text))
    # a change to work on, one to squash it into, one with a longer diff, one with a longer description, and one with several parents
    source, into, diff, long, merge, word, bookmark = {
        "small": ("change 07", "change 04", "change 07", "change 11", None, "change 0", "main"),
        "rich": ("case-conflict-left", "case-side-branch-2", "case-many-hunks", "case-long-desc", "case-merge-five", "side", "side/"),
        "large": ("@", "commit 9995", "commit 9995", "@", "merge block 199", "commit 99", "main"),
        "files": ("files: fork", "files: merge", "files: every kind", "files: fork", "files: merge", "files", "odd"),
    }[fixture]
    fixed = fixture == "large"  # all but the working copy is immutable there
    clear, menu = ["ctrl+e", "ctrl+u"], lambda label, text: [(label, ["space"]), (f"{label} /", ["/"]), (f"{label} {text}", list(text))]
    down = row(into) - row(source)
    tours = {
        "files": [go(diff), ("l", ["l"]), ("j", J), ("mark", ["space"]), ("mark two", ["j", "space"]), ("k", ["k"]), ("page", PAGE), ("half back", ["ctrl+u"]), ("line", ["ctrl+n"]), ("tab", ["tab"]), ("line", J), ("tab back", ["tab"]),
                  ("/", ["/"]), ("typed", ["t"]), ("typed on", ["x"]), ("kept", ["enter"]), ("/ again", ["/"]), ("none", ["q", "漢", "?"]), ("before", ["esc"]), ("all", ["esc"]), ("clear", ["c"]), ("clear again", ["c"]),
                  ("hide", ["p"]), ("hidden j", J), ("show", ["enter"]), ("ignored", ["n", "e", "a", "u", "@", "[", "L", "w", "home", "end"]), ("help", ["?"]), ("help closed", ["esc"]),
                  ("smaller", ["size:100x30"]), ("tiny", ["size:30x9"]), ("as before", ["size:"]), ("closed", ["h"]), ("closed for sure", ["esc"]), ("right", ["right"]), ("left", ["left"]), ("next", J), ("l there", ["l"]), ("l closes", ["l"])],
        "describe": [go(long), ("editor", ["enter"]), ("typed", [" and 漢字 é 😀 more"]), ("lines", ["enter", "enter", "- a", "enter", "- b"]), ("up", ["up"] * 3), ("start", ["ctrl+a"]), ("word", ["ctrl+f"] * 14 + ["ctrl+w"]), ("top", ["up"] * 30), ("long", ["word " * 60]), ("down", ["down"] * 40),
                     ("pasted", ["\x1b[200~a\r\n\tbc\x07\n\n\n\x1b[201~"]), ("smaller", ["size:100x30"]), ("tiny", ["size:30x9"]), ("as before", ["size:"]), ("asks", ["esc"]), ("goes on", ["x"]), ("asks again", ["esc"]), ("dropped", ["esc"]), ("again", ["enter"]), ("closed", ["esc"])],
        "revset": [("L", ["L"]), ("tab", ["tab"]), ("tab 6", ["tab"] * 6), ("back", ["up"]), ("closed", ["esc"]), ("L again", ["L"]), ("m", ["m"]), ("ma", ["a"]), ("name", [*clear, bookmark]), ("chosen", ["tab"]), ("bad", [*clear, "nope("]), ("error", ["enter"]), ("corrected", ["ctrl+h"]), ("unknown", [*clear, "no-such-name | @"]), ("its error", ["enter"]),
                   ("smaller", ["size:100x30"]), ("tiny", ["size:30x9"]), ("as before", ["size:"]), ("closed again", ["esc"]), ("last error", ["ctrl+e"]), ("diff", ["esc"]),
                   ("one", ["L", *clear, "@-"]), ("applied", ["enter"]), ("L there", ["L"]), ("none", [*clear, "none()"]), ("nothing", ["enter"]), ("j in nothing", J), ("L in nothing", ["L"]), ("recent", ["tab"]), ("recent two", ["tab"]), ("applied too", ["enter"]),
                   ("default", ["L", *clear]), ("the default", ["enter"]), ("wide", ["L", *clear, "漢字" * 80]), ("wide back", ["left"] * 5), ("wide start", ["ctrl+a"]), ("out", ["esc"])],
        "search": [("/", ["/"]), ("typed", [word]), ("kept", ["enter"]), ("next", ["'"]), ("next 2", ["'"]), ("next 3", ["'"]), ("previous", ['"']), ("previous 2", ['"']), ("around", ['"']), ("around 2", ['"']), ("around 3", ['"']), ("/ again", ["/"]), ("nothing", [*clear, "nothing has this"]), ("before", ["esc"]), ("/ once more", ["/"]), ("nothing kept", [*clear, "nothing has this", "enter"]), ("next of none", ["'"]),
                   ("j", J), ("cleared", ["esc"]), ("/ anew", ["/"]), ("bookmark", [bookmark]), ("smaller", ["size:100x30"]), ("tiny", ["size:30x9"]), ("as before", ["size:"]), ("keep", ["enter"]), ("clear", ["esc"])],
        "jumps": [go(diff), ("[", ["["]), ("[ [", ["["]), ("]", ["]"]), ("@", ["@"]), ("no child", ["]"]), ("esc", ["esc"]), ("k", ["k"]),
                  *([go(merge), ("parents: list", ["["]), ("j", J), ("page", PAGE), ("parent", ["enter"]), ("children", ["]"]), ("closed", ["esc"]), ("home", ["@"])] if merge else []),
                  ("one", ["L", *clear, "latest(::@- ~ merges() ~ root())", "enter"]), ("outside", ["["]), ("outside on", J if fixed else ["["]), ("outside j", J), ("more there", ["ctrl+l"]), ("tiny there", ["size:40x10"]), ("as before", ["size:"]), ("back", ["ctrl+o"]), ("back again", ["ctrl+o"]), ("@ from there", ["@"]), ("back once more", ["ctrl+o"])],
        "preview": [go(diff), ("^N", ["ctrl+n"]), ("^D", ["ctrl+d"]), ("^D 2", ["ctrl+d"] * 2), ("^U", ["ctrl+u"]), ("^P", ["ctrl+p"]), ("to the end", ["ctrl+d"] * 80), ("to the start", ["ctrl+u"] * 90), ("status", ["w"]), ("status scrolled", ["ctrl+n"]), ("status left", ["esc"]), ("status again", ["w"]), ("status hidden", ["p"]), ("status shown", ["p"]),
                    ("j", J), ("no error", ["ctrl+e"]), ("d", ["d"]), ("hidden w", ["p", "w"]), ("d again", ["d"])],
        "menu": [go(source), ("menu", ["space"]), ("j", J), ("j 5", J * 5), ("k 9", ["k"] * 9), ("down", ["down"] * 25), ("ignored", ["n", "e", "S", "u"]), ("/", ["/"]), ("typed", ["n", "e", "w"]), ("none", ["q?"]), ("cleared", ["esc"]), ("smaller", ["size:100x30"]), ("tiny", ["size:30x9"]), ("as before", ["size:"]), ("closed", ["esc"]),
                 *menu("menu", "browse"), ("its files", ["enter"]), ("closed again", ["esc"]), *menu("menu", "abandon"), ("abandon: review", ["enter"]), ("back in the menu", ["esc"]), ("in the graph", ["esc"])],
        "form": [go(source), *menu("menu", "squash"), ("form", ["enter"]), ("j", J), ("files", ["enter"]), ("tick", ["j", "j", "enter"]), ("no tick", ["enter"]), ("tick again", ["enter"]), ("use it", ["k", "enter"]), ("j", J), ("apply", ["j", "enter"]), ("around", J),
                 ("destinations", ["enter"]), ("j there", J * 3), ("search there", ["/"]), ("typed there", [word]), ("next there", ["ctrl+n"]), ("cleared there", ["esc"]), ("back", ["esc"]),
                 # the port's description needs a destination, starts with that one's text and takes several lines, so ^S saves it
                 ("destinations again", ["enter"]), ("one of them", ["j", "enter"]), ("j j", J * 2), ("text", ["enter"]), ("typed", ["blood:ctrl+u", *["blood:ctrl+h", "blood:ctrl+u"] * 8, "own 漢字 text"]), ("saved", ["ts:enter", "blood:ctrl+s"]), ("page", PAGE), ("page back", ["pageup"]), ("closed", ["esc"])],
        "abandon": [go(source), ("a: review", ["a"]), ("a, page: review", PAGE), ("a, page back: review", ["pageup"]), ("ignored: review", ["j", "k", "tab", "@", "q", "n", "S"]), ("refreshed: review", ["p"]), ("smaller: review", ["size:100x30"]), ("as before: review", ["size:"]), ("closed", ["esc"])],
        "squash": [go(source), ("S", ["S"]), ("itself", ["enter"]), ("ignored", ["tab", "m", "@", "q", "n", "a", "home", "end"]), ("hide", ["p"]), ("show", ["p"]), ("over it", J * down if down > 0 else ["k"] * -down), ("smaller", ["size:100x30"]), ("tiny", ["size:30x9"]), ("as before", ["size:"]),
                   *([("into: refused", ["enter"])] if fixed else [("into: review", ["enter"]), ("into, page: review", PAGE), ("back", ["esc"])]), ("cancel", ["esc"]),
                   ("S again", ["S"]), ("/", ["/"]), ("typed", [word]), ("next", ["ctrl+n"]), ("cleared", ["esc"]), ("j there", J), ("back to it", ["esc"]), ("cancel again", ["esc"])],
    }
    if fixture == "files":  # for its odd names, long lists and forks; the rest is in the others
        return {name: tours[name] for name in ("files", "jumps", "preview", "form")}
    a_review = lambda label: (f"{label}: review", ["pause"])
    tours["apply"] = [go(source), ("n: done", ["n"]), ("typed", ["enter", "my 漢字 words", "enter", "enter", "and more"]), ("described: done", ["ctrl+s"]), ("e", [*J * 2, "pause", "e"]), ("moved", J), ("undo: review", ["u"]), ("undo: apply", ["pause", "enter"]),
                      ("to another", ["@", "pause", *J * 2]), ("a: review", ["a"]), a_review("a, shown"), ("a: done", ["enter"])]  # not the new change: the fixed seed would give its successor the same ID
    if fixed:
        tours["apply"] = tours["apply"][:4] + tours["apply"][5:8]
    else:
        tours["apply squash"] = [go(source), ("S", ["S"]), ("over it", J * down if down > 0 else ["k"] * -down), ("S: review", ["enter"]), a_review("S, shown"), ("S: done", ["enter"]), ("moved", J), ("undo: review", ["u"]), ("undo: apply", ["pause", "enter"])]
    return tours

def changes(fixture):
    """The subjects of the changes, as JSON, in the order of the graph's rows; without the graph jj's order can differ."""
    repo = fixtures.build(fixture)
    env = {**os.environ, **fixtures.env(fixture)}
    revset = [] if fixture in ("config-revset",) else ["-r", "all()"]
    out = subprocess.run(["jj", "--no-pager", "--color=never", "--ignore-working-copy", "log", "--config", "ui.log-word-wrap=false", *revset, "-T", '"#" ++ json(description.first_line()) ++ "\\n"'],
                         cwd=repo, env=env, capture_output=True, text=True, check=True).stdout
    return re.findall(r'#(".*")$', out, re.M)


def settled_copy(fixture, dest):
    """A copy that jj has seen. On first use jj gives a copied repository a configuration under a random ID, with a warning.
    That must happen without the fixed seed, which would give all copies the same one, and for one copy at a time."""
    fixtures.build(fixture)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(apps.WORK / "copy.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        fixtures.copy(fixture, dest)
        subprocess.run(["jj", "--ignore-working-copy", "config", "list", "--repo"], cwd=dest, env={**os.environ, **fixtures.env(fixture)}, capture_output=True, check=True)
    return dest


def refused(text):
    """The original's squash form goes on saying "Preparing tree comparison…" below jj's refusal."""
    return text.replace("Preparing tree comparison…", "") if "Error: " in text else text


def drive(app, tag, fixture, size, colors, steps):
    """Screens after each step, or the exception that ended the run."""
    top = apps.WORK / "runs" / f"parity{os.getpid():07}-{tag}"
    shots = []
    try:
        with apps.start(app, settled_copy(fixture, top / "repo"), fixture, *size, env=FIXED, colors=colors) as p:
            limit = 15 if size[0] >= 60 else 2
            p.pump(limit, apps.ready)
            for label, keys in steps:
                for k in keys:
                    only, _, rest = k.partition(":")
                    if only in ("ts", "blood"):  # a key for one of the two, where they differ on purpose
                        if not app.startswith(only):
                            continue
                        k = rest
                    if k == "pause":
                        p.pump(0.9)
                    elif k.startswith("size:"):
                        p.resize(*(map(int, k[5:].split("x")) if k[5:] else size))
                    else:
                        p.press(k)
                        p.pump(0.004)
                # Quiet twice as long as the original's preview delay, and nothing still loading or running.
                running = lambda: "jj" in apps.children(p.main_pid).values()
                for _ in range(40):
                    before = running()
                    p.settle(0.35)
                    if not (before or running() or BUSY.search(refused(p.screen.text()))):
                        break
                else:
                    raise RuntimeError(f"still busy at step {label}: {p.screen.text()[-500:]}")
                if not p.alive():
                    raise RuntimeError(f"exited with {p.status} at step {label}: {p.screen.text()[-500:]}")
                shots.append((label, normal(p.screen, tag), (p.screen.x, p.screen.y) if p.screen.modes.get(25, True) else None))
    except Exception as e:
        shots.append(("ERROR", repr(e), None))
    finally:
        shutil.rmtree(top, ignore_errors=True)
    return shots


def normal(screen, tag):
    """Cells, with the one thing that has to differ made the same: the end of the copy's name in the path. IDs, times and
    durations are equal already, see FIXED."""
    name, cells = f"parity{os.getpid():07}-{tag}", [list(r) for r in screen.cells]
    for row in cells:
        text = "".join(c[0] or " " for c in row)
        at = text.find(name)
        if at >= 0 and len(text) == len(row):
            row[at + len(name) - len(tag):at + len(name)] = [("*", *c[1:]) for c in row[at + len(name) - len(tag):at + len(name)]]
    return cells


def stable_path(shots):
    """Saved runs can have different worker PIDs. Mask only this harness's seven digits in the header."""
    for label, cells, _ in shots:
        if label == "ERROR":
            continue
        row = cells[0]
        text = "".join((c[0] or " ")[0] for c in row)
        match = re.search(r"/runs/parity(\d{1,7})(?=-|…|$)", text)
        if match:
            for x in range(*match.span(1)):
                row[x] = ("*", *row[x][1:])
    return shots


def regions(cells):
    """A function that names the part of the screen a cell is in."""
    rows = ["".join((c[0] or " ")[0] for c in r) for r in cells]
    top = next((y for y in (2, 3, 4) if len(rows) > y and rows[y][0] == "┌"), 2)  # below the hint lines or the note of a temporary view
    split = rows[top].find("┬") if len(rows) > top else -1
    bottom = next((y for y in range(len(rows) - 1, top, -1) if rows[y][0] == "└"), len(rows) - 3)
    if split < 0 <= bottom < len(rows):
        split = rows[bottom].find("┴")  # a box covers it at the top
    box, inside = next((((y, r.index("┌─ " + title)), name) for title, name in BOXES.items() for y, r in enumerate(rows) if "┌─ " + title in r), (None, None))
    if box:
        right = rows[box[0]].find("┐", box[1])
        end = next((y for y in range(box[0] + 1, len(rows)) if rows[y][box[1]] == "└"), len(rows) - 1)

    def region(y, x):
        if box and box[0] <= y <= end and box[1] <= x <= right:
            return inside
        if y < 2:
            return ("header", "status")[y]
        if y < top:
            return "hint"
        if y > bottom:
            return "footer"
        return "graph" if split < 0 or x <= split else "preview"
    return region


def compare(a, b):
    """Counter of (region, kind), and the rows whose characters differ."""
    found, rows, region = collections.Counter(), [], regions(a)
    for y, (ra, rb) in enumerate(zip(a, b)):
        for x, (ca, cb) in enumerate(zip(ra, rb)):
            if ca == cb:
                continue
            where = region(y, x)
            if ca[0] != cb[0]:
                found[where, "chars"] += 1
            else:
                blank = ca[0] == " "
                if ca[2] != cb[2]:
                    found[where, "background"] += 1
                if ca[1] != cb[1] and not blank:
                    found[where, "foreground"] += 1
                if ca[3] != cb[3] and not blank:
                    found[where, "attributes"] += 1
        ta, tb = ("".join(c[0] for c in r).rstrip() for r in (ra, rb))
        if ta != tb:
            rows.append((y, ta, tb))
    return found, rows


# Why the port's screens may differ from the original's: (heading, what).
# "intended": allowed by CONTRACT.md. "known": no line there, to be fixed for batch 2's candidate.
# What has no cause here is "new" and ends with 1, as every "known" one does.
# Whatever cause is named for a part of the screen, check() still compares every row and colour in it.
CAUSES = {
    "footer": ("intended", "the footer leaves out the keys of batch 3: H and m"),
    "resolve": ("intended", "no hint at 'Resolve conflicts', which is an action of batch 3"),
    "form source": ("intended", "the squash form names the source change in its title"),
    "paste warning": ("intended", "the description editor reports dropped controls in a paste"),
    "undo body": ("intended", "at 40x10 the original shows only the undo title; the port shows the inverse and operation ID"),
    "resize message": ("intended", "after widening the window the port expands Choose another destination; the original keeps it cut"),
    "menu": ("intended", "the action menu lists only what the port can do"),
    "help": ("intended", "help leaves out the keys of batches 2 and 3"),
    "disk": ("intended", "a review says first which files change on disk"),
    "undid": ("intended", "after an undo the port says that u brings the files back"),
    "dimmed": ("intended", "the panes behind a box are faint in the terminal's way; they hold the same text"),
    "small": ("intended", "stacked graphs and a cleaner layout in very small windows"),
    "syntax": ("intended", "another syntax colour in a line of a diff; its text, sign, number and background are the same"),
    "message rows": ("intended", "the editor and the squash form have their message above the text; both hold the same"),
    "form text": ("intended", "the form's description is the full editor: ^S saves, Enter adds a line"),
    "quoted name": ("intended", "a file name with control characters is quoted, the original drops them"),
    "emoji": ("intended", "joined emoji are drawn as separate ones"),
    "scroll bar": ("intended", "the bar of the preview or a review has another place, by one row at most"),
    "placeholder": ("intended", "a filter's placeholder has the theme's muted colour"),
    "one file": ("intended", "'Use 1 selected file', where the original says 'files'"),
    "message kept": ("intended", "a squash that keeps the destination's description passes --use-destination-message"),
    "out of view": ("intended", "the original leaves the selected revision out of view when the graph loses rows; the port shows it"),
    "loaded": ("intended", "the original replaces a message by Ready. at once; the port shows it"),
    "reopened": ("intended", "/ after a cancelled search moves the original to the first match by itself; the port stays where it was"),
    "blank": ("intended", "after a very small window the original leaves hunks of the diff blank; the port shows them"),
    "stale filter": ("intended", "after Esc in the files' filter the original still names the text that was given up"),
    # known, the first six were meant to be fixed in 4f67052
    "abandoned": ("known", "after an abandon the original selects the first revision, the port another one"),
    "^E hint": ("known", "a message while choosing a destination lacks '^E full error'"),
    "d diff": ("known", "the footer doesn't name d diff"),
    "old error": ("known", "the revset's error goes when the text is edited; the original's stays until Enter"),
    "field scroll": ("known", "a revset longer than its field: the caret stays at the right edge and hides what is behind it"),
    "ready": ("known", "Ready. stays in the status row where the original shows nothing"),
    "own keys": ("known", "the footer names more keys: p, u, l, ^R, ^L, S, c"),
    "no preview": ("known", "the list of destinations has no preview"),
    "operation ID": ("known", "the undo review shows another operation ID after the earlier command arguments changed"),
    "message option": ("known", "writing a description passes --message=TEXT, so the operation log has other arguments"),
    "conflict colours": ("known", "jj's marker lines in a conflict are bold red, in the original plain or in syntax colours"),
    "bar edge": ("known", "the preview or review thumbs disagree on an edge at the same visible rows"),
    "bar elsewhere": ("known", "a scroll bar outside the preview and the reviews, or more than one row from the original's"),
    "stays scrolled": ("known", "after a very small window the graph stays scrolled"),
    "form lists": ("intended", "the form shows its lists in place of its fields"),
    "esc close": ("known", "after a cleared search the destinations' footer says Esc close, in the original Esc back"),
    "help wording": ("known", "help says the same in other words"),
    "mode colour": ("known", "after a resize the original's graph behind a review loses the frame's colour for choosing"),
    "muted hint": ("known", "the form's hint 'Choose a destination to preview the result.' is muted"),
    "summary colours": ("known", "the form's summary colours a change ID in another way"),
    "file row": ("known", "the highlight of a changed file goes on to the end of its row; the original's ends behind the name"),
    "no suggestions": ("known", "'No suggestions' is muted, in the original in the text's colour"),
    "cut mark": ("known", "the … of a row that was cut has the colour of the text before it, in the original of what was cut off"),
    "title": ("known", "a long title is cut at a different character"),
    "filter room": ("known", "a filter takes more of a narrow status row, so the revset is cut earlier"),
    # no difference but a limit
    "below": ("limit", "a newly exposed row or ordering has no matching view in the original"),
}



def plain(text):
    return " ".join(re.findall(r"[^\s\"'`+]+", text))


SOURCE = plain((apps.ROOT / "src/app.ts").read_text())


def words(text):
    return " ".join(re.sub("[│█▀▄▌┃┌┐└┘┬┴├┤─]", " ", text.replace("\u200d", "")).split())


def alike(a, b):
    """The same rows, as far as both show them: what is longer runs out of the box at the bottom, or was scrolled out of it at the top."""
    a, b = ([r for r in map(words, side) if r] for side in (a, b))
    for skip in range(max(len(a), len(b))):
        for x, y in ((a[skip:], b), (a, b[skip:])):
            n = min(len(x), len(y))
            if n >= min(3, len(a), len(b)) and n and x[:n] == y[:n]:
                return True
    return False


def moved(a, b):
    """The same rows below the title and below what stands still on top, scrolled to another place."""
    a, b = ([r for r in map(words, side) if r][1:] for side in (a, b))
    while a and b and a[0] == b[0]:
        a, b = a[1:], b[1:]
    return not a or not b or alike(a, b)


def without_disk(rows):
    """A review without what the port says first about files on disk, up to the blank line behind its last list."""
    at = next((i for i, r in enumerate(rows) if words(r) == "This changes files on disk."), None)
    if at is None:
        return rows
    end = at + 1
    while end < len(rows) and (words(rows[end]) and not words(rows[end]).startswith(("Abandon ", "Squash from ", "Undo this")) or end + 1 < len(rows) and re.match(r"(Changed|Deleted|Brought back) \(", words(rows[end + 1]))):
        end += 1
    return rows[:at] + rows[end:]


# ---- every row and every colour, whatever cause was named ----

BARS = str.maketrans("█▀▄", "   ")
PANES = ("graph", "preview")
LINES = ("header", "status", "hint", "footer")  # made of pieces, each of which can be cut or left out
BEHIND = ("header", "status", "hint", "graph", "preview")
# Both apps' colours by one name. Behind a box the original blends each colour with black, here over each background it has there;
# the port draws the plain colour with the terminal's faint attribute, and blends only backgrounds.
FAINT = {(0, 45, 45): 6, (45, 45, 45): 8, (45, 45, 0): 3, (45, 0, 45): 5, (45, 0, 0): 1, (0, 45, 0): 2, (0, 0, 89): 12, (89, 89, 89): None,
         (23, 67, 66): 6, (67, 67, 66): 8, (67, 67, 21): 3, (67, 23, 66): 5, (67, 23, 21): 1, (23, 67, 21): 2, (23, 23, 110): 12, (112, 112, 110): None,
         (14, 58, 57): 6, (58, 58, 57): 8, (58, 58, 12): 3, (58, 14, 57): 5, (58, 14, 12): 1, (14, 58, 12): 2, (14, 14, 101): 12, (103, 103, 101): None,
         (12, 58, 52): 6, (57, 58, 52): 8, (57, 58, 7): 3, (57, 13, 52): 5, (57, 13, 7): 1, (12, 58, 7): 2, (12, 13, 96): 12, (101, 102, 96): None,
         (14, 52, 52): 6, (59, 52, 52): 8, (59, 52, 7): 3, (59, 7, 52): 5, (59, 7, 7): 1, (14, 52, 7): 2, (14, 7, 96): 12, (103, 97, 96): None,
         (45, 74, 45): 8, (89, 118, 89): None, (74, 45, 45): 8, (118, 89, 89): None}
BACK = {None: "", (0, 0, 0): "", (60, 60, 55): "selected", (35, 35, 32): "selected", (21, 21, 19): "selected", (45, 46, 44): "match", (16, 16, 15): "match",
        (54, 56, 32): "added", (19, 20, 11): "added", (64, 33, 32): "removed", (22, 12, 11): "removed",
        ("idx", 2): "added sign", (0, 45, 0): "added sign", ("idx", 1): "removed sign", (45, 0, 0): "removed sign", ("idx", 4): "highlighted"}
SYNTAX = {None, 2, 3, 4, 5, 6, 8, 12}  # not red, which marks removals and conflicts
CODE = re.compile(r"[│ ]*\d+ [ +-] ")  # a line of a diff: its number and its sign
MARKER = re.compile(r"(<{7}|>{7}|\+{7}|-{7}|%{7}|={7}|\\{7})( |$)|(to|from): ")  # jj's lines in a conflict


def split_up(cells):
    """{region: its rows}; a row is a tuple of cells, with None for what a box covers."""
    region, wide = regions(cells), range(len(cells[0]))
    rows, out = ["".join((c[0] or " ")[0] for c in r) for r in cells], {}
    top = next((y for y in (2, 3, 4) if len(rows) > y and rows[y][0] == "┌"), 2)
    split = rows[top].find("┬") if len(rows) > top else -1
    if split < 0:
        split = next((r.find("┴") for r in reversed(rows) if r[0] == "└"), -1)
    for y, row in enumerate(cells):
        names = [region(y, x) for x in wide]
        for p in dict.fromkeys(names):
            if p in (*BOXES.values(), "help"):
                out.setdefault(p, []).append(tuple(c for c, n in zip(row, names) if n == p))
            else:
                lo, hi = (0, split + 1) if p == "graph" and split >= 0 else (split + 1, len(row)) if p == "preview" else (0, len(row))
                out.setdefault(p, []).append(tuple(c if n == p else None for c, n in zip(row[lo:hi], names[lo:hi])))
        for p in PANES:
            if p in out and p not in names and any(n in (*BOXES.values(), "help") for n in names):
                out[p].append((None,) * len(out[p][0]))  # wholly behind the box
    return out


def key(row, p):
    """A row's text, without its scroll bar, and in the graph without the marks of the selection."""
    t = [None if c is None else (c[0] or "").replace("\u200d", "").translate(BARS) for c in row]
    if p == "graph":
        t[1:3] = [" " if c in ("▌", "┃", "●", "*", "▾", "▸", " ") else c for c in t[1:3]]
    return tuple(t)


def plain_words(row):
    return words("".join(" " if c is None else c[0] or "" for c in row).replace("▌", " "))


def pieces(row):
    return [k for k in re.split(" {2,}|(?<=…) ", "".join(" " if c is None else c[0] or "" for c in row).strip()) if k.strip()]


def painted(row):
    """[(piece, its colours)] as pieces() splits them, a colour for every character that isn't blank."""
    cells = [c for c in row if c is not None and c[0]]
    text, out = "".join(c[0][0] for c in cells), []
    for m in re.finditer(r"\S(?:.*?\S)??(?= {2,}|(?<=…) |\s*$)", text):
        mine = cells[m.start():m.end()]
        out.append(("".join(c[0] for c in mine), tuple(colour(c) for c in mine if c[0] != " ")))
    return out


def shape(colours):
    """What tells a key from what it does: the colours in the order in which they change."""
    return tuple(c for c, before in zip(colours, (None, *colours)) if c != before)


def heading(row):
    """The first row of a revision in the graph: (what is drawn before its ID, the ID, what is behind it, the colours of the last two), or None."""
    cells = [c for c in row if c is not None and c[0]]
    m = re.match(r"(\W*)([k-z]{8})(?!\w)(.*?)[ …█▀▄│]*$", "".join(c[0][0] for c in cells))
    return m and (m[1], m[2], m[3], tuple(colour(c, True) for c in cells[m.start(2):m.end(3)]))


def commits(fixture):
    """{change: its commits} and {change: its subject} by short IDs, and the files, from jj itself."""
    repo = fixtures.build(fixture)
    jj = lambda *args: subprocess.run(["jj", "--no-pager", "--color=never", "--ignore-working-copy", *args], cwd=repo, env={**os.environ, **fixtures.env(fixture)}, capture_output=True, text=True, check=True).stdout
    found, names = collections.defaultdict(set), collections.defaultdict(set)
    for line in jj("log", "--no-graph", "-r", "all()", "-T", 'change_id.short(8) ++ " " ++ commit_id.short(12) ++ " " ++ if(description, description.first_line(), "(no description)") ++ "\\n"').splitlines():
        change, commit, subject = line.split(" ", 2)
        found[change].add(commit)
        names[change].add(re.sub(r"^[^\w(]+", "", " ".join(subject.split())))
    return found, names, set(jj("file", "list").splitlines())


class Seen:
    """What the original shows anywhere on one fixture: rows, rows that follow each other, and single pieces of text."""

    def __init__(self, fixture):
        self.commits, self.names, self.files = commits(fixture)
        self.rows, self.masked, (self.next, self.words, self.pieces, self.joined, self.palette, self.shapes, self.heads) = collections.defaultdict(dict), {}, (collections.defaultdict(set) for _ in range(7))
        self.painted = collections.defaultdict(lambda: collections.defaultdict(set))

    def add(self, screen):
        for p, rows in screen.items():
            before, all_words = None, []
            for row in rows:
                k, at = key(row, p), (p, len(row))
                full = None not in k
                w = plain_words(row)
                if w and w not in all_words[-1:]:
                    all_words.append(w)
                self.rows[at].setdefault(k, set()).add(row)
                self.words[p].add(w)
                self.pieces[p].update(pieces(row))
                self.palette[p].update(colour(c) for c in row if c is not None and c[0].strip())
                if p in LINES:
                    for piece, colours in painted(row):
                        self.painted[p][piece].add(colours)
                        self.shapes[p].add(shape(colours))
                if p == "graph" and (h := heading(row)):
                    self.heads[h[1]].add(h)
                if before is not None and full:
                    self.next[at].add((before[0], k))
                    if p == "graph" and (m := re.search(r"\b([k-z]{8})\b", before[1])):
                        self.names[m[1]].add(re.sub(r"^[^\w(]+", "", w))
                before = (k, w) if full else None
            self.joined[p].add(" ".join(all_words))

    def find(self, p, row):
        """The original's rows with this text, or with the same text where this row isn't covered."""
        k, at = key(row, p), (p, len(row))
        if None not in k:
            return self.rows[at].get(k, ())
        mask = tuple(c is not None for c in k)
        if (at, mask) not in self.masked:
            rows = collections.defaultdict(set)
            for full, variants in self.rows[at].items():
                u = tuple(c for c, m in zip(full, mask) if m)
                if None not in u:
                    rows[u] |= variants
            self.masked[at, mask] = rows
        return self.masked[at, mask].get(tuple(c for c in k if c is not None), ())

    def alien(self, p, row):
        """Colours of a row that the original has nowhere with this text: [(the original's, the port's)]."""
        if p in LINES:
            for piece, colours in painted(row):
                known, cut = self.painted[p], piece.endswith("…")
                same = known.get(piece) or cut and {c[:len(colours) - 1] for q, all_ in known.items() if q.startswith(piece[:-1]) for c in all_}
                mine = colours[:-1] if cut and piece not in known else colours
                if same and mine not in same or not same and shape(mine) not in self.shapes[p]:
                    return [(f"colours of {piece[:60]!r}: {[shape(c) for c in list(same or [])[:2]]}", str(shape(mine)))]
            return []
        if p == "graph" and (h := heading(row)) and h[1] in self.heads:
            if any(q[2].startswith(h[2]) and all(a == b or "any" in (a[0], b[0]) for a, b in zip(q[3], h[3])) for q in self.heads[h[1]]):
                return []
            return [(f"colours or names of {h[1]}: " + " / ".join(sorted({q[2] for q in self.heads[h[1]]}))[:80], h[2])]
        allowed = self.palette[p]
        if p == "editor" and plain_words(row) in PASTE_ROWS:
            allowed = {(8, "", ()), (6, "", ()), (6, "", ("bold",))}
        if p == "review" and DISK.fullmatch(plain_words(row)):
            allowed = allowed | {(1, "", ()), (1, "", ("bold",))}
        if p == "graph" and len(row) <= 10:
            allowed = allowed | {(5, "selected", ())}  # ellipsis in the one visible revision
        if p == "preview" and CODE.match("".join(c[0] if c else " " for c in row)):
            allowed = allowed | {(fg, "removed", ()) for fg in SYNTAX}
        odd = [c for c in row if c is not None and c[0].strip() and colour(c) not in allowed and "any" != colour(c, True)[0]]
        return [("no such colour there", f"{colour(odd[0])} at {''.join(c[0] for c in odd)[:40]!r}")] if odd else []

    def has(self, p, text):
        """This text is in the original's, however it is wrapped there; cut text counts as far as it goes."""
        cut = text.rstrip("… ")
        return any(cut in j for j in self.joined[p])


def colour(cell, plain=False):
    """(text's colour, background, bold or italic) by name; `plain` leaves out what marks a selected row or a match."""
    fg, bg = FAINT.get(cell[1], cell[1][1] if cell[1] and cell[1][0] == "idx" else cell[1]), BACK.get(cell[2], cell[2])
    if plain and bg in ("selected", "match", "highlighted"):
        fg, bg = "any" if bg == "highlighted" else fg, ""
    return (None if cell[0] in ("", " ") else fg, bg, tuple(sorted(cell[3] - ({"dim", "bold"} if plain else {"dim"}))) if cell[0] not in ("", " ") else ())


def unlike(old, new, p, plain=False, within=None):
    """[(cause or None, column)] for the cells of one row that have another colour in the port. The text is the same.
    `within` tells what the line above was, "code" or "marker", as a wrapped line goes on without a number."""
    out, line = [], "".join(" " if c is None else c[0] or " " for c in new)
    code = CODE.match(line) if p in ("preview", "review", "form", "list") else None
    start = code.end() if code else 0 if within and re.match(" {4}", line) else None
    marker = MARKER.match(line[start:].lstrip()) if code else within == "marker" and start is not None
    text = line.strip("│ ")
    for x, (a, b) in enumerate(zip(old, new)):
        if a is None or b is None or a == b or x in (0, len(new) - 1, len(new) - 2) and b[0] in "█▀▄│┌┐└┘─┬┴ ":
            continue
        u, v = colour(a, plain), colour(b, plain)
        if plain and a[2] == b[2] and u[0] == v[0] == "any":
            u, v = colour(a), colour(b)
        if u == v or plain and "any" in (u[0], v[0]) or p == "graph" and plain and x < 3:
            continue
        same_back = u[1] == v[1]
        if marker and same_back:
            out.append(("conflict colours", x))
        elif start is not None and x >= start and same_back and u[2] == v[2] and {u[0], v[0]} <= SYNTAX:
            out.append(("syntax", x))
        elif p in ("menu", "list", "revset field", "form") and u[0] == (102, 102, 102) and v[0] == 8:
            out.append(("placeholder", x))
        elif a[0] == "…" and same_back:
            out.append(("cut mark", x))
        elif v[0] == 8 and same_back and text.startswith("No suggestions"):
            out.append(("no suggestions", x))
        elif v[0] == 8 and same_back and text.startswith("Choose a destination to preview"):
            out.append(("muted hint", x))
        elif p in ("form", "review") and same_back and re.match("(Into|Squash from) ", text):
            out.append(("summary colours", x))
        elif boxed_mode(p, a, b, u, v):
            out.append(("mode colour", x))
        elif p == "form" and u[1] == "highlighted" and v[1] == "" and text.startswith("▶ Description"):
            out.append(("form text", x))
        elif p == "graph" and a[0] in ("", " ") and {u[1], v[1]} == {"", "selected"} and re.match(r"[│ ▌]*[▌ ✓]*[AMDRC] ", line[1:].lstrip("│ ├─╯╮")):
            out.append(("file row", x))
        else:
            out.append((None, x))
    return out


def boxed_mode(p, a, b, u, v):
    """The frame of the graph, or its title, behind a review: yellow while choosing."""
    return p == "graph" and u[0] == 6 and v[0] == 3 and u[1] == v[1] and "dim" in b[3]


OWN_KEYS = re.compile(r"(l files|u undo|\^R refresh|\^L load more|p (hide|show) preview|S squash|c clear)$")
MESSAGES = {"undid": "Undid the last operation; u now brings the files back.", "loaded": "All revisions in this revset are loaded.",
            "loaded ": "Press ^O to return to history before loading more."}
DISK = re.compile(r"This changes files on disk\.$|\d+ files? (changed|deleted|brought back)(, \d+ (changed|deleted|brought back))*$|(Changed|Deleted|Brought back)( from disk)? \(\d+\):$|… and \d+ more$")

# What the port's help says in other words, or about its own keys; a row can hold a part of it.
HELP = """^O Return from a temporary view of a revision outside the revset
j/k, down/up Scroll the preview by line while it has the focus
l/right Expand changed files under the revision; j/k file, Enter focus diff, Esc/h/l collapse
Tab, ^N/^P While entering a revset, take the next / previous suggestion
'/" Next / previous search match, wrapping
@/[/] Jump to the working copy / parent / child; choose when there are several
/ In changed files, show only paths containing the typed text, ignoring case; selections stay when hidden, and Esc clears the filter before collapsing
/ While choosing a destination, search all revisions by text, tag or ID, or type a revset that names one revision
^S/^D Save the description
Enter Apply / confirm; newline in the description editor
Esc Cancel; press twice to discard description edits
Tab While choosing a rebase destination, include descendants; ^L and p also apply
m While choosing a rebase destination, switch the target: onto it, insert before it, insert after it, or between two revisions (Enter picks the one to go after, then the one to go before; Esc goes back to the first)
S Choose a squash destination in the graph
a Preview abandoning the selected change
Space Action menu grouped by task, showing each item's key; / filters by name"""


def thumbs(rows):
    """{column from the right: (first, last) half row of a scroll bar's thumb there}; None while a box covers a part of it."""
    out = {}
    for x in (-1, -2, -3, -4) if len(rows[0]) > 4 else ():
        column = [r[x] for r in rows]
        halves = [2 * y + n for y, c in enumerate(column) for n in (0, 1) if c is not None and c[0] in ("█▀", "█▄")[n] and c[0]]
        if halves:
            out[x] = None if None in column else (halves[0], halves[-1])
    return out


def bar(p, old, new):
    """The cause for another scroll bar beside the same text, or None."""
    a, b = thumbs(old), thumbs(new)
    if a == b or None in (*a.values(), *b.values()):
        return None
    near = a.keys() == b.keys() and all(abs(a[x][n] - b[x][n]) <= 2 for x in a for n in (0, 1))
    if p in ("preview", "review") and near:
        # Reviews also have blank margins and, for a source, two fixed rows.
        first, margin = 1, 1
        if p == "review":
            first, margin = (4 if plain_words(old[1]).startswith("Source ") else 2), 2
        last = 2 * (len(old) - margin) - 1
        if any((a[x][i] == edge) != (b[x][i] == edge) for x in a for i, edge in enumerate((2 * first, last))):
            return "bar edge"
    return "scroll bar" if near and p in ("preview", "review") else "bar elsewhere"


def check(name, label, small, seen, near, port, why):
    """Every row of the port's screen, whatever cause was named for it: (causes, [(region, the original's, the port's)] that nothing allows)."""
    found, left = set(), []
    boxed = any(p in port for p in (*BOXES.values(), "help"))
    for p, rows in port.items():
        old_rows = near.get(p, [])
        old = [key(r, p) for r in old_rows]
        if len(old_rows) == len(rows) and old == [key(r, p) for r in rows] and (cause := bar(p, old_rows, rows)):
            found.add(cause)
        by_text = collections.defaultdict(list)
        for k, r in zip(old, old_rows):
            by_text[k].append(r)
        follows, before, within = set(zip(old, old[1:])), None, None
        last = next((k for k in reversed(old[:-1]) if None not in k and "".join(k).strip("│ ")), None)  # the lowest row in view
        below, before_words = False, ""
        if p == "preview" and len(rows) > 1 and re.match(" {4}", "".join(" " if c is None else c[0] or " " for c in rows[1])):
            within = "code"  # the first row in view goes on with a line above it
        for y, row in enumerate(rows):
            k, w = key(row, p), plain_words(row)
            if p == "revset field" and w == "No suggestions":
                ink = {colour(c)[0] for c in row if c and c[0].isalpha()}
                if len(ink) > 1:
                    left.append((p, "one colour for No suggestions", repr(ink)))
            if boxed and p in BEHIND and any(c is not None and c[0] not in ("", " ") and "dim" not in c[3] for c in row):
                left.append((p, "a pane behind a box is faint", "not faint: " + w))
            here, there = by_text.get(k, []), ()
            if here:
                best = min((unlike(r, row, p, False, within) for r in here), key=lambda u: (sum(c is None for c, _ in u), len(u)))
                if any(c is None for c, _ in best) and why & SELECTS:
                    best = min((unlike(r, row, p, True, within) for r in here), key=len)
            else:
                there = seen.find(p, row)
                best = min((unlike(r, row, p, True, within) for r in there), key=lambda u: (sum(c is None for c, _ in u), len(u))) if there else []
            found |= {c for c, _ in best if c}
            wrong = [x for c, x in best if c is None]
            if wrong:
                r = min(here or there, key=lambda r: len(unlike(r, row, p, not here, within)))
                left.append((p, f"colour of {''.join(row[x][0] or '' for x in wrong)[:40]!r}: {colour(r[wrong[0]])}", f"{colour(row[wrong[0]])} in {w[:80]}"))
            line = "".join(" " if c is None else c[0] or " " for c in row)
            if m := CODE.match(line):
                within = "marker" if MARKER.match(line[m.end():].lstrip()) else "code"
            elif None in row[:8]:
                within = "code"  # its start is behind the box
            elif y and not line.startswith("    "):
                within = None
            if w and not here and not there:
                cause = unseen(p, row, w, name, label, small, seen, near, why, before_words)
                if cause is None and p == "preview" and below and why & MOVES:
                    found.add("below")
                elif cause is None:
                    left.append((p, plain_words(old_rows[y])[:160] if y < len(old_rows) else "", w[:160]))
                elif cause:
                    found.add(cause)
                palette = "graph" if small and p == "status" and line.startswith("│") else "footer" if small and p == "revset field" and "Enter" in line and "Esc" in line else p
                if p == "preview" and MARKER.search(line.lstrip("│ 0123456789+-")) and any(colour(c)[0] == 1 and "bold" in c[3] for c in row if c):
                    found.add("conflict colours")
                else:
                    left += [(p, *u) for u in seen.alien(palette, row)]
            above, before_words = before_words, w or before_words
            if p in PANES and None not in k and 0 < y < len(rows) - 1:
                if before and (before, k) not in follows and (before, k) not in seen.next[p, len(row)] and (here or there):
                    gap = "".join(before).strip("│ ")
                    named = re.search(r"\b([k-z]{8})\b", above)
                    if "reopened" in why or why & {"stays scrolled", "out of view"} and re.search(r"(^| )[AMDRC] ", gap):
                        found.add("below")
                    elif p == "graph" and named and any(s.startswith(re.sub(r"^[^\w(]+", "", w).rstrip("…")) for s in seen.names[named[1]]):
                        pass
                    elif below and why & MOVES:
                        found.add("below")
                    elif not (p == "preview" and gap.endswith("! conflict") or "…" in gap and "case-cjk" in gap + w or quoted(w) or quoted(gap)):
                        left.append((p, "these rows don't follow each other", f"{gap[:70]} / {''.join(k).strip('│ ')[:70]}"))
                before = k
                below = below or k == last
            else:
                before = None
        if p == "footer":
            ordered_a, ordered_b = ([k for r in side for k in pieces(r)] for side in (old_rows, rows))
            a, b = set(ordered_a), set(ordered_b)
            if [k for k in ordered_a if k in b] != [k for k in ordered_b if k in a]:
                left.append((p, " ".join(ordered_a), " ".join(ordered_b)))
            for k in a - b:
                if k == "d diff":
                    found.add("d diff")
                elif re.match("H history$|m actions · ", k):
                    found.add("footer")
                elif k == "Esc back" and "Esc close" in b:
                    found.add("esc close")
                elif k == "Enter save description" and "^S keep text" in b:
                    found.add("form text")
                elif k == "PgDn/PgUp scroll preview" and "no preview" in why:
                    pass
                elif small and (len(rows[0]) < 30 or boxed or k.endswith("…")):
                    found.add("small")
                else:
                    left.append((p, k, "(missing in the footer)"))
            for k in b - a:
                if OWN_KEYS.match(k):
                    found.add("own keys")
                elif k == "e edit" and len(rows[0]) <= 60 and "d diff" in a:
                    found.add("d diff")  # it has the room
                elif not small and k not in ("Esc close", "^S keep text"):
                    left.append((p, "(not in the footer)", k))
    return found, left


def quoted(text):
    # The fixture's one path with controls. A narrow pane can show only a prefix.
    path = json.dumps("ctl\x1b[31m\x07.txt")
    start = text.find('"ctl')
    return start >= 0 and (path in text or text.endswith("…") and path.startswith(text[start:-1]))


PASTE_ROWS = {"The control characters in the pasted text were dropped. Tabs stay.",
              "The control characters in the pasted", "text were dropped. Tabs stay.",
              "The control characters in", "the pasted text were…"}


def unseen(p, row, w, name, label, small, seen, near, why, before=""):
    """Why the port has a row of text that the original doesn't show at this width: a cause, "" if it is only cut or wrapped elsewhere, or None."""
    bare = w.lstrip("● ▶✓")
    cut = bare.endswith("…")
    if small and p in ("header", "status", "graph", "preview") and len(near.get("header", [()])[0]) <= 20 and any(seen.has(q, re.sub(r"^\W+|\W+$", "", w)) for q in ("graph", "preview", "status", "header", "footer")):
        return "small"  # at 20x5 the port gives up other rows than the original
    if p == "form" and re.fullmatch(r"Squash changes · [k-z]{8}", w):
        return "form source"
    if p == "editor" and w in PASTE_ROWS:
        return "paste warning"
    if p == "footer":
        return "" if all(k in seen.pieces[p] or OWN_KEYS.match(k) or k in ("Esc close", "^S keep text", "^D keep destination text", "Esc back") or k.endswith("…") and any(q.startswith(k[:-1]) for q in seen.pieces[p]) for k in pieces(row)) else None
    if p == "status":
        cause = ""
        for k in pieces(row):
            texts = [m for m in MESSAGES if MESSAGES[m] == k or k.endswith("…") and MESSAGES[m].startswith(k[:-1]) and len(k) > 1]
            if k in seen.pieces[p] or k.endswith("…") and any(q.startswith(k[:-1]) for q in seen.pieces[p]):
                continue
            if small and k.startswith("/") and any(k[1:] in q for q in seen.pieces[p] if q.startswith("/")):
                cause = "filter room"  # the field shows another part of its text
                continue
            if ("reopened" in why or label in ("bookmark", "smaller", "as before", "keep", "clear", "tiny") and name.endswith("search")) and re.match(r"(revset: .*)?(· *)?\d+ revisions", k):
                continue  # the temporary view of another revision
            if not texts:
                return None
            cause = texts[0].strip()
        return cause
    if quoted(w) or None in row and w.startswith('C "ctl') and json.dumps("ctl\x1b[31m\x07.txt").startswith(w[2:]):
        return "quoted name"
    if p in PANES and re.match("Revisions · files of ", w):
        return "title" if (m := re.fullmatch(r"Revisions · files of ([k-z]{1,8})(…?)[ ─┐┬]*", w)) and (m[2] or len(m[1]) == 8) and any(c.startswith(m[1]) for c in seen.names) else None
    if p == "review":
        if DISK.match(w) or "disk" in why and any(w in j for j in seen.joined["preview"] | seen.joined["graph"]):
            return "disk"
        if "--use-destination-message" in w:
            return "message kept"
        if "message option" in why and (re.match("[0-9a-f]{12} ", w) or "--message=" in w or re.sub(r"--message=|'", "", w) in " ".join(re.sub(r"--message |'", "", j) for j in seen.joined[p])):
            return "message option"
        if re.match("[0-9a-f]{12} ", w) and name.endswith(("apply", "apply squash")):
            return "message kept" if "message kept" in why else "operation ID"  # the ID follows from the operations before it
    if p == "menu":
        return "menu" if w in ("Choose a destination in the graph, then a preview",) or any(plain(t) in SOURCE for t in (w, w.split(" ", 1)[-1])) or cut and plain(bare[:-1]) in SOURCE else None
    if p == "help":
        return "" if seen.has(p, w) else "help wording" if any(w.rstrip("…") in line for line in HELP.splitlines()) else None
    if small and p in ("revset field", "form", "list") and pieces(row) and all(k.strip("│ ") in seen.pieces["footer"] for k in pieces(row)):
        return "small"  # the footer of a box that is as high as the window
    if p == "graph" and (h := heading(row)) and h[1] in seen.names and set(h[0]) <= set("│┃▌●✓▶▾▸○◆×@◌~*├─╮╯╰╭┤┬┴┼ "):
        return ""  # seen at another width; alien() compares what is behind the ID
    above = re.search(r"\b([k-z]{8})\b", before)
    if p == "graph" and above and seen.names[above[1]] and any(s.startswith(re.sub(r"^[^\w(]+", "", w).rstrip("…")) for s in seen.names[above[1]]):
        return ""
    if p == "list" and above and re.match("[0-9a-f]{12}", bare):
        return "" if bare[:12] in seen.commits.get(above[1], ()) else None
    if p == "review" and re.fullmatch(r"[\w./-]+", w) and w in seen.files:
        return "disk"
    if p == "revset field" and re.match(r"› ?[漢字]+$", w):
        return "field scroll" if label.startswith("wide") else None
    if p == "form" and re.match("Use 1 selected file$", bare):
        return "one file"
    if p in ("form", "list"):
        m = re.match(r"([k-z]{8}) (.*?)…?$", bare)
        if m and any(s.startswith(m[2]) for s in seen.names[m[1]]):
            return ""
        if re.match("[0-9a-f]{12}", bare) and any(bare[:12] in j for q in ("preview", "review", "form") for j in seen.joined[q]):
            return ""
    if seen.has(p, bare) or p == "form" and any(seen.has(q, bare) for q in ("review", "list", "editor")):
        return ""
    if p in PANES and seen.has(p, re.sub(r"^[│├─╯╮┤┬┴ ●○◆×@~*]+", "", w)):
        return ""
    if p in ("form", "review", "revset field", "editor", "list", "hint") and plain(bare.rstrip("…")) and plain(bare.rstrip("…")) in SOURCE:
        return ""
    if p == "form" and small and all(any(t in s for s in seen.joined["review"] | seen.joined["form"]) for t in bare.rstrip("…").split()):
        return ""
    return None


MOVES = {"resolve", "small", "stays scrolled", "out of view", "abandoned", "reopened", "blank", "scroll bar"}  # with these the panes show other parts
SELECTS = {"abandoned", "reopened", "small", "stays scrolled", "out of view", "menu", "no preview"}  # with these another row can be the selected one


def causes(name, label, size, ca, cb, at, bt, behind=(), resized=False, before=(), original=None):
    """The causes of everything that differs between the original's screen and the port's, and [(region, a's row, b's)] for what none explains.
    `behind` are the causes of the last screen without a box, which still hold for the panes behind one, and
    `resized` tells that the window was smaller before, and `before` are the causes of all screens before."""
    why, left = set(), []
    region, port_region = regions(ca), regions(cb)
    parts = lambda cells, reg: {p: ["".join(c[0] for x, c in enumerate(row) if reg(y, x) == p) for y, row in enumerate(cells)] for p in {reg(y, x) for y in range(len(cells)) for x in range(len(cells[0]))}}
    texts, port = parts(ca, region), parts(cb, port_region)
    boxed = any(p in texts for p in (*BOXES.values(), "help"))
    small = size[0] < 60 or size[1] < 15 or len(ca[0]) < 60 or len(ca) < 15
    for p in texts:
        rows, other = texts[p], port.get(p, [])
        if rows == other:
            continue
        a, b = [r for r in map(words, rows) if r], [r for r in map(words, other) if r]
        joined, seen = " ".join(a), " ".join(b)

        found = None
        if any("\u200d" in r for r in rows):
            why.add("emoji")
        if [*map(words, rows)] == [*map(words, other)]:
            found = "message rows" if p == "editor" else "in the footer"  # a scroll bar or joined emoji, see check()
        elif p == "help":
            found = "help"
        elif p == "status":
            for cause, old, new in (("undid", "Undid the last operation.", "Undid the last operation; u now brings the files back."), ("loaded", "Ready.", "All revisions in this revset are loaded."),
                                    ("loaded", "Ready.", "Press ^O to return to history before loading more."), ("^E hint", " ^E full error", "")):
                if old and joined.replace(old, new, 1).strip() == seen:
                    found = cause
            for cause, start in (("undid", "Undid the last operation; u now brings the files back."), ("loaded", "Press ^O to return to history before loading more.")):
                cut = seen[:-1] if seen.endswith("…") else ""
                if not found and any(cut.endswith(start[:n]) for n in range(6, len(start))) and joined.endswith(("Undid the last operation.", "Ready.")):
                    found = cause  # cut off at the window's edge
            if joined.endswith(" ^E full error") and not seen.endswith(" ^E full error") and "…" in joined and re.sub(r"^.*?…", "", joined)[:-len(" ^E full error")].strip() in seen:
                found = "^E hint"  # its room made the original cut the revset
            if (resized and size == (40, 10) and (len(cb[0]), len(cb)) == (100, 30)
                    and joined.replace("Choose a… ^E full error", "Choose another destination. ^E full error") == seen and joined != seen):
                found = "resize message"
            if joined + " Ready." == seen:
                found = "ready"
        elif p == "preview":
            hint = next((i for i, r in enumerate(a) if r.startswith("Space → Resolve conflicts")), None)
            if hint is not None and any(alike(a[:hint] + a[hint + n:], b) for n in (1, 2, 3)):
                found = "resolve"  # it takes several rows in a narrow pane
            elif resized and len(a) < len(b) and all(r in b for r in a):
                found = "blank"
        elif p == "graph" and a[1:] == b[1:] and a and b and "files of" in a[0] and "files of" in b[0]:
            found = "title"
        elif p == "graph" and resized and (boxed or moved(rows, other)):
            found = "small" if small else "stays scrolled"
        elif p == "menu" and all(r in a[:4] or any(plain(t) in SOURCE for t in (r, r.split(" ", 1)[-1], r.split(" ", 2)[-1])) or r in ("Choose a destination in the graph, then a preview", "Load 200 more revisions, keeping selection") or r.startswith("/") for r in b):
            found = "menu"
        elif p == "review" and "--use-destination-message" in seen and "--message " in joined:
            found = "message kept"
        elif p == "review" and moved(rows, without_disk(other)):
            found = "disk"
        elif p == "review" and alike(*([re.sub(r"^[0-9a-f]{12}(?= )", "", words(r)) for r in side] for side in (rows, without_disk(other)))):
            found = "disk"  # the operation's ID follows from those before it, see "message option"
        elif p == "review" and "--message=" in seen and alike(*([re.sub(r"--message |'--message=|'|^[0-9a-f]{12}(?= )", "", words(r)) for r in side] for side in (rows, without_disk(other)))):
            found = "message option"
        elif p == "editor" and "The control characters in" in seen:
            found = "paste warning"
        elif p == "editor" and moved(rows, other):
            found = "message rows"
        elif p == "form":
            if b and re.fullmatch(r"Squash changes · [k-z]{8}", b[0]):
                why.add("form source")
                b[0] = "Squash changes"
            found = "form text" if name.endswith("form") and label in ("text", "typed") else form_cause(a, b)
        elif p == "footer" and "Enter save description" in joined and "^S keep text" in seen:
            found = "form text"
        elif p == "footer" and "search all destinations PgDn/PgUp scroll preview" in joined and "search all destinations Esc" in seen or joined.replace("Esc back", "Esc close") == seen and "search all destinations" in seen:
            found = "no preview"
        elif p == "footer":
            found = "in the footer"  # compare every key, in order, in check()
        elif p == "revset field" and ("rror" in joined and "rror" not in seen):
            found = "old error"
        elif p == "revset field" and label.startswith("wide"):
            field = lambda lines: next((r for r in lines if r.startswith("›")), "")
            found = "field scroll" if at != bt or field(a) != field(b) else "small" if small else None
        elif p == "list" and "Selection preview" in joined:
            found = "no preview"
        if name.endswith("apply") and label == "a: done" and p in ("graph", "preview") and selected_row(ca) != selected_row(cb):
            found = "abandoned"
        if name.endswith("search") and label in ("/ once more", "nothing kept", "next of none", "j", "cleared", "/ anew", *(["bookmark", "smaller", "as before", "keep", "clear"] if "reopened" in before else [])) and p in ("graph", "preview", "status"):
            found = found or "reopened"
        if not found and p == "graph" and (resized or moved(rows, other)) and not any(re.match("│[▌●]", r) for r in rows) and any(re.match("│[▌●]", r) for r in other):
            found = "out of view"
        if not found and p == "graph" and "out of view" in before and (boxed or resized or moved(rows, other)):
            found = "out of view"  # the graph stays scrolled like that
        if not found and p in ("graph", "preview") and '"ctl' in seen and '"ctl' not in joined:
            found = "quoted name"
            if p == "graph" and resized and a[1:2] != b[1:2]:
                why.add("stays scrolled")  # both at once
        if not found and p == "preview" and label == "before" and "No changed files match" in joined and "No changed files match" in seen:
            found = "stale filter"
        if not found and p == "status" and re.sub(r"^.*?(?=  /)", "", next((r for r in rows if r.strip()), "")).split() == re.sub(r"^.*?(?=  /)", "", next((r for r in other if r.strip()), "")).split():
            found = "filter room"
        if not found and boxed and p in ("preview", "graph") and {"resolve", "abandoned", "reopened", "out of view"} & set(behind):
            found = next(c for c in ("resolve", "abandoned", "reopened", "out of view") if c in behind)
        if not found and small:
            found = "small"
        if found:
            why.add(found)
        else:
            left += [(p, x, y) for x, y in zip(rows, other) if x != y] or [(p, " ".join(rows)[:200], "(no such part)")]
    why.discard("in the footer")  # check() says which keys
    more, wrong = check(name, label, small, original, split_up(ca), split_up(cb), why)
    why |= more
    if "message option" in why and "--use-destination-message" in " ".join(port.get("review", [])):
        why.remove("message option")
        why.add("message kept")
    if "disk" in why:
        old, new = ([words(r) for r in part.get("review", []) if words(r)] for part in (texts, port))
        if old and new and old[0] != new[0] and old[0].replace(" …", "…") == new[0]:
            why.add("title")
            if old[1:] == new[1:]:
                why.remove("disk")
        if (len(cb) == 10 and len(cb[0]) == 40 and len(old) == 1 and "Undo" in old[0]
                and label == "undo: review"):
            why.discard("disk")
            why.discard("operation ID")
            if (len(new) == 4 and new[0] == old[0]
                    and new[1:3] == ["Undo this exact operation by applying", "its inverse:"]
                    and re.match(r"^[a-f0-9]{12} ", new[3])):
                why.add("undo body")
            else:
                left.append(("review", "undo introduction and operation ID", " ".join(new)))
        if "operation ID" in why and old and new and [re.sub(r"^[a-f0-9]{12} ", "", t) for t in old] == [re.sub(r"^[a-f0-9]{12} ", "", t) for t in new]:
            why.discard("disk")
    left += wrong
    if at != bt:
        char = lambda c, at: c[at[1]][at[0] - 1][0] if at and 0 < at[0] <= len(c[0]) and at[1] < len(c) else None
        rest = lambda c, at: "".join(q[0] or "" for q in c[at[1]][at[0]:]).split("│")[0].strip()
        if "editor" in BOXES.values() and at and bt and (bt[0] - at[0], bt[1] - at[1]) == (0, 2) and any("┌─ Describe" in "".join(q[0] or "" for q in r) for r in cb):
            why.add("message rows")
        elif "form text" in why and (not bt or not rest(cb, bt)):
            pass  # behind the destination's text, where the original's field is empty
        elif small and at and bt and (char(ca, at) in ("─", "└", "│") or at[1] == bt[1] == 1):
            pass  # no room for the original's field
        elif not (why & {"message rows", "form lists", "form text", "field scroll", "small", "filter room", "reopened"} and char(ca, at) == char(cb, bt)):
            left.append(("text cursor", f"{at} behind {char(ca, at)!r}", f"{bt} behind {char(cb, bt)!r}"))
    if any(x != y for x, y in zip(ca, cb)) and boxed and any("dim" in c[3] for row in cb for c in row):
        why.add("dimmed")
    return why, left


def form_cause(a, b):
    """The squash form's fields and messages stand in another order; every line of the one has to be in the other."""
    same = lambda rows: [re.sub(r"selected files?$", "selected file", re.sub("^▶ ", "", r)) for r in rows if not r.startswith("Hint: ")]  # cut to a row by the port
    old, new = same(a), same(b)
    is_field = lambda r: re.match("(Destination|Files|Description): |Apply squash$", r)
    is_message = lambda r: re.match(r"Error: |Preparing tree comparison|Preview ready|Choose a dest|\d+ dest|Select a file|No matching|/ ", r)
    fields = [[r for r in rows if is_field(r)] for rows in (old, new)]
    rest = [[r for r in rows if not is_field(r) and not is_message(r)] for rows in (old, new)]
    if fields[1] in ([], fields[0]) and {r for r in new if is_message(r)} <= {r for r in old if is_message(r)} and (rest[0] == rest[1] or alike(*rest)):
        return "message rows" if fields[1] or not fields[0] else "form lists"



def title_of(name, fixture, size, colors):
    return f"{name} {fixture} {size[0]}x{size[1]}{'' if colors else ' no colour answers'}"


def shoot(job):
    """One scenario in both apps at once; the screens go to a file."""
    args, folder, (name, fixture, size, colors, steps) = job
    if args.old:
        folder_side, scenario = "ab".index(args.old_side), job[2]
        both = [load(args.old, scenario)[folder_side], drive(args.b, "2", fixture, size, colors, steps)]
        if [s[0] for s in both[0]] != [label for label, _ in steps]:
            raise SystemExit(f"{args.old} has other steps for {title_of(*scenario[:4])}")
    else:
        with ThreadPoolExecutor(2) as pool:
            both = [f.result() for f in [pool.submit(drive, app, tag, fixture, size, colors, steps) for app, tag in ((args.a, "1"), (args.b, "2"))]]
    with open(f"{folder}/{title_of(name, fixture, size, colors)}.pickle", "wb") as f:
        pickle.dump(both, f)


def load(folder, scenario):
    with open(f"{folder}/{title_of(*scenario[:4])}.pickle", "rb") as f:
        return tuple(stable_path(side) for side in pickle.load(f))


def judge(job):
    """The scenarios of one fixture, compared: what run() returns for each."""
    args, folder, todo = job
    original = None
    if is_judged(args):
        original = Seen(todo[0][1])
        for s in scenarios():  # everything the original shows on this fixture, also where only a part is compared
            for where in dict.fromkeys(f for f in (folder, args.seen) if f):
                if s[1] == todo[0][1] and os.path.exists(f"{where}/{title_of(*s[:4])}.pickle"):
                    for label, cells, _ in load(where, s)[0]:
                        if label != "ERROR":
                            original.add(split_up(cells))
    return [run(args, s, *load(folder, s), original) for s in todo]


def is_judged(args):
    """The original against the port: every difference needs a cause."""
    return args.a.startswith("ts") and args.b.startswith("blood")


def selected_row(cells):
    """The ID on the cursor row, excluding the source mark of a rebase."""
    lines = ["".join(c[0] for c in r) for r in cells]
    for i, line in enumerate(lines):
        if line.startswith(("│▌", "│┃", "│▾")):
            if i and lines[i - 1].startswith("│●"):
                line = lines[i - 1]
            if m := re.search(r"\b[k-z]{8}\b", line):
                return m[0]
    return ""


def check_state(name, label, a, b, n, why):
    """State assertions that a comparison of individual rows can't establish."""
    ca, cb = a[n][1], b[n][1]
    lines = ["".join(c[0] for c in row) for row in cb]
    left = []
    if "form source" in why:
        source = selected_row(b[0][1])
        if not source or not any("┌─ Squash changes · " + source + " " in line for line in lines):
            left.append(("form", "title with source " + source, "wrong or missing change ID"))
    if name.endswith("search") and label == "/ once more":
        old, now = selected_row(b[n-1][1]), selected_row(cb)
        if not old or old != now:
            left.append(("graph", "keep " + old + " when reopening /", now))
    if name.endswith("files") and label == "before":
        kept = next(c for l, c, _ in b[:n] if l == "kept")
        if "/tx" not in lines[1] or "txq漢?" in "".join(lines):
            left.append(("status", "Esc restores /tx", lines[1]))
        for r in ("preview", "graph"):
            before, after = (list(map(plain_words, split_up(side).get(r, []))) for side in (kept, cb))
            if r == "preview" and "No changed files match" not in " ".join(before):
                before, after = list(map(plain_words, split_up(ca).get(r, [])))[:1], after[:1]  # Esc can select the first matching file
            if before != after:
                left.append((r, "return to the kept filter", str(after[:3])))
    if "out of view" in why and not any("┌─ " + title in line for line in lines for title in BOXES):
        source = re.search(r"from ● ([k-z]{8})", " ".join(lines[:4]))
        marked = source and any(line.startswith("│●") and source[1] in line for line in lines)
        if not marked and not any(line.startswith(("│▌", "│┃", "│▾")) for line in lines):
            left.append(("graph", "selected row visible after resize", "missing"))
    if "loaded" in why:
        if not any(msg[:7] in lines[1] for k, msg in MESSAGES.items() if k.strip() == "loaded"):
            left.append(("status", "load result", lines[1]))
    if "stale filter" in why:
        text = " ".join(map(plain_words, split_up(cb)["preview"]))
        if 'No changed files match "tx".' not in text:
            left.append(("preview", 'No changed files match "tx".', text))
    if "blank" in why and label == "as before":
        # Use the port's last view at the same size, before the resize, as an independent check.
        for _, earlier, _ in reversed(b[:n]):
            if len(earlier) == len(cb) and len(earlier[0]) == len(cb[0]):
                before, after = (list(map(plain_words, split_up(side).get("preview", []))) for side in (earlier, cb))
                if before != after:
                    left.append(("preview", "diff before resize", "different after restoring the window"))
                break
    if name.endswith("apply") and label == "a: done":
        if selected_row(ca) != selected_row(cb):
            why.add("abandoned")
    return left

def run(args, scenario, a, b, original):
    """One scenario's screens compared. Returns its counts and the lines to print."""
    name, fixture, size, colors, steps = scenario
    title = title_of(name, fixture, size, colors)
    counts, differing, shown, errors, pairs = collections.Counter(), [], 0, [s for s in (a[-1], b[-1]) if s[0] == "ERROR"], []
    for app, shots in ((args.a, a), (args.b, b)):
        for label, cells, _ in shots:
            want = next((w for end, w in PROOF.items() if label.endswith(end)), None)
            if want and not re.search(want, "\n".join("".join(c[0] for c in row) for row in cells)):
                errors.append(("ERROR", f"{app}: no /{want}/ after {label!r}"))
                break
    judged = is_judged(args)
    for app, side in ((args.a, a), (args.b, b)):
        if [item[0] for item in side] != [label for label, _ in steps]:
            errors.append(("ERROR", f"{app}: missing or out-of-order steps"))
    lines, reasons, unexplained, behind, each = ["    " + e[1] for e in errors], collections.Counter(), [], set(), []
    for n, ((label, ca, at), (_, cb, bt)) in enumerate(zip(a, b)):
        if label == "ERROR" or isinstance(cb, str):
            break
        found, rows = compare(ca, cb)
        if at != bt:
            found["text cursor", "place"] += 1
            if shown < args.show and not judged:
                lines.append(f"    after {label}, the text cursor is at {at} in {args.a} and at {bt} in {args.b}")
            shown += 1
        if judged and found:
            resized = any(k.startswith("size:") for _, keys in steps[:n + 1] for k in keys)
            why, left = causes(name, label, size, ca, cb, at, bt, behind, resized, reasons, original)
            if not any("┌─ " + box in "".join(c[0] for c in row) for row in ca for box in BOXES):
                behind = why
            left += check_state(name, label, a, b, n, why)
            if not why and not left:
                left.append(("screen", "a difference needs a cause", str(dict(found))))
            reasons.update(why)
            each.append(sorted(why))
            unexplained += [(label, *row) for row in left]
        counts += found
        differing += [label] * bool(found)
        region = regions(ca)
        if at != bt:
            pairs.append((label, "text cursor", str(at), str(bt)))
        for y, _, _ in rows:
            for part in dict.fromkeys(region(y, x) for x in range(len(ca[y]))):
                sides = ["".join(c[0] for x, c in enumerate(r[y]) if region(y, x) == part).rstrip() for r in (ca, cb)]
                if sides[0] != sides[1]:
                    pairs.append((label, part, *sides))
        for y, ta, tb in rows:
            if args.region and not any(x[0] != z[0] and region(y, i) == args.region for i, (x, z) in enumerate(zip(ca[y], cb[y]))):
                continue
            if shown < args.show and not judged:
                lines += [f"    after {label}, row {y}:", f"      {args.a:>6} {ta}", f"      {args.b:>6} {tb}"]
            shown += 1
    summary = ", ".join(f"{r} {k} {n}" for (r, k), n in sorted(counts.items())) or "identical"
    lines.insert(0, f"{'ERR ' if errors else 'ok  ' if not counts else 'DIFF'} {title}: {len(differing)} of {len(steps)} screens differ; {summary}{' (after ' + ', '.join(differing[:8]) + (' …' if differing[8:] else '') + ')' if differing else ''}")
    if judged and differing:
        lines.insert(1, "     why: " + (", ".join(f"{w} {n}" for w, n in reasons.most_common()) or "-") + (f"; UNEXPLAINED on {len({u[0] for u in unexplained})} screens" if unexplained else ""))
        for label, part, x, y in unexplained[:args.show]:
            lines += [f"    unexplained after {label}, {part}:", f"      {args.a:>6} {x}", f"      {args.b:>6} {y}"]
    return counts, lines, {"scenario": title, "reasons": dict(reasons), "each": each, "unexplained": unexplained, "screens": len(steps), "differing": len(differing), "after": differing, "counts": {f"{r} {k}": n for (r, k), n in counts.items()}, "errors": [e[1] for e in errors], "pairs": pairs}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", default="ts")
    ap.add_argument("--b", default="blood")
    ap.add_argument("--only", default="", help="only scenarios whose title has this text")
    ap.add_argument("--show", type=int, default=6, help="rows shown per scenario")
    ap.add_argument("--jobs", type=int, default=3, help="scenarios at once, each with two apps")
    ap.add_argument("--json", help="write the counts, and every differing row of every region as (step, region, a's text, b's), to this file")
    ap.add_argument("--save", metavar="FOLDER", help="keep every screen there, one pickle for each scenario; --judge reads them again")
    ap.add_argument("--judge", metavar="FOLDER", help="run nothing: work out the causes again for the screens that --save kept")
    ap.add_argument("--seen", metavar="FOLDER", help="more screens from --save: what the original shows there counts as known. A part of the scenarios needs it, as the port's rows are looked up in all that the original shows")
    ap.add_argument("--old", metavar="FOLDER", help="don't run --a again but take its screens from there, kept by --save with the same fixtures and scenarios")
    ap.add_argument("--old-side", choices=["a", "b"], default="a", help="whether they are of that run's --a or --b")
    ap.add_argument("--region", help="show only rows that differ in this region")
    args = ap.parse_args()
    if args.save:
        os.makedirs(args.save, exist_ok=True)
    if not 1 <= args.jobs <= 3:
        ap.error("--jobs must be between 1 and 3")
    for app in (args.a, args.b):
        if app not in apps.available():
            ap.error(f"{app} isn't built; available: {', '.join(apps.available())}")
    total, report, started = collections.Counter(), [], time.time()
    todo = [s for s in scenarios() if args.only in title_of(*s[:4])]
    folder = args.judge or args.save or tempfile.mkdtemp(prefix="parity-", dir=apps.WORK)
    try:
        with ProcessPoolExecutor(args.jobs, get_context("fork")) as pool:
            if not args.judge:
                list(pool.map(shoot, [(args, folder, s) for s in todo]))
            groups = [(args, folder, [s for s in todo if s[1] == f]) for f in dict.fromkeys(s[1] for s in todo)]
            for results in pool.map(judge, groups):
                for counts, lines, entry in results:
                    total += counts
                    report.append(entry)
                    print("\n".join(lines), flush=True)
    finally:
        if folder not in (args.judge, args.save):
            shutil.rmtree(folder)
    print(f"\n{sum(r['screens'] for r in report)} screens in {time.time() - started:.0f} s; {sum(r['differing'] for r in report)} differ; {dict(('%s %s' % k, n) for k, n in total.items())}")
    reasons = collections.Counter()
    for r in report:
        reasons.update(r["reasons"])
    for heading, says in (("intended", "intended, by a line of CONTRACT.md"), ("known", "known, deferred from batch 1"), ("new", "new")):
        mine = [w for w, _ in reasons.most_common() if CAUSES[w][0] == heading]
        print(f"  {says}: {len(mine)} causes, on {sum(any(CAUSES[w][0] == heading for w in s) for r in report for s in r['each'])} screens")
        for w in mine:
            print(f"    {reasons[w]:5} screens  {w}: {CAUSES[w][1]}")
    unexplained = sum(len({u[0] for u in r["unexplained"]}) for r in report)
    judged = is_judged(args)
    if judged:
        print(f"    {unexplained} screens with something unexplained")
        print(f"  Comparison limit: {reasons.get('below', 0)} screens with unmatched rows or ordering; see --json.")
    if args.json:
        open(args.json, "w").write(json.dumps({"a": args.a, "b": args.b, "load": apps.load(), "scenarios": report}, indent=1))
    if judged:
        sys.exit(any(r["errors"] for r in report) or unexplained > 0 or any(CAUSES[w][0] != "intended" for w in reasons))
    sys.exit(any(r["errors"] for r in report) or bool(total))


if __name__ == "__main__":
    main()
