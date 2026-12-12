// After cargo build --manifest-path desktop/Cargo.toml, run: bun desktop/e2e.ts
import assert from "node:assert/strict";
import { mkdir, mkdtemp } from "node:fs/promises";
import { join } from "node:path";
import { fixture } from "./fixtures";

const binary = join(import.meta.dir, "target", "debug", `jj-evolved-desktop${process.platform === "win32" ? ".exe" : ""}`);
const artifacts = join(import.meta.dir, "..", "artifacts", "desktop");
await mkdir(artifacts, { recursive: true });
const out = await mkdtemp(join(artifacts, "run-"));
console.log(`Desktop scripts, trees, screenshots and jj evidence: ${out}`);

// Keyed events pump the app while waiting on the actual repository worker.
// Rune's script timestamps only space inputs on its virtual frame clock.
const wait = (key: string) => ({ type: "move", key, wait_s: 15 });
const tap = (key: string) => ({ type: "tap", key, wait_s: 15, hold: 0 });
const press = (name: string, cmd = false) => ({ type: "key", name, cmd });
const escape = press("Escape");
const replace = (paste: string) => [tap("description"), press("a", true), { paste }];
const title = "Rank aliases and exact matches";
type Event = ReturnType<typeof wait | typeof press> | { paste: string };
type Element = { key?: string; text?: string; label?: string; fill?: string; exiting?: boolean };
type Accessible = { key?: string; states?: string[]; children?: Accessible[] };

function selected(node: Accessible, key: string): boolean {
  if (node.key === key) return !!node.states?.includes("selected");
  return !!node.children?.some(child => selected(child, key));
}

const { root, cleanup } = await fixture();
async function jj(...args: string[]) {
  return (await Bun.$`JJ_CONFIG="" jj --ignore-working-copy --no-pager --color=never ${args}`.cwd(root).quiet()).text().trim();
}
const log = (rev: string, template = "commit_id") => jj("log", "--no-graph", "-r", rev, "-T", template);
async function snapshot() {
  const [ops, graph] = await Promise.all([
    jj("op", "log", "-n", "2", "--no-graph", "-T", 'id ++ "\\n"'),
    log("all()", 'commit_id ++ " " ++ if(current_working_copy, "@ ") ++ bookmarks ++ " " ++ description.first_line() ++ "\\n"'),
  ]);
  const [head, parent] = ops.split(/\r?\n/);
  assert(head && parent, "Expected two operations in the fixture");
  return { head, parent, graph: graph.split(/\r?\n/) };
}

async function run(name: string, steps: Event[], writes: boolean | "network" = false, preset = "jjui",
    { size = "1340x850", config = "" } = {}) {
  console.log(name);
  const base = join(out, name);
  const fps = 5;
  const script = [wait("revision-0"), ...steps].map((event, i) => ({ t: i / fps, ...event }));
  const before = await snapshot();
  await Bun.write(`${base}.script.json`, JSON.stringify(script, null, 2));
  const proc = Bun.spawn([
    binary, "--repo", root, "--settle", "--size", size, "--scale", "1", "--fps", String(fps),
    "--script", `${base}.script.json`, "--at", String((script.length + 1) / fps),
    "--tree", `${base}.tree.json`, "--snap", `${base}.png`,
  ], {
    env: { ...process.env, JJ_CONFIG: "", JJ_EDITOR: undefined, JJ_EVOLVED_DESKTOP_CONFIG: config, JJ_EVOLVED_KEYS: preset },
    stdout: "inherit", stderr: "inherit", timeout: 60_000,
  });
  const status = await proc.exited;
  const after = await snapshot();
  await Bun.write(`${base}.jj.json`, JSON.stringify({ before, after }, null, 2));
  assert.equal(status, 0, `${name}: desktop exited with ${status}`);
  const tree: { elements: Element[]; accessibility: Accessible; warnings: unknown[]; settle: { ready: boolean; timedOut: boolean } } =
    await Bun.file(`${base}.tree.json`).json();
  assert(tree.settle.ready && !tree.settle.timedOut, `${name}: app did not settle`);
  assert.deepEqual(tree.warnings, [], `${name}: Rune reported layout warnings`);
  assert(Bun.file(`${base}.png`).size > 0, `${name}: missing screenshot`);
  if (writes) {
    assert.notEqual(after.head, before.head, `${name}: no operation applied`);
    if (writes !== "network") assert.equal(after.parent, before.head, `${name}: expected exactly one new operation`);
  } else {
    assert.deepEqual(after, before, `${name}: unexpected repository change`);
  }
  // Rune keeps inert, exiting elements in the paint tree during transitions.
  const elements = tree.elements.filter(e => !e.exiting);
  const find = (key: string) => elements.find(e => e.key === key);
  assert(!find("diff-error") && !find("review-error") && !find("dismiss-error"), `${name}: error in rendered UI`);
  return {
    before, after, find,
    selected(...keys: string[]) {
      for (const key of keys) assert(selected(tree.accessibility, key), `${name}: ${key} not selected`);
    },
    shows(...texts: string[]) {
      for (const text of texts) assert(elements.some(e => e.text?.includes(text)), `${name}: missing text "${text}"`);
    },
    excludes(text: string) {
      assert(!elements.some(e => e.text?.includes(text)), `${name}: unexpected text "${text}"`);
    },
  };
}

async function undo(action: string, graph: string[]) {
  const restored = await run(`undo-${action}`, [press("u"), tap("review-apply")], true);
  assert.deepEqual(restored.after.graph, graph, `Undo ${action} must restore commits, working copy and bookmarks`);
  restored.selected("revision-0");
  restored.shows(title, "Operation undone");
}

try {
  const unified = await run("unified", [tap("diff-unified")]);
  unified.selected("revision-0", "diff-unified");
  unified.shows("Rank exact matches above prefixes", "label.startsWith(query)");
  assert.equal(unified.find("file-3")?.label, "added tests/rank.test.ts");
  const alias = await run("workspace-alias", [tap("revision-1"), tap("switch"), { paste: join(root, "src") }, press("Enter")]);
  alias.selected("revision-1");
  assert(!alias.find("tab-1"), "A subdirectory should reuse the workspace tab");
  const config = join(root, "..", "settings");
  const broken = '{"theme":';
  const prefs = join(config, "preferences.json");
  await Bun.write(prefs, broken);
  const settings = await run("settings-error", [tap("theme"), tap("settings-error")], false, "jjui", { config, size: "920x600" });
  settings.shows("Cannot load", "Using defaults without saving");
  assert.equal(await Bun.file(prefs).text(), broken);

  const legacy = await run("legacy", [press("Enter")], false, "legacy");
  assert.equal(legacy.find("inspector-expand")?.label, "Show revision graph");
  assert(!legacy.find("description") && !legacy.find("revision-0"));
  const tokyo = await run("tokyo", [press("t"), tap("theme-tokyonight"), tap("file-1")]);
  tokyo.selected("revision-0", "file-1");
  assert.notEqual(tokyo.find("app")?.fill, unified.find("app")?.fill);
  const files = await run("files", [tap("file-check-0"), tap("file-check-2"), tap("file-actions")]);
  files.shows("2 selected", "Restore from another revision");
  const revsets = await run("revsets", [tap("filter"), { paste: "book" }, press("Tab")]);
  revsets.shows("bookmarks()", "Local bookmark targets");

  const split = await run("split", [tap("theme"), tap("revision-1"), tap("file-0"), tap("diff-split")]);
  split.selected("revision-1", "file-0", "diff-split");
  assert(!split.find("file-1"), "Old revision's files still visible");
  split.shows("const names = [place.name];", "const names = [place.name, ...place.aliases];");

  const filtered = await run("filter-recovery", [
    tap("filter"), { paste: "invalid(" }, tap("apply-filter"), wait("filter-error"),
    tap("preset-3"), tap("apply-filter"), wait("toggle-conflicts"),
  ]);
  filtered.selected("revision-0");
  assert(!filtered.find("revision-1") && !filtered.find("filter-error"));
  filtered.shows("conflicts()", "Reconcile map and mobile limits", "Conflicts vs first parent",
    "src/config.ts", "conflict 1 of 1");

  const partial = await run("partial-squash", [
    tap("squash"), tap("preview"), tap("move-1"), tap("save-description"), wait("review-apply"),
  ]);
  partial.shows("Squash 1 file", "src/search.ts", "Source remains");

  const description = `${title}\n\nPrefer York to Yorktown.`;
  const originalChange = await log("@", "change_id");
  const described = await run("describe", [press("Enter"), ...replace(description), tap("save-description")], true);
  described.shows(title, "Description saved");
  assert.equal(await log("@", "description"), description);
  assert.equal(await log("@", "change_id"), originalChange);

  const operations = await run("operations", [tap("operations"), tap("timeline-entry-1")]);
  assert(operations.find("timeline-output") && operations.find("timeline-restore"));
  const versions = await run("evolution", [press("v"), wait("timeline-entry-1")]);
  versions.shows(title, "Rank exact matches above prefixes");
  const opRestore = [tap("operations"), tap("timeline-entry-1"), wait("timeline-output"), tap("timeline-restore"), wait("review-apply")];
  const opReview = await run("operation-restore-preview", opRestore);
  opReview.shows("Restore repository to operation", described.before.head.slice(0, 12));
  const opRestored = await run("operation-restore", [...opRestore, tap("review-apply")], true);
  assert.equal(await log("@", "description"), "Rank exact matches above prefixes");
  await undo("operation-restore", opRestored.before.graph);
  const status = await run("status", [press("w"), wait("timeline-output")]);
  status.shows("src/rank.ts", "tests/rank.test.ts");

  const bookmarks = await run("bookmarks", [tap("bookmarks")]);
  bookmarks.shows("Bookmarks", "search", "docs");
  const create = [tap("bookmarks"), tap("refs-set"), tap("refs-name"), { paste: "atlas-preview" }, tap("refs-submit"), wait("review-apply")];
  const bookmark = await run("bookmark-preview", create);
  bookmark.shows("Create bookmark", "atlas-preview");
  const created = await run("bookmark-apply", [...create, tap("review-apply")], true);
  assert.equal(await log("atlas-preview"), await log("@"));
  await undo("bookmark", created.before.graph);

  const paths = await run("file-filter", [tap("file-0"), press("/"), tap("file-query"), { paste: "rank" }]);
  paths.shows("Filter changed files", "src/rank.ts", "tests/rank.test.ts");
  const history = await run("file-history", [tap("file-0"), press("H"), wait("go-back")]);
  history.shows('files(root-file:"src/rank.ts")', "Match alternate city names");
  const restore = [tap("file-3"), press("r"), wait("review-apply")];
  const reviewed = await run("restore-preview", restore);
  reviewed.shows("Restore files", "Delete tests/rank.test.ts (absent from the source)");
  const restored = await run("restore-apply", [...restore, tap("review-apply")], true);
  assert(!await Bun.file(join(root, "tests/rank.test.ts")).exists());
  assert(await Bun.file(join(root, "src/rank.ts")).exists());
  await undo("restore", restored.before.graph);

  const splitRevision = [tap("file-3"), press("s"), tap("split-first"), { paste: "Add ranking tests" }];
  const editing = await run("split-revision", splitRevision);
  editing.shows("First change · 1", "Second change · 3", "Add ranking tests");
  const first = await log("@");
  const divided = await run("split-apply", [...splitRevision, tap("preview-split"), tap("review-apply")], true);
  assert.equal(await log("@-", "description"), "Add ranking tests");
  assert.equal(await log("@", "description"), description);
  assert.equal(await jj("diff", "-r", "@-", "--summary"), "A tests/rank.test.ts");
  assert.equal(await jj("diff", "--summary", "--from", first, "--to", "@"), "");
  await undo("split", divided.before.graph);
  const scopedAbsorb = [tap("file-0"), press("A"), wait("review-apply")];
  const absorb = await run("absorb-preview", scopedAbsorb);
  absorb.shows("Absorb changes", "Only some edits in src/rank.ts will move.", "Score partial name matches",
    "Remaining in source", "tests/rank.test.ts");
  assert(absorb.find("absorb-summary") && !absorb.find("absorb-details"));
  const details = await run("absorb-details", [...scopedAbsorb, tap("review-details")]);
  details.shows("Receiving revisions:", "Projected changes:", "Changed commits:");
  const noop = await run("absorb-noop", [tap("file-3"), press("A"), wait("absorb-summary"), press("Enter", true)]);
  noop.shows("Nothing to absorb");
  assert(!noop.find("review-apply"));
  const mixed = await run("absorb-selection", [tap("file-check-0"), tap("file-check-3"), press("A"), wait("review-apply")]);
  mixed.shows("1 partly absorbed", "1 unchanged");
  const priorParent = await log("@-");
  const absorbed = await run("absorb-apply", [tap("file-0"), press("A"), tap("review-apply")], true);
  assert.notEqual(await log("@-"), priorParent);
  assert.equal(await jj("diff", "--summary", "--from", first, "--to", "@"), "");
  await undo("absorb", absorbed.before.graph);

  // The fixture's mobile and map siblings both change the same line. Preview
  // that conflict, then move the independent docs head for the clean rewrite.
  const conflict = await run("conflict-preview", [
    tap("revision-7"), tap("rebase"), tap("revision-8"), tap("preview"), wait("review-apply"),
  ]);
  conflict.shows("Before", "After", "New conflict", "1 new conflict", "Trim suggestions on mobile");

  const [docs, search, working] = await Promise.all([log("docs", "change_id"), log("search"), log("@")]);
  const rebase = [tap("revision-10"), tap("rebase"), tap("revision-1"), tap("preview"), wait("review-apply")];
  const preview = await run("rebase-preview", rebase);
  preview.shows("Before", "After", "No new conflicts", "Add a quickstart for offline search", "Match alternate city names");
  const cancelled = await run("rebase-cancel", [...rebase, tap("review-back"), escape]);
  cancelled.selected("revision-10");
  assert(!cancelled.find("preview") && !cancelled.find("review"));
  const moved = await run("rebase-apply", [...rebase, press("Enter", true)], true);
  moved.shows("Rebase applied", "Add a quickstart for offline search");
  assert.equal(await log("docs-"), search);
  assert.equal(await log("docs", "change_id"), docs);
  assert.equal(await log("@"), working);
  await undo("rebase", moved.before.graph);

  const combined = "Match aliases and rank exact results first";
  const squash = [wait("file-3"), tap("squash"), tap("preview"), ...replace(combined), tap("save-description"), wait("review-apply")];
  const review = await run("squash-preview", squash);
  review.shows("Before", "After", "No new conflicts", title, combined);
  // Return to the editor, request discard, confirm, then leave target mode.
  const back = await run("squash-cancel", [...squash, escape, escape, escape, escape]);
  back.selected("revision-0");
  assert(!back.find("preview") && !back.find("description") && !back.find("review"));
  const squashed = await run("squash-apply", [...squash, tap("review-apply")], true);
  squashed.shows(combined, "Squash applied");
  assert.equal(await log("search", "description"), combined);
  assert.equal(await log("@-"), await log("search"));
  assert.equal(await log(`present(${originalChange})`), "", "Squash should abandon the source");
  assert.equal(await jj("diff", "--summary", "--from", working, "--to", "search"), "", "Squash lost changes");
  await undo("squash", squashed.before.graph);

  const child = await run("new", [press("n")], true);
  child.shows("No changes in this revision");
  assert.equal(await log("@-"), working);
  assert.equal(await log("@", "empty"), "true");
  const edited = await run("edit", [tap("revision-1"), tap("edit")], true);
  edited.shows(title, "label.startsWith(query)");
  assert.equal(await log("@"), working);

  const remote = join(root, "..", "origin.git");
  await Bun.$`git init --bare ${remote}`.quiet();
  await Bun.$`JJ_CONFIG="" jj git remote add origin ${remote}`.cwd(root).quiet();
  const git = await run("git", [tap("git"), wait("ref-0")]);
  git.shows("Sync with trunk", "Fetch from origin");
  const publish = [tap("git"), wait("ref-0"), press("n"), tap("refs-name"), press("a", true),
    { paste: "atlas-publish" }, tap("refs-submit"), wait("review-apply")];
  const ready = await run("publish-preview", publish);
  ready.shows("Publish revision", "atlas-publish", "origin", title);
  ready.excludes("Prefer York to Yorktown.");
  assert.equal((await Bun.$`git --git-dir=${remote} branch --list`.quiet()).text(), "");
  // Publishing can perform separate local and remote updates; check the
  // remote ref, rather than assuming a single JJ operation.
  const published = await run("publish-apply", [...publish, tap("review-apply")], "network");
  published.shows("Published atlas-publish to origin");
  assert.equal((await Bun.$`git --git-dir=${remote} rev-parse refs/heads/atlas-publish`.quiet()).text().trim(), working);

  // Keep this editor inside the disposable fixture. Even if cancellation
  // regresses it exits without saving, rather than opening a real window.
  const editor = JSON.stringify([process.execPath, "-e", "setTimeout(() => process.exit(1), 10000)"]);
  await jj("config", "set", "--repo", "ui.editor", editor);
  const stopped = await run("stop-external", [press("D"), wait("stop-external"), tap("close-0"), tap("stop-external")]);
  stopped.shows("External operation stopped", title);
  assert(!stopped.find("stop-external"));
  const interrupted = await run("escape-external", [press("D"), wait("stop-external"), escape]);
  interrupted.shows("External operation stopped", title);

  // One sibling changes the same line as the source. Absorbing into the
  // common parent creates conflicts in the sibling and its child.
  const change = (...args: string[]) => Bun.$`JJ_CONFIG="" jj ${args}`.cwd(root).quiet();
  await change("new", "-m", "Set the search timeout");
  const timeout = join(root, "timeout.txt");
  await Bun.write(timeout, "30\n");
  await change("new", "-m", "Allow more time on mobile");
  await Bun.write(timeout, "60\n");
  await change("new", "-m", "Test mobile timeouts");
  await change("new", "@--", "-m", "Reduce the default timeout");
  await Bun.write(timeout, "15\n");
  await change("status");
  const risky = await run("absorb-conflict", [press("A"), wait("review-apply")]);
  assert(risky.find("review-caution"));
  risky.shows("2 new conflicts", "Set the search timeout");
  assert.notEqual(risky.find("review-apply")?.fill, absorb.find("review-apply")?.fill);
  const compact = await run("compact-warning", [press("A"), wait("review-apply"), tap("review-details")], false, "jjui", { size: "920x600" });
  compact.shows("2 new conflicts", "Show summary", "conflict roots");
  console.log("Desktop end-to-end checks passed.");
} finally {
  await cleanup();
}
