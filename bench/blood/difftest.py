#!/usr/bin/env python3
"""Differential test of the writes (new, edit, describe, squash, abandon, rebase, undo) and the reads behind them: two programs behind
the probe protocol (oracle.ts) and jj itself, on random repositories.

  python3 -B bench/blood/difftest.py [--a ts] [--b blood] [--cases 1000] [--seed 0] [--jobs 1] [--squashes] [--out FILE.jsonl]
  python3 -B bench/blood/difftest.py --guards --b blood:missing-guard --replay 59   remove the second boundary guard in the reply
  python3 -B bench/blood/difftest.py --guards --seed 168 --cases 7 --jobs 1    three-parent merges, each followed by undo
  python3 -B bench/blood/difftest.py --guards --seed 144 --cases 24 --jobs 1   directed rewrites, each followed by undo
  python3 -B bench/blood/difftest.py --guards --cases 144 --jobs 1         fresh local operands, then swap source and destination roles
  python3 -B bench/blood/difftest.py --replay SEED [--shrink] [--keep]       one case, step by step
  python3 -B bench/blood/difftest.py --faults [--cases 200]                  prove that planted faults are caught
  python3 -B bench/blood/difftest.py --descriptions [--a ts] [--b blood]     a squash that keeps the description keeps every byte of it

Sides: ts, ts-helper, blood, blood-helper (the program at $BLOOD_PROBE), ts:FAULT, the original with a fault from
FAULTS, and blood:FAULT, the port with its list of files or its replies falsified by one from DISK_FAULTS or
REPLY_FAULTS, or with jj's squash replaced by one from SQUASH_FAULTS behind its back.
Each case builds one repository, copies it for a, b and t, and takes 1 to 5 steps on all three. t is the truth: plain jj commands
written here from jj's documentation, and expectations computed from the graph. After every action the case compares
  reply    the two replies, in full
  truth    replies and repositories with t: refusals, new conflicts, tree rows, markers, prefixes, the resulting operations
  repo     the whole operation chain and every view, which hold all commit IDs, bookmarks, tags and workspaces
  disk     files, modes and symlinks of every workspace, Git's HEAD and refs, and the operation the working copy is at
  command  every jj started, from a shim on PATH: writes, previews and snapshots, their arguments, directory and environment
  preview  each side alone: a preview, a read or a refusal changes nothing but the snapshot of pending edits
  message  after a squash or describe, the bytes of the description in the commit object
  listed   the port alone, for undo, abandon and squash: the files its review names are those that went, changed or came back in the folder
Differences that are allowed, each only where it is expected:
  - Only real Blood writes carry --config=jje.write=<digits> directly before the subcommand. Check the exact token in
    the operation against the captured invocation before comparing the recorded command with plain jj.
  - Blood wraps every revision operand in exactly(FULL_ID & ::visible_heads(), 1). Compare the raw prepared, preview and write
    argument vectors to the guarded command before comparing with the original and plain jj, which still take bare IDs.
  - the port passes --message=TEXT, the original --message TEXT. So the original fails on a TEXT with a leading dash; the test then runs jj's
    command on that copy itself, and goes on.
  - a squash that keeps the destination's description is --use-destination-message in the port and --message TEXT in the original, to which jj adds a final
    newline if TEXT has none. Check each against its own jj command, then continue from the port's history. Compare kept messages with the original Git bytes.
  - the port refuses to prepare a squash of a file that jj doesn't list among the change's files, and names it. The original runs it.
  - the port calls a squash failed when jj had nothing to move, which is when the same command adds no operation to the third copy.
  - jj's refusal of an abandon or undo comes when the port prepares it, and when the original applies it.
  - a conflicted file in which only the names behind the conflict markers change may be in the port's list or not, as it may be in jj's own diff.
  - in a summary, the port names a revision by the first line of its description and counts the rest, trimmed after taking control characters out. It marks
    every line of a description under review and the later lines of a command, and quotes odd file names. See summary_labels() and as_shown().
  - The original rejects ambiguous change IDs. The port can act on one exact visible version, checked against plain jj.
  - Every warning fails a local comparison. Count each even if the resulting operation and files agree.
    User descriptions, paths and diff bodies are never a place to strip a marker or a revision guard.
  - jj stops counting at 10 how far a bookmark is ahead or behind, the helper doesn't, whichever program uses it.
  - a description that imitates jj's announcement of a preview misleads the original (not the port), so its trees are then not compared.
  - a control character in a path is spelled \\x09 by one and \\t by the other, and the port's summaries and diffs quote such a path.
  - the port's list may name a conflicted file that reads the same before and after, if jj has another conflict for it.
At the end all three are read through jj and through Git's objects, and a last `jj status` must find nothing to do.
"""
import argparse, collections, hashlib, json, multiprocessing, os, random, re, select, shutil, signal, subprocess, sys, time, tomllib
from pathlib import Path
import genrepo

ROOT = Path(__file__).resolve().parents[2]
JJ = shutil.which("jj")
GLOBAL = ["--no-pager", "--color=never"]
HEX = r"[0-9a-f]"
COMMIT, OPERATION = re.compile(HEX + "{40,64}"), re.compile(HEX + "{128}")
STALE = "The selected revision has changed. Refresh and select it again."
MISREAD = lambda e: re.match(r"error: (unexpected argument '-|a value is required for '--message)", e)  # the original's --message TEXT with a leading dash
NOTHING = "Nothing was squashed: jj found nothing to move."
CHANGED = "Repository changed since this preview. Review the action again before applying."
ANNOUNCED = "Operation left uncommitted because --no-integrate-operation was requested: "
RACED = "Repository changed while preparing the preview. Try again."
NEWER = "The latest operation changed. Open operation history again."
SEVERAL = lambda e: 'The "@" expression resolved to more than one operation' in e  # concurrent operations, until a command without --at-op=@ merges them
REQUEST_TIMEOUT = 90
IGNORED = set(os.environ.get("DT_IGNORE", "").split())  # checks switched off by --ignore; the workers get it through the environment

# The control directory holds this step's clock and seed, a log with one file per jj, and at times a command to run just before the preview.
SHIM = r'''#!/bin/sh
. "$DT_CTL/env"
printf '%s\0' "$PWD" "$JJ_INTERACTIVE" "$GIT_TERMINAL_PROMPT" "$@" > "$DT_CTL/log/$$"
if [ -f "$DT_CTL/hook" ]; then case " $* " in *" --no-integrate-operation "*)
  if mv "$DT_CTL/hook" "$DT_CTL/hook.run" 2>/dev/null; then sh "$DT_CTL/hook.run" >/dev/null 2>&1; fi;; esac; fi
if [ -n "$DT_LOOKUP" ]; then
  case " $* " in
    *" file list "*|*" diff --from at_operation("*)
      exec python3 "$DT_LOOKUP_PY" "$@" ;;
  esac
fi
if [ -n "$DT_FAULT" ]; then exec python3 "$DT_FAULT_PY" "$@"; fi
exec "$DT_JJ" "$@"
'''
# Inject one test condition into the reads behind a copy/rename review. No write is intercepted.
LOOKUP = r'''import json, os, subprocess, sys
from pathlib import Path
jj, args, mode = os.environ["DT_JJ"], sys.argv[1:], os.environ["DT_LOOKUP"]
ctl = Path(os.environ["DT_CTL"])
at = args.index("--at-op")
is_list = args[at + 2:at + 4] == ["file", "list"]
if is_list:
    side = "before" if args[at + 1] == (ctl / "before").read_text() else "after"
    if mode.startswith(side + "-"):
        (ctl / "injected").write_text(mode)
        fault = mode.split("-", 1)[1]
        if fault == "fail":
            sys.exit("injected file lookup failure")
        rows = subprocess.check_output([jj, *args]).splitlines(keepends=True)
        if not rows:
            sys.exit("fixture has no paths")
        bad = {"duplicate": rows + rows[:1], "unknown": rows + [b'"not a requested path"\n'],
               "object": [b'{"path":"wrong"}\n'], "malformed": [b'"unterminated\n'], "truncated": [b"".join(rows).rstrip(b"\n")],
               "empty": [], "incomplete": [rows[-1] if side == "before" else rows[0]]}
        sys.stdout.buffer.writelines(bad[fault])
        sys.exit(0)
elif mode == "duplicate-diff" and args[at + 2:at + 4] == ["diff", "--from"]:
    rows = subprocess.check_output([jj, *args])
    (ctl / "injected").write_text(mode)
    sys.stdout.buffer.write(rows + rows)
    sys.exit(0)
os.execv(jj, [jj, *args])
'''
LOOKUP_CASES = ["duplicate-diff", *(side + "-" + bad for side in ("before", "after")
                for bad in ("fail", "duplicate", "unknown", "object", "malformed", "truncated", "empty"))]

# Runs jj, but with another description where a squash should keep the destination's.
FAULTY = r'''import os, subprocess, sys
jj, fault, args = os.environ["DT_JJ"], os.environ["DT_FAULT"], sys.argv[1:]
if "--use-destination-message" in args:
    whole = list(args)
    side = "--from" if fault == "source-description" else "--into"
    text = subprocess.run([jj, "--ignore-working-copy", "--color=never", "log", "--no-graph", "-r", args[args.index(side) + 1], "-T", "description"], capture_output=True).stdout
    args[args.index("--use-destination-message")] = b"--message=" + (text.removesuffix(b"\n") if fault == "final-newline-lost" else text)
    if fault == "final-newline-lost" and not text.endswith(b"\n\n"):
        args = whole  # jj would add it again
os.execv(jj, [jj, *args])
'''
SQUASH_FAULTS = ("final-newline-lost", "final-newline-added", "source-description")


# ---- normalisation: everything that may differ between two copies, and nothing else

DURATION = re.compile(r"\b(?:\d+ (?:second|minute|hour|day|week|month|year)s? ago|now), lasted [^\n]*")
OWN_ACCORD = ("reconcile divergent operations", "import git", "export git refs")  # operations jj adds before running what it was asked


class Normal:
    """1. The copy's directory. 2. `N ago, lasted N`. 3. Operation IDs, replaced by a hash of the same content without one field: the command
    line jj records when it snapshots or merges operations by itself, since any command may be the one that triggers that.
    4. The offsets (/0, /2) in the hint of "Change ID is divergent". They count hidden commits, so they differ between the operations before and
    after a preview, and the original reads both at once and shows whichever error comes first.
    5. That same command line where an undo's summary shows the operation jj added by itself.
    6. The spelling of a command line with a message or a path, see one_form()."""
    def __init__(self, side):
        self.side = side

    def review(self, summary, op):
        """Only jj's header can contain a command to compare. Leave the entire diff alone."""
        prefix = "Undo this exact operation by applying its inverse:\n\n"
        if not summary.startswith(prefix):
            return summary
        header, sep, body = summary.partition("\nargs: ")
        if not sep:
            return summary
        if op in self.side.spelled:
            shown, canonical = self.side.spelled[op]
            if body == shown or body.startswith(shown + "\n"):
                body = canonical + body[len(shown):]
        return self.text(header) + sep + body

    def text(self, s):
        s = DURATION.sub("<WHEN>", re.sub(re.escape(str(self.side.top)) + r"(?!\w)", "<DIR>", s))
        if "is divergent" in s:
            s = re.sub(r"(select single revision: ).*", r"\1<OFFSETS>", s)
        return re.sub(r"\b[0-9a-f]{12,128}\b", self.op, s) if self.side.ops else s

    def op(self, m):
        raw = m[0]
        if raw in self.side.ops:
            return "op:" + self.side.ops[raw]["id"]
        if len(raw) == 12:
            for full, o in self.side.ops.items():
                if full.startswith(raw):
                    return "op:" + o["id"][:12]
        return raw

    def value(self, v):
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, list):
            return [self.value(x) for x in v]
        if isinstance(v, dict):
            out = {}
            for key, x in v.items():
                if key == "summary" and "operationId" in v:
                    out[key] = self.review(x, v["operationId"]) if v.get("args", [])[:2] == ["op", "revert"] else x
                elif key in ("description", "path", "files", "trees"):
                    out[key] = x
                elif key == "args":
                    out[key] = self.command(x)
                else:
                    out[key] = self.value(x)
            return out
        return v

    def command(self, args):
        if "--at-op" in args[:-1]:  # a command from outside, on an operation of this copy
            i = args.index("--at-op") + 1
            args = [*args[:i], self.text(args[i]), *args[i + 1:]]
        if args[:2] == ["op", "revert"] and len(args) > 2:
            return [*args[:2], self.text(args[2]), *args[3:]]
        return args


ARG = re.compile(r"'((?:\\'|[^'])*)'(?= |\Z)|[^' ]*(?= |\Z)")


def split_args(text):
    """The arguments jj recorded with an operation: some in single quotes, where only ' is escaped, and an empty one left out between two spaces."""
    out, i = [], 0
    while i <= len(text):
        m = ARG.match(text, i)
        assert m, f"unreadable arguments: {text[i:]!r}"
        out.append(m[0] if m[1] is None else m[1].replace("\\'", "'"))
        i = m.end() + 1
    return out


PATH = re.compile(r'root-file:"((?:[^"\\]|\\.)*)"', re.S)
ESCAPES = {"t": "\t", "r": "\r", "n": "\n", "0": "\0", "e": "\x1b", '"': '"', "\\": "\\"}


def one_form(args, port, kept=None):
    """A command in one spelling: paths as they are, and the original's --message TEXT as the port's one argument. The port gets no such help.
    kept: (source, destination, its description) of the squash under way that is to keep the description, for the original."""
    out = list(args)
    start = 1 + len(GLOBAL) if out[:3] == ["jj", *GLOBAL] else 0
    cmd = out[start:start + 1]
    i = start + (5 if cmd == ["squash"] else 2)
    if not port and cmd in (["describe"], ["squash"]) and i + 1 < len(out) and out[i] == "--message":
        out[i:i + 2] = ["--message=" + out[i + 1]]
        if kept and out[max(0, i - 5):i + 1] == ["squash", "--from", kept[0], "--into", kept[1], "--message=" + kept[2]]:
            out[i] = "--use-destination-message"
    if cmd == ["squash"] and out[start + 6:start + 7] == ["--"]:
        i = start + 7
        for j, x in enumerate(out[i:], i):
            if m := PATH.fullmatch(x):
                out[j] = "path:" + re.sub(r"\\(x([0-9a-fA-F]{2})|.)", lambda e: chr(int(e[2], 16)) if e[2] else ESCAPES.get(e[1], "<unknown escape>"), m[1], flags=re.S)
    return out


def literal(path):
    return 'root-file:"' + re.sub(r'["\\]', r"\\\g<0>", path) + '"'


def shown_path(path):
    """How the port should show a path: on one line, and quoted when it has control characters or starts like a quoted one."""
    if not re.search(r"[\x00-\x1f\x7f-\x9f]", path) and not path.startswith('"'):
        return path
    return '"' + re.sub(r'["\\\x00-\x1f\x7f-\x9f]', lambda m: "\\" + m[0] if m[0] in '"\\' else "\\n" if m[0] == "\n" else f"\\u{ord(m[0]):04x}", path) + '"'


# ---- reading a repository without jj

def proto(data):
    """[(field number, value)] of a protobuf message."""
    out, i = [], 0

    def varint():
        nonlocal i
        n = shift = 0
        while True:
            b = data[i]
            i += 1
            n |= (b & 127) << shift
            shift += 7
            if b < 128:
                return n
    while i < len(data):
        key = varint()
        if key & 7 == 0:
            out.append((key >> 3, varint()))
        else:
            assert key & 7 == 2, f"unexpected wire type in {data[:40]!r}"
            n = varint()
            out.append((key >> 3, data[i:i + n]))
            i += n
    return out


def rows(out):
    """The JSON lines of a jj template. Not splitlines(), as JSON leaves other line ends such as U+2028 as they are."""
    return [json.loads(line) for line in out.split("\n") if line]


class Copy:
    """One copy of the repository and what is known about it."""
    expected = None  # exact guarded argv for the port, from review through apply
    port, kept = True, None  # writes a message as the port does

    def __init__(self, top, spec):
        self.top, self.spec, self.ops, self.graphs, self.spelled = Path(top), spec, {}, {}, {}
        self.recorded = {}  # raw jj argument strings, outside the normalised comparison
        self.cwd = genrepo.workdir(spec, top)
        self.repo = self.top / spec["name"]
        self.other = self.repo if self.cwd != self.repo else self.top / "ws2"  # the second workspace, if there is one
        self.git = self.repo / ".git" if spec["colocate"] else self.repo / ".jj/repo/store/git"
        self.ctl = self.top / "ctl"
        (self.ctl / "log").mkdir(parents=True)
        self.normal = Normal(self)
        self.clock(1000)

    def clock(self, n):
        self.env = {**os.environ, **genrepo.jj_env(self.top, n)}
        (self.ctl / "env").write_text("".join(f"export {k}='{self.env[k]}'\n" for k in ("JJ_RANDOMNESS_SEED", "JJ_TIMESTAMP", "JJ_OP_TIMESTAMP")))

    def jj(self, *args, cwd=None):
        p = subprocess.run([JJ, *GLOBAL, *args], cwd=cwd or self.cwd, env={**self.env, "JJ_INTERACTIVE": "0"}, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")

    def operation(self, raw):
        if raw not in self.ops:
            fields = proto((self.repo / ".jj/repo/op_store/operations" / raw).read_bytes()) if set(raw) != {"0"} else []
            meta = proto(dict(fields).get(3, b""))
            m = dict(meta)
            description, snapshot = m.get(3, b"").decode("utf-8", "replace"), bool(m.get(7))
            attributes = {k: v.decode("utf-8", "replace") for k, v in (dict_pair(v) for n, v in meta if n == 6)}
            loose = snapshot or description.startswith(OWN_ACCORD)
            parents = [v.hex() for n, v in fields if n == 2]
            for p in parents:
                self.operation(p)
            view = dict(fields).get(1, b"").hex()  # a hash of all heads, bookmarks, tags, remotes, Git refs and working-copy commits
            description = self.normal.text(description)
            args = attributes.pop("args", "")
            if not loose:
                self.recorded[raw] = args
            if loose:
                # The read that triggered an automatic operation can contain a multiline template.
                # Only its complete, recorded args may differ. Never consume any of the following diff.
                if args:
                    self.spelled[raw] = self.as_shown(visible_text(args)), "<ANY>"
                args = ""
            elif args.startswith(("jj --no-pager '--color=never' ", "jj --no-pager --color=never ")):
                shown, argv = recorded_args(args, self.port, self.kept)
                args = json.dumps([*argv[:3], *self.normal.command(argv[3:])])
                self.spelled[raw] = self.as_shown(shown), args
            else:
                args = self.normal.text(args)
            rest = [(n, v.hex() if isinstance(v, bytes) else v) for n, v in fields if n not in (1, 2, 3)]
            other = [(n, v.hex() if isinstance(v, bytes) else v) for n, v in meta if n not in (3, 6)]
            body = dict(description=description, args=args, snapshot=snapshot, view=view, parents=[self.ops[p]["id"] for p in parents],
                        metadata=other, attributes=attributes, rest=rest)
            self.ops[raw] = {**body, "raw_parents": parents, "workspace": m.get(8, b"").decode(), "id": hashlib.sha512(json.dumps(body, sort_keys=True).encode()).hexdigest()}
        return self.ops[raw]

    def as_shown(self, args):
        """A recorded command in an undo's summary. The port marks its later lines and shortens operation IDs."""
        return OPERATION.sub(lambda m: m[0][:12], marked(args)[2:]) if self.port else args

    def check_recorded(self, previous, writes):
        """A failed or no-op write may leave no operation. Any operation it creates must record that exact invocation."""
        for op in self.recorded.keys() - previous:
            actual = split_args(self.recorded[op])
            if len(writes) != 1 or actual != ["jj", *writes[0]]:
                raise Fail("marker", f"{self.name}: operation {op} recorded {actual}, observed writes {writes}")

    def heads(self):
        return sorted(os.listdir(self.repo / ".jj/repo/op_heads/heads"))

    def chain(self):
        """Every operation that can be reached from the heads, newest first."""
        out, todo = [], sorted(self.heads(), key=lambda raw: self.operation(raw)["id"])
        for raw in todo:
            if raw not in out:
                out.append(raw)
                todo += self.operation(raw)["raw_parents"]
        return out

    def state(self):
        """Everything a user could see change, normalised."""
        chain = self.chain()
        git = {"HEAD": (self.git / "HEAD").read_text()}
        for p in [self.git / "packed-refs", *(self.git / "refs").rglob("*")]:
            if p.is_file() and "refs/jj/keep" not in str(p):  # jj keeps preview commits alive there; nothing shows them
                git[str(p.relative_to(self.git))] = p.read_text()
        spaces = {}
        for where in {self.repo, self.cwd, self.top / "ws2"}:
            if where.exists():
                checkout = proto((where / ".jj/working_copy/checkout").read_bytes())
                at = next(v.hex() for n, v in checkout if isinstance(v, bytes) and len(v) == 64)
                spaces[where.name] = dict(files=genrepo.on_disk(where), at=self.operation(at)["id"] if at in chain else f"{at[:12]} not in the history")
        return dict(heads=len(self.heads()), chain=[self.operation(x) | {"raw_parents": None} for x in chain], git=git, spaces=spaces)

    def index(self):
        """Git's index, which only a changed working copy may touch. It holds times and inodes, so it's compared with itself only."""
        return (self.git / "index").read_bytes() if (self.git / "index").exists() else b""

    def graph(self, op):
        """The commits visible at an operation, read by jj: {commit ID: dict}, newest first."""
        if op not in self.graphs:
            fields = ("commit_id", "change_id", "change_id.shortest().prefix()", "description", "parents.map(|p| p.commit_id())", "conflict", "divergent",
                      "immutable", "current_working_copy", "root", "author.name()", "author.email()", "stringify(author.timestamp())", "stringify(committer.timestamp())",
                      "stringify(bookmarks)", "stringify(tags)", "stringify(working_copies)")
            code, out, err = self.jj("--ignore-working-copy", "--at-op", op, "log", "--no-graph", "-r", "all()", "-T",
                                     "'[' ++ " + " ++ ',' ++ ".join(f"json({f})" for f in fields) + " ++ ']\n'")
            if code:
                raise Fail("repo", f"jj cannot read the repository at {op[:12]}: {err}")
            names = "id change prefix desc parents conflict divergent immutable wc root author email authored committed bookmarks tags spaces".split()
            self.graphs[op] = {c["id"]: c for c in (dict(zip(names, c)) for c in rows(out))}
        return self.graphs[op]

    def take_log(self):
        """The jj processes started since the last call: [(cwd, JJ_INTERACTIVE, GIT_TERMINAL_PROMPT, args)] in order."""
        files = sorted((self.ctl / "log").iterdir(), key=lambda p: p.stat().st_mtime_ns)
        out = []
        for p in files:
            end = time.time() + 5
            while not p.read_bytes().endswith(b"\0") and time.time() < end:  # a jj that was only just started
                time.sleep(.01)
            fields = p.read_bytes().decode("utf-8", "replace").split("\0")[:-1]
            if not fields:  # stopped before the shim got to jj, as when another read of the same request had failed
                p.unlink()
                continue
            cwd, ask, prompt, *args = fields
            out.append((cwd, ask, prompt, args))
            p.unlink()
        return out


def dict_pair(entry):
    e = dict(proto(entry))
    return e.get(1, b"").decode(), e.get(2, b"")


class Fail(Exception):
    def __init__(self, check, why):
        super().__init__(f"{check}: {why}")
        self.check, self.why = check, why


# ---- commands the programs may run

READS = {("evolog",), ("log",), ("op", "log"), ("op", "show"), ("diff",), ("root",), ("--version",), ("config", "get"), ("bookmark", "list"), ("sparse", "list"), ("workspace", "list"),
         ("tag", "list"), ("file", "list"), ("config", "list"), ("git", "remote")}
WRITES = {("rebase",), ("op", "revert"), ("new",), ("edit",), ("describe",), ("squash",), ("abandon",)}


LOCAL_WRITES = {"new", "edit", "describe", "abandon", "squash", "rebase"}
# Display checks also catch shortened IDs and incomplete internal flags.
DISPLAY_GUARD = re.compile(r"exactly\([0-9a-f]+ & ::visible_heads\(\), 1\)")
DISPLAY_MARKER = re.compile(r"(?:--config=)?jje\.write=[0-9]*")
WRITE_MARKER = re.compile(r"--config=jje\.write=[0-9]+")
GUARD = re.compile(r"exactly\(([0-9a-f]{40}|[0-9a-f]{64}) & ::visible_heads\(\), 1\)")


def revision_positions(args):
    """Only the positional operands of the documented forms, never message text or paths."""
    if args[0] == "rebase":
        return (2, 4, 6) if len(args) > 5 else (2, 4)
    if args[0] == "squash":
        return (2, 4)
    return (1,)


def guarded(args):
    """Build the exact Blood command independently, using the selected full commit IDs."""
    out = list(args)
    for i in revision_positions(args):
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", args[i]):
            raise Fail("truth", f"expected a full commit ID at {i}: {args}")
        out[i] = f"exactly({args[i]} & ::visible_heads(), 1)"
    # literal() leaves control characters in the argument. Blood's jj_string spells them as hex.
    if args[0] == "squash":
        for i in range(args.index("--") + 1, len(args)):
            out[i] = re.sub(r"[\x00-\x1f\x7f]", lambda m: f"\\x{ord(m[0]):02x}", args[i])
    return out


def unguard(args):
    out = list(args)
    for i in revision_positions(args):
        match = GUARD.fullmatch(args[i]) if i < len(args) else None
        if not match:
            raise Fail("guard", f"missing or malformed revision guard at argument {i}: {args}")
        out[i] = match[1]
    return out


def recorded_args(args, port, kept):
    """Return the expected review text and comparable argv. Preserve jj quoting outside real operands."""
    parts = split_args(args)
    # A user message may look exactly like another command, including quotes and line breaks.
    tokens, i = [], 0
    for _ in parts:
        m = ARG.match(args, i)
        tokens.append(m[0])
        i = m.end() + 1
    start = 1 if parts[0] == "jj" else 0
    while start < len(parts) and parts[start] in GLOBAL:
        start += 1
    if start < len(parts) and WRITE_MARKER.fullmatch(parts[start]):
        if not port or parts[:start] != ["jj", *GLOBAL]:
            raise Fail("marker", f"misplaced operation marker: {args}")
        del parts[start], tokens[start]
        command = parts[start:]
        if command and command[0] in LOCAL_WRITES:
            parts[start:] = unguard(command)
            for pos in revision_positions(command):
                tokens[start + pos] = parts[start + pos]
        elif command[:2] != ["op", "revert"]:
            raise Fail("marker", f"unexpected marked command: {args}")
    if parts[start:start + 2] == ["op", "revert"] and OPERATION.fullmatch(parts[start + 2]):
        tokens[start + 2] = parts[start + 2][:12]
    return visible_text(" ".join(tokens)), one_form(parts, port, kept)


def classify(args, port, kept=None, misled=None, expected=None):
    """(kind, --at-op or None, the command without global flags). Kinds: read, snapshot, preview, write."""
    at, ignore, detached, rest = None, False, False, list(args)
    marker = None
    while rest and rest[0].startswith("-") and rest[0] != "--version":
        flag = rest.pop(0)
        if WRITE_MARKER.fullmatch(flag):
            marker = flag
            break  # the very next argument must be the subcommand
        if flag == "--at-op":
            at = rest.pop(0)
        elif flag.startswith("--at-op="):
            at = flag[8:]
        elif flag == "--ignore-working-copy":
            ignore = True
        elif flag == "--no-integrate-operation":
            detached = True
        elif flag not in GLOBAL:
            raise Fail("command", f"unknown global flag {flag} in {args}")
    name = next((k for k in [tuple(rest[:2]), tuple(rest[:1])] if k in READS | WRITES | {("status",)}), None)
    needs_marker = port and name in WRITES and not detached
    if bool(marker) != needs_marker or marker and list(args) != [*GLOBAL, marker, *rest]:
        raise Fail("marker", f"expected --config=jje.write=<digits> immediately before a real Blood write only: {args}")
    if port and any(x.startswith("--config=jje.write") for x in rest):
        raise Fail("marker", f"unexpected write marker: {args}")
    if port and rest and rest[0] in LOCAL_WRITES:
        if expected is None or rest != expected:
            raise Fail("guard", f"expected {expected}, ran {rest}")
        rest = unguard(rest)
    rest = one_form(rest, port, kept)
    plain = [x for x in rest[:rest.index("--") if "--" in rest else None] if not x.startswith("--message=")]
    if any(x in plain for x in ("--at-op", "--ignore-working-copy", "--no-integrate-operation", "--ignore-immutable")) or name is None:
        raise Fail("command", f"unknown command {args}")
    if at not in (None, "@") and not re.fullmatch(HEX + "{12,128}", at) and not (not port and at == misled and name == ("log",)):
        raise Fail("command", f"--at-op {at}")
    if name == ("evolog",) and not (port and ignore and OPERATION.fullmatch(at or "") and
                                    len(rest) == 7 and rest[1:4] == ["--no-graph", "-n1", "-r"] and
                                    COMMIT.fullmatch(rest[4]) and rest[5] == "-T"):
        raise Fail("command", f"unexpected predecessor lookup: {args}")
    if name in READS or name == ("status",):
        if detached:
            raise Fail("command", f"a read with --no-integrate-operation: {args}")
        # jj never snapshots at a given operation, but "@" is no such thing to it
        return "read" if ignore or at not in (None, "@") or name in (("root",), ("--version",), ("config", "get")) else "snapshot", at, rest
    if ignore or detached != (at is not None) or at == "@" or detached and not OPERATION.fullmatch(at):
        raise Fail("command", f"neither a plain write nor a detached preview at a full operation ID: {args}")
    ids = [x for x in plain[1:] if not x.startswith("--") and x not in ("revert", "repo")]
    if not ids or not all((OPERATION if name[0] == "op" else COMMIT).fullmatch(x) for x in ids):
        raise Fail("command", f"not full IDs: {args}")
    return "preview" if detached else "write", at, rest


# ---- the programs under test

FAULTS = {  # name: (file, text in the original, replacement)
    "source-for-revisions": ("mutation.ts", 'action.descendants ? "--source" : "--revisions"', '"--source"'),
    "revisions-for-source": ("mutation.ts", 'action.descendants ? "--source" : "--revisions"', '"--revisions"'),
    "after-for-before": ("mutation.ts", 'return ["--insert-before", action.destination.commitId]', 'return ["--insert-after", action.destination.commitId]'),
    "between-swapped": ("mutation.ts", '["--insert-after", action.destination.commitId, "--insert-before", action.insertBefore.commitId]',
                        '["--insert-after", action.insertBefore.commitId, "--insert-before", action.destination.commitId]'),
    "short-destination": ("mutation.ts", '["--onto", action.destination.commitId]', '["--onto", action.destination.commitId.slice(0, 12)]'),
    "destination-by-change": ("mutation.ts", '["--onto", action.destination.commitId]', '["--onto", action.destination.changeId]'),
    "ignore-immutable": ("mutation.ts", '["rebase", action.desc', '["rebase", "--ignore-immutable", action.desc'),
    "undo-everything": ("mutation.ts", '["op", "revert", action.operation.id, "--what", "repo"]', '["op", "revert", action.operation.id]'),
    "restore-for-revert": ("mutation.ts", '["op", "revert", action.operation.id, "--what", "repo"]', '["op", "restore", action.operation.id, "--what", "repo"]'),
    "write-twice": ("repository.ts", "else await run(this.root, mutationArgs(prepared.action));",
                    "else { await run(this.root, mutationArgs(prepared.action)); await run(this.root, mutationArgs(prepared.action)); }"),
    "write-retried": ("repository.ts", "else await run(this.root, mutationArgs(prepared.action));",
                      "else await run(this.root, mutationArgs(prepared.action)).catch(() => run(this.root, mutationArgs(prepared.action)));"),
    "write-error-hidden": ("repository.ts", "else await run(this.root, mutationArgs(prepared.action));", "else await run(this.root, mutationArgs(prepared.action)).catch(() => {});"),
    "no-operation-check": ("repository.ts", "if (await this.operationId() !== prepared.operationId)", "if (false)"),
    "no-snapshot-in-apply": ("repository.ts", "async apply(prepared: PreparedMutation): Promise<string | null> {\n    await this.status();",
                             "async apply(prepared: PreparedMutation): Promise<string | null> {"),
    "no-snapshot-in-prepare": ("repository.ts", "= {}): Promise<PreparedMutation> {\n    await this.status();", "= {}): Promise<PreparedMutation> {"),
    "no-stale-check": ("repository.ts", "await this.assertCurrent(targets, operationId);", ""),
    "no-check-after-preview": ("repository.ts", "if (await this.operationId() !== operationId)", "if (false)"),
    "no-undo-check": ("repository.ts", "if (operationId !== action.operation.id)", "if (false)"),
    "undo-of-newest": ("repository.ts", "if (operationId !== action.operation.id) throw",
                       "if (operationId !== action.operation.id) prepared = action = { kind: \"undo\", operation: (await this.operations(1))[0]! }; if (false) throw"),
    "preview-integrated": ("projected-operation.ts", '"--no-integrate-operation", ...args], true);\n', '...args], true).then(x => x + "Nothing changed.");\n'),
    "conflicts-plus-one": ("projected-operation.ts", "return current.size;", "return current.size && current.size + 1;"),
    "conflicts-old-counted": ("projected-operation.ts", "for (const id of old) current.delete(id);", ""),
    "conflicts-zero-hidden": ("projected-operation.ts", "if (before === after) return 0;", "return 0;"),
    "prefixes-swapped": ("projected-tree.ts", "beforePrefixes: beforeIds.prefixes,\n    afterPrefixes: afterIds.prefixes,", "beforePrefixes: afterIds.prefixes,\n    afterPrefixes: beforeIds.prefixes,"),
    "trees-swapped": ("projected-tree.ts", "before: terminalText(before), after: terminalText(after)", "before: terminalText(after), after: terminalText(before)"),
    "no-following-marker": ("projected-tree.ts", 'if(${following.length ? among(following) : "false"}, "↳ ", "")', '""'),
    "only-source-marked": ("projected-tree.ts", 'rebasing.length ? among(rebasing) : "false"', 'rebasing.length ? among(rebasing.slice(0, 1)) : "false"'),
    "preview-snapshots": ("projected-operation.ts", "const announcement =", 'await Bun.write(root + "/preview.tmp", ""); await run(root, ["status"]); const announcement ='),
    "preview-edits-file": ("projected-operation.ts", "const announcement =", 'await Bun.write(root + "/a.txt", "x"); const announcement ='),
    "new-inserted": ("mutation.ts", '["new", action.parent.commitId]', '["new", "--insert-after", action.parent.commitId]'),
    "new-by-change": ("mutation.ts", '["new", action.parent.commitId]', '["new", action.parent.changeId]'),
    "edit-as-new": ("mutation.ts", '["edit", action.revision.commitId]', '["new", action.revision.commitId]'),
    "edit-ignores-immutable": ("mutation.ts", '["edit", action.revision.commitId]', '["edit", "--ignore-immutable", action.revision.commitId]'),
    "describe-trimmed": ("mutation.ts", '["describe", action.revision.commitId, "--message", action.description]', '["describe", action.revision.commitId, "--message", action.description.trimEnd()]'),
    "describe-cleaned": ("mutation.ts", '["describe", action.revision.commitId, "--message", action.description]',
                         '["describe", action.revision.commitId, "--message", action.description.replace(/[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f]/g, "")]'),
    "abandon-descendants": ("mutation.ts", '["abandon", action.revision.commitId]', '["abandon", action.revision.commitId + "::"]'),
    "abandon-moves-bookmarks": ("mutation.ts", '["abandon", action.revision.commitId]', '["abandon", "--retain-bookmarks", action.revision.commitId]'),
    "abandon-restores-descendants": ("mutation.ts", '["abandon", action.revision.commitId]', '["abandon", "--restore-descendants", action.revision.commitId]'),
    "abandon-of-the-parent": ("repository.ts", 'summary = `${action.kind === "abandon" ? "Abandon" : "Rebase"}', 'if (action.kind === "abandon") prepared = { ...action, revision: { ...action.revision, commitId: action.revision.parents[0]! } }; summary = `${action.kind === "abandon" ? "Abandon" : "Rebase"}'),
    "squash-swapped": ("mutation.ts", '"--from", action.revision.commitId, "--into", action.destination.commitId, "--message"', '"--from", action.destination.commitId, "--into", action.revision.commitId, "--message"'),
    "squash-all-files": ("mutation.ts", 'action.description, "--", ...action.files.map(literalPath)]; break;\n    case "split"', 'action.description, "--"]; break;\n    case "split"'),
    "squash-paths-as-patterns": ("mutation.ts", "return `root-file:${JSON.stringify(path)}`;", "return `root-glob:${JSON.stringify(path)}`;"),
    "squash-paths-unquoted": ("mutation.ts", "return `root-file:${JSON.stringify(path)}`;", "return `root-file:${path}`;"),
    "squash-keeps-emptied": ("mutation.ts", '["squash", "--from"', '["squash", "--keep-emptied", "--from"'),
    "squash-description-cleaned": ("mutation.ts", '"--into", action.destination.commitId, "--message", action.description,',
                                   '"--into", action.destination.commitId, "--message", action.description.replace(/[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f]/g, ""),'),
    "squash-description-trimmed": ("mutation.ts", '"--into", action.destination.commitId, "--message", action.description,', '"--into", action.destination.commitId, "--message", action.description.trimEnd(),'),
    "squash-splits-renames": ("repository.ts", 'if ((action.kind === "split" || action.kind === "squash") && action.files.length) prepared', 'if (action.kind === "split" && action.files.length) prepared'),
    "squash-summary-of-all": ("repository.ts", "await this.diff(action.revision, action.files)}", "await this.diff(action.revision)}"),
    "squash-kept-source-description": ("../../bench/blood/oracle.ts", "req.description ?? destination.description", "req.description ?? revision(req.revision).description"),
    "squash-kept-newline-lost": ("../../bench/blood/oracle.ts", "req.description ?? destination.description", 'req.description ?? destination.description.replace(/\\n$/, "")'),
    "destination-not-checked": ("repository.ts", 'if ("destination" in action) targets.push(action.destination);', ""),
    "files-without-old-path": ("repository.ts", "file.source = string(source);", "{}"),
    "diff-of-all-files": ("repository.ts", "const paths = files.map(literalPath);", "const paths: string[] = [];"),
    "revisions-cut": ("repository.ts", "return logRevisions(this.root, revset, operationId, limit, !limit);", "return logRevisions(this.root, revset, operationId, 3, !limit);"),
    "bookmarks-counts-swapped": ("repository.ts", "{ ahead: number(ahead), behind: number(behind) }", "{ ahead: number(behind), behind: number(ahead) }"),
    "bookmarks-local-unmarked": ("repository.ts", "{ ...item, localOnly: true }", "item"),
    "symbols-of-jj-itself": ("repository.ts", '.filter(alias => alias.name && !alias.name.startsWith("builtin_"))', ""),
    "status-without-snapshot": ("repository.ts", 'terminalText(await run(this.root, ["status"]))', 'terminalText(await run(this.root, ["--ignore-working-copy", "status"]))'),
    "read-snapshots": ("repository.ts", '() => run(this.root, ["--ignore-working-copy", "diff", "-r", revision.commitId, "-T", template])', '() => run(this.root, ["diff", "-r", revision.commitId, "-T", template])'),
    "recent-uncut": ("../revisions/revset-history.ts", "(await readHistoryFile(path)).repositories[root]?.slice(0, revsetHistoryLimit) ?? []", "(await readHistoryFile(path)).repositories[root] ?? []"),
    "recent-written": ("../revisions/revset-history.ts", "async load() { return", "async load() { await mkdir(dirname(path), { recursive: true }); await writeFile(path, '{}'); return"),
    "wrong-directory": ("repository.ts", "return new Repository(root.replace(", 'return new Repository(root.trimEnd().replace('),
}


DISK_FAULTS = {  # what a wrong list from the port would look like: name: change to the "files" of its "disk" answer
    "one-missing": lambda files: files[:-1],
    "deletions-missing": lambda files: [f for f in files if f["change"] != "deleted"],
    "reverted-missing": lambda files: [f for f in files if f["change"] != "reverted"],
    "restored-missing": lambda files: [f for f in files if f["change"] != "restored"],
    "deleted-as-reverted": lambda files: [{**f, "change": "reverted"} if f["change"] == "deleted" else f for f in files],
    "one-too-many": lambda files: files + [{"change": "deleted", "path": "a.txt"}],
    "raw-paths": lambda files: [{**f, "path": json.loads(f["path"]) if f["path"].startswith('"') else f["path"]} for f in files],
}
REPLY_FAULTS = {  # a wrong answer from the port: name: (request, kind of action or None, what becomes of the reply)
    "caution-said": ("prepare", None, lambda r: r | {"caution": "This moves main backwards."} if "error" not in r else r),
    "remote-urls-said": ("prepare", None, lambda r: r | {"remoteUrls": [{"name": "origin", "url": "/nonexistent"}]} if "error" not in r else r),
    "report-said": ("apply", None, lambda r: r | {"report": "Fetched."} if "error" not in r else r),
    "kept-edit-said": ("apply", None, lambda r: r | {"keptEdit": "0" * 40} if "error" not in r else r),
    "nothing-squashed-wrongly": ("apply", "squash", lambda r: {"error": NOTHING} if "error" not in r else r),
    "nothing-squashed-hidden": ("apply", "squash", lambda r: {"ok": True} if r.get("error") == NOTHING else r),
    "missing-file-misnamed": ("prepare", "squash", lambda r: {"error": re.sub("^.* is not among", "a.txt is not among", r["error"])} if "error" in r else r),
    "missing-file-wrongly": ("prepare", "squash", lambda r: {"error": "a.txt is not among the changed files of kkkkkkkk now. Choose the files again."} if "error" not in r else r),
}
PORT_FAULTS = ["restored-on-existing", *DISK_FAULTS, *REPLY_FAULTS, *SQUASH_FAULTS]


def program(side, work):
    """The command line of a side. A faulty original is a patched copy of src/ and oracle.ts."""
    if side.startswith("blood"):
        return [os.environ["BLOOD_PROBE"]]
    top = ROOT
    if ":" in side:
        name = side.split(":")[1]
        top = Path(work) / f"fault-{name}"
        if not top.exists():
            tmp = Path(f"{top}.{os.getpid()}")
            shutil.copytree(ROOT / "src", tmp / "src")
            (tmp / "bench/blood").mkdir(parents=True)
            shutil.copy(ROOT / "bench/blood/oracle.ts", tmp / "bench/blood")
            for f in ("package.json", "tsconfig.json"):
                shutil.copy(ROOT / f, tmp)
            (tmp / "node_modules").symlink_to(ROOT / "node_modules")
            file, old, new = FAULTS[name]
            p = tmp / "src/repository" / file
            text = p.read_text()
            assert text.count(old) == 1, f"fault {name}: the original has changed"
            p.write_text(text.replace(old, new))
            try:
                tmp.rename(top)
            except OSError:  # another job was first
                shutil.rmtree(tmp)
    return [shutil.which("bun"), str(top / "bench/blood/oracle.ts")]


class Side(Copy):
    def __init__(self, name, top, spec, work):
        self.port, self.helper = name.startswith("blood"), name.split(":")[0].endswith("-helper")
        super().__init__(top, spec)
        self.name = name
        self.fault = name.split(":")[1] if self.port and ":" in name else None
        helper = os.environ.get("JJ_EVOLVED_HELPER_BIN", "") if self.helper else "off"
        env = {**self.env, "PATH": f"{work}/shim:{os.environ['PATH']}", "DT_CTL": str(self.ctl), "DT_JJ": JJ, "JJ_EVOLVED_HELPER": helper,
               "DT_LOOKUP": os.environ.get("DT_LOOKUP", "") if self.port else "", "DT_LOOKUP_PY": f"{work}/shim/lookup.py",
               "DT_FAULT": self.fault if self.fault in SQUASH_FAULTS else "", "DT_FAULT_PY": f"{work}/shim/faulty.py"}
        self.stderr = open(self.ctl / "stderr", "wb")
        self.proc = subprocess.Popen(program(name, work), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr, cwd="/", env=env, start_new_session=True)
        self.buffer = b""

    def ask(self, **req):
        self.proc.stdin.write(json.dumps(req).encode() + b"\n")
        self.proc.stdin.flush()
        end = time.time() + REQUEST_TIMEOUT
        while b"\n" not in self.buffer:
            if not select.select([self.proc.stdout], [], [], max(0, end - time.time()))[0]:
                raise Fail("reply", f"{self.name} did not answer {req} in {REQUEST_TIMEOUT} s")
            data = os.read(self.proc.stdout.fileno(), 1 << 20)
            if not data:
                raise Fail("reply", f"{self.name} ended during {req}: {(self.ctl / 'stderr').read_text()[-2000:]}")
            self.buffer += data
        line, _, self.buffer = self.buffer.partition(b"\n")
        reply = json.loads(line)
        if self.fault in DISK_FAULTS and req["op"] == "disk" and reply.get("files") is not None:
            reply["files"] = DISK_FAULTS[self.fault](reply["files"])
        if req["op"] == "prepare":
            self.kind = req["kind"]
            if self.fault == "missing-guard" and self.kind in LOCAL_WRITES and "args" in reply:
                i = revision_positions(reply["args"])[-1]
                reply["args"][i] = GUARD.fullmatch(reply["args"][i])[1]
        if self.fault in REPLY_FAULTS:
            op, kind, change = REPLY_FAULTS[self.fault]
            reply = change(reply) if req["op"] == op and kind in (None, self.kind) else reply
        return reply

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
        self.proc.stdout.close()
        self.stderr.close()


# ---- the steps

OUTSIDE = ["describe source", "describe other", "new", "abandon", "bookmark", "file", "other workspace", "concurrent"]
KINDS = {"rebase": 4, "squash": 4, "abandon": 3, "describe": 2, "edit": 1.5, "new": 1, "reads": 1.5, "snapshot": .7}
PREVIEWED = ("rebase", "squash")  # by both programs
TYPED = ["", "typed", "- a list\n- of items", "-", "--ignore-immutable", "--", "-r", "tab\tand\ttab\t", "\ttab first", "esc \x1b[31mred\x1b[0m \x07 \x7f \x9b1m",
         "crlf\r\nlines\r\n", "lone\rreturn", "trailing blank lines\n\n\n\n", "spaces at the end   \n  ", " \n ", "\n", "\n\nblank first", "日本語 é e\u0301 👨‍👩‍👧 \u202e", "word " * 12000,
         "JJ: not a comment\n# nor this", "it's \"quoted\" $HOME `id` \\n %s !", "x\nargs: jj undo\n\nNothing changed.", "Operation left uncommitted because --no-integrate-operation was requested: 00"]


ODD = ["no newline at the end", "crlf\r\nbody\r\n", "crlf\r\nand none at the end", "x\r", "\r", "\r\n", "latin \udce9 \udcff\n", "cut \udce4\udcb8", "mark \ufeff inside", "separator \u2028 inside", "-dash first\n", "JJ: line\n", "blank lines\n\n\n",
       "  \n  ", "\n", "tab\t", "esc \x1b[1m\n", "title\n\nbody", "title\n\nbody\n", "Signed-off-by: A <a@example.com>"]


def squashes():
    return bool(os.environ.get("DT_SQUASHES"))


def repository(seed):
    """With --squashes, most changes get a description from the lists. A lone surrogate there is a byte that isn't UTF-8."""
    if os.environ.get("DT_GUARDS"):
        return genrepo.guard_spec(seed)
    if os.environ.get("DT_COPIES"):
        return genrepo.copy_spec(seed)
    spec = genrepo.spec(seed)
    if squashes():
        r = random.Random(f"descriptions {seed}")
        for c in spec["commits"]:
            c["desc"] = r.choice(ODD) if r.random() < .5 else r.choice(genrepo.DESCS) if r.random() < .3 else c["desc"]
    return spec


def script(seed):
    r = random.Random(f"steps {seed}")
    steps, last = [], None
    if os.environ.get("DT_GUARDS"):
        kind = genrepo.guard_plan(seed)["kind"]
        action = dict(kind=kind, seed=seed, edit=False, read_only=False, stale=False,
                      before=None, during=None, between=None, twice=r.random() < .2)
        # Inspect a guarded operation in undo review and the revert's own marker on a second undo.
        undo = dict(action, kind="undo", twice=False)
        if seed >= genrepo.DIRECTED_START:
            return [dict(action, twice=False), undo]
        return [action, undo, undo.copy()] if seed % 12 == 0 else [action, undo] if seed % 3 == 1 else [action]
    if os.environ.get("DT_COPIES"):
        return [dict(kind=genrepo.copy_spec(seed)["copies"]["kind"], seed=seed, edit=False, read_only=False,
                     stale=False, before=None, during=None, between=None, twice=False)]
    if squashes():
        for i in range(r.randint(1, 5)):
            kind = r.choices(["squash", "undo", "describe", "abandon", "edit", "rebase"], [12, 2 if i else 0, 1, 1, .7, .7] if i else [1, 0, 0, 0, 0, 0])[0]
            steps.append(dict(kind=kind, seed=r.randrange(1 << 30), edit=r.random() < .1, read_only=r.random() < .5, before=r.choice(OUTSIDE) if r.random() < .08 else None,
                              during=r.choice(OUTSIDE[:-1]) if kind in PREVIEWED and r.random() < .03 else None, between=r.choice(OUTSIDE) if r.random() < .08 else None,
                              twice=r.random() < .2, stale=i > 0 and r.random() < .08))
        return steps
    for i in range(r.randint(1, 5)):
        kind = "undo" if r.random() < (.12 if last in (None, "reads", "snapshot") else .45) else r.choices(list(KINDS), KINDS.values())[0]
        s = dict(kind=kind, seed=r.randrange(1 << 30), edit=r.random() < .12, read_only=r.random() < .5)
        if kind == "reads":
            s["stale"] = i > 0 and r.random() < .3
        elif kind != "snapshot":
            s["before"] = r.choice(OUTSIDE) if r.random() < .15 else None
            s["during"] = r.choice(OUTSIDE[:-1]) if kind in PREVIEWED and r.random() < .05 else None
            s["between"] = r.choice(OUTSIDE) if r.random() < .18 else None
            s["twice"] = r.random() < .3
            s["stale"] = i > 0 and r.random() < .15  # choose from the previous snapshot
        steps.append(s)
        last = kind
    return steps


def choose(seed, role, commits):
    """A choice that stays the same when other commits are taken away, so shrinking doesn't change the case."""
    return min(commits, key=lambda c: hashlib.sha1(f"{seed} {role} {c['change']} {c['desc']}".encode()).digest(), default=None)


def reach(graph, roots):
    """The roots and all their descendants. The graph lists children before parents."""
    out = set(roots)
    for c in reversed(graph.values()):
        if out & set(c["parents"]):
            out.add(c["id"])
    return out


def pick_rebase(seed, graph):
    """Source, destination, target, second boundary, descendants, and the kind of choice made. About 60% should succeed."""
    r = random.Random(seed)
    target, descendants = r.choice(["onto", "before", "after", "between"]), r.random() < .55
    everything = list(graph.values())
    free = [c for c in everything if not c["immutable"] and not c["divergent"]]
    source = choose(seed, "source", free)
    kind = r.choices(["valid", "same", "descendant", "impossible order", "root source", "immutable source", "fixed boundary", "divergent", "own parent", "any"],
                     [66, 3, 4, 3, 2, 4, 3, 4, 4, 7])[0]
    if kind == "root source":
        source = next(c for c in everything if c["root"])
    elif kind == "immutable source":
        source = choose(seed, "source", [c for c in everything if c["immutable"]])
    elif kind == "divergent":
        source = choose(seed, "source", [c for c in everything if c["divergent"]]) or source
    elif kind == "any":
        source = choose(seed, "source", everything)
    source = source or everything[-1]
    below = reach(graph, [source["id"]])
    away = [c for c in everything if c["id"] not in (below if descendants else {source["id"]}) and not c["divergent"]]
    movable = [c for c in away if not c["immutable"]]
    second = None
    if kind == "same":
        dest = source
    elif kind == "descendant":
        dest, descendants = choose(seed, "dest", [graph[i] for i in below - {source["id"]}]) or source, True
    elif kind == "own parent":
        dest = graph[source["parents"][0]] if source["parents"] else source
    elif kind == "fixed boundary":
        dest, target = choose(seed, "dest", [c for c in everything if c["immutable"]]), "before"
    elif kind == "any":
        dest = choose(seed, "dest", [c for c in everything if not (source["divergent"] and c["divergent"])])
    else:
        dest = choose(seed, "dest", movable if target == "before" else away)
    dest = dest or everything[-1]
    if target == "between":
        lower = reach(graph, [dest["id"]])
        if kind == "impossible order":  # insert before one of the lower boundary's ancestors
            second = choose(seed, "second", [c for c in everything if dest["id"] in reach(graph, [c["id"]]) and not c["divergent"]])
        elif kind == "any":
            second = choose(seed, "second", [c for c in everything if not (source["divergent"] or dest["divergent"]) or not c["divergent"]])
        else:
            inside = [c for c in movable if c["id"] in lower and c["id"] != dest["id"]]
            loose = [c for c in movable if dest["id"] not in reach(graph, [c["id"]])]
            second = choose(seed, "second", inside if inside and r.random() < .8 else loose)
        second = second or dest
    return source, dest, target, second, descendants, kind


def pick_change(seed, kind, graph):
    """What new, edit, describe, abandon and squash work on: (source, destination or None, kind of source, kind of destination)."""
    r = random.Random(seed)
    everything = list(graph.values())
    children = collections.Counter(p for c in everything for p in c["parents"])
    free = [c for c in everything if not c["immutable"] and not c["divergent"]]
    here = next((c for c in everything if c["wc"]), None)
    above = set()
    for c in reversed(everything):  # parents first
        if here and here["id"] in reach(graph, [c["id"]]) and c is not here:
            above.add(c["id"])
    groups = {"valid": free, "working copy": [here] if here else [], "above the working copy": [c for c in free if c["id"] in above], "merge": [c for c in free if len(c["parents"]) > 1],
              "bookmarked": [c for c in free if c["bookmarks"]], "several children": [c for c in free if children[c["id"]] > 1], "conflicted": [c for c in free if c["conflict"]],
              "in the other workspace": [c for c in everything if c["spaces"] and not c["wc"]], "immutable": [c for c in everything if c["immutable"] and not c["root"]],
              "root": [c for c in everything if c["root"]], "divergent": [c for c in everything if c["divergent"]]}
    group = r.choices(list(groups), [30, 16, 14, 8, 8, 8, 5, 6, 3, 2, 3])[0]
    if not groups[group]:
        group = "valid" if free else "root"
    source = choose(seed, "source", groups[group])
    if kind != "squash":
        return source, None, group, None
    below = reach(graph, [source["id"]]) - {source["id"]}
    line = below | {source["id"], *source["parents"]}
    open_to = [c for c in everything if not c["immutable"] and not c["divergent"] and c is not source]
    ends = {"parent": [c for c in open_to if c["id"] in source["parents"]], "child": [c for c in open_to if source["id"] in c["parents"]],
            "descendant": [c for c in open_to if c["id"] in below], "unrelated": [c for c in open_to if c["id"] not in line], "working copy": [c for c in open_to if c["wc"]],
            "itself": [source], "immutable": [c for c in everything if c["immutable"]], "any": everything}
    end = r.choices(list(ends), [28, 16, 6, 28, 8, 2, 4, 3])[0]
    if not ends[end]:
        end = next((k for k in ("parent", "child", "unrelated") if ends[k]), "any")
    return source, choose(seed, "dest", ends[end]), group, end


def documented(kind, *a):
    """The jj command for an action, from jj's documentation rather than from either program."""
    if kind == "undo":
        return ["op", "revert", a[0], "--what", "repo"]
    if kind == "describe":
        return ["describe", a[0], "--message=" + a[1]]
    if kind == "squash":
        return ["squash", "--from", a[0], "--into", a[1], "--use-destination-message" if a[2] is None else "--message=" + a[2], "--", *map(literal, a[3])]
    if kind in ("new", "edit", "abandon"):
        return [kind, a[0]]
    source, dest, target, second, descendants = a
    where = {"onto": ["--onto", dest], "before": ["--insert-before", dest], "after": ["--insert-after", dest], "between": ["--insert-after", dest, "--insert-before", second]}
    return ["rebase", "--source" if descendants else "--revisions", source, *where[target]]


ROW = re.compile(r"^[^@○◆×\w]*[@○◆×][ │├╮╯╰╭─┤┬┴┼]*(?:([●↳]) )?([k-z]{8,})(?=\s|$)(.*)$")


def tree_rows(text):
    """[(short change ID, marker, conflict)] of the graph's commit rows."""
    return [(m[2], m[1] or "", m[3].endswith(" ! conflict")) for m in map(ROW.match, text.split("\n")) if m]


def js_trim(s):
    return s.strip("\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")


def visible_text(s):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", s)


def plain_title(desc):
    """How the original names a revision: its whole description."""
    return visible_text(js_trim(desc) or "(no description)")


def port_title(desc):
    """How the port does: the first line, and how many more there are."""
    first, *more = js_trim(visible_text(desc)).split("\n")
    return (js_trim(first) or "(no description)") + (f" (+{len(more)} more line{'s' * (len(more) != 1)})" if more else "")


def marked(text):
    return "\n".join("> " + line if line else ">" for line in text.split("\n"))


def port_body(desc):
    """A description under review in the port, every line marked."""
    text = js_trim("." + desc)[1:]
    return visible_text(marked(text)) if js_trim(desc) else "(no description)"


ODD_NAMES = [p for p in genrepo.TEXT if re.search(r"[\x00-\x1f\x7f-\x9f]", p)]
ODD_HEADER = re.compile(r"(?m)^(diff --git |--- |\+\+\+ |(?:rename|copy) (?:from|to) |Binary files )([^\n]*(?:" + "|".join(map(re.escape, ODD_NAMES)) + r")[^\n]*)$")


def quoted_names(diff):
    """A Git diff as jj prints it, with the generated odd names quoted where they stand in a file's header."""
    name = re.compile(r"(?:(?<= )|\A)(?:[ab]/)?(?:moved/\d+-)?(?:" + "|".join(map(re.escape, ODD_NAMES)) + r")(?= |\Z)")
    return ODD_HEADER.sub(lambda m: m[1] + name.sub(lambda n: shown_path(n[0]), m[2]), diff)


def first_difference(a, b, path=""):
    if type(a) is not type(b):
        return f"{path}: {short(a)} != {short(b)}"
    if isinstance(a, dict):
        for k in [*a, *(k for k in b if k not in a)]:
            if k not in a or k not in b:
                return f"{path}/{k}: only on {'the second' if k in b else 'the first'}: {short(b.get(k, a.get(k)))}"
            if a[k] != b[k]:
                return first_difference(a[k], b[k], f"{path}/{k}")
    if isinstance(a, list):
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                return first_difference(x, y, f"{path}[{i}]")
        return f"{path}: {len(a)} items != {len(b)}"
    if isinstance(a, str) and len(a) + len(b) > 200:
        i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        return f"{path} at character {i}: …{a[max(0, i - 40):i + 80]!r} != …{b[max(0, i - 40):i + 80]!r}"
    return f"{path}: {short(a)} != {short(b)}"


def short(x):
    x = repr(x)
    return x if len(x) < 300 else x[:300] + "…"


class Case:
    def __init__(self, seed, a, b, work, spec=None, steps=None, verbose=False):
        self.seed, self.work, self.verbose = seed, Path(work), verbose
        self.spec, self.steps = spec or repository(seed), script(seed) if steps is None else steps
        self.blank = None  # change whose kept description is only a CR
        self.message = None  # (change ID, the bytes its description should have after the write)
        self.misled, self.names, self.top = None, (a, b), self.work / f"case-{seed}-{os.getpid()}"  # an ended campaign may still hold the same seed
        self.stats, self.failures, self.did, self.action = collections.Counter(), [], [], 1000
        self.observations = []  # Count warnings, disk-list and message failures without stopping later matching steps.

    def run(self, keep=False):
        started = time.time()
        shutil.rmtree(self.top, ignore_errors=True)
        self.top.mkdir(parents=True)
        self.sides = []
        try:
            for f in genrepo.build(self.spec, self.top / "base", self.work, JJ):
                self.stats["has " + f] += 1
            for name in "abt":
                genrepo.copy(self.top / "base", self.top / name)
            # with the source gone, jj sees a moved repository and leaves its config where it is
            (self.top / "base").rename(self.top / "built")
            self.t = Copy(self.top / "t", self.spec)
            for name, side in zip("ab", self.names):
                self.sides.append(Side(side, self.top / name, self.spec, self.work))
            self.all = [*self.sides, self.t]
            self.states = [x.state() for x in self.all]
            self.walk()
        except Fail as e:
            self.failures.append((e.check, e.why))
        finally:
            for s in self.sides:
                s.close()
            if not keep:
                shutil.rmtree(self.top, ignore_errors=True)
        return dict(seed=self.seed, failures=self.failures + self.observations, stats=dict(self.stats), steps=self.did, seconds=round(time.time() - started, 2))

    def note(self, text):
        self.did.append(text)
        if self.verbose:
            print("  " + text, flush=True)

    def tick(self):
        self.action += 1
        for x in self.all:
            x.clock(self.action)

    def fail(self, check, why):
        if check == "warning" or check not in IGNORED:
            failures = self.observations if check in ("listed", "message", "warning") else self.failures
            failures.append((check, f"{self.did[-1] if self.did else 'start'}: {why}"))

    def summary_labels(self, req, text, port):
        """Turn the original's summary into the port's: the port shows a revision by the first line of its description, marks every line
        of a description under review, and quotes odd file names. Only at the places where those stand; the rest must be equal."""
        kind = req.get("kind")
        if port or kind not in LOCAL_WRITES:
            return text if port else quoted_names(text)

        self.t.graph(self.t.chain()[0])
        seen = {oid: row for graph in self.t.graphs.values() for oid, row in graph.items()}  # also those of an outside change

        def label(oid, blood):
            row = seen[oid]
            change = row["change"][:max(8, len(row["prefix"]))]
            return f"{change} / {oid[:12]} " + (port_title if blood else plain_title)(row["desc"])

        if kind in ("abandon", "rebase"):
            for oid, row in seen.items():
                was, now = plain_title(row["desc"]), port_title(row["desc"])
                if was != now:
                    start = r"(?m)^((?:Abandon |Rebase |Onto |Target: insert (?:before|after) |After  |Before |[●↳] )?[k-z]{8,} / " + oid[:12] + " )"
                    text = re.sub(start + re.escape(was) + r"(?=\n|\Z)", lambda m: m[1] + now, text)
            return text

        def header(blood):
            start = {"new": "Create an empty child of ", "edit": "Make this change the working copy:\n",
                     "describe": "Describe ", "squash": "Squash from "}[kind]
            start += label(req["revision"], blood)
            if kind == "describe":
                start += "\n\n" + (port_body if blood else visible_text)(req["description"])
            if kind == "squash":
                names = ", ".join(map(shown_path if blood else visible_text, req["files"])) or "all"
                message = req.get("description")
                if message is None:
                    message = seen[req["destination"]]["desc"]
                start += "\nInto " + label(req["destination"], blood) + "\nFiles: " + names + "\n"
                start += "The source is abandoned if emptied.\nDestination description:\n" + (port_body if blood else visible_text)(message)
            return start

        was = header(False)
        return header(True) + quoted_names(text[len(was):]) if text.startswith(was) else text

    def port_status(self, text):
        """What jj status prints, as the port shows it: files with a control character in their names have a list of their own."""
        odd = lambda p: re.search(r"[\x00-\x1f\x7f-\x9f]", p)
        now = ["--ignore-working-copy", "--at-op", self.t.chain()[0]]
        files = [f for f in rows(self.t.jj(*now, "diff", "-r", "@", "-T", "'[' ++ json(status) ++ ',' ++ json(source.path()) ++ ',' ++ json(path) ++ ']\n'")[1]) if odd(f[1]) or odd(f[2])]
        conflicts = [p for p in json.loads(self.t.jj(*now, "log", "--no-graph", "-r", "@", "-T", "json(self.conflicted_files().map(|f| f.path()))")[1]) if odd(p)]
        if not files and not conflicts:
            return text
        listed = [f"{dict(added='A', removed='D', renamed='R', copied='C').get(k, 'M')} " + (f"{shown_path(old)} => " if old != p else "") + shown_path(p) for k, old, p in files]
        listed += [shown_path(p) + "    conflict" for p in conflicts]
        names = "|".join(re.escape(p) for p in {*(n for f in files for n in f[1:] if odd(n)), *conflicts})
        text = re.sub(rf"(?m)^(?:[AMDRC] [^\n]*(?:{names})[^\n]*|(?:{names}) +\d+-sided conflict[^\n]*)\n", "", text)
        text = re.sub(r"(?m)^Working copy changes:\n(?![AMDRC] )", "", text)
        self.stats["statuses with odd names"] += 1
        return text.rstrip() + "\n\nFiles with line breaks or other control characters in their names:\n" + "\n".join(listed) + "\n"

    def check_display(self, side, req, reply, original):
        """Check raw visible fields before reply comparison. Metadata can differ; user text cannot."""
        for field in ("summary", "error"):
            text = reply.get(field, "")
            if not text:
                continue
            other = original.get(field, "")
            if field == "summary" and req.get("kind") in ("describe", "squash"):
                message = req.get("description") or ""
                if genrepo.GUARD_LITERAL in message and port_body(message) not in text:
                    self.fail("review", f"{side.name}: changed literal description {message!r}")
                if genrepo.GUARD_LITERAL in req.get("files", []) and "\nFiles: " + genrepo.GUARD_LITERAL + "\n" not in text:
                    self.fail("review", f"{side.name}: changed literal path")
            if req.get("kind") == "undo" and field == "summary":
                op = reply.get("operationId")
                if op in side.spelled:
                    shown, _ = side.spelled[op]
                    _, sep, body = text.partition("\nargs: ")
                    if not sep or not (body == shown or body.startswith(shown + "\n")):
                        self.fail("review", f"{side.name}: undo expected args {shown!r}, got {body[:600]!r}")
                    else:
                        self.stats["undo commands checked"] += 1
            # Compare literal occurrences with the unguarded side. A guard/marker in a message,
            # path or diff must survive, even when its ID is an actual operand.
            if other:
                for pattern in (DISPLAY_GUARD, DISPLAY_MARKER):
                    found = [m[0] for m in pattern.finditer(text)]
                    wanted = [m[0] for m in pattern.finditer(other)]
                    if found != wanted:
                        self.fail("review", f"{side.name} {field}: expected literals {wanted!r}, got {found!r}")
            elif DISPLAY_GUARD.search(text) or DISPLAY_MARKER.search(text):
                self.fail("review", f"{side.name} {field}: unverified write syntax in {text!r}")
            self.stats["checked " + field] += 1

    # One request to both sides, then every comparison that holds whatever was asked.
    def both(self, truth, quiet, refusal=None, own=None, skip=(), mend=None, **req):
        """truth() does the same on the third copy and returns the expected error, a test for it, or None.
        quiet: only a snapshot operation may be added; None if an outside change comes in between.
        own(side) gives the error expected of that side alone, or None. Sides in skip aren't asked. mend(side) then does by jj what these two didn't do."""
        self.tick()
        self.misled = None  # the operation the original takes from a description that imitates jj's announcement
        for x in self.sides:
            x.take_log()
        previous = {s: set(s.recorded) for s in self.sides if s.port and req["op"] == "apply" and s not in skip}
        indexes = [s.index() for s in self.sides]
        variants = {}
        if req["op"] == "apply":
            for s in self.sides:
                if self.squash_command and s not in skip and s.kept and s.kept[2] and not s.kept[2].endswith("\n"):
                    folder = self.top / ("message-" + s.top.name)
                    genrepo.copy(s.top, folder)
                    shutil.rmtree(folder / "ctl")
                    variant = Copy(folder, self.spec)
                    variant.clock(self.action)
                    variant.port, variant.kept, variant.ops = False, s.kept, dict(s.ops)
                    variants[s] = variant
        replies = [{} if s in skip else s.ask(**{k: v[i] if isinstance(v, tuple) else v for k, v in req.items()}) for i, s in enumerate(self.sides)]
        if self.spec.get("guard", {}).get("three_parent") and req["op"] in ("prepare", "apply"):
            refused = [s.name for s, r in zip(self.sides, replies) if "error" in r]
            if refused:
                stage = req["op"]
                who = "both" if len(refused) == 2 else refused[0]
                reasons = {s.name: r["error"] for s, r in zip(self.sides, replies) if "error" in r}
                self.stats[f"three-parent refusal: {who} at {stage}"] += 1
                self.fail("refusal", f"{who} refused at {stage}: {reasons!r}")
        for s, x in zip(self.sides, replies):  # the port drops control characters from a description when it reads it, the original when it draws it
            for c in x.get("revisions", []):
                c["description"] = visible_text(c["description"])
            if s.port:
                original = next((r for other, r in zip(self.sides, replies) if not other.port), {})
                self.check_display(s, req, x, original)
                if req["op"] == "apply":
                    report = x.pop("report", "")
                    if report:
                        self.stats["unexpected local warnings"] += 1
                        self.fail("warning", f"{s.name}: {report!r}")
                    elif x.get("ok"):
                        self.stats["verified quiet results"] += 1
                for k in ("caution", "remoteUrls", "report", "keptEdit"):
                    if k in x:
                        if x[k] in (None, "", []):
                            del x[k]
                        else:
                            self.fail("reply", f"{s.name}: unexpected {k} in {req['op']}: {short(x[k])}")
            if "args" in x:
                if s.port and req.get("kind") in LOCAL_WRITES:
                    if x["args"] != s.expected:
                        raise Fail("guard", f"{s.name} prepared {x['args']}, expected {s.expected}")
                    x["args"] = unguard(x["args"])
                    self.stats["guarded operands prepared"] += len(revision_positions(x["args"]))
                x["args"] = one_form(x["args"], s.port, s.kept)
        self.replies = replies
        expected = truth()
        for s, x in zip(self.sides, replies):
            if "summary" in x:
                x["summary"] = self.summary_labels(req, x["summary"], s.port)
            elif "text" in x and not s.port:
                x["text"] = self.port_status(x["text"]) if req["op"] == "status" else quoted_names(x["text"])
        apart = {i: due for i, s in enumerate(self.sides) if own and s not in skip and (due := own(s))}
        for s, variant in variants.items():
            if "ok" in replies[self.sides.index(s)] and expected is None:
                self.check_original_message(s, variant)
            shutil.rmtree(variant.top)
        old, self.states = self.states, [x.state() for x in self.all]
        for i, s in enumerate(self.sides):
            if mend and (i in apart or s in skip):
                self.unchanged(s, old[i], self.states[i])
                mend(s)
                self.states[i] = s.state()
        # The port may refuse to prepare what jj then couldn't do either; the original only finds out when it applies it.
        early = {i for i, (s, r) in enumerate(zip(self.sides, replies)) if refusal and s.port and "error" in r and expected is None
                 and refusal() and refusal() in visible_text(r["error"])}
        for i in early:
            self.stats[f"refused at once by the port: {self.kind_of(refusal())}"] += 1
        a, b = (s.normal.value(r) for s, r in zip(self.sides, replies))
        if self.sides[0].port != self.sides[1].port and self.misled and "trees" in a and "trees" in b:
            a, b = a | {"trees": None}, b | {"trees": None}
        if self.blank and self.sides[0].port != self.sides[1].port and a.get("trees") and b.get("trees"):
            ts, port = (b, a) if self.sides[0].port else (a, b)
            # CR alone becomes CRLF for the original, so jj gives that row a placeholder.
            left, right = (x["trees"]["after"].split("\n") for x in (ts, port))
            if len(left) == len(right):
                for j in range(1, len(left)):
                    if self.blank in left[j - 1] and left[j].endswith("  (no description)") and left[j][:-len("  (no description)")] == right[j]:
                        left[j] = right[j]
                        break
                ts["trees"]["after"] = "\n".join(left)
        if req["op"] == "bookmarks" and self.sides[0].helper != self.sides[1].helper:  # see true_bookmarks()
            for c in [c for r in (a, b) for c in r.get("bookmarks", [])]:
                c["ahead"], c["behind"] = min(10, c["ahead"]), min(10, c["behind"])
        if a != b and not early and not skip and apart.get(0) == apart.get(1):
            self.fail("reply", f"{self.names[0]} and {self.names[1]} answer {req['op']} differently: {first_difference(a, b)}")
        for i, s in enumerate(self.sides):
            self.compare_states(self.states[i], self.states[2], f"{s.name} and jj")
            if self.states[i]["heads"] != 1 and "error" not in replies[i]:
                self.fail("repo", f"{s.name}: {self.states[i]['heads']} operation heads")
            if (quiet or quiet is False and "error" in replies[i]) and not (mend and i in apart):
                self.unchanged(s, old[i], self.states[i])
                if s.index() != indexes[i] and len(old[i]["chain"]) == len(self.states[i]["chain"]):
                    self.fail("preview", f"{s.name} changed Git's index")
            error = replies[i].get("error")
            if i in early or s in skip:
                continue
            due = apart.get(i, expected)
            if (error is None) != (due is None):
                self.fail("truth", f"{s.name}: {'error ' + short(error) if error is not None else 'success'}, but expected {short(due) if due else 'success'}")
            elif due and not (due(error) if callable(due) else s.normal.text(error) == due):
                self.fail("truth", f"{s.name}: error {short(error)}, expected {short(due)}")
        logs = [self.commands(s, previous.get(s)) for s in self.sides]
        return replies, logs, expected

    def check_original_message(self, s, variant):
        """Check the original with its own spelling. The added newline changes every descendant's commit ID.
        Once its state has been checked, resume on the history made by plain jj with --use-destination-message.
        Only the generated repositories move; the command log, probe, state and control directory stay put."""
        command = list(self.squash_command)
        index = command.index("--use-destination-message")
        command[index:index + 1] = ["--message", s.kept[2]]
        variant.jj("status")
        code, _, err = variant.jj(*command)
        if code:
            self.fail("truth", f"{s.name} succeeded, jj refused the original's message: {short(err)}")
        self.compare_states(s.state(), variant.state(), f"{s.name} and jj with --message")
        if self.t.chain()[0] == self.prepared:
            return  # No rewrite. Preserve the original's operation ID for a second apply.
        if self.message:
            now = next((c["id"] for c in s.graph(s.chain()[0]).values() if c["change"] == self.message[0]), None)
            stored = now and genrepo.Objects(s.git).get(now).split(b"\n\n", 1)[1]
            if stored != (s.kept[2] + "\n").encode():
                self.fail("message", f"{s.name}: expected exactly one newline added to {short(s.kept[2])}, got {short(stored)}")
            self.stats["original added a final newline"] += 1
        for path in (s.repo, s.top / "ws2"):
            if path.exists():
                shutil.rmtree(path)
                shutil.copytree(self.t.top / path.name, path, symlinks=True)
        genrepo.relink(self.t.top, s.top)
        s.ops.update(self.t.ops)
        s.spelled.update(self.t.spelled)

    def compare_states(self, x, y, who):
        if x != y:
            check = "disk" if x["chain"] == y["chain"] and x["heads"] == y["heads"] else "repo"
            if len(x["chain"]) != len(y["chain"]):
                return self.fail(check, f"{who}: {len(x['chain'])} operations != {len(y['chain'])}; newest {short(x['chain'][0]['description'])} != {short(y['chain'][0]['description'])}")
            self.fail(check, f"{who}: {first_difference(x, y)}")

    def unchanged(self, s, old, new):
        """Nothing but a snapshot may have been added, and nothing on disk may have moved."""
        extra = new["chain"][:len(new["chain"]) - len(old["chain"])]
        ours = [o for o in extra if not o["description"].startswith(OWN_ACCORD)]
        if new["chain"][len(extra):] != old["chain"] and old["heads"] == 1 or len(ours) > 1 or any(not o["snapshot"] for o in ours):
            self.fail("preview", f"{s.name} changed the history: {[o['description'] for o in extra]}")
        if {k: v["files"] for k, v in old["spaces"].items()} != {k: v["files"] for k, v in new["spaces"].items()}:
            self.fail("preview", f"{s.name} changed files on disk: {first_difference(old['spaces'], new['spaces'])}")
        for name, was in old["spaces"].items():  # a snapshot that finds nothing still marks the working copy as being at the latest operation
            if new["spaces"][name]["at"] == new["chain"][0]["id"]:
                was["at"] = new["chain"][0]["id"]
        if not extra and new != old:
            self.fail("preview", f"{s.name} changed something without an operation: {first_difference(old, new)}")

    def commands(self, s, previous=None):
        """This action's commands by kind: {kind: [(--at-op, command, position)]}."""
        out = collections.defaultdict(list)
        writes = []
        for i, (cwd, ask, prompt, args) in enumerate(s.take_log()):
            # Corrupt the captured evidence only. Never run an unguarded command to plant a fault.
            if (s.fault == "missing-write-guard" and any(WRITE_MARKER.fullmatch(a) for a in args)
                    or s.fault == "missing-preview-guard" and "--no-integrate-operation" in args):
                for j, arg in enumerate(args):
                    if match := GUARD.fullmatch(arg):
                        args[j] = match[1]
                        break
            try:
                kind, at, rest = classify(args, s.port, s.kept, self.misled, s.expected)
            except Fail as e:
                self.fail(e.check, f"{s.name}: {e.why}")
                continue
            if rest != ["--version"] and cwd != str(s.cwd) or (ask, prompt) != ("0", "0"):
                self.fail("command", f"{s.name}: {args} in {cwd} with JJ_INTERACTIVE={ask} GIT_TERMINAL_PROMPT={prompt}")
            if self.misled and not s.port and at == self.misled and kind == "read" and rest[0] == "log":
                self.stats["reads of the original at an operation named by a description"] += 1
                continue
            if s.port and kind in ("write", "preview") and rest[0] in LOCAL_WRITES:
                self.stats[f"guarded operands in {kind}"] += len(revision_positions(rest))
            if s.port and kind == "write":
                writes.append(args)
                self.stats["marked writes"] += 1
            out[kind].append((at, rest, i))
            self.stats[f"jj processes of {'ab'[self.sides.index(s)]}"] += 1  # far fewer when a helper does the reading
        if previous is not None and writes:
            s.check_recorded(previous, writes)
        return out

    # ---- actions

    def snapshot(self, read_only):
        t = self.t

        def truth():
            if read_only:
                return SEVERAL if len(t.heads()) > 1 else None
            code, _, err = t.jj("status")
            return t.normal.text(visible_text(err.strip())) if code else None
        replies, logs, _ = self.both(truth, True, op="snapshot", revset="all()", limit=1000, readOnly=read_only)
        for s, r, log in zip(self.sides, replies, logs):
            if log["write"] or log["preview"] or read_only and log["snapshot"]:
                self.fail("command", f"{s.name}: a snapshot ran {dict(log)}")
            if "error" not in r:
                if r["operationId"] != s.chain()[0]:
                    self.fail("truth", f"{s.name}: operation {r['operationId'][:12]} is not the latest")
        if "error" in replies[0]:  # the programs still hold the previous one
            return self.refused("snapshot", replies[0])
        self.latest = t.graph(t.chain()[0])
        for s, r in zip(self.sides, replies):
            told = {c["commitId"]: (c["changeId"], c["changePrefix"], c["description"], c["bookmarks"], c["parents"], c["workingCopy"], c["conflict"]) for c in r.get("revisions", [])}
            true = {c["id"]: tuple(visible_text(c[k]) if k == "desc" else c[k] for k in "change prefix desc bookmarks parents wc conflict".split()) for c in self.latest.values()}
            if told != true:
                self.fail("truth", f"{s.name}: snapshot: {first_difference(told, true)}")

    def outside(self, what, seed, source=None, how=None):
        """A change by somebody else, the same on all three copies. how(copy, cwd, args) runs it; by default at once."""
        self.tick()
        graph = self.t.graph(self.t.chain()[0])
        free = [c for c in graph.values() if not c["immutable"]]
        other = choose(seed, "outside", free) or next(iter(graph.values()))
        one = source if source and source["id"] in graph else other  # an old snapshot's source may be gone
        if what == "other workspace":
            if how or not self.t.other.exists():
                return self.outside("new", seed, source, how)
            mine = next((c["id"] for c in graph.values() if c["wc"]), None)
            codes = []
            for x in self.all:
                genrepo.touch(x.other, "line", seed)
                codes.append(x.jj(*(["status"] if seed % 2 or not mine else ["describe", "-m", "changed from the other workspace", mine]), cwd=x.other)[0])
            self.stats["changed in the other workspace"] += 1
        codes = [] if what != "other workspace" else codes
        if what == "file":
            for x in self.all:
                if how:
                    how(x, None)
                else:
                    genrepo.touch(x.cwd, "line" if seed % 3 else "add", seed)
            if not how:
                self.states = [x.state() for x in self.all]
            return
        args = what != "other workspace" and {"describe source": ["describe", "-m", "changed outside", one["id"]], "describe other": ["describe", "-m", "changed\noutside", other["id"]],
                "new": ["new", other["id"]], "abandon": ["abandon", other["id"]], "bookmark": ["bookmark", "set", "-B", "-r", other["id"], "outside"],
                "concurrent": ["describe", "-m", "changed at the same time", other["id"]]}[what]
        for x in self.all if args else []:
            before = x.operation(x.chain()[0])["raw_parents"]
            at = ["--at-op", before[0]] if what == "concurrent" and before and set(before[0]) != {"0"} else []
            codes.append(how(x, args) if how else x.jj(*at, *args)[0])
        if len(set(codes)) > 1:
            self.fail("repo", f"the same outside command ended with {codes}")
        if not how:
            self.states = [x.state() for x in self.all]
            for s, state in zip(self.sides, self.states):
                self.compare_states(state, self.states[2], f"{s.name} and jj after an outside change")

    def dirty(self, seed):
        kind = ["line", "add", "delete", "mode"][seed % 4]
        self.note(f"edit files: {kind}")
        for x in self.all:
            genrepo.touch(x.cwd, kind, seed // 4)
        self.states = [x.state() for x in self.all]

    def walk(self):
        self.note("open and snapshot")
        for s in self.sides:
            r = s.ask(op="open", path=str(s.cwd))
            if r != {"root": str(s.cwd)}:
                raise Fail("reply", f"{s.name}: open: {r}")
        self.commands(self.sides[0]), self.commands(self.sides[1])
        self.snapshot(False)
        self.held = self.latest
        lookup = os.environ.get("DT_LOOKUP")
        if lookup:
            for side in self.sides:
                (side.ctl / "before").write_text(side.chain()[0])
            if lookup != "duplicate-diff":
                self.bad_lookup(lookup)
                return
        directed = "source" in self.spec.get("guard", {})
        for step in self.steps:
            if self.failures:
                return
            self.stats["steps"] += 1
            if step["edit"]:
                self.dirty(step["seed"])
            if step["kind"] == "snapshot":
                self.note(f"snapshot{' read-only' if step['read_only'] else ''}")
                self.snapshot(step["read_only"])
                self.held = self.latest
                self.stats["snapshot"] += 1
            else:
                if not step.get("stale") and step["kind"] != "undo":
                    self.note("snapshot")
                    self.snapshot(step["read_only"])
                    self.held = self.latest
                if directed:
                    before = self.t.chain()[0]
                {"rebase": self.rebase, "undo": self.undo, "reads": self.reads}.get(step["kind"], self.change)(step)
                if directed and not self.failures:
                    after = self.t.chain()[0]
                    kind = step["kind"]
                    if before == after or not self.stats["marked writes"]:
                        raise Fail("truth", f"directed {kind} made no operation")
                    if kind == "undo":
                        if self.stats["marked writes"] != 2 or not self.stats["undo commands checked"]:
                            raise Fail("truth", "did not review and undo the directed write")
                        self.stats["directed undos"] += 1
                    elif self.spec["guard"]["role"] == "discard empty @":
                        old = next(c["id"] for c in self.t.graph(before).values() if c["wc"])
                        if old in self.t.graph(after):
                            raise Fail("truth", f"{kind} did not discard empty @ {old}")
        if lookup:
            self.injected(lookup)
        if not self.failures:
            self.note("final reading")
            self.finish()

    def injected(self, lookup):
        for side in self.sides:
            if side.port and not (side.ctl / "injected").exists():
                self.fail("command", f"{side.name}: never reached {lookup}")

    def bad_lookup(self, lookup):
        """A failure to read either end of a copy must stop the review before any write."""
        kind = self.steps[0]["kind"]
        ids = {c["change"]: c["id"] for c in self.latest.values()}
        args = {} if kind == "undo" else dict(revision=ids[genrepo.change_id(1)])
        if kind == "squash":
            args.update(destination=ids[genrepo.change_id(3)], files=[], description=None)
        if kind != "undo":
            command = documented(kind, args["revision"], args.get("destination"), None, [])
            for side in self.sides:
                side.expected = guarded(command) if side.port else None
        self.note(f"{kind}, {lookup}")
        message = "injected file lookup failure" if lookup.endswith("-fail") else "Unexpected jj file list."
        replies, logs, _ = self.both(lambda: None, True, own=lambda s: message if s.port else None, op="prepare", kind=kind, **args)
        self.injected(lookup)
        for side, reply, log in zip(self.sides, replies, logs):
            if log["write"] or side.port and ("operationId" in reply or len(log["preview"]) != 1):
                self.fail("command", f"{side.name}: expected a refused review, got {short(reply)} and {short(log)}")
        if not self.failures:
            self.finish()

    def guard_targets(self):
        """Prove the fixture's visibility on the third copy before asking either app to prepare."""
        plan = self.spec["guard"]
        role, ids, kind = plan["role"], plan["ids"], plan["kind"]
        graph = self.held
        t = self.t
        op = t.chain()[0]

        def resolve(expr, empty=False):
            code, out, err = t.jj("--ignore-working-copy", "--at-op", op, "log", "--no-graph", "-r", expr, "-T", "commit_id ++ '\n'")
            if empty:
                if not code or out:
                    raise Fail("truth", f"hidden revision resolved: {expr} -> {out}")
                return
            if code:
                raise Fail("truth", f"{expr}: {err}")
            return set(out.split())

        root = next(c["id"] for c in graph.values() if c["root"])
        wc = next(c["id"] for c in graph.values() if c["wc"])
        other, = resolve("ws2@")
        if role in ("head ancestor", "workspace ancestor"):
            ancestor, head = (ids[5], ids[6]) if role == "head ancestor" else (ids[7], other)
            if resolve(f"visible_heads() & {ancestor}::") != {head} or ancestor == head or graph[ancestor]["bookmarks"]:
                raise Fail("truth", f"{role}: {ancestor} should be visible only via {head}")
        if role in ("one visible", "divergent", "duplicate change ID"):
            versions = {i for i, c in graph.items() if c["change"] == genrepo.change_id(5)}
            if versions != ({ids[5]} if role == "one visible" else {ids[5], ids[11]}):
                raise Fail("truth", f"{role}: unexpected versions {versions}")
            if role == "one visible":
                # Hidden, not missing: the old Git commit still exists and its full ID resolves without the guard.
                if resolve(ids[11]) != {ids[11]}:
                    raise Fail("truth", "abandoned sibling no longer resolves by ID")
                resolve(guarded(["edit", ids[11]])[1], empty=True)
        if role == "immutable" and not graph[ids[5]]["immutable"]:
            raise Fail("truth", "fixture did not mark the selected revision immutable")
        rng = random.Random(f"operands {self.seed}")
        chosen = {"root": root, "immutable": ids[5], "head ancestor": ids[5], "workspace ancestor": ids[7],
                  "working copy": wc, "other workspace": other, "divergent": ids[rng.choice([5, 11])], "one visible": ids[5]}
        source = chosen.get(role, ids[3])
        dest = ids[10]
        if role == "merge destination":
            source = ids[6] if kind in ("squash", "rebase") else ids[10]
        if role == "between merges":
            source, dest = ids[6], ids[3]
        if role == "merge second":
            source, dest = ids[6], ids[8]
        cycle = len(genrepo.GUARD_KINDS) * len(genrepo.GUARD_ROLES)
        if kind in ("squash", "rebase") and role in chosen and (self.seed // cycle) % 2:
            source, dest = ids[3], source
        target = "between" if role in ("between merges", "merge second") else rng.choice(["before", "after", "onto", "onto"])
        descendants = bool(rng.getrandbits(1))
        if "source" in plan:
            source = ids[plan["source"]]
            dest = wc if plan["dest"] == "@" else ids.get(plan["dest"], ids[10])
            target, descendants = "onto", False
            if role == "discard empty @" and (resolve("@ & empty() & visible_heads()") != {wc} or graph[wc]["desc"]):
                raise Fail("truth", "expected a discardable empty working copy")
            if plan.get("three_parent"):
                parents = [ids[i] for i in (8, 9, 5)]
                if graph[ids[10]]["parents"] != parents:
                    raise Fail("truth", f"{role}: expected ordered parents {parents}, got {graph[ids[10]]['parents']}")
                self.note(f"three-parent merge {ids[10]} on {parents}")
                self.stats[f"three-parent {kind}: {role}"] += 1
            elif kind == "abandon" or kind == "describe" and role in ("ancestor of @", "parent of @"):
                if role != "duplicate change ID" and wc not in reach(graph, [source]):
                    raise Fail("truth", f"{role}: source is not an ancestor of @")
            if not plan.get("three_parent") and kind in ("squash", "rebase"):
                ancestor = role in ("parent destination", "ancestor destination", "literal message and path")
                older, newer = (dest, source) if ancestor else (source, dest)
                if newer not in reach(graph, [older]) or older == newer:
                    raise Fail("truth", f"{role}: missing expected ancestry")
        boundary = ids[10] if target == "between" else None
        operands = [source]
        if kind in ("squash", "rebase"):
            operands.append(dest)
        if kind == "rebase" and boundary:
            operands.append(boundary)
        for label, oid in zip(("source", "destination", "second"), operands):
            if resolve(guarded(["edit", oid])[1]) != {oid}:
                raise Fail("truth", f"{label} guard did not resolve exactly {oid}")
            if len(graph[oid]["parents"]) > 1:
                self.stats[f"merge {label}"] += 1
        self.note(f"{role}: {kind} operands {operands}")
        self.stats["guard fixture: " + role] += 1
        return graph[source], graph[dest], target, graph.get(boundary), descendants, role

    def rebase(self, step):
        t = self.t
        source, dest, target, second, descendants, kind = self.guard_targets() if "guard" in self.spec else pick_rebase(step["seed"], self.held)
        name = lambda c: f"{c['change'][:8]}/{c['id'][:8]}"
        what = f"{target}{' with descendants' if descendants else ''}"
        self.note(f"rebase {name(source)} {target} {name(dest)}{' and before ' + name(second) if second else ''}{' with descendants' if descendants else ''} ({kind}{', old snapshot' if step['stale'] else ''})")
        self.stats[f"chose {kind}"] += 1
        ids = (source["id"], dest["id"], target, second and second["id"], descendants)
        if descendants:
            def scope():
                return SEVERAL if len(t.heads()) > 1 else None
            replies, _, _ = self.both(scope, True, op="scope", revision=source["id"])
            graph = t.graph(t.chain()[0])
            if source["id"] in graph and "error" not in replies[0]:
                want = reach(graph, [source["id"]])
                for s, r in zip(self.sides, replies):
                    if set(r.get("commitIds", [])) != want or len(r["commitIds"]) != len(want):
                        self.fail("truth", f"{s.name}: scope {short(r)}")
        self.review(step, "rebase", "rebase " + what, documented("rebase", *ids), [source, dest] + ([second] if second else []),
                    dict(revision=ids[0], destination=ids[1], target=target, insertBefore=ids[3], descendants=descendants), descendants, target)

    def change(self, step):
        """new, edit, describe, squash or abandon."""
        t, kind, seed = self.t, step["kind"], step["seed"]
        r = random.Random(f"{seed} words")
        if "guard" in self.spec:
            source, dest, _, _, _, group = self.guard_targets()
            dest, end = (dest, group) if kind == "squash" else (None, None)
        elif "copies" in self.spec:
            find = lambda n: next(c for c in self.held.values() if c["change"] == genrepo.change_id(n))
            source, dest, group, end = find(1), find(3) if kind == "squash" else None, "left", "unrelated"
        else:
            source, dest, group, end = pick_change(seed, kind, self.held)
        name = lambda c: f"{c['change'][:8]}/{c['id'][:8]}"
        request, what, args = dict(revision=source["id"]), kind, [source["id"]]
        old = " (old snapshot)" if step["stale"] else ""
        self.stats[f"chose {kind}: {group}"] += 1
        if kind == "squash":
            self.stats[f"chose squash into: {end}"] += 1
            files = self.changed(source["id"])
            some = [f for f in files if r.random() < .5]
            pick = r.choices(["all", "some", "one", "renamed or removed", "unknown"], [40, 30, 14, 12, 4])[0]
            chosen = {"all": [], "some": some, "one": files[:1], "renamed or removed": [f for f in files if f[0] in ("renamed", "removed")], "unknown": some + [("", "", "no such file")]}[pick]
            if "guard" in self.spec:
                if group == "literal message and path":
                    chosen = [f for f in files if f[2] == genrepo.GUARD_LITERAL]
                    if len(chosen) != 1:
                        raise Fail("truth", "missing literal guard-shaped path")
                elif "source" in self.spec["guard"]:
                    chosen = []
                else:
                    chosen = files[:1] if files and r.random() < .4 else []
            if "copies" in self.spec:
                chosen = []
            paths = [f[2] for f in chosen]
            moved = [f[1] for f in chosen if f[0] == "renamed"]
            missing = next((p for p in paths if p not in {f[2] for f in files}), None)
            if missing:  # the port then refuses before its preview, which is what an outside change during it waits for
                step = {**step, "during": None}
            for f in chosen:
                self.stats[f"squashed files: {f[0] or 'unknown'}"] += 1
            self.stats["squashed files: " + ("every one" if not paths else "odd name")] += not paths or any(re.search(r"[^\w./-]|^-", p) for p in paths)
            request |= dict(destination=dest["id"], files=paths)
            args += [dest["id"], None, paths + [p for p in dict.fromkeys(moved) if p not in paths]]
            what = f"squash of {'all' if not paths else 'some'} files"
        else:
            missing = None
        words = None
        if kind in ("describe", "squash"):
            keeps = (dest or source)["desc"]
            how = r.choices(["typed", "unchanged", "as edited", "kept"], [6, 1.5, 1.5, 6 if kind == "squash" else 0])[0]
            if squashes() and dest:
                how = r.choices(["typed", "unchanged", "as edited", "kept", "combined", "empty", "without its last newline"], [3, 1, 1, 7, 3, 1.5, 1])[0]
            if "copies" in self.spec:
                how = "kept"
            words = {"typed": r.choice(TYPED + genrepo.DESCS), "unchanged": keeps, "as edited": visible_text(keeps).removesuffix("\n"), "kept": keeps, "empty": "",
                     "combined": keeps + "\n" * (not keeps.endswith("\n")) + "\n" + source["desc"], "without its last newline": keeps.removesuffix("\n")}[how]
            if "guard" in self.spec:
                how = "kept" if dest and r.random() < .5 else "typed"
                words = keeps if how == "kept" else r.choice(["-dash", "guard · 文\n", "two lines\n\nbody", "exactly(text & ::visible_heads(), 1)"])
                if self.spec["guard"].get("three_parent"):
                    how, words = "typed", f"three-parent {kind} {seed}"
                if group.startswith("literal message"):
                    how = "typed"
                    words = "keep this verbatim: " + genrepo.GUARD_LITERAL + "\n" + guarded(["edit", source["id"]])[1]
            request["description"] = None if how == "kept" else words
            args = args + [words] if kind == "describe" else args[:2] + [request["description"]] + args[3:]
            self.stats[f"description {how}"] += 1
        self.note(f"{kind} {name(source)} ({group}){f' into {name(dest)} ({end}), files {short(paths)}' if dest else ''}{'' if words is None else f', {how} description {short(words)}'}{old}")
        self.review(step, kind, what, documented(kind, *args), [source] + ([dest] if dest else []), request, words=words, missing=missing)

    def changed(self, commit):
        """[(status, old path, path)] of a commit's files, by jj."""
        out = self.t.jj("--ignore-working-copy", "--at-op", self.t.chain()[0], "diff", "-r", commit, "-T", "'[' ++ json(status) ++ ',' ++ json(source.path()) ++ ',' ++ json(path) ++ ']\n'")[1]
        return list(map(tuple, rows(out)))

    def review(self, step, kind, what, command, targets, request, descendants=False, target="onto", words=None, missing=None):
        """Prepare and apply one write other than an undo. missing: a file to squash that the change doesn't have."""
        t, source = self.t, targets[0]
        if step["before"]:
            self.note(f"  outside: {step['before']}")
            self.outside(step["before"], step["seed"], source)
            self.stats["outside before prepare"] += 1
        hooked = None
        if step["during"]:
            hooked = self.arm(step["during"], step["seed"], source)
            self.note(f"  outside, during the preview: {step['during']}")
        # A divergent destination is refused before projection. Compare the clean pre-review
        # state directly as well: unchanged() ordinarily permits a working-copy snapshot.
        prior = [(s.state(), s.index()) for s in self.sides] if kind == "rebase" and any(
            c["divergent"] for c in targets[1:]) and not (step["before"] or hooked or step["edit"] or step["stale"]) else []
        facts = {}
        misread = words is not None and words.startswith("-") and words != "-"
        keeps = kind == "squash" and request["description"] is None
        for s in self.sides:
            s.expected = guarded(command) if s.port else None
            s.kept = (source["id"], targets[1]["id"], words) if keeps and not s.port else None

        def truth():
            code, _, err = t.jj("status")
            if code:
                return t.normal.text(visible_text(err.strip()))
            before = t.chain()[0]
            graph = t.graph(before)
            facts.update(op=t.operation(before)["id"], raw=before, graph=graph)
            by_change = collections.Counter(c["change"] for c in graph.values())
            if any(by_change[c["change"]] > 1 for c in targets):
                ids = {c["change"] for c in targets if by_change[c["change"]] > 1}
                if len(ids) > 1:
                    self.note("  divergent targets: " + ", ".join(f"{cid} ({by_change[cid]} commits)" for cid in sorted(ids)))
                divergent = lambda e: (m := re.match(r"(?:Warning: .*\n)*Error: Change ID `([k-z]+)` is divergent", e)) and m[1] in ids
                # The original resolves present(changeId); Blood checks membership in change_id(changeId).
                facts["original_divergent"] = divergent if all(c["id"] in graph for c in targets) else lambda e: e == STALE or divergent(e)
            if any(c["id"] not in graph for c in targets):
                return STALE
            facts["ready"] = True
            if kind == "rebase" and by_change[source["change"]] == 1 and any(by_change[c["change"]] > 1 for c in targets[1:]):
                facts["destination_divergent"] = True
            if kind not in PREVIEWED:
                return None
            code, out, err = t.jj("--at-op", before, "--no-integrate-operation", *command)
            if hooked:
                facts["fired"] = True
                hooked()
            if code:
                return t.normal.text(visible_text(err.strip()))
            m = re.findall(f"^{ANNOUNCED}([0-9a-f]{{12,128}})$", err, re.M)
            after = m[-1] if m else before
            first = re.search(ANNOUNCED + "([0-9a-f]+)", err)
            if m and first[1] != after:
                self.misled = first[1]
            facts["after"] = t.graph(after)
            facts["context"] = context(graph, targets)
            if any(by_change[c] > 1 for c in facts["context"]):
                return lambda e: "is divergent" in e
            return RACED if hooked and t.chain()[0] != before else None

        def refusal():
            if "refusal" not in facts:
                code, _, err = t.jj("--at-op", facts["raw"], "--no-integrate-operation", *command) if "ready" in facts else (0, "", "")
                facts["refusal"] = visible_text(err.strip()) if code else ""
            return facts["refusal"]
        no_file = missing and (lambda e: (m := re.fullmatch(re.escape(shown_path(missing)) + r" is not among the changed files of ([k-z]{8,}) now\. Choose the files again\.", e)) and source["change"].startswith(m[1]))

        def fails_alone(s):
            if s.port and facts.get("destination_divergent"):
                return lambda error: error == "The rebase destination has more than one version. Resolve the divergence or choose another destination."
            if not s.port and "original_divergent" in facts:
                return facts["original_divergent"]
            if "ready" in facts and kind == "squash":
                if not s.port and misread:
                    return MISREAD
                if s.port and missing:
                    return no_file
            if self.misled and not s.port and "error" in self.replies[self.sides.index(s)]:
                return lambda e: "peration" in e  # that operation doesn't exist, or it can't be read
        self.blank = targets[-1]["change"][:8] if keeps and words == "\r" else None
        replies, logs, _ = self.both(truth, None if hooked else True, refusal if kind == "abandon" else None, own=fails_alone, op="prepare", kind=kind, **request)
        self.blank = None
        for x in self.all:
            (x.ctl / "hook").unlink(missing_ok=True)
        if facts.get("destination_divergent"):
            for s, (state, index) in zip(self.sides, prior):
                self.compare_states(s.state(), state, f"{s.name} before/after divergent destination refusal")
                if s.index() != index:
                    self.fail("preview", f"{s.name}: divergent destination refusal changed Git's index")
            self.stats["divergent rebase destinations refused"] += 1
        want = one_form(command, True)
        for s, r, log in zip(self.sides, replies, logs):
            previews = kind in PREVIEWED or kind == "abandon" and s.port
            if facts.get("destination_divergent"):
                previews = False
            self.prepared_commands(s, log, r, want, previews, previews and not (not s.port and "original_divergent" in facts) and not (s.port and missing) and ("after" in facts or "fired" in facts or kind == "abandon" and "ready" in facts))
            if "error" not in r and s.normal.text(r["operationId"]) != "op:" + facts["op"]:
                self.fail("truth", f"{s.name}: the preview is for operation {r['operationId'][:12]}, not the latest")
        if self.failures:
            return
        ports = [s for s in self.sides if s.port]
        if kind == "abandon" and "ready" in facts and refusal():
            if any("error" not in r for s, r in zip(self.sides, replies) if s.port):
                self.fail("truth", f"the port prepared what jj refuses: {refusal()}")
            self.refused("prepare" if len(ports) == 2 else "prepare by the port alone", dict(error=refusal()))
            return len(ports) == 2 or self.apply(dict(step, between=None, twice=False), what, lambda: command, source, skip=ports)
        skip = [s for s, r in zip(self.sides, replies) if "error" in r]
        if missing and ports and "ready" in facts:
            self.stats["squashes the port refused, as a file isn't in the change"] += 1
        if len(skip) == 2 or "ready" not in facts:
            return self.refused("prepare", replies[0])
        if kind not in PREVIEWED:
            if any(r["trees"] is not None for r in replies if "error" not in r):
                self.fail("truth", f"trees for {kind}")
        elif "after" in facts:
            after = facts["after"]
            moving = {source["change"]} | ({facts["graph"][i]["change"] for i in reach(facts["graph"], [source["id"]])} if descendants else set())
            follow = follows(facts["graph"], target, *targets[1:], *[None] * (3 - len(targets))) - moving
            new = {c["change"] for c in after.values() if c["conflict"]} - {c["change"] for c in facts["graph"].values() if c["conflict"]}
            for s, r in zip(self.sides, replies):
                if "error" not in r and (s.port or not self.misled):
                    self.check_trees(s, r, facts, after, moving, follow, len(new), {c["change"] for c in targets})
            self.stats["previews with new conflicts"] += bool(new)
        if self.failures:
            return
        self.ask_disk(kind, replies)
        if misread:
            self.stats["descriptions the original misreads"] += 1
        final = keeps and words and not words.endswith("\n")
        if final:
            self.stats["kept descriptions without a final newline"] += 1
        if kind in ("squash", "describe") and "ready" in facts:
            t_git = genrepo.Objects(t.git)
            stored = t_git.get(targets[-1]["id"]).split(b"\n\n", 1)[1] if keeps and not targets[-1]["root"] else b""
            self.message = (targets[-1]["change"], stored if keeps else (words + "\n" * (words != "" and not words.endswith("\n"))).encode())
        self.apply(step, what, lambda: command, source, skip=skip, own=lambda s: MISREAD if misread and not s.port else None)

    def ask_disk(self, kind, replies, op=None):
        """What the port's review says about files on disk."""
        self.listed = [None, None]
        for i, (s, r) in enumerate(zip(self.sides, replies)):
            if not s.port or "error" in r:
                continue
            told = s.ask(op="disk")
            if s.take_log():
                self.fail("command", f"{s.name}: asking for the list of files ran jj")
            if kind not in ("undo", "abandon", "squash"):
                if told != {"disk": None}:
                    self.fail("listed", f"{s.name}: files for {kind}: {told}")
                continue
            self.listed[i] = sorted((f["change"], f["path"]) for f in told["files"])
            if s.fault == "restored-on-existing" and "copies" in self.spec:
                # Revert to the old rule even on a corrected probe: every copy destination is restored.
                targets = {shown_path(p) for p in self.spec["copies"]["existing"]}
                self.listed[i] = sorted(("restored" if k == "reverted" and p in targets else k, p) for k, p in self.listed[i])
            snapshot = bool(op and op["snapshot"])
            other = op["workspace"] + "@" if snapshot and op["workspace"] != self.here() else None
            self.stats["undone snapshot of the other workspace"] += other is not None
            if (told["snapshot"], told["otherWorkspace"]) != (snapshot, other):
                self.fail("listed", f"{s.name}: snapshot {told['snapshot']} of {told['otherWorkspace']}, expected {snapshot} of {other}")

    def here(self):
        """This workspace's name."""
        return "ws2" if self.t.cwd.name == "ws2" else "default"

    def check_copies(self, before, after, listed):
        """Classify a target by its actual presence in this workspace, including during a conflict."""
        t = self.t
        code, out, err = t.jj("--ignore-working-copy", "diff", "--from", f"at_operation({self.prepared}, @)", "--to", "@",
                              "-T", "'[' ++ json(status) ++ ',' ++ json(source.path()) ++ ',' ++ json(path) ++ ']\n'")
        if code:
            raise Fail("truth", err)
        pairs = [(k, src, dst) for k, src, dst in rows(out) if k in ("copied", "renamed")]
        for k, src, dst in pairs:
            visibility = "existing" if dst in before else "absent" if dst in after else "outside"
            self.stats[f"{k} onto {visibility}"] += 1
            if src in before and src in after and ("deleted", shown_path(src)) in listed:
                self.fail("listed", f"retained {k} source {src!r} listed as deleted")
        if "copies" in self.spec:
            plan = self.spec["copies"]
            src = plan["source"]
            selected = plan["sparse"] != "source"
            for dst in plan["targets"]:
                if (dst in before) != (selected and dst in plan["existing"]) or (dst in after) != selected:
                    self.fail("truth", f"unexpected presence of {dst!r} for {plan}")
                # One donor can be renamed just once; other destinations then show as added/modified.
                if not any(a == src and (b == dst or plan["rename"] and b in plan["targets"]) for _, a, b in pairs):
                    self.fail("truth", f"expected jj to detect {src!r} to {dst!r}, got {pairs}")
            if (src in before) != (plan["sparse"] != "targets") or (src in after) != (src in before and not plan["rename"]):
                self.fail("truth", f"unexpected presence of {src!r} for {plan}")
        elif self.seed == 2065 and not squashes() and self.did[-1].strip() == "apply":
            # The same retained source populates both an existing conflict and an absent path.
            if not {("copied", "a.txt", "b.txt"), ("copied", "a.txt", "run.sh")} <= set(pairs):
                self.fail("truth", f"lost the copy pair in seed 2065: {pairs}")
            if not ("a.txt" in before and "a.txt" in after and "b.txt" in before and "run.sh" not in before
                    and before["b.txt"][1].startswith(b"<<<<<<< conflict ") and after.get("b.txt") == after.get("run.sh") == after["a.txt"]):
                self.fail("truth", "seed 2065 no longer copies onto a conflict and an absent path")
            if not {("reverted", "b.txt"), ("restored", "run.sh")} <= set(listed) or ("deleted", "a.txt") in listed:
                self.fail("listed", "2065: retained a.txt, reverted b.txt and restored run.sh required")

    def sides_only(self, path, before, after):
        """Prove that jj has another conflict for a file that reads the same."""
        if before != after:
            return False
        records = [self.t.jj("--ignore-working-copy", "--at-op", op, "debug", "tree", "-r", "@", literal(path)) for op in (self.prepared, self.t.chain()[0])]
        same = not any(code for code, _, _ in records) and all(": Ok(Conflicted([" in out for _, out, _ in records) and records[0][1] != records[1][1]
        self.stats["conflicts with other sides that read the same"] += same
        return same

    def labels_only(self, path, before, after):
        """Prove a label-only difference using both the file and jj's conflict records."""
        if before == after or before[0] == "120000" or unlabelled(before) != unlabelled(after):
            return False
        records = []
        for op in (self.prepared, self.t.chain()[0]):
            code, out, _ = self.t.jj("--ignore-working-copy", "--at-op", op, "debug", "tree", "-r", "@", literal(path))
            if code or ": Ok(Conflicted([" not in out:
                return False
            records.append(out)
        if before[1].startswith(b"Conflict:\n") and records[0] != records[1]:
            return False
        return True

    def check_listed(self, old):
        """The files the port named against those that really went, changed or came back in the folder."""
        for i, s in enumerate(self.sides):
            if self.listed[i] is None:
                continue
            before, after = (x["spaces"][s.cwd.name]["files"] for x in (old[i], self.states[i]))
            if "copies" in self.spec or self.seed == 2065 and not squashes() and self.stats["steps"] == 4:
                self.check_copies(before, after, self.listed[i])
            changed = {p for p in before.keys() & after.keys() if before[p] != after[p]}
            only_labels = {p for p in changed if self.labels_only(p, before[p], after[p])}
            true = sorted([("deleted", shown_path(p)) for p in before.keys() - after.keys()] + [("restored", shown_path(p)) for p in after.keys() - before.keys()] +
                          [("reverted", shown_path(p)) for p in changed - only_labels])
            self.stats["conflicted files with nothing new but the labels on their markers"] += len(only_labels)
            # jj does list some of these, when the conflict's sides changed too; the file's bytes changed, so naming it is right as well
            labels = {("reverted", shown_path(p)) for p in only_labels}
            # It also lists a conflict whose sides changed although the file reads the same. That names a file too many, never one too few.
            labels |= {x for x in self.listed[i] if x not in true for p in before.keys() & after.keys() if x == ("reverted", shown_path(p)) and self.sides_only(p, before[p], after[p])}
            if [x for x in self.listed[i] if x not in labels] != true or len(set(self.listed[i])) != len(self.listed[i]):
                told, true = set(self.listed[i]) - labels, set(true)
                self.fail("listed", f"{s.name}: not named: {short(sorted(true - told))}, named wrongly: {short(sorted(told - true))}")
                for p in before.keys() & after.keys():
                    if self.verbose and before[p] != after[p]:
                        print(f"    {p!r}: {before[p]} -> {after[p]}")
            self.stats["lists of files checked"] += 1
            for change, _ in true:
                self.stats[f"listed as {change}"] += 1

    # ---- reads

    def read(self, op, command, want, snapshots=False, **req):
        """One read by both, against what jj prints for command."""
        t, facts = self.t, {}

        def truth():
            code, out, err = t.jj(*([] if snapshots else ["--ignore-working-copy"]), *command) if command else (0, "", "")
            if code:
                return t.normal.text(visible_text(err.strip()))
            facts["want"] = out
        replies, logs, _ = self.both(truth, True, op=op, **req)
        for s, r, log in zip(self.sides, replies, logs):
            if log["write"] or log["preview"] or bool(log["snapshot"]) != snapshots:
                self.fail("command", f"{s.name}: {op} ran {dict(log)}")
            if "error" not in r and "want" in facts:
                true = s.normal.value(want(facts["want"], s))
                if s.normal.value(r) != true:
                    self.fail("truth", f"{s.name}: {op}: {first_difference(s.normal.value(r), true)}")
        self.stats[f"read {op}" + (" (an error)" if "error" in replies[0] else "")] += 1

    def reads(self, step):
        r, t = random.Random(step["seed"]), self.t
        if len(t.heads()) > 1:  # after a refused snapshot; some reads would merge the operations and others fail
            self.snapshot(False)
        commit = choose(step["seed"], "read", list(self.held.values()))["id"]
        wrap = lambda name: lambda out, s: {name: visible_text(out)}
        for op in r.sample(["files", "diff", "diff of files", "revisions", "bookmarks", "symbols", "status", "recent"], 5):
            self.note(f"read {op}")
            if op == "files":
                self.read(op, ["diff", "-r", commit, "-T", "'[' ++ json(status) ++ ',' ++ json(source.path()) ++ ',' ++ json(path) ++ ']\n'"],
                          lambda out, s: {"files": [{"path": p, "status": k, "source": old if k == "renamed" else None} for k, old, p in rows(out)]}, revision=commit)
            elif op.startswith("diff"):
                files = [f[2] for f in self.changed(commit)] if op != "diff" else []
                files = [f for f in files if r.random() < .6] or files[:1]
                self.read("diff", ["diff", "-r", commit, "--git", "--", *map(literal, files)], lambda out, s: {"text": quoted_names(visible_text(out))}, revision=commit, files=files)
            elif op == "revisions":
                revset = r.choice(["all()", "@", "parents(@)", f"children({commit})", f"parents({commit})", "wip", "f(all())", "bookmarks()", "none()", "nobody", "x ||", "@ |", "tags()", "conflicts()"])
                self.read(op, ["log", "--no-graph", "-r", revset, "-T", "commit_id ++ '\n'"], lambda out, s: {"commitIds": out.split()}, revset=revset)
            elif op == "bookmarks":
                self.read(op, ["bookmark", "list", "--all-remotes", "-T", "'[' ++ json(self) ++ ',' ++ json(conflict) ++ ',' ++ json(tracked) ++ ']\n'"], self.true_bookmarks)
            elif op == "symbols":
                def symbols(out, s):
                    aliases = tomllib.loads(self.t.jj("--ignore-working-copy", "config", "list", "--include-defaults", "revset-aliases")[1])["revset-aliases"]
                    return {"tags": rows(out), "aliases": [{"name": k, "definition": v} for k, v in aliases.items() if not k.startswith("builtin_")]}
                self.read(op, ["tag", "list", "-T", "json(name) ++ '\n'"], symbols)
            elif op == "status":
                self.read(op, ["status"], lambda out, s: {"text": self.port_status(visible_text(out))}, snapshots=True)
            else:
                many = [f"all() ~ {i}" for i in range(60)]
                kind, make = r.choice([("missing", None), ("other repository", lambda root: {"repositories": {"/elsewhere": ["mine()"]}}), ("kept", lambda root: {"repositories": {"/x": ["a"], root: ["@", "ünï | 'q'", "a\tb"]}, "more": 1}),
                                       ("many", lambda root: {"repositories": {root: [1, None, *many]}}), ("not a list", lambda root: {"repositories": {root: {"a": "b"}}}), ("a list", lambda root: {"repositories": []}),
                                       ("broken", lambda root: "{"), ("empty", lambda root: "")])
                for x in self.all:
                    p = x.top / "state/jj-evolved/revset-history.json"
                    p.unlink(missing_ok=True)
                    if make:
                        p.parent.mkdir(parents=True, exist_ok=True)
                        body = make(str(x.cwd))
                        p.write_text(body if isinstance(body, str) else json.dumps(body))
                true = {"kept": ["@", "ünï | 'q'", "a\tb"], "many": many[:50]}.get(kind, [])
                self.read(op, None, lambda out, s: {"revsets": true})
                for x in self.sides:  # the user's file is only read
                    p = x.top / "state/jj-evolved/revset-history.json"
                    body = make and make(str(x.cwd))
                    if p.exists() != bool(make) or make and p.read_text() != (body if isinstance(body, str) else json.dumps(body)) or p.parent.exists() and len(os.listdir(p.parent)) != bool(make):
                        self.fail("disk", f"{x.name} changed the saved revsets")
            if self.failures:
                return

    def true_bookmarks(self, out, s):
        """Counts and marks worked out from the graph."""
        git, found = genrepo.Objects(self.t.git), []  # a target can be hidden, and so missing in the graph
        listed = rows(out)
        # a conflict lists its sides in turn: added, removed, added; null is no commit
        targets = lambda b, key="target": [x for x in b[key][::2] if x]

        def above(ids):
            todo, seen = list(ids), set()
            while todo:
                i = todo.pop()
                if i not in seen:
                    seen.add(i)
                    todo += [] if set(i) == {"0"} else re.findall("^parent (.*)$", git.get(i).split(b"\n\n")[0].decode("utf-8", "replace"), re.M) or ["0" * 40]
            return seen
        real = {b["name"] for b, _, _ in listed if b.get("remote", "git") != "git" and targets(b)}
        has_remote = bool(self.t.jj("--ignore-working-copy", "git", "remote", "list")[1].strip())
        for b, conflict, tracked in listed:
            remote = b.get("remote", "")
            ahead = behind = 0
            if remote and tracked:
                local = above(targets(b, "tracking_target")) if b.get("tracking_target") else set()
                there = above(targets(b))
                ahead, behind = len(local - there), len(there - local)
                told = next((c for c in self.replies[self.sides.index(s)]["bookmarks"] if (c["name"], c["remote"]) == (b["name"], remote)), {})
                # jj counts to 10 and calls that "at least 10", of which both programs show the 10. The helper counts them all, but jj may have answered instead.
                if not (s.helper and (told.get("ahead"), told.get("behind")) == (ahead, behind)):
                    ahead, behind = min(10, ahead), min(10, behind)
            found.append(dict(name=b["name"], remote=remote, targets=targets(b), conflict=conflict, tracked=tracked, ahead=ahead, behind=behind,
                              localOnly=has_remote and not remote and bool(targets(b)) and b["name"] not in real))
        return {"bookmarks": found}

    def arm(self, what, seed, source):
        """Have the shim make an outside change right before each side's preview. Returns the same for the truth."""
        quote = lambda x: "'" + str(x).replace("'", "'\\''") + "'"
        later = []

        def how(x, args):
            if args is None:
                line = f"printf 'outside\\n' >> {quote(x.cwd / 'outside.txt')}\n"
            else:
                line = f"cd {quote(x.cwd)} && {quote(JJ)} {' '.join(map(quote, args))}\n"
            if x is self.t:
                later.append(line)
            else:
                (x.ctl / "hook").write_text(line)
            return 0
        self.outside(what, seed, source, how)
        self.stats["outside during prepare"] += 1
        return lambda: subprocess.run(["sh", "-c", later[0]], env=self.t.env, capture_output=True)

    def prepared_commands(self, s, log, reply, want, may_preview, must_preview):
        """One snapshot first, then at most one preview, at the reported operation and of the documented command; never a write."""
        if log["write"]:
            self.fail("command", f"{s.name}: a preview wrote: {log['write']}")
        if not log["snapshot"]:
            self.fail("command", f"{s.name}: nothing took a snapshot before the preview")
        previews = log["preview"]
        # the port also previews an undo and an abandon, to say which files change on disk
        if len(previews) > may_preview or must_preview and not previews:
            self.fail("command", f"{s.name}: {len(previews)} previews")
        for at, args, i in previews:
            if args != want:
                self.fail("command", f"{s.name}: previewed {args} instead of {want}")
            if "operationId" in reply and at != reply["operationId"]:
                self.fail("command", f"{s.name}: previewed at {at[:12]} but reports {reply['operationId'][:12]}")
            if log["snapshot"] and log["snapshot"][0][2] > i:
                self.fail("command", f"{s.name}: the snapshot came after the preview")
        if "error" not in reply and "args" not in reply:
            self.fail("command", f"{s.name}: prepared reply missing arguments")
        if "args" in reply and reply["args"] != want:
            self.fail("command", f"{s.name}: will run {reply['args']} instead of {want}")

    def check_trees(self, s, r, facts, after, moving, follow, conflicts, focus):
        trees = r["trees"]
        if trees["newConflicts"] != conflicts:
            self.fail("truth", f"{s.name}: {trees['newConflicts']} new conflicts, but jj makes {conflicts}")
        ctx = facts["context"]
        for when, graph in (("before", facts["graph"]), ("after", after)):
            # a squash can abandon the working copy, and the new one is then a descendant nobody has seen
            shown = {c["id"] for c in graph.values() if c["change"] in ctx} | reach(graph, [c["id"] for c in graph.values() if c["change"] in focus])
            shown |= {p for i in list(shown) for p in graph[i]["parents"]}
            # by row, as a divergent change can have two
            want = sorted((c["change"], "●" if c["change"] in moving else "↳" if c["change"] in follow else "", c["conflict"]) for c in graph.values() if c["id"] in shown)
            prefixes = trees[when + "Prefixes"]
            rows = sorted((next((c[0] for c in want if c[0].startswith(row[0])), row[0]), *row[1:]) for row in tree_rows(trees[when]))
            if rows != want if len(want) <= 40 else len(rows) != 40 or not set(rows) <= set(want):
                self.fail("truth", f"{s.name}: the {when} tree: {first_difference(rows, want)}")
            order = {row[0]: i for i, row in enumerate(tree_rows(trees[when]))}  # children come before their parents, which tells the two trees apart
            at = {c["id"]: next((i for k, i in order.items() if c["change"].startswith(k)), None) for c in graph.values() if not c["divergent"]}
            if any(None not in (at.get(i), at.get(p)) and at[i] > at[p] for i in at for p in graph[i]["parents"]):
                self.fail("truth", f"{s.name}: the {when} tree is not in graph order")
            # Over 40 rows, the original's prefixes come from a log without a graph, whose first 40 changes aren't always those of the tree.
            if set(prefixes) != {row[0] for row in rows} if len(want) <= 40 else not set(prefixes) <= {row[0] for row in want}:
                self.fail("truth", f"{s.name}: the prefixes of the {when} tree are not of the changes it shows: {short(set(prefixes) ^ {row[0] for row in rows})}")
            true = {c["change"]: c["prefix"] for c in graph.values()}
            if any(true.get(c) != p for c, p in prefixes.items()):
                self.fail("truth", f"{s.name}: {when} prefixes: {first_difference(prefixes, {c: true.get(c) for c in prefixes})}")
            if len(want) > 40:
                self.stats["trees cut at 40 rows"] += when == "after"

    def refused(self, when, reply):
        line = self.kind_of(reply.get("error", ""))
        self.stats[f"refused in {when}: {line}"] += 1
        self.note(f"  refused: {line}")

    def kind_of(self, error):
        line = next((x for x in error.split("\n") if x.startswith("Error")), error.split("\n")[0])
        return re.sub(r"\b[0-9a-f]{12,}\b", "ID", re.sub(r"`?[k-z]{32}`?", "CHANGE", line))[:110]

    def undo(self, step):
        t = self.t
        self.note("undo")
        if step["before"]:
            self.note(f"  outside: {step['before']}")
            self.outside(step["before"], step["seed"])
            self.stats["outside before prepare"] += 1
        facts = {}

        def truth():
            if len(t.heads()) > 1:
                return SEVERAL
            facts["latest"] = latest = t.chain()[0]
            code, _, err = t.jj("status")
            if code:
                return t.normal.text(visible_text(err.strip()))
            if t.chain()[0] != latest:
                return NEWER
        def refusal():
            """jj's words when it can't do this undo, or when that would leave the workspace without a working copy."""
            if "refusal" not in facts:
                code, out, err = t.jj("--at-op", facts["latest"], "--no-integrate-operation", *documented("undo", facts["latest"]))
                m = re.search(r"was requested: ([0-9a-f]+)\s*$", out + err)
                if not code and m:
                    code, _, err = t.jj("--ignore-working-copy", "--at-op", m[1], "log", "-r", "@")
                facts["refusal"] = visible_text(err.strip().split("\n")[0]) if code else ""
            return facts["refusal"]
        replies, logs, _ = self.both(truth, True, refusal, op="prepare", kind="undo")
        if any("error" in r for r in replies) and "error" not in replies[0]:
            return
        if "latest" not in facts:
            return self.refused("undo", replies[0])
        want = lambda x: next((raw for raw in x.chain() if x.operation(raw)["id"] == t.operation(facts["latest"])["id"]), "?")
        for s, r, log in zip(self.sides, replies, logs):
            self.prepared_commands(s, log, r, documented("undo", want(s)), s.port, s.port and "error" not in r)
            if "error" not in r and (r["operationId"] != want(s) or r["trees"] is not None):
                self.fail("truth", f"{s.name}: prepared to undo {r['operationId'][:12]}, not the latest operation")
        if "error" in replies[0] or self.failures:
            self.refused("undo", replies[0])
            return
        op = t.operation(facts["latest"])
        said = op["description"]
        kind = ("a snapshot" if op["snapshot"] else "an undo" if said.startswith("revert") else "a rebase" if said.startswith("rebase") else "merged operations" if said.startswith("reconcile")
                else "a new change" if said.startswith("new empty") else said.split()[0] if said.split()[0] in ("describe", "squash", "abandon", "edit") else "the first operation" if not op["parents"] or not t.operation(facts["latest"])["raw_parents"][0].strip("0") else "another command")
        self.ask_disk("undo", replies, op)
        self.apply(step, f"undo of {kind}", lambda: documented("undo", facts["latest"]), None)

    def apply(self, step, what, command, source, skip=(), own=None):
        """skip: sides that have nothing to apply, as they refused to prepare it. own(side): how that side alone fails."""
        t = self.t
        prepared = self.prepared = t.chain()[0]
        self.squash_command = command() if what.startswith("squash") else None
        if step["between"]:
            self.note(f"  outside: {step['between']}")
            self.outside(step["between"], step["seed"] + 1, source)
            self.stats["outside before apply"] += 1
        for again in ([False, True] if step["twice"] else [False]):
            self.note("  apply again" if again else "  apply")
            wrote, nothing = [], []

            def truth():
                code, _, err = t.jj("status")
                if code:
                    return t.normal.text(visible_text(err.strip()))
                if t.chain()[0] != prepared:
                    return CHANGED
                wrote.append(command())
                code, _, err = t.jj(*command())
                if what.startswith("squash") and not code and t.chain()[0] == prepared:
                    nothing.append(True)
                    self.stats["squashes that moved nothing"] += 1
                return t.normal.text(visible_text(err.strip())) if code else None

            def mend(s):
                s.jj("status")
                if wrote:
                    s.jj(*command())
            old = self.states
            replies, logs, _ = self.both(truth, False, own=lambda s: wrote and (own and own(s) or nothing and s.port and NOTHING) or None, skip=skip, mend=mend, op="apply")
            asked = [r for s, r in zip(self.sides, replies) if s not in skip and s.port] or [r for s, r in zip(self.sides, replies) if s not in skip] or [{}]
            if any(s.port and r.get("unknown") for s, r in zip(self.sides, replies)):
                self.fail("reply", "the port doesn't know the result of a write that ended")
            for s, r in zip(self.sides, replies):
                if self.message and "ok" in r and not again and not nothing and s not in skip:
                    if self.squash_command and s.kept and s.kept[2] and not s.kept[2].endswith("\n"):
                        continue  # checked before resuming from the port's history
                    matches = [c["id"] for c in s.graph(s.chain()[0]).values() if c["change"] == self.message[0]]
                    if len(matches) > 1:
                        matches = [oid for oid in matches if oid not in self.held]
                    now = matches[0] if len(matches) == 1 else None
                    told = now and genrepo.Objects(s.git).get(now).split(b"\n\n", 1)[1]
                    self.stats["descriptions compared byte by byte"] += 1
                    if told != self.message[1]:
                        reference = next((c["id"] for c in t.graph(t.chain()[0]).values() if c["change"] == self.message[0]), None)
                        plain = reference and genrepo.Objects(t.git).get(reference).split(b"\n\n", 1)[1]
                        self.fail("message", f"{s.name}: stored {short(told)} instead of {short(self.message[1])}; plain jj stored {short(plain)}")
            self.message = None
            if not again and ("ok" in asked[0] or nothing):
                self.check_listed(old)
            for s, r, log in zip(self.sides, replies, logs):
                if s in skip:
                    continue
                writes = [s.normal.command(args) for _, args, _ in log["write"]]
                want = [t.normal.command(one_form(args, True)) for args in wrote]
                if writes != want:
                    self.fail("command", f"{s.name}: apply wrote {writes}, expected {want}")
                if log["preview"] or not log["snapshot"] or log["write"] and log["snapshot"][-1][2] > log["write"][0][2]:
                    self.fail("command", f"{s.name}: apply ran {dict(log)}")
            if "error" in asked[0] or self.failures:
                self.refused("apply" + (" again" if again else ""), asked[0])
                if not again:
                    self.stats[f"not applied: {what}"] += 1
            else:
                self.stats[("applied again: " if again else "applied: ") + what] += 1
                if t.chain()[0] == prepared:
                    self.stats[f"{what.split()[0]} without any effect"] += 1
            if self.failures:
                return

    def finish(self):
        """Read everything through jj and through Git's objects, then let jj look for anything left to do."""
        if len(self.t.heads()) > 1:
            self.snapshot(False)
        readings = []
        for x in self.all:
            graph = x.graph(x.chain()[0])
            git = genrepo.Objects(x.git)
            contents = {}
            for c in graph.values():
                if c["root"]:
                    continue
                head = git.get(c["id"]).decode("utf-8", "replace").split("\n\n", 1)[0].split("\n")
                if [h[7:] for h in head if h.startswith("parent ")] != [p for p in c["parents"] if p.strip("0")]:
                    self.fail("repo", f"{x.top.name}: parents of {c['id'][:12]} differ between jj and Git")
                trees = next((h[9:].split() for h in head if h.startswith("jj:trees ")), None)
                if bool(trees) != c["conflict"]:
                    self.fail("repo", f"{x.top.name}: {c['id'][:12]} conflict {c['conflict']} but trees {trees}")
                contents[c["id"]] = [git.files(h) for h in trees or [head[0][5:]]]
            if len(x.heads()) != 1:
                self.fail("repo", f"{x.top.name}: {len(x.heads())} operation heads")
            lists = [x.normal.text(x.jj("--ignore-working-copy", *q)[1]) for q in (["bookmark", "list", "--all-remotes", "-T", "json(self) ++ tracked ++ '\n'"],
                     ["tag", "list", "-T", "json(self) ++ '\n'"], ["workspace", "list"], ["op", "log", "--no-graph", "-T", "description ++ '\n'"])]
            before = x.chain()
            count = x.jj("--ignore-working-copy", "op", "log", "--no-graph", "-T", "id ++ '\n'")[1].split()
            if sorted(count) != sorted(before):
                self.fail("repo", f"{x.top.name}: jj lists {len(count)} operations, the files hold {len(before)}")
            status = [x.normal.text(y) if isinstance(y, str) else y for y in x.jj("status")]
            readings.append(dict(graph=graph, contents=contents, lists=lists, status=status, late=len(x.chain()) - len(before)))
        for s, r in zip(self.sides, readings):
            if r != readings[2]:
                self.fail("repo", f"{s.name} and jj at the end: {first_difference(r, readings[2])}")
        # Independent Blood invocations have distinct markers, hence distinct raw operation hashes.
        def heads(side):
            return sorted(side.operation(op)["id"] if side.port else op for op in side.heads())

        if self.names[0] == self.names[1] and heads(self.sides[0]) != heads(self.sides[1]):
            self.fail("repo", "the same program ended with different operation IDs")
        self.stats["conflicted at the end"] += any(c["conflict"] for c in readings[2]["graph"].values())


def unlabelled(item):
    """A file without the names jj writes behind conflict markers: they follow the commits' IDs and descriptions, and hold no work."""
    mode, body = item
    if body.startswith(b"Conflict:\n"):
        # A conflicted symlink conflict shows the same labels in parentheses after the object IDs.
        return mode, re.sub(rb"^(  (?:Adding|Removing) symlink with id [0-9a-f]{40,64}) \(.*\)$", rb"\1", body, flags=re.M)
    if not re.search(rb"^<{7,} conflict \d+ of \d+$", body, re.M):
        return item
    # Keep conflict boundaries, marker widths, diff prefixes, contents and missing-newline flags.
    return mode, re.sub(rb"^((?:\+{7,}|-{7,}|%{7,} diff from:|\\{7,} +to:)) [^\n]*?( \(no terminating newline\))?$",
                        rb"\1\2", body, flags=re.M)


def context(graph, focus):
    """The changes the review's trees are about: source, destination and second boundary with their descendants, and the source's parents."""
    roots = [c["id"] for c in focus if c]
    return {graph[i]["change"] for i in [*reach(graph, roots), *graph[roots[0]]["parents"]]}


def follows(graph, target, dest, second):
    """The changes an insertion moves on top of the rebased ones."""
    if target == "onto":
        return set()
    roots = [second["id"]] if second else [dest["id"]] if target == "before" else [c["id"] for c in graph.values() if dest["id"] in c["parents"]]
    return {graph[i]["change"] for i in reach(graph, roots)}


# ---- a squash that keeps the destination's description

KEPT = [*genrepo.DESCS, *TYPED, "tab\tinside\t\n", "bell \x07 esc \x1b[1m del \x7f c1 \x9b0m\n", "crlf\r\n\r\nbody\r\n", "spaces and tabs at the end \t \n\t\n", "blank lines at the end\n\n\n\n",
        "\n\n\t first\n", "lone\rreturn\n", "\x0b\x0c\x1c\x85\n", "\ufeffmark \u2028 \u00a0\n", "日本語 e\u0301 \u202e\n", "\x01\n", " \n", "all \x08\t\r\n\x0e\x1f \n \n"]


def keeps_descriptions(names, work):
    """Squash into one destination per description without giving a new one, and compare the bytes in the commit objects."""
    commits, stacks = [dict(id=0, parents=[], edits=[], desc="base\n")], []
    for text in KEPT:
        for files in ([], ["a.txt"]):  # with the second, the source stays
            n = len(commits)
            commits += [dict(id=n, parents=[0], edits=[("add", n)], desc=text), dict(id=n + 1, parents=[n], edits=[("line", 1), ("mode", n)], desc=f"source {n}\n")]
            stacks.append((text, files, n))
    for c in commits:
        c["author"] = genrepo.AUTHORS[0]
    spec = dict(seed=0, name="repo", colocate=False, commits=commits, bookmarks=[], tags=[], trunk=None, immutable=None, conflict=None, merge=None, split_bookmark=None, forget=True, second=None,
                open="main", one_op=False, pending=[], wc=("new", [0]))
    top, failed = work / "descriptions", False
    genrepo.build(spec, top / "base", work, JJ)
    for name in dict.fromkeys(names):
        genrepo.copy(top / "base", top / name.replace(":", "-"))
        side = Side(name, top / name.replace(":", "-"), spec, work)
        counts, wrong = collections.Counter(), []
        try:
            side.ask(op="open", path=str(side.cwd))
            shown = {c["changeId"]: c["commitId"] for c in side.ask(op="snapshot", revset="all()", limit=1000)["revisions"]}
            git = genrepo.Objects(side.git)
            message = lambda commit: git.get(commit).split(b"\n\n", 1)[1]
            for i, (text, files, n) in enumerate(stacks):
                side.clock(2000 + i)
                change, stored = genrepo.change_id(n), text.encode()
                assert message(shown[change]) == stored
                source = shown[genrepo.change_id(n + 1)]
                expected = guarded(documented("squash", source, shown[change], None, files))
                if side.port:
                    side.chain()
                    previous = set(side.recorded)
                side.take_log()
                r = side.ask(op="prepare", kind="squash", revision=source, destination=shown[change], files=files, description=None)
                if side.port and r.get("args") != expected:
                    wrong.append(f"{text[:60]!r}: expected {expected}, got {r}")
                if "error" in r and not side.port and text.startswith("-") and MISREAD(r["error"]):
                    counts["refused, as the description starts with a dash"] += 1
                    continue
                r = r if "error" in r else side.ask(op="apply")
                if side.port:
                    try:
                        runs = [args for _, _, _, args in side.take_log()]
                        kinds = [classify(args, True, expected=expected)[0] for args in runs]
                        side.chain()
                        side.check_recorded(previous, [args for args, kind in zip(runs, kinds) if kind == "write"])
                        if kinds.count("preview") != 1 or kinds.count("write") != 1:
                            wrong.append(f"{text[:60]!r}: expected one preview and one write, got {kinds}")
                    except Fail as error:
                        wrong.append(f"{text[:60]!r}: {error.why}")
                now = next(c["id"] for c in side.graph(side.chain()[0]).values() if c["change"] == change)
                told = message(now)
                if side.port and r.get("report"):
                    wrong.append(f"{text[:60]!r}: unexpected warning: {r['report']!r}")
                if "error" in r or now == shown[change]:
                    wrong.append(f"{text[:60]!r}: not squashed: {r}")
                elif told == stored:
                    counts["kept to the byte"] += 1
                elif not side.port and stored and not stored.endswith(b"\n") and told == stored + b"\n":  # jj does that to every --message
                    counts["kept, with the newline added that a description from Git lacked"] += 1
                else:
                    wrong.append(f"{short(stored[:120])} became {short(told[:120])}")
        finally:
            side.close()
        print(f"{name}: {len(stacks)} squashes: " + ", ".join(f"{k} {n}" for k, n in counts.items()) + f", changed {len(wrong)}")
        print("".join(f"  {w}\n" for w in wrong[:8]), end="")
        failed |= bool(wrong)
    return failed


# ---- running many

def one(job):
    seed, a, b, work = job
    try:
        return Case(seed, a, b, work).run()
    except Exception as e:  # a bug here must not pass for a difference
        import traceback
        return dict(seed=seed, failures=[("tester", traceback.format_exc())], stats={}, steps=[], seconds=0)


def shrink(seed, a, b, work):
    """Drop steps, then changes and extras, for as long as the same check still fails."""
    spec, steps = repository(seed), script(seed)

    def check(spec, steps):
        try:
            return {c for c, _ in Case(seed, a, b, work, json.loads(json.dumps(spec)), steps).run()["failures"]}
        except Exception:
            return set()
    wanted = check(spec, steps)
    if not wanted:
        return spec, steps
    still = lambda sp, st: bool(check(sp, st) & wanted)

    def fewer(items, test):
        i = len(items) - 1
        while i >= 0:
            less = items[:i] + items[i + 1:]
            if test(less):
                items = less
            i -= 1
        return items
    steps = fewer(steps, lambda st: still(spec, st))
    for i, s in enumerate(steps):
        for k in ("edit", "before", "during", "between", "twice", "stale"):
            if s.get(k) and still(spec, steps[:i] + [{**s, k: None}] + steps[i + 1:]):
                s = steps[i] = {**s, k: None}
    for k, v in dict(forget=False, second=None, one_op=False, conflict=None, merge=None, split_bookmark=None, immutable=None, trunk=None, tags=[], bookmarks=[], pending=[],
                     name="repo", colocate=False).items():
        if spec[k] != v and still({**spec, k: v}, steps):
            spec = {**spec, k: v}

    def without(commits):
        """Children of a dropped change get its parents."""
        kept, gone = {c["id"] for c in commits}, {c["id"]: c["parents"] for c in spec["commits"]}

        def lift(ps):
            return list(dict.fromkeys(q for p in ps for q in ([p] if p in kept else lift(gone[p]))))
        return {**spec, "commits": [{**c, "parents": lift(c["parents"])} for c in commits]}
    commits = fewer(spec["commits"], lambda cs: bool(cs) and still(without(cs), steps))
    return without(commits), steps


def describe(spec, steps):
    lines = [f"repository {spec['name']!r}, {'colocated' if spec['colocate'] else 'not colocated'}, @ {spec['wc']}"]
    lines += [f"  change {c['id']} {genrepo.change_id(c.get('change', c['id']))[:8]} on {c['parents'] or 'root'}: {[k for k, _ in c['edits']] or 'empty'} {short(c['desc'][:60])}" for c in spec["commits"]]
    lines += [f"  {k}: {spec[k]}" for k in ("bookmarks", "tags", "trunk", "immutable", "conflict", "merge", "split_bookmark", "second", "one_op", "pending") if spec[k]]
    return "\n".join(lines + ["steps: " + ", ".join(s["kind"] + "".join(f" {k}={v}" for k, v in s.items() if v and k not in ("kind", "seed", "read_only")) for s in steps)])


def show_stats(stats, cases):
    for head, title in (("has ", "Repositories with"), ("read ", "Reads"), ("squashed files: ", "Squashed files"), ("chose ", "Choices"), ("applied: ", "Applied"), ("applied again: ", "Applied a second time"),
                        ("not applied: ", "Prepared, then not applied"), ("refused in ", "Refused")):
        found = sorted(((k[len(head):], n) for k, n in stats.items() if k.startswith(head)), key=lambda x: -x[1])
        print(f"{title}:" + ("\n  " if head == "refused in " else " ") + ("\n  " if head == "refused in " else ", ").join(f"{k} {n}" for k, n in found))
        stats = {k: n for k, n in stats.items() if not k.startswith(head)}
    print("Other: " + ", ".join(f"{k} {n}" for k, n in sorted(stats.items())))


def campaign(pool, a, b, seeds, work, out=None, stop=False):
    """Run the seeds. Returns (results, statistics); with stop, ends at the first failure."""
    results, stats = [], collections.Counter()
    for r in pool.imap_unordered(one, [(s, a, b, work) for s in seeds]):
        results.append(r)
        stats.update(r["stats"])
        if out:
            print(json.dumps(r), file=out, flush=True)
        if r["failures"] and stop:
            break
        if r["failures"]:
            print(f"seed {r['seed']}: " + "; ".join(f"[{c}] {w}" for c, w in r["failures"][:2])[:4000], flush=True)
        elif not stop and len(results) % 100 == 0:
            print(f"{len(results)} cases", file=sys.stderr, flush=True)
    return results, stats


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--a", default="ts")
    p.add_argument("--b", default="blood")
    p.add_argument("--cases", type=int, default=1000)
    p.add_argument("--seed", type=int, default=0, help="the first seed")
    p.add_argument("--seeds", type=int, nargs="+", help="run this bounded list instead of a range")
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--guards", action="store_true", help="visibility (0–143), directed rewrites (144–167), three-parent merges (168–174 only)")
    p.add_argument("--replay", type=int, metavar="SEED")
    p.add_argument("--shrink", action="store_true", help="reduce the failing case (with --replay, or the first failure found)")
    p.add_argument("--keep", action="store_true", help="with --replay: leave the repositories")
    p.add_argument("--out", help="write one JSON line per case")
    p.add_argument("--faults", nargs="*", metavar="FAULT", help="run the original against copies with planted faults, all by default")
    p.add_argument("--descriptions", action="store_true", help="only the test that a squash without a new description keeps the destination's")
    p.add_argument("--lookup", choices=LOOKUP_CASES, help="inject an error or duplicate records in a --copies review")
    p.add_argument("--copies", action="store_true", help="copies and renames onto absent paths or existing conflicts, including sparse workspaces")
    p.add_argument("--squashes", action="store_true", help="mostly squashes, with every kind of description")
    p.add_argument("--ignore", action="append", default=[], metavar="CHECK", help="switch a check off, to see that the others don't depend on it")
    o = p.parse_args()
    if o.guards and (o.copies or o.squashes or o.shrink or o.descriptions or o.faults is not None):
        p.error("--guards is a separate local case generator")
    if not 1 <= o.jobs <= 3:
        p.error("use one to three workers")
    os.environ["DT_GUARDS"] = "1" if o.guards else ""
    IGNORED.update(o.ignore)
    os.environ["DT_IGNORE"] = " ".join(IGNORED)
    if o.lookup and (not o.copies or not o.b.startswith("blood")):
        p.error("--lookup needs --copies and a port for --b")
    os.environ["DT_LOOKUP"] = o.lookup or ""
    if o.squashes and o.copies:
        p.error("choose --copies or --squashes")
    os.environ["DT_COPIES"] = "1" if o.copies else ""
    os.environ["DT_SQUASHES"] = "1" if o.squashes else ""
    if any(x.startswith("blood") for x in (o.a, o.b)) and o.faults is None and "BLOOD_PROBE" not in os.environ:
        p.error("set BLOOD_PROBE to the port's probe program")
    work = Path(os.environ.get("TMPDIR", "/var/tmp")) / f"difftest-{os.getpid()}"
    (work / "shim").mkdir(parents=True)
    (work / "shim/jj").write_text(SHIM)
    (work / "shim/jj").chmod(0o755)
    (work / "shim/faulty.py").write_text(FAULTY)
    (work / "shim/lookup.py").write_text(LOOKUP)
    started, failed = time.time(), False
    seeds = o.seeds or range(o.seed, o.seed + o.cases)
    try:
        if o.descriptions:
            failed = keeps_descriptions((o.a, o.b), work)
        elif o.faults is not None:
            for name in o.faults or [*FAULTS, *(PORT_FAULTS if "BLOOD_PROBE" in os.environ else [])]:
                os.environ["DT_COPIES"] = "1" if o.copies or name == "restored-on-existing" else ""
                with multiprocessing.Pool(o.jobs) as pool:
                    results, _ = campaign(pool, "ts", f"{'blood' if name in PORT_FAULTS else 'ts'}:{name}", seeds, work, stop=True)
                hit = next((r for r in results if r["failures"]), None)
                failed |= hit is None or hit["failures"][0][0] == "tester"
                print(f"{name}: " + (f"caught after {len(results)} cases, seed {hit['seed']}, by {', '.join(dict.fromkeys(c for c, _ in hit['failures']))}: {hit['failures'][0][1][-1500 if hit['failures'][0][0] == 'tester' else 0:][:1500 if hit['failures'][0][0] == 'tester' else 220]!r}"
                                     if hit else f"NOT CAUGHT in {len(results)} cases"), flush=True)
        elif o.replay is not None:
            seed, spec, steps = o.replay, None, None
            if o.shrink:
                spec, steps = shrink(seed, o.a, o.b, work)
            case = Case(seed, o.a, o.b, work, spec, steps, verbose=True)
            print(describe(case.spec, case.steps))
            r = case.run(keep=o.keep)
            failed = bool(r["failures"])
            print("\n".join(f"[{c}] {w}" for c, w in r["failures"]) or "no difference")
            if o.keep:
                print(f"kept: {case.top} (a, b, and t for plain jj; built is the start)")
        else:
            out = open(o.out, "w") if o.out else None
            with multiprocessing.Pool(o.jobs) as pool:
                results, stats = campaign(pool, o.a, o.b, seeds, work, out)
            bad = sorted(r["seed"] for r in results if r["failures"])
            failed = bool(bad)
            show_stats(stats, len(results))
            print(f"{o.a} against {o.b}: {len(results)} cases, {len(bad)} with differences{': ' + ' '.join(map(str, bad[:20])) if bad else ''}; "
                  f"{time.time() - started:.0f} s, {sum(r['seconds'] for r in results) / max(1, len(results)):.1f} s a case")
            if bad and o.shrink:
                spec, steps = shrink(bad[0], o.a, o.b, work)
                print(describe(spec, steps))
                print("\n".join(f"[{c}] {w}" for c, w in Case(bad[0], o.a, o.b, work, spec, steps).run()["failures"]))
    finally:
        while not o.keep and work.exists():  # commands of an ended campaign may still be writing
            shutil.rmtree(work, ignore_errors=True)
            time.sleep(.2)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())