"""A small terminal emulator and a driver that runs an app in a pty and reads its screen back.

Times come from when bytes arrive, so they have no polling error. Screens are arrays of cells
(char, fg, bg, attrs). `Screen.modes` holds the DEC private modes still set, so a test can tell whether
an app gave the terminal back as it found it."""
import codecs, fcntl, os, pty, re, select, signal, struct, termios, time, unicodedata

CSI = re.compile(r"\x1b\[([<=>?]?)([0-9;:]*)([ !\"$'*]*)([@-~])")
KEYS = {
    "up": "\x1b[A", "down": "\x1b[B", "right": "\x1b[C", "left": "\x1b[D", "home": "\x1b[H", "end": "\x1b[F",
    "pageup": "\x1b[5~", "pagedown": "\x1b[6~", "tab": "\t", "enter": "\r", "esc": "\x1b", "space": " ",
}
# What a dark terminal answers to colour queries. Without answers both apps must fall back.
PALETTE = ["000000", "cc241d", "98971a", "d79921", "458588", "b16286", "689d6a", "a89984",
           "928374", "fb4934", "b8bb26", "fabd2f", "83a598", "d3869b", "8ec07c", "ebdbb2"]
FG, BG = "ebdbb2", "1d2021"


def key(name):
    """'j', 'ctrl+l', 'pagedown' … as the bytes a terminal sends."""
    if name.startswith("ctrl+"):
        return chr(ord(name[5]) & 31)
    return KEYS.get(name, name)


def cell_width(ch):
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Cf") or ch in "\u200d\ufe0f":
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def rgb(h):
    return "rgb:" + "/".join(h[i:i + 2] * 2 for i in (0, 2, 4))


class Screen:
    def __init__(self, cols, rows, colors=True):
        self.cols, self.rows, self.colors = cols, rows, colors
        self.x = self.y = 0
        self.fg = self.bg = None
        self.attrs = frozenset()
        self.last, self.pending = " ", ""
        self.replies, self.modes, self.unknown, self.titles = [], {}, set(), []
        self.top, self.bottom = 0, rows - 1
        self.saved = (0, 0)
        self.alt = None  # the main screen's cells while the alternate screen is up
        self.kitty = 0
        self.kitty_flags, self.kitty_true = [], False
        self.bell = 0
        self.wipe()

    def wipe(self):
        self.cells = [[(" ", None, None, frozenset())] * self.cols for _ in range(self.rows)]

    def lines(self):
        return ["".join(c[0] for c in row).rstrip() for row in self.cells]

    def text(self):
        return "\n".join(self.lines())

    def put(self, ch):
        w = cell_width(ch)
        if w == 0:
            if self.x and (unicodedata.category(ch) != "Cf" or ch in "\u200d\ufe0f"):
                x = min(self.x, self.cols) - 1
                while x > 0 and self.cells[self.y][x][0] == "":
                    x -= 1
                c = self.cells[self.y][x]
                self.cells[self.y][x] = (c[0] + ch, *c[1:])
            return
        if self.x + w > self.cols:
            self.x = 0
            if self.y == self.bottom:
                self.scroll(self.top, 1)
            else:
                self.y = min(self.rows - 1, self.y + 1)
        # Writing over half of a wide character blanks its other half.
        row, end = self.cells[self.y], self.x + w
        if self.x and row[self.x][0] == "":
            row[self.x - 1] = (" ", *row[self.x - 1][1:])
        if end < self.cols and row[end][0] == "":
            row[end] = (" ", *row[end][1:])
        self.cells[self.y][self.x] = (ch, self.fg, self.bg, self.attrs)
        if w == 2 and self.x + 1 < self.cols:
            self.cells[self.y][self.x + 1] = ("", self.fg, self.bg, self.attrs)
        self.x += w
        self.last = ch

    def scroll(self, top, n):
        """Move rows top..bottom up by n, or down by -n, filling with blanks."""
        for _ in range(min(abs(n), self.bottom - top + 1)):
            blank = [(" ", None, self.bg, frozenset())] * self.cols
            if n > 0:
                del self.cells[top]
                self.cells.insert(self.bottom, blank)
            else:
                del self.cells[self.bottom]
                self.cells.insert(top, blank)

    def erase(self, y, a, b):
        for x in range(max(0, a), min(self.cols, b)):
            self.cells[y][x] = (" ", None, self.bg, frozenset())

    def feed(self, data):
        s = self.pending + data
        self.pending = ""
        i, n = 0, len(s)
        while i < n:
            ch = s[i]
            if ch == "\x1b":
                used = self.escape(s, i)
                if used == 0:
                    self.pending = s[i:]
                    return
                i += used
                continue
            if ch == "\r":
                self.x = 0
            elif ch == "\n":
                if self.y == self.bottom:
                    self.scroll(self.top, 1)
                else:
                    self.y = min(self.rows - 1, self.y + 1)
            elif ch == "\b":
                self.x = max(0, self.x - 1)
            elif ch == "\t":
                self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
            elif ch == "\a":
                self.bell += 1
            elif "\x80" <= ch <= "\x9f":
                self.unknown.add(f"C1 {ord(ch):02x}")
            elif ch >= " " and ch != "\x7f":
                self.put(ch)
            i += 1

    def escape(self, s, i):
        """Handle the sequence at s[i]; return its length, or 0 if it's still incomplete."""
        if i + 1 >= len(s):
            return 0
        kind = s[i + 1]
        if kind in "]P_^":
            ends = [e + k for e, k in ((s.find("\x1b\\", i + 2), 2), (s.find("\x07", i + 2), 1)) if e >= 0]
            if not ends:
                return 0
            end = min(ends)
            if kind == "]":
                self.osc(s[i + 2:end].rstrip("\x07\x1b\\"))
            return end - i
        if kind != "[":
            if kind == "7":
                self.saved = (self.x, self.y)
            elif kind == "8":
                self.x, self.y = self.saved
            elif kind == "M":
                if self.y == self.top:
                    self.scroll(self.top, -1)
                else:
                    self.y = max(0, self.y - 1)
            return 3 if kind in "()#%*+ " and i + 2 < len(s) else 2
        m = CSI.match(s, i)
        if not m:
            return 0 if len(s) - i < 64 else 2
        self.csi(m[1], m[2], m[3], m[4])
        return m.end() - i

    def osc(self, body):
        code, _, rest = body.partition(";")
        if code in ("0", "1", "2"):
            self.titles.append(rest)
        if not self.colors:
            return
        if code in ("10", "11", "12") and rest.startswith("?"):
            self.replies.append(f"\x1b]{code};{rgb(BG if code == '11' else FG)}\x1b\\")
        elif code == "4":
            parts = rest.split(";")
            for n, q in zip(parts[::2], parts[1::2]):
                if q == "?" and n.isdigit() and int(n) < 16:
                    self.replies.append(f"\x1b]4;{n};{rgb(PALETTE[int(n)])}\x1b\\")

    def csi(self, prefix, raw, inter, final):
        p = [int(v) if v.isdigit() else 0 for v in raw.replace(":", ";").split(";")]
        a = p[0]
        if prefix or inter:
            if prefix == "?" and inter == "$" and final == "p":
                # 0: grapheme clusters (2027) aren't emulated, so apps must not count on them.
                self.replies.append(f"\x1b[?{a};{0 if a == 2027 else 1 if self.modes.get(a) else 2}$y")
            elif prefix == "?" and final == "u":
                self.replies.append(f"\x1b[?{self.kitty_flags[-1] if self.kitty_true and self.kitty_flags else self.kitty}u")
            elif prefix == ">" and final == "u":
                self.kitty += 1  # counts pushes; the driver keeps sending legacy keys, so the answer above isn't the flags unless kitty_true
                self.kitty_flags.append(a)
            elif prefix == "<" and final == "u":
                self.kitty = max(0, self.kitty - max(1, a))
                del self.kitty_flags[self.kitty:]
            elif prefix == "?" and final in "hl" and not inter:
                for mode in p:
                    self.modes[mode] = final == "h"
                    if mode in (47, 1047, 1049):
                        if final == "h" and self.alt is None:
                            self.alt, self.main_xy = self.cells, (self.x, self.y)
                            self.wipe()
                        elif final == "l" and self.alt is not None:
                            self.cells, self.alt = self.alt, None
                            if mode == 1049:
                                self.x, self.y = min(self.main_xy[0], self.cols - 1), min(self.main_xy[1], self.rows - 1)
            return
        if final == "m":
            self.sgr(raw)
        elif final in "Hf":
            self.y = min(self.rows, max(1, a)) - 1
            self.x = min(self.cols, max(1, p[1] if len(p) > 1 else 1)) - 1
        elif final == "A":
            self.y = max(0, self.y - max(1, a))
        elif final == "B":
            self.y = min(self.rows - 1, self.y + max(1, a))
        elif final == "C":
            self.x = min(self.cols - 1, self.x + max(1, a))
        elif final == "D":
            self.x = max(0, self.x - max(1, a))
        elif final == "G":
            self.x = min(self.cols, max(1, a)) - 1
        elif final == "d":
            self.y = min(self.rows, max(1, a)) - 1
        elif final == "X":
            self.erase(self.y, self.x, self.x + max(1, a))
        elif final == "b":
            for _ in range(max(1, a)):
                self.put(self.last)
        elif final == "K":
            self.erase(self.y, 0 if a else self.x, self.x + 1 if a == 1 else self.cols)
        elif final == "J":
            if a >= 2:
                for y in range(self.rows):
                    self.erase(y, 0, self.cols)
            elif a == 0:
                self.erase(self.y, self.x, self.cols)
                for y in range(self.y + 1, self.rows):
                    self.erase(y, 0, self.cols)
        elif final == "r":
            self.top = max(1, a) - 1
            self.bottom = (p[1] if len(p) > 1 and p[1] else self.rows) - 1
            self.x = self.y = 0
        elif final in "ST":
            self.scroll(self.top, max(1, a) if final == "S" else -max(1, a))
        elif final in "LM" and self.top <= self.y <= self.bottom:
            self.scroll(self.y, max(1, a) if final == "M" else -max(1, a))
        elif final in "@P":
            row, n = self.cells[self.y], max(1, a)
            blank = [(" ", None, self.bg, frozenset())] * n
            self.cells[self.y] = (row[: self.x] + blank + row[self.x:] if final == "@" else row[: self.x] + row[self.x + n:] + blank)[: self.cols]
        elif final == "c":
            self.replies.append("\x1b[?62;22c")
        elif final == "n" and a == 6:
            self.replies.append(f"\x1b[{self.y + 1};{self.x + 1}R")
        elif final == "s":
            self.saved = (self.x, self.y)
        elif final == "u":
            self.x, self.y = self.saved
        elif final not in "hlntq":
            self.unknown.add(f"CSI {final}")

    NAMES = {1: "bold", 2: "dim", 3: "italic", 4: "underline", 7: "reverse", 9: "strike"}
    OFF = {22: {"bold", "dim"}, 23: {"italic"}, 24: {"underline"}, 27: {"reverse"}, 29: {"strike"}}

    def sgr(self, raw):
        p = [int(v) if v.isdigit() else 0 for v in raw.replace(":", ";").split(";")]
        i = 0
        while i < len(p):
            v = p[i]
            if v == 0:
                self.fg = self.bg = None
                self.attrs = frozenset()
            elif v in self.NAMES:
                self.attrs |= {self.NAMES[v]}
            elif v in self.OFF:
                self.attrs -= self.OFF[v]
            elif 30 <= v <= 37 or 90 <= v <= 97:
                self.fg = ("idx", v - 30 if v < 90 else v - 82)
            elif 40 <= v <= 47 or 100 <= v <= 107:
                self.bg = ("idx", v - 40 if v < 100 else v - 92)
            elif v == 39:
                self.fg = None
            elif v == 49:
                self.bg = None
            elif v in (38, 48) and i + 1 < len(p):
                if p[i + 1] == 2:
                    color, step = tuple(p[i + 2: i + 5]), 4
                else:
                    color, step = ("idx", p[i + 2] if i + 2 < len(p) else 0), 2
                if v == 38:
                    self.fg = color
                else:
                    self.bg = color
                i += step
            i += 1


class PtyApp:
    """A program in a pty of its own, with its output fed to a Screen. The slave stays open here, so its
    termios settings can still be read after the program has gone."""

    def __init__(self, argv, cols=150, rows=40, env=None, cwd=None, colors=True):
        self.screen = Screen(cols, rows, colors)
        self.decode = codecs.getincrementaldecoder("utf-8")("replace")
        self.bytes_out = 0
        self.raw = bytearray()
        self.keep_raw = False
        self.status = None
        self.last_output = 0.0
        full = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor", **(env or {})}
        for k in ("TMUX", "TMUX_PANE", "STY", "TERM_PROGRAM", "NO_COLOR", "HC_TERMINAL_ID"):
            full.pop(k, None)
        self.fd, self.slave = pty.openpty()
        self.resize(cols, rows, wipe=False)
        self.termios0 = termios.tcgetattr(self.slave)
        ready_r, ready_w = os.pipe()
        self.pid = os.fork()
        if self.pid == 0:
            try:
                os.close(ready_w)
                os.setsid()
                fcntl.ioctl(self.slave, termios.TIOCSCTTY, 0)
                for n in (0, 1, 2):
                    os.dup2(self.slave, n)
                if cwd:
                    os.chdir(cwd)
                os.read(ready_r, 1)
                os.closerange(3, 64)
                os.execvpe(argv[0], argv, full)
            finally:
                os._exit(127)
        os.close(ready_r)
        self.main_pid = self.pid
        self.t0 = time.perf_counter()
        os.close(ready_w)

    def resize(self, cols, rows, wipe=True):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        if wipe:
            s = self.screen
            s.cols, s.rows, s.top, s.bottom = cols, rows, 0, rows - 1
            s.x, s.y = min(s.x, cols - 1), min(s.y, rows - 1)
            blank = (" ", None, None, frozenset())
            fit = lambda cells: ([(r + [blank] * cols)[:cols] for r in cells] + [[blank] * cols for _ in range(rows)])[:rows]
            s.cells = fit(s.cells)
            s.alt = fit(s.alt) if s.alt is not None else None

    def termios_restored(self):
        return termios.tcgetattr(self.slave) == self.termios0

    def pump(self, seconds, until=None):
        """Read output for up to `seconds`. Return the perf_counter time `until(screen)` first held, else None."""
        end = time.perf_counter() + seconds
        while True:
            left = end - time.perf_counter()
            if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                return None
            try:
                data = os.read(self.fd, 1 << 16)
            except OSError:
                return None
            at = self.last_output = time.perf_counter()
            self.bytes_out += len(data)
            if self.keep_raw:
                self.raw += data
            self.screen.feed(self.decode.decode(data))
            replies, self.screen.replies = self.screen.replies, []
            for r in replies:
                os.write(self.fd, r.encode())
            if until and until(self.screen):
                return at

    def record(self, seconds, script=()):
        """Read for `seconds` without parsing, so emulating the screen can't slow the app down. `script` is
        [(offset, bytes)] to send along the way. Returns ([(sent_at, bytes)], [(read_at, bytes)]); pass the
        second to replay()."""
        start = time.perf_counter()
        todo = [(start + at, data.encode() if isinstance(data, str) else data) for at, data in script]
        sent, chunks, end = [], [], start + seconds
        while True:
            now = time.perf_counter()
            while todo and todo[0][0] <= now:
                _, data = todo.pop(0)
                sent.append((time.perf_counter(), data))
                os.write(self.fd, data)
            if now >= end:
                return sent, chunks
            wake = min(end, todo[0][0]) if todo else end
            if select.select([self.fd], [], [], max(0, wake - now))[0]:
                try:
                    data = os.read(self.fd, 1 << 20)
                except OSError:
                    return sent, chunks
                at = self.last_output = time.perf_counter()
                self.bytes_out += len(data)
                chunks.append((at, data))

    def replay(self, chunks, until=None):
        """Feed recorded chunks to the screen. Return the time of the first one after which `until(screen)` held.
        All chunks are always fed, so the screen ends up current."""
        hit = None
        for at, data in chunks:
            self.screen.feed(self.decode.decode(data))
            if hit is None and until and until(self.screen):
                hit = at
        for r in self.screen.replies:
            os.write(self.fd, r.encode())
        self.screen.replies = []
        return hit
    def wait_for(self, what, seconds=10):
        """Wait until text (or a predicate of the screen) shows. Return the time it did, or raise with the screen."""
        pred = what if callable(what) else lambda s: what in s.text()
        if pred(self.screen):
            return time.perf_counter()
        at = self.pump(seconds, pred)
        if at is None:
            raise AssertionError(f"timed out after {seconds}s waiting for {what!r}; screen:\n{self.screen.text()}")
        return at

    def settle(self, quiet=0.3, limit=15):
        """Drain until no output arrives for `quiet` seconds. Return when the last output came (0.0 if none ever)."""
        end = time.perf_counter() + limit
        last = max(self.last_output, time.perf_counter())
        while time.perf_counter() < end:
            before = self.bytes_out
            self.pump(quiet, lambda s: True)
            if self.bytes_out == before:
                break
        return self.last_output or last

    def send(self, data):
        os.write(self.fd, data.encode() if isinstance(data, str) else data)

    def press(self, *names, interval=0.0):
        for i, name in enumerate(names):
            if i and interval:
                self.pump(interval)
            self.send(key(name))

    def alive(self):
        if self.pid:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.pid, self.status = 0, os.waitstatus_to_exitcode(status)
        return bool(self.pid)

    def wait(self, seconds=5):
        """Drain output until the program exits. Return its exit status (negative for a signal), or None if still running."""
        end = time.time() + seconds
        while time.time() < end:
            if not self.alive():
                self.pump(0.05)
                return self.status
            self.pump(0.02)
        return None

    def kill(self, sig=signal.SIGKILL):
        if self.alive():
            os.kill(self.pid, sig)

    def close(self):
        if self.alive():
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
            self.pid = 0
        for fd in (self.fd, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()