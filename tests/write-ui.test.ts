import { expect, test } from "bun:test";
import { chmod } from "node:fs/promises";
import { join } from "node:path";
import { withUiFixture } from "../tooling/ui";

test("holding Enter opens a review but doesn't apply it; a press of its own does", () => withUiFixture("held-enter", async ui => {
  const before = await ui.repo.operationId();
  ui.key(" ");
  ui.choose("Abandon");
  // Terminals wait before the first repeat, then send further presses quickly.
  await Bun.sleep(600);
  await ui.until("Review before applying");
  for (let i = 0; i < 20; i++) { ui.key("RETURN"); await Bun.sleep(30); }
  await ui.settled();
  expect(ui.screen.captureCharFrame()).toContain("Review before applying");
  expect(await ui.repo.operationId()).toBe(before);
  await Bun.sleep(250);
  ui.key("RETURN");
  await ui.settled();
  expect(ui.screen.captureCharFrame()).not.toContain("Review before applying");
  expect(await ui.repo.operationId()).not.toBe(before);
}, { reviewPauseMs: 500 }), 15_000);

test("a description changed elsewhere while the external editor is open is reported in the app", () => withUiFixture("editor-gap", async ui => {
  const editor = join(ui.f.path, "..", `gap-editor-${process.pid}.sh`);
  await Bun.write(editor, `#!/bin/sh\njj --repository '${ui.f.path}' describe -m Theirs >/dev/null 2>&1\necho Mine > "$1"\n`);
  await chmod(editor, 0o755);
  try {
    await ui.f.jj("config", "set", "--repo", "ui.editor", JSON.stringify([editor]));
    ui.key("D");
    await ui.until("The action was applied, but");
    await ui.settled();
    expect(ui.screen.captureCharFrame()).toContain("The action was applied, but");
  } finally { await Bun.file(editor).delete(); }
}), 15_000);
