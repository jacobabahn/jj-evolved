import { expect, test } from "bun:test";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { setRendererCapabilities } from "@opentui/core/testing";
import type { BoxRenderable } from "@opentui/core";
import { withUiFixture } from "../tooling/ui";

// An emoji with a skin tone takes two columns under the unicode width method and four under wcwidth, which OpenTUI
// picks for xterm, Alacritty, GNOME Terminal and VS Code, possibly only once the terminal has answered its queries.
const folder = "notes/approved 👍🏽👍🏽👍🏽👍🏽👍🏽👍🏽";
const prepare = async (f: { path: string; jj(...args: string[]): Promise<string> }) => {
  await f.jj("new", "-m", "Emoji path");
  await mkdir(join(f.path, folder), { recursive: true });
  await Bun.write(join(f.path, folder, "reviewed by the whole team.md"), "signed off\n");
};

const unicodeTitle = " …approved 👍🏽👍🏽👍🏽👍🏽👍🏽👍🏽/reviewed by the whole team.md ";
const wcwidthTitle = " …👍🏽👍🏽👍🏽👍🏽👍🏽/reviewed by the whole team.md ";

// The file's diff is held back while the width method changes, as a slow read would be: the title shown when the diff
// arrives must be cut for the new width method, not the one the read started under.
test("a change of width method cuts the file title again, as OpenTUI then draws it", () => withUiFixture("width-method-title", async ui => {
  const renderer = ui.screen.renderer;
  // The test renderer's width method follows the terminal the tests run in, so the test starts from a known one.
  renderer.emit("capabilities", setRendererCapabilities(renderer, { unicode: "unicode" }));
  await ui.until("Ready.");
  const diff = ui.repo.diff.bind(ui.repo);
  const held = Promise.withResolvers<void>();
  let reading = false;
  ui.repo.diff = async (revision, files = [], options = {}) => {
    if (files.some(file => file.endsWith("whole team.md"))) { reading = true; await held.promise; }
    return diff(revision, files, options);
  };
  ui.key("l");
  await ui.until("files of");
  const title = () => (ui.node("preview") as BoxRenderable).title;
  await ui.screen.waitFor(() => reading);
  // At 100 columns the preview pane takes 58, and its title 52 of them; the path keeps its end.
  expect(title()).toBe(unicodeTitle);

  renderer.emit("capabilities", setRendererCapabilities(renderer, { unicode: "wcwidth" }));
  expect(title()).toBe(wcwidthTitle);
  held.resolve();
  await ui.until("signed off");
  await ui.settled();
  expect(title()).toBe(wcwidthTitle);

  // With nothing loading, a change back cuts the title again at once.
  renderer.emit("capabilities", setRendererCapabilities(renderer, { unicode: "unicode" }));
  await ui.settled();
  expect(title()).toBe(unicodeTitle);
}, { prepare }));
