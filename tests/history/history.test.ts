import { expect, test } from "bun:test";
import { rm } from "node:fs/promises";
import { join } from "node:path";
import { Repository } from "../../src/repository/repository";
import type { Mutation } from "../../src/repository/model";
import { fixture } from "../fixture";

async function setup() {
  const f = await fixture();
  const repo = await Repository.open(f.path);
  async function revision(revset: string) {
    const item = (await repo.snapshot(revset)).revisions[0];
    if (!item) throw new Error(`Missing revision: ${revset}`);
    return item;
  }
  async function apply(action: Mutation) { await repo.apply(await repo.prepare(action)); }
  return { ...f, repo, revision, apply };
}

test("bookmark create, move, rename and exact deletion preserve other bookmarks", async () => {
  const t = await setup();
  try {
    const current = await t.revision("@");
    const parent = await t.revision("@-");
    await t.apply({ kind: "bookmark-create", name: "work", revision: current });
    expect((await t.repo.bookmarks()).find(b => b.name === "work")?.targets).toEqual([current.commitId]);
    await t.apply({ kind: "bookmark-move", name: "work", revision: parent });
    expect((await t.repo.bookmarks()).find(b => b.name === "work")?.targets).toEqual([parent.commitId]);
    await t.apply({ kind: "bookmark-rename", name: "work", newName: "renamed" });
    expect((await t.repo.bookmarks()).some(b => b.name === "renamed")).toBe(true);
    await t.apply({ kind: "bookmark-delete", name: "renamed" });
    expect((await t.repo.bookmarks()).some(b => b.name === "renamed")).toBe(false);
    expect((await t.repo.bookmarks()).some(b => b.name === "feature")).toBe(true);
  } finally { await t.cleanup(); }
});

test("a bookmark deleted on one side of a conflict lists only its present target", async () => {
  const t = await setup();
  try {
    const current = await t.revision("@");
    await t.apply({ kind: "bookmark-create", name: "half-deleted", revision: current });
    const split = await t.repo.operationId();
    await t.apply({ kind: "bookmark-delete", name: "half-deleted" });
    const parent = await t.revision("@-");
    await t.jj("--ignore-working-copy", "--at-op", split, "bookmark", "set", "half-deleted", "-r", parent.commitId, "--allow-backwards");
    // Any plain jj command reconciles the two operations, which conflicts the bookmark.
    await t.jj("log", "-r", "root()");
    expect((await t.repo.bookmarks()).filter(bookmark => bookmark.name === "half-deleted"))
      .toEqual([{ name: "half-deleted", remote: "", targets: [parent.commitId], conflict: true, tracked: false }]);
  } finally { await t.cleanup(); }
});

test("undo takes back an operation made in another workspace, which jj undo refuses", async () => {
  const t = await setup();
  const other = `${t.path}-other`;
  try {
    await t.jj("workspace", "add", "--name", "other", other);
    const feature = await t.revision("feature");
    await t.jj("-R", other, "describe", "-r", feature.commitId, "-m", "Described in the other workspace");
    expect((await t.revision(feature.changeId)).description).toBe("Described in the other workspace\n");
    await expect(t.jj("undo")).rejects.toThrow("performed in workspace other");
    await t.apply({ kind: "undo", operation: (await t.repo.operations(1))[0]! });
    expect((await t.revision(feature.changeId)).description).toBe(feature.description);
  } finally { await t.cleanup(); await rm(other, { recursive: true, force: true }); }
});

test("operation inspection does not write, undo reverses a bookmark and restore recovers it", async () => {
  const t = await setup();
  try {
    await t.apply({ kind: "bookmark-create", name: "recover", revision: await t.revision("@") });
    const before = await t.repo.operationId();
    const operation = (await t.repo.operations(1))[0];
    if (!operation) throw new Error("Missing operation");
    expect(operation.id).toBe(before);
    expect(operation.current).toBe(true);
    expect(await t.repo.operationDiff(operation)).toContain("recover");
    expect(await t.repo.operationId()).toBe(before);
    expect((await t.repo.operations(2))).toHaveLength(2);
    expect((await t.repo.operations(50)).length).toBeGreaterThan(2);
    await t.apply({ kind: "undo", operation });
    expect((await t.repo.bookmarks()).some(b => b.name === "recover")).toBe(false);
    await t.apply({ kind: "restore", operation });
    expect((await t.repo.bookmarks()).some(b => b.name === "recover")).toBe(true);
  } finally { await t.cleanup(); }
});

test("edit and abandon update working-copy selection and history", async () => {
  const t = await setup();
  try {
    const parent = await t.revision("@-");
    await t.apply({ kind: "edit", revision: parent });
    expect((await t.revision("@")).commitId).toBe(parent.commitId);
    await t.apply({ kind: "abandon", revision: parent });
    expect((await t.repo.snapshot("all()")).revisions.some(r => r.changeId === parent.changeId)).toBe(false);
    expect((await t.revision("@")).workingCopy).toBe(true);
  } finally { await t.cleanup(); }
});

test("rebase moves only the selected change or includes descendants", async () => {
  for (const descendants of [false, true]) {
    const t = await setup();
    try {
      const source = await t.revision("@");
      await t.jj("new", "-m", "Child");
      const child = await t.revision("@");
      await t.jj("new", "root()", "-m", "Destination");
      const destination = await t.revision("@");
      await t.apply({ kind: "rebase", revision: source, destination, descendants });
      const moved = await t.revision(source.changeId);
      expect(moved.parents).toEqual([destination.commitId]);
      const updatedChild = await t.revision(child.changeId);
      expect(updatedChild.parents).toEqual(descendants ? [moved.commitId] : source.parents);
    } finally { await t.cleanup(); }
  }
});

test("file-level split and squash preserve contents including literal filenames", async () => {
  const t = await setup();
  try {
    const odd = 'space [one] *.txt';
    await Bun.write(join(t.path, odd), "first file\n");
    await Bun.write(join(t.path, "second.txt"), "second file\n");
    const original = await t.revision("@");
    expect((await t.repo.files(original)).map(f => f.path).sort()).toEqual(["second.txt", odd].sort());
    await t.apply({ kind: "split", revision: original, files: [odd], description: "First part", secondDescription: "Second part" });
    const first = await t.revision(original.changeId);
    const second = await t.revision(`${first.commitId}+`);
    expect(first.description.trim()).toBe("First part");
    expect(second.description.trim()).toBe("Second part");
    expect((await t.repo.files(first)).map(f => f.path)).toEqual([odd]);
    expect((await t.repo.files(second)).map(f => f.path)).toEqual(["second.txt"]);
    expect(await t.jj("diff", "--from", original.commitId, "--to", second.commitId, "--git")).toBe("");
    await t.apply({ kind: "squash", revision: second, destination: first, files: [], description: "Combined" });
    const combined = await t.revision(first.changeId);
    expect(combined.description.trim()).toBe("Combined");
    expect(await t.jj("diff", "--from", original.commitId, "--to", combined.commitId, "--git")).toBe("");
    expect((await t.repo.snapshot("all()")).revisions.some(r => r.changeId === second.changeId)).toBe(false);
  } finally { await t.cleanup(); }
});

test("stale confirmation rejects external operations and working-copy edits", async () => {
  const t = await setup();
  try {
    const action: Mutation = { kind: "bookmark-create", name: "stale", revision: await t.revision("@") };
    const external = await t.repo.prepare(action);
    await t.jj("bookmark", "create", "elsewhere");
    await expect(t.repo.apply(external)).rejects.toThrow("Repository changed");
    const worktree = await t.repo.prepare(action);
    await Bun.write(join(t.path, "external.txt"), "external content");
    await expect(t.repo.apply(worktree)).rejects.toThrow("Repository changed");
    expect((await t.repo.bookmarks()).some(b => b.name === "stale")).toBe(false);
  } finally { await t.cleanup(); }
});

test("partial squash leaves unselected files and rebase reports conflicts", async () => {
  const t = await setup();
  try {
    await Bun.write(join(t.path, "move.txt"), "move me\n");
    await Bun.write(join(t.path, "keep.txt"), "keep me\n");
    const source = await t.revision("@");
    const parent = await t.revision("@-");
    await t.apply({ kind: "squash", revision: source, destination: parent, files: ["move.txt"], description: parent.description });
    const remaining = await t.revision(source.changeId);
    expect((await t.repo.files(remaining)).map(f => f.path)).toEqual(["keep.txt"]);
    expect(await t.repo.diff(await t.revision(parent.changeId))).toContain("+move me");
    await t.jj("new", "root()", "-m", "Competing change");
    await Bun.write(join(t.path, "keep.txt"), "different content\n");
    const destination = await t.revision("@");
    const beforePreview = await t.repo.operationId();
    const prepared = await t.repo.prepare({ kind: "rebase", revision: remaining, destination, descendants: false });
    expect(prepared.trees?.after).toContain(" ! conflict");
    expect(await t.repo.operationId()).toBe(beforePreview);
    await t.repo.apply(prepared);
    const conflicted = await t.revision(remaining.changeId);
    expect(conflicted.conflict).toBe(true);
    expect((await t.repo.files(conflicted)).some(f => f.path === "keep.txt")).toBe(true);
  } finally { await t.cleanup(); }
});

test("immutable edits fail without recording a successful operation", async () => {
  const t = await setup();
  try {
    const root = await t.revision("root()");
    const prepared = await t.repo.prepare({ kind: "edit", revision: root });
    const before = await t.repo.operationId();
    await expect(t.repo.apply(prepared)).rejects.toThrow();
    expect(await t.repo.operationId()).toBe(before);
  } finally { await t.cleanup(); }
});

for (const originalDescription of ["", "Original subject\n\nOriginal body", "Clear me"]) {
  test(`split reviews both descriptions and undoes in one operation: ${JSON.stringify(originalDescription)}`, async () => {
    const t = await setup();
    try {
      await t.jj("describe", "-m", originalDescription);
      await Bun.write(join(t.path, "first.txt"), "first\n");
      await Bun.write(join(t.path, "second.txt"), "second\n");
      const original = await t.revision("@");
      const before = await t.repo.operationId();
      const description = 'First "quoted" $(literal) `text`';
      const secondDescription = originalDescription === "Clear me" ? "" : originalDescription || "Named second part";
      const prepared = await t.repo.prepare({ kind: "split", revision: original, files: ["first.txt"], description, secondDescription });
      expect(prepared.summary).toContain(`First change: ${description}`);
      expect(prepared.summary).toContain(`Second change: ${secondDescription}`);
      expect(await t.repo.operationId()).toBe(before);
      await t.repo.apply(prepared);
      const first = await t.revision(original.changeId);
      const second = await t.revision(`${first.commitId}+`);
      expect(first.description.trim()).toBe(description);
      expect(second.description.trim()).toBe(secondDescription);
      expect(second.parents).toEqual([first.commitId]);
      expect(await t.jj("diff", "--from", original.commitId, "--to", second.commitId, "--git")).toBe("");
      const operation = (await t.repo.operations(1))[0]!;
      await t.apply({ kind: "undo", operation });
      expect((await t.revision("@")).commitId).toBe(original.commitId);
      expect((await t.repo.snapshot(`present(${second.changeId})`)).revisions).toHaveLength(0);
    } finally { await t.cleanup(); }
  });
}

// jj opens one editor file for both descriptions, headed by `JJ: describe <commit> -------` lines. Descriptions that
// mention that header, or whose original holds a line just like it, still come out exactly as reviewed.
const separator = "JJ: describe 0123456789ab -------";
const original = `Original subject\n\n${separator}\nOriginal body`;
const splits = [
  { name: "replaced second description", description: `First subject\n\nIt mentions ${separator} inline.\n  ${separator}`, secondDescription: `Second subject\n\nSecond body,\nover two lines.` },
  // As "Keep original description" does, the second description is the revision's own.
  { name: "original second description kept", description: separator, secondDescription: undefined },
];
for (const { name, description, secondDescription: replaced } of splits) {
  test(`split writes exactly the reviewed descriptions: ${name}`, async () => {
    const t = await setup();
    try {
      await t.jj("describe", "-m", original);
      await Bun.write(join(t.path, "first.txt"), "first\n");
      await Bun.write(join(t.path, "second.txt"), "second\n");
      const revision = await t.revision("@");
      expect(revision.description).toBe(`${original}\n`);
      await t.apply({ kind: "split", revision, files: ["first.txt"], description, secondDescription: replaced ?? revision.description });
      const first = await t.revision(revision.changeId);
      const second = await t.revision(`${first.commitId}+`);
      expect(first.description).toBe(`${description}\n`);
      expect(second.description).toBe(`${replaced ?? original}\n`);
      expect((await t.repo.files(first)).map(file => file.path)).toEqual(["first.txt"]);
      expect((await t.repo.files(second)).map(file => file.path)).toEqual(["second.txt"]);
      // One operation holds both descriptions, so one undo takes back the whole split.
      await t.apply({ kind: "undo", operation: (await t.repo.operations(1))[0]! });
      expect((await t.revision("@")).commitId).toBe(revision.commitId);
      expect((await t.repo.snapshot(`present(${second.changeId})`)).revisions).toHaveLength(0);
    } finally { await t.cleanup(); }
  });
}

test("a replaced split description with a line starting JJ: is refused before jj drops it", async () => {
  const t = await setup();
  try {
    await Bun.write(join(t.path, "first.txt"), "first\n");
    await Bun.write(join(t.path, "second.txt"), "second\n");
    const revision = await t.revision("@");
    const before = await t.repo.operationId();
    for (const [description, secondDescription] of [[separator, "Second"], ["First", `Second\n\n${separator}`], ["First", "JJ: note"]] as const) {
      await expect(t.repo.prepare({ kind: "split", revision, files: ["first.txt"], description, secondDescription }))
        .rejects.toThrow('jj drops lines that start with "JJ:" from split descriptions');
    }
    expect(await t.repo.operationId()).toBe(before);
  } finally { await t.cleanup(); }
});
