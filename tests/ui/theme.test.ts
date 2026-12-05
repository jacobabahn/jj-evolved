import { expect, test } from "bun:test";
import { TextRenderable, DiffRenderable, RGBA, hexToRgb, parseColor, type ColorInput, type TerminalColors } from "@opentui/core";
import { join } from "node:path";
import { createTestRenderer } from "@opentui/core/testing";
import { ActionOverlay } from "../../src/ui/action-overlay";
import { ChangePreview } from "../../src/preview/change-preview";
import { getTheme, hasSelectionBand, matchTint, setTerminalColors, setTheme, themes, themeNames, type Theme } from "../../src/ui/theme";
import { pressEscape, withUiFixture } from "../../tooling/ui";

test("terminal defaults retain terminal color intent", () => {
  expect(themes.terminal.bg.intent).toBe("default");
  expect(themes.terminal.text.intent).toBe("default");
  expect(themes.terminal.accent.intent).toBe("indexed");
  expect(themes.terminal.accent.slot).toBe(6);
});

for (const name of themeNames) {
  test(`${name} theme renders dialogs, syntax and diff gutters`, async () => {
    const screen = await createTestRenderer({ width: 90, height: 35 });
    const theme = themes[name];
    setTheme(screen.renderer, theme);
    const overlay = new ActionOverlay(screen.renderer, "theme-dialog");
    const preview = new ChangePreview(screen.renderer, "theme-preview",
      'diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n@@ -1 +1 @@\n-const a = 1;\n+const a = 2;\n');
    overlay.body.add(preview);
    overlay.context.content = "Theme preview";
    overlay.report("An error", true);
    screen.renderer.root.add(overlay);
    try {
      await screen.waitForVisualIdle();
      expect(overlay.backgroundColor).toEqual(parseColor(theme.panel));
      expect(overlay.feedback.fg).toEqual(parseColor(theme.conflict));
      const diff = preview.getChildren().find(child => child instanceof DiffRenderable);
      if (!(diff instanceof DiffRenderable)) throw new Error("Missing diff");
      expect(diff.lineNumberBg).toEqual(parseColor(theme.bg));
      expect(diff.addedLineNumberBg).toEqual(parseColor(theme.addedGutter));
      expect(diff.removedLineNumberBg).toEqual(parseColor(theme.removedGutter));
      expect(screen.captureCharFrame()).toContain("const a = 2;");
      preview.content = "Change qwrtyuok";
      await screen.waitForVisualIdle();
      const text = preview.getChildren().find(child => child instanceof TextRenderable);
      expect(text?.fg).toEqual(parseColor(theme.text));
    } finally {
      screen.renderer.destroy();
    }
  });
}

test("themes belong to each renderer", async () => {
  const first = await createTestRenderer({ width: 40, height: 10 });
  const second = await createTestRenderer({ width: 40, height: 10 });
  try {
    setTheme(first.renderer, themes.light);
    expect(getTheme(first.renderer)).toBe(themes.light);
    expect(getTheme(second.renderer)).toBe(themes.terminal);
  } finally {
    first.renderer.destroy();
    second.renderer.destroy();
  }
});

test("the terminal theme tints diff lines and the selection band from the colors the terminal reports", async () => {
  const screen = await createTestRenderer({ width: 40, height: 10 });
  const reported = { palette: ["#000000", "#ff0000", "#00ff00"], defaultBackground: "#000000" } as TerminalColors;
  try {
    setTheme(screen.renderer, themes.terminal);
    expect(getTheme(screen.renderer)).toBe(themes.terminal);
    expect(hasSelectionBand(getTheme(screen.renderer))).toBe(false);
    setTerminalColors(screen.renderer, reported);
    expect(getTheme(screen.renderer).addedBg).toEqual(RGBA.fromInts(0, 51, 0));
    expect(getTheme(screen.renderer).removedBg).toEqual(RGBA.fromInts(51, 0, 0));
    expect(hasSelectionBand(getTheme(screen.renderer))).toBe(false);
    setTerminalColors(screen.renderer, { ...reported, defaultForeground: "#ffffff" });
    expect(getTheme(screen.renderer).graphSelected).toEqual(RGBA.fromValues(0.15, 0.15, 0.15));
    expect(hasSelectionBand(getTheme(screen.renderer))).toBe(true);
    setTheme(screen.renderer, themes.dark);
    expect(getTheme(screen.renderer)).toBe(themes.dark);
    setTerminalColors(screen.renderer, { ...reported, defaultBackground: null });
    setTheme(screen.renderer, themes.terminal);
    expect(getTheme(screen.renderer)).toBe(themes.terminal);
  } finally {
    screen.renderer.destroy();
  }
});

test("search matches are tinted halfway to the selection band, or not at all without one", async () => {
  const screen = await createTestRenderer({ width: 40, height: 10 });
  try {
    setTheme(screen.renderer, themes.dark);
    // #15212c panel and #294a51 band.
    expect(matchTint(screen.renderer)?.toInts().slice(0, 3)).toEqual([31, 54, 63]);
    setTheme(screen.renderer, themes.terminal);
    expect(matchTint(screen.renderer)).toBeUndefined();
    // The panel is the terminal's own background, so the tint mixes the reported one.
    setTerminalColors(screen.renderer, { palette: [], defaultBackground: "#000000", defaultForeground: "#ffffff" } as unknown as TerminalColors);
    expect(matchTint(screen.renderer)).toEqual(RGBA.fromValues(0.075, 0.075, 0.075));
  } finally {
    screen.renderer.destroy();
  }
});

test("the theme picker previews, cancels and saves without changing the selected revision", async () => {
  const { fixture } = await import("../fixture");
  const { Repository } = await import("../../src/repository/repository");
  const { createApp } = await import("../../src/app");
  const { SelectRenderable, BoxRenderable } = await import("@opentui/core");
  const { themeNames, themeLabels } = await import("../../src/ui/theme");
  const f = await fixture();
  const screen = await createTestRenderer({ width: 100, height: 35 });
  const saved: string[] = [];
  const app = createApp(screen.renderer, await Repository.open(f.path), themes.terminal, async name => { saved.push(name); });
  try {
    await app.start();
    screen.mockInput.pressKey("j");
    await screen.waitForVisualIdle();
    const log = screen.renderer.root.findDescendantById("revisions");
    const before = screen.captureCharFrame().split("\n").find(line => line.includes("┃"));
    const root = screen.renderer.root.findDescendantById("app");
    if (!(root instanceof BoxRenderable)) throw new Error("Missing app");
    screen.mockInput.pressKey("t");
    const chooser = screen.renderer.root.findDescendantById("action-choices");
    if (!(chooser instanceof SelectRenderable)) throw new Error("Missing theme picker");
    for (const name of themeNames) {
      expect(chooser.getSelectedOption()?.name).toBe(`${themeLabels[name]}${name === "terminal" ? "  (current)" : ""}`);
      await screen.waitForVisualIdle();
      expect(root.backgroundColor).toEqual(parseColor(themes[name].bg));
      expect(getTheme(screen.renderer)).toBe(themes[name]);
      const sample = screen.renderer.root.findDescendantById("overlay-preview-text");
      const diff = sample?.getChildren().find(child => child instanceof DiffRenderable);
      expect(diff?.lineNumberBg).toEqual(parseColor(themes[name].bg));
      expect(screen.captureCharFrame()).toContain("Theme preview");
      if (name === "terminal") {
        const lines = screen.captureCharFrame().split("\n");
        const first = lines.findIndex(line => line.includes("Terminal  (current)"));
        expect(first).toBeGreaterThanOrEqual(0);
        for (const [index, themeName] of themeNames.entries()) {
          expect(lines[first + index]).toContain(themeLabels[themeName]);
        }
      }
      expect(screen.renderer.root.findDescendantById("revisions")).toBe(log);
      screen.mockInput.pressKey("j");
    }
    // Escape restores the theme as it closes the picker, so the first frame after it is already in the terminal theme.
    await pressEscape(screen);
    expect(getTheme(screen.renderer)).toBe(themes.terminal);
    await screen.renderOnce();
    expect(root.backgroundColor).toEqual(parseColor(themes.terminal.bg));
    expect(screen.captureCharFrame()).not.toContain("Theme preview");
    expect(screen.captureCharFrame().split("\n").find(line => line.includes("┃"))).toBe(before);
    expect(saved).toEqual([]);
    screen.mockInput.pressKey("t");
    for (let i = 0; i < themeNames.indexOf("gruvbox"); i++) screen.mockInput.pressKey("j");
    screen.mockInput.pressEnter();
    await screen.waitForVisualIdle();
    expect(saved).toEqual(["gruvbox"]);
    expect(getTheme(screen.renderer)).toBe(themes.gruvbox);
    expect(screen.captureCharFrame()).toContain("Theme: Gruvbox Dark");
    screen.mockInput.pressKey("t");
    expect(chooser.getSelectedOption()?.name).toBe("Gruvbox Dark  (current)");
    screen.mockInput.pressKey("j");
    await pressEscape(screen);
    expect(getTheme(screen.renderer)).toBe(themes.gruvbox);
  } finally {
    app.stop();
    screen.renderer.destroy();
    await f.cleanup();
  }
});

test("failed theme saves stay in the picker and Escape restores the previous theme", async () => {
  const { fixture } = await import("../fixture");
  const { Repository } = await import("../../src/repository/repository");
  const { createApp } = await import("../../src/app");
  const f = await fixture();
  const screen = await createTestRenderer({ width: 100, height: 30 });
  const app = createApp(screen.renderer, await Repository.open(f.path), themes.light, async () => { throw new Error("Read-only config"); });
  try {
    await app.start();
    screen.mockInput.pressKey("t");
    screen.mockInput.pressKey("j");
    screen.mockInput.pressEnter();
    await screen.waitForVisualIdle();
    expect(screen.captureCharFrame()).toContain("Read-only config");
    await pressEscape(screen);
    expect(getTheme(screen.renderer)).toBe(themes.light);
  } finally {
    app.stop();
    screen.renderer.destroy();
    await f.cleanup();
  }
});

// WCAG contrast between two opaque colours: 4.5 is the minimum for body text.
function contrast(a: RGBA, b: RGBA) {
  const luminance = (color: RGBA) => {
    const [r, g, b] = [color.r, color.g, color.b].map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
    return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
  };
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (light! + 0.05) / (dark! + 0.05);
}

// Every background a mouse selection can sit on: the screen, the panel, diff line tints, and the selected-row colours
// of menus and the bookmark field.
const selectionBackdrops = ["bg", "panel", "addedBg", "removedBg", "selected", "graphSelected"] as const;

// The terminal theme's colours are palette slots and the terminal's own defaults, so its tests below check them as
// a terminal with a given palette paints them.
for (const name of themeNames.filter(name => name !== "terminal")) {
  test(`${name} mouse selections are readable and stand out from what they cover`, () => {
    const theme = themes[name];
    const band = parseColor(theme.selection), text = parseColor(theme.selectionText);
    expect([band.intent, text.intent]).toEqual(["rgb", "rgb"]);
    expect(contrast(text, band)).toBeGreaterThanOrEqual(4.5);
    for (const backdrop of selectionBackdrops) {
      expect({ backdrop, contrast: contrast(band, parseColor(theme[backdrop])) >= 1.3 }).toEqual({ backdrop, contrast: true });
    }
  });
}

// Solarized's published colours in its terminal palette order, and the backgrounds and foregrounds of its light and
// dark variants, which share the palette. Colour 7 sits next to the light background.
const solarized = ["#073642", "#dc322f", "#859900", "#b58900", "#268bd2", "#d33682", "#2aa198", "#eee8d5",
  "#002b36", "#cb4b16", "#586e75", "#657b83", "#839496", "#6c71c4", "#93a1a1", "#fdf6e3"];
const terminalPalettes = {
  "Solarized Light": { palette: solarized, defaultBackground: "#fdf6e3", defaultForeground: "#657b83" },
  "Solarized Dark": { palette: solarized, defaultBackground: "#002b36", defaultForeground: "#839496" },
} as unknown as Record<string, TerminalColors & { defaultBackground: string; defaultForeground: string }>;

// A terminal theme colour as a terminal with `colors` paints it: a palette slot from its palette, and the terminal's
// own default from its background, or its foreground for text.
function painted(color: ColorInput, colors: TerminalColors, role: "background" | "text") {
  const parsed = parseColor(color);
  if (parsed.intent === "indexed") return hexToRgb(colors.palette[parsed.slot]!);
  if (parsed.intent === "default") return hexToRgb((role === "text" ? colors.defaultForeground : colors.defaultBackground)!);
  return parsed;
}

// The terminal theme's mouse selection, on a light and a dark terminal, as each terminal paints it. A terminal that
// reports its colours selects in its own foreground and background; one that reports nothing selects in palette
// colours, which must not assume a dark background.
for (const [name, colors] of Object.entries(terminalPalettes)) {
  for (const reported of [true, false]) {
    test(`terminal theme mouse selections stand out on ${name} ${reported ? "when it reports its colours" : "when nothing is reported"}`, async () => {
      const screen = await createTestRenderer({ width: 40, height: 10 });
      try {
        setTheme(screen.renderer, themes.terminal);
        if (reported) setTerminalColors(screen.renderer, colors);
        const theme = getTheme(screen.renderer);
        const band = painted(theme.selection, colors, "background"), text = painted(theme.selectionText, colors, "text");
        const backdrops: [string, RGBA][] = (["bg", "panel", "graphSelected", "addedBg", "removedBg"] as const)
          .map(backdrop => [backdrop, painted(theme[backdrop], colors, "background")]);
        if (reported) {
          // Inverse video: the text is as readable as the terminal's own.
          expect([band, text]).toEqual([hexToRgb(colors.defaultForeground), hexToRgb(colors.defaultBackground)]);
          const tint = matchTint(screen.renderer);
          if (!tint) throw new Error("Missing search match tint");
          backdrops.push(["search match", tint]);
        } else {
          expect(contrast(text, band)).toBeGreaterThanOrEqual(4);
        }
        for (const [backdrop, color] of backdrops) {
          expect({ backdrop, contrast: contrast(band, color) >= 3 }).toEqual({ backdrop, contrast: true });
        }
        // Menus select in blue, which every Solarized accent matches in lightness, so the band differs in hue.
        expect(band).not.toEqual(painted(theme.selected, colors, "background"));
      } finally {
        screen.renderer.destroy();
      }
    });
  }
}

// Without its own colours, a mouse selection inverts its cells, which on the terminal's own background can be black text
// on a dark screen. The app gives the renderer the theme's selection colours, and keeps them in step with the theme.
test("text selected with the mouse takes the theme's selection colours, and follows a theme change", () => withUiFixture("selection-colours", async ui => {
  const { renderer } = ui.screen;
  const expectSelection = (theme: Theme) => {
    expect(renderer.selectionBg).toEqual(parseColor(theme.selection));
    expect(renderer.selectionFg).toEqual(parseColor(theme.selectionText));
  };
  // The selected cells of `text`, painted in `theme`'s selection colours, then the unselected cells after it, on `rest`,
  // which the selection's band must differ from.
  const expectPainted = (text: string, theme: Theme, rest: ColorInput) => {
    const row = ui.screen.captureSpans().lines.find(line => line.spans.some(span => span.text === text));
    const at = row?.spans.findIndex(span => span.text === text) ?? -1;
    const selected = row?.spans[at], after = row?.spans[at + 1];
    expect({ text: selected?.text, fg: selected?.fg, bg: selected?.bg }).toEqual({ text, fg: parseColor(theme.selectionText), bg: parseColor(theme.selection) });
    expect(after?.bg).toEqual(parseColor(rest));
    expect(after?.bg).not.toEqual(selected?.bg);
  };
  await ui.until("console.log(message);");
  expectSelection(themes.terminal);
  // An added line of the working copy's new file, not its hunk header.
  await ui.selectText("console.log");
  expect(renderer.getSelection()?.getSelectedText()).toBe("console.log");
  expectPainted("console.log", themes.terminal, themes.terminal.addedBg);
  // The terminal theme's tints arrive with the terminal's colours, and the selection swaps its foreground and
  // background.
  renderer.emit("palette", { palette: ["#000000", "#ff0000", "#00ff00"], defaultBackground: "#000000", defaultForeground: "#ffffff" } as TerminalColors);
  expectSelection(getTheme(renderer));
  expect([renderer.selectionBg, renderer.selectionFg]).toEqual([RGBA.fromInts(255, 255, 255), RGBA.fromInts(0, 0, 0)]);
  // Applying the reported colours repaints the app, which drops the selection; select again once it has.
  await ui.screen.renderOnce();
  await ui.selectText("console.log");
  expectPainted("console.log", getTheme(renderer), getTheme(renderer).addedBg);
  ui.key("t");
  ui.key("j");
  await ui.until("Previewing Dark");
  expectSelection(themes.dark);
  ui.key("j");
  await ui.until("Previewing Light");
  expectSelection(themes.light);
  ui.key("RETURN");
  await ui.until("Theme: Light");
  await ui.selectText("console.log");
  expectPainted("console.log", themes.light, themes.light.addedBg);
  // The inline bookmark field sits on the graph's selection band, which the selection must not blend into.
  ui.key(" ");
  ui.choose("Set bookmark");
  await ui.until("Set bookmark ─");
  await ui.type("topic-branch");
  await ui.until("topic-branch");
  await ui.selectText("topic-bra");
  expect(renderer.getSelection()?.getSelectedText()).toBe("topic-bra");
  expectPainted("topic-bra", themes.light, themes.light.graphSelected);
}, {
  prepare: f => Bun.write(join(f.path, "greet.ts"), ["export function greet(name: string) {", "  const message = \"Hello, \" + name;", "  console.log(message);", "  return message;", "}", ""].join("\n")).then(() => {}),
}), 15_000);
