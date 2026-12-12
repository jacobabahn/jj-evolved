import { expect, test } from "bun:test";
import { join } from "node:path";
import type { Revision } from "../src/repository/model";
import { fixture } from "../tests/fixture";
import { DesktopSession, type Prepare } from "./bridge";

async function open(tab: DesktopSession, path: string, limit = 200, revset = "all()") {
  const result = await tab.request({ op: "open", path, revset, limit });
  if (typeof result !== "object" || !("root" in result)) throw new Error("Missing snapshot.");
  return result;
}

async function search(tab: DesktopSession, text: string, revset = "all()", keep?: string) {
  const result = await tab.request({ op: "search", revset, text, keep });
  if (typeof result !== "object" || !("revisions" in result)) throw new Error("Missing search results.");
  return result;
}

const draft: Prepare = { op: "prepare", kind: "describe", id: "", destination: "", description: "Changed",
  descendants: false, target: "", insertBefore: "", files: [] };

async function review(tab: DesktopSession, fields: Partial<Prepare>) {
  const result = await tab.request({ ...draft, ...fields });
  if (typeof result !== "object" || !("token" in result)) throw new Error("Missing review.");
  return result;
}

// Applying later may give rewritten commits a different timestamp and hash.
// Git export also clears jj's "*" decoration on the detached bookmark.
function graph(rows: Revision[]) {
  const ids = new Map(rows.map(r => [r.commitId, r.changeId]));
  return rows.map(({ commitId, parents, bookmarks, ...row }) => ({
    ...row, bookmarks: bookmarks.replace(/\*(?= |$)/g, ""), parents: parents.map(id => ids.get(id) ?? id),
  }))
    .sort((a, b) => a.changeId.localeCompare(b.changeId));
}

test("JSON lines correlate pipelined reads, cancelled diffs and errors with their requests", async () => {
  const f = await fixture();
  try {
    const id = await f.jj("log", "--no-graph", "-r", "feature", "-T", "commit_id");
    const requests = [
      { requestId: 3, op: "open", path: f.path, revset: "all()", limit: 2 },
      { requestId: 4, op: "diff", id, files: [] },
      { requestId: 5, op: "files", id },
      { requestId: 6, op: "diff", id, files: ["hello.txt"] },
      { requestId: 7, op: "poll", snapshot: false },
      { requestId: 8, op: "apply", token: 99 },
    ];
    const child = Bun.spawn([process.execPath, join(import.meta.dir, "bridge.ts")], {
      stdin: new Blob(requests.map(r => JSON.stringify(r) + "\n")), stdout: "pipe", stderr: "inherit",
    });
    const output = await new Response(child.stdout).text();
    expect(await child.exited).toBe(0);
    const replies = output.trim().split("\n").map(line => JSON.parse(line)).sort((a, b) => a.requestId - b.requestId);
    expect(replies.map(r => r.requestId)).toEqual(requests.map(r => r.requestId));
    const [snapshot, cancelled, files, diff, poll, error] = replies;
    expect(snapshot.result).toMatchObject({ root: f.path, revset: "all()", hasMore: true });
    expect(snapshot.result.bookmarks).toContainEqual(expect.objectContaining({ name: "feature", targets: [id] }));
    expect(cancelled.error).toContain("Cancelled");
    expect(files.result).toEqual([{ path: "hello.txt", status: "added" }]);
    expect(diff.result).toContain("+hello from jj-evolved");
    expect(poll.result).toBe(snapshot.result.operationId);
    expect(error.error).toContain("Review");
  } finally { await f.cleanup(); }
});

test("search extends only its tab's commit index; refresh replaces it and snapshot polls pick up edits", async () => {
  const f = await fixture();
  try {
    const tab = new DesktopSession(), other = new DesktopSession();
    const start = await open(tab, f.path, 1, "@");
    await open(other, f.path, 1, "@");
    expect(await search(tab, "", "")).toEqual({ revisions: start.revisions, hasMore: false });
    const { revisions: all } = await search(tab, "");
    expect(all).toHaveLength(3);
    const feature = all.find(r => r.bookmarks === "feature")!;
    const selected = { op: "files", id: feature.commitId } as const;
    expect(await tab.request(selected)).toHaveLength(1);
    const diff = () => tab.request({ op: "diff", id: feature.commitId, files: [] });
    const cached = await diff();
    const stale = diff(), latest = diff();
    await expect(stale).rejects.toThrow("Cancelled");
    expect(await latest).toEqual(cached);
    await expect(tab.request({ ...selected, id: feature.changeId })).rejects.toThrow("Refresh");
    await expect(other.request(selected)).rejects.toThrow("Refresh");
    await Bun.write(join(f.path, "external"), "pending\n");
    expect(await tab.request({ op: "poll", snapshot: false })).toBe(start.operationId);
    const poll = await tab.request({ op: "poll", snapshot: true });
    expect(poll).not.toBe(start.operationId);
    expect(poll).toBe((await open(tab, f.path, 1, "@")).operationId);
    await expect(tab.request(selected)).rejects.toThrow("Refresh");
  } finally { await f.cleanup(); }
});

test("search filters the entire pinned history before capping results and replaces stale matches", async () => {
  const f = await fixture(), tab = new DesktopSession();
  try {
    const title = 'Å tricky "quoted" \\ [*] | all()';
    await f.jj("describe", "-r", "feature", "-m", title);
    await f.jj("tag", "set", "-r", "feature", "one-release");
    for (let i = 0; i < 8; i++) await f.jj("duplicate", "--onto", "heads(feature::)", "feature+::");
    const start = await open(tab, f.path, 1, "@");
    const source = start.revisions[0]!;
    const initial = await search(tab, "");
    expect(initial.revisions).toHaveLength(200);
    expect(initial.hasMore).toBe(true);
    expect(initial.revisions.some(r => r.bookmarks === "feature")).toBe(false);
    expect(await search(tab, "next", "ancestors(heads(feature::), 200)"))
      .toEqual({ revisions: initial.revisions, hasMore: false });
    const replaced = search(tab, "Next change");
    const current = search(tab, "test USER");
    await expect(replaced).rejects.toThrow("Cancelled");
    expect(await current).toEqual(initial);
    const dismissed = search(tab, "Next change");
    await tab.request({ op: "dismisssearch" });
    await expect(dismissed).rejects.toThrow("Cancelled");
    expect(await search(tab, "tricky", "")).toEqual({ revisions: [], hasMore: false });
    const match = await search(tab, title.toUpperCase());
    expect(match.hasMore).toBe(false);
    expect(match.revisions).toHaveLength(1);
    const feature = match.revisions[0]!;
    expect(feature.bookmarks).toBe("feature");
    for (const text of ["ONE-release", "feaTURE", feature.commitId.slice(0, 12), feature.changeId.slice(0, 12)]) {
      expect(await search(tab, text)).toEqual(match);
    }
    await f.jj("describe", "-m", "New working copy");
    expect(await search(tab, "@")).toEqual({ revisions: [source], hasMore: false });
    expect(await tab.request({ op: "query", kind: "resolve", text: "@", id: "", limit: 0 }))
      .toMatchObject({ kind: "one", revision: source });
    await expect(tab.request({ op: "files", id: feature.commitId })).rejects.toThrow("Refresh");
    expect(await tab.request({ op: "files", id: source.commitId })).toEqual([]);
    expect(await search(tab, "New working copy")).toEqual({ revisions: [], hasMore: false });
    const pinned = await tab.request({ op: "open", path: f.path, revset: "all()", limit: 5, pin: feature.commitId });
    if (typeof pinned !== "object" || !("root" in pinned)) throw new Error("Missing snapshot.");
    expect(pinned.hasMore).toBe(true);
    expect(pinned.revisions).toHaveLength(7);
    expect(pinned.revisions[5]).toEqual(feature);
  } finally { await f.cleanup(); }
}, 20_000);

test("a between rebase can use two off-filter searches and an independently resolved destination", async () => {
  const f = await fixture(), tab = new DesktopSession();
  try {
    await f.jj("new", "root()", "-m", "Sibling");
    const [source] = (await open(tab, f.path, 1, "@")).revisions;
    const [first] = (await search(tab, "initial")).revisions;
    await search(tab, "", "all()", first!.commitId);
    const [second] = (await search(tab, "next", "all()", first!.commitId)).revisions;
    const fields = { kind: "rebase", target: "between", id: source!.commitId,
      destination: first!.commitId, insertBefore: second!.commitId };
    expect((await review(tab, fields)).following).toEqual([second!.changeId]);
    const resolved = await tab.request({ op: "query", kind: "resolve", text: "parents(feature+)", id: "", limit: 0 });
    expect(resolved).toMatchObject({ kind: "one", revision: first });
    await search(tab, "next");
    expect((await review(tab, fields)).following).toEqual([second!.changeId]);
  } finally { await f.cleanup(); }
});

test("a rejected filter leaves the current graph inspectable, but a failed switch cannot address the old repository", async () => {
  const f = await fixture(), tab = new DesktopSession();
  try {
    const { root, revisions } = await open(tab, f.path);
    const read = { op: "files", id: revisions[0]!.commitId } as const;
    const files = await tab.request(read);
    await expect(open(tab, root, 200, "bad(")).rejects.toThrow();
    expect(await tab.request(read)).toEqual(files);
    await expect(open(tab, join(root, "nonexistent"))).rejects.toThrow();
    await expect(tab.request(read)).rejects.toThrow("Open a Jujutsu repository");
  } finally { await f.cleanup(); }
});

test("between rebase projects the real graph, conflict count and both scopes without changing live history", async () => {
  const f = await fixture(), tab = new DesktopSession();
  try {
    await Bun.write(join(f.path, "hello.txt"), "left\n");
    await f.jj("new", "-m", "Boundary");
    await f.jj("new", "feature", "-m", "Right");
    await Bun.write(join(f.path, "hello.txt"), "right\n");
    await f.jj("new", "-m", "Child");
    const start = await open(tab, f.path);
    const named = (name: string) => start.revisions.find(r => r.description.trim() === name)!;
    const history = () => f.jj("op", "log", "--no-graph", "-T", "id");
    const before = await history();
    const move = await review(tab, { kind: "rebase", id: named("Right").commitId, descendants: true,
      target: "between", destination: named("Next change").commitId, insertBefore: named("Boundary").commitId });
    expect(move.moving.sort()).toEqual([named("Right").changeId, named("Child").changeId].sort());
    expect(move.following).toEqual([named("Boundary").changeId]);
    expect(move.newConflicts).toBe(3);
    expect(graph(move.before)).toEqual(graph(start.revisions));
    expect(await history()).toBe(before);
    expect(await Bun.file(join(f.path, "hello.txt")).text()).toBe("right\n");
    expect(await tab.request({ op: "apply", token: move.token })).toBe(true);
    expect(graph((await open(tab, f.path)).revisions)).toEqual(graph(move.after));
  } finally { await f.cleanup(); }
});

test("selected-file squash matches the detached preview, applies once, and undo restores the exact revisions", async () => {
  const f = await fixture(), tab = new DesktopSession();
  try {
    const file = "only [this]*.txt";
    await Bun.write(join(f.path, file), "selected\n");
    await Bun.write(join(f.path, "other"), "kept\n");
    const start = await open(tab, f.path);
    const [source, destination] = start.revisions;
    const diff = await tab.request({ op: "diff", id: source!.commitId, files: [file] });
    expect(diff).toContain("+selected");
    expect(diff).not.toContain("+kept");
    const move = await review(tab, { kind: "squash", id: source!.commitId, destination: destination!.commitId, files: [file] });
    expect(move.moving).toEqual([source!.changeId]);
    expect(move.summary).toContain(file);
    expect(move.before).toEqual(start.revisions);
    expect(await tab.request({ op: "poll", snapshot: false })).toBe(start.operationId);
    const apply = { op: "apply", token: move.token } as const;
    const applied = tab.request(apply);
    await expect(tab.request(apply)).rejects.toThrow("Review");
    const refresh = open(tab, f.path);
    expect(await applied).toBe(true);
    const after = await refresh;
    expect(graph(after.revisions)).toEqual(graph(move.after));
    expect(await tab.request({ op: "files", id: after.revisions[0]!.commitId })).toEqual([{ path: "other", status: "added" }]);
    const undo = await review(tab, { kind: "undo" });
    expect(undo).toMatchObject({ before: [], after: [], moving: [], following: [], newConflicts: 0 });
    expect(undo.summary).toContain("Undo this exact operation");
    expect(await tab.request({ op: "apply", token: undo.token })).toBe(true);
    expect((await open(tab, f.path)).revisions).toEqual(start.revisions);
  } finally { await f.cleanup(); }
});

test("cancel, replacement, refresh and external edits invalidate outstanding reviews", async () => {
  const f = await fixture(), tab = new DesktopSession();
  try {
    const start = await open(tab, f.path);
    const id = start.revisions[0]!.commitId;
    const apply = (token: number) => tab.request({ op: "apply", token });
    const pending = review(tab, { id });
    // Start the serialized work before invalidating it.
    await Promise.resolve();
    await Promise.resolve();
    expect(await tab.request({ op: "cancel" })).toBe(true);
    await expect(pending).rejects.toThrow("Cancelled");
    const cancelled = await review(tab, { id });
    await tab.request({ op: "cancel" });
    await expect(apply(cancelled.token)).rejects.toThrow("Review");
    const first = await review(tab, { id });
    const second = await review(tab, { id });
    await expect(apply(first.token)).rejects.toThrow("Review");
    await expect(review(tab, { id: "not-a-commit" })).rejects.toThrow("Refresh");
    await expect(apply(second.token)).rejects.toThrow("Review");
    const replaced = await review(tab, { id });
    expect((await open(tab, f.path)).operationId).toBe(start.operationId);
    await expect(apply(replaced.token)).rejects.toThrow("Review");
    const stale = await review(tab, { id });
    await Bun.write(join(f.path, "external"), "new content\n");
    await expect(apply(stale.token)).rejects.toThrow("Repository changed");
    await expect(apply(stale.token)).rejects.toThrow("Review");
    await expect(review(tab, { id })).rejects.toThrow("selected revision has changed");
    expect((await open(tab, f.path)).revisions[0]!.description).toBe("Next change\n");
  } finally { await f.cleanup(); }
});

test("large previews retain their anchors and complete moving and following scopes", async () => {
  const f = await fixture(), tab = new DesktopSession();
  try {
    // Double the stack on each pass so this crosses both the graph and summary limits.
    for (let i = 0; i < 8; i++) await f.jj("duplicate", "--onto", "heads(feature::)", "feature+::");
    await f.jj("new", "root()", "-m", "Sibling");
    const start = await open(tab, f.path, 300);
    const sibling = start.revisions.find(r => r.workingCopy)!;
    const feature = start.revisions.find(r => r.bookmarks === "feature")!;
    const stack = start.revisions.filter(r => r !== sibling && r.parents.length).map(r => r.changeId).sort();
    expect(stack).toHaveLength(257);
    const insert = await review(tab, { kind: "rebase", id: sibling.commitId, destination: feature.commitId, target: "before" });
    expect(insert.following.sort()).toEqual(stack);
    expect(insert.summary).toContain("257; showing 200");
    expect(insert.summary.match(/^↳ /gm)).toHaveLength(200);
    const rebase = await review(tab, { kind: "rebase", id: feature.commitId, destination: sibling.commitId, descendants: true });
    expect(rebase.moving.sort()).toEqual(stack);
    expect(rebase.summary).toContain("Will rebase 257 changes, including the source; showing 200");
    expect(rebase.summary.match(/^● .* \/ /gm)).toHaveLength(200);
    expect(rebase.summary).not.toContain("list above includes the full rebase scope");
    expect(await tab.request({ op: "query", kind: "scope", id: feature.commitId, text: "", limit: 0 }))
      .toEqual(start.revisions.filter(r => r !== sibling && r.parents.length).map(r => r.changeId));
    for (const rows of [insert.before, insert.after, rebase.before, rebase.after]) {
      expect(rows.length).toBeLessThanOrEqual(40);
      expect(rows.map(r => r.changeId)).toContain(feature.changeId);
      expect(rows.map(r => r.changeId)).toContain(sibling.changeId);
    }
    expect(await tab.request({ op: "poll", snapshot: false })).toBe(start.operationId);
  } finally { await f.cleanup(); }
}, 20_000);
