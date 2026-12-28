#!/usr/bin/env python3
"""What a preview leaves behind in .git and .jj, file by file: the port's probe, the original's (oracle.ts) and plain jj.

  BLOOD_PROBE=PROBE python3 -B bench/blood/preview_traces.py [--oracle FILE]

Every side gets the same copy of a repository, asks for one preview and stops. The state just before the preview and just after it are
compared over every file: new, changed, gone. Git objects and refs are compared by name between the sides; jj's operations and views by
number, since an operation holds the command line that made it. Plain jj runs `jj status`, then the documented command with
--no-integrate-operation. Exits 1 if the port leaves anything that neither of the others does.
"""
import argparse, hashlib, json, os, re, shutil, stat, subprocess, sys, tempfile
from collections import Counter
from pathlib import Path
import genrepo

HERE = Path(__file__).resolve().parent
JJ = shutil.which("jj")
KINDS = ["new", "edit", "describe", "abandon", "abandon-wc", "abandon-merge", "squash", "squash-files", "squash-wc", "rebase", "undo"]
OUTSIDE = {"operation": r"\.jj/repo/op_store/operations/\w+", "view": r"\.jj/repo/op_store/views/\w+", "index": r"\.jj/repo/index/.+"}


def files(repo):
    found = {}
    for base in (".git", ".jj"):
        for p in (repo / base).rglob("*"):
            s = p.lstat()
            if not stat.S_ISDIR(s.st_mode):
                data = os.readlink(p).encode() if stat.S_ISLNK(s.st_mode) else p.read_bytes()
                found[str(p.relative_to(repo))] = (hashlib.sha256(data).hexdigest(), stat.S_IMODE(s.st_mode))
    return found


def changes(old, new):
    """{(what, name)}, and jj's own bookkeeping as counts."""
    exact, counted = set(), Counter()
    for what, names in (("new", new.keys() - old.keys()), ("gone", old.keys() - new.keys()), ("changed", {n for n in old.keys() & new.keys() if old[n] != new[n]})):
        for name in names:
            kind = next((k for k, p in OUTSIDE.items() if re.fullmatch(p, name)), None)
            if kind:
                counted[f"{what} {kind}"] += 1
            else:
                exact.add((what, name))
    return exact, counted


def env(top, n):
    return {**os.environ, **genrepo.jj_env(top, n)}


def jj(top, repo, n, *args):
    r = subprocess.run([JJ, "--no-pager", "--color=never", *args], cwd=repo, env=env(top, n), capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"jj {args}: {r.stderr}")
    return r.stdout + r.stderr


def build(top, colocate):
    repo, n = top / "repo", [0]
    (top / "cfg").mkdir(parents=True)
    (top.parent / "config.toml").write_text(genrepo.CONFIG)

    def run(*args):
        n[0] += 1
        return jj(top, repo, n[0], *args)
    n[0] += 1
    subprocess.run([JJ, "git", "init", "--colocate" if colocate else "--no-colocate", str(repo)], env=env(top, 1), check=True, capture_output=True)

    def commit(name, **write):
        for f, text in write.items():
            (repo / f"{f}.txt").write_text(text)
        run("commit", "-m", f"rev {name}\n\ttab, trailing  \n\n")
    commit("base", a="1\n2\n3\n", b="b\n")
    commit("one", a="1 one\n2\n3\n", c="c\n")
    run("bookmark", "create", "mark", "-r", "@-")
    commit("two", b="b two\n", d="d\n")
    run("new", "subject(glob:'rev base*')")
    commit("side", e="e\n")
    run("new", "subject(glob:'rev two*')", "subject(glob:'rev side*')")
    commit("merge", f="f\n")
    (repo / "g.txt").write_text("g\n")
    run("describe", "-m", "rev work")
    return repo


class Side:
    def __init__(self, name, top, oracle):
        self.name, self.top, self.repo = name, top, top / "repo"
        self.proc = None
        if name != "jj":
            command = [os.environ["BLOOD_PROBE"]] if name.startswith("blood") else [shutil.which("bun"), str(oracle)]
            extra = {"JJ_EVOLVED_HELPER": os.environ.get("JJ_EVOLVED_HELPER_BIN", "off") if name.endswith("-helper") else "off"}
            self.proc = subprocess.Popen(command, cwd=self.repo, env={**env(top, 900), **extra}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            self.ask(op="open", path=str(self.repo))
            self.ask(op="snapshot", revset="all()", limit=100)
        else:
            jj(top, self.repo, 900, "status")

    def ask(self, **req):
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline())
        if "error" in reply:
            raise SystemExit(f"{self.name}: {req}: {reply['error']}")
        return reply

    def preview(self, kind, ids):
        w = lambda name: ids[name]
        req, args = {
            "new": (dict(kind="new", revision=w("one")), None),
            "edit": (dict(kind="edit", revision=w("one")), None),
            "describe": (dict(kind="describe", revision=w("one"), description="other\n"), None),
            "abandon": (dict(kind="abandon", revision=w("one")), ["abandon", w("one")]),
            "abandon-wc": (dict(kind="abandon", revision=w("work")), ["abandon", w("work")]),
            "abandon-merge": (dict(kind="abandon", revision=w("merge")), ["abandon", w("merge")]),
            "squash": (dict(kind="squash", revision=w("two"), destination=w("one"), files=[], description=None), ["squash", "--from", w("two"), "--into", w("one"), "-u"]),
            "squash-files": (dict(kind="squash", revision=w("two"), destination=w("one"), files=["d.txt"], description=None), ["squash", "--from", w("two"), "--into", w("one"), "-u", "root-file:\"d.txt\""]),
            "squash-wc": (dict(kind="squash", revision=w("work"), destination=w("side"), files=[], description=None), ["squash", "--from", w("work"), "--into", w("side"), "-u"]),
            "rebase": (dict(kind="rebase", revision=w("two"), destination=w("side"), target="onto", insertBefore=None, descendants=False), ["rebase", "-r", w("two"), "--onto", w("side")]),
            "undo": (dict(kind="undo"), ["op", "revert", "@", "--what", "repo"]),
        }[kind]
        if self.proc:
            self.ask(op="prepare", **req)
        else:
            jj(self.top, self.repo, 900, "status")
            if args:
                op = jj(self.top, self.repo, 900, "--ignore-working-copy", "op", "log", "--no-graph", "--limit", "1", "-T", "id")
                jj(self.top, self.repo, 900, "--at-op", op, "--no-integrate-operation", *[op if a == "@" and kind == "undo" else a for a in args])

    def close(self):
        if self.proc:
            self.proc.stdin.close()
            self.proc.wait(20)


def seen(top, repo):
    """What a user can see of a repository."""
    ask = lambda *a: jj(top, repo, 950, "--ignore-working-copy", *a)
    git = lambda *a: subprocess.run(["git", *a], cwd=repo, env=env(top, 950), capture_output=True, text=True).stdout
    return dict(ops=ask("op", "log", "--no-graph", "-T", 'id ++ "\\n"'), log=ask("log", "--no-graph", "-r", "all()", "-T", 'commit_id ++ " " ++ bookmarks ++ "\\n"'),
                heads=sorted(os.listdir(repo / ".jj/repo/op_heads/heads")), wc=hashlib.sha256((repo / ".jj/working_copy/checkout").read_bytes()).hexdigest(),
                refs=[r for r in git("for-each-ref").splitlines() if "refs/jj/keep/" not in r], head=git("rev-parse", "HEAD"),
                locks=[str(p.relative_to(repo)) for b in (".git", ".jj") for p in (repo / b).rglob("*.lock") if p.name.startswith("index")],
                disk={p.name: p.read_bytes() for p in repo.iterdir() if p.is_file()})


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--oracle", default=HERE / "oracle.ts")
    p.add_argument("--kinds", nargs="*", default=KINDS)
    o = p.parse_args()
    names, bad = ["jj", "ts", "blood", "blood-helper"], 0
    with tempfile.TemporaryDirectory(prefix="traces-") as work:
        for colocate in (True, False):
            base = Path(work) / ("c" if colocate else "n") / "base"
            base.parent.mkdir()
            repo = build(base, colocate)
            log = jj(base, repo, 800, "log", "--no-graph", "-r", "all()", "-T", 'commit_id ++ " " ++ description.first_line() ++ "\\n"')
            ids = {line.split()[2]: line.split()[0] for line in log.splitlines() if " rev " in line}
            for dirty in (False, True):
                for kind in o.kinds:
                    if dirty and kind == "undo":
                        continue
                    left, visible = {}, {}
                    for name in names:
                        top = Path(work) / ("c" if colocate else "n") / "x"  # the same path for every side
                        shutil.copytree(base, top, symlinks=True)
                        s = Side(name, top, o.oracle)
                        if dirty:
                            (top / "repo/g.txt").write_text("g edited\n")
                            now = dict(ids)
                            if kind.endswith("-wc"):  # the snapshot gives it a new commit, which has to be known
                                if s.proc:
                                    s.ask(op="snapshot", revset="all()", limit=100)
                                else:
                                    jj(top, top / "repo", 900, "status")
                                now["work"] = jj(top, top / "repo", 900, "--ignore-working-copy", "log", "--no-graph", "-r", "@", "-T", "commit_id")
                        old, before = files(top / "repo"), seen(top, top / "repo")
                        s.preview(kind, now if dirty else ids)
                        s.close()
                        left[name] = changes(old, files(top / "repo"))
                        after = seen(top, top / "repo")
                        visible[name] = sorted(k for k in before if before[k] != after[k])
                        shutil.rmtree(top)
                    title = f"{'colocated' if colocate else 'separate'}, {'edited' if dirty else 'clean'}, {kind}"
                    reference = left["jj"][0] | left["ts"][0]
                    for name in names[2:]:
                        extra = left[name][0] - reference
                        more = {k: v - max(left["jj"][1][k], left["ts"][1][k]) for k, v in left[name][1].items() if v > max(left["jj"][1][k], left["ts"][1][k])}
                        ok = not extra and not more and visible[name] == visible["ts"] and (dirty and not kind.endswith("-wc") or not visible[name])
                        bad += not ok
                        print(f"{'ok  ' if ok else 'MORE'} {title}, {name}" + ("" if ok else f": files {sorted(extra)}, bookkeeping {more}, visible {visible[name]} (ts {visible['ts']})"))
                    for name in names:
                        kinds = Counter(f"{w} " + (re.sub(r"[0-9a-f]{38,}", "ID", re.sub(r"objects/../[0-9a-f]{38}", "objects/ID", f))) for w, f in left[name][0])
                        print(f"       {name}: {dict(sorted((kinds + left[name][1]).items())) or 'nothing'}; visible: {visible[name] or 'nothing'}")
    print("the port leaves nothing that jj or the original doesn't" if not bad else f"{bad} previews left more")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())