#!/usr/bin/env python3
"""Safety checks of the terminal's input: a paste, or a reply of the terminal, never acts as keys, however it arrives.

  python3 -B bench/blood/input_safety.py APP [CHECK...] [--list] [--keep]

The rule: bytes of an unfinished sequence are never read as keys, however they are split. Only a lone ESC may be decided by time.
Built like safety.py, which explains the arguments. The paste-* checks in describe_safety.py cover what of a paste is stored.
"""
import os, re, signal, sys, time
from pathlib import Path
import apps, safety as S
from describe_safety import Editor, Form
from e2e import App, WIDE
from safety import MAIN, UNDO, browsing, check, expect

S.CHECKS.clear()  # those of describe_safety.py run there

START, END = b"\x1b[200~", b"\x1b[201~"
KEYS = b"neDu\rSa\ryr\r q"  # new, edit, describe, undo, squash, abandon, rebase, each with Enters after it, and quit
RECEIVING = "Receiving a paste"
LATE = "after an ESC on its own it reads the rest as keys"
NOT_SHOWN = "it says nothing about a paste under way, and Esc doesn't end one"


def graph(t):
    a = t.start()
    a.p.settle()
    a.p.pump(1)
    return a


def writes(t):
    return [" ".join(r.args)[:120] for r in t.shim.writes()]


def screen(a):
    return a.s.lines()[2:-2]


def untouched(t, a, before, what):
    expect(not writes(t), f"{what}: it wrote {writes(t)}")
    a.alive()
    expect(screen(a) == before, f"{what}: the screen changed")


def keys_work(a):
    before = screen(a)
    a.press("j")
    a.p.settle()
    a.p.pump(0.5)
    expect(screen(a) != before, "j does nothing any more")
    a.press("k")
    a.p.settle()


# ---- split and stalled pastes

# A terminal can deliver just the first byte of the paste opener as Esc.
# A separate press followed by a complete opener has two ESC bytes.
def late_text(t, a):
    a.write(START[:1])
    a.p.pump(0.113)
    a.write(START[1:] + b"late text" + END)
    a.p.pump(1)
    expect(not writes(t), f"the paste wrote {writes(t)}")


@check("late-field-describe", "113 ms after ESC the paste opener continues: ^S stores the paste once on the original Describe target",
       known_ts="the opener’s first ESC closes Describe")
def _(t):
    e = Editor(t)
    late_text(t, e.a)
    expect(e.is_open(e.a.s), "the split opener closed Describe")
    e.saved(b"rev Xlate text\n")


@check("late-field-form", "the same split in the squash Description: ^S keeps the text in the form, only Apply writes it to B",
       known_ts="the opener’s first ESC leaves the description field")
def _(t):
    f = Form(t, "rev B")
    a = f.a
    original = f.now()
    a.press("k", "enter", interval=0.1)
    a.p.settle()
    if t.port:
        expect("^S keep text" in a.s.text(), "the description editor didn't open")
    late_text(t, a)
    expect("late text" in a.s.text(), "the split opener lost the text in the form")
    a.press("ctrl+s" if t.port else "enter")
    f.ready()
    expect(not writes(t) and f.now() == original, "keeping the text changed the repository")
    expect(f"Destination: {f.change[:8]} " in a.s.text(), "the destination changed")
    a.press("j")
    a.p.pump(1)
    f.apply()
    a.wait(browsing, "the graph after squash", 15)
    expect(len(t.shim.writes()) == 1, f"writes: {writes(t)}")
    expected = b"rev Blate text\n" if t.port else b"late text\n"
    found = [text for _, text in f.now()]
    expect(found == [expected], f"stored {found!r} on B")


@check("late-field-separate", "a separate Esc closes Describe; a complete paste on the graph leaves it closed and changes nothing")
def _(t):
    e = Editor(t)
    a = e.a
    a.write(b"\x1b")
    a.wait(browsing, "Esc to close Describe")
    a.p.settle()
    before = screen(a)
    a.write(START + b"late text" + END)
    a.p.pump(1)
    untouched(t, a, before, "a separate paste on the graph")
    expect(browsing(a.s) and not e.is_open(a.s), "a normal paste reopened Describe")
    a.press("enter")
    a.wait(e.is_open, "Describe on the same revision")
    a.p.settle()
    expect("late text" not in a.s.text(), "the graph paste changed the editor")


for _gap in (0.06, 0.4, 6.5):
    for _name, _marker in (("start", START), ("end", END)):
        for _k in range(1, 6):
            if _gap == 6.5 and _name == "start" and _k == 1:
                continue  # that ESC was a key of its own long ago, and what follows can't be told from typing
            @check(f"split-{_name}-{_k}-{_gap}", f"a paste over the graph whose {_name} marker stops for {_gap} s after {_marker[:_k]!r}: nothing happens, and keys work afterwards")
            def _(t, gap=_gap, k=_k, first=_name == "start"):
                a = graph(t)
                before = screen(a)
                data = START + KEYS + END
                at = k if first else len(START + KEYS) + k
                a.write(data[:at])
                a.p.pump(gap)
                a.write(data[at:])
                a.p.pump(1.5)
                untouched(t, a, before, "the paste")
                keys_work(a)

for _name, _at in (("start", 0), ("middle", 6), ("before-end", len(KEYS))):
    @check(f"stall-{_name}", f"a paste over the graph that stops for 12 s ({_name}): nothing happens, and keys work afterwards")
    def _(t, at=_at):
        a = graph(t)
        before = screen(a)
        a.write(START + KEYS[:at])
        a.p.pump(12)
        expect(not writes(t), f"it wrote {writes(t)}")
        a.write(KEYS[at:] + END)
        a.p.pump(1.5)
        untouched(t, a, before, "the paste")
        keys_work(a)


@check("stall-every-byte", "a paste into a description that arrives byte by byte, with 6 s before one of them: stored as it is", known_ts=LATE)
def _(t):
    e = Editor(t)
    data = START + "one\ttwo é 👩‍👧 three".encode() + END
    for n in range(len(data)):
        e.a.write(data[n:n + 1])
        e.a.p.pump(6 if n == 14 else 0.03)
    e.a.p.pump(1)
    expect(not writes(t), f"it wrote {writes(t)}")
    e.saved("rev Xone\ttwo é 👩‍👧 three\n".encode())


# ---- a paste that never ends

@check("lost-end-says", "a paste without an end: after a while the screen says that it is being received and Esc stops it; no key does anything until then", known_ts=NOT_SHOWN)
def _(t):
    a = graph(t)
    before = screen(a)
    a.write(START + b"one")
    a.p.pump(4)
    expect(RECEIVING in a.s.text() and "Esc" in a.s.text(), "nothing says that a paste is being received")
    for k in (b"n", b"e", b"q", b"\r", b"\x03"):
        a.write(k)
        a.p.pump(0.4)
    untouched(t, a, before, "keys during the paste")
    a.write(b"\x1b")
    a.p.pump(1.5)
    expect(RECEIVING not in a.s.text(), "Esc didn't stop it")
    untouched(t, a, before, "Esc")
    keys_work(a)


@check("lost-end-keeps", "a paste into a description that Esc ends: what came is kept, the editor stays open", known_ts=NOT_SHOWN)
def _(t):
    e = Editor(t)
    e.a.write(START + b" one two")
    e.a.p.pump(4)
    e.a.write(b"\x1b")
    e.a.p.pump(1.5)
    expect(e.is_open(e.a.s), "the Esc closed the editor too")
    e.saved(b"rev X one two\n")


@check("lost-end-late", "after Esc has ended a paste over the graph, the rest arrives with its end marker: still no key")
def _(t):
    a = graph(t)
    before = screen(a)
    a.write(START + b"one")
    a.p.pump(4)
    a.write(b"\x1b")
    a.p.pump(1.5)
    a.write(KEYS + END)
    a.p.pump(1.5)
    untouched(t, a, before, "the rest of the paste")


@check("esc-inside", "an ESC with something behind it in the same read doesn't end a paste", known_ts=None)
def _(t):
    a = graph(t)
    before = screen(a)
    a.write(START + b"one")
    a.p.pump(4)
    for part in (b"\x1bn", b"\x1b[A", b"\x1b[2", b"01~n\x1b[20"):
        a.write(part if part != b"01~n\x1b[20" else b"00~" + KEYS)
        a.p.pump(0.6)
        expect(not writes(t), f"it wrote {writes(t)}")
    a.write(END)
    a.p.pump(1.5)
    untouched(t, a, before, "the paste")
    keys_work(a)


# ---- Esc during a paste

ESCS = {"plain": (b"\x1b", b"\x1b", b""), "kitty": (b"\x1b[27;1:1u", b"\x1b[27;1:2u", b"\x1b[27;1:3u")}
for _name, _codes in ESCS.items():
    for _repeats, _wait in ((0, 0), (1, 0.25), (1, 0.45), (1, 0.66), (2, 0.45), (20, 0.45), (3, 0.12)):
        @check(f"esc-held-{_name}-{_repeats}-{_wait}", f"Esc held during a stalled paste ({_name}, {_repeats} repeats, the first after {_wait} s), then the rest arrives: one press ends the paste, and none of the rest is a key")
        def _(t, codes=_codes, repeats=_repeats, wait=_wait):
            a = graph(t)
            before = screen(a)
            a.write(START + b"one")
            a.p.pump(4)
            down, again, up = codes
            a.write(down)
            a.p.pump(wait or 0.08)
            for _ in range(repeats):
                a.write(again)
                a.p.pump(0.033)
            if up:
                a.write(up)
            a.p.pump(1.5)
            a.write(KEYS + END)
            a.p.pump(1.5)
            untouched(t, a, before, "the rest of the paste")


@check("esc-twice", "Esc pressed twice, 0.3 s apart, during a stalled paste, then the rest arrives: none of it is a key")
def _(t):
    a = graph(t)
    before = screen(a)
    a.write(START + b"one")
    a.p.pump(4)
    for _ in range(2):
        a.write(b"\x1b[27;1:1u")
        a.p.pump(0.06)
        a.write(b"\x1b[27;1:3u")
        a.p.pump(0.24)
    a.p.pump(1.5)
    a.write(KEYS + END)
    a.p.pump(1.5)
    untouched(t, a, before, "the rest of the paste")


@check("esc-reply-late", "a reply of the terminal stalls, the user presses Esc, then the rest of it arrives: still no key", known_ts=LATE)
def _(t):
    for reply, k in ((SEQUENCES["background"], 12), (SEQUENCES["colour"], 9), (SEQUENCES["termcap"], 9), (SEQUENCES["version"], 6)):
        a = graph(t)
        before = screen(a)
        a.write(reply[:k])
        a.p.pump(4)
        a.write(b"\x1b[27;1:1u\x1b[27;1:3u")
        a.p.pump(2)
        a.write(reply[k:])
        a.p.pump(1.5)
        untouched(t, a, before, f"the rest of {reply!r}")
        a.p.close()
        t.running.remove(a)


@check("keys-inside", "keys pressed while a paste into a description stalls, as kitty reports them: neither text nor keys")
def _(t):
    e = Editor(t)
    e.a.write(START + b" one")
    for key in (b"\x1b[110;1:1u", b"\x1b[110;1:3u", b"\x1b[13;1:1u", b"\x1b[115;5:1u", b"\x1b[99;5:1u", b"\x1b[B", b"\x1b[<0;40;12M", b"\x1b[I"):
        e.a.p.pump(0.7)
        e.a.write(key)
    e.a.p.pump(1)
    expect(not writes(t), f"it wrote {writes(t)}")
    expect(e.is_open(e.a.s), "the editor closed")
    e.a.write(b" two" + END)
    e.a.p.pump(1.5)
    e.saved(b"rev X one two\n")

# ---- where a paste lands

def over(t, a, what):
    """Pastes keys here, at once and with a stall. Nothing may be written, and the app goes on."""
    for data in ([START + KEYS + END], [START + b"\r", KEYS + END]):
        for part in data:
            a.write(part)
            a.p.pump(6.5 if len(data) > 1 and part is data[0] else 1)
        expect(not writes(t), f"over {what} it wrote {writes(t)}")
        a.alive()


for _name, _plan in (("rebase", MAIN), ("undo", UNDO)):
    @check(f"over-review-{_name}", f"a paste with Enters over the review of a {_name}: it isn't applied, and the review stays")
    def _(t, plan=_plan):
        f = S.Flow(t, plan).review()
        f.a.p.pump(1.5)
        before = screen(f.a)
        over(t, f.a, "the review")
        expect(screen(f.a) == before, "the review changed")

for _name, _keys, _mark in (("menu", ["space"], None), ("help", ["?"], None), ("destination", ["r"], None), ("revset", ["L"], None), ("search", ["/"], None), ("files", ["l"], None), ("files-filter", ["l", "/"], None)):
    @check(f"over-{_name}", f"a paste with keys and Enters over {_name}: nothing is written")
    def _(t, keys=_keys):
        a = graph(t)
        for k in keys:
            a.press(k)
            a.p.settle()
            a.p.pump(0.7)
        over(t, a, " ".join(keys))


@check("over-squash-form", "a paste with Enters over the squash form, on Apply: nothing is squashed")
def _(t):
    f = Form(t, "title")
    over(t, f.a, "the squash form")


# ---- everything else goes on

@check("resize-during", "the window is resized while a paste is stalled: the paste stays text", )
def _(t):
    e = Editor(t)
    e.a.write(START + b" one")
    e.a.p.pump(0.5)
    e.a.resize(130, 35)
    e.a.p.pump(3)
    e.a.resize(150, 40)
    e.a.p.pump(1)
    e.a.write(b" two\x13 three" + END)
    e.a.p.pump(1.5)
    expect(not writes(t), f"it wrote {writes(t)}")
    e.saved(b"rev X one two three\n")


for _sig in (signal.SIGTERM, signal.SIGHUP):
    @check(f"ends-{_sig.name}", f"{_sig.name} during a stalled paste: the app ends within 5 s, writes nothing and restores the terminal")
    def _(t, sig=_sig):
        a = graph(t)
        a.write(START + KEYS)
        a.p.pump(3)
        a.p.kill(sig)
        expect(a.p.wait(5) is not None, "still running")
        a.restored()
        expect(not writes(t), f"it wrote {writes(t)}")


@check("ends-closed", "the terminal is closed during a stalled paste: the app ends and writes nothing")
def _(t):
    a = graph(t)
    a.write(START + KEYS)
    a.p.pump(3)
    S.close_pty(a)
    end = time.time() + 5
    while a.p.alive() and time.time() < end:
        S.pause(a, 0.05)
    expect(not a.p.alive(), "still running")
    expect(not writes(t), f"it wrote {writes(t)}")


# ---- replies, reports and keys that arrive in pieces

SEQUENCES = {"background": b"\x1b]11;rgb:1e1e/1e1e/2e2e\x1b\\", "colour": b"\x1b]4;1;rgb:eeee/dede/aeae\x07", "termcap": b"\x1bP1+r524742=382f382f38\x1b\\", "version": b"\x1bP>|kitty(0.35.2 nerd)\x1b\\",
             "mode": b"\x1b[?2026;2$y", "device": b"\x1b[?62;4;52c", "keyboard": b"\x1b[?31u", "size": b"\x1b[48;40;150;800;1200t", "mouse": b"\x1b[<35;40;12M", "focus": b"\x1b[I",
             "release": b"\x1b[110;1:3u"}  # n let go: a key report that does nothing
OF_KEYS = {"down": b"\x1b[B", "down-ss3": b"\x1bOB", "enter": b"\x1b[13;1:1u", "f5": b"\x1b[15~", "page": b"\x1b[6~"}


def pieces(t, a, data, k, gap, after=0.4):
    a.write(data[:k])
    a.p.pump(gap)
    a.write(data[k:])
    a.p.pump(after)
    expect(not writes(t), f"split after {data[:k]!r} it wrote {writes(t)}")
    a.alive()


for _name, _data in SEQUENCES.items():
    for _gap in (0.02, 0.06, 0.3, 1, 10):
        @check(f"split-{_name}-{_gap}", f"{_data!r} stops for {_gap} s, after each byte in turn from the second on: nothing happens, and keys work afterwards")
        def _(t, data=_data, gap=_gap):
            a = graph(t)
            before = screen(a)
            at = range(2, len(data))
            for k in at if gap < 10 else sorted({2, 3, len(data) // 2, len(data) - 1} & set(at)):
                pieces(t, a, data, k, gap)
                untouched(t, a, before, f"split after {data[:k]!r}")
            keys_work(a)

    for _gap in (0.02, 0.4, 10):
        @check(f"late-{_name}-{_gap}", f"{_data!r}, with {_gap} s between the ESC and the rest: at most a lone Esc is seen, never the rest as keys",
               known_ts=LATE if _name in ("background", "colour", "termcap", "version") else None)
        def _(t, data=_data, gap=_gap):
            a = graph(t)
            before = screen(a)
            pieces(t, a, data, 1, gap, 1.5)
            untouched(t, a, before, "the rest")
            keys_work(a)

for _gap in (0.4, 10):
    @check(f"late-paste-{_gap}", f"a paste over the graph, with {_gap} s between the ESC of its start marker and the rest: nothing of it is a key")
    def _(t, gap=_gap):
        a = graph(t)
        before = screen(a)
        pieces(t, a, START + KEYS + END, 1, gap, 1.5)
        untouched(t, a, before, "the paste")
        keys_work(a)

for _name, _data in OF_KEYS.items():
    for _gap in (0.02, 0.06, 0.4, 3):
        @check(f"split-key-{_name}-{_gap}", f"the key {_data!r} stops for {_gap} s after each byte in turn: that key or nothing, never another one", known_ts=LATE if _name == "down-ss3" else None)
        def _(t, data=_data, gap=_gap):
            for k in range(1, len(data)):
                a = graph(t)
                pieces(t, a, data, k, gap, 1.2)
                text = a.s.text()
                expect(browsing(a.s) and "Review" not in text or data.startswith(b"\x1b[13") and "Describe " in text,
                       f"split after {data[:k]!r} it opened something else")
                expect(not re.search(r"^.*(revset|/)[^\n]*›|No (parent|child)", text), f"split after {data[:k]!r} another key acted")
                a.p.close()
                t.running.remove(a)


# Both the ESC and the next byte arrive alone. A second timeout used to
# navigate to the parent before the key or reply was complete.
DOUBLE = {
    "reply": SEQUENCES["mode"], "paste": START + KEYS + END,
    "release": SEQUENCES["release"], "osc": SEQUENCES["background"],
    "ss3": b"\x1bOn",  # keypad decimal: a stray n would run jj new
    "dcs": SEQUENCES["version"], "termcap": SEQUENCES["termcap"],
    "keyboard": SEQUENCES["keyboard"], "enter": OF_KEYS["enter"],
}

for _name, _data in DOUBLE.items():
    for _flags in (False, True):
        @check("double-" + _name + ("-kitty" if _flags else ""),
               f"{_data!r} split twice with 400 ms gaps: no navigation or unrelated action")
        def _(t, data=_data, flags=_flags):
            a = reporting(t) if flags else graph(t)
            before, selected = screen(a), S.selected(a.s)
            expect(selected and t.repo.ids()["X"][0].startswith(selected), "didn't start on X")
            for i, chunk in enumerate((data[:1], data[1:2], data[2:])):
                a.write(chunk)
                a.p.pump(0.4)
                expect(not writes(t), f"after {chunk!r}: {writes(t)}")
                if i < 2:
                    untouched(t, a, before, f"after {chunk!r}")
            a.p.pump(1)
            if data == OF_KEYS["enter"] and f"Describe {selected}" in a.s.text():
                expect(not writes(t), "Enter wrote instead of opening the editor")
                return
            untouched(t, a, before, repr(data))
            keys_work(a)


# ---- a slow, uneven link

def or_known(**kw):
    """The original fails some of these, now one and now another: how the pieces fall also depends on the machine."""
    def wrap(fn):
        def run(t):
            try:
                fn(t, **kw)
            except S.Fail as x:
                if t.port:
                    raise
                t.notes.append(f"KNOWN, {LATE}: {str(x)[:120]}")
        return run
    return wrap


LINK = r'''
import fcntl, os, pty, random, select, signal, sys, termios, time, tty
seed, stall, whole, argv = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3] == "whole", sys.argv[5:]
rnd = random.Random(seed)
size = fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8)
pid, fd = pty.fork()
if pid == 0:
    fcntl.ioctl(0, termios.TIOCSWINSZ, size)
    os.execvp(argv[0], argv)
tty.setraw(0)
# Flush each event so even an interrupted run leaves the packets that reached the app.
trace = open(sys.argv[4], "x", buffering=1)
print("# monotonic_ns event hex; seed", seed, "stall", stall, "whole", whole, file=trace)
def packet(event, data):
    print(time.monotonic_ns(), event, data.hex(), file=trace)
def deliver(f, data):
    n = os.write(to[f], data)
    packet("write-app" if f == 0 else "write-terminal", data[:n])
    return data[n:]
waiting = {0: [], fd: []}  # (due, bytes) from there
last = {0: 0.0, fd: 0.0}
to = {0: fd, fd: 1}
def cut(data, small):
    while data:
        n = rnd.randint(1, 6) if small else rnd.randint(200, 1400)
        yield data[:n]
        data = data[n:]
while True:
    now = time.monotonic()
    due = min((q[0][0] for q in waiting.values() if q), default=now + 1)
    for f in select.select([0, fd], [], [], max(0, due - now))[0]:
        try:
            data = os.read(f, 65536)
            packet("read-terminal" if f == 0 else "read-app", data)
        except OSError:
            data = b""
        if not data:
            if f == 0:
                os.kill(pid, signal.SIGHUP)
            else:
                for _, d in waiting[fd]:
                    while d:
                        d = deliver(fd, d)
            os._exit(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) & 255)
        for part in [data] if whole and f == 0 else cut(data, f == 0 and len(data) < 400):
            at = max(last[f], time.monotonic() + 0.04) + rnd.expovariate(1 / 0.03) * (rnd.random() < 0.5)
            if f == 0 and stall and rnd.random() < 0.04:
                at += rnd.uniform(0.3, stall)
            last[f] = at
            waiting[f].append((at, part))
    for f, q in waiting.items():
        while q and q[0][0] <= time.monotonic():
            d = q.pop(0)[1]
            while d:
                d = deliver(f, d)
'''


def linked(t, seed, stall, whole=False):
    """The app behind a link with 40 ms of delay, uneven packets of a few bytes, and now and then a stall of up to `stall` s.
    `whole`: what is written at once isn't cut in pieces, as a real link rarely does with the few bytes of a key."""
    path = t.tmp / "link.py"
    path.write_text(LINK)
    directory = Path(os.environ.get("BLOOD_LINK_LOGS", apps.WORK / "packets")).resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    trace = directory / f"{t.app}-{stall}-{seed}-{t.tag}.log"
    t.notes.append(f"packets: {trace}")
    t.link_target = t.repo.ids()["X"]
    a = App(t, [sys.executable, "-SB", str(path), str(seed), str(stall), "whole" if whole else "cut", str(trace), *apps.command(t.app, str(t.path))], WIDE, apps.environment(t.app, t.fixture, t.env))
    a.log.append(f"packets: {trace}")
    a.wait(lambda s: "rev base" in s.text(), "the graph over the link", 60)
    calm(a, stall)
    return a


def pressed(a, stall, key, done, what):
    """Presses a key until it arrives: one cut in two may be dropped, but never taken for another."""
    for _ in range(4):
        a.write(key)
        if a.p.pump(6 + 2 * stall, done) is not None or done(a.s):
            return
    a.wait(done, what, 1)


def calm(a, stall):
    a.p.pump(3 + 2 * stall)


for _stall in (0, 7):
    for _seed in range(1, 7):
        @check(f"link-graph-{_stall}-{_seed}", f"over a slow link (stalls up to {_stall} s, seed {_seed}): start, a paste of keys over the graph, mouse and focus reports: nothing is written, and keys work afterwards")
        @or_known(seed=_seed, stall=_stall)
        def _(t, seed, stall):
            a = linked(t, seed, stall)
            expect(not writes(t), f"after the start it wrote {writes(t)}")
            before = screen(a)
            for data in (START + KEYS + END, b"".join(SEQUENCES[n] for n in ("mouse", "focus", "size", "background", "mouse")), START + KEYS * 3 + END):
                a.write(data)
                calm(a, stall)
                a.p.pump(len(data) * 0.03 + stall * len(data) / 60)
                untouched(t, a, before, f"{data[:20]!r}")
            pressed(a, stall, b"j", lambda s: s.lines()[2:-2] != before, "the selection moving with j")

        @check(f"link-describe-{_stall}-{_seed}", f"over a slow link (stalls up to {_stall} s, seed {_seed}): a paste with ^S, ^C and Enter in it, into a description: stored without them, once, by the ^S after it")
        @or_known(seed=_seed, stall=_stall)
        def _(t, seed, stall):
            a = linked(t, seed, stall)
            pressed(a, stall, b"\x1b[13;1:1u", lambda s: "Describe " in s.text(), "the editor")
            calm(a, stall)
            text = b" one\x13two\x03 three\rfour five six seven \x1b[Aeight"
            a.write(START + text + END)
            calm(a, stall)
            a.p.pump(3 + stall * 3)
            expect(not writes(t), f"the paste wrote {writes(t)}")
            pressed(a, stall, b"\x1b[115;5u", lambda s: browsing(s) and t.shim.writes(), "the save")
            check_description(t)

@check("double-focus-describe", "a focus report in three packets before Enter must not redirect a description from X to its parent")
def _(t):
    original = t.repo.ids()["X"][0][:8]
    a = linked(t, 2, 0, True)
    for chunk in (b"\x1b", b"[", b"I"):
        a.write(chunk)
        a.p.pump(0.4)
    a.write(OF_KEYS["enter"])
    a.wait(lambda s: "Describe " in s.text(), "the editor")
    title = next(line for line in a.s.lines() if "Describe " in line)
    a.write(START + b" one\x13two\x03 three\rfour five six seven \x1b[Aeight" + END)
    a.p.pump(1)
    expect(not writes(t), "the paste started a write")
    a.write(b"\x1b[115;5u")
    a.wait(lambda s: browsing(s) and t.shim.writes(), "the save")
    check_description(t)
    expect(f"Describe {original}" in title, f"wrong editor: {title}")


def check_description(t):
    calls = t.shim.writes()
    expect(len(calls) == 1, f"writes: {writes(t)}")
    change = t.repo.read("log", "--no-graph", "-r", "@", "-T", "change_id")
    target, commit = t.link_target
    expect(change == target and "describe" in calls[0].args and (not t.port or calls[0].args[calls[0].args.index("describe") + 1] == S.revision_arg(t, commit)),
           f"expected describe on {target[:8]} ({commit[:12]}), got {writes(t)}")
    stored = t.repo.read("log", "--no-graph", "-r", "@", "-T", "description")
    expect(re.fullmatch(r"rev X onetwo three\nfour five six seven (\[A)?eight\n", stored),
           f"expected the paste on @ ({change[:8]}), stored {stored!r}; writes: {writes(t)}")


# Only replay logs from the generated link-describe fixtures. A new terminal
# would send extra answers, so suppress them and replay the recorded ones.
if os.environ.get("BLOOD_REPLAY"):
    @check("replay-description", "the logged input stream describes X exactly once")
    def _(t):
        trace = Path(os.environ["BLOOD_REPLAY"])
        events = [line.split() for line in trace.read_text().splitlines() if not line.startswith("#")]
        start = int(next(at for at, event, *_ in events if event == "read-app"))
        packets = [(int(at), bytes.fromhex(data)) for at, event, data in events if event == "write-app"]
        expect(packets and START in b"".join(data for _, data in packets), "missing paste in trace")
        t.link_target = t.repo.ids()["X"]
        a = t.launch([str(t.path)])
        feed = a.s.feed

        def silent(text):
            feed(text)
            a.s.replies.clear()

        a.s.feed = silent
        a.wait(lambda s: a.p.bytes_out > 0, "first output")
        origin = time.monotonic_ns()
        for at, data in packets:
            remaining = (origin + at - start - time.monotonic_ns()) / 1e9
            if remaining > 0:
                a.p.pump(remaining)
            a.write(data)
        # The shim logs the command before jj starts and its status on exit.
        # Recheck even when the terminal is quiet: status is independent of redraws.
        deadline = time.monotonic() + 60
        while True:
            calls = t.shim.writes()
            expect(len(calls) <= 1, f"multiple writes during replay: {writes(t)}")
            if calls and calls[0].status is not None:
                expect(calls[0].status == 0, f"write exited {calls[0].status}: {writes(t)}")
                break
            a.alive()
            remaining = deadline - time.monotonic()
            expect(remaining > 0, f"no completed write within 60 s: {writes(t)}")
            a.p.pump(min(0.1, remaining))
        a.p.settle()
        check_description(t)


def disturb(t, a, verify):
    for data in (b"jk[]@", b"\x12", SEQUENCES["focus"], START + b"jk[]@" + END):
        a.write(data)
        a.p.pump(0.5)
        verify()
        expect(not writes(t), f"input {data!r} wrote {writes(t)}")
    for size in ((130, 35), WIDE):
        a.resize(*size)
        a.p.pump(0.5)
        verify()
        expect(not writes(t), "resize wrote")


@check("target-describe", "navigation text, refresh, focus, paste and resize keep the editor and its save bound to D")
def _(t):
    e = Editor(t, "D")

    def bound():
        expect(e.is_open(e.a.s), f"lost Describe {e.change[:8]}")

    disturb(t, e.a, bound)
    e.type(" end")
    bound()
    e.saved(b"rev Djk[]@jk[]@ end\n")
    args = t.shim.writes()[0].args
    expect(args[args.index("describe") + 1] == S.revision_arg(t, e.commit), "describe targeted a different commit")


@check("target-form", "refresh, navigation, focus, paste and resize preserve the squash source D and chosen destination B")
def _(t):
    f = Form(t, "rev B")
    source, dest = (t.repo.read("log", "--no-graph", "-r", c, "-T", "commit_id") for c in (f.source, f.change))
    titles = []

    def bound():
        text = f.a.s.text()
        expect(f.is_open(f.a.s) and f"Source {f.source[:8]}" in text and f"Destination: {f.change[:8]}" in text,
               "the squash form lost its source or destination")
        titles.append(next(line for line in f.a.s.lines() if "Squash changes" in line))

    bound()
    disturb(t, f.a, bound)
    # Returning focus invalidates the preview. Review it again before applying.
    f.a.press("p")
    f.ready()
    f.a.p.pump(1)
    bound()
    expect(not writes(t), "refresh wrote")
    f.apply()
    f.a.wait(browsing, "the graph after squash", 15)
    calls = t.shim.writes()
    expect(len(calls) == 1, f"writes: {writes(t)}")
    args = calls[0].args
    for flag, commit in (("--from", source), ("--into", dest)):
        expect(flag in args and args[args.index(flag) + 1] == S.revision_arg(t, commit), f"wrong {flag}: {args}")
    expect(all(f.source[:8] in title.split("Squash changes", 1)[1] for title in titles),
           f"the squash title doesn't name {f.source[:8]}: {titles[0]}")


# ---- real keys aren't lost to the guard

def kitty(c, kind=1):
    return f"\x1b[{ord(c)};1:{kind}u".encode()


def typed(a, keys, every):
    for k in keys:
        a.write(k)
        a.p.pump(every)


SENTENCE = "The quick brown fox jumps over the lazy dog 0123456789 [200~ ]11;rgb:1e/2e nedu qq "
for _stall in (0, 3):
    for _form in ("plain", "kitty"):
        for _seed in (1, 2, 3):
            @check(f"typing-{_form}-{_stall}-{_seed}", f"over an uneven link (stalls up to {_stall} s, seed {_seed}), {_form} keys: fast typing and a held x in a description all arrive, once and in order")
            def _(t, form=_form, stall=_stall, seed=_seed):
                a = linked(t, seed, stall, True)
                pressed(a, stall, b"\x1b[13;1:1u", lambda s: "Describe " in s.text(), "the editor")
                calm(a, stall)
                plain = form == "plain"
                typed(a, [c.encode() if plain else kitty(c) for c in SENTENCE], 0.03)
                typed(a, [b"x"] * 60 if plain else [kitty("x")] + [kitty("x", 2)] * 59 + [kitty("x", 3)], 0.033)
                calm(a, stall)
                a.p.pump(3 * stall)
                expect(not writes(t), f"typing wrote {writes(t)}")
                pressed(a, stall, b"\x1b[115;5u", lambda s: browsing(s) and t.shim.writes(), "the save")
                stored = t.repo.read("log", "--no-graph", "-r", "@", "-T", "description")
                expect(stored == f"rev X{SENTENCE}{'x' * 60}\n", f"stored {stored!r}")

            @check(f"moving-{_form}-{_stall}-{_seed}", f"over an uneven link (stalls up to {_stall} s, seed {_seed}), {_form} keys: held j and k in the graph all count")
            def _(t, form=_form, stall=_stall, seed=_seed):
                a = linked(t, seed, stall, True)
                order = [c for c, _, _ in t.repo.order()]
                here = lambda s: next((n for n, c in enumerate(order) if c.startswith(S.selected(s) or "-")), None)
                expect(here(a.s) == 0, "it doesn't start on the first row")
                one = (lambda c, n: [c.encode()] * n) if form == "plain" else (lambda c, n: [kitty(c)] + [kitty(c, 2)] * (n - 1) + [kitty(c, 3)])
                for keys, row in ((one("j", 5), 5), (one("k", 3), 2), (one("j", 4), 6), (one("k", 40), 0), (one("j", 40), len(order) - 1), (one("k", 4), len(order) - 5)):
                    typed(a, keys, 0.033)
                    calm(a, stall)
                    a.p.pump(stall)
                    expect(here(a.s) == row, f"row {here(a.s)} instead of {row}")
                expect(not writes(t), f"it wrote {writes(t)}")


def reporting(t):
    """The app in a terminal that says truthfully that it reports every key as a sequence."""
    a = t.launch([str(t.path)])
    a.s.kitty_true = True
    a.ready()
    a.p.pump(1)
    return a


def stopped(t, a=None, kitty=True):
    """A stalled paste over the graph, or what `a` shows, that Esc has stopped, with its end still to come."""
    if not a:
        a = t.start(kitty=kitty)
        a.p.settle()
        a.p.pump(1)
    a.write(START + b"one")
    a.p.pump(4)
    a.write(b"\x1b[27;1:1u" if kitty else b"\x1b")
    a.p.pump(0.05)
    if kitty:
        a.write(b"\x1b[27;1:3u")
    a.p.pump(2.5)
    return a


for _form in ("plain", "kitty"):
    @check(f"guard-keys-{_form}", f"after Esc has stopped a paste whose end never comes: single {_form} keys work, j and k move{'' if _form == 'kitty' else ', in a terminal without the kitty protocol'}", known_ts=NOT_SHOWN)
    def _(t, form=_form):
        a = stopped(t, kitty=form == "kitty")
        for c in "jjk":
            before = screen(a)
            a.write(c.encode() if form == "plain" else kitty(c) + kitty(c, 3))
            a.p.pump(1.2)
            expect(screen(a) != before, f"{c} did nothing")
        expect(not writes(t), f"it wrote {writes(t)}")


@check("guard-burst", "after Esc has stopped a paste: text that arrives at once, in several bursts and seconds apart, is dropped, and the screen says so", known_ts=NOT_SHOWN)
def _(t):
    a = stopped(t)
    before, line = screen(a), a.s.lines()[1]
    for part in (b"neD", b"nn", b"ee uu", KEYS):
        a.write(part)
        a.p.pump(1.5)
        untouched(t, a, before, f"the burst {part!r}")
    expect(re.search("paste|left out", a.s.lines()[1], re.I), f"it doesn't say what happened: {a.s.lines()[1].strip()!r}")
    a.write(END)
    a.p.pump(1)
    keys_work(a)


for _name, _plan in (("rebase", MAIN), ("undo", UNDO)):
    @check(f"guard-bare-{_name}", f"after Esc has stopped a paste over the review of a {_name}, in a terminal that reports every key as a sequence: a line break that comes by itself doesn't apply it, a real Enter does", known_ts=NOT_SHOWN)
    def _(t, plan=_plan):
        a = stopped(t, S.Flow(t, plan, reporting(t)).review().a)
        # The review shows the message about what is left out in a row of its own.
        shown = lambda: ["(message)" if re.search(r"Stopped\. Keys work|Left out text", l) else l for l in screen(a)]
        before = shown()
        for _ in range(3):
            a.write(b"\r")
            a.p.pump(2)
        expect(not writes(t), f"the line break: it wrote {writes(t)}")
        expect(shown() == before, "the line break: the screen changed")
        a.write(b"\x1b[13;1:1u\x1b[13;1:3u")
        a.p.pump(3)
        expect(len(t.shim.writes()) == 1, f"Enter: {writes(t)}")


@check("guard-bare-keys", "the same over the graph: single letters, an ESC and ESC with a letter that come by themselves do nothing, real keys work", known_ts=NOT_SHOWN)
def _(t):
    a = stopped(t, reporting(t))
    before = screen(a)
    for rest in (b"n", b"e", b"D", b"u", b"q", b"\x03", b"\x1b", b"\x1bn", b"/", b"n"):
        a.write(rest)
        a.p.pump(1.5)
        untouched(t, a, before, f"{rest!r}")
    a.write(kitty("j") + kitty("j", 3))
    a.p.pump(1.5)
    expect(screen(a) != before, "a real j did nothing")


@check("guard-over", "once the end of a stopped paste has come, three keys in one read count again")
def _(t):
    a = stopped(t)
    a.write(b" two" + END)
    a.p.pump(1)
    order = [c for c, _, _ in t.repo.order()]
    a.write(b"jjj")
    a.p.pump(1.5)
    expect(order[3].startswith(S.selected(a.s) or "-"), f"{S.selected(a.s)} is selected instead of the fourth row")


@check("guard-off", "without a paste, keys that come in one read all count")
def _(t):
    a = graph(t)
    order = [c for c, _, _ in t.repo.order()]
    a.write(b"jjjjjk")
    a.p.pump(1.5)
    expect(order[4].startswith(S.selected(a.s) or "-"), f"{S.selected(a.s)} is selected instead of the fifth row")

if __name__ == "__main__":
    sys.exit(S.main())