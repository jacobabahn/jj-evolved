import { expect, test } from "bun:test";
import { mkdtemp, rename, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { EvolutionPage, Operation } from "../src/repository/model";
import { fixture } from "../tests/fixture";
import { DesktopSession, type Prepare } from "./bridge";

function connect(path: string) {
  const tab = new DesktopSession();
  async function open(revset = "all()") {
    const result = await tab.request({ op: "open", path, revset, limit: 100 });
    if (typeof result !== "object" || !("root" in result)) throw new Error("Missing snapshot.");
    return result;
  }
  const query = (kind: string, id = "", limit = 50, text = "") => tab.request({ op: "query", kind, id, limit, text });
  async function review(kind: string, fields: Partial<Prepare> = {}) {
    const result = await tab.request({ op: "prepare", kind, id: "", destination: "", description: "",
      descendants: false, target: "", insertBefore: "", files: [], ...fields });
    if (typeof result !== "object" || !("token" in result)) throw new Error("Missing review.");
    return result;
  }
  const apply = (token: number) => tab.request({ op: "apply", token });
  const run = async (kind: string, fields?: Partial<Prepare>) => apply((await review(kind, fields)).token);
  return { tab, open, query, review, apply, run };
}

test.skipIf(process.platform === "win32")("a trailing space in the chosen workspace never redirects an edit to its sibling", async () => {
  const dir = await mkdtemp(join(tmpdir(), "jj-workspaces-"));
  try {
    const first = join(dir, "atlas"), second = `${first} `;
    for (const path of [first, second]) {
      await Bun.$`JJ_CONFIG="" jj git init --no-colocate ${path}`.quiet();
    }
    const { open, run } = connect(second);
    const view = await open("@");
    expect(view.root.endsWith("/atlas ")).toBe(true);
    await run("describe", { id: view.revisions[0]!.commitId, description: "Chosen" });
    expect((await open("@")).revisions[0]!.description).toBe("Chosen\n");
    expect((await connect(first).open("@")).revisions[0]!.description).toBe("");
  } finally { await rm(dir, { recursive: true, force: true }); }
});

test("history IDs must be listed in this view; evolution stays pinned while jj rewrites the change", async () => {
  const f = await fixture();
  try {
    const { open, query, review, run } = connect(f.path);
    const start = await open("@");
    const id = start.revisions[0]!.commitId;
    await expect(review("restore", { operationId: start.operationId })).rejects.toThrow("operation history");
    await expect(query("operation", start.operationId)).rejects.toThrow("operation history");
    await expect(query("version", id)).rejects.toThrow("evolution");
    await f.jj("describe", "-m", "New title");
    const page = await query("evolution", id, 1) as EvolutionPage;
    expect(page.operationId).toBe(start.operationId);
    expect(page.entries.map(e => e.commitId)).toEqual([id]);
    expect(await query("version", id)).toContain(`Commit ${id}`);
    const operations = await query("operations", "", 2) as Operation[];
    expect(operations).toHaveLength(2);
    expect(operations[1]!.id).toBe(start.operationId);
    expect(await query("operation", operations[0]!.id)).toContain("New title");
    expect(await run("restore", { operationId: start.operationId })).toBe(true);
    expect((await open("@")).revisions[0]!.commitId).toBe(id);
    await expect(query("version", id)).rejects.toThrow("evolution");
    await expect(query("operation", start.operationId)).rejects.toThrow("operation history");
  } finally { await f.cleanup(); }
});

test("resolve and trunk register off-graph targets, and scope returns change IDs", async () => {
  const f = await fixture();
  try {
    const { tab, open, query, review } = connect(f.path);
    const selected = (await open("@")).revisions[0]!;
    expect(await query("trunk", selected.commitId)).toMatchObject({ blocked: false, reason: expect.stringContaining("No trunk") });
    const resolved = await query("resolve", "", 0, "feature");
    expect(resolved).toMatchObject({ kind: "one", revision: { commitId: selected.parents[0] } });
    expect(await tab.request({ op: "files", id: selected.parents[0]! })).toHaveLength(1);
    expect(await query("resolve", "", 0, "all()")).toMatchObject({ kind: "several", count: 3 });
    await f.jj("new", "root()", "-m", "Trunk");
    await f.jj("bookmark", "create", "main");
    await f.jj("config", "set", "--repo", 'revset-aliases."trunk()"', "main");
    const fresh = await open(selected.changeId);
    expect(await query("symbols")).toMatchObject({ aliases: expect.arrayContaining([{ name: "trunk()", definition: "main" }]) });
    const plan = await query("trunk", fresh.revisions[0]!.commitId);
    if (typeof plan !== "object" || !("source" in plan)) throw new Error("Missing trunk plan.");
    expect(plan.source).toBe(selected.parents[0]!);
    expect(await query("trunk", plan.destination)).toMatchObject({ blocked: true, reason: expect.stringContaining("trunk itself") });
    const move = await review("rebase", { id: plan.source, destination: plan.destination, descendants: true });
    expect(move.moving).toHaveLength(2);
    expect(await query("scope", plan.source)).toEqual(move.moving);
    await Bun.write(join(f.path, "pending"), "edit\n");
    expect(await query("status")).toContain("pending");
    expect(await tab.request({ op: "poll", snapshot: false })).not.toBe(fresh.operationId);
  } finally { await f.cleanup(); }
});

test("restore from another revision or parent, split and absorb act on the reviewed paths", async () => {
  const f = await fixture();
  try {
    const { open, review, run, apply } = connect(f.path);
    const path = join(f.path, "hello.txt");
    const files = ["hello.txt"];
    await Bun.write(path, "edited\n");
    await Bun.write(join(f.path, "other"), "unrelated\n");
    const [source, , root] = (await open()).revisions;
    const restore = await review("restore-files", { id: source!.commitId, files, destination: root!.commitId });
    expect(restore.summary).toContain("Delete hello.txt (absent from the source)");
    expect(restore.summary).not.toContain("Overwrites");
    expect(restore.summary).toContain("-edited");
    expect(await Bun.file(path).text()).toBe("edited\n");
    await apply(restore.token);
    expect(await Bun.file(path).exists()).toBe(false);
    const current = async () => (await open("@")).revisions[0]!.commitId;
    await run("restore-files", { id: await current(), files });
    expect(await Bun.file(path).text()).toBe("hello from jj-evolved\n");
    await Bun.write(path, "absorbed\n");
    const id = await current();
    await expect(review("split", { id, files: [...files, "other"] })).rejects.toThrow("some, but not all");
    await run("split", { id, files, description: "First part", secondDescription: "Second part" });
    const [second, first] = (await open()).revisions;
    expect([first!.description, second!.description]).toEqual(["First part\n", "Second part\n"]);
    expect(await f.jj("diff", "-r", "@", "--summary")).toBe("A other\n");
    const planned = await review("absorb", { id: first!.commitId, files });
    expect(planned.absorb).toMatchObject({ recipients: [{ title: "Initial feature" }], remaining: [] });
    await apply(planned.token);
    expect(await f.jj("file", "show", "-r", "feature", "hello.txt")).toBe("absorbed\n");
    expect(await Bun.file(join(f.path, "other")).text()).toBe("unrelated\n");
  } finally { await f.cleanup(); }
}, 15_000);

test("absorb distinguishes recipients from rebased revisions and leftover files from an abandoned source", async () => {
  const f = await fixture();
  try {
    const { open, review } = connect(f.path);
    await Bun.write(join(f.path, "second"), "before\n");
    await f.jj("describe", "-m", "Title: a → b\n\nLong description");
    await f.jj("new");
    await Bun.write(join(f.path, "second"), "after\n");
    await Bun.write(join(f.path, "hello.txt"), "edited\n");
    const id = (await open("@")).revisions[0]!.commitId;
    const partial = await review("absorb", { id, files: ["hello.txt"] });
    expect(partial.absorb).toMatchObject({
      recipients: [{ title: "Initial feature" }], remaining: [{ path: "second", status: "modified" }],
    });
    const all = await review("absorb", { id });
    expect(all.absorb?.recipients.map(r => r.title).sort()).toEqual(["Initial feature", "Title: a → b"]);
    expect(all.absorb?.remaining).toBeNull();
    expect(all.summary).toContain("new empty working-copy revision");
    expect((await open("@")).revisions[0]!.commitId).toBe(id);
  } finally { await f.cleanup(); }
});

test("multi-file absorb compares both merged parent trees and leaves an unassignable file alone", async () => {
  const f = await fixture();
  try {
    const { open, review, apply } = connect(f.path);
    await Bun.write(join(f.path, "left.txt"), "original\n");
    await f.jj("bookmark", "create", "left");
    await f.jj("new", "feature", "-m", "Right");
    await Bun.write(join(f.path, "right.txt"), "right\n");
    await f.jj("new", "left", "@", "-m", "Merge");
    await Bun.write(join(f.path, "left.txt"), "changed\n");
    await Bun.write(join(f.path, "new.txt"), "unassigned\n");
    const source = (await open("@")).revisions[0]!;
    expect(source.parents).toHaveLength(2);
    const plan = await review("absorb", { id: source.commitId, files: ["left.txt", "new.txt"] });
    expect(plan.absorb).toMatchObject({ remaining: [{ path: "new.txt", status: "added" }], partial: [] });
    expect(await f.jj("file", "show", "-r", "left", "left.txt")).toBe("original\n");
    await apply(plan.token);
    expect(await f.jj("file", "show", "-r", "left", "left.txt")).toBe("changed\n");
    expect((await f.jj("diff", "--summary")).trim()).toBe("A new.txt");
  } finally { await f.cleanup(); }
});

test("absorb warns about newly conflicted siblings and their descendants, even outside the visible graph", async () => {
  const f = await fixture();
  try {
    const { open, review, apply } = connect(f.path);
    const path = join(f.path, "hello.txt");
    await Bun.write(path, "sibling edit\n");
    await f.jj("new", "-m", "Child of sibling");
    await f.jj("new", "feature", "-m", "Source");
    await Bun.write(path, "absorb this\n");
    const start = await open("@");
    const plan = await review("absorb", { id: start.revisions[0]!.commitId });
    // JJ reports only the conflict root in its diagnostics; both changes become conflicted.
    expect(plan.newConflicts).toBe(2);
    expect(plan.caution).toContain("2 new conflicts");
    expect(plan.summary).toContain("Child of sibling");
    expect(plan.absorb?.recipients).toMatchObject([{ title: "Initial feature" }]);
    const conflicts = () => f.jj("log", "--no-graph", "-r", "conflicts()", "-T", "description");
    expect(await conflicts()).toBe("");
    await apply(plan.token);
    expect(await conflicts()).toBe("Child of sibling\nNext change\n");
    await Bun.write(path, "another edit\n");
    const again = await review("absorb", { id: (await open("@")).revisions[0]!.commitId });
    expect(again.newConflicts).toBe(0);
    expect(again.caution).toBeUndefined();
  } finally { await f.cleanup(); }
});

test("an empty source and a scoped rename are distinct absorb no-ops", async () => {
  const f = await fixture();
  try {
    const { open, review } = connect(f.path);
    const source = async () => (await open("@")).revisions[0]!.commitId;
    const empty = await review("absorb", { id: await source() });
    expect(empty.absorb).toMatchObject({ recipients: [], remaining: [] });
    const path = "moved [v1].txt";
    await rename(join(f.path, "hello.txt"), join(f.path, path));
    const moved = await review("absorb", { id: await source(), files: [path] });
    expect(moved.absorb).toMatchObject({
      recipients: [], partial: [], remaining: [{ path, status: "renamed", source: "hello.txt" }],
    });
  } finally { await f.cleanup(); }
});

test("multi-file absorb distinguishes partially assigned edits from fully moved and unassigned files", async () => {
  const f = await fixture();
  try {
    const { open, review, apply } = connect(f.path);
    const write = (path: string, text: string) => Bun.write(join(f.path, path), text);
    await write("hello.txt", "one\ntwo\nthree\nfour\nfive\n");
    await write("second", "before\n");
    await f.jj("new", "-m", "Other owner");
    await write("hello.txt", "one\ntwo\nthree\nfour\nchanged\n");
    await f.jj("new", "-m", "Source");
    // The first edit belongs to one ancestor; the second spans two owners.
    await write("hello.txt", "ONE\ntwo\nthree\nmerge pair\n");
    await write("second", "after\n");
    await write("other", "keep\n");
    const id = (await open("@")).revisions[0]!.commitId;
    const plan = await review("absorb", { id, files: ["hello.txt", "second", "other"] });
    expect(plan.absorb).toMatchObject({
      selectedRemaining: 2, partial: ["hello.txt"],
      remaining: [{ path: "hello.txt", status: "modified" }, { path: "other", status: "added" }],
    });
    await apply(plan.token);
    expect(await f.jj("diff", "--summary")).toBe("M hello.txt\nA other\n");
    expect(await f.jj("file", "show", "-r", "@-", "hello.txt")).toBe("ONE\ntwo\nthree\nfour\nchanged\n");
  } finally { await f.cleanup(); }
});

test("merge parents cannot displace either boundary of a between preview just under the graph limit", async () => {
  const f = await fixture();
  try {
    const { open, review } = connect(f.path);
    await f.jj("new", "root()", "-m", "Move me");
    for (const name of ["one", "two", "three"]) {
      await f.jj("new", "root()", "-m", name);
      await f.jj("bookmark", "create", name);
    }
    await f.jj("new", "one", "two", "three", "feature+", "-m", "Merge");
    for (let i = 0; i < 5; i++) await f.jj("duplicate", "--onto", "heads(@::)", "@::");
    for (let i = 0; i < 3; i++) await f.jj("new", "heads(@::)", "-m", "Tip");
    const start = await open();
    const named = (name: string) => start.revisions.find(r => r.description.trim() === name)!;
    const [source, after, before] = [named("Move me"), named("Initial feature"), named("Next change")] as const;
    const plan = await review("rebase", { id: source.commitId, target: "between",
      destination: after.commitId, insertBefore: before.commitId });
    for (const rows of [plan.before, plan.after]) {
      expect(rows).toHaveLength(40);
      expect(rows.map(r => r.changeId)).toEqual(expect.arrayContaining([source.changeId, after.changeId, before.changeId]));
    }
  } finally { await f.cleanup(); }
}, 10_000);

test("push routes, tracking, cautions and multi-remote reports use actual bookmark state", async () => {
  const f = await fixture(), dir = await mkdtemp(join(tmpdir(), "jj-bridge-remotes-"));
  try {
    const { open, query, review, apply, run } = connect(f.path);
    const origin = join(dir, "origin"), upstream = join(dir, "upstream");
    for (const remote of [origin, upstream]) await Bun.$`git init --bare ${remote}`.quiet();
    await f.jj("git", "remote", "add", "origin", origin);
    await f.jj("git", "remote", "add", "upstream", upstream);
    await f.jj("config", "set", "--repo", "git.push", "upstream");
    await f.jj("config", "set", "--repo", "templates.git_push_bookmark", `'"me/" ++ change_id.short(6)'`);
    await f.jj("describe", "-m", "Next change\n\nTracking: misleading description body");
    const tip = (await open("@")).revisions[0]!;
    const id = tip.commitId, name = "review", remote = "origin";
    expect(await query("remotes", id)).toEqual({ remotes: [{ name: "origin", url: origin }, { name: "upstream", url: upstream }],
      defaultRemote: "upstream", names: ["feature"], advance: true, suggested: "me/" + tip.changeId.slice(0, 6) });
    await run("bookmark-create", { id, name: "draft" });
    await run("bookmark-rename", { name: "draft", newName: name });
    expect(await run("git-push", { name })).toContain("Pushed review to upstream");
    const parent = tip.parents[0]!;
    await open("feature");
    const publish = await review("git-push", { name, remote });
    expect(publish.summary).toContain("start tracking review@origin");
    expect(publish.summary).toContain("Next change");
    expect(publish.summary).not.toContain("misleading description body");
    expect(await apply(publish.token)).toContain("Published review to origin");
    await run("bookmark-untrack", { name, remote });
    await expect(review("git-push", { name, remote })).rejects.toThrow("not tracked");
    await run("bookmark-track", { name, remote });
    await run("bookmark-move", { name, id: parent });
    expect((await review("git-publish", { name, remote, id: parent })).caution).toContain("backward");
    expect((await review("git-push", { name, remote })).caution).toContain("backward");
    expect(await run("git-fetch", { remote })).toContain("Fetched origin");
    expect(await run("git-fetch-all")).toContain("Fetched 2 remotes");
    await open();
    expect((await review("bookmark-delete", { name })).summary).toContain("Local deletion only");
    expect(await run("bookmark-delete", { name, push: true })).toContain("Deleted review here and on origin, upstream");
    for (const path of [origin, upstream]) {
      expect((await Bun.$`git --git-dir ${path} for-each-ref refs/heads`.quiet()).text()).toBe("");
    }
  } finally { await f.cleanup(); await rm(dir, { recursive: true, force: true }); }
}, 20_000);

test("fetch reports bookmark conflicts and a listed target can be chosen outside the graph", async () => {
  const f = await fixture(), origin = await mkdtemp(join(tmpdir(), "jj-bridge-conflict-"));
  try {
    const { open, review, run } = connect(f.path);
    await Bun.$`git init --bare ${origin}`.quiet();
    await f.jj("git", "remote", "add", "origin", origin);
    await f.jj("git", "push", "-b", "feature");
    await f.jj("bookmark", "create", "upstream");
    await f.jj("git", "push", "-b", "upstream");
    const upstream = await f.jj("log", "--no-graph", "-r", "@", "-T", "commit_id");
    await Bun.$`git --git-dir ${origin} update-ref refs/heads/feature ${upstream}`.quiet();
    await f.jj("new", "feature", "-m", "Local work");
    await f.jj("bookmark", "set", "feature", "-r", "@");
    await open("@");
    expect(await run("git-fetch", { remote: "origin" })).toContain("now conflicted: feature");
    const local = async () => (await open("@")).bookmarks.find(b => !b.remote && b.name === "feature")!;
    expect((await local()).conflict).toBe(true);
    await expect(review("git-push", { name: "feature" })).rejects.toThrow("conflict");
    await expect(review("bookmark-move", { name: "feature", id: "upstream" })).rejects.toThrow("Refresh");
    await run("bookmark-move", { name: "feature", id: upstream });
    expect(await local()).toMatchObject({ conflict: false, targets: [upstream] });
  } finally { await f.cleanup(); await rm(origin, { recursive: true, force: true }); }
}, 15_000);

test("stop and cancel interrupt network work; stop leaves a completed review valid", async () => {
  const f = await fixture();
  let connected = Promise.withResolvers<void>();
  let disconnected = Promise.withResolvers<void>();
  const server = Bun.listen({ hostname: "127.0.0.1", port: 0, socket: {
    open() { connected.resolve(); }, data() {}, close() { disconnected.resolve(); },
  } });
  try {
    await f.jj("git", "remote", "add", "slow", `git://127.0.0.1:${server.port}/repo`);
    const { tab, open, review, apply } = connect(f.path);
    const id = (await open("@")).revisions[0]!.commitId;
    const pending = review("git-push", { remote: "slow", name: "feature" });
    expect(await tab.request({ op: "stop" })).toBe(true);
    await expect(pending).rejects.toThrow("Cancelled");
    for (const op of ["stop", "cancel"] as const) {
      connected = Promise.withResolvers<void>();
      disconnected = Promise.withResolvers<void>();
      const fetch = await review("git-fetch", { remote: "slow" });
      const stalled = apply(fetch.token);
      await Promise.race([connected.promise, stalled]);
      // Time cancellation separately from the dozens of jj invocations for
      // setup, reviews and the final bookmark write on Windows runners.
      const deadline = Promise.withResolvers<never>();
      const timeout = setTimeout(() => deadline.reject(new Error(`${op}: fetch did not cancel and disconnect within 3s`)), 3000);
      try {
        expect(await Promise.race([tab.request({ op }), deadline.promise])).toBe(true);
        await expect(Promise.race([stalled, deadline.promise])).rejects.toThrow("Fetch cancelled");
        // A rejected request alone doesn't prove jj's Git child was stopped.
        await Promise.race([disconnected.promise, deadline.promise]);
      } finally { clearTimeout(timeout); }
      await expect(apply(fetch.token)).rejects.toThrow("Review");
    }
    const ready = await review("bookmark-create", { id, name: "safe" });
    await tab.request({ op: "stop" });
    expect(await apply(ready.token)).toBe(true);
  } finally { server.stop(true); await f.cleanup(); }
}, 30_000);

test("external tools require known revisions, applicable conflicts and source files", async () => {
  const f = await fixture();
  try {
    const { tab, open, review, apply } = connect(f.path);
    const id = (await open("@")).revisions[0]!.commitId;
    const held = await review("describe", { id, description: "Before editor" });
    const request = { op: "external" as const, id, destination: "", files: [] };
    await expect(tab.request({ ...request, kind: "resolve" })).rejects.toThrow("no conflicts");
    await expect(apply(held.token)).rejects.toThrow("Review");
    await expect(tab.request({ ...request, kind: "squash", destination: "@" })).rejects.toThrow("Refresh");
    await expect(tab.request({ ...request, kind: "split", files: ["not-changed"] })).rejects.toThrow("changed");
    await expect(tab.request({ ...request, kind: "hunk", id: "@" })).rejects.toThrow("Refresh");
    const editor = [process.execPath, "-e", `await Bun.write(process.argv.at(-1), "After editor\\n")`];
    await f.jj("config", "set", "--repo", "ui.editor", JSON.stringify(editor));
    const editing = tab.request({ ...request, kind: "describe" });
    const refresh = open("@");
    expect(await editing).toBe(true);
    expect((await refresh).revisions[0]!.description).toBe("After editor\n");
  } finally { await f.cleanup(); }
});
