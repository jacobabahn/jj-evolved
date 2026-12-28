import { afterEach, expect, test } from "bun:test";
import { chmod, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Mutation, Revision } from "../../src/repository/model";
import { Repository } from "../../src/repository/repository";
import { fixture } from "../fixture";

// Another process in the moment between the app's last check and jj's start: a jj that runs `between` once, just before
// the first command that really writes, or after it (`late`), and can then fail although jj succeeded.
const realPath = process.env.PATH!;
const cleanups: (() => Promise<unknown>)[] = [];
afterEach(async () => { process.env.PATH = realPath; for (const cleanup of cleanups.splice(0)) await cleanup(); });

async function setup() {
  const f = await fixture();
  cleanups.push(f.cleanup);
  const bin = await mkdtemp(join(tmpdir(), "jj-gap-"));
  cleanups.push(() => rm(bin, { recursive: true, force: true }));
  const repo = await Repository.open(f.path);
  const revision = async (revset: string) => (await repo.snapshot(revset)).revisions[0]!;
  async function interrupt(verb: string, between: string, exit = "") {
    await Bun.write(join(bin, "jj"), `#!/bin/sh
real='${Bun.which("jj", { PATH: realPath })}'
case " $* " in *" --no-integrate-operation "*|*" op log "*|*" --dry-run "*) exec "$real" "$@";; esac
case " $* " in *" ${verb} "*)
  if mkdir '${bin}/once' 2>/dev/null; then
    (cd '${f.path}'; PATH='${realPath}'; ${between}) >/dev/null 2>&1
    ${exit ? `"$real" "$@"; exit ${exit}` : ""}
  fi;;
esac
exec "$real" "$@"
`);
    await chmod(join(bin, "jj"), 0o755);
    process.env.PATH = `${bin}:${realPath}`;
  }
  const versions = async (changeId: string) => (await f.jj("--ignore-working-copy", "log", "--no-graph", "-r", `change_id(${changeId})`, "-T", 'commit_id ++ "\n"')).trim().split("\n").length;
  return { f, repo, revision, interrupt, versions };
}

const onWorkingCopy: [string, string, (at: Revision, parent: Revision) => Mutation][] = [
  ["describe", "describe", revision => ({ kind: "describe", revision, description: "Mine" })],
  ["abandon", "abandon", revision => ({ kind: "abandon", revision })],
  ["new", "new", parent => ({ kind: "new", parent })],
  ["squash", "squash", (revision, destination) => ({ kind: "squash", revision, destination, files: [], description: destination.description })],
];
for (const [name, verb, action] of onWorkingCopy) {
  test(`${name}: a file saved just before jj starts is kept, and nothing is applied to the old version`, async () => {
    const t = await setup();
    await Bun.write(join(t.f.path, "work.txt"), "one\n");
    const at = await t.revision("@");
    const prepared = await t.repo.prepare(action(at, await t.revision("@-")));
    await t.interrupt(verb, "echo two > work.txt");
    await expect(t.repo.apply(prepared)).rejects.toThrow("rewritten after you reviewed it");
    process.env.PATH = realPath;
    expect(await Bun.file(join(t.f.path, "work.txt")).text()).toBe("two\n");
    const now = await t.revision("@");
    expect([now.changeId, now.description]).toEqual([at.changeId, at.description]);
    expect(await t.versions(at.changeId)).toBe(1);
  }, 20_000);
}

test("a new child made in between is reported, not passed off as the reviewed result", async () => {
  const t = await setup();
  const prepared = await t.repo.prepare({ kind: "abandon", revision: await t.revision("@-") });
  await t.interrupt("abandon", "jj new -m Theirs");
  await expect(t.repo.apply(prepared)).rejects.toThrow("The action was applied, but another jj command");
}, 20_000);

test("undo that meets a saved file says so", async () => {
  const t = await setup();
  await t.f.jj("describe", "-m", "Second name");
  const prepared = await t.repo.prepare({ kind: "undo", operation: (await t.repo.operations(1))[0]! });
  await t.interrupt("revert", "echo two > work.txt");
  await expect(t.repo.apply(prepared)).rejects.toThrow("at the same moment");
}, 20_000);

test("a bookmark moved in between keeps both targets", async () => {
  const t = await setup();
  const prepared = await t.repo.prepare({ kind: "bookmark-move", name: "feature", revision: await t.revision("@") });
  await t.interrupt("bookmark", "jj new 'root()' -m Elsewhere; jj bookmark set --allow-backwards -r @ feature");
  await expect(t.repo.apply(prepared)).rejects.toThrow("The action was applied, but another jj command");
  process.env.PATH = realPath;
  const bookmark = (await t.repo.bookmarks()).find(item => item.name === "feature" && !item.remote)!;
  expect(bookmark.conflict).toBe(true);
  expect(bookmark.targets).toHaveLength(2);
}, 20_000);

test("jj failing after it committed is reported as applied", async () => {
  const t = await setup();
  const at = await t.revision("@");
  const prepared = await t.repo.prepare({ kind: "describe", revision: at, description: "Mine" });
  await t.interrupt("describe", "true", "255");
  await expect(t.repo.apply(prepared)).rejects.toThrow("The action was applied, but jj then reported an error");
  expect((await t.revision("@")).description.trim()).toBe("Mine");
}, 20_000);

test("ordinary actions, with edits waiting to be snapshotted, succeed quietly", async () => {
  const t = await setup();
  await Bun.write(join(t.f.path, "work.txt"), "one\n");
  const run = async (action: Mutation) => expect(await t.repo.apply(await t.repo.prepare(action))).toBeNull();
  await run({ kind: "describe", revision: await t.revision("@"), description: "-starts with a dash" });
  await run({ kind: "new", parent: await t.revision("@") });
  // The destination is a descendant, so jj rewrites it too.
  await run({ kind: "rebase", revision: await t.revision("feature"), destination: await t.revision("@"), descendants: false });
  await run({ kind: "undo", operation: (await t.repo.operations(1))[0]! });
  await run({ kind: "squash", revision: await t.revision("@-"), destination: await t.revision("feature"), files: [], description: "Initial feature\n" });
  await run({ kind: "bookmark-create", name: "other", revision: await t.revision("@") });
  await run({ kind: "bookmark-delete", name: "other" });
  const same = await t.revision("feature");
  expect(await t.repo.apply(await t.repo.prepare({ kind: "describe", revision: same, description: same.description }))).toBe("Nothing changed");
}, 30_000);

test("the review of an undo names the files it changes on disk, and hides the app's own arguments", async () => {
  const t = await setup();
  const parent = await t.revision("@");
  await t.repo.apply(await t.repo.prepare({ kind: "new", parent }));
  await Bun.write(join(t.f.path, "work.txt"), "precious\n");
  await t.repo.status();
  const snapshot = await t.repo.prepare({ kind: "undo", operation: (await t.repo.operations(1))[0]! });
  expect(snapshot.summary).toStartWith("This changes 1 file in your working folder:\n  deleted work.txt");
  await t.f.jj("op", "restore", (await t.repo.operations(2))[1]!.id);
  const made = (await t.repo.operations(3)).find(item => item.description.includes("new empty commit"))!;
  const shown = await t.repo.operationDiff(made);
  expect(shown).toContain(`new ${parent.commitId}`);
  expect(shown).not.toMatch(/jje\.write|visible_heads/);
}, 20_000);

test("a fetch that rewrites the working copy's change leaves no stale working copy", async () => {
  const t = await setup();
  const root = await mkdtemp(join(tmpdir(), "jj-remote-"));
  cleanups.push(() => rm(root, { recursive: true, force: true }));
  const git = async (cwd: string, ...args: string[]) => { const p = Bun.spawn(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", ...args], { cwd, stdout: "pipe", stderr: "pipe" }); if (await p.exited) throw new Error(await new Response(p.stderr).text()); };
  await git(root, "init", "--bare", "-b", "main", "origin.git");
  await t.f.jj("git", "remote", "add", "origin", join(root, "origin.git"));
  await t.f.jj("bookmark", "set", "topic", "-r", "@");
  await Bun.write(join(t.f.path, "work.txt"), "one\n");
  await t.f.jj("status");
  await t.f.jj("bookmark", "track", "topic", "--remote", "origin").catch(() => "");
  await t.f.jj("git", "push", "--bookmark", "topic");
  // Upstream drops the pushed commit, so the fetch abandons the one checked out here.
  await git(root, "clone", "-q", "-b", "topic", "origin.git", "clone");
  await git(join(root, "clone"), "reset", "-q", "--hard", "HEAD~1");
  await git(join(root, "clone"), "commit", "-q", "--allow-empty", "-m", "Theirs");
  await git(join(root, "clone"), "push", "-q", "--force", "origin", "topic");
  const before = (await t.revision("@")).commitId;
  const report = await t.repo.apply(await t.repo.prepare({ kind: "git-fetch", remote: "origin" }));
  expect(report).toContain("topic");
  await t.repo.status();
  expect((await t.revision("@")).commitId).not.toBe(before);
}, 30_000);
