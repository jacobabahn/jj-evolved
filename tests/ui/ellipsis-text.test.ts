import { expect, test } from "bun:test";
import { createTestRenderer, setRendererCapabilities } from "@opentui/core/testing";
import { BoxRenderable, RGBA, StyledText, TextRenderable, fg } from "@opentui/core";
import { EllipsisText, fitText, padText, textWidth } from "../../src/ui/ellipsis-text";
import { ActionOverlay } from "../../src/ui/action-overlay";
import { homePath } from "../../src/app";

test("fitText keeps the start and ends a cut with one ellipsis column", () => {
  expect(fitText("Validate retry on network failures", 12, "unicode")).toBe("Validate re…");
  expect(fitText("fits", 4, "unicode")).toBe("fits");
  expect(fitText("日本語のテキスト", 7, "unicode")).toBe("日本語…");
  expect(fitText("anything", 0, "unicode")).toBe("");
  // A path keeps its end, where the file name is.
  expect(fitText("src/revisions/revision-log.ts", 12, "unicode", "end")).toBe("…sion-log.ts");
  expect(fitText("docs/日本語/読む.md", 9, "unicode", "end")).toBe("…/読む.md");
  // A soft hyphen followed by a variation selector is two columns alone, but the selector joins a … put before it.
  for (const keep of ["start", "end"] as const) {
    for (const method of ["unicode", "wcwidth", "unicode-wide"] as const) {
      for (const text of ["notes/draft\u00ad\ufe0fplan.md", "a\t\ufe0fb\u0903c\u00ad\ufe0fd", "dux\u0903 four"]) {
        for (let width = 1; width <= 12; width++) expect(textWidth(fitText(text, width, method, keep), method)).toBeLessThanOrEqual(width);
      }
    }
  }
});

// Each fitted line must take exactly the width OpenTUI lays it out in, with the … in its last column. The last three
// rows are where Bun.stringWidth measured differently: it counts a tab, a soft hyphen and a spacing mark such as
// Devanagari visarga as no columns, so the cut came too late and the line ran past its width.
test("fitText cuts where OpenTUI draws: wide emoji, one-cell symbols, invisible and odd-width code points", async () => {
  const screen = await createTestRenderer({ width: 30, height: 8 });
  try {
    const cases: [text: string, fitted: string][] = [
      ["fix 😀 the build", "fix 😀 th…"],
      ["‼ urgent: retry", "‼ urgent:…"],
      ["🗑 ⚛ trash atoms", "🗑 ⚛ trash…"],
      ["zero\u200bwidth\u2060 joins", "zero\u200bwidth\u2060…"],
      ["a\tb\tc defgh", "a\tb\tc d…"],
      ["co\u00adoperate now", "co\u00adoperat…"],
      ["dux\u0903 fourths", "dux\u0903 fourt…"],
    ];
    const rows = cases.map(([text]) => new TextRenderable(screen.renderer, { content: fitText(text, 10, screen.renderer.widthMethod) }));
    for (const row of rows) screen.renderer.root.add(row);
    await screen.renderOnce();
    expect(rows.map(row => row.plainText)).toEqual(cases.map(([, fitted]) => fitted));
    expect(rows.map(row => row.lineInfo.lineWidthCols[0])).toEqual(cases.map(() => 10));
  } finally {
    screen.renderer.destroy();
  }
});

// Under wcwidth, which OpenTUI picks for xterm, Alacritty, GNOME Terminal and VS Code, an emoji with a skin tone takes
// four columns; under unicode it takes two.
test("fitText measures with the width method it is given", () => {
  expect(fitText("ok 👍🏽 ship it", 8, "unicode")).toBe("ok 👍🏽 s…");
  expect(fitText("ok 👍🏽 ship it", 8, "wcwidth")).toBe("ok 👍🏽…");
});

test("padText fills exactly the columns it is given: padded by drawn width, cut past it", () => {
  expect(padText("main", 6, "unicode")).toBe("main  ");
  expect(padText("日本", 6, "unicode")).toBe("日本  ");
  expect(padText("e\u0301", 3, "unicode")).toBe("e\u0301  ");
  expect(padText("日本語のテキスト", 7, "unicode")).toBe("日本語…");
  // A wide character that would straddle the cut leaves a column, which is padded.
  expect(padText("日本語のテキスト", 8, "unicode")).toBe("日本語… ");
  // An emoji with a skin tone is two columns under unicode and four under wcwidth.
  expect(padText("ok 👍🏽", 8, "unicode")).toBe("ok 👍🏽   ");
  expect(padText("ok 👍🏽", 8, "wcwidth")).toBe("ok 👍🏽 ");
});

// A test renderer's native session picks its width method from the terminal the tests run in, and draws by it whatever
// the renderer's capabilities say. This one is pinned to unicode, so the drawn title can be compared under any terminal.
async function unicodeRenderer(width: number, height: number) {
  const saved = { force: process.env.OPENTUI_FORCE_UNICODE, wcwidth: process.env.OPENTUI_FORCE_WCWIDTH };
  process.env.OPENTUI_FORCE_UNICODE = "1";
  delete process.env.OPENTUI_FORCE_WCWIDTH;
  try {
    return await createTestRenderer({ width, height });
  } finally {
    if (saved.force === undefined) delete process.env.OPENTUI_FORCE_UNICODE; else process.env.OPENTUI_FORCE_UNICODE = saved.force;
    if (saved.wcwidth !== undefined) process.env.OPENTUI_FORCE_WCWIDTH = saved.wcwidth;
  }
}

// The terminal's replies can change the renderer's width method after startup; strings the app cut itself are cut again.
test("a change of width method cuts an overlay title again", async () => {
  const screen = await unicodeRenderer(30, 10);
  try {
    setRendererCapabilities(screen.renderer, { unicode: "unicode" });
    const overlay = new ActionOverlay(screen.renderer, "overlay");
    screen.renderer.root.add(overlay);
    // 30 columns, less the corners, the "─ " and " ─" beside the title and its own spaces, leaves 24.
    overlay.title = "Describe 👍🏽👍🏽 ready to ship now";
    const titleRow = () => screen.captureCharFrame().split("\n").find(line => line.includes("Describe"));
    await screen.renderOnce();
    expect(titleRow()).toContain(" Describe 👍🏽👍🏽 ready to … ");

    screen.renderer.emit("capabilities", setRendererCapabilities(screen.renderer, { unicode: "wcwidth" }));
    await screen.renderOnce();
    expect(screen.renderer.widthMethod).toBe("wcwidth");
    expect(titleRow()).toContain(" Describe 👍🏽👍🏽 ready… ");
  } finally {
    screen.renderer.destroy();
  }
});

test("EllipsisText cuts at its own edge and at the edge of a clipping row, and grows back", async () => {
  const screen = await createTestRenderer({ width: 40, height: 3 });
  try {
    const column = new BoxRenderable(screen.renderer, { width: 20, flexDirection: "column" });
    const shrunk = new EllipsisText(screen.renderer, { height: 1, content: "Validate retry on network failures" });
    const row = new BoxRenderable(screen.renderer, { height: 1, width: 20, flexDirection: "row", overflow: "hidden" });
    row.add(new EllipsisText(screen.renderer, { content: "abcdefghij", flexShrink: 0 }));
    row.add(new EllipsisText(screen.renderer, { content: "[login-flow]", marginLeft: 1, flexShrink: 0 }));
    row.add(new EllipsisText(screen.renderer, { content: "[main]", marginLeft: 1, flexShrink: 0 }));
    column.add(shrunk);
    column.add(row);
    screen.renderer.root.add(column);
    await screen.renderOnce();
    const [first, second] = screen.captureCharFrame().split("\n").map(line => line.slice(0, 20));
    expect(first).toBe("Validate retry on n…");
    expect(second).toBe("abcdefghij [login-f…");

    column.width = 40;
    row.width = 40;
    await screen.renderOnce();
    expect(screen.captureCharFrame().split("\n")[0]).toBe("Validate retry on network failures      ");
  } finally {
    screen.renderer.destroy();
  }
});

// Styled text colours its chunks and leaves the renderable's own colour unset, so an … drawn in that colour came out
// in the default white, invisible on the Light theme's pale selection band.
test("EllipsisText draws the … in the colour of the text it replaces", async () => {
  const screen = await createTestRenderer({ width: 20, height: 2 });
  const blue = RGBA.fromHex("#005a9c"), purple = RGBA.fromHex("#7540a0");
  try {
    const text = new EllipsisText(screen.renderer, { width: 10, height: 2,
      content: new StyledText([fg(purple)("abc "), fg(blue)("defghijklmnop\n"), fg(purple)("short")]) });
    screen.renderer.root.add(text);
    await screen.renderOnce();
    expect(screen.captureCharFrame().split("\n")[0]?.slice(0, 10)).toBe("abc defgh…");
    const cut = screen.captureSpans().lines[0]?.spans.find(span => span.text.includes("…"));
    expect(cut?.fg).toEqual(blue);
  } finally {
    screen.renderer.destroy();
  }
});

test("EllipsisText measures a tab as the two columns it is drawn in when colouring the …", async () => {
  const screen = await createTestRenderer({ width: 20, height: 1 });
  const purple = RGBA.fromHex("#7540a0");
  try {
    const text = new EllipsisText(screen.renderer, { width: 10, height: 1, content: new StyledText([fg(purple)("a\tbcdefghi")]) });
    screen.renderer.root.add(text);
    await screen.renderOnce();
    expect(screen.captureSpans().lines[0]?.spans.find(span => span.text.includes("…"))?.fg).toEqual(purple);
  } finally {
    screen.renderer.destroy();
  }
});

test("the header writes a path inside the home directory from ~", () => {
  expect(homePath("/home/me/dev/repo", "/home/me")).toBe("~/dev/repo");
  expect(homePath("/home/me", "/home/me")).toBe("~");
  expect(homePath("/home/meadow/repo", "/home/me")).toBe("/home/meadow/repo");
  expect(homePath("/tmp/repo", "")).toBe("/tmp/repo");
});
