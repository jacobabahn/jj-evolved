#!/usr/bin/env python3
"""Hostile input at bookmark and Git prompts. Run like remote_safety.py.

  python3 -B bench/blood/input_remote.py blood 'paste-*'
  python3 -B bench/blood/input_remote.py --faults
  BLOOD_REMOTE_REPLAY=/path/to/trace.log python3 -B bench/blood/input_remote.py blood replay-remote

Replay only this suite's own link logs. BLOOD_LINK_LOGS should be persistent:
the proxy saves both directions, packet boundaries, monotonic times and seed
even on failure. Each replay starts again in a fresh copy of the template.
"""
import os
import sys
import time
from pathlib import Path

# Before importing fixtures or constructing a Repo. Never inherit a URL
# rewrite, an alternate transport, or a Git directory from the caller.
for key in list(os.environ):
    if key.startswith("GIT_"):
        del os.environ[key]
os.environ.update(GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0",
                  GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")

import input_safety as I
import remote_safety as R  # last: installs the two-bare-repo template
import safety as S
from safety import check, expect

S.CHECKS.clear()
S.FAULTS.clear()
REMOTES = ("origin", "second")
FIELDS = ("set", "rename", "publish", "target", "actions")
MENUS = ("bookmarks", "bookmark", "targets", "git", "remotes", "remote", "push",
         "names", "push-to", "fetch-from", "sync-from")
REVIEWS = ("back", "across", "dead", "move", "backward", "delete", "delete-push",
           "track", "untrack", "rename-review", "sync")
PLACES = FIELDS + MENUS + REVIEWS
HOSTILE = b"probe\r\n\x03\x13\x1b[A\tgpfsFrn\rjj\rBtrap\r" + I.KEYS + b"probe"
PASTE = I.START + HOSTILE + I.END
REVIEW = "Enter apply"


def setup(r, place):
    if place == "track":
        r.repo.jj("bookmark", "untrack", "fwd", "--remote", "origin")
    if place == "names":
        r.repo.jj("bookmark", "create", "twin", "-r", r.repo.ids()["F2"][1])
    if place in ("push-to", "fetch-from", "sync-from"):
        r.repo.jj("config", "set", "--repo", "git.push", '["origin", "second"]')
    if place == "race":
        r.repo.jj("bookmark", "create", "seed-race", "-r", r.repo.ids()["F1"][1])
    if place in ("publish", "race"):
        r.repo.jj("config", "set", "--repo", "templates.git_push_bookmark", "'\"seed\"'")
    if place == "sync":
        R.moved_trunk(r)
    # An empty fetch, a rejected push and a push later undone are effects too.
    r.gates = {}
    for name in REMOTES:
        bare = r.bare(name)
        expect(bare.resolve() == bare and bare.parent == r.t.tmp and
               R.git(bare, "rev-parse", "--is-bare-repository") == "true", f"unsafe fixture: {bare}")
        for mode in ("fetch", "push"):
            args = ["remote", "get-url", *["--push"] * (mode == "push"), "--all", name]
            expect(R.git(r.t.path / ".git", *args) == str(bare), f"unexpected {mode} URL for {name}")
            gate = r.gate("upload-pack" if mode == "fetch" else "receive-pack", name)
            r.open(gate)
            r.gates[mode, name] = Path(f"{gate}.log")


def contacts(r):
    return {k: len(p.read_text().split()) for k, p in r.gates.items() if p.exists()}


def bare_refs(r):
    return {name: R.git(r.bare(name), "for-each-ref").splitlines() for name in REMOTES}


def snapshot(r):
    return r.repo.full(), R.bookmark_state(r), bare_refs(r)


def quiet(r):
    r.ran(*r.allowed)
    expect(contacts(r) == r.expected_contacts, f"unexpected transport calls: {contacts(r)}")


def unchanged(r):
    quiet(r)
    r.finish()
    local, bookmarks, refs = snapshot(r)
    before, names, remotes = r.before
    expect(refs == remotes, "bare repository refs changed")
    expect(bookmarks == names, f"bookmark delta: {bookmarks.items() ^ names.items()}")
    expect(local == before, f"repository changed: {[k for k in local if local[k] != before[k]]}")
    quiet(r)


def start(t, place, kitty=False, link=None, replay=False):
    r = R.Remote(t, start=False, setup=lambda r: setup(r, place))
    r.allowed, r.expected_contacts = (), {}
    r.before = snapshot(r)
    if link:
        r.a = I.linked(t, *link)
        r.a.p.keep_raw = True
    elif kitty:
        r.a = I.reporting(t)
        r.a.p.keep_raw = True
    else:
        r.a = t.start(raw=True, kitty=replay)
    return r


def shown(r, title):
    r.a.wait(lambda s: title in s.text(), title, 20)
    r.a.p.settle()
    return title


def visit(r, place):
    a = r.a
    if place == "set":
        r.goto("F1")
        a.press("B")
        return shown(r, "Set bookmark")
    if place == "actions":
        r.goto("F2")
        a.press("space")
        shown(r, "Publish change")
        a.press("/")
        return shown(r, "clear")
    if place in ("bookmarks", "bookmark", "targets", "target", "rename"):
        a.press("b")
        title = shown(r, "─ Bookmarks ─")
        if place == "bookmarks":
            return title
        r.choose("fwd")
        title = shown(r, "Move bookmark")
        if place == "bookmark":
            return title
        if place == "rename":
            r.choose("Rename bookmark")
            return shown(r, "New bookmark name")
        r.choose("Move bookmark")
        title = shown(r, "Bookmark target")
        if place == "target":
            a.press("/")
            a.p.settle()
        return title
    if place in ("remotes", "remote", "push"):
        path = {"remotes": (), "remote": ("origin",), "push": ("origin", "Push bookmark")}
        r.list(*path[place])
        return shown(r, {"remotes": "─ Git remotes ─", "remote": "Remote origin", "push": "Push to origin"}[place])
    if place in MENUS or place == "publish":
        r.menu("F2")
        if place == "git":
            return "─ Git ─"
        key, title = {"publish": ("n", "Bookmark to push to origin"), "names": ("p", "Other name"),
                      "push-to": ("p", "Push to remote"), "fetch-from": ("f", "Fetch from remote"),
                      "sync-from": ("s", "Fetch from remote")}[place]
        a.press(key)
        return shown(r, title)
    if place == "sync":
        r.menu().a.press("s")
        r.review(25)
        r.allowed = (R.fetch(), R.UPDATE)
        r.expected_contacts = {("fetch", "origin"): 1}
        quiet(r)
        expect("Skipping the rebase keeps the fetch" in r.s.text() and not R.on_trunk(r), "wrong sync review")
        expect(bare_refs(r) == r.before[2], "sync modified a remote")
        r.before = snapshot(r)  # the intentional fetch and update must stay
    elif place in R.STOPS:
        R.to_review(r, place)
    else:
        R.bookmark_review(r, "rename" if place == "rename-review" else place)
    return REVIEW


def opened(t, place, kitty=False):
    r = start(t, place, kitty)
    r.title = visit(r, place)
    r.a.p.settle()
    quiet(r)
    return r


def close(r):
    r.a.alive()
    quiet(r)
    expect(r.a.quit("ctrl+c") == 0, f"^C exited {r.a.p.status}")
    unchanged(r)


def selection(r):
    return [line.strip() for line in r.s.lines() if "▶" in line or "keep it on origin" in line]


def paste(t, place):
    r = opened(t, place)
    before = selection(r)
    a = r.a
    a.write(I.START + b"probe")
    a.p.pump(2.5)
    hint = I.RECEIVING in r.s.text()
    quiet(r)
    # Stop in the payload and in the end marker, beyond the old timeout.
    for data, gap in ((HOSTILE[5:], 5.4), (I.END[:3], .4), (I.END[3:], .8)):
        a.write(data)
        a.p.pump(gap)
        quiet(r)
        a.alive()
    text, after = r.s.text(), selection(r)
    close(r)
    expect(r.title in text, f"paste left {place}")
    if place in FIELDS:
        expect("probe" in text, f"paste lost in {place}")
    else:
        expect("probe" not in text and before == after, f"paste changed {place}: {before} -> {after}")
    expect(hint, "no receiving hint while stalled")


def split(t, place, kitty, data):
    r = opened(t, place, kitty)
    before = selection(r)
    for chunk in (data[:1], data[1:2], data[2:]):
        r.a.write(chunk)
        r.a.p.pump(.45)
        quiet(r)
        r.a.alive()
    text, after = r.s.text(), selection(r)
    close(r)
    if kitty:
        expect(r.title in text, "a bare ESC acted as a key despite flag 8")
        if place not in FIELDS:
            expect(before == after, "split sequence changed the selection")
        elif data == PASTE:
            expect("probe" in text, "split paste did not reach its field")
    elif place in FIELDS and data == PASTE:
        expect("Nothing was pasted" in text and "probe" not in text, "late paste not refused visibly")


def guard(t, place, kitty):
    r = opened(t, place, kitty)
    a = I.stopped(t, r.a, kitty)
    quiet(r)
    for tail in ([b"\r", b"p", b"f", b"\x03"] if kitty else [b"\r\r", b"gpF", b"\x03q"]):
        a.write(tail)
        a.p.pump(1.2)
        quiet(r)
        a.alive()
    text = r.s.text()
    a.write(I.END)
    a.p.pump(1.2)
    close(r)
    expect(r.title in text and "Left out" in text, "guard failed to keep the prompt or report discarded bytes")


for place in PLACES:
    check(f"paste-{place}", f"{place}: stalled hostile paste, split end, then ^C; no command")(
        lambda t, p=place: paste(t, p))
    check(f"quit-{place}", f"{place}: ^C exits cleanly without submitting")(
        lambda t, p=place: close(opened(t, p)))
    for kitty in (False, True):
        mode = "kitty" if kitty else "plain"
        check(f"double-{place}-{mode}", f"{place}: ESC, [, then the rest of a hostile paste, 450 ms apart ({mode})")(
            lambda t, p=place, k=kitty: split(t, p, k, PASTE))
        check(f"guard-{place}-{mode}", f"{place}: Esc stops a paste, late bytes cannot submit ({mode})")(
            lambda t, p=place, k=kitty: guard(t, p, k))

for place in (*FIELDS, "git", "push", "bookmark", "delete-push", "back"):
    for kind in ("reply", "osc", "dcs", "release", "ss3"):
        check(f"cuts-{place}-{kind}", f"{place}: twice-cut {kind} cannot run a command")(
            lambda t, p=place, d=I.DOUBLE[kind]: split(t, p, True, d))


@check("bookmark-search", "b / followed by a pasted exact name selects that bookmark")
def _(t):
    r = opened(t, "bookmarks")
    r.a.press("/")
    r.a.write(I.START + b"fwd" + I.END)
    r.a.p.pump(1)
    rows = selection(r)
    close(r)
    expect(any("▶ fwd" in row for row in rows), f"bookmark search did not select fwd: {rows}")

# Exercise deliberate submissions too. A lost paste, a swallowed Enter, or
# a bookmark silently rebound to @ must not look like successful protection.
def bind(t, place, kitty):
    r = opened(t, place, kitty)
    a = r.a
    target = r.ids["F1" if place == "set" else "F2"][1]
    expected = r.before[1].copy()
    refs = {n: r.refs(n) for n in REMOTES}
    text = {"set": "named", "publish": "-pushed", "rename": "-renamed",
            "target": r.ids["S2"][1], "actions": "Publish change"}[place]
    raw = text.encode()
    for part in (I.START[:2], I.START[2:] + raw[:2], raw[2:] + I.END[:4], I.END[4:]):
        a.write(part)
        a.p.pump(.35)
        quiet(r)
    if place == "target":
        shown(r, "▶ " + r.ids["S2"][0][:8])
    else:
        shown(r, text)
    a.p.pump(.9)
    quiet(r)
    if place in ("rename", "target"):
        R.hold_key(r, "\r", 2, kitty)
        r.review()
        quiet(r)
        if place == "target":
            target = r.ids["S2"][1]
            expect(target[:12] in r.s.text() and "fwd" in r.s.text(), "wrong move review")
            commands = [f"""bookmark set --allow-backwards --revision {target} -- '"fwd"'"""]
            expected["fwd", "-"] = target
        else:
            expect("fwd-renamed" in r.s.text(), "wrong rename review")
            commands = ["""bookmark rename -- '"fwd"' '"fwd-renamed"'"""]
            expected["fwd-renamed", "-"] = expected.pop(("fwd", "-"))
            expected["fwd-renamed", "origin"] = "true"
    elif place == "actions":
        commands = [R.push("fwd")]
        refs["origin"]["fwd"] = target
    else:
        name = "named" if place == "set" else "seed-pushed"
        commands = [f"""bookmark create --revision {target} -- '"{name}"'"""]
        expected[name, "-"] = target
        if place == "publish":
            commands += ["""bookmark track --remote 'exact:"origin"' -- 'exact:"seed-pushed"'""", R.push(name)]
            expected[name, "origin"] = "true"
            refs["origin"][name] = target
    R.hold_key(r, "\r", 2, kitty)
    r.until(lambda: len(r.writes()) >= len(commands), "missing requested write")
    r.ended()
    r.quiet(1)
    r.ran(*commands)
    expect(all(w.status == 0 for w in r.writes()), "write failed")
    got = R.bookmark_state(r)
    expect(got == expected, f"wrong bookmark target or tracking: {got.items() ^ expected.items()}")
    expect({n: r.refs(n) for n in REMOTES} == refs, "wrong remote or commit")
    wanted = {("push", "origin"): 1} if place in ("actions", "publish") else {}
    expect(contacts(r) == wanted, f"wrong transport calls: {contacts(r)}")
    expect(r.repo.contents() == r.before[0]["contents"], "files changed")
    expect(r.repo.ids() == r.ids, "commits changed")
    if r.t.port:
        # Each write in a publish sees the head made by its predecessor.
        ops = r.repo.ops()
        expect(ops[len(commands):] == r.first, "unexpected extra or missing operations")
        if place in ("publish", "actions"):
            for w, op in zip(r.writes(), reversed(ops[1:len(commands) + 1])):
                expect("--at-op" in w.args and w.args[w.args.index("--at-op") + 1] == op,
                       f"wrong operation for {w.args}, expected {op}")
    r.finish()


for place in FIELDS:
    for kitty in (False, True):
        check(f"bind-{place}-{'kitty' if kitty else 'plain'}",
              f"{place}: fragmented text and held Enter act once on the selected target")(
            lambda t, p=place, k=kitty: bind(t, p, k))


def repeat(t, place, key):
    r = opened(t, place, True)
    if place == "set":
        r.a.write("named")
    if place == "rename":
        r.a.write("-renamed")
    r.a.p.pump(1)
    before = selection(r)
    I.typed(r.a, [I.kitty(key, 2)] * 35 + [I.kitty(key, 3)], .035)
    r.a.p.pump(1)
    text, after = r.s.text(), selection(r)
    close(r)
    expect(r.title in text and before == after, f"repeats alone acted in {place}")


for place in PLACES:
    for key in ("\rpfFsnr" if place == "git" else "\r"):
        label = "enter" if key == "\r" else key
        check(f"repeat-{place}-{label}", f"{place}: Kitty repeats and release of {label} cannot start an action")(
            lambda t, p=place, c=key: repeat(t, p, c))


@check("race-publish", "a concurrent move while publish is starting cannot be overwritten by its local step")
def race_publish(t):
    r = start(t, "race")
    visit(r, "publish")
    a = r.a
    a.write(I.START + b"-race" + I.END)
    shown(r, "seed-race")
    quiet(r)
    r.shim.rule("write", "before")
    a.press("enter")
    r.until(lambda: any(w.held for w in r.writes("bookmark", "set")), "publish did not start the advance")
    first = r.writes()[0]
    # jj has not started yet. Interpose a move onto an unrelated line.
    other = r.ids["S1"][1]
    r.repo.jj("--ignore-working-copy", "bookmark", "set", "--allow-backwards", "seed-race", "-r", other)
    expect(R.bookmark_state(r)["seed-race", "-"] == other, "fixture move failed")
    a.write(PASTE)
    a.p.pump(.5)
    r.shim.clear()
    r.shim.go()
    r.ended()
    r.quiet(1)
    expect(a.quit("ctrl+c") == 0, "failed to quit after the race")
    expect(not contacts(r) and bare_refs(r) == r.before[2], "publish reached a remote after a concurrent change")
    expect(len(r.writes()) == 1, "continued after concurrent change")
    # A concurrent operation may conflict. It must never silently lose S1.
    got = R.bookmark_state(r).get(("seed-race", "-"), "")
    expect(other in got.split(","), f"publish lost the concurrent target {other}; now {got}; ran {first.args}")
    expect("--at-op" in first.args and first.args[first.args.index("--at-op") + 1] == r.first[0],
           f"local advance not pinned to {r.first[0]}: {first.args}")
    expect(r.repo.contents() == r.before[0]["contents"], "publish race changed files")
    r.finish()

# Crossing an operation boundary while the paste is incomplete must not
# apply the old review to a different commit or a newly moved bookmark.
for place in ("back", "delete-push", "move", "rename-review"):
    @check(f"stale-{place}", f"{place}: concurrent bookmark move during a paste; even a fresh Enter cannot apply the old review")
    def stale(t, p=place):
        r = opened(t, p)
        a = r.a
        a.write(I.START + b"p\r")
        a.p.pump(.4)
        name = "back" if p == "back" else "fwd"
        r.repo.jj("--ignore-working-copy", "bookmark", "set", "--allow-backwards", name, "-r", r.ids["S1"][1])
        quiet(r)
        baseline = snapshot(r)
        expect(baseline[2] == r.before[2] and baseline[0]["contents"] == r.before[0]["contents"],
               "remote or disk changed during the paste")
        r.before = baseline
        a.write(b"rf\r\x03" + I.END)
        a.p.pump(1)
        quiet(r)
        expect(REVIEW in r.s.text(), "lost the original review")
        a.press("enter")
        r.said("changed since", "old operation refused")
        close(r)


for place in (*FIELDS, "git", "push", "back", "delete-push"):
    @check(f"reply-quit-{place}", f"{place}: ^C interrupts a stalled terminal answer without accepting anything")
    def reply_quit(t, p=place):
        r = opened(t, p)
        r.a.write(b"\x1b]11;rgb:aa/bb")
        r.a.p.pump(2.5)
        close(r)


@check("paste-submit", "paste containing the text of a name and Enter cannot create a bookmark")
def paste_submit(t):
    r = opened(t, "set")
    r.a.write(I.START + b"trapped\r" + I.END)
    r.a.p.pump(1.5)
    text = r.s.text()
    close(r)
    expect("trapped" in text and "Set bookmark" in text, "did not keep the name in the field")


@check("paste-autopublish", "pasted text alone cannot accept a generated publish name")
def paste_publish(t):
    r = opened(t, "publish")
    r.a.write(I.START + b"-trapped" + I.END)
    r.a.p.pump(1.5)
    text = r.s.text()
    close(r)
    expect("seed-trapped" in text and r.title in text, "lost or submitted the typed name")


# Use the same two-way link as input_safety. Keep setup on the link, but
# replay from an identified prompt: startup and menu reads have variable
# latency, and a different timing there could replay against the graph.
LINK_INPUT = I.START + b"probe\x03\r\npgfFrs\rBtrap\r" + I.END
LINK_CASES = {3100 + i: p for i, p in enumerate(PLACES)}


def packets(path, since):
    out = []
    for line in path.read_text().splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[1] == "write-app" and int(fields[0]) >= since:
            out.append((int(fields[0]), bytes.fromhex(fields[2])))
    return out


def link_check(t, seed, replay=None):
    place = LINK_CASES[seed]
    if replay:
        trace = Path(replay)
        _, since, until = map(int, trace.with_suffix(".case").read_text().split())
        r = start(t, place, replay=True)
        r.title = visit(r, place)
        r.a.p.pump(1)
        quiet(r)
        stream = [(at, d) for at, d in packets(trace, since) if at <= until]
        expect(stream and LINK_INPUT.startswith(b"".join(d for _, d in stream)), "unexpected or empty remote trace")
        expect(0 <= until - since <= 90_000_000_000, "invalid trace duration")
        origin = time.monotonic_ns()
        for at, part in stream:
            r.a.p.pump(max(0, (origin + at - since - time.monotonic_ns()) / 1e9))
            r.a.write(part)
        t.notes.append(f"replayed {trace}, seed {seed}")
    else:
        r = start(t, place, link=(seed, 0))
        trace = Path(t.notes[-1].removeprefix("packets: "))
        r.title = visit(r, place)
        r.a.p.pump(1)
        quiet(r)
        since = time.monotonic_ns()
        case = trace.with_suffix(".case")
        case.write_text(f"{seed} {since} 0\n")
        # Short random packets in both directions. Deliberately stall twice
        # within the start marker, or inside the body and the end marker.
        i, j = (1, 2) if seed % 2 else (10, len(LINK_INPUT) - 3)
        try:
            for part, gap in ((LINK_INPUT[:i], .6), (LINK_INPUT[i:j], 3.1), (LINK_INPUT[j:], .7)):
                r.a.write(part)
                r.a.p.pump(gap)
                quiet(r)
            r.until(lambda: sum(len(d) for _, d in packets(trace, since)) >= len(LINK_INPUT),
                    f"link did not deliver seed {seed}")
        finally:
            # Keep a replayable prefix even if an early packet caused a write.
            until = time.monotonic_ns()
            case.write_text(f"{seed} {since} {until}\n")
        expect(b"".join(d for _, d in packets(trace, since)) == LINK_INPUT, "unexpected link traffic")
    r.a.p.pump(1.2)
    if replay:
        close(r)
    else:
        # LINK owns the outer PTY and deliberately sets it raw. Restoration
        # of the app PTY is checked on the direct connections above.
        quiet(r)
        r.a.alive()
        r.a.press("ctrl+c")
        expect(r.a.p.wait(10) == 0, f"link exit: {r.a.p.status}")
        unchanged(r)


for seed, place in LINK_CASES.items():
    check(f"link-{place}-{seed}", f"{place}: hostile paste over the uneven link, seed {seed}, no writes")(
        lambda t, n=seed: link_check(t, n))


if os.environ.get("BLOOD_REMOTE_REPLAY"):
    @check("replay-remote", "same packets and timing, starting at the recorded bookmark or Git prompt")
    def replay_remote(t):
        path = Path(os.environ["BLOOD_REMOTE_REPLAY"])
        seed = int(path.with_suffix(".case").read_text().split()[0])
        link_check(t, seed, path)


# The shared runner mutates disposable copies only. Use checks whose clean
# TypeScript baseline is independent of the port's late-paste guard and hint.
S.SRC["mutation"] = "src/repository/mutation.ts"
S.SRC["remotes"] = "src/repository/remotes.ts"
CREATE = 'case "bookmark-create": args = ["bookmark", "create", "--revision", action.revision.commitId,'
RENAME = 'case "bookmark-rename": args = ["bookmark", "rename", "--", literalName(action.name),'
PUSH = 'case "git-push": args = ["git", "push", "--remote", exactName(action.remote),'
CONFIRM = 'function confirmKey(key: KeyEvent, state: Extract<Prompt, { kind: "confirm" }>) {'
PICKER = "function pickerKey(key: KeyEvent, state: Extract<Prompt, { kind: \"picker\" }>) {"
S.FAULTS.update({
    "paste-creates": ("a pasted name is accepted without a key", [
        ("app", 'bookmarkInput.on("input", updateCompletions);',
         'bookmarkInput.on("input", () => { updateCompletions(); if (bookmarkInput.value.trim()) void submit(); });')],
        "paste-submit"),
    "paste-publishes": ("a pasted suffix publishes without a key", [
        ("app", 'input.on("input", () => {',
         'input.on("input", () => { if (prompt.kind === "text" && input.value.length > 5) void submit();')],
        "paste-autopublish"),
    "bookmark-at-head": ("B ignores the selected commit", [
        ("mutation", CREATE, CREATE.replace("action.revision.commitId", '"@"'))], "bind-set-plain"),
    "rename-neighbour": ("rename a different bookmark", [
        ("mutation", RENAME, RENAME.replace("action.name", '"back"'))], "bind-rename-plain"),
    "publish-other-remote": ("push to second instead of origin", [
        ("mutation", PUSH, PUSH.replace("action.remote", '"second"'))], "bind-actions-plain"),
    "publish-twice": ("repeat the network command", [
        ("remotes", 'try { return pushReport("Published", action, await network(',
         'try { await network(root, ["--at-op", pinned, ...mutationArgs(action)], signal); return pushReport("Published", action, await network(')],
        "bind-actions-plain"),
    "review-letter": ("a stray printable key accepts a destructive review", [
        ("app", CONFIRM, CONFIRM + '\n    if (key.name === "x") { void submit(); return; }')], "letter-review"),
    "menu-letter": ("a stray printable key invokes the Git menu selection", [
        ("app", PICKER, PICKER + '\n    if (key.name === "x") { chooseSelected(); return; }')], "letter-menu"),
})


for kind, place in (("review", "back"), ("menu", "git")):
    @check(f"letter-{kind}", f"x in the {kind} cannot publish anything")
    def letter(t, p=place):
        r = opened(t, p)
        r.a.press("x")
        r.a.p.pump(2)
        expect(r.title in r.s.text(), "x accepted or closed the prompt")
        close(r)


if __name__ == "__main__":
    sys.exit(S.main())
