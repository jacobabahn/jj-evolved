"""Small random repositories for difftest.py. One integer seed fixes everything.

spec(seed) -> a plain description that can be shrunk; build(spec, top) makes it at top/<name>; copy(src, dst) clones it.
History is written as Git objects directly and imported by one jj command, since each jj write costs about 0.15 s of fsync.
"""
import hashlib, os, random, shutil, subprocess, time, zlib
from pathlib import Path

CONFIG = '''[user]
name = "Dité User"
email = "user@example.com"
[operation]
hostname = "host"
username = "user"
[ui]
editor = "false"
paginate = "never"
[fsmonitor]
backend = "none"
[signing]
behavior = "drop"
[revset-aliases]
wip = 'description("change")'
'f(x)' = 'x & mutable()'
'''
T0 = 1_700_000_000
TEXT = ["a.txt", "b.txt", "src/c.ts", "it's \"q\".txt", "sp ace/*[x]?{y}.md", "ünï 文.txt", "run.sh", "-dash", "--into", 'glob:"*.txt"', "~a|b & all()", "tab\there", '"quoted".md']
DESCS = ["fix: plain subject", "subject\n\nbody line one\nbody line two", "中文 👨‍👩‍👧 e\u0301 \u202e rtl", "esc \x1b[31mred\x1b[0m \x07bell \x08 del\x7f",
         "tab\tand\r\ncrlf\r\n", "  leading space", "trailing \n\n\n", "it's \"quoted\" $HOME `id` \\n %s", "--flag like", "@ ○ ◆ × ● ↳ ! conflict [x]",
         "long " + "word " * 60, "c1 \x9b31m \x9d0;t\x9c", "\n\nblank first line", "[1,\"json\"]", "● ", "- a list\n- of items\n",
         "ends with a newline\n", "body\n\nends with spaces  \t\n \n", "\tstarts with a tab\r\n\x01\x7f\r\n",
         "Nothing changed.", "says Nothing changed. in its subject\n\nand a body\n"]
AUTHORS = ["Ann <ann@example.com>", "Bö 文 <b@example.com>", "No Mail <>"]
GIT_NAMES = ["main", "feature/one", "it's", 'q"uote', "ünï", "a,b", "x|y", "all()", "-dash", "@home"]
JJ_NAMES = ["with space", "star*?[", "quote\" 'mix", "back\\slash", "tab\there", "exact:name"]  # Git refuses most of these


def change_id(n):
    return "".join("zyxwvutsrqponmlk"[int(c, 16)] for c in hashlib.sha1(b"change %d" % n).hexdigest()[:32])


def spec(seed):
    r = random.Random(f"repo {seed}")
    has = lambda p: r.random() < p
    s = dict(seed=seed, name=r.choice(["repo"] * 6 + ["re po", "ünï 'q\" repo", " both "]), colocate=has(.5), commits=[], bookmarks=[], tags=[],
             trunk=None, immutable=None, conflict=None, merge=None, split_bookmark=None, forget=has(.6), second=None, open="main", one_op=has(.05),
             pending=[], wc=None)
    fresh, big = has(.02), has(.03)
    n = 0 if fresh else r.randint(45, 70) if big else r.choice([3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 17, 21, 25])
    linear, merging = r.choice([.95, .8, .5, .2]), r.choice([0, .1, .1, .3])
    if big:
        linear, merging = .97, .02
    ids = []
    while len(ids) < n:
        i = len(ids)
        if i and i + 5 < n and has(.03):  # criss-cross: two merges of the same two sides, merged again
            base = r.choice(ids)
            for parents in ([base], [base], [i, i + 1], [i + 1, i], [i + 2, i + 3]):
                s["commits"].append(dict(id=len(ids), parents=parents, edits=edits(r), desc=desc(r), author=r.choice(AUTHORS)))
                ids.append(len(ids))
            s["crisscross"] = True
            continue
        if not i or has(.02):
            parents = []
        elif i > 2 and has(merging):
            parents = r.sample(ids[-8:], min(len(ids[-8:]), r.choice([2, 2, 2, 3])))
        else:
            parents = [ids[-1] if has(linear) else r.choice(ids[-6:])]
        s["commits"].append(dict(id=i, parents=parents, edits=edits(r) if i else [], desc=desc(r), author=r.choice(AUTHORS)))
        ids.append(i)
    if not n:
        s["pending"] = pending(r) if has(.7) else []
        return s
    for _ in range(r.choice([0, 0, 1, 1, 2, 3])):
        s["bookmarks"].append((r.choice(GIT_NAMES), r.choice(ids)))
    if s["bookmarks"] and has(.4):  # several on one change
        s["bookmarks"].append((r.choice(GIT_NAMES), s["bookmarks"][0][1]))
    if has(.2):
        s["bookmarks"] += [(name, r.choice(ids)) for name in r.sample(JJ_NAMES, 2)]
    s["bookmarks"] = list(dict(s["bookmarks"]).items())
    if has(.15):
        s["tags"] = [(r.choice(["v1.0", "rel/ø", "t'q"]), r.choice(ids[:max(1, n // 2)]))]
    if has(.25):
        s["trunk"] = r.choice(ids[:max(1, n // 2)])
    s["track"] = has(.6)
    if has(.15):
        s["immutable"] = r.choice(["none"] + ids[:max(1, n // 2)])
    if has(.12) and n > 2:  # the second gets the first's change ID
        s["divergent"] = r.sample(ids, 2)
        s["commits"][s["divergent"][1]]["change"] = s["divergent"][0]
    if has(.35) and n > 2:
        s["conflict"] = r.sample(ids, 2)
    if has(.15) and n > 2:
        s["merge"] = r.sample(ids, 2)
    if has(.05) and n > 2:
        s["split_bookmark"] = r.sample(ids, 2)
    s["wc"] = r.choice([("new", [ids[-1]])] * 3 + [("new", [r.choice(ids)])] * 2 + [("edit", [r.choice(ids)])] * 3 + [("new", r.sample(ids, 2))])
    if has(.12):
        s["second"], s["open"] = r.choice(ids), r.choice(["main", "ws2"])
    if has(.35):
        s["pending"] = pending(r)
    return s



GUARD_KINDS = ("new", "edit", "describe", "abandon", "squash", "rebase")
GUARD_ROLES = ("merge source", "merge destination", "divergent", "one visible", "root", "immutable",
               "head ancestor", "workspace ancestor", "other workspace", "between merges", "merge second", "working copy")


# Additional seeds after both original 72-case cycles. (kind, label, source, destination).
# All target individual revisions. In particular a descendant is legal for --revisions, not --source.
DIRECTED = (
    ("new", "discard empty @", 6, None),
    ("edit", "discard empty @", 6, None),
    ("describe", "ancestor of @", 3, None),
    ("abandon", "ancestor with descendants", 1, None),
    ("rebase", "child destination", 3, 4),
    ("rebase", "distant descendant destination", 1, 4),
    ("squash", "child destination", 3, 4),
    ("squash", "distant descendant destination", 1, 4),
    ("squash", "parent destination", 4, 3),
    ("squash", "ancestor destination", 4, 1),
    ("rebase", "merge destination below source", 2, 3),
    ("squash", "merge destination below source", 2, 3),
    ("new", "merge parent", 3, None),
    ("edit", "merge with two parents", 3, None),
    ("describe", "duplicate change ID", 5, None),
    ("abandon", "duplicate change ID", 11, None),
    ("edit", "duplicate change ID", 11, None),
    ("new", "duplicate change ID", 5, None),
    ("describe", "literal message", 4, None),
    ("squash", "literal message and path", 6, 5),
    ("rebase", "working copy destination", 3, "@"),
    ("squash", "working copy destination", 3, "@"),
    ("abandon", "merge with descendants", 3, None),
    ("describe", "parent of @", 4, None),
)
DIRECTED_START = 2 * len(GUARD_KINDS) * len(GUARD_ROLES)
GUARD_LITERAL = "exactly(" + "a" * 40 + " & ::visible_heads(), 1) --config=jje.write=123456789"


# Only these seven seeds use three parents. Commit 11 is on an unrelated line.
THREE_PARENT = {
    168: ("rebase", "three-parent source", 10, 11),
    169: ("rebase", "three-parent destination", 11, 10),
    170: ("squash", "three-parent source", 10, 11),
    171: ("squash", "three-parent destination", 11, 10),
    172: ("abandon", "one parent of three", 8, None),
    173: ("new", "child of three-parent merge", 10, None),
    174: ("describe", "three-parent merge", 10, None),
}


def guard_plan(seed):
    if seed in THREE_PARENT:
        kind, role, source, dest = THREE_PARENT[seed]
        return dict(kind=kind, role=role, source=source, dest=dest, three_parent=True)
    if seed >= DIRECTED_START:
        kind, role, source, dest = DIRECTED[(seed - DIRECTED_START) % len(DIRECTED)]
        return dict(kind=kind, role=role, source=source, dest=dest)
    return dict(kind=GUARD_KINDS[seed % len(GUARD_KINDS)], role=GUARD_ROLES[seed // len(GUARD_KINDS) % len(GUARD_ROLES)])


def guard_spec(seed):
    """Local-only cases. Every block exercises all six commands with the same operand roles.
    The sides of the two merges are disjoint. 5 is visible only via 6, and 7 only via ws2's @.
    11 can be another version of 5, either visible alongside it or abandoned before the test."""
    r = random.Random(f"visibility {seed}")
    plan = guard_plan(seed)
    role = plan["role"]
    parents = [[], [0], [0], [1, 2], [3], [0], [5], [0], [0], [0], [8, 9], [0]]
    if plan.get("three_parent"):
        parents[10] = [8, 9, 5]
    commits = []
    for i, ps in enumerate(parents):
        if len(ps) == 2:
            r.shuffle(ps)
        files = {f"branch-{j}": ("100644", f"line {j}\n") for j in ps}
        if "source" in plan:
            # Disjoint additions keep the intended graph rewrite separate from conflict handling.
            files = {name: data for parent in ps for name, data in commits[parent]["files"].items()}
            if role == "literal message and path" and i == 6:
                files[GUARD_LITERAL] = ("100644", GUARD_LITERAL + "\n")
        files["common"] = ("100644", "common\n")
        files[f"change {i}"] = (r.choice(["100644", "100755"]), f"{r.getrandbits(64)}\n")
        commits.append(dict(id=i, parents=ps, edits=[], desc=f"change {i} · {r.randrange(100000)}\n",
                            author=r.choice(AUTHORS[:2]), files=files))
    if role in ("divergent", "one visible", "duplicate change ID"):
        commits[11]["change"] = 5
    return dict(seed=seed, name=r.choice(["repo", "local space", "ünï"]), colocate=bool(r.getrandbits(1)),
                commits=commits, bookmarks=[], tags=[], trunk=None, immutable=5 if role == "immutable" else "none",
                conflict=None, merge=None, split_bookmark=None, forget=True, second=7, open="main", one_op=False,
                pending=[], wc=("new", [4]), guard=plan)


def copy_spec(seed):
    """A merge whose left side removed targets. Dropping that side exposes the right side's copies.
    A right-side edit makes an existing conflict; an unchanged target is absent until restored."""
    r = random.Random(f"copies {seed}")
    kind = ("abandon", "undo", "squash")[seed % 3]
    rename = bool(seed // 3 % 2)
    shape = ("existing", "absent", "both")[seed // 6 % 3]
    sparse = ("all", "both", "source", "targets")[seed // 18 % 4]
    names = ["b.txt", "run.sh", 'it\'s "q".txt', "-dash", "glob:*.txt", "tab\there", "日本語", "sp ace_*[x]?{y}.md", '"quoted".md', "x\\y"]
    r.shuffle(names)
    multiplicity = 1 if shape != "both" else r.randint(2, 5)
    targets = ["to/" + n for n in names[:multiplicity]]
    existing = targets if shape == "existing" else [] if shape == "absent" else targets[:r.randrange(1, multiplicity)]
    source = "from/" + r.choice(names)
    mode = r.choice(["100644", "100755"])
    content = f"copy {r.getrandbits(64)}\n" * r.randint(3, 10)
    base = {p: (mode, "prior\n" if p in existing else content) for p in targets}
    if not rename:
        base[source] = (mode, content)
    right = {**base, **{p: (mode, content) for p in targets}}
    # jj looks for copies from modified sources. The right side keeps the source in that
    # case; dropping the left side changes its bytes too. For renames, the source goes.
    left = {source: (mode, content if rename else "unrelated before\n")}
    commits = [dict(id=i, parents=parents, edits=[], desc=f"side {i}\n", author=AUTHORS[0], files=files)
               for i, (parents, files) in enumerate([([], base), ([0], left), ([0], right), ([0], {**right, "anchor": ("100644", "stay\n")})])]
    return dict(seed=seed, name="repo", colocate=bool(r.getrandbits(1)), commits=commits, bookmarks=[], tags=[], trunk=None,
                immutable=None, conflict=None, merge=None, split_bookmark=None, forget=True, second=None, open="main",
                one_op=False, pending=[], wc=("new", [1, 2]), copies=dict(kind=kind, rename=rename, sparse=sparse,
                source=source, targets=targets, existing=existing, shape=shape))


def desc(r):
    return "" if r.random() < .12 else r.choice(DESCS) if r.random() < .35 else f"change {r.randrange(1000)}"


def edits(r):
    if r.random() < .12:
        return []
    return [(r.choices(["line", "add", "delete", "rename", "mode", "link", "binary"], [12, 3, 1, 1, 1, 1, 1])[0], r.randrange(1 << 30))
            for _ in range(r.choice([1, 1, 2, 3]))]


def pending(r):
    return [(kind, r.randrange(1 << 30)) for kind in r.choice([["line"], ["add"], ["delete"], ["line", "add", "delete"], ["mode"], ["link", "line"]])]


def base_tree():
    t = {p: ("100644", "".join(f"base {i}\n" for i in range(5)).encode()) for p in TEXT}
    t["bin.dat"] = ("100644", bytes(range(256)))
    t["link"] = ("120000", b"a.txt")
    return t


def edit(tree, kind, n):
    """Apply one edit to {path: (mode, bytes)}. Half of the line edits hit the same two lines, to make conflicts likely."""
    text = sorted(p for p, (m, b) in tree.items() if m != "120000" and b"\0" not in b)
    path = text[n % len(text)] if text else None
    if kind == "line" and text:
        path = "a.txt" if n % 2 and "a.txt" in tree else path
        mode, body = tree[path]
        lines = body.split(b"\n")
        lines[n // 7 % (2 if n % 4 < 3 else len(lines))] = b"edit %d" % (n % 99991)
        tree[path] = (mode, b"\n".join(lines))
    elif kind == "add":
        tree[f"new/{n % 5} f.txt"] = ("100644", b"added %d\n" % (n % 99991))
    elif kind == "delete" and len(tree) > 3 and path:
        del tree[path]
    elif kind == "rename" and path:
        tree[f"moved/{n % 7}-" + path.replace("/", "_")] = tree.pop(path)
    elif kind == "mode" and path:
        tree[path] = ("100644" if tree[path][0] == "100755" else "100755", tree[path][1])
    elif kind == "link":
        tree["link"] = ("120000", b"target %d" % (n % 3))
    elif kind == "binary":
        tree["bin.dat"] = ("100644", b"\0\xff\xfe" + n.to_bytes(4, "big"))


def merged(trees):
    """A plausible resolution: a side's line wins over a base line. jj may see the result as a clean or an edited merge."""
    out = dict(trees[0])
    for t in trees[1:]:
        for p, (mode, body) in t.items():
            if p in out and out[p][1] != body and mode != "120000":
                a, b = out[p][1].split(b"\n"), body.split(b"\n")
                out[p] = (mode, b"\n".join(y if x.startswith(b"base") else x for x, y in zip(a, b)) if len(a) == len(b) else body)
            else:
                out.setdefault(p, (mode, body))
    return out


class Objects:
    """Loose Git objects: enough to write a history, and to read one back without jj."""
    def __init__(self, git):
        self.dir = Path(git) / "objects"
        self.trees = {}

    def put(self, kind, body):
        data = b"%s %d\0" % (kind, len(body)) + body
        h = hashlib.sha1(data).hexdigest()
        p = self.dir / h[:2] / h[2:]
        if not p.exists():
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(zlib.compress(data, 1))
        return h

    def put_tree(self, files):
        entries, dirs = [], {}
        for path, item in files.items():
            head, _, rest = path.partition("/")
            if rest:
                dirs.setdefault(head, {})[rest] = item
            else:
                entries.append((head.encode(), item[0], self.put(b"blob", item[1])))
        entries += [(d.encode(), "40000", self.put_tree(sub)) for d, sub in dirs.items()]
        entries.sort(key=lambda e: e[0] + (b"/" if e[1] == "40000" else b""))
        return self.put(b"tree", b"".join(b"%s %s\0" % (m.encode(), n) + bytes.fromhex(h) for n, m, h in entries))

    def get(self, h):
        data = zlib.decompress((self.dir / h[:2] / h[2:]).read_bytes())
        assert hashlib.sha1(data).hexdigest() == h, f"damaged object {h}"
        return data[data.index(b"\0") + 1:]

    def files(self, tree, prefix=b""):
        """{path: (mode, blob ID)}, having read every blob."""
        if (tree, prefix) not in self.trees:
            out, body = {}, self.get(tree)
            while body:
                head, _, rest = body.partition(b"\0")
                mode, name = head.split(b" ", 1)
                h, body = rest[:20].hex(), rest[20:]
                if mode == b"40000":
                    out.update(self.files(h, prefix + name + b"/"))
                else:
                    self.get(h)
                    out[(prefix + name).decode("utf-8", "replace")] = (mode.decode(), h)
            self.trees[tree, prefix] = out
        return self.trees[tree, prefix]


def jj_env(top, n):
    """Everything jj 0.47 takes its randomness, clock and identity from. n numbers the action, so both sides agree."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(T0 + 10_000 + n * 60))
    return {"JJ_CONFIG": str(Path(top).parent / "config.toml"), "XDG_CONFIG_HOME": f"{top}/cfg", "XDG_STATE_HOME": f"{top}/state", "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1", "TZ": "UTC", "JJ_RANDOMNESS_SEED": str(n * 7919 + 5), "JJ_TIMESTAMP": stamp, "JJ_OP_TIMESTAMP": stamp}


def template(work, jj, colocate):
    """An empty repository, made once per run: jj git init alone takes 0.25 s."""
    top = Path(work) / f"empty-{'c' if colocate else 'n'}"
    if not top.exists():
        tmp = Path(f"{top}.{os.getpid()}")
        (tmp / "cfg").mkdir(parents=True)
        (tmp.parent / "config.toml").write_text(CONFIG)
        subprocess.run([jj, "git", "init", "--colocate" if colocate else "--no-colocate", str(tmp / "repo")],
                       env={**os.environ, **jj_env(tmp, 0)}, check=True, capture_output=True)
        try:
            tmp.rename(top)
        except OSError:
            shutil.rmtree(tmp)
    return top


def build(s, top, work, jj):
    """Make the repository. Returns {feature: count} of what it really contains."""
    top = Path(top)
    shutil.copytree(template(work, jj, s["colocate"]), top, symlinks=True)
    (top.parent / "config.toml").write_text(CONFIG)
    repo = top / s["name"]
    if s["name"] != "repo":
        (top / "repo").rename(repo)
    count = [100]

    def run(*args, ok=True):
        count[0] += 1
        p = subprocess.run([jj, *args], cwd=repo, env={**os.environ, **jj_env(top, count[0])}, capture_output=True, text=True, errors="replace")
        if ok and p.returncode:
            raise RuntimeError(f"seed {s['seed']}: jj {args}: {p.stderr}")
        return p
    git = repo / ".git" if s["colocate"] else repo / ".jj/repo/store/git"
    objects, ids, trees, by_id = Objects(git), {}, {}, {c["id"]: c for c in s["commits"]}
    feats = {}
    have = lambda *xs: all(x in ids for x in xs)
    for c in s["commits"]:
        ps = c["parents"]
        t = merged([trees[p] for p in ps]) if ps else base_tree()
        if "files" in c:
            t = {p: (m, b.encode()) for p, (m, b) in c["files"].items()}
        for e in c["edits"]:
            edit(t, *e)
            feats[f"file {e[0]}"] = 1
        trees[c["id"]] = t
        c.pop("change", None) if c.get("change") not in by_id else None
        text = "".join([f"tree {objects.put_tree(t)}\n", *(f"parent {ids[p]}\n" for p in ps), f"author {c['author']} {T0 + c['id'] * 60} +0000\n",
                        f"committer {c['author']} {T0 + c['id'] * 60} +0100\n", f"change-id {change_id(c.get('change', c['id']))}\n\n", c["desc"]])
        ids[c["id"]] = objects.put(b"commit", text.encode("utf-8", "surrogateescape"))
        for name, test in [("merge of 2", len(ps) == 2), ("merge of 3", len(ps) == 3), ("empty change", not c["edits"]), ("no description", not c["desc"].strip()),
                           ("multi-line description", "\n" in c["desc"].strip()), ("unicode description", not c["desc"].isascii()),
                           ("control characters", any(ord(x) < 32 and x not in "\n\t" or 126 < ord(x) < 160 for x in c["desc"]))]:
            feats[name] = feats.get(name, 0) or int(test)
    if ids:
        def ref(name, i):
            p = git / "refs" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(ids[i] + "\n")
        parents = {p for c in s["commits"] for p in c["parents"]}
        for i in ids:
            if i not in parents:
                ref(f"heads/tmp-{i}", i)
        in_git = [(n, i) for n, i in s["bookmarks"] if n in GIT_NAMES and have(i)]
        in_jj = [(n, i) for n, i in s["bookmarks"] if n not in GIT_NAMES and have(i)]
        for n, i in in_git:
            ref(f"heads/{n}", i)
        for n, i in s["tags"]:
            if have(i):
                ref(f"tags/{n}", i)
                feats["tag"] = 1
        if have(s["trunk"]):
            with open(git / "config", "a") as f:
                f.write('[remote "origin"]\n\turl = /nonexistent\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n')
            ref("remotes/origin/main", s["trunk"])
            feats["immutable by trunk"] = 1
        run("git", "import")
        if s["forget"]:  # the changes stay visible without a bookmark
            run("bookmark", "forget", "glob:tmp-*")
        if s.get("track") and have(s["trunk"]) and not run("bookmark", "track", "main", "--remote", "origin", ok=False).returncode:
            feats["tracked remote bookmark"] = 1
        for n, i in in_jj:
            run("bookmark", "create", "-r", ids[i], quote(n))
        feats["odd bookmark name"] = int(bool(in_jj) or any(not n.replace("/", "").isalpha() for n, _ in in_git))
        feats["bookmarks on one change"] = int(len({i for _, i in in_git + in_jj}) < len(in_git + in_jj))
        feats["bookmark"] = int(bool(in_git + in_jj) or not s["forget"])
        if s["split_bookmark"] and have(*s["split_bookmark"]):
            op = run("op", "log", "--ignore-working-copy", "--no-graph", "-n1", "-Tid").stdout
            for i in s["split_bookmark"]:
                run("--at-op", op, "bookmark", "create", "torn", "-r", ids[i])
            feats["conflicted bookmark"] = 1
        # The two that rewrite commits come last, so the IDs above still hold; "ok" may fail, e.g. onto a descendant.
        if s["merge"] and have(*s["merge"]) and not run("new", "--no-edit", "-m", "merge made by jj", *(ids[i] for i in s["merge"]), ok=False).returncode:
            feats["merge made by jj"] = 1
        if s["conflict"] and have(*s["conflict"]):
            a, b = s["conflict"]
            for x, y in ((a, b), (b, a)):
                if not run("rebase", "--ignore-immutable", "-s", ids[x], "-o", ids[y], ok=False).returncode:
                    break
        shown = {c["id"]: change_id(c["id"]) if "change" not in c else f"{ids[c['id']]}" for c in s["commits"]}
        twice = {c["change"] for c in s["commits"] if "change" in c}
        at = lambda i: ids[i] if i in twice else shown[i]
        feats["divergent"] = int(bool(twice))
        if s["immutable"] == "none" or have(s["immutable"]):
            run("config", "set", "--repo", 'revset-aliases."immutable_heads()"', "none()" if s["immutable"] == "none" else f"present({at(s['immutable'])})")
            feats["immutable_heads() set"] = 1
        kind, where = s["wc"]
        where = [i for i in where if have(i)] or [next(iter(ids))]
        if run(kind, *map(at, where), ok=False).returncode:
            run("new", at(where[0]))
        feats[f"@ {'on a merge' if len(where) > 1 else 'edits an old change' if kind == 'edit' else 'new child'}"] = 1
        if "copies" in s:
            plan = s["copies"]
            dirs = {"both": ["from", "to"], "source": ["from"], "targets": ["to"]}.get(plan["sparse"])
            if dirs:
                run("sparse", "set", "--clear", *[x for d in dirs for x in ("--add", d)])
            if plan["kind"] == "undo":
                run("describe", "-m", "merge to undo into")
                merge_id = run("log", "-r", "@", "--no-graph", "-T", "commit_id").stdout
                run("edit", at(2))
                run("edit", merge_id)
        if "guard" in s:
            s["guard"]["ids"] = ids
            if s["guard"]["role"] == "one visible":
                run("abandon", ids[11])
        if have(s["second"]):
            run("workspace", "add", "--name", "ws2", "-r", at(s["second"]), str(top / "ws2"))
            if "guard" in s and not s["colocate"]:
                # Remove tmp-7@git after ws2@ has made its parent reachable.
                run("git", "export")
            feats[f"two workspaces, {s['open']} open"] = 1
        if s["one_op"] and not have(s["second"]):
            run("status")  # or the working copy would stay at an operation that is gone
            run("op", "abandon", "..@-")
            feats["history of one operation"] = 1
    else:
        feats["fresh repository"] = 1
    where = workdir(s, top)
    for kind, n in s["pending"]:
        touch(where, kind, n)
        feats[f"pending {kind}"] = 1
    feats.update({"colocated" if s["colocate"] else "not colocated": 1, "criss-cross": int(s.get("crisscross", False)),
                  "over 40 changes": int(len(ids) > 40), "odd path": int(s["name"] != "repo")})
    return {k: v for k, v in feats.items() if v}


def quote(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t") + '"'


def workdir(s, top):
    return Path(top) / ("ws2" if s["open"] == "ws2" and (Path(top) / "ws2").exists() else s["name"])


def touch(where, kind, n):
    """Edit files on disk as a user would, leaving jj to notice."""
    where = Path(where)
    tree = on_disk(where)
    old = dict(tree)
    if not tree:
        kind = "add"
    edit(tree, kind, n)
    for p in old:
        if p not in tree:
            (where / p).unlink()
    for p, (mode, body) in tree.items():
        if old.get(p) != (mode, body):
            q = where / p
            q.parent.mkdir(parents=True, exist_ok=True)
            if q.is_symlink() or mode == "120000" and q.exists():
                q.unlink()
            if mode == "120000":
                q.symlink_to(os.fsdecode(body))
            else:
                q.write_bytes(body)
                q.chmod(0o755 if mode == "100755" else 0o644)


def on_disk(where):
    """{path: (mode, bytes)} of a workspace, without jj's and Git's own directories."""
    out = {}
    for d, dirs, files in os.walk(where):
        if d == str(where):
            dirs[:] = [x for x in dirs if x not in (".jj", ".git")]
            files = [x for x in files if x != ".git"]
        for f in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
            p = os.path.join(d, f)
            rel = os.path.relpath(p, where)
            if os.path.islink(p):
                out[rel] = ("120000", os.fsencode(os.readlink(p)))
            else:
                with open(p, "rb") as h:
                    out[rel] = ("100755" if os.stat(p).st_mode & 0o100 else "100644", h.read())
    return out


def copy(src, dst):
    """Copy a built repository with its per-repo config. A colocated second workspace is a Git worktree, linked by absolute paths."""
    shutil.copytree(src, dst, symlinks=True)
    relink(src, dst)


def relink(src, dst):
    for p in [*Path(dst).glob("*/.git/worktrees/*/gitdir"), Path(dst) / "ws2/.git"]:
        if p.is_file():
            p.write_text(p.read_text().replace(f"{src}/", f"{dst}/"))