import { expect, spyOn, test } from "bun:test";
import { InputRenderable, SelectRenderable, TextRenderable, TextareaRenderable } from "@opentui/core";
import { createTestRenderer } from "@opentui/core/testing";
import { createApp } from "../src/app";
import { Repository } from "../src/repository/repository";
import { jjuiBindings, legacyBindings, parseKeybindings, type Keybindings } from "../src/ui/keybindings";
import { fixture } from "./fixture";

async function setup(kittyKeyboard = false, bindings?: Keybindings) {
  const f = await fixture();
  const screen = await createTestRenderer({ width: 100, height: 30, kittyKeyboard });
  const repo = await Repository.open(f.path);
  const app = createApp(screen.renderer, repo, undefined, undefined, bindings);
  await app.start();
  async function until(text: string) {
    for (let attempt = 0; attempt < 150; attempt++) {
      await screen.renderOnce();
      const frame = screen.captureCharFrame();
      if (frame.includes(text)) return frame;
      await Bun.sleep(10);
    }
    throw new Error(`Expected screen to contain ${text}:\n${screen.captureCharFrame()}`);
  }
  async function overlayReady(text: string) {
    await until(text);
    for (let attempt = 0; attempt < 150; attempt++) {
      await screen.renderOnce();
      const overlay = screen.renderer.root.findDescendantById("action-overlay");
      const feedback = screen.renderer.root.findDescendantById("action-overlay-feedback");
      if (overlay?.visible && feedback && !feedback.visible) return;
      await Bun.sleep(10);
    }
    throw new Error(`Expected overlay to finish loading ${text}:\n${screen.captureCharFrame()}`);
  }
  async function prompt(value: string, review = false) {
    screen.mockInput.pressKey("a", { ctrl: true });
    screen.mockInput.pressKey("k", { ctrl: true });
    await screen.mockInput.typeText(value);
    if (screen.renderer.root.findDescendantById("description-input")?.visible) screen.mockInput.pressKey("s", { ctrl: true }); else screen.mockInput.pressEnter();
    if (review) await overlayReady("Review before applying");
    else {
      // The prompt closes when its work is done, and the message slot then says what happened.
      const overlay = screen.renderer.root.findDescendantById("action-overlay");
      for (let attempt = 0; attempt < 300 && overlay?.visible; attempt++) { await screen.renderOnce(); await Bun.sleep(10); }
      if (overlay?.visible) throw new Error(`Expected the prompt to close:\n${screen.captureCharFrame()}`);
      await app.settled();
      await screen.renderOnce();
    }
  }
  function chooser() {
    const value = screen.renderer.root.findDescendantById("action-choices");
    if (!(value instanceof SelectRenderable)) throw new Error("Missing action picker");
    return value;
  }
  function choose(name: string) {
    const picker = chooser();
    for (let index = 0; index < picker.options.length; index++) {
      const selected = picker.getSelectedOption();
      if ((selected?.value ?? selected?.name) === name) { screen.mockInput.pressEnter(); return; }
      screen.mockInput.pressKey("j");
    }
    throw new Error(`Missing choice: ${name}`);
  }
  async function closed() {
    const overlay = screen.renderer.root.findDescendantById("action-overlay");
    for (let attempt = 0; attempt < 150 && overlay?.visible; attempt++) { await screen.renderOnce(); await Bun.sleep(10); }
    if (overlay?.visible) throw new Error(`Expected the overlay to close:\n${screen.captureCharFrame()}`);
  }
  return { f, screen, repo, app, until, settled: async () => { await app.settled(); await screen.renderOnce(); }, overlayReady, prompt, chooser, choose, closed, cleanup: async () => { app.stop(); screen.renderer.destroy(); await f.cleanup(); } };
}

test("absorb menu preview cancels, rejects stale state, refreshes and applies", async () => {
  const t = await setup();
  try {
    await Bun.write(`${t.f.path}/hello.txt`, "absorbed through the UI\n");
    await Bun.write(`${t.f.path}/leftover.txt`, "keep this edit\n");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("+ absorbed through the UI");
    const operation = await t.repo.operationId();
    t.screen.mockInput.pressKey(" ");
    t.choose("Absorb into ancestors");
    await t.until("Absorb from");
    expect(await t.repo.operationId()).toBe(operation);
    let sawRemainder = false;
    for (let page = 0; page < 20; page++) {
      await t.screen.waitForVisualIdle();
      if (t.screen.captureCharFrame().includes("Remaining in source:")) { sawRemainder = true; break; }
      t.screen.mockInput.pressKey("\x1b[6~");
    }
    expect(sawRemainder).toBe(true);
    t.screen.mockInput.pressEscape();
    await t.until("Esc close");
    expect(t.chooser().getSelectedOption()?.value).toBe("Absorb into ancestors");
    t.screen.mockInput.pressEscape();
    await t.closed();
    await t.until("Change preview");
    expect(await t.repo.operationId()).toBe(operation);
    t.screen.mockInput.pressKey("A");
    await t.until("Absorb from");
    await t.f.jj("bookmark", "create", "external");
    t.screen.mockInput.pressEnter();
    await t.until("Repository changed since this preview");
    t.screen.mockInput.pressKey("p");
    await t.overlayReady("Review before applying");
    t.screen.mockInput.pressEnter();
    await t.until("into its ancestors");
    expect(await t.f.jj("file", "show", "-r", "feature", "hello.txt")).toBe("absorbed through the UI\n");
    const current = (await t.repo.snapshot("@")).revisions[0];
    if (!current) throw new Error("Missing working copy");
    expect(await t.repo.diff(current)).toContain("+keep this edit");
  } finally { await t.cleanup(); }
}, 15_000);

test("absorb follows the working copy when an unnamed filtered source disappears", async () => {
  const t = await setup();
  try {
    await t.f.jj("describe", "-m", "");
    await Bun.write(`${t.f.path}/hello.txt`, "all absorbed\n");
    t.screen.mockInput.pressKey("L");
    await t.prompt("@");
    t.screen.resize(80, 24);
    t.screen.mockInput.pressKey("A");
    await t.until("Absorb from");
    t.screen.mockInput.pressEnter();
    await t.until("into its ancestors");
    const current = (await t.repo.snapshot("@")).revisions[0];
    if (!current) throw new Error("Missing working copy");
    await t.until(current.changeId.slice(0, 8));
    expect(t.screen.captureCharFrame()).toContain("revset: all()");
    expect(await t.repo.diff(current)).toBe("");
  } finally { await t.cleanup(); }
}, 15_000);

test("evolution menu and shortcut browse description patches without changing repository state", async () => {
  const t = await setup();
  try {
    await t.f.jj("describe", "-m", "Evolution rename");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("Evolution rename");
    await t.settled();
    const operation = await t.repo.operationId();
    t.screen.mockInput.pressKey(" ");
    t.choose("Change evolution");
    await t.until("Changes introduced in this version:");
    await t.screen.waitForVisualIdle();
    t.screen.mockInput.pressKey("\x1b[6~");
    await t.until("+ Evolution rename");
    t.screen.mockInput.pressKey("j");
    await t.until("new empty commit");
    expect(await t.repo.operationId()).toBe(operation);
    expect(t.screen.captureCharFrame()).toContain("Esc back");
    t.screen.mockInput.pressEscape();
    await t.until("Esc close");
    expect(t.chooser().getSelectedOption()?.value).toBe("Change evolution");
    t.screen.mockInput.pressEscape();
    await t.closed();
    await t.until("Change preview");
    t.screen.resize(80, 24);
    t.screen.mockInput.pressKey("v");
    await t.until("Change evolution");
    expect(t.screen.captureCharFrame()).toContain("Esc close");
    t.screen.mockInput.pressEscape();
    expect(await t.repo.operationId()).toBe(operation);
  } finally { await t.cleanup(); }
}, 15_000);

for (const close of [false, true]) test(`late evolution previews are ignored, overlay closed=${close}`, async () => {
  const t = await setup();
  const started = Promise.withResolvers<void>();
  const gate = Promise.withResolvers<void>();
  const original = t.repo.evolutionDiff.bind(t.repo);
  let blockedCommit = "";
  t.repo.evolutionDiff = async (operation, entry) => {
    if (entry.commitId === blockedCommit) {
      started.resolve();
      await gate.promise;
      return "OUTDATED EVOLUTION PREVIEW";
    }
    return original(operation, entry);
  };
  try {
    await t.f.jj("describe", "-m", "Newest evolution version");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("Newest evolution version");
    await t.settled();
    const current = (await t.repo.snapshot("@")).revisions[0];
    if (!current) throw new Error("Missing working copy");
    blockedCommit = current.commitId;
    t.screen.mockInput.pressKey("v");
    await started.promise;
    await t.overlayReady("Change evolution");
    t.screen.mockInput.pressKey("j");
    await t.until("Selection preview");
    if (close) t.screen.mockInput.pressEscape();
    gate.resolve();
    await t.until(close ? "Change preview" : "Selection preview");
    await t.screen.waitForVisualIdle();
    expect(t.screen.captureCharFrame()).not.toContain("OUTDATED EVOLUTION PREVIEW");
    if (close) expect(t.screen.captureCharFrame()).not.toContain("Change evolution");
  } finally { gate.resolve(); await t.cleanup(); }
}, 15_000);

test("evolution loads older versions through the picker after an external rewrite", async () => {
  const t = await setup();
  try {
    for (let version = 0; version < 51; version++) await t.f.jj("describe", "-m", `History version ${version}`);
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("History version 50");
    await t.settled();
    t.screen.mockInput.pressKey("v");
    await t.until("Change evolution");
    await t.overlayReady("Change evolution");
    await t.f.jj("describe", "-m", "Later external version");
    const operation = await t.repo.operationId();
    t.choose("Load older versions");
    await t.overlayReady("History version 0");
    const chooser = t.screen.renderer.root.findDescendantById("action-choices");
    if (!(chooser instanceof SelectRenderable)) throw new Error("Missing version picker");
    expect(chooser.options).toHaveLength(52);
    expect(chooser.getSelectedOption()?.name).toContain("History version 0");
    expect(chooser.options.some(option => option.name.includes("Later external version"))).toBe(false);
    expect(chooser.options.some(option => option.name === "Load older versions")).toBe(false);
    expect(await t.repo.operationId()).toBe(operation);
  } finally { await t.cleanup(); }
}, 15_000);

test("keyboard browsing, status, help, revsets and empty state at 80x24", async () => {
  const t = await setup();
  try {
    await t.until("Empty change.");
    t.screen.mockInput.pressKey("j");
    await t.until("+ hello from jj-evolved");
    t.screen.mockInput.pressKey("w");
    await t.until("Working-copy status");
    await t.until("Working copy");
    t.screen.mockInput.pressKey("?");
    await t.until("Help · ");
    t.screen.mockInput.pressEscape();
    await Bun.sleep(50);
    t.screen.mockInput.pressKey("L");
    await t.until("Esc cancel");
    t.screen.mockInput.pressEscape();
    await Bun.sleep(50);
    await t.screen.renderOnce();
    expect(t.screen.captureCharFrame()).not.toContain("Esc cancel");
    t.screen.mockInput.pressKey("L");
    await t.prompt("none()");
    await t.until("No revisions match");
    t.screen.mockInput.pressKey("L");
    await t.prompt("");
    await t.until("3 revisions");
    t.screen.resize(80, 24);
    await t.screen.renderOnce();
    const frame = t.screen.captureCharFrame();
    expect(frame).toContain("jj-evolved");
    expect(frame).toContain("Revisions");
    expect(frame).toContain("q quit");
    expect(frame).toContain("┬");
    expect(frame).toContain("┴");
    expect(frame).not.toContain("┐┌");
    expect(frame).not.toContain("┘└");
  } finally { await t.cleanup(); }
}, 15_000);

test("keyboard describe, immediate new and external refresh", async () => {
  const t = await setup();
  try {
    t.screen.mockInput.pressEnter();
    await t.until("Describe");
    await t.prompt("Renamed in the TUI");
    const parent = (await t.repo.snapshot("@")).revisions[0];
    if (!parent) throw new Error("Missing parent");
    expect(parent.description.trim()).toBe("Renamed in the TUI");
    t.screen.mockInput.pressKey("n");
    await t.until("Created a new change");
    await t.until("4 revisions");
    await t.settled();
    const child = (await t.repo.snapshot("@")).revisions[0];
    if (!child) throw new Error("Missing child");
    expect((await t.repo.snapshot("all()")).revisions).toHaveLength(4);
    expect(child.description.trim()).toBe("");
    expect(child.parents).toEqual([parent.commitId]);
    const frame = t.screen.captureCharFrame();
    expect(frame).toContain("Created a new change");
    expect(frame).toContain(child.changeId.slice(0, 8));
    expect(frame).not.toContain("Create child");
    expect(frame).not.toContain("Confirm operation");
    await t.f.jj("describe", "-m", "External edit");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("External edit");
  } finally { await t.cleanup(); }
}, 15_000);

test("action menu edits the selected description and switches the working copy", async () => {
  const t = await setup();
  try {
    t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressKey(" ");
    t.choose("Describe");
    await t.until("Describe");
    await t.prompt("Edited parent description");
    expect((await t.repo.snapshot("feature")).revisions[0]?.description.trim()).toBe("Edited parent description");
    expect((await t.repo.snapshot("@")).revisions[0]?.description.trim()).toBe("Next change");
    t.screen.mockInput.pressKey(" ");
    t.choose("Edit (make working copy)");
    await t.until("Review before applying");
    t.screen.mockInput.pressEnter();
    await t.until("is now the working copy");
    expect((await t.repo.snapshot("@")).revisions[0]?.description.trim()).toBe("Edited parent description");
  } finally { await t.cleanup(); }
}, 15_000);

test("e switches the working copy immediately without a confirmation prompt", async () => {
  const t = await setup();
  try {
    const target = (await t.repo.snapshot("feature")).revisions[0]?.changeId;
    t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressKey("e");
    await t.until("is now the working copy");
    expect((await t.repo.snapshot("@")).revisions[0]?.changeId).toBe(target);
    expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
  } finally { await t.cleanup(); }
}, 15_000);

test("opens on the jj log default revset and an empty filter restores it", async () => {
  const f = await fixture();
  await f.jj("config", "set", "--repo", "revsets.log", "@");
  const screen = await createTestRenderer({ width: 100, height: 30 });
  const app = createApp(screen.renderer, await Repository.open(f.path));
  async function until(text: string) {
    for (let attempt = 0; attempt < 150; attempt++) {
      await screen.renderOnce();
      if (screen.captureCharFrame().includes(text)) return;
      await Bun.sleep(10);
    }
    throw new Error(`Expected screen to contain ${text}:\n${screen.captureCharFrame()}`);
  }
  try {
    await app.start();
    await until("revset: @  ·  1 revisions");
    for (const value of ["all()", ""]) {
      screen.mockInput.pressKey("L");
      screen.mockInput.pressKey("a", { ctrl: true });
      screen.mockInput.pressKey("k", { ctrl: true });
      await screen.mockInput.typeText(value);
      screen.mockInput.pressEnter();
      await until(value ? "revset: all()  ·  3 revisions" : "revset: @  ·  1 revisions");
    }
  } finally { app.stop(); screen.renderer.destroy(); await f.cleanup(); }
}, 15_000);

test("invalid revset preserves history and cancelling description preserves multiline text", async () => {
  const t = await setup();
  try {
    t.screen.mockInput.pressKey("L");
    t.screen.mockInput.pressKey("a", { ctrl: true });
    t.screen.mockInput.pressKey("k", { ctrl: true });
    await t.screen.mockInput.typeText("invalid(((");
    t.screen.mockInput.pressEnter();
    await t.until("Failed to parse revset");
    expect(t.screen.captureCharFrame()).toContain(`revset: ${await t.repo.logRevset()}`);
    expect(t.screen.captureCharFrame()).toContain("Next change");
    t.screen.mockInput.pressEscape();
    await Bun.sleep(50);
    await t.f.jj("describe", "-m", "First line\nSecond line");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.settled();
    t.screen.mockInput.pressEnter();
    await t.until("Enter newline");
    expect((t.screen.renderer.root.findDescendantById("description-input") as TextareaRenderable).plainText).toBe("First line\nSecond line");
    t.screen.mockInput.pressEscape();
    expect((await t.repo.snapshot("@")).revisions[0]?.description).toContain("Second line");
  } finally { await t.cleanup(); }
}, 15_000);

test("an older diff cannot replace a newer selection", async () => {
  const f = await fixture();
  const screen = await createTestRenderer({ width: 100, height: 30 });
  const repo = await Repository.open(f.path);
  const gate = Promise.withResolvers<void>();
  const started = Promise.withResolvers<void>();
  let first = true;
  const originalDiff = repo.diff.bind(repo);
  const delayed = spyOn(repo, "diff").mockImplementation(async (revision, files) => {
    if (first) {
      first = false;
      started.resolve();
      await gate.promise;
    }
    return originalDiff(revision, files);
  });
  const app = createApp(screen.renderer, repo);
  try {
    const loading = app.start();
    await started.promise;
    screen.mockInput.pressKey("j");
    for (let attempt = 0; attempt < 100; attempt++) {
      await screen.renderOnce();
      if (screen.captureCharFrame().includes("+ hello from jj-evolved")) break;
      await Bun.sleep(10);
    }
    expect(screen.captureCharFrame()).toContain("+ hello from jj-evolved");
    gate.resolve();
    await loading;
    await screen.renderOnce();
    expect(screen.captureCharFrame()).toContain("+ hello from jj-evolved");
  } finally {
    gate.resolve();
    delayed.mockRestore();
    app.stop();
    screen.renderer.destroy();
    await f.cleanup();
  }
}, 15_000);

test("rapid selection moves read only the settled revision and revisits render cached diffs at once", async () => {
  const f = await fixture();
  // Counts jj spawns, so the reads must be CLI ones even when a helper is built.
  const helper = process.env.JJ_EVOLVED_HELPER;
  process.env.JJ_EVOLVED_HELPER = "off";
  const screen = await createTestRenderer({ width: 100, height: 30 });
  const repo = await Repository.open(f.path);
  const spawn = spyOn(Bun, "spawn");
  const diffs = () => spawn.mock.calls.filter(([command]) => Array.isArray(command) && command.includes("--git")).map(([command]) => (command as string[])[(command as string[]).indexOf("--revision") + 1]);
  const app = createApp(screen.renderer, repo, undefined, undefined, undefined, { refreshIntervalMs: 0 });
  try {
    await app.start();
    const [current, initial, root] = (await repo.snapshot("all()")).revisions;
    if (!current || !initial || !root) throw new Error("Expected fixture revisions");
    expect(diffs()).toEqual([current.commitId]);
    screen.mockInput.pressKey("j"); screen.mockInput.pressKey("j"); screen.mockInput.pressKey("k");
    for (let attempt = 0; attempt < 100 && !screen.captureCharFrame().includes("+ hello from jj-evolved"); attempt++) { await Bun.sleep(10); await screen.renderOnce(); }
    expect(screen.captureCharFrame()).toContain("+ hello from jj-evolved");
    await Bun.sleep(100);
    expect(diffs()).toEqual([current.commitId, initial.commitId]);
    screen.mockInput.pressKey("k");
    await screen.renderOnce();
    expect(screen.captureCharFrame()).toContain("Empty change.");
    screen.mockInput.pressKey("j");
    await screen.renderOnce();
    expect(screen.captureCharFrame()).toContain("+ hello from jj-evolved");
    expect(diffs()).toHaveLength(2);
    for (const refresh of [() => screen.mockInput.pressKey("r", { ctrl: true }), () => screen.renderer.emit("focus")]) {
      const count = diffs().length;
      refresh();
      for (let attempt = 0; attempt < 100 && diffs().length === count; attempt++) await Bun.sleep(10);
      expect(diffs().slice(count)).toEqual([initial.commitId]);
      for (let attempt = 0; attempt < 100 && !screen.captureCharFrame().includes("Ready."); attempt++) { await Bun.sleep(10); await screen.renderOnce(); }
    }
  } finally {
    if (helper === undefined) delete process.env.JJ_EVOLVED_HELPER; else process.env.JJ_EVOLVED_HELPER = helper;
    spawn.mockRestore();
    app.stop();
    screen.renderer.destroy();
    await f.cleanup();
  }
}, 15_000);

test("action menu creates and renames a bookmark, then undo recovers the old name", async () => {
  const t = await setup();
  try {
    t.screen.mockInput.pressKey(" ");
    await t.until("Actions");
    t.choose("Set bookmark");
    await t.until("Set bookmark ─");
    await t.screen.mockInput.typeText("keyboard-bookmark");
    t.screen.mockInput.pressEnter();
    await t.until("Created bookmark ");
    expect((await t.repo.bookmarks()).some(b => b.name === "keyboard-bookmark")).toBe(true);
    t.screen.mockInput.pressKey("b");
    await t.until("Bookmarks");
    await t.overlayReady("Bookmarks");
    t.choose("keyboard-bookmark");
    await t.until("Rename bookmark");
    t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressEnter();
    await t.until("New bookmark name");
    t.screen.mockInput.pressKey("a", { ctrl: true });
    t.screen.mockInput.pressKey("k", { ctrl: true });
    await t.screen.mockInput.typeText("renamed-in-ui");
    t.screen.mockInput.pressEnter();
    await t.until("Review before applying");
    t.screen.mockInput.pressEnter();
    await t.until("Renamed bookmark ");
    expect((await t.repo.bookmarks()).some(b => b.name === "renamed-in-ui")).toBe(true);
    t.screen.mockInput.pressKey("u");
    await t.until("Undo preview");
    t.screen.mockInput.pressEnter();
    await t.until("Undid the last operation.");
    expect((await t.repo.bookmarks()).some(b => b.name === "keyboard-bookmark")).toBe(true);
    t.screen.mockInput.pressKey("o");
    await t.until("Operation history");
    await t.overlayReady("Operation history");
    t.screen.mockInput.pressEnter();
    await t.until("Restore this operation");
    t.screen.mockInput.pressEscape();
    await Bun.sleep(50);
  } finally { await t.cleanup(); }
}, 15_000);

test("B types a new bookmark into the row and creates it; Tab picks an existing one and reviews the move", async () => {
  const t = await setup();
  try {
    const first = (await t.repo.snapshot("all()")).revisions.find(revision => revision.workingCopy)!;
    t.screen.mockInput.pressKey("B");
    await t.until("Set bookmark ─");
    await t.screen.mockInput.typeText("stack-top");
    t.screen.mockInput.pressEnter();
    await t.until("[stack-top");
    expect((await t.repo.bookmarks()).find(b => b.name === "stack-top" && !b.remote)?.targets).toEqual([first.commitId]);

    t.screen.mockInput.pressKey("j");
    await t.settled();
    t.screen.mockInput.pressKey("B");
    await t.until("Set bookmark ─");
    await t.screen.mockInput.typeText("stack");
    await t.until("move from");
    const suggestions = t.screen.renderer.root.findDescendantById("bookmark-suggestions");
    let owner = suggestions?.parent;
    while (owner && owner.id !== "revisions") owner = owner.parent;
    expect(owner?.id).toBe("revisions");
    t.screen.mockInput.pressTab();
    await t.screen.renderOnce();
    t.screen.mockInput.pressEnter();
    await t.until("Review before applying");
    expect(t.screen.captureCharFrame()).toContain("bookmark-move stack-top");
    // Escape returns to the name in the row, ready to submit again.
    t.screen.mockInput.pressEscape();
    await t.until("Set bookmark ─");
    const input = t.screen.renderer.root.findDescendantById("bookmark-input");
    if (!(input instanceof InputRenderable)) throw new Error("Missing inline bookmark editor");
    expect(input.value).toBe("stack-top");
    t.screen.mockInput.pressEnter();
    await t.until("Review before applying");
    t.screen.mockInput.pressEnter();
    await t.until("Moved bookmark ");
    const moved = (await t.repo.bookmarks()).find(b => b.name === "stack-top" && !b.remote)?.targets;
    expect(moved).toHaveLength(1);
    expect(moved).not.toEqual([first.commitId]);
  } finally { await t.cleanup(); }
}, 15_000);

test("Escape and h return from a bookmark's actions to the bookmark list before closing", async () => {
  const t = await setup();
  try {
    t.screen.mockInput.pressKey("b");
    await t.overlayReady("Git remotes");
    expect(t.screen.captureCharFrame()).toContain("Esc close");
    t.choose("feature");
    await t.until("Move bookmark");
    expect(t.screen.captureCharFrame()).toContain("Esc back");
    t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressEscape();
    await t.until("Esc close");
    expect(t.chooser().getSelectedOption()?.name).toBe("feature");
    expect(t.screen.captureCharFrame()).not.toContain("Move bookmark");
    t.choose("feature");
    await t.until("Move bookmark");
    t.screen.mockInput.pressKey("h");
    await t.until("Esc close");
    expect(t.chooser().getSelectedOption()?.name).toBe("feature");
    t.choose("feature");
    t.choose("Rename bookmark");
    await t.until("New bookmark name");
    expect(t.screen.captureCharFrame()).toContain("Esc back");
    t.screen.mockInput.pressEscape();
    await t.until("Move bookmark");
    expect(t.chooser().getSelectedOption()?.name).toBe("Rename bookmark");
    t.screen.mockInput.pressEscape();
    await t.until("Esc close");
    t.screen.mockInput.pressEscape();
    await t.closed();
    expect((await t.repo.bookmarks()).some(b => b.name === "feature")).toBe(true);
  } finally { await t.cleanup(); }
}, 15_000);

test("Escape returns from operation actions to the operation list with the same operation selected", async () => {
  const t = await setup();
  try {
    t.screen.mockInput.pressKey("o");
    await t.overlayReady("Operation history");
    t.screen.mockInput.pressKey("j");
    const name = t.chooser().getSelectedOption()?.name;
    expect(name).not.toContain("@ ");
    t.screen.mockInput.pressEnter();
    await t.until("Restore this operation");
    expect(t.screen.captureCharFrame()).toContain("Esc back");
    t.screen.mockInput.pressEscape();
    await t.until("Esc close");
    expect(t.screen.captureCharFrame()).not.toContain("Restore this operation");
    expect(t.chooser().getSelectedIndex()).toBe(1);
    expect(t.chooser().getSelectedOption()?.name).toBe(name);
    t.screen.mockInput.pressEscape();
    await t.closed();
  } finally { await t.cleanup(); }
}, 15_000);

test("stale action confirmation refuses to edit and cancellation keeps the working copy", async () => {
  const t = await setup();
  try {
    const original = (await t.repo.snapshot("@")).revisions[0];
    t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressKey(" ");
    t.choose("Edit (make working copy)");
    await t.until("Review before applying");
    t.screen.mockInput.pressEscape();
    await t.until("Esc close");
    expect(t.chooser().getSelectedOption()?.value).toBe("Edit (make working copy)");
    t.screen.mockInput.pressEscape();
    await t.closed();
    expect((await t.repo.snapshot("@")).revisions[0]?.commitId).toBe(original?.commitId);
    t.screen.mockInput.pressKey(" ");
    t.choose("Edit (make working copy)");
    await t.until("Review before applying");
    await t.f.jj("bookmark", "create", "external");
    t.screen.mockInput.pressEnter();
    await t.until("Repository changed");
    expect((await t.repo.snapshot("@")).revisions[0]?.commitId).toBe(original?.commitId);
  } finally { await t.cleanup(); }
}, 15_000);

test("keyboard file selection splits a change and squashes it back", async () => {
  const t = await setup();
  try {
    await Bun.write(`${t.f.path}/one.txt`, "one\n");
    await Bun.write(`${t.f.path}/two.txt`, "two\n");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.settled();
    const original = (await t.repo.snapshot("@")).revisions[0];
    if (!original) throw new Error("Missing original");
    t.screen.mockInput.pressKey(" ");
    t.choose("Split (choose files)");
    await t.until("Select at least one file first");
    await t.overlayReady("Select at least one file first");
    t.choose("[ ] A one.txt");
    t.choose("Continue with 1 file");
    await t.until("First change description");
    await t.screen.mockInput.typeText("First group");
    t.screen.mockInput.pressEnter();
    await t.until("Keep original description");
    t.choose("Edit second description");
    await t.until("Enter apply");
    expect(String((t.screen.renderer.root.findDescendantById("action-overlay") as import("@opentui/core").BoxRenderable).title).trim()).toBe("Second change description");
    expect(t.screen.captureCharFrame()).toContain("Second change description");
    await t.prompt("Second group", true);
    await t.until("Review before applying");
    await t.until("Second change: Second group");
    t.screen.mockInput.pressEnter();
    await t.until(`Split ${original.changeId.slice(0, 8)}.`);
    const first = (await t.repo.snapshot(original.changeId)).revisions[0];
    if (!first) throw new Error("Missing first split change");
    expect(first.description.trim()).toBe("First group");
    expect((await t.repo.snapshot(`${first.commitId}+`)).revisions[0]?.description.trim()).toBe("Second group");
    expect((await t.repo.files(first)).map(f => f.path)).toEqual(["one.txt"]);
    t.screen.mockInput.pressKey(" ");
    t.choose("Squash");
    await t.until("Destination: Choose a revision");
    t.screen.mockInput.pressEnter();
    await t.until(`${first.changeId.slice(0, 8)} First group`);
    const destinations = t.screen.renderer.root.findDescendantById("history-choices");
    if (!(destinations instanceof SelectRenderable)) throw new Error("Missing destinations");
    for (let i = 0; i < destinations.options.length && destinations.getSelectedOption()?.name !== `${first.changeId.slice(0, 8)} First group`; i++) t.screen.mockInput.pressKey("j");
    expect(destinations.getSelectedOption()?.name).toBe(`${first.changeId.slice(0, 8)} First group`);
    t.screen.mockInput.pressEnter();
    await t.until("Preview ready");
    for (let i = 0; i < 3; i++) t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressEnter();
    await t.until("Squashed ");
    const combined = (await t.repo.snapshot(first.changeId)).revisions[0];
    if (!combined) throw new Error("Missing combined revision");
    expect((await t.repo.files(combined)).map(f => f.path).sort()).toEqual(["one.txt", "two.txt"]);
    expect(await t.f.jj("diff", "--from", original.commitId, "--to", combined.commitId, "--git")).toBe("");
  } finally { await t.cleanup(); }
}, 15_000);

test("the bookmark name is typed in the selected row, and a failed name stays editable there", async () => {
  const t = await setup();
  try {
    t.screen.resize(80, 24);
    t.screen.mockInput.pressKey("B");
    await t.until("Set bookmark ─");
    const overlay = t.screen.renderer.root.findDescendantById("action-overlay");
    const input = t.screen.renderer.root.findDescendantById("bookmark-input");
    const row = t.screen.renderer.root.findDescendantById("revision-row-0");
    if (!overlay || !(input instanceof InputRenderable) || !row) throw new Error("Missing inline bookmark editor");
    expect(overlay.visible).toBe(false);
    expect(input.parent).toBe(row);
    expect(input.focused).toBe(true);
    await t.screen.mockInput.typeText("bad name");
    t.screen.mockInput.pressEnter();
    await t.until('Git cannot use the bookmark name "bad name"');
    expect(input.parent).toBe(row);
    expect(input.value).toBe("bad name");
    t.screen.mockInput.pressKey("a", { ctrl: true });
    t.screen.mockInput.pressKey("k", { ctrl: true });
    await t.screen.mockInput.typeText("fixed-name");
    t.screen.mockInput.pressEnter();
    await t.until("Created bookmark fixed-name.");
    expect(input.parent).toBeNull();
    expect((await t.repo.bookmarks()).some(b => b.name === "fixed-name")).toBe(true);
    await t.until("[fixed-name");
  } finally { await t.cleanup(); }
}, 15_000);

test("rebase form retains fields on stale failure and requires a reviewed preview", async () => {
  const t = await setup();
  try {
    const source = (await t.repo.snapshot("@")).revisions[0];
    if (!source) throw new Error("Missing source");
    t.screen.mockInput.pressKey(" ");
    t.choose("Rebase");
    await t.until("Destination: Choose a revision");
    t.screen.mockInput.pressEnter();
    await t.until("j/k choose");
    const choices = t.screen.renderer.root.findDescendantById("history-choices");
    if (!(choices instanceof SelectRenderable)) throw new Error("Missing destinations");
    for (let i = 0; i < choices.options.length - 1; i++) t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressEnter();
    await t.until("Preview ready");
    t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressEnter();
    await t.until("Preview ready");
    const fields = t.screen.renderer.root.findDescendantById("history-fields");
    if (!(fields instanceof SelectRenderable)) throw new Error("Missing form fields");
    expect(fields.options[1]?.name).toContain("zzzzzzzz");
    expect(fields.options[2]?.name).toContain("Change and descendants");
    await t.f.jj("bookmark", "create", "external-operation");
    t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressEnter();
    await t.until("Repository changed");
    expect(fields.options[1]?.name).toContain("zzzzzzzz");
    expect(fields.options[2]?.name).toContain("Change and descendants");
    expect((await t.repo.snapshot(source.changeId)).revisions[0]?.parents).toEqual(source.parents);
    t.screen.mockInput.pressKey("p");
    await t.until("Preview ready");
    t.screen.mockInput.pressEnter();
    await t.until("Rebased ");
    expect((await t.repo.snapshot(source.changeId)).revisions[0]?.parents).toEqual(["0".repeat(40)]);
    expect(t.screen.renderer.root.findDescendantById("history-form")).toBeUndefined();
  } finally { await t.cleanup(); }
}, 15_000);

test("inline squash reviews a graph destination before applying", async () => {
  const t = await setup();
  try {
    await Bun.write(`${t.f.path}/inline.txt`, "inline squash\n");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.settled();
    const before = await t.repo.operationId();
    t.screen.resize(80, 24);
    t.screen.mockInput.pressKey("S");
    await t.until("Squash from ●");
    t.screen.mockInput.pressEnter();
    await t.until("Choose another destination");
    expect(await t.repo.operationId()).toBe(before);
    t.screen.mockInput.pressKey("j");
    await t.until("Keep destination description");
    expect(t.screen.captureCharFrame()).toContain("Squash: choose destination");
    t.screen.mockInput.pressEnter();
    await t.until("Review before applying");
    await t.until("Current tree");
    await t.until("After squash");
    const treeText = t.screen.renderer.root.findDescendantById("confirmation-trees-after");
    const beforeText = t.screen.renderer.root.findDescendantById("confirmation-trees-before");
    if (!treeText || !beforeText) throw new Error("Missing confirmation trees");
    expect(beforeText.x).toBeLessThan(treeText.x);
    expect(beforeText.y).toBe(treeText.y);
    const beforeColumn = t.screen.renderer.root.findDescendantById("confirmation-trees-before-column");
    if (!beforeColumn) throw new Error("Missing tree border");
    expect(t.screen.captureCharFrame().split("\n")[beforeColumn.y]?.[beforeColumn.x + beforeColumn.width - 1]).toBe("┬");
    const treeFrame = t.screen.captureCharFrame().split("\n");
    for (let y = beforeColumn.y + 1; y < beforeColumn.y + beforeColumn.height - 1; y++) {
      expect(treeFrame[y]?.[beforeColumn.x + beforeColumn.width - 1]).toBe("│");
    }
    t.screen.resize(120, 30);
    await t.screen.renderOnce();
    expect(beforeText.x).toBeLessThan(treeText.x);
    expect(beforeText.y).toBe(treeText.y);
    expect(await t.repo.operationId()).toBe(before);
    t.screen.mockInput.pressEscape();
    await t.until("Enter preview");
    expect(t.screen.captureCharFrame()).toContain("Squash from ●");
    t.screen.mockInput.pressEnter();
    await t.until("Review before applying");
    await t.until("Current tree");
    await t.until("After squash");
    t.screen.mockInput.pressEnter();
    await t.until("Squashed ");
    const target = (await t.repo.snapshot("feature")).revisions[0];
    if (!target) throw new Error("Missing squash destination");
    expect(target.description.trim()).toBe("Initial feature");
    expect((await t.repo.files(target)).map(file => file.path)).toContain("inline.txt");
    expect(t.screen.captureCharFrame()).not.toContain("Squash from ●");
    expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
  } finally { await t.cleanup(); }
}, 15_000);

test("rebase scope marks branches and merges, updates on toggle, and reports filtered descendants", async () => {
  const t = await setup();
  try {
    const source = (await t.repo.snapshot("@")).revisions[0];
    if (!source) throw new Error("Missing source");
    await t.f.jj("new", "-m", "Left descendant");
    const left = (await t.repo.snapshot("@")).revisions[0];
    await t.f.jj("new", source.commitId, "-m", "Right descendant");
    const right = (await t.repo.snapshot("@")).revisions[0];
    if (!left || !right) throw new Error("Missing branches");
    await t.f.jj("new", left.commitId, right.commitId, "-m", "Merged descendant");
    const merge = (await t.repo.snapshot("@")).revisions[0];
    await t.f.jj("new", "root()", "-m", "Unrelated destination");
    const destination = (await t.repo.snapshot("@")).revisions[0];
    if (!merge || !destination) throw new Error("Missing merge or destination");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.settled();
    const snapshot = await t.repo.snapshot("all()");
    const marked = (commitId: string) => {
      const index = snapshot.graph.findIndex(row => row.kind === "revision" && row.revision.commitId === commitId);
      const label = t.screen.renderer.root.findDescendantById(`revision-label-${index}`);
      if (!(label instanceof TextRenderable)) throw new Error("Missing revision label");
      return label.content.chunks.map(chunk => chunk.text).join("").startsWith("● ");
    };
    const before = await t.repo.operationId();
    t.screen.mockInput.pressKey("r");
    await t.until("[ ] include descendants (4 changes)");
    expect(t.screen.captureCharFrame()).toContain("Tab descendants");
    expect(marked(source.commitId)).toBe(true);
    expect(marked(left.commitId)).toBe(false);
    t.screen.mockInput.pressKey("s");
    await t.screen.renderOnce();
    expect(t.screen.captureCharFrame()).toContain("[ ] include descendants");
    t.screen.mockInput.pressTab();
    await t.until("[x] include descendants (4 changes)");
    for (const item of [source, left, right, merge]) expect(marked(item.commitId)).toBe(true);
    expect(marked(destination.commitId)).toBe(false);
    t.screen.mockInput.pressTab();
    await t.until("[ ] include descendants (4 changes)");
    for (const item of [left, right, merge]) expect(marked(item.commitId)).toBe(false);
    t.screen.mockInput.pressEscape();
    await t.until("Cancelled.");
    expect(marked(source.commitId)).toBe(false);

    t.screen.mockInput.pressKey(" ");
    t.choose("Rebase with descendants");
    await t.until("Will rebase 4 changes");
    for (const item of [source, left, right, merge]) expect(marked(item.commitId)).toBe(true);
    t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressEnter();
    await t.until("Only this change");
    await t.until("Choose a destination first.");
    for (const item of [left, right, merge]) expect(marked(item.commitId)).toBe(false);
    t.screen.mockInput.pressEscape();
    await t.until("Change preview");

    t.screen.mockInput.pressKey("L");
    await t.prompt(source.changeId);
    t.screen.resize(80, 24);
    t.screen.mockInput.pressKey("r");
    await t.until("[ ] include descendants");
    t.screen.mockInput.pressTab();
    await t.until("3 outside view");
    expect(t.screen.captureCharFrame()).toContain("[x] include descendants (4 changes)");
    t.screen.mockInput.pressEscape();
    await t.until("Cancelled.");
    expect(await t.repo.operationId()).toBe(before);
  } finally { await t.cleanup(); }
}, 15_000);

test("inline rebase scope, load more and preview toggle follow custom bindings while other keys stay fixed", async () => {
  const bindings = parseKeybindings({ bindings: { rebaseScope: ["x"], togglePreview: ["P"] } });
  const t = await setup(false, bindings);
  try {
    const before = await t.repo.operationId();
    t.screen.mockInput.pressKey("j");
    await t.until("+ hello from jj-evolved");
    t.screen.mockInput.pressKey("r");
    await t.until("[ ] include descendants (2 changes)");
    expect(t.screen.captureCharFrame()).toContain("x descendants");
    const preview = t.screen.renderer.root.findDescendantById("preview");
    if (!preview) throw new Error("Missing preview");
    t.screen.mockInput.pressKey("p");
    await t.screen.renderOnce();
    expect(preview.visible).toBe(true);
    t.screen.mockInput.pressKey("P");
    await t.screen.renderOnce();
    expect(preview.visible).toBe(false);
    expect(t.screen.captureCharFrame()).toContain("Rebase from ●");
    t.screen.mockInput.pressTab();
    t.screen.mockInput.pressKey("s");
    await t.screen.renderOnce();
    expect(t.screen.captureCharFrame()).toContain("[ ] include descendants");
    t.screen.mockInput.pressKey("x");
    await t.until("[x] include descendants (2 changes)");
    t.screen.mockInput.pressKey("x");
    await t.until("[ ] include descendants (2 changes)");
    t.screen.mockInput.pressKey("P");
    await t.screen.renderOnce();
    expect(preview.visible).toBe(true);
    t.screen.mockInput.pressEscape();
    await t.until("Cancelled.");
    expect(await t.repo.operationId()).toBe(before);
    expect(t.screen.captureCharFrame()).not.toContain("Split files");
  } finally { await t.cleanup(); }
}, 15_000);

test("inline rebase cancels without writes, retains a failed destination, and retries", async () => {
  const t = await setup();
  try {
    const source = (await t.repo.snapshot("@")).revisions[0];
    if (!source) throw new Error("Missing source");
    const before = await t.repo.operationId();
    t.screen.mockInput.pressKey("r");
    await t.until("Rebase from ●");
    t.screen.mockInput.pressTab();
    await t.until("[x] include descendants");
    t.screen.mockInput.pressEscape();
    await t.until("Cancelled.");
    expect(await t.repo.operationId()).toBe(before);
    t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressKey("r");
    await t.until("[ ] include descendants");
    t.screen.mockInput.pressTab();
    t.screen.mockInput.pressKey("k");
    // With its descendants, the change cannot move onto one of them; the destination is refused before jj runs.
    t.screen.mockInput.pressEnter();
    await t.until("Choose another destination");
    expect(t.screen.captureCharFrame()).toContain("Rebase from ●");
    expect(await t.repo.operationId()).toBe(before);
    t.screen.mockInput.pressTab();
    await t.until("[ ] include descendants");
    t.screen.mockInput.pressEnter();
    await t.until("Review before applying");
    await t.until("Current tree");
    await t.until("After rebase");
    expect(await t.repo.operationId()).toBe(before);
    t.screen.mockInput.pressEnter();
    await t.until("Rebased ");
    const rebased = (await t.repo.snapshot("feature")).revisions[0];
    const destination = (await t.repo.snapshot(source.changeId)).revisions[0];
    if (!rebased || !destination) throw new Error("Missing rebase result");
    expect(rebased.parents).toEqual([destination.commitId]);
    expect(t.screen.captureCharFrame()).not.toContain("Rebase from ●");
  } finally { await t.cleanup(); }
}, 15_000);

async function bookmarkDragTargets(t: Awaited<ReturnType<typeof setup>>, name = "feature", remote = "") {
  await t.screen.renderOnce();
  const snapshot = await t.repo.snapshot("all()");
  const bookmarks = await t.repo.bookmarks();
  const source = bookmarks.find(bookmark => bookmark.name === name && bookmark.remote === remote);
  const sourceRow = snapshot.graph.findIndex(row => row.kind === "revision" && source?.targets.includes(row.revision.commitId));
  const row = snapshot.graph[sourceRow];
  if (!row || row.kind !== "revision") throw new Error("Missing bookmark source row");
  const badgeIndex = bookmarks.filter(bookmark => bookmark.targets.includes(row.revision.commitId)).findIndex(bookmark => bookmark.name === name && bookmark.remote === remote);
  const badge = t.screen.renderer.root.findDescendantById(`bookmark-${sourceRow}-${badgeIndex}`);
  const targetIndex = snapshot.graph.findIndex(row => row.kind === "revision" && row.revision.workingCopy);
  const target = t.screen.renderer.root.findDescendantById(`revision-row-${targetIndex}`);
  const destination = snapshot.revisions.find(revision => revision.workingCopy);
  if (!badge || !target || !destination) throw new Error("Missing drag target");
  return { badge, target, destination };
}

test("dragging an individual bookmark highlights a change and moves only after confirmation", async () => {
  const t = await setup();
  try {
    await t.f.jj("bookmark", "create", "aaa", "-r", "feature");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.settled();
    const { badge, target, destination } = await bookmarkDragTargets(t);
    const before = await t.repo.bookmarks();
    await t.screen.mockMouse.pressDown(badge.x + 2, badge.y);
    await t.screen.mockMouse.emitMouseEvent("drag", target.x + 2, target.y);
    await t.until("Move feature →");
    expect(t.screen.captureCharFrame()).toContain(`→  @`);
    await t.screen.mockMouse.release(target.x + 2, target.y);
    await t.until("Review before applying");
    expect(await t.repo.bookmarks()).toEqual(before);
    expect(t.screen.captureCharFrame()).toContain("bookmark-move feature");
    t.screen.mockInput.pressEnter();
    await t.until("Moved bookmark ");
    const after = await t.repo.bookmarks();
    expect(after.find(bookmark => bookmark.name === "feature")?.targets).toEqual([destination.commitId]);
    expect(after.find(bookmark => bookmark.name === "aaa")?.targets).toEqual(before.find(bookmark => bookmark.name === "aaa")?.targets);
    await t.until("[feature]");
  } finally { await t.cleanup(); }
}, 15_000);

test("bookmark click, same-change drop, outside drop, Escape and right drag do not move bookmarks", async () => {
  const t = await setup();
  try {
    const { badge, target } = await bookmarkDragTargets(t);
    const before = await t.repo.operationId();
    await t.screen.mockMouse.click(badge.x + 2, badge.y);
    for (const mode of ["same", "outside", "escape", "right"]) {
      const button = mode === "right" ? 2 : 0;
      await t.screen.mockMouse.pressDown(badge.x + 2, badge.y, button);
      await t.screen.mockMouse.emitMouseEvent("drag", badge.x + 3, badge.y, button);
      if (mode === "escape") t.screen.mockInput.pressEscape();
      const x = mode === "outside" ? 90 : mode === "same" ? badge.x + 3 : target.x + 2;
      const y = mode === "same" ? badge.y : target.y;
      await t.screen.mockMouse.release(x, y, button);
      await t.screen.renderOnce();
      expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
      expect(t.screen.captureCharFrame()).not.toContain("release to preview");
      expect(await t.repo.operationId()).toBe(before);
    }
  } finally { await t.cleanup(); }
}, 15_000);

test("bookmark drop confirmation can be cancelled and rejects an external operation", async () => {
  const t = await setup();
  try {
    const { badge, target } = await bookmarkDragTargets(t);
    const before = await t.repo.bookmarks();
    async function drop() {
      await t.screen.mockMouse.drag(badge.x + 2, badge.y, target.x + 2, target.y);
      await t.until("Review before applying");
    }
    await drop();
    t.screen.mockInput.pressEscape();
    await t.until("Empty change.");
    expect(await t.repo.bookmarks()).toEqual(before);
    await drop();
    await t.f.jj("bookmark", "create", "external");
    t.screen.mockInput.pressEnter();
    await t.until("Repository changed");
    expect((await t.repo.bookmarks()).find(bookmark => bookmark.name === "feature")).toEqual(before.find(bookmark => bookmark.name === "feature"));
  } finally { await t.cleanup(); }
}, 15_000);

test("remote bookmark labels stay read-only and overlays block bookmark drags", async () => {
  const t = await setup();
  const remote = `${t.f.path}-remote.git`;
  try {
    t.screen.resize(120, 30);
    // An untracked remote bookmark keeps a badge of its own beside the local one.
    expect(await Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
    await t.f.jj("git", "remote", "add", "origin", remote);
    await t.repo.apply(await t.repo.prepare({ kind: "git-push", remote: "origin", name: "feature" }));
    await t.f.jj("bookmark", "untrack", "feature", "--remote", "origin");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("[feature@origin]");
    const { badge, target } = await bookmarkDragTargets(t, "feature", "origin");
    const before = await t.repo.operationId();
    await t.screen.mockMouse.drag(badge.x + 2, badge.y, target.x + 2, target.y);
    await t.screen.renderOnce();
    expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
    expect(await t.repo.operationId()).toBe(before);
    const local = await bookmarkDragTargets(t);
    t.screen.mockInput.pressKey("b");
    await t.until("Bookmarks");
    await t.overlayReady("Bookmarks");
    await t.screen.mockMouse.drag(local.badge.x + 2, local.badge.y, local.target.x + 2, local.target.y);
    await t.screen.renderOnce();
    expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
    expect(await t.repo.operationId()).toBe(before);
  } finally { await t.cleanup(); await Bun.$`rm -rf ${remote}`.quiet(); }
}, 15_000);

test("bookmark badges and the bookmark browser show sync state, and delete can also delete on the remote", async () => {
  const t = await setup();
  const remote = `${t.f.path}-remote.git`;
  const pushed = async () => {
    const proc = Bun.spawn(["git", "--git-dir", remote, "for-each-ref", "--format=%(refname)"], { stdout: "pipe" });
    return (await new Response(proc.stdout).text()).trim();
  };
  try {
    t.screen.resize(140, 30);
    expect(await Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
    await t.f.jj("git", "remote", "add", "origin", remote);
    await t.f.jj("bookmark", "create", "solo", "-r", "@");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("[solo*]");
    expect(t.screen.captureCharFrame()).toContain("[feature*]");
    await t.repo.apply(await t.repo.prepare({ kind: "git-push", remote: "origin", name: "feature" }));
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("[feature]");
    expect(t.screen.captureCharFrame()).not.toContain("feature@");
    // A drag still moves the collapsed local badge; the remote's badge then stays behind on the old commit.
    const { badge, target } = await bookmarkDragTargets(t);
    await t.screen.mockMouse.drag(badge.x + 2, badge.y, target.x + 2, target.y);
    await t.until("Review before applying");
    t.screen.mockInput.pressEnter();
    await t.until("[feature ↑1]");
    expect(t.screen.captureCharFrame()).toContain("[feature@origin]");
    t.screen.mockInput.pressKey("b");
    await t.overlayReady("Git remotes");
    expect(t.chooser().options.map(option => option.value)).toEqual(["Remotes", "Git remotes", "Bookmarks", "feature", "solo"]);
    // A header is drawn on the second line of its row, below the gap that separates it from the group before.
    expect(t.chooser().options.map(option => option.description)).toEqual([
      "── Remotes ──", "Fetch and push", "── Bookmarks ──", expect.stringContaining("ahead of origin by 1"), expect.stringContaining("local only"),
    ]);
    t.choose("solo");
    await t.until("Push to origin");
    expect(t.chooser().options.map(option => option.value)).toEqual(["Move bookmark", "Rename bookmark", "Delete bookmark", "Push to origin"]);
    // A push from the browser applies at once, like any other push that adds or advances a bookmark.
    t.choose("Push to origin");
    await t.until("Pushed solo to origin");
    expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
    expect(await pushed()).toContain("refs/heads/solo");
    t.screen.mockInput.pressKey("b");
    await t.overlayReady("Git remotes");
    t.choose("feature");
    await t.until("optionally feature@origin");
    expect(t.chooser().options.map(option => option.value)).toEqual(["Move bookmark", "Rename bookmark", "Delete bookmark", "Push to origin", "Untrack feature@origin"]);
    t.choose("Delete bookmark");
    await t.overlayReady("Review before applying");
    expect(t.screen.captureCharFrame()).toContain("Local deletion only. feature@origin stays on the remote");
    expect(t.screen.captureCharFrame()).toContain("r also delete on origin");
    t.screen.mockInput.pressKey("r");
    await t.until("cannot be undone locally");
    expect(t.screen.captureCharFrame()).toContain("r keep it on origin");
    expect(await pushed()).toContain("refs/heads/feature");
    t.screen.mockInput.pressEnter();
    await t.until("Deleted feature here and on origin");
    expect(await pushed()).toBe("refs/heads/solo");
    expect((await t.repo.bookmarks()).some(item => item.name === "feature")).toBe(false);
  } finally { await t.cleanup(); await Bun.$`rm -rf ${remote}`.quiet(); }
}, 15_000);

test("the bookmark browser deletes on every tracking remote and says what untracking a deleted bookmark cancels", async () => {
  const t = await setup();
  const remotes = [`${t.f.path}-origin.git`, `${t.f.path}-up.git`];
  const pushed = async (remote: string) => {
    const proc = Bun.spawn(["git", "--git-dir", remote, "for-each-ref", "--format=%(refname)"], { stdout: "pipe" });
    return (await new Response(proc.stdout).text()).trim();
  };
  try {
    t.screen.resize(140, 30);
    for (const [index, name] of ["origin", "up"].entries()) {
      expect(await Bun.spawn(["git", "init", "--bare", remotes[index]!], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
      await t.f.jj("git", "remote", "add", name, remotes[index]!);
    }
    await t.f.jj("bookmark", "create", "solo", "-r", "@");
    for (const name of ["feature", "solo"]) await t.repo.apply(await t.repo.prepare({ kind: "git-push", remote: "origin", name }));
    const target = (await t.repo.bookmarks()).find(item => item.name === "feature" && !item.remote)!.targets[0]!;
    const resolved = await t.repo.resolve(target, 1);
    if (resolved.kind !== "one") throw new Error("expected one revision");
    await t.repo.apply(await t.repo.prepare({ kind: "git-publish", remote: "up", name: "feature", revision: resolved.revision }));
    await t.f.jj("bookmark", "delete", "solo");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("[solo@origin]");
    // Keys are ignored while the refresh that follows the pushes is still running.
    for (let attempt = 0; attempt < 100 && !t.screen.captureCharFrame().includes("Git remotes"); attempt++) {
      t.screen.mockInput.pressKey("b");
      await Bun.sleep(20);
      await t.screen.renderOnce();
    }
    await t.overlayReady("Git remotes");
    t.choose("solo");
    await t.until("Untrack solo@origin");
    expect(t.chooser().options.map(option => option.value)).toEqual(["Push deletion to origin", "Untrack solo@origin"]);
    expect(t.chooser().options[1]!.description).toBe("Keep solo@origin on the remote; a later push will no longer delete it");
    t.choose("Untrack solo@origin");
    await t.overlayReady("Review before applying");
    expect(t.screen.captureCharFrame()).toContain("a later push will no longer delete it");
    expect(t.screen.captureCharFrame()).not.toContain("The local bookmark and remote target remain");
    t.screen.mockInput.pressEscape();
    await t.until("Push deletion to origin");
    t.screen.mockInput.pressEscape();
    await t.overlayReady("Git remotes");
    // The list comes back with solo selected, and feature is above it.
    t.screen.mockInput.pressKey("k");
    t.choose("feature");
    await t.until("optionally feature@origin, feature@up");
    t.choose("Delete bookmark");
    await t.overlayReady("Review before applying");
    expect(t.screen.captureCharFrame()).toContain("feature@origin and feature@up stay on their remotes");
    expect(t.screen.captureCharFrame()).toContain("r also delete on origin, up");
    t.screen.mockInput.pressKey("r");
    await t.until("one at a time");
    expect(t.screen.captureCharFrame()).toContain("r keep it on origin, up");
    t.screen.mockInput.pressEnter();
    await t.until("Deleted feature here and on origin, up");
    expect(await pushed(remotes[0]!)).toBe("refs/heads/solo");
    expect(await pushed(remotes[1]!)).toBe("");
    expect((await t.repo.bookmarks()).some(item => item.name === "feature")).toBe(false);
  } finally { await t.cleanup(); for (const remote of remotes) await Bun.$`rm -rf ${remote}`.quiet(); }
}, 15_000);

test("a fetch that conflicts a bookmark says so, and the bookmark browser shows it without counts and resolves it", async () => {
  const t = await setup();
  const remote = `${t.f.path}-remote.git`;
  try {
    t.screen.resize(140, 30);
    expect(await Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
    await t.f.jj("git", "remote", "add", "origin", remote);
    // The remote's feature moves to "Upstream work" and the local one to "Local work", so the fetch conflicts it.
    await t.repo.apply(await t.repo.prepare({ kind: "git-push", remote: "origin", name: "feature" }));
    await t.f.jj("new", "feature", "-m", "Upstream work");
    await t.f.jj("bookmark", "create", "upstream", "-r", "@");
    await t.f.jj("git", "push", "--remote", "origin", "--bookmark", "exact:upstream");
    const upstream = (await t.f.jj("log", "--no-graph", "-r", "upstream", "-T", "commit_id")).trim();
    for (const args of [["update-ref", "refs/heads/feature", upstream], ["update-ref", "-d", "refs/heads/upstream"]]) {
      expect(await Bun.spawn(["git", "--git-dir", remote, ...args]).exited).toBe(0);
    }
    await t.f.jj("bookmark", "forget", "--include-remotes", "upstream");
    await t.f.jj("new", "feature", "-m", "Local work");
    await t.f.jj("bookmark", "set", "feature", "-r", "@");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("[feature ↑1]");
    await t.settled();
    t.screen.mockInput.pressKey("g");
    await t.overlayReady("Fetch origin");
    t.screen.mockInput.pressKey("f");
    await t.until("now conflicted: feature");
    await t.until("[feature!]");
    // The log shows the local badge on each target and origin's on its own; the @git mirror adds nothing.
    expect(t.screen.captureCharFrame()).toContain("[feature@origin]");
    expect(t.screen.captureCharFrame()).not.toContain("feature@git");
    t.screen.mockInput.pressKey("b");
    await t.overlayReady("Git remotes");
    const row = t.chooser().options.find(option => option.value === "feature !")!;
    expect(row.description).toStartWith("conflicted with origin · ");
    expect(row.description).not.toContain("behind");
    t.choose("feature !");
    await t.until("Keep local");
    expect(t.chooser().options.map(option => option.value)).toEqual(["Keep local", "Set to feature@origin", "Move bookmark", "Rename bookmark", "Delete bookmark", "Untrack feature@origin"]);
    expect(t.chooser().options[0]!.description).toContain("Local work");
    expect(t.chooser().options[1]!.description).toContain("Upstream work");
    t.choose("Set to feature@origin");
    await t.overlayReady("Review before applying");
    expect(t.screen.captureCharFrame()).toContain(`New target:`);
    t.screen.mockInput.pressEnter();
    await t.until("[feature]");
    const feature = (await t.repo.bookmarks()).find(item => item.name === "feature" && !item.remote)!;
    expect(feature).toMatchObject({ conflict: false, targets: [upstream] });
  } finally { await t.cleanup(); await Bun.$`rm -rf ${remote}`.quiet(); }
}, 15_000);

test("dragging a change previews a rebase and applies only after confirmation", async () => {
  const t = await setup();
  try {
    const { badge, target, destination } = await bookmarkDragTargets(t);
    const snapshot = await t.repo.snapshot("all()");
    const source = snapshot.revisions.find(revision => revision.description.trim() === "Initial feature");
    if (!source) throw new Error("Missing source change");
    const before = await t.repo.operationId();
    await t.screen.mockMouse.pressDown(target.x + 3, badge.y);
    await t.screen.mockMouse.emitMouseEvent("drag", target.x + 3, target.y);
    await t.screen.renderOnce();
    expect(t.screen.captureCharFrame()).toContain("only this change");
    expect(t.screen.captureCharFrame()).toContain("→");
    await t.screen.mockMouse.release(target.x + 3, target.y);
    await t.until("Review before applying");
    await t.overlayReady("Review before applying");
    expect(await t.repo.operationId()).toBe(before);
    t.screen.mockInput.pressEnter();
    await t.until("Rebased ");
    const after = await t.repo.snapshot("all()");
    const moved = after.revisions.find(revision => revision.changeId === source.changeId);
    const parent = after.revisions.find(revision => revision.changeId === destination.changeId);
    if (!parent) throw new Error("Missing destination after rebase");
    expect(moved?.parents).toEqual([parent.commitId]);
  } finally { await t.cleanup(); }
}, 15_000);

test("change clicks, invalid drops, Escape and cancelled previews do not rebase", async () => {
  const t = await setup();
  try {
    const { badge, target } = await bookmarkDragTargets(t);
    const x = target.x + 3;
    const before = await t.repo.operationId();
    await t.screen.mockMouse.click(x, badge.y);
    for (const mode of ["same", "outside", "escape", "right"]) {
      const button = mode === "right" ? 2 : 0;
      await t.screen.mockMouse.pressDown(x, badge.y, button);
      await t.screen.mockMouse.emitMouseEvent("drag", x + 1, badge.y, button);
      if (mode === "escape") t.screen.mockInput.pressEscape();
      await t.screen.mockMouse.release(mode === "outside" ? 90 : x, mode === "same" ? badge.y : target.y, button);
      await t.screen.renderOnce();
      expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
      expect(await t.repo.operationId()).toBe(before);
    }
    await t.screen.mockMouse.drag(x, badge.y, x, target.y);
    await t.until("Review before applying");
    await t.overlayReady("Review before applying");
    t.screen.mockInput.pressEscape();
    await t.until("diff --git");
    expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
    expect(await t.repo.operationId()).toBe(before);
  } finally { await t.cleanup(); }
}, 15_000);

for (const flow of ["new menu", "form"] as const) {
  test(`${flow} closes after a successful write even if refreshing the graph fails`, async () => {
    const t = await setup();
    const source = (await t.repo.snapshot("@")).revisions[0];
    if (!source) throw new Error("Missing source");
    let reload: ReturnType<typeof spyOn<typeof t.repo, "snapshot">> | undefined;
    try {
      if (flow === "new menu") {
        t.screen.mockInput.pressKey(" ");
        await t.until("── Edit ──");
      } else {
        t.screen.mockInput.pressKey(" ");
        t.choose("Rebase");
        await t.until("Destination: Choose a revision");
        t.screen.mockInput.pressEnter();
        await t.until("j/k choose");
        const choices = t.screen.renderer.root.findDescendantById("history-choices");
        if (!(choices instanceof SelectRenderable)) throw new Error("Missing destinations");
        for (let i = 0; i < choices.options.length - 1; i++) t.screen.mockInput.pressKey("j");
        t.screen.mockInput.pressEnter();
        await t.until("Preview ready");
        t.screen.mockInput.pressKey("j");
        t.screen.mockInput.pressKey("j");
      }
      // Preparation itself reads snapshots; fail only the post-write refresh.
      const snapshot = t.repo.snapshot.bind(t.repo);
      const apply = t.repo.apply.bind(t.repo);
      const write = spyOn(t.repo, "apply").mockImplementation(async prepared => {
        await apply(prepared);
        reload = spyOn(t.repo, "snapshot").mockRejectedValue(new Error("Graph unavailable"));
        return null;
      });
      try {
        if (flow === "new menu") t.choose("New child"); else t.screen.mockInput.pressEnter();
        await t.until("Operation succeeded, but refresh failed");
        reload?.mockRestore();
        expect(t.screen.renderer.root.findDescendantById("action-overlay")?.visible).toBe(false);
        expect(t.screen.renderer.root.findDescendantById("history-form")).toBeUndefined();
        const current = (await snapshot("@")).revisions[0];
        if (flow === "new menu") expect(current?.parents).toContain(source.commitId);
        else expect(current?.parents).toEqual(["0".repeat(40)]);
        const operation = await t.repo.operationId();
        t.screen.mockInput.pressEnter();
        await t.until("Change preview");
        expect(await t.repo.operationId()).toBe(operation);
        expect(write).toHaveBeenCalledTimes(1);
      } finally { write.mockRestore(); }
    } finally { reload?.mockRestore(); await t.cleanup(); }
  }, 15_000);
}

const refreshKeys: [string, Keybindings, string][] = [
  ["jjui", jjuiBindings, "refresh failed. Press ^R; do not repeat"],
  ["legacy", legacyBindings, "refresh failed. Press r; do not repeat"],
  ["custom", { ...jjuiBindings, refresh: ["r", "ctrl+r"], rebase: ["R"] }, "refresh failed. Press r; do not repeat"],
  ["unbound", { ...jjuiBindings, refresh: [] }, "refresh failed. Do not repeat the action."],
];
for (const [preset, bindings, hint] of refreshKeys) {
  test(`a failed refresh after a write names the ${preset} refresh key`, async () => {
    const t = await setup(false, bindings);
    let reload: ReturnType<typeof spyOn<typeof t.repo, "snapshot">> | undefined;
    const apply = t.repo.apply.bind(t.repo);
    const write = spyOn(t.repo, "apply").mockImplementation(async prepared => {
      await apply(prepared);
      reload = spyOn(t.repo, "snapshot").mockRejectedValue(new Error("Graph unavailable"));
      return null;
    });
    try {
      t.screen.mockInput.pressKey(" ");
      await t.until("── Edit ──");
      t.choose("New child");
      await t.until(hint);
    } finally { write.mockRestore(); reload?.mockRestore(); await t.cleanup(); }
  }, 15_000);
}

const saveKeys: [string, Keybindings, string][] = [
  ["jjui", jjuiBindings, "Esc again discards, ^S saves."],
  ["custom", { ...jjuiBindings, saveDescription: ["f2"] }, "Esc again discards, f2 saves."],
  ["unbound", { ...jjuiBindings, saveDescription: [] }, "Esc again discards."],
];
for (const [preset, bindings, hint] of saveKeys) {
  test(`leaving the description editor with unsaved text names the ${preset} save key`, async () => {
    const t = await setup(false, bindings);
    try {
      t.screen.mockInput.pressEnter();
      await t.until("Enter newline");
      await t.screen.mockInput.typeText("draft");
      t.screen.mockInput.pressEscape();
      await t.until(`Unsaved changes. ${hint}`);
    } finally { await t.cleanup(); }
  }, 15_000);
}

test("rebase form cannot apply its previous review while scope is reloading", async () => {
  const t = await setup();
  const gate = Promise.withResolvers<void>();
  const started = Promise.withResolvers<void>();
  const originalScope = t.repo.rebaseScope.bind(t.repo);
  const apply = spyOn(t.repo, "apply");
  try {
    t.screen.mockInput.pressKey(" ");
    t.choose("Rebase");
    await t.until("Destination: Choose a revision");
    t.screen.mockInput.pressEnter();
    await t.until("j/k choose");
    const choices = t.screen.renderer.root.findDescendantById("history-choices");
    const fields = t.screen.renderer.root.findDescendantById("history-fields");
    if (!(choices instanceof SelectRenderable) || !(fields instanceof SelectRenderable)) throw new Error("Missing rebase fields");
    choices.setSelectedIndex(choices.options.length - 1);
    t.screen.mockInput.pressEnter();
    await t.until("Preview ready");
    t.repo.rebaseScope = async (revision, operationId) => {
      started.resolve();
      await gate.promise;
      return originalScope(revision, operationId);
    };
    t.screen.mockInput.pressKey("p");
    await started.promise;
    fields.setSelectedIndex(2);
    t.screen.mockInput.pressEnter();
    await Bun.sleep(100);
    expect(apply).not.toHaveBeenCalled();
    gate.resolve();
    await t.until("Preview ready");
  } finally {
    gate.resolve();
    apply.mockRestore();
    await t.cleanup();
  }
}, 15_000);

test("split second-description choice cancels without writes and preserves multiline text", async () => {
  const t = await setup();
  try {
    const description = "Original subject\n\nOriginal body";
    await t.f.jj("describe", "-m", description);
    await Bun.write(`${t.f.path}/one.txt`, "one\n");
    await Bun.write(`${t.f.path}/two.txt`, "two\n");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.settled();
    const original = (await t.repo.snapshot("@")).revisions[0]!;
    const before = await t.repo.operationId();
    for (const cancel of [true, false]) {
      t.screen.mockInput.pressKey(" ");
      t.choose("Split (choose files)");
      await t.until("Select at least one file first");
      await t.overlayReady("Select at least one file first");
      t.choose("[ ] A one.txt");
      t.choose("Continue with 1 file");
      await t.until("First change description");
      await t.screen.mockInput.typeText("Selected files");
      t.screen.mockInput.pressEnter();
      await t.until("Keep original description");
      if (cancel) {
        t.screen.mockInput.pressEscape();
        await t.until("First change description");
        expect((t.screen.renderer.root.findDescendantById("prompt-input") as InputRenderable).value).toBe("Selected files");
        t.screen.mockInput.pressEscape();
        await t.until("Continue with 1 file");
        t.screen.mockInput.pressEscape();
        await t.until("Esc close");
        expect(t.chooser().getSelectedOption()?.value).toBe("Split (choose files)");
        t.screen.mockInput.pressEscape();
        await t.closed();
        expect(await t.repo.operationId()).toBe(before);
      } else {
        t.choose("Keep original description");
        await t.until("Review before applying");
        await t.until("Original body");
        t.screen.mockInput.pressEnter();
        await t.until(`Split ${original.changeId.slice(0, 8)}.`);
        const first = (await t.repo.snapshot(original.changeId)).revisions[0]!;
        const second = (await t.repo.snapshot(`${first.commitId}+`)).revisions[0]!;
        expect(second.description.trim()).toBe(description);
      }
    }
  } finally { await t.cleanup(); }
}, 15_000);

for (const kitty of [false, true]) {
  test(`description supports newlines, paste, reopen and cancel, Kitty=${kitty}`, async () => {
    const t = await setup(kitty);
    try {
      t.screen.mockInput.pressEnter();
      await t.until("Enter newline");
      const editor = t.screen.renderer.root.findDescendantById("description-input") as TextareaRenderable;
      t.screen.mockInput.pressKey("a", { ctrl: true });
      t.screen.mockInput.pressKey("k", { ctrl: true });
      await t.screen.mockInput.typeText("Title");
      const newline = () => kitty ? t.screen.mockInput.pressKey("RETURN", { shift: true }) : t.screen.mockInput.pressKey("RETURN", { meta: true });
      newline();
      newline();
      await t.screen.mockInput.pasteBracketedText("First paragraph\nSecond line");
      expect(editor.plainText).toBe("Title\n\nFirst paragraph\nSecond line");
      expect((await t.repo.snapshot("@")).revisions[0]?.description.trim()).toBe("Next change");
      t.screen.mockInput.pressEnter();
      await Bun.sleep(30);
      expect(editor.plainText).toBe("Title\n\nFirst paragraph\nSecond line\n");
      expect((await t.repo.snapshot("@")).revisions[0]?.description.trim()).toBe("Next change");
      t.screen.mockInput.pressKey("BACKSPACE");
      t.screen.mockInput.pressKey("s", { ctrl: true });
      await t.until("Saved the description");
      expect((await t.repo.snapshot("@")).revisions[0]?.description).toBe("Title\n\nFirst paragraph\nSecond line\n");
      t.screen.mockInput.pressEnter();
      await t.until("Enter newline");
      expect(editor.plainText).toBe("Title\n\nFirst paragraph\nSecond line");
      t.screen.mockInput.pressEscape();
      await Bun.sleep(30);
      expect(editor.visible).toBe(false);
      t.screen.mockInput.pressEnter();
      await t.until("Enter newline");
      await t.screen.mockInput.typeText("Discard this");
      t.screen.mockInput.pressEscape();
      await t.until("Unsaved changes");
      expect(editor.visible).toBe(true);
      expect(editor.plainText).toBe("Title\n\nFirst paragraph\nSecond lineDiscard this");
      t.screen.mockInput.pressEscape();
      await Bun.sleep(30);
      expect(editor.visible).toBe(false);
      expect((await t.repo.snapshot("@")).revisions[0]?.description).toBe("Title\n\nFirst paragraph\nSecond line\n");
    } finally { await t.cleanup(); }
  });
}

test("description editor scrolls long text and retains it after a failed save", async () => {
  const t = await setup();
  try {
    const description = Array.from({ length: 40 }, (_, index) => `Line ${index + 1}`).join("\n");
    t.screen.mockInput.pressEnter();
    await t.until("Enter newline");
    const editor = t.screen.renderer.root.findDescendantById("description-input") as TextareaRenderable;
    t.screen.mockInput.pressKey("a", { ctrl: true });
    t.screen.mockInput.pressKey("k", { ctrl: true });
    await t.screen.mockInput.pasteBracketedText(description);
    await t.until("Line 40");
    expect(editor.scrollY).toBeGreaterThan(0);
    const prepare = spyOn(t.repo, "prepare").mockRejectedValueOnce(new Error("Description save failed"));
    try {
      t.screen.mockInput.pressKey("s", { ctrl: true });
      await t.until("Description save failed");
      expect(editor.plainText).toBe(description);
      expect(editor.focused).toBe(true);
    } finally { prepare.mockRestore(); }
    t.screen.mockInput.pressKey("d", { ctrl: true });
    await t.until("Saved the description");
    expect((await t.repo.snapshot("@")).revisions[0]?.description).toBe(description + "\n");
  } finally { await t.cleanup(); }
});

test("preview toggle expands the graph, keeps focus visible, and preserves selection", async () => {
  const t = await setup();
  try {
    await t.until("Empty change.");
    const pane = t.screen.renderer.root.findDescendantById("preview")!;
    const graph = t.screen.renderer.root.findDescendantById("revision-pane")!;
    t.screen.mockInput.pressTab();
    expect(pane.focused).toBe(true);
    t.screen.mockInput.pressKey("p");
    await t.screen.renderOnce();
    expect(pane.visible).toBe(false);
    expect(pane.focused).toBe(false);
    expect(graph.width).toBe(t.screen.renderer.width);
    expect(t.screen.captureCharFrame()).not.toContain("┬");
    t.screen.mockInput.pressTab();
    expect(pane.focused).toBe(false);
    t.screen.mockInput.pressKey("j");
    t.screen.mockInput.pressKey("p");
    await t.until("+ hello from jj-evolved");
    expect(pane.visible).toBe(true);
    expect(graph.width).toBeLessThan(t.screen.renderer.width);
    expect(t.screen.captureCharFrame()).toContain("┬");
    t.screen.mockInput.pressKey("p");
    t.screen.mockInput.pressEnter();
    await t.until("Enter newline");
    const editor = t.screen.renderer.root.findDescendantById("description-input") as TextareaRenderable;
    await t.screen.mockInput.typeText("p");
    expect(editor.plainText).toContain("p");
    expect(pane.visible).toBe(false);
    t.screen.mockInput.pressEscape();
    await t.until("Unsaved changes");
    t.screen.mockInput.pressEscape();
    await Bun.sleep(50);
    expect(pane.visible).toBe(false);
    t.screen.resize(80, 24);
    await t.screen.renderOnce();
    expect(graph.width).toBe(80);
    t.screen.mockInput.pressKey("?");
    await t.until("Help · ");
    expect(pane.visible).toBe(false);
    t.screen.mockInput.pressEscape();
    await Bun.sleep(50);
    for (const key of ["w", "d"]) {
      t.screen.mockInput.pressKey(key);
      await t.screen.renderOnce();
      expect({ key, visible: pane.visible }).toEqual({ key, visible: true });
      t.screen.mockInput.pressKey("p");
      expect(pane.visible).toBe(false);
    }
  } finally { await t.cleanup(); }
});

test("terminal focus refreshes external edits and status while preserving selection and revset", async () => {
  const t = await setup();
  try {
    t.screen.mockInput.pressKey("L");
    await t.prompt("@ | feature");
    t.screen.mockInput.pressKey("j");
    await t.until("+ hello from jj-evolved");
    await t.f.jj("describe", "-r", "feature", "-m", "Renamed outside the app");
    t.screen.renderer.emit("focus");
    await t.until("Renamed outside the app");
    await t.settled();
    expect(t.screen.captureCharFrame()).toContain("revset: @ | feature");
    expect(t.screen.captureCharFrame()).toContain("+ hello from jj-evolved");
    t.screen.mockInput.pressKey("w");
    await t.until("Working-copy status");
    await Bun.write(`${t.f.path}/external.txt`, "external edit\n");
    t.screen.renderer.emit("focus");
    await t.until("external.txt");
    expect(t.screen.captureCharFrame()).toContain("Working-copy status");
  } finally { await t.cleanup(); }
}, 15_000);

test("focus refresh keeps input drafts, coalesces deferred events, and detaches on stop", async () => {
  const t = await setup();
  const snapshot = spyOn(t.repo, "snapshot");
  try {
    t.screen.mockInput.pressEnter();
    await t.screen.mockInput.typeText(" draft kept");
    await t.f.jj("bookmark", "create", "external");
    t.screen.renderer.emit("focus");
    t.screen.renderer.emit("focus");
    await t.until("refresh pending");
    expect(t.screen.captureCharFrame()).toContain("draft kept");
    expect(snapshot).toHaveBeenCalledTimes(0);
    t.screen.mockInput.pressEscape();
    await t.until("Unsaved changes");
    expect(snapshot).toHaveBeenCalledTimes(0);
    t.screen.mockInput.pressEscape();
    await t.until("external");
    await t.settled();
    expect(snapshot).toHaveBeenCalledTimes(1);
    t.app.stop();
    t.screen.renderer.emit("focus");
    await Bun.sleep(30);
    expect(snapshot).toHaveBeenCalledTimes(1);
  } finally { snapshot.mockRestore(); await t.cleanup(); }
}, 15_000);

test("focus invalidates a reviewed operation until it is reviewed again", async () => {
  const t = await setup();
  try {
    t.screen.mockInput.pressKey(" ");
    t.choose("Abandon");
    await t.overlayReady("Review before applying");
    const operation = await t.repo.operationId();
    t.screen.renderer.emit("focus");
    await t.until("Preview may be stale");
    t.screen.mockInput.pressEnter();
    await t.until("Review the action again");
    expect(await t.repo.operationId()).toBe(operation);
    t.screen.mockInput.pressKey("p");
    await t.overlayReady("Review before applying");
    t.screen.mockInput.pressEnter();
    await t.until("Abandoned ");
  } finally { await t.cleanup(); }
}, 15_000);

for (const view of ["selection", "help", "status"] as const) {
  test(`focus refresh retains ${view} navigation performed while loading`, async () => {
    const t = await setup();
    const started = Promise.withResolvers<void>();
    const gate = Promise.withResolvers<void>();
    const original = t.repo.snapshot.bind(t.repo);
    const finished = Promise.withResolvers<void>();
    t.repo.snapshot = async (...args) => {
      started.resolve();
      await gate.promise;
      try { return await original(...args); } finally { finished.resolve(); }
    };
    try {
      t.screen.renderer.emit("focus");
      await started.promise;
      t.screen.mockInput.pressKey(view === "selection" ? "j" : view === "help" ? "?" : "w");
      const text = view === "selection" ? "+ hello from jj-evolved" : view === "help" ? "Help · " : "Working-copy status";
      await t.until(text);
      gate.resolve();
      // An open overlay suppresses "Ready.", so wait for the refresh read instead.
      if (view === "help") { await finished.promise; await Bun.sleep(50); await t.screen.renderOnce(); }
      else await t.until("Ready.");
      expect(t.screen.captureCharFrame()).toContain(text);
    } finally { gate.resolve(); await t.cleanup(); }
  }, 15_000);
}

test("focus events during refresh produce one follow-up", async () => {
  const t = await setup();
  const started = Promise.withResolvers<void>();
  const gate = Promise.withResolvers<void>();
  const original = t.repo.snapshot.bind(t.repo);
  let calls = 0;
  t.repo.snapshot = async (...args) => {
    calls++;
    if (calls === 1) { started.resolve(); await gate.promise; }
    return original(...args);
  };
  try {
    t.screen.renderer.emit("focus");
    await started.promise;
    t.screen.renderer.emit("focus");
    t.screen.renderer.emit("focus");
    gate.resolve();
    for (let attempt = 0; calls < 2 && attempt < 150; attempt++) await Bun.sleep(10);
    await t.settled();
    expect(calls).toBe(2);
    t.app.stop();
    t.screen.renderer.emit("focus");
    await Bun.sleep(30);
    expect(calls).toBe(2);
  } finally { gate.resolve(); await t.cleanup(); }
}, 15_000);

test("focus preserves help and defers refresh while a filtered target is temporarily revealed", async () => {
  const t = await setup();
  const snapshot = spyOn(t.repo, "snapshot");
  try {
    t.screen.mockInput.pressKey("?");
    await t.until("Help · ");
    const reads = snapshot.mock.calls.length;
    t.screen.renderer.emit("focus");
    for (let attempt = 0; attempt < 150 && snapshot.mock.calls.length === reads; attempt++) await Bun.sleep(10);
    await snapshot.mock.results.at(-1)?.value;
    await Bun.sleep(50);
    await t.screen.renderOnce();
    expect(t.screen.captureCharFrame()).toContain("Help · ");
    t.screen.mockInput.pressEscape();
    await Bun.sleep(50);
    t.screen.mockInput.pressKey("L");
    await t.prompt("@");
    t.screen.mockInput.pressKey("[");
    await t.until("temporary view");
    await t.until("Ready.");
    const count = snapshot.mock.calls.length;
    await t.f.jj("bookmark", "create", "fresh-working-copy");
    t.screen.renderer.emit("focus");
    await t.until("Focus refresh pending");
    expect(snapshot).toHaveBeenCalledTimes(count);
    expect(t.screen.captureCharFrame()).toContain("Initial feature");
    t.screen.mockInput.pressKey("o", { ctrl: true });
    await t.until("fresh-working-copy");
    await t.settled();
    expect(t.screen.captureCharFrame()).toContain("revset: @");
    expect(t.screen.captureCharFrame()).not.toContain("temporary view");
  } finally { snapshot.mockRestore(); await t.cleanup(); }
}, 15_000);

test("stopping while a focus refresh is reading discards its result", async () => {
  const t = await setup();
  const started = Promise.withResolvers<void>();
  const gate = Promise.withResolvers<void>();
  const finished = Promise.withResolvers<void>();
  const snapshot = await t.repo.snapshot("all()");
  t.repo.snapshot = async () => { started.resolve(); await gate.promise; return snapshot; };
  t.repo.bookmarks = async () => { finished.resolve(); return []; };
  try {
    t.screen.renderer.emit("focus");
    await started.promise;
    t.app.stop();
    gate.resolve();
    await finished.promise;
    await Bun.sleep(20);
    expect(t.screen.renderer.root.findDescendantById("app")).toBeUndefined();
  } finally { gate.resolve(); await t.cleanup(); }
}, 15_000);

test("focus refresh preserves accepted search and preview scroll", async () => {
  const t = await setup();
  const started = Promise.withResolvers<void>();
  const gate = Promise.withResolvers<void>();
  try {
    await Bun.write(`${t.f.path}/long.txt`, Array.from({ length: 100 }, (_, i) => `line ${i}`).join("\n"));
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("+ line 0");
    await t.settled();
    t.screen.mockInput.pressKey("/");
    await t.until("Type to search");
    await t.screen.mockInput.typeText("Next change");
    t.screen.mockInput.pressEnter();
    await t.until("1 of 1");
    await t.until("+ line 0");
    await t.screen.waitForVisualIdle();
    const original = t.repo.snapshot.bind(t.repo);
    t.repo.snapshot = async (...args) => {
      started.resolve();
      await gate.promise;
      return original(...args);
    };
    t.screen.renderer.emit("focus");
    await started.promise;
    t.screen.mockInput.pressKey("\x1b[6~");
    await t.screen.renderOnce();
    const preview = t.screen.renderer.root.findDescendantById("preview") as import("@opentui/core").ScrollBoxRenderable;
    const top = preview.scrollTop;
    expect(top).toBeGreaterThan(0);
    gate.resolve();
    await t.until("Ready.");
    expect(preview.scrollTop).toBe(top);
    expect(t.screen.captureCharFrame()).toContain("1 of 1");
    expect(t.screen.captureCharFrame()).toContain("Next change");
  } finally { gate.resolve(); await t.cleanup(); }
}, 15_000);

test("a refresh that rewrites the shown diff paints it at the preview's scroll position from its first frame", async () => {
  const t = await setup();
  const started = Promise.withResolvers<void>();
  const gate = Promise.withResolvers<void>();
  const long = (suffix: string) => Array.from({ length: 100 }, (_, i) => `line ${i}${suffix}`).join("\n");
  // The numbers of the file's lines in the preview, top to bottom.
  const shown = (frame: string) => [...frame.matchAll(/\+ line (\d+)/g)].map(match => match[1]);
  try {
    await Bun.write(`${t.f.path}/long.txt`, long(""));
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("+ line 0");
    await t.settled();
    t.screen.mockInput.pressKey("\x1b[6~");
    t.screen.mockInput.pressKey("\x1b[6~");
    await t.screen.waitForVisualIdle();
    const preview = t.screen.renderer.root.findDescendantById("preview") as import("@opentui/core").ScrollBoxRenderable;
    const original = t.repo.diff.bind(t.repo);
    t.repo.diff = async (...args) => {
      started.resolve();
      await gate.promise;
      return original(...args);
    };
    await Bun.write(`${t.f.path}/long.txt`, long(" edited"));
    t.screen.renderer.emit("focus");
    await started.promise;
    // A scroll while the new diff is read moves where it is shown.
    t.screen.mockInput.pressKey("n", { ctrl: true });
    await t.screen.renderOnce();
    const top = preview.scrollTop;
    const lines = shown(t.screen.captureCharFrame());
    expect(top).toBeGreaterThan(0);
    expect(lines.length).toBeGreaterThan(5);
    expect(lines[0]).not.toBe("0");
    gate.resolve();
    let frame = t.screen.captureCharFrame();
    for (let attempt = 0; attempt < 150 && !frame.includes(" edited"); attempt++) {
      await Bun.sleep(10);
      await t.screen.renderOnce();
      frame = t.screen.captureCharFrame();
    }
    // The first frame with the new text has it where the old text was, with no frame elsewhere before or after.
    expect(frame).toContain(`+ line ${lines[0]} edited`);
    expect(preview.scrollTop).toBe(top);
    expect(shown(frame)).toEqual(lines);
    await t.until("Ready.");
    await t.screen.waitForVisualIdle();
    expect(preview.scrollTop).toBe(top);
    expect(shown(t.screen.captureCharFrame())).toEqual(lines);
  } finally { gate.resolve(); await t.cleanup(); }
}, 15_000);

test("a refresh that moves the selection to another change shows its diff from the top from its first frame", async () => {
  const t = await setup();
  const long = (name: string) => Array.from({ length: 100 }, (_, i) => `${name} ${i}`).join("\n");
  try {
    // Third change, Doomed change and Next change each add a 100-line file.
    await Bun.write(`${t.f.path}/mid.txt`, long("mid"));
    await t.f.jj("new", "-m", "Doomed change");
    await Bun.write(`${t.f.path}/long.txt`, long("line"));
    await t.f.jj("new", "-m", "Third change");
    await Bun.write(`${t.f.path}/other.txt`, long("other"));
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("Third change");
    await t.settled();
    // Select the working copy (Third change), then the change below it.
    t.screen.mockInput.pressKey("@");
    await t.until("+ other 0");
    await t.settled();
    t.screen.mockInput.pressKey("j");
    await t.until("+ line 0");
    await t.settled();
    t.screen.mockInput.pressKey("\x1b[6~");
    t.screen.mockInput.pressKey("\x1b[6~");
    await t.screen.waitForVisualIdle();
    const preview = t.screen.renderer.root.findDescendantById("preview") as import("@opentui/core").ScrollBoxRenderable;
    expect(preview.scrollTop).toBeGreaterThan(0);
    // Doomed change goes away, so the refresh selects another change: the top of the graph (Third change), or Next
    // change in its place if the automatic refresh gets there first.
    await t.f.jj("abandon", "@-");
    t.screen.renderer.emit("focus");
    const other = /\+ (other|mid) /;
    let frame = t.screen.captureCharFrame();
    for (let attempt = 0; attempt < 300 && !other.test(frame); attempt++) {
      await Bun.sleep(10);
      await t.screen.renderOnce();
      frame = t.screen.captureCharFrame();
    }
    expect(frame).toMatch(/\+ (other|mid) 0\b/);
    expect(preview.scrollTop).toBe(0);
    await t.settled();
    await t.screen.waitForVisualIdle();
    expect(preview.scrollTop).toBe(0);
    expect(t.screen.captureCharFrame()).toMatch(/\+ (other|mid) 0\b/);
  } finally { await t.cleanup(); }
}, 15_000);

test("focus refresh does not restore scroll over help opened during a pending diff", async () => {
  const t = await setup();
  const started = Promise.withResolvers<void>();
  const gate = Promise.withResolvers<void>();
  const original = t.repo.diff.bind(t.repo);
  const finished = Promise.withResolvers<void>();
  t.repo.diff = async (...args) => {
    started.resolve();
    await gate.promise;
    try { return await original(...args); } finally { finished.resolve(); }
  };
  try {
    t.screen.renderer.emit("focus");
    await started.promise;
    t.screen.mockInput.pressKey("?");
    await t.until("Help · ");
    await t.screen.waitForVisualIdle();
    t.screen.mockInput.pressKey("\x1b[6~");
    await t.screen.renderOnce();
    const preview = t.screen.renderer.root.findDescendantById("overlay-preview") as import("@opentui/core").ScrollBoxRenderable;
    const top = preview.scrollTop;
    expect(top).toBeGreaterThan(0);
    gate.resolve();
    await finished.promise;
    await Bun.sleep(50);
    await t.screen.renderOnce();
    expect(String(preview.title).trim()).toBe("");
    expect(preview.scrollTop).toBe(top);
  } finally { gate.resolve(); await t.cleanup(); }
}, 15_000);

test("files expand beneath the revision in the graph, preview one file at a time, and collapse back", async () => {
  const t = await setup();
  try {
    await Bun.write(`${t.f.path}/added.txt`, "brand new\n");
    await Bun.write(`${t.f.path}/hello.txt`, "hello, changed\n");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("+ brand new");
    await t.settled();
    const listBox = t.screen.renderer.root.findDescendantById("revision-pane") as import("@opentui/core").BoxRenderable;
    const preview = t.screen.renderer.root.findDescendantById("preview") as import("@opentui/core").ScrollBoxRenderable;
    const working = (await t.repo.snapshot("@")).revisions[0];
    if (!working) throw new Error("Missing working copy");
    t.screen.mockInput.pressKey("l");
    await t.until("A added.txt");
    await t.screen.renderOnce();
    const frame = t.screen.captureCharFrame();
    expect(frame).toContain("M hello.txt");
    expect(frame).toContain(`▾  @  ${working.changeId.slice(0, 8)}`);
    expect(frame).toContain("Initial feature");
    expect(String(listBox.title)).toBe(` Revisions · files of ${working.changeId.slice(0, 8)} `);
    expect(t.screen.renderer.root.findDescendantById("revisions")?.visible).toBe(true);
    expect(t.screen.renderer.root.findDescendantById("revisions")?.findDescendantById("changed-files")).toBeDefined();
    await t.until("── added.txt ──");
    await t.until("+ brand new");
    expect(String(preview.title)).toBe(" added.txt ");
    expect(t.screen.captureCharFrame()).not.toContain("- hello from jj-evolved");
    t.screen.mockInput.pressKey("j");
    await t.until("── hello.txt ──");
    await t.until("- hello from jj-evolved");
    expect(String(preview.title)).toBe(" hello.txt ");
    expect(t.screen.captureCharFrame()).not.toContain("+ brand new");
    t.screen.mockInput.pressKey("h");
    await t.until("Change preview");
    await t.until("+ brand new");
    expect(String(listBox.title)).toBe(" Revisions ");
    expect(t.screen.renderer.root.findDescendantById("changed-files")).toBeUndefined();
    expect(t.screen.captureCharFrame()).not.toContain("A added.txt");
    expect(t.screen.captureCharFrame()).toContain(`┃  @  ${working.changeId.slice(0, 8)}`);
    expect(t.screen.captureCharFrame()).toContain("- hello from jj-evolved");
  } finally { await t.cleanup(); }
}, 15_000);

test("files mode reports an empty change and Escape returns", async () => {
  const t = await setup();
  try {
    await t.until("Empty change. No file differences.");
    t.screen.mockInput.pressKey("\x1b[C");
    await t.until("Empty change. No changed files.");
    expect(t.screen.captureCharFrame()).toContain("Revisions · files of");
    t.screen.mockInput.pressEscape();
    await t.until("Change preview");
    expect(t.screen.captureCharFrame()).toContain(" Revisions ");
    expect(t.screen.captureCharFrame()).not.toContain("Revisions · files of");
  } finally { await t.cleanup(); }
}, 15_000);

test("Enter in files mode reveals a hidden diff and focuses it", async () => {
  const t = await setup();
  try {
    await Bun.write(`${t.f.path}/hello.txt`, "file focus regression\n");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.until("+ file focus regression");
    await t.settled();
    const preview = t.screen.renderer.root.findDescendantById("preview") as import("@opentui/core").ScrollBoxRenderable;
    t.screen.mockInput.pressKey("p");
    expect(preview.visible).toBe(false);
    t.screen.mockInput.pressKey("l");
    await t.until("M hello.txt");
    t.screen.mockInput.pressEnter();
    await t.until("+ file focus regression");
    expect(preview.visible).toBe(true);
    expect(preview.focused).toBe(true);
    expect(String(preview.title)).toBe(" hello.txt (focused) ");
    t.screen.mockInput.pressKey("h");
    await t.until("Change preview");
    expect(t.screen.renderer.root.findDescendantById("revisions")?.visible).toBe(true);
  } finally { await t.cleanup(); }
}, 15_000);

test("a large change scrolls within a height cap that follows resizes, and reopening starts at the first file", async () => {
  const t = await setup();
  try {
    for (let index = 0; index < 60; index++) await Bun.write(`${t.f.path}/f${String(index).padStart(2, "0")}.txt`, `${index}\n`);
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.settled();
    const graph = t.screen.renderer.root.findDescendantById("revisions") as import("@opentui/core").ScrollBoxRenderable;
    t.screen.mockInput.pressKey("l");
    await t.until("A f00.txt");
    const files = t.screen.renderer.root.findDescendantById("changed-files") as import("@opentui/core").ScrollBoxRenderable;
    expect(files.height).toBe(Math.floor(graph.viewport.height / 3));
    expect(t.screen.captureCharFrame()).toContain("Initial feature");
    const tall = files.height;
    t.screen.resize(100, 20);
    // The cap follows the graph's new height before the first frame at the new size paints.
    await t.screen.renderOnce();
    expect(files.height).toBe(Math.max(3, Math.floor(graph.viewport.height / 3)));
    expect(files.height).toBeLessThan(tall);
    expect(t.screen.captureCharFrame().match(/ A f\d\d\.txt/g)).toHaveLength(files.height);
    t.screen.resize(100, 30);
    await t.screen.renderOnce();
    await t.screen.renderOnce();
    for (let index = 0; index < 55; index++) t.screen.mockInput.pressKey("j");
    await t.until("A f55.txt");
    await t.screen.renderOnce();
    expect(files.scrollTop).toBeGreaterThan(0);
    t.screen.mockInput.pressKey("h");
    await t.until("Change preview");
    t.screen.mockInput.pressKey("l");
    await t.until("── f00.txt ──");
    await t.screen.renderOnce();
    expect(files.scrollTop).toBe(0);
    expect(t.screen.captureCharFrame()).toContain("┃  A f00.txt");
  } finally { await t.cleanup(); }
}, 20_000);

test("action menu groups items under skipped headers, shows effective keys and filters by name", async () => {
  const t = await setup(false, parseKeybindings({ bindings: { describe: ["x"], split: [] } }));
  try {
    await t.until("Empty change.");
    const operation = await t.repo.operationId();
    t.screen.mockInput.pressKey(" ");
    await t.until("── Edit ──");
    const chooser = t.screen.renderer.root.findDescendantById("action-choices");
    if (!(chooser instanceof SelectRenderable)) throw new Error("Missing action picker");
    const value = () => chooser.getSelectedOption()?.value;
    expect(chooser.options[0]).toMatchObject({ name: "", description: "── Edit ──" });
    expect(chooser.getSelectedIndex()).toBe(1);
    expect(chooser.getSelectedOption()?.name).toMatch(/^x\s+Describe$/);
    expect(chooser.options.find(option => option.value === "Split (choose files)")?.name).toMatch(/^—\s+Split \(choose files\)$/);
    expect(chooser.options.find(option => option.value === "Load more revisions")?.name).toMatch(/^\^L\s+Load more revisions$/);
    expect(chooser.options.map(option => option.value).filter(name => /^(New child|Undo)$/.test(name))).toEqual(["New child", "Undo"]);
    t.screen.mockInput.pressKey("k");
    expect(chooser.getSelectedIndex()).toBe(1);
    const visited: string[] = [];
    for (let step = 0; step < 4; step++) { t.screen.mockInput.pressKey("j"); visited.push(value()); }
    expect(visited).toEqual(["Describe in editor", "Edit (make working copy)", "New child", "Rebase"]);
    t.screen.mockInput.pressKey("k");
    expect(value()).toBe("New child");
    chooser.setSelectedIndex(0);
    t.screen.mockInput.pressEnter();
    await t.screen.renderOnce();
    expect(t.screen.renderer.root.findDescendantById("action-overlay")?.visible).toBe(true);
    expect(t.screen.captureCharFrame()).toContain("── Edit ──");
    t.screen.mockInput.pressKey("/");
    await t.screen.mockInput.typeText("split");
    expect(chooser.options.map(option => option.value)).toEqual(["History", "Split (choose files)", "Split in diff editor"]);
    expect(value()).toBe("Split (choose files)");
    await t.screen.mockInput.typeText("zz");
    await t.until("No matching actions");
    expect(chooser.options).toHaveLength(0);
    t.screen.mockInput.pressEscape();
    await t.until("── Edit ──");
    expect(chooser.options.length).toBeGreaterThan(20);
    expect(chooser.focused).toBe(true);
    expect(t.screen.renderer.root.findDescendantById("action-overlay")?.visible).toBe(true);
    expect(value()).toBe("Describe");
    t.screen.mockInput.pressEnter();
    await t.until("Describe ");
    expect(t.screen.renderer.root.findDescendantById("description-input")?.focused).toBe(true);
    t.screen.mockInput.pressEscape();
    await t.until("Esc close");
    expect(value()).toBe("Describe");
    t.screen.mockInput.pressEscape();
    const overlay = t.screen.renderer.root.findDescendantById("action-overlay");
    for (let attempt = 0; attempt < 150 && overlay?.visible; attempt++) { await t.screen.renderOnce(); await Bun.sleep(10); }
    expect(overlay?.visible).toBe(false);
    expect(await t.repo.operationId()).toBe(operation);
  } finally { await t.cleanup(); }
}, 15_000);

test("going back to a filtered action menu restores the full list and the chosen action", async () => {
  const t = await setup();
  try {
    await t.until("Empty change.");
    t.screen.mockInput.pressKey(" ");
    await t.until("── Edit ──");
    const chooser = t.screen.renderer.root.findDescendantById("action-choices");
    if (!(chooser instanceof SelectRenderable)) throw new Error("Missing action picker");
    t.screen.mockInput.pressKey("/");
    await t.screen.mockInput.typeText("describe");
    expect(chooser.options.map(option => option.value)).toEqual(["Edit", "Describe", "Describe in editor"]);
    t.screen.mockInput.pressEnter();
    await t.until("^S save");
    t.screen.mockInput.pressEscape();
    await t.until("Esc close");
    expect(chooser.options.length).toBeGreaterThan(20);
    expect(chooser.getSelectedOption()?.value).toBe("Describe");
    expect(t.screen.renderer.root.findDescendantById("action-search-field")?.visible).toBe(false);
  } finally { await t.cleanup(); }
}, 15_000);

test("refreshing an unchanged repository repaints no cells", async () => {
  const t = await setup();
  const snapshot = spyOn(t.repo, "snapshot");
  try {
    await t.until("Ready.");
    t.screen.mockInput.pressKey("j");
    await t.until("+ hello from jj-evolved");
    for (let attempt = 0; attempt < 50; attempt++) { await Bun.sleep(10); await t.screen.renderOnce(); }
    const before = JSON.stringify(t.screen.captureSpans());
    for (const refresh of [() => t.screen.mockInput.pressKey("r", { ctrl: true }), () => t.screen.renderer.emit("focus")]) {
      const reads = snapshot.mock.calls.length;
      refresh();
      for (let attempt = 0; attempt < 60; attempt++) {
        await Bun.sleep(10);
        await t.screen.renderOnce();
        expect(JSON.stringify(t.screen.captureSpans())).toBe(before);
      }
      expect(snapshot.mock.calls.length).toBeGreaterThan(reads);
    }
  } finally { snapshot.mockRestore(); await t.cleanup(); }
}, 15_000);

test("g and the action menu's Git entry say there are no remotes, and Escape returns to where they came from", async () => {
  const t = await setup();
  const overlay = () => t.screen.renderer.root.findDescendantById("action-overlay")!;
  try {
    t.screen.mockInput.pressKey("g");
    await t.until("No Git remotes");
    expect(overlay().visible).toBe(true);
    t.screen.mockInput.pressEscape();
    await t.closed();
    // From the action menu the message opens over the menu, which hides its Selection pane, and Escape goes back to it.
    t.screen.mockInput.pressKey(" ");
    await t.until("Actions");
    t.choose("Git");
    await t.until("No Git remotes");
    expect(t.screen.captureCharFrame()).toContain("Esc back");
    t.screen.mockInput.pressEscape();
    await t.until("Actions");
    expect(t.screen.captureCharFrame()).not.toContain("No Git remotes");
    expect(overlay().visible).toBe(true);
    t.screen.mockInput.pressEscape();
    await t.closed();
    // Bookmarks lists Git remotes too; Enter dismisses the message as Escape does.
    t.screen.mockInput.pressKey("b");
    await t.overlayReady("Bookmarks");
    t.choose("Git remotes");
    await t.until("No Git remotes");
    t.screen.mockInput.pressEnter();
    await t.until("Bookmarks");
    expect(t.screen.captureCharFrame()).not.toContain("No Git remotes");
    t.screen.mockInput.pressEscape();
    await t.closed();
    // The message drops the inner box, so a picker with a Selection pane opened afterwards has its border again.
    t.screen.mockInput.pressKey("o");
    await t.until("Selection");
    expect(t.screen.captureCharFrame()).toMatch(/┌─ Selection/);
  } finally {
    await t.cleanup();
  }
});

test("g then p names a bookmark on the selected change, then tracks and pushes it after one review", async () => {
  const t = await setup();
  const remote = `${t.f.path}-remote.git`;
  try {
    expect(await Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
    await t.f.jj("git", "remote", "add", "origin", remote);
    // The parent is pushed as main, which makes it immutable trunk: no bookmark may be inferred from it.
    await t.f.jj("bookmark", "create", "main", "-r", "feature");
    await t.repo.apply(await t.repo.prepare({ kind: "git-push", remote: "origin", name: "main" }));
    const revision = (await t.repo.snapshot("@")).revisions[0]!;
    const input = () => t.screen.renderer.root.findDescendantById("prompt-input");
    t.screen.mockInput.pressKey("g");
    await t.overlayReady("Push this change");
    expect(t.screen.captureCharFrame()).toContain("Fetch origin");
    expect(t.screen.captureCharFrame()).toContain("Name a bookmark here");
    t.screen.mockInput.pressKey("p");
    await t.until("Bookmark to push to origin");
    const generated = input();
    expect(generated instanceof InputRenderable && generated.value).toBe(`push-${revision.changeId.slice(0, 12)}`);
    t.screen.mockInput.pressKey("a", { ctrl: true });
    t.screen.mockInput.pressKey("k", { ctrl: true });
    await t.screen.mockInput.typeText("published");
    t.screen.mockInput.pressEnter();
    await t.until("Published published to origin");
    expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
    const bookmarks = await t.repo.bookmarks();
    expect(bookmarks.find(item => item.name === "published" && item.remote === "origin")).toMatchObject({ tracked: true, targets: [revision.commitId] });
    const pushed = Bun.spawn(["git", "--git-dir", remote, "rev-parse", "refs/heads/published"], { stdout: "pipe" });
    expect((await new Response(pushed.stdout).text()).trim()).toBe(revision.commitId);
    // The bookmark now on the change is named in the menu and used without asking, so publishing again is g p.
    t.screen.mockInput.pressKey(" ");
    await t.until("Actions");
    t.choose("Publish change");
    await t.until("already up to date on");
    expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
    t.screen.mockInput.pressKey("g");
    await t.overlayReady("Push published");
    expect(t.screen.captureCharFrame()).toContain("Push under another name");
    // n leaves the inferred bookmark for the name prompt.
    t.screen.mockInput.pressKey("n");
    await t.until("Bookmark to push to origin");
    const other = input();
    expect(other instanceof InputRenderable && other.value).toBe(`push-${revision.changeId.slice(0, 12)}`);
  } finally {
    await t.cleanup();
    await Bun.$`rm -rf ${remote}`.quiet();
  }
}, 15_000);

test("g then s fetches at once, then previews a rebase of the selected stack onto trunk that Escape can skip", async () => {
  const t = await setup();
  const publisher = await fixture();
  const remote = `${t.f.path}-remote.git`;
  try {
    expect(await Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
    await t.f.jj("git", "remote", "add", "origin", remote);
    await t.f.jj("bookmark", "create", "main", "-r", "feature");
    await t.repo.apply(await t.repo.prepare({ kind: "git-push", remote: "origin", name: "main" }));
    await publisher.jj("git", "remote", "add", "origin", remote);
    await publisher.jj("git", "fetch", "--remote", "origin");
    await publisher.jj("bookmark", "track", "main@origin");
    await publisher.jj("new", "main", "-m", "Upstream work");
    await publisher.jj("bookmark", "set", "main", "-r", "@");
    await publisher.jj("git", "push", "--remote", "origin", "--bookmark", "exact:main");
    t.screen.mockInput.pressKey("r", { ctrl: true });
    await t.settled();
    const before = (await t.repo.snapshot("@")).revisions[0]!;
    const sync = async () => {
      t.screen.mockInput.pressKey("g");
      await t.overlayReady("Sync with trunk");
      t.screen.mockInput.pressKey("s");
    };
    await sync();
    await t.overlayReady("skip rebase");
    expect(t.screen.captureCharFrame()).toContain("Rebase preview");
    expect(t.screen.captureCharFrame()).toContain("Skipping the rebase keeps the fetch.");
    expect(t.screen.captureCharFrame()).not.toContain("Fetch bookmarks and commits from this remote");
    t.screen.mockInput.pressEscape();
    await t.closed();
    const [trunk] = await t.repo.navigationRevisions("trunk()");
    expect(trunk!.description.trim()).toBe("Upstream work");
    expect((await t.repo.snapshot("@")).revisions[0]!.parents).toEqual(before.parents);
    await sync();
    await t.overlayReady("skip rebase");
    t.screen.mockInput.pressEnter();
    await t.until("Rebased ");
    expect((await t.repo.snapshot("@")).revisions[0]!.parents).toEqual([trunk!.commitId]);
    await sync();
    await t.until("Fetched from origin. Already based on trunk");
    await t.closed();
    // Trunk itself has no stack, which is said before anything is fetched.
    t.screen.mockInput.pressKey("j");
    await t.until(`Change    ${trunk!.changeId}`);
    const operation = await t.repo.operationId();
    t.screen.mockInput.pressKey("g");
    await t.overlayReady("Sync with trunk");
    t.screen.mockInput.pressKey("s");
    await t.until("is trunk itself, so there is no stack to sync.");
    expect(await t.repo.operationId()).toBe(operation);
    // A fetch that fails stops the sync before the rebase.
    t.screen.mockInput.pressEscape();
    await t.closed();
    t.screen.mockInput.pressKey("k");
    await t.settled();
    await Bun.$`rm -rf ${remote}`.quiet();
    await sync();
    await t.until("Remote operation failed");
    expect(t.screen.captureCharFrame()).not.toContain("Rebase preview");
    expect(t.screen.captureCharFrame()).not.toContain("skip rebase");
  } finally {
    await t.cleanup();
    await publisher.cleanup();
    await Bun.$`rm -rf ${remote}`.quiet();
  }
}, 20_000);

test("g then s without a trunk bookmark fetches and says so instead of claiming the stack is based on trunk", async () => {
  const t = await setup();
  const remote = `${t.f.path}-remote.git`;
  try {
    expect(await Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
    await t.f.jj("git", "remote", "add", "origin", remote);
    t.screen.mockInput.pressKey("g");
    await t.overlayReady("Sync with trunk");
    t.screen.mockInput.pressKey("s");
    await t.until("No trunk bookmark found");
    expect(t.screen.captureCharFrame()).not.toContain("Already based on trunk");
    expect(t.screen.captureCharFrame()).not.toContain("Rebase preview");
  } finally {
    await t.cleanup();
    await Bun.$`rm -rf ${remote}`.quiet();
  }
}, 15_000);

test("g then p advances the nearest ancestor bookmark and pushes without asking, and offers a picker for several", async () => {
  const t = await setup();
  const remote = `${t.f.path}-remote.git`;
  try {
    expect(await Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
    await t.f.jj("git", "remote", "add", "origin", remote);
    const revision = (await t.repo.snapshot("@")).revisions[0]!;
    const old = (await t.repo.bookmarks()).find(item => item.name === "feature" && !item.remote)!.targets[0]!;
    t.screen.mockInput.pressKey("g");
    await t.overlayReady("Advance feature here and push");
    expect((await t.repo.bookmarks()).find(item => item.name === "feature" && !item.remote)?.targets).toEqual([old]);
    t.screen.mockInput.pressKey("p");
    await t.until("Published feature to origin");
    expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
    const pushed = Bun.spawn(["git", "--git-dir", remote, "rev-parse", "refs/heads/feature"], { stdout: "pipe" });
    expect((await new Response(pushed.stdout).text()).trim()).toBe(revision.commitId);
    await t.f.jj("bookmark", "create", "second", "-r", "@");
    t.screen.mockInput.pressKey("g");
    await t.overlayReady("Choose feature, second or another name");
    t.screen.mockInput.pressKey("p");
    await t.until("Other name…");
    t.choose("second");
    await t.until("Published second to origin");
  } finally {
    await t.cleanup();
    await Bun.$`rm -rf ${remote}`.quiet();
  }
}, 15_000);

test("a remote push applies at once and reports its target, but a remote deletion stops for review", async () => {
  const t = await setup();
  const remote = `${t.f.path}-remote.git`;
  const offers = async (name: string) => {
    for (let attempt = 0; attempt < 150 && !t.chooser().options.some(option => option.name === name); attempt++) await Bun.sleep(10);
  };
  const pushFeature = async (ready: string) => {
    t.screen.mockInput.pressKey("b");
    await t.overlayReady("Git remotes");
    t.choose("Git remotes");
    await offers("origin");
    t.choose("origin");
    await t.until("Push bookmark");
    t.choose("Push bookmark");
    await t.until(ready);
    t.choose("feature");
  };
  try {
    expect(await Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
    await t.f.jj("git", "remote", "add", "origin", remote);
    await pushFeature("Publish this bookmark");
    await t.until("Pushed feature to origin");
    expect(t.screen.captureCharFrame()).toMatch(/added at [0-9a-f]{8}/);
    await t.f.jj("bookmark", "delete", "feature");
    await pushFeature("Delete the remote bookmark after a review");
    await t.overlayReady("Review before applying");
    expect(t.screen.captureCharFrame()).toContain("Warning: This deletes feature on origin.");
    expect((await t.repo.bookmarks()).some(item => item.name === "feature" && item.remote === "origin")).toBe(true);
    t.screen.mockInput.pressEnter();
    await t.until("Pushed feature to origin");
    expect(t.screen.captureCharFrame()).toMatch(/deleted \(was [0-9a-f]{8}\)/);
    expect((await t.repo.bookmarks()).some(item => item.name === "feature")).toBe(false);
  } finally {
    await t.cleanup();
    await Bun.$`rm -rf ${remote}`.quiet();
  }
}, 15_000);

test("the remote browser publishes a bookmark tracking another remote, and refuses one over an untracked remote bookmark", async () => {
  const t = await setup();
  const origin = `${t.f.path}-origin.git`, up = `${t.f.path}-up.git`;
  const offers = async (name: string) => {
    for (let attempt = 0; attempt < 150 && !t.chooser().options.some(option => option.name === name); attempt++) await Bun.sleep(10);
  };
  const pushFeature = async (remote: string, ready: string) => {
    t.screen.mockInput.pressKey("b");
    await t.overlayReady("Git remotes");
    t.choose("Git remotes");
    await offers(remote);
    t.choose(remote);
    await t.until("Push bookmark");
    t.choose("Push bookmark");
    await t.until(ready);
    t.choose("feature");
  };
  try {
    for (const path of [origin, up]) expect(await Bun.spawn(["git", "init", "--bare", path], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
    await t.f.jj("git", "remote", "add", "origin", origin);
    await t.f.jj("git", "remote", "add", "up", up);
    await t.f.jj("git", "push", "--bookmark", "feature", "--remote", "origin");
    await pushFeature("up", "Track feature@up, then publish this bookmark");
    await t.until("Published feature to up");
    expect((await t.repo.bookmarks()).find(item => item.name === "feature" && item.remote === "up")?.tracked).toBe(true);
    await t.f.jj("bookmark", "untrack", "feature", "--remote", "origin");
    await pushFeature("origin", "Track feature@origin first");
    // The explanation wraps with the overlay width, so wait for words that stay on one row.
    await t.until("jj will not push feature over it.");
  } finally {
    await t.cleanup();
    await Bun.$`rm -rf ${origin} ${up}`.quiet();
  }
}, 15_000);

test("a running fetch shows Esc cancel in the footer, and Escape or quitting stops jj and its git processes", async () => {
  const t = await setup();
  const saved = { count: process.env.GIT_CONFIG_COUNT, key: process.env.GIT_CONFIG_KEY_0, value: process.env.GIT_CONFIG_VALUE_0 };
  // An ext:: remote whose transport never answers stands in for a stalled connection.
  Object.assign(process.env, { GIT_CONFIG_COUNT: "1", GIT_CONFIG_KEY_0: "protocol.ext.allow", GIT_CONFIG_VALUE_0: "always" });
  const stalled = async () => (await Bun.$`pgrep -f ${"^[^ ]*sleep 37$"}`.nothrow().quiet()).exitCode === 0;
  try {
    await t.f.jj("git", "remote", "add", "origin", "ext::sleep 37");
    const fetch = async () => {
      t.screen.mockInput.pressKey("f");
      for (let attempt = 0; attempt < 300 && !(t.repo.networkActive && await stalled()); attempt++) await Bun.sleep(10);
      expect(t.repo.networkActive).toBe(true);
    };
    const footer = () => t.screen.captureCharFrame().trimEnd().split("\n").at(-1) ?? "";
    t.screen.mockInput.pressKey("g");
    await t.overlayReady("Fetch origin");
    await fetch();
    await t.screen.renderOnce();
    expect(t.screen.captureCharFrame()).toContain("Fetching from origin…");
    expect(t.screen.captureCharFrame()).not.toContain("Esc cancels");
    expect(footer().trim()).toBe("Esc cancel");
    t.screen.mockInput.pressEscape();
    await t.until("Fetch cancelled.");
    expect(t.repo.networkActive).toBe(false);
    expect(await stalled()).toBe(false);
    expect(footer()).toContain("Esc close");
    // The Git menu stays open after the cancelled fetch.
    await fetch();
    t.screen.mockInput.pressKey("c", { ctrl: true });
    for (let attempt = 0; attempt < 300 && (t.repo.networkActive || await stalled()); attempt++) await Bun.sleep(10);
    expect(t.repo.networkActive).toBe(false);
    expect(await stalled()).toBe(false);
  } finally {
    for (const [key, value] of [["GIT_CONFIG_COUNT", saved.count], ["GIT_CONFIG_KEY_0", saved.key], ["GIT_CONFIG_VALUE_0", saved.value]] as const) {
      if (value === undefined) delete process.env[key]; else process.env[key] = value;
    }
    await t.cleanup();
  }
}, 15_000);

test("g then F fetches from every remote at once and reports each remote's bookmarks; with one remote it is not offered", async () => {
  const t = await setup();
  const publisher = await fixture();
  const origin = `${t.f.path}-origin.git`, upstream = `${t.f.path}-upstream.git`;
  try {
    for (const path of [origin, upstream]) expect(await Bun.spawn(["git", "init", "--bare", path], { stdout: "ignore", stderr: "ignore" }).exited).toBe(0);
    await t.f.jj("git", "remote", "add", "origin", origin);
    t.screen.mockInput.pressKey("g");
    await t.overlayReady("Fetch origin");
    expect(t.screen.captureCharFrame()).not.toContain("Fetch all remotes");
    t.screen.mockInput.pressEscape();
    await t.closed();
    await t.f.jj("git", "remote", "add", "upstream", upstream);
    await publisher.jj("git", "remote", "add", "origin", origin);
    await publisher.jj("git", "remote", "add", "upstream", upstream);
    await publisher.jj("bookmark", "create", "left", "-r", "@-");
    await publisher.jj("git", "push", "--remote", "origin", "--bookmark", "exact:left");
    await publisher.jj("bookmark", "create", "right", "-r", "@-");
    await publisher.jj("git", "push", "--remote", "upstream", "--bookmark", "exact:right");
    t.screen.mockInput.pressKey("g");
    await t.overlayReady("Fetch all remotes");
    expect(t.screen.captureCharFrame()).toContain("Fetch from origin, upstream, one at a time");
    t.screen.mockInput.pressKey("F");
    await t.until("Fetched 2 remotes · 2 bookmarks changed");
    await t.until("left@origin new, right@upstream new");
    expect(t.screen.captureCharFrame()).not.toContain("Review before applying");
    const bookmarks = await t.repo.bookmarks();
    expect(bookmarks.some(item => item.name === "left" && item.remote === "origin")).toBe(true);
    expect(bookmarks.some(item => item.name === "right" && item.remote === "upstream")).toBe(true);
  } finally {
    await t.cleanup();
    await publisher.cleanup();
    await Bun.$`rm -rf ${origin} ${upstream}`.quiet();
  }
}, 15_000);
