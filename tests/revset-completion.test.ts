import { expect, test } from "bun:test";
import { mkdtemp, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { InputRenderable } from "@opentui/core";
import { revsetCompletions, applyCompletion, bookmarkNameCompletions, historyCompletions } from "../src/revisions/revset-completion";
import { fileRevsetHistory, memoryRevsetHistory, recordRevset, revsetHistoryLimit, type RevsetHistoryStore } from "../src/revisions/revset-history";
import { Repository } from "../src/repository/repository";
import { fitText, textWidth } from "../src/ui/ellipsis-text";
import { fixture } from "./fixture";
import { createUiFixture, pressEscape, type UiFixture } from "../tooling/ui";
const target = "c".repeat(40);
const list = ["main", "map", "release-", "feature/topic"].map(name => ({ name, remote: "", targets: [target], conflict: false }));
list.push({ name: "main", remote: "origin", targets: [target], conflict: false });
const bookmarks = { bookmarks: list };

test("completion replaces only the cursor token and preserves surrounding expression", () => {
  const value = "ancestors(ma) | @";
  const items = revsetCompletions(value, 12, bookmarks);
  expect(items.map(item => item.label)).toEqual(["main", "main@origin", "map"]);
  expect(applyCompletion(value, items[0]!)).toEqual({ value: "ancestors(main) | @", cursor: 14 });
  expect(applyCompletion("maIN | @", revsetCompletions("maIN | @", 2, bookmarks)[0]!).value).toBe("main | @");
  expect(revsetCompletions("zz", 2, bookmarks)).toEqual([]);
  for (const value of ["@..ma | @", "@::ma | @"]) {
    expect(applyCompletion(value, revsetCompletions(value, 5, bookmarks)[0]!).value).toBe(value.replace("ma", "main"));
  }
  expect(applyCompletion('ancestors("ma") | @', revsetCompletions('ancestors("ma") | @', 13, bookmarks)[0]!).value).toBe("ancestors(main) | @");
  expect(revsetCompletions("'ma", 3, bookmarks)[0]?.text).toBe("main");
});

test("bookmark name completions list local bookmarks, prefix matches first, and say where each moves from", () => {
  const here = "a".repeat(40), there = "b".repeat(40);
  const local = [
    { name: "feature/main-fix", remote: "", targets: [there], conflict: false },
    { name: "main", remote: "", targets: [there], conflict: false },
    { name: "maint", remote: "", targets: [here], conflict: false },
    { name: "main", remote: "origin", targets: [there], conflict: false },
    { name: "gone", remote: "", targets: [], conflict: false },
  ];
  const items = bookmarkNameCompletions("main", local, here);
  expect(items.map(item => item.label)).toEqual(["maint", "feature/main-fix"]);
  expect(items[0]?.detail).toBe("already here");
  expect(items[1]?.detail).toBe(`move from ${there.slice(0, 8)}`);
  expect(applyCompletion("ma", bookmarkNameCompletions("ma", local, here)[0]!).value).toBe("main");
  expect(bookmarkNameCompletions("", local, here)).toHaveLength(3);
});

test("quoted bookmarks, remote symbols, existing calls, and escaped quotes", () => {
  expect(revsetCompletions("release", 7, bookmarks)[0]?.text).toBe('"release-"');
  expect(revsetCompletions("feature", 7, bookmarks)[0]?.text).toBe('"feature/topic"');
  expect(revsetCompletions("main@o", 6, bookmarks)[0]?.text).toBe("main@origin");
  const quoted = 'parents("feature/to") | @';
  expect(applyCompletion(quoted, revsetCompletions(quoted, 19, bookmarks)[0]!).value).toBe('parents("feature/topic") | @');
  expect(applyCompletion("anc(@)", revsetCompletions("anc(@)", 3, {})[0]!).value).toBe("ancestors(@)");
  const weird = [{ name: 'odd"name', remote: "remote-", targets: [target], conflict: false }];
  expect(revsetCompletions('"odd\\"', 6, { bookmarks: weird })[0]?.text).toBe('"odd\\"name"@"remote-"');
});

test("a bookmark deleted locally but still tracked remotely is not offered", () => {
  const deleted = [
    { name: "feature", remote: "", targets: [], conflict: false },
    { name: "feature", remote: "origin", targets: [target], conflict: false },
  ];
  expect(revsetCompletions("feat", 4, { bookmarks: deleted }).map(item => item.label)).toEqual(["feature@origin"]);
});

test("functions show signatures and place the cursor between parentheses that take arguments", () => {
  const [ancestors] = revsetCompletions("ance | @", 4, {});
  expect(ancestors).toMatchObject({ kind: "function", label: "ancestors(x, [depth])", detail: "same as ::x" });
  expect(applyCompletion("ance | @", ancestors!)).toEqual({ value: "ancestors() | @", cursor: 10 });
  const [all] = revsetCompletions("al", 2, {});
  expect(applyCompletion("al", all!)).toEqual({ value: "all()", cursor: 5 });
});

test("matching symbols with the same insertion keep the first suggestion", () => {
  const symbols = { ...bookmarks, tags: ["main", "feature/topic", "main@origin"], aliases: [{ name: "main", definition: "@" }] };
  const items = revsetCompletions("ma", 2, symbols);
  expect(items.filter(item => item.text === "main").map(item => item.kind)).toEqual(["bookmark"]);
  // The quoted tag and the remote bookmark have the same label but insert different expressions.
  expect(items.filter(item => item.label === "main@origin").map(item => item.text)).toEqual(["main@origin", '"main@origin"']);
  expect(revsetCompletions('"feat', 5, symbols).map(item => item.kind)).toEqual(["bookmark"]);
});

test("aliases and tags complete alongside bookmarks", () => {
  const symbols = {
    tags: ["v1.0", "release"],
    aliases: [{ name: "wip", definition: "description(wip)" }, { name: "by(x, y)", definition: "author(x)\n  | committer(y)" }, { name: "mine_open()", definition: "mine() & ~::trunk()" }],
  };
  const tags = revsetCompletions("v1", 2, symbols);
  expect(tags).toMatchObject([{ kind: "tag", label: "v1.0", text: '"v1.0"', detail: "tag" }]);
  expect(revsetCompletions("rel", 3, { ...symbols, ...bookmarks }).map(item => [item.label, item.kind])).toEqual([["release", "tag"], ["release-", "bookmark"]]);
  expect(revsetCompletions("wi", 2, symbols)[0]).toMatchObject({ kind: "alias", text: "wip", detail: "alias: description(wip)" });
  const by = revsetCompletions("x | b", 5, symbols).find(item => item.kind === "alias")!;
  expect(by).toMatchObject({ label: "by(x, y)", detail: "alias: author(x) | committer(y)" });
  expect(applyCompletion("x | b", by)).toEqual({ value: "x | by()", cursor: 7 });
  expect(applyCompletion("mine_o", revsetCompletions("mine_o", 6, symbols)[0]!).value).toBe("mine_open()");
  // Inside a quoted or remote symbol only names apply, never functions or aliases.
  expect(revsetCompletions('"wi', 3, symbols)).toEqual([]);
});

test("history suggests recent expressions that extend the whole input", () => {
  const history = ["main | @", "mine()", "all()"];
  expect(historyCompletions("all()", history, true).map(item => item.text)).toEqual(["main | @", "mine()"]);
  expect(historyCompletions("mi", history, false).map(item => item.text)).toEqual(["mine()"]);
  expect(applyCompletion("m", historyCompletions("m", history, false)[0]!)).toEqual({ value: "main | @", cursor: 8 });
  expect(recordRevset(history, "  all() ")).toEqual(["all()", "main | @", "mine()"]);
  expect(recordRevset(history, " ")).toEqual(history);
  expect(recordRevset(Array.from({ length: revsetHistoryLimit }, (_, index) => `${index}`), "new")).toHaveLength(revsetHistoryLimit);
});

test("history files keep each repository's entries and tolerate a missing file", async () => {
  const directory = await mkdtemp(join(tmpdir(), "jj-evolved-history-"));
  try {
    const path = join(directory, "state", "revset-history.json");
    const first = fileRevsetHistory("/repo/one", path), second = fileRevsetHistory("/repo/two", path);
    expect(await first.load()).toEqual([]);
    expect(await first.record("all()")).toEqual(["all()"]);
    expect(await first.record("main")).toEqual(["main", "all()"]);
    await second.record("tags()");
    expect(await first.load()).toEqual(["main", "all()"]);
    expect(await second.load()).toEqual(["tags()"]);
    expect(JSON.parse(await readFile(path, "utf8"))).toEqual({ repositories: { "/repo/one": ["main", "all()"], "/repo/two": ["tags()"] } });
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("two app instances on one repository both keep the revsets they apply", async () => {
  const directory = await mkdtemp(join(tmpdir(), "jj-evolved-history-"));
  try {
    const path = join(directory, "revset-history.json");
    const first = fileRevsetHistory("/repo", path), second = fileRevsetHistory("/repo", path);
    await Promise.all([first.load(), second.load()]);
    await first.record("mine()");
    // The second instance loaded before the first recorded, but recording merges with the file as it is now.
    expect(await second.record("tags()")).toEqual(["tags()", "mine()"]);
    expect(await first.record("all()")).toEqual(["all()", "tags()", "mine()"]);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("a corrupt history file is backed up before a fresh one replaces it", async () => {
  const directory = await mkdtemp(join(tmpdir(), "jj-evolved-history-"));
  try {
    const path = join(directory, "revset-history.json");
    const store = fileRevsetHistory("/repo/one", path);
    for (const corrupt of ["{ not json", '["not", "a", "history"]']) {
      await writeFile(path, corrupt);
      expect(await store.load()).toEqual([]);
      // Loading alone leaves the file untouched.
      expect(await readFile(path, "utf8")).toBe(corrupt);
      expect(await store.record("mine()")).toEqual(["mine()"]);
      expect(JSON.parse(await readFile(path, "utf8"))).toEqual({ repositories: { "/repo/one": ["mine()"] } });
      const backups = (await readdir(directory)).filter(name => name.endsWith(".bak"));
      expect(backups).toHaveLength(1);
      expect(backups[0]).toStartWith("revset-history.json.");
      expect(await readFile(join(directory, backups[0]!), "utf8")).toBe(corrupt);
      await rm(join(directory, backups[0]!));
    }
    // A valid file is rewritten in place, without a backup.
    await store.record("all()");
    expect((await readdir(directory)).filter(name => name.endsWith(".bak"))).toEqual([]);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("a revset applied before the saved history loads is merged with it, not overwritten", async () => {
  const directory = await mkdtemp(join(tmpdir(), "jj-evolved-history-"));
  try {
    const path = join(directory, "revset-history.json");
    let root = "";
    let releaseLoad = () => {};
    const loadGate = new Promise<void>(resolve => { releaseLoad = resolve; });
    const records: string[] = [];
    // The repository root is only known once the fixture exists; the load is held until then.
    const store: RevsetHistoryStore = {
      load: async () => { await loadGate; return fileRevsetHistory(root, path).load(); },
      record: async expression => { records.push(expression); return fileRevsetHistory(root, path).record(expression); },
    };
    await using ui = await createUiFixture({ width: 80, height: 24, revsetHistory: store });
    root = ui.repo.root;
    await writeFile(path, JSON.stringify({ repositories: { [root]: ["mine()"], "/other/repo": ["tags()"] } }));
    ui.key("L"); ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
    await ui.type("all()");
    ui.key("RETURN");
    await ui.until("revset: all()");
    await ui.until("Ready.");
    await Bun.sleep(50);
    // Nothing is recorded until the saved history has loaded.
    expect(records).toEqual([]);
    releaseLoad();
    const deadline = performance.now() + 3000;
    while (!records.length && performance.now() < deadline) await Bun.sleep(10);
    await Bun.sleep(50);
    expect(JSON.parse(await readFile(path, "utf8"))).toEqual({ repositories: { [root]: ["all()", "mine()"], "/other/repo": ["tags()"] } });
    // The prompt offers both the loaded and the newly applied revset.
    ui.key("L");
    await ui.until("1 recent revset");
    expect(ui.screen.captureCharFrame()).toContain("mine()");
    ui.key("ESCAPE");
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("the repository lists local tags and configured aliases, without jj's internal ones", async () => {
  const f = await fixture();
  try {
    await f.jj("tag", "set", "v1.0", "-r", "@-");
    await f.jj("config", "set", "--repo", 'revset-aliases."by(x, y)"', "author(x)");
    await f.jj("config", "set", "--repo", "revset-aliases.wip", "description(wip)");
    const { tags, aliases } = await (await Repository.open(f.path)).revsetSymbols();
    expect(tags).toEqual(["v1.0"]);
    expect(aliases).toContainEqual({ name: "by(x, y)", definition: "author(x)" });
    expect(aliases).toContainEqual({ name: "wip", definition: "description(wip)" });
    expect(aliases.map(alias => alias.name)).toContain("trunk()");
    expect(aliases.some(alias => alias.name.startsWith("builtin_"))).toBe(false);
  } finally {
    await f.cleanup();
  }
});

test("80-column revset completion types, cycles, applies, cancels and preserves invalid view", async () => {
  await using ui = await createUiFixture({ width: 80, height: 24, prepare: async f => {
    await f.jj("bookmark", "create", "main", "-r", "@");
    await f.jj("bookmark", "create", "map", "-r", "@-");
  } });
  const operation = await ui.repo.operationId();
  ui.key("L");
  ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
  await ui.type("ma");
  await ui.until("4 suggestions");
  const input = ui.node("prompt-input") as InputRenderable;
  ui.key("TAB"); expect(input.value).toBe("main");
  // A render between presses must not restart the cycle.
  await ui.screen.renderOnce();
  ui.key("TAB"); expect(input.value).toBe("main@git");
  ui.key("TAB", { shift: true }); expect(input.value).toBe("main");
  ui.key("RETURN");
  await ui.until("revset: main");
  await ui.until("Ready.");
  ui.key("L"); ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
  await ui.type("does_not_exist");
  await ui.until("No suggestions");
  ui.key("TAB"); expect(input.value).toBe("does_not_exist");
  ui.key("RETURN"); await ui.until("doesn't exist");
  await Bun.sleep(20);
  expect(ui.screen.captureCharFrame()).toContain("revset: main");
  expect(input.value).toBe("does_not_exist");
  await ui.escape();
  await ui.until("revset: main");
  expect(ui.screen.renderer.root.findDescendantById("action-overlay")?.visible).toBe(false);
  expect(await ui.repo.operationId()).toBe(operation);
});

test("arrow keys choose aliases, tags and signatures as you type; reopening offers recent revsets", async () => {
  await using ui = await createUiFixture({ width: 80, height: 24, prepare: async f => {
    await f.jj("tag", "set", "v1.0", "-r", "@-");
    await f.jj("config", "set", "--repo", "revset-aliases.zz_initial", 'description("Initial")');
  } });
  ui.key("L"); ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
  const input = ui.node("prompt-input") as InputRenderable;
  await ui.type("zz");
  await ui.until("alias: description(\"Initial\")");
  ui.key("ARROW_DOWN"); expect(input.value).toBe("zz_initial");
  ui.key("RETURN");
  await ui.until("revset: zz_initial");
  await ui.until("Ready.");

  ui.key("L"); ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
  await ui.type("v1");
  await ui.until("v1.0");
  ui.key("ARROW_DOWN"); expect(input.value).toBe('"v1.0"');
  ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
  await ui.type("ancestors");
  await ui.until("ancestors(x, [depth])");
  ui.key("ARROW_DOWN"); expect(input.value).toBe("ancestors()");
  expect(input.cursorOffset).toBe("ancestors(".length);
  await ui.type("@");
  ui.key("RETURN");
  await ui.until("revset: ancestors(@)");
  await ui.until("Ready.");

  // Reopening lists earlier expressions, most recent first, excluding the active one.
  ui.key("L");
  await ui.until("1 recent revset");
  expect(ui.screen.captureCharFrame()).not.toContain("Tab/↓");
  expect(ui.screen.captureCharFrame()).toContain("zz_initial");
  ui.key("ARROW_UP"); expect(input.value).toBe("zz_initial");
  ui.key("ESCAPE");
  await ui.until("revset: ancestors(@)");
  // Typing filters history to expressions extending the input, above the token completions.
  ui.key("L"); ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
  await ui.type("zz_");
  await ui.until("recent");
  ui.key("ARROW_DOWN"); expect(input.value).toBe("zz_initial");
  ui.key("ESCAPE");
});

// The screen column each drawn row's `detail` starts at, from the drawn spans, which say how many columns each takes.
function detailColumns(ui: UiFixture, detail: RegExp) {
  return ui.screen.captureSpans().lines.flatMap(line => {
    let column = 0;
    for (const span of line.spans) {
      const at = span.text.search(detail);
      // What comes before the detail in its span is spaces, one column each.
      if (at >= 0) return [column + at];
      column += span.width;
    }
    return [];
  });
}

// A wide character takes two columns and a combining mark none, so a label padded to its length pushed its detail out
// of line with the other rows.
test("completion rows line up their details whatever columns the labels take, and cut a label past 36", async () => {
  const long = `description("${"wide".repeat(8)}日本")`;
  await using ui = await createUiFixture({ width: 80, height: 24,
    revsetHistory: memoryRevsetHistory(['description("日本")', 'description("e\u0301")', "@-", long]),
    prepare: async f => {
      await f.jj("bookmark", "create", "y日本", "-r", "@");
      await f.jj("bookmark", "create", '"y🚀"', "-r", "@");
      await f.jj("bookmark", "create", '"ye\u0301"', "-r", "@");
      await f.jj("bookmark", "create", "yab", "-r", "@");
    } });
  ui.key("L");
  await ui.until("4 recent revsets");
  // The label column is 36 wide, the longest label being cut to it, after the two columns of the "> " marker.
  expect(detailColumns(ui, /recent$/)).toEqual([1 + 2 + 36 + 2, 41, 41, 41]);
  expect(ui.screen.captureCharFrame()).toContain(`${fitText(long, 36, ui.screen.renderer.widthMethod)}  recent`);
  await pressEscape(ui.screen);
  await ui.until("j/k move");

  ui.key("j");
  await ui.settled();
  ui.key("B");
  await ui.until("Set bookmark ─");
  await ui.type("y");
  await ui.until("yab");
  const columns = detailColumns(ui, /move from/);
  expect(columns).toHaveLength(4);
  expect(new Set(columns).size).toBe(1);
  // The names follow the lanes and a space; "y🚀" and "y日本" are the widest, five columns each, then a space either side.
  const row = ui.screen.captureCharFrame().split("\n").find(line => line.includes(" yab "))!;
  expect(columns[0]).toBe(textWidth(row.slice(0, row.indexOf(" yab ")), ui.screen.renderer.widthMethod) + 1 + 5 + 2);
});

test("help lists the revset completion keys in prompt notation", async () => {
  await using ui = await createUiFixture({ width: 200, height: 120 });
  ui.key("?");
  await ui.until("In menus and prompts");
  const frame = ui.screen.captureCharFrame();
  expect(frame).toMatch(/Tab, \^N\/\^P +Next \/ previous revset suggestion/);
  expect(frame).toContain("Shift-Tab and arrows also work");
});
