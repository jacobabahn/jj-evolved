import { expect, test } from "bun:test";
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
