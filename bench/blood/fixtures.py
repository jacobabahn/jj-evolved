#!/usr/bin/env python3
"""Deterministic fixture repositories for the jj terminal UI benchmarks.

CLI: python3 -B bench/blood/fixtures.py [--force] [NAME...]
Library: build(name) -> Path, copy(name, dest) -> Path, ENV, env(name).
"""
import os, re, shutil, subprocess, sys, time
from pathlib import Path

# On disk: /tmp may be held in memory, which would skew the memory figures. Everything here can be deleted.
ROOT = Path(os.environ.get("BENCH_WORK") or Path(os.environ.get("TMPDIR", "/var/tmp")) / "blood-verify")
FIX = ROOT / "fixtures"
XDG = ROOT / "xdg"
CONFIG = ROOT / "jj-config.toml"
NAMES = ["small", "rich", "large", "bigdiff", "empty", "config-revset", "files"]

CONFIG_TEXT = '''[user]
name = "Bench User"
email = "bench@example.com"

[ui]
editor = "true"

[fsmonitor]
backend = "none"

[signing]
behavior = "drop"
'''

ENV = {
    "JJ_CONFIG": str(CONFIG),
    "XDG_CONFIG_HOME": str(XDG / "config"),
    "XDG_STATE_HOME": str(XDG / "state"),
    "XDG_CACHE_HOME": str(XDG / "cache"),
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _ensure_root():
    for p in (ROOT, FIX, Path(ENV["XDG_CONFIG_HOME"]), Path(ENV["XDG_STATE_HOME"]), Path(ENV["XDG_CACHE_HOME"])):
        p.mkdir(parents=True, exist_ok=True)
    if not CONFIG.exists() or CONFIG.read_text(encoding="utf-8") != CONFIG_TEXT:
        CONFIG.write_text(CONFIG_TEXT, encoding="utf-8")


_ensure_root()


def env(name):
    return dict(ENV)


class Ctx:
    """Per-build jj runner; every command gets a fresh deterministic seed and timestamp."""

    def __init__(self, root):
        self.root = Path(root)
        self.n = 0

    def run(self, *args, cwd=None, check=True, extra=None, binary=False):
        self.n += 1
        sec = 1700000000 + self.n * 60
        ts = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(sec))
        e = {**os.environ, **ENV,
             "JJ_RANDOMNESS_SEED": str(self.n * 1000003 + 17),
             "JJ_TIMESTAMP": ts, "JJ_OP_TIMESTAMP": ts}
        if extra:
            e.update(extra)
        wd = Path(cwd) if cwd is not None else (self.root if self.root.exists() else ROOT)
        kw = {"cwd": str(wd), "env": e, "capture_output": True}
        if binary:
            kw["stdin"] = subprocess.DEVNULL
        else:
            kw.update(text=True, encoding="utf-8", errors="replace")
        p = subprocess.run(["jj", *map(str, args)], **kw)
        if check and p.returncode:
            err = p.stderr.decode("utf-8", "replace") if binary else p.stderr
            raise RuntimeError(f"jj {' '.join(map(str, args))} failed ({p.returncode}): {err.strip()}")
        return p

    def rev(self, expr, tmpl="commit_id"):
        return self.run("--ignore-working-copy", "log", "--no-graph", "--no-pager", "-r", expr, "-T", tmpl).stdout.strip()

    def op_id(self):
        return self.run("--ignore-working-copy", "op", "log", "--no-graph", "-n", "1", "-T", "id").stdout.strip()


def _git(args, cwd=None, input=None, check=True, env=None):
    e = {**os.environ, **ENV}
    if env:
        e.update(env)
    return subprocess.run(["git", *args], cwd=None if cwd is None else str(cwd), input=input,
                          env=e, capture_output=True, check=check)


class Stream:
    """git fast-import writer, same style as benchmarks/large-repo/gen.py."""

    def __init__(self, repo=None, git_dir=None):
        self.repo = repo
        self.mark = 0
        self.t = 1_500_000_000
        cmd = ["git"]
        if git_dir is not None:
            cmd += ["--git-dir", str(git_dir)]
        cmd += ["fast-import", "--quiet", "--done"]
        self.p = subprocess.Popen(cmd, cwd=None if repo is None else str(repo),
                                  env={**os.environ, **ENV}, stdin=subprocess.PIPE)

    def w(self, s):
        self.p.stdin.write(s.encode("utf-8") if isinstance(s, str) else s)

    def data(self, payload):
        b = payload.encode("utf-8") if isinstance(payload, str) else payload
        self.w(f"data {len(b)}\n")
        self.w(b)
        self.w("\n")

    @staticmethod
    def ref(x):
        return f":{x}" if isinstance(x, int) else str(x)

    def commit(self, ref, msg, parent=None, changes=(), deletes=(), parents=(), author="Bench Author <a@example.com>", ts=None):
        self.mark += 1
        m = self.mark
        if ts is None:
            self.t += 60
            ts = self.t
        self.w(f"commit {ref}\nmark :{m}\nauthor {author} {ts} +0000\ncommitter {author} {ts} +0000\n")
        self.data(msg)
        if parent is not None:
            self.w(f"from {self.ref(parent)}\n")
        for p in parents:
            self.w(f"merge {self.ref(p)}\n")
        for item in changes:
            path, content, *rest = item
            mode = rest[0] if rest else "100644"
            self.w(f"M {mode} inline {path}\n")
            self.data(content)
        for p in deletes:
            self.w(f"D {p}\n")
        self.w("\n")
        return m

    def done(self):
        self.w("done\n")
        self.p.stdin.close()
        if self.p.wait():
            raise RuntimeError("git fast-import failed")


def _write(root, rel, data):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        p.write_bytes(data)
    else:
        p.write_text(data, encoding="utf-8")


def _repo_size(p):
    total = 0
    for d, _, fs in os.walk(p):
        for f in fs:
            try:
                total += os.lstat(os.path.join(d, f)).st_size
            except FileNotFoundError:
                pass
    return total


def _build_small(ctx, path):
    path.mkdir(parents=True, exist_ok=True)
    ctx.run("git", "init", "--colocate", ".", cwd=path)
    app = []
    readme = ["# Small fixture", ""]
    notes = []
    for i in range(1, 13):
        app.append(f"export function step{i}(x: number): number {{ return x + {i}; }}")
        readme.append(f"- change {i:02d}")
        notes.append(f"note {i:02d}: fixture change")
        _write(path, "src/app.ts", "\n".join(app) + "\n")
        _write(path, "README.md", "\n".join(readme) + "\n")
        _write(path, "notes.txt", "\n".join(notes) + "\n")
        ctx.run("commit", "-m", f"change {i:02d}: update app, docs and notes")
    _write(path, "src/app.ts", "\n".join(app + ["// uncommitted working-copy edit"]) + "\n")
    ctx.run("status")
    ctx.run("bookmark", "create", "main", "-r", "@-")


def _build_config_revset(ctx, path):
    _build_small(ctx, path)
    ctx.run("config", "set", "--repo", "revsets.log", '"@ | ancestors(main, 3)"')


def _build_empty(ctx, path):
    path.mkdir(parents=True, exist_ok=True)
    ctx.run("git", "init", "--colocate", ".", cwd=path)


def _build_large(ctx, path):
    seed = ROOT / "tmp" / "large-seed.git"
    if seed.exists():
        shutil.rmtree(seed)
    seed.parent.mkdir(parents=True, exist_ok=True)
    _git(["init", "--bare", "-q", "-b", "main", str(seed)])
    nfiles, nlines = 1000, 24
    files = [f"src/d{i % 20:02d}/f{i:03d}.{'ts' if i % 5 else 'txt'}" for i in range(nfiles)]
    state = {p: [f"line {j:02d} of {p} initial value padding" for j in range(nlines)] for p in files}
    s = Stream(git_dir=seed)

    def render(lines):
        return "\n".join(lines) + "\n"

    def touch(path, uid, tag="payload"):
        lines = state[path]
        for k in range(5):
            li = (uid * 7 + k * 5) % nlines
            lines[li] = f"{tag} {uid} token {k} file {path} line {li} value padding"
        return render(lines)

    mark = s.commit("refs/heads/main", "base: 1000 files\n", None,
                    [(p, render(state[p])) for p in files])
    total = 1
    for b in range(200):
        block_start = mark
        side_path = files[(b * 137 + 11) % nfiles]
        side_lines = list(state[side_path])
        n_normal = 47 if b == 0 else 48
        for k in range(n_normal):
            total += 1
            p = files[(total * 37 + b * 11) % nfiles]
            content = touch(p, total)
            mark = s.commit("refs/heads/main", f"commit {total}\n", mark, [(p, content)])
        total += 1
        for k in range(5):
            li = (b * 7 + k * 5) % nlines
            side_lines[li] = f"side {b} token {k} file {side_path} line {li} value padding"
        side_content = render(side_lines)
        side_mark = s.commit("refs/jj-bench/side", f"side branch {b}\n", block_start, [(side_path, side_content)])
        total += 1
        merge_lines = list(side_lines)
        merge_lines[0] = f"merge resolution {b} token 0 file {side_path} line 0 value padding"
        merge_content = render(merge_lines)
        state[side_path] = merge_lines
        mark = s.commit("refs/heads/main", f"merge block {b}\n", mark, [(side_path, merge_content)], parents=[side_mark])
        assert total == (b + 1) * 50
    s.done()
    _git(["--git-dir", str(seed), "update-ref", "-d", "refs/jj-bench/side"])
    _git(["--git-dir", str(seed), "pack-refs", "--all"])
    if path.exists():
        shutil.rmtree(path)
    ctx.run("git", "clone", "--quiet", f"file://{seed}", str(path))
    shutil.rmtree(seed)
    ctx.run("config", "set", "--repo", "revsets.log", '"all()"', cwd=path)
    ctx.run("new", "main", cwd=path)
    _git(["pack-refs", "--all"], cwd=path)


def _build_bigdiff(ctx, path):
    seed = ROOT / "tmp" / "bigdiff-seed.git"
    if seed.exists():
        shutil.rmtree(seed)
    seed.parent.mkdir(parents=True, exist_ok=True)
    _git(["init", "--bare", "-q", "-b", "main", str(seed)])
    s = Stream(git_dir=seed)
    lines_n = 478
    files = [f"src/m{i:03d}.ts" for i in range(200)] + [f"docs/d{i:03d}.txt" for i in range(200)]

    def pad(line):
        return (line + " " * 50)[:50]

    def base_content(i, kind):
        return "".join(pad(f"{kind} {i:03d} line {ln:04d} alpha beta gamma") + "\n" for ln in range(lines_n))

    # Create the 400 big files in the base commit, then three small commits.
    s.commit("refs/heads/main", "base\n", None, [(p, base_content(i, "ts" if p.endswith(".ts") else "txt")) for i, p in enumerate(files)])
    for k in range(1, 4):
        p = f"small/before{k}.txt"
        s.commit("refs/heads/main", f"small before {k}\n", s.mark,
                 [(p, f"small before {k}\n")])
    big_changes = []
    for i, p in enumerate(files):
        kind = "ts" if p.endswith(".ts") else "txt"
        out = []
        for ln in range(lines_n):
            if ln % 5 == 0:
                out.append(pad(f"{kind} {i:03d} line {ln:04d} MODIFIED delta zeta") + "\n")
            else:
                out.append(pad(f"{kind} {i:03d} line {ln:04d} alpha beta gamma") + "\n")
        big_changes.append((p, "".join(out)))
    big_mark = s.commit("refs/heads/main", "case-bigdiff\n\nRewrite scattered lines in 400 files.\n", s.mark, big_changes)
    for k in range(4, 7):
        p = f"small/after{k}.txt"
        s.commit("refs/heads/main", f"small after {k}\n", s.mark,
                 [(p, f"small after {k}\n")])
    s.done()
    big_sha = _git(["--git-dir", str(seed), "rev-parse", "main~3"]).stdout.decode().strip()
    _git(["--git-dir", str(seed), "pack-refs", "--all"])
    if path.exists():
        shutil.rmtree(path)
    ctx.run("git", "clone", "--quiet", f"file://{seed}", str(path))
    shutil.rmtree(seed)
    ctx.run("config", "set", "--repo", "revsets.log", '"all()"', cwd=path)
    p = ctx.run("--ignore-working-copy", "--color=never", "diff", "--git", "-r", big_sha, cwd=path, binary=True)
    out = p.stdout
    n = len(out)
    assert 11_500_000 <= n <= 12_500_000, f"bigdiff size {n} outside 11.5-12.5 MB"
    assert out.count(b"diff --git ") == 400, "bigdiff file count != 400"
    body = [ln for ln in out.splitlines() if ln.startswith(b"-") and not ln.startswith(b"---")]
    assert len(body) > 400 * 50, "bigdiff lacks deletions"
    _git(["pack-refs", "--all"], cwd=path)


# jj 0.47 accepted all of these in descriptions, author names, file content and paths
# (including the embedded-newline name); nothing was refused. Its CLI normalizes a bare CR in
# commit descriptions/author names to LF, so the hostile desc/author commits are imported
# through git fast-import, which preserves the CR. File content and names keep CR under jj.
HOSTILE = ("\x1b]0;PWNED BEL\x07 \x1b[31m \x1b[2J \x1b[?1049l "
           "\x07 \x08 \u009b \u009d \r \x7f \u202e")
UNI = "中文 日本語 한국어 👨‍👩‍👧‍👦 🇯🇵 🇺🇳 e\u0301 a\u0308"


def _build_rich(ctx, path):
    path.mkdir(parents=True, exist_ok=True)
    ctx.run("git", "init", "--colocate", ".", cwd=path)
    base_files = {
        "src/app.ts": "export const base = 1;\n" * 1 + "".join(f"export const n{i} = {i};\n" for i in range(1, 10)),
        "README.md": "# Rich fixture\n\nA little of everything.\n",
        "notes.txt": "note one\nnote two\n",
        "rename-src.txt": "rename me unchanged\nsecond line\n",
        "rename-edit-src.txt": "rename me and edit\nline b\nline c\n",
        "copy-src.txt": "copy source content\nline two\nline three\n",
        "scripts/run.sh": "#!/bin/sh\necho run\n",
        "conflict.txt": "line one\nshared line\nline three\n",
        "hunks.txt": "".join(f"hunk base line {i:03d}\n" for i in range(500)),
    }
    for rel, txt in base_files.items():
        _write(path, rel, txt)
    ctx.run("commit", "-m", "base: project files")
    base_id = ctx.rev("@-")

    # Linear feature cases on the trunk.
    _write(path, "src/app.ts", base_files["src/app.ts"] + "// long subject change\n")
    long_subject = ("case-long-subject " + "lorem ipsum dolor sit amet " * 20)[:300]
    assert len(long_subject) == 300
    ctx.run("commit", "-m", long_subject)

    _write(path, "README.md", base_files["README.md"] + "long description line\n")
    desc = ["case-long-desc"] + [f"description line {i:02d} of forty total lines" for i in range(2, 41)]
    assert len(desc) == 40
    ctx.run("commit", "-m", "\n".join(desc))

    cjk_rel = f"cjk/笔记_👨‍👩‍👧‍👦_🇯🇵_e\u0301.txt"
    _write(path, cjk_rel, f"{UNI}\nsecond line {UNI}\n")
    ctx.run("commit", "-m", f"case-cjk {UNI}\n\n{UNI} {UNI}\n")
    ctx.run("metaedit", "--author", f"{UNI} <cjk@example.com>", "-r", "@-")

    os.rename(path / "rename-src.txt", path / "rename-dst.txt")
    ctx.run("commit", "-m", "case-rename")

    os.rename(path / "rename-edit-src.txt", path / "rename-edit-dst.txt")
    with open(path / "rename-edit-dst.txt", "a", encoding="utf-8") as f:
        f.write("line d added after rename\n")
    ctx.run("commit", "-m", "case-rename-edit")

    shutil.copyfile(path / "copy-src.txt", path / "copy-dst.txt")
    ctx.run("commit", "-m", "case-copy")

    os.chmod(path / "scripts/run.sh", 0o755)
    ctx.run("commit", "-m", "case-mode")

    os.symlink("README.md", path / "link-to-readme")
    ctx.run("commit", "-m", "case-symlink")

    blob = bytes(range(256)) * 8 + b"\x00\x01\xfe\xff binary payload"
    _write(path, "assets/blob.bin", blob)
    ctx.run("commit", "-m", "case-binary-add")
    _write(path, "assets/blob.bin", blob[:100] + b"\x00changed\x00" + blob[108:] + b"\x00tail")
    ctx.run("commit", "-m", "case-binary-mod")

    _write(path, "empty.txt", b"")
    ctx.run("commit", "-m", "case-empty-file")

    os.remove(path / "notes.txt")
    ctx.run("commit", "-m", "case-delete")

    _write(path, "no-newline-a.txt", b"no newline at end")
    _write(path, "no-newline-b.ts", b"export const x = 1; // no newline")
    ctx.run("commit", "-m", "case-no-newline")

    _write(path, "crlf.txt", b"first line\r\nsecond line\r\nthird line\r\n")
    ctx.run("commit", "-m", "case-crlf")

    _write(path, "tabs.ts", 'function tabbed() {\n\tif (true) {\n\t\treturn\t"tabbed";\n\t}\n}\n')
    ctx.run("commit", "-m", "case-tabs")

    _write(path, "long-line.txt", "A" * 5000 + "\n")
    ctx.run("commit", "-m", "case-long-line")

    hunk_lines = [f"hunk base line {i:03d}" for i in range(500)]
    for i in range(0, 500, 10):
        hunk_lines[i] = f"hunk modified line {i:03d} changed value"
    _write(path, "hunks.txt", "\n".join(hunk_lines) + "\n")
    ctx.run("commit", "-m", "case-many-hunks")

    parent = ctx.rev("@-")
    s = Stream(repo=path)
    s.commit("refs/heads/zz-hostile-desc", f"case-hostile-desc {HOSTILE}\n\n{HOSTILE} payload text\n", parent,
             [("hostile-desc-note.txt", "description payload\n")])
    s.done()
    desc_sha = _git(["rev-parse", "refs/heads/zz-hostile-desc"], cwd=path).stdout.decode().strip()
    s = Stream(repo=path)
    s.commit("refs/heads/zz-hostile-author", "case-hostile-author\n", desc_sha,
             [("hostile-author-note.txt", "author payload\n")],
             author=f"case-hostile-author {HOSTILE} <hostile@example.com>")
    s.done()
    author_sha = _git(["rev-parse", "refs/heads/zz-hostile-author"], cwd=path).stdout.decode().strip()
    ctx.run("git", "import")
    ctx.run("new", author_sha)
    ctx.run("bookmark", "forget", "zz-hostile-desc")
    ctx.run("bookmark", "forget", "zz-hostile-author")

    _write(path, "hostile-content.txt", f"{HOSTILE}\n{HOSTILE}\nplain tail with DEL \x7f\n")
    ctx.run("commit", "-m", "case-hostile-content")

    _write(path, "hostile-filename-" + HOSTILE + ".txt", "filename payload\n")
    ctx.run("commit", "-m", "case-hostile-filename")

    _write(path, "newline\nname-" + HOSTILE + ".txt", "newline filename payload\n")
    ctx.run("commit", "-m", "case-hostile-filename-newline")

    # Empty description has no subject word, so bookmark it for tests.
    _write(path, "empty-desc-note.txt", "commit with an empty description\n")
    ctx.run("commit", "-m", "")
    ctx.run("bookmark", "create", "case-empty-desc", "-r", "@-")

    ctx.run("commit", "-m", "case-empty-change")

    _write(path, "tagged.txt", "tagged commit\n")
    ctx.run("commit", "-m", "case-tags")
    tags_id = ctx.rev("@-")
    ctx.run("tag", "set", "v1.0", "-r", tags_id)
    ctx.run("tag", "set", "release-two", "-r", tags_id)
    trunk_tip = tags_id
    ctx.run("bookmark", "create", "feature/rich", "-r", trunk_tip)

    # Wide graph: six side branches from base, plus the two/three-parent merges.
    side_ids = []
    for i in range(12):
        ctx.run("new", base_id)
        _write(path, f"branches/side{i}.txt", f"side branch {i}\n")
        ctx.run("commit", "-m", f"case-side-branch-{i}")
        sid = ctx.rev("@-")
        ctx.run("bookmark", "create", f"side/b{i}", "-r", sid)
        side_ids.append(sid)

    ctx.run("new", side_ids[0], side_ids[1])
    _write(path, "merge/two.txt", "two-parent merge marker\n")
    ctx.run("commit", "-m", "case-merge-two")
    merge_two = ctx.rev("@-")
    ctx.run("bookmark", "create", "merge/two", "-r", merge_two)

    ctx.run("new", side_ids[2], side_ids[3], side_ids[4])
    _write(path, "merge/three.txt", "three-parent merge marker\n")
    ctx.run("commit", "-m", "case-merge-three")
    merge_three = ctx.rev("@-")
    ctx.run("bookmark", "create", "merge/three", "-r", merge_three)

    # Five side-branch tips in one merge: forces at least six graph columns.
    ctx.run("new", *side_ids[5:10])
    _write(path, "merge/five.txt", "five-parent merge marker\n")
    ctx.run("commit", "-m", "case-merge-five")
    merge_five = ctx.rev("@-")
    ctx.run("bookmark", "create", "merge/five", "-r", merge_five)

    # Conflicted change and a descendant that keeps the conflict.
    ctx.run("new", base_id)
    _write(path, "conflict.txt", "line one\nLEFT side\nline three\n")
    ctx.run("commit", "-m", "case-conflict-left")
    left_id = ctx.rev("@-")
    ctx.run("new", base_id)
    _write(path, "conflict.txt", "line one\nRIGHT side\nline three\n")
    ctx.run("commit", "-m", "case-conflict-right")
    right_id = ctx.rev("@-")
    ctx.run("new", left_id, right_id)
    _write(path, "conflict-merge-note.txt", "manual change on conflicted merge\n")
    ctx.run("commit", "-m", "case-conflict")
    conflict_id = ctx.rev("@-")
    ctx.run("new", conflict_id)
    _write(path, "conflict-child.txt", "descendant of conflicted merge\n")
    ctx.run("commit", "-m", "case-conflict-child")
    conflict_child = ctx.rev("@-")
    ctx.run("bookmark", "create", "conflict-branch", "-r", conflict_child)

    # Divergent change: two concurrent rewrites of one commit, then integrate both.
    ctx.run("new", base_id)
    _write(path, "divergent.txt", "base divergent content\n")
    ctx.run("commit", "-m", "case-divergent")
    div_id = ctx.rev("@-")
    ctx.run("new", trunk_tip)
    ctx.run("bookmark", "create", "main", "-r", trunk_tip)
    op_before = ctx.op_id()
    ctx.run("describe", "-m", "case-divergent-A", div_id)
    p = ctx.run("--at-op", op_before, "--no-integrate-operation", "describe", "-m", "case-divergent-B", div_id)
    text = (p.stdout or "") + (p.stderr or "")
    m = re.search(r"requested:\s*([0-9a-f]+)", text)
    if not m:
        raise RuntimeError(f"could not parse uncommitted operation id: {text}")
    ctx.run("op", "integrate", m.group(1))

    # Remote: ahead bookmark, remote-only bookmark, conflicted bookmark.
    remote = FIX / "rich-remote.git"
    if remote.exists():
        shutil.rmtree(remote)
    _git(["init", "--bare", "-q", "-b", "main", str(remote)])
    ctx.run("git", "remote", "add", "origin", str(remote))
    ctx.run("git", "push", "--remote", "origin", "--bookmark", "main")

    ctx.run("new", trunk_tip)
    _write(path, "remote/ahead.txt", "remote ahead base\n")
    ctx.run("commit", "-m", "case-remote-ahead")
    ahead_r = ctx.rev("@-")
    ctx.run("bookmark", "create", "ahead", "-r", ahead_r)
    ctx.run("git", "push", "--remote", "origin", "--bookmark", "ahead")
    ctx.run("new", ahead_r)
    _write(path, "remote/ahead-local.txt", "local commit ahead of remote\n")
    ctx.run("commit", "-m", "case-ahead-local")
    ahead_l = ctx.rev("@-")
    ctx.run("bookmark", "set", "ahead", "-r", ahead_l)

    c1 = trunk_tip
    ctx.run("bookmark", "create", "conflict-bm", "-r", c1)
    ctx.run("git", "push", "--remote", "origin", "--bookmark", "conflict-bm")
    ctx.run("new", c1)
    _write(path, "remote/conflict-local.txt", "local conflicted bookmark target\n")
    ctx.run("commit", "-m", "case-conflicted-bookmark-local")
    c2 = ctx.rev("@-")
    ctx.run("bookmark", "set", "conflict-bm", "-r", c2)

    s = Stream(git_dir=remote)
    s.commit("refs/heads/only-remote", "case-only-remote\n\nBranch exists only on origin.\n", c1,
             [("remote/only-remote.txt", "remote only content\n")])
    s.commit("refs/heads/conflict-bm", "case-conflicted-bookmark-remote\n\nRemote side of conflicted bookmark.\n", c1,
             [("remote/conflict-remote.txt", "remote conflicted target\n")])
    s.done()
    ctx.run("git", "fetch", "--remote", "origin")
    ctx.run("config", "set", "--repo", "revsets.log", '"all()"')
    ctx.run("new", trunk_tip)


# Names that a pattern, a revset or a shell would read as something else.
ODD_NAMES = ["glob *.txt", "glob a.txt", 'quote "x" \\ y.txt', "a|b & ~c().txt", "-dash.txt", "root:all.txt", "漢字 😀 é.txt", "ctl\x1b[31m\x07.txt", "deep/" + "directory/" * 12 + "end of a long path.txt"]


def _build_files(ctx, path):
    """Changes for the changed-files browser: every status, odd names, many files, an empty change, a merge and a fork."""
    path.mkdir(parents=True, exist_ok=True)
    ctx.run("git", "init", "--colocate", ".", cwd=path)
    lines = lambda name, n=12: "".join(f"{name} line {i:02d}\n" for i in range(1, n + 1))
    for name in ("edited.txt", "gone.txt", "moved from.txt", "copied.txt", "other.txt", "glob a.txt"):
        _write(path, name, lines(name))
    ctx.run("commit", "-m", "files: base")
    base = ctx.rev("@-")
    _write(path, "edited.txt", lines("edited.txt").replace("line 06", "line six"))
    os.remove(path / "gone.txt")
    os.rename(path / "moved from.txt", path / "moved to.txt")
    _write(path, "moved to.txt", lines("moved from.txt") + "one more\n")
    _write(path, "copied to.txt", lines("copied.txt"))
    _write(path, "New.TXT", lines("New.TXT", 150))
    for name in ODD_NAMES:
        _write(path, name, lines("odd", 14))
    ctx.run("commit", "-m", "files: every kind\n\nA body with a second paragraph.\n\n- and a list\n")
    kinds = ctx.rev("@-")
    ctx.run("bookmark", "create", "odd/name-1", "-r", "@-")
    ctx.run("tag", "set", "v-1.0", "-r", "@-")
    for i in range(1, 61):
        _write(path, f"many/file{i:02d}.txt", f"file {i}\n")
    ctx.run("commit", "-m", "files: sixty")
    ctx.run("commit", "-m", "files: none")
    ctx.run("bookmark", "create", "tip", "-r", "@-")
    tip = ctx.rev("@-")
    ctx.run("new", kinds)
    _write(path, "edited.txt", lines("edited.txt").replace("line 06", "line 6"))
    ctx.run("commit", "-m", "files: fork")
    fork = ctx.rev("@-")
    ctx.run("new", tip, fork, "-m", "files: merge")
    ctx.run("new", base, "-m", "")
    ctx.run("new", ctx.rev('subject("files: merge")'))
    _write(path, "work.txt", "in the working copy\n")
    ctx.run("status")
    ctx.run("config", "set", "--repo", "revsets.log", '"all()"')

BUILDERS = {
    "small": _build_small,
    "rich": _build_rich,
    "large": _build_large,
    "bigdiff": _build_bigdiff,
    "empty": _build_empty,
    "config-revset": _build_config_revset,
    "files": _build_files,
}


def build(name, force=False):
    if name not in BUILDERS:
        raise ValueError(f"unknown fixture {name!r}")
    _ensure_root()
    dest = FIX / name
    marker = FIX / f"{name}.complete"
    if marker.exists() and not force:
        return dest
    if marker.exists():
        marker.unlink()
    if dest.exists():
        shutil.rmtree(dest)
    if name == "rich":
        remote = FIX / "rich-remote.git"
        if remote.exists():
            shutil.rmtree(remote)
    ctx = Ctx(dest)
    try:
        BUILDERS[name](ctx, dest)
    except Exception:
        if marker.exists():
            marker.unlink()
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        raise
    marker.write_text("complete\n", encoding="utf-8")
    return dest


def copy(name, dest):
    src = build(name)
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-a", "--reflink=auto", str(src) + "/.", str(dest)], check=True)
    return dest


def main(argv):
    force = "--force" in argv
    names = [a for a in argv if not a.startswith("-")]
    if not names:
        names = list(NAMES)
    for n in names:
        t = time.time()
        p = build(n, force=force)
        sz = _repo_size(p) / 1e6
        print(f"{n}: {p} ({sz:.1f} MB) in {time.time() - t:.1f}s", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
