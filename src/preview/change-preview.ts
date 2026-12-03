import { getTheme } from "../ui/theme";
import { highlightJjText } from "../ui/jj-highlighting";
import { BoxRenderable, CodeRenderable, DiffRenderable, ScrollBoxRenderable, StyledText, SyntaxStyle, TextRenderable, pathToFiletype, type ColorInput, type RenderContext, type Renderable } from "@opentui/core";
import { terminalText } from "../terminal-text";

// Each block becomes one child renderable while it is near the viewport; update returns false when the existing child cannot
// show the block. shape is what decides the block's height at a given width, and estimate guesses that height before the
// block has been laid out. A hunk's height also depends on its gutter's digits, which its file's gutter decides.
type Block = {
  id: string; shape: string; gutter?: Gutter;
  estimate: (width: number, digits: number) => number;
  create: (digits: number) => Renderable;
  update: (existing: Renderable, digits: number) => boolean;
};
// The hunks of a file share one gutter, so their code starts in the same column. opentui sizes a gutter's digits to the
// larger of its largest line number and its count of rows, wrapped rows included, so the digits a file needs depend on the
// width: digits is the count at width, and only grows while the width stays the same. shape is the file's text.
type Gutter = { shape: string; lines: number; hunks: Block[]; width: number; digits: number };
type Height = { width: number; digits: number; value: number; measured: boolean };
const signatures = new WeakMap<Renderable, string>();
// Applying tree-sitter highlights stalls the main thread for about 1.65 ms per KB of highlighted text, plus a few ms per hunk,
// however the text is split into hunks: a 12 MB diff across 400 files froze the app for about 19 seconds. The budget caps that
// stall near 300 ms. Past it a hunk keeps its diff colours but not syntax colours.
export const highlightLimits = { totalChars: 128_000 };
// opentui bundles tree-sitter parsers only for these filetypes (defaultParserDescriptors in @opentui/core, with the react
// variants as aliases) and exports no way to ask. pathToFiletype names many more, but those are never highlighted, so they
// get no filetype: they would spend the budget on colours that never come, and each would cost a worker round trip.
export const parserFiletypes: ReadonlySet<string> = new Set(["javascript", "javascriptreact", "typescript", "typescriptreact", "markdown", "markdown_inline", "zig"]);
const styledSignature = (text: StyledText) => JSON.stringify(text.chunks.map(chunk => [chunk.text, chunk.fg?.toInts(), chunk.bg?.toInts(), chunk.attributes]));

// Lines of these lengths take this many rows at a given width, if they wrap at characters; word wrapping can take a few more.
const wrapped = (lengths: readonly number[], width: number) => lengths.reduce((total, length) => total + Math.max(1, Math.ceil(length / Math.max(1, width))), 0);
const rows = (text: string, width: number) => wrapped(text.split("\n").map(line => line.length), width);
// Blocks at most this many terminal heights above and below the viewport have renderables. Scrolling a page in either
// direction then shows blocks that already exist, and a diff of any length keeps a few screens of renderables alive.
const margin = 1;
// Columns a unified diff's gutter spends besides its digits: a column of padding on each side and the sign column, which
// minDigits always reserves, even for a hunk of context lines.
const GUTTER = 4;
const digits = (value: number) => String(Math.max(1, value)).length;
// The digits a child's gutter was given; other blocks have none.
const drawnDigits = (child: Renderable) => child instanceof DiffRenderable ? child.gutter.minDigits ?? 0 : 0;
const RANGE = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))?/;

export class ChangePreview extends BoxRenderable {
  prefixes: ReadonlyMap<string, string> = new Map();
  private value = "";
  private syntax = this.createSyntax();
  private items: Block[] = [];
  private positions = new Map<string, number>();
  private heights = new WeakMap<Block, Height>();
  // The block each live child shows, so a frame only updates children whose block changed.
  private shown = new WeakMap<Renderable, Block>();
  // Stand in for the blocks before and after the window. Padding cannot: opentui's diffs measure their height within what the
  // parent has left, and padding taller than the viewport leaves them none.
  private above: BoxRenderable;
  private below: BoxRenderable;
  private spaced = [0, 0];
  // The scroll position before this frame's layout, with other moves made during the frame, and how far blocks above it
  // measured this frame have moved it.
  private anchor = { top: 0, shift: 0 };

  private createSyntax() { return SyntaxStyle.fromStyles({
    default: { fg: getTheme(this.ctx).text }, keyword: { fg: getTheme(this.ctx).changeId, bold: true },
    string: { fg: getTheme(this.ctx).bookmark }, comment: { fg: getTheme(this.ctx).muted, italic: true },
    number: { fg: getTheme(this.ctx).number }, boolean: { fg: getTheme(this.ctx).number }, constant: { fg: getTheme(this.ctx).number },
    function: { fg: getTheme(this.ctx).commit }, type: { fg: getTheme(this.ctx).accent }, property: { fg: getTheme(this.ctx).property },
    operator: { fg: getTheme(this.ctx).operator }, punctuation: { fg: getTheme(this.ctx).operator },
  }, this.ctx.nativeScene); }

  applyTheme() {
    for (const child of this.getChildren()) if (this.shown.has(child)) child.destroyRecursively();
    this.syntax.destroy();
    this.syntax = this.createSyntax();
    this.content = this.value;
  }

  constructor(ctx: RenderContext, id: string, content = "") {
    super(ctx, { id, width: "100%", flexDirection: "column", flexShrink: 0 });
    this.above = new BoxRenderable(ctx, { id: `${id}-above`, height: 0, flexShrink: 0 });
    this.below = new BoxRenderable(ctx, { id: `${id}-below`, height: 0, flexShrink: 0 });
    this.add(this.above);
    this.add(this.below);
    this.content = content;
    // Only blocks near the viewport have renderables; two spacers stand in for the rest. It runs before every layout, so
    // scrolling, resizing and new text all move the window.
    this.onLifecyclePass = () => { this.layoutWindow(); };
  }

  get content() { return this.value; }
  // Refreshes usually repeat the text on screen, so unchanged sections keep their renderables and changed hunks
  // update in place; only cells whose content differs are redrawn.
  set content(value: string) {
    this.value = terminalText(value);
    const previous = new Map(this.items.map(block => [block.id, block]));
    this.items = this.blocks();
    this.positions = new Map(this.items.map((block, index) => [block.id, index]));
    // A block whose text has the same shape keeps the height it was measured at, so a reload lays out like the text it replaces.
    for (const block of this.items) {
      const old = previous.get(block.id);
      const height = old && this.heights.get(old);
      if (old && height?.measured && old.shape === block.shape) this.heights.set(block, height);
      // A file whose text is unchanged keeps the digits its gutter grew to, so a reload draws it as before.
      if (block.gutter && old?.gutter?.shape === block.gutter.shape) Object.assign(block.gutter, { width: old.gutter.width, digits: old.gutter.digits });
    }
    this.layoutWindow();
  }

  private layoutWindow() {
    const laidOut = this.getLayout().width;
    const width = laidOut > 0 ? Math.round(laidOut) : this.ctx.width;
    let changed = false;
    for (const child of this.getChildren()) {
      const block = this.shown.get(child);
      const value = child.getLayout().height;
      if (!block || !(laidOut > 0) || !Number.isFinite(value)) continue;
      const drawn = drawnDigits(child);
      const height = this.heights.get(block);
      if (height?.width !== width || height.digits !== drawn || height.value !== value || !height.measured) changed = true;
      this.heights.set(block, { width, digits: drawn, value, measured: true });
    }
    // A hunk's rows with a gutter of these digits: as measured if it was laid out so, otherwise estimated.
    const rowsAt = (block: Block, count: number) => {
      const known = this.heights.get(block);
      return known?.width === width && known.digits === count ? known.value : block.estimate(width, count);
    };
    const settled = new Set<Gutter>();
    const digitsOf = (block: Block) => {
      const gutter = block.gutter;
      if (!gutter || settled.has(gutter)) return gutter?.digits ?? 0;
      settled.add(gutter);
      if (gutter.width !== width) Object.assign(gutter, { width, digits: gutter.lines });
      // More digits leave the code narrower, and wrapping it can take more rows and so more digits. The count only grows
      // and the rows are finite, so this ends.
      for (let need = gutter.digits; ; gutter.digits = need) {
        for (const hunk of gutter.hunks) need = Math.max(need, digits(rowsAt(hunk, gutter.digits)));
        if (need === gutter.digits) return need;
      }
    };
    const height = (block: Block) => {
      const count = digitsOf(block);
      let known = this.heights.get(block);
      if (known?.width !== width || known.digits !== count) this.heights.set(block, known = { width, digits: count, value: block.estimate(width, count), measured: false });
      return known.value;
    };
    const scroll = this.scrollBox();
    // No viewport is taller than the terminal. The viewport's own height comes from the last layout, which may predate the
    // preview being shown, and would leave the window empty until something else drew a frame.
    const view = this.ctx.height;
    // The previous layout places this preview inside the scrolled content; any siblings above it scroll too.
    const offset = scroll ? this.y - scroll.content.y : 0;
    const top = (scroll ? scroll.scrollTop : 0) - offset;
    this.anchor = { top: scroll ? scroll.scrollTop : 0, shift: 0 };
    let start = this.items.length, end = this.items.length, y = 0;
    for (const [index, block] of this.items.entries()) {
      const bottom = y + height(block);
      if (start === this.items.length && bottom > top - margin * view) start = index;
      if (y >= top + (1 + margin) * view) { end = index; break; }
      y = bottom;
    }
    for (const child of this.getChildren()) {
      const position = this.positions.get(child.id);
      if (this.shown.has(child) && (position === undefined || position < start || position >= end)) child.destroyRecursively();
    }
    for (let index = start; index < end; index++) {
      const block = this.items[index]!;
      const assumed = height(block);
      const count = digitsOf(block);
      let existing = this.getRenderable(block.id);
      if (existing && (this.shown.get(existing) !== block || drawnDigits(existing) !== count)) {
        if (block.update(existing, count)) this.shown.set(existing, block);
        else { existing.destroyRecursively(); existing = undefined; }
      }
      if (!existing) {
        const created = block.create(count);
        this.shown.set(created, block);
        if (laidOut > 0) this.measure(created, block, width, count, assumed, scroll);
        else changed = true;
        this.add(created, index - start + 1);
      }
    }
    let before = 0, after = 0;
    for (const [index, block] of this.items.entries()) {
      if (index < start) before += height(block);
      else if (index >= end) after += height(block);
    }
    // The height getter reports at least 1, so the spacers' set heights are kept here.
    if (this.spaced[0] !== before) this.above.height = this.spaced[0] = before;
    if (this.spaced[1] !== after) this.below.height = this.spaced[1] = after;
    // A child laid out at a new height can move the window, so the next frame checks again until heights settle.
    if (changed) this.requestRender();
  }

  // A new block's first layout, in the frame that adds it, gives its real height before that frame paints. A block above
  // the viewport that is taller or shorter than assumed moves what is on screen by the difference, so the scroll moves by
  // as much and the view stays put. Whether it is above is decided now, not when it was created: new text is laid out at
  // the old text's scroll position, and a caller that then shows it from the top has nothing above to keep in place.
  // Both the check and the move start from the scroll position before this frame's layout, which the lifecycle pass
  // records after any scrollTo of the caller's. By the time this runs, the layout may already have clamped the scroll to
  // shrunken content, and moving from there would take the same shrink off twice. Any other move since then, such as a
  // drag selection's auto-scroll step, is kept: whatever the clamp alone does not explain moves the position too.
  private measure(created: Renderable, block: Block, width: number, count: number, assumed: number, scroll: ScrollBoxRenderable | undefined) {
    created.onSizeChange = () => {
      created.onSizeChange = undefined;
      const value = created.getLayout().height;
      if (this.shown.get(created) !== block || !Number.isFinite(value)) return;
      this.heights.set(block, { width, digits: count, value, measured: true });
      if (scroll) {
        const kept = this.anchor.top + this.anchor.shift;
        const limit = Math.max(0, scroll.scrollHeight - scroll.viewport.height);
        this.anchor.top += scroll.scrollTop - Math.max(0, Math.min(kept, limit));
        const above = created.y - scroll.content.y < this.anchor.top + this.anchor.shift;
        if (above && value !== assumed) scroll.scrollTop = this.anchor.top + (this.anchor.shift += value - assumed);
      }
      // The block's real height can move the window, so the next frame works it out again.
      this.requestRender();
    };
  }

  private scrollBox() {
    for (let parent = this.parent; parent; parent = parent.parent) if (parent instanceof ScrollBoxRenderable) return parent;
    return undefined;
  }

  private blocks(): Block[] {
    const theme = getTheme(this.ctx);
    const blocks: Block[] = [];
    const text = (id: string, content: string | StyledText, fg: ColorInput, options: { width?: "100%"; wrapMode?: "word" } = { width: "100%", wrapMode: "word" }) => {
      // A theme change rebuilds every child, so the text alone decides whether a child needs repainting.
      const signature = typeof content === "string" ? content : styledSignature(content);
      const plain = typeof content === "string" ? content : content.chunks.map(chunk => chunk.text).join("");
      blocks.push({
        id, shape: signature,
        estimate: width => options.wrapMode ? rows(plain, width) : plain.split("\n").length,
        create: () => { const renderable = new TextRenderable(this.ctx, { id, content, fg, flexShrink: 0, ...options }); signatures.set(renderable, signature); return renderable; },
        update: existing => {
          if (!(existing instanceof TextRenderable)) return false;
          if (signatures.get(existing) !== signature) { existing.content = content; signatures.set(existing, signature); }
          return true;
        },
      });
    };
    let highlightedChars = 0;
    const sections = this.value.split(/(?=^diff --git )/m);
    for (const [index, section] of sections.entries()) {
      const id = `${this.id}-${index}`;
      const path = /^\+\+\+ b\/(.+)$/m.exec(section)?.[1] ?? /^--- a\/(.+)$/m.exec(section)?.[1];
      if (!section.startsWith("diff --git ") || !/^@@ /m.test(section)) {
        text(id, highlightJjText(section.replace(/\n$/, ""), this.prefixes, theme), theme.text);
        continue;
      }
      const headerEnd = section.search(/^@@ /m);
      const header = section.slice(0, headerEnd);
      text(`${id}-header`, header.trimEnd(), theme.muted);
      const hunks = section.slice(headerEnd).split(/(?=^@@ )/m).map(hunk => {
        const lines = hunk.split("\n");
        const end = lines.findIndex((line, index) => index > 0 && !/^(?:[ +\-]|\\ No newline at end of file)/.test(line));
        const patch = end < 0 ? hunk : lines.slice(0, end).join("\n") + "\n";
        // The diff shows the patch's lines after its @@ line without their first column, which holds the sign, and without
        // "\\ No newline" markers; the patch ends in a newline.
        const code = patch.slice(patch.indexOf("\n") + 1, -1).split("\n").filter(line => !line.startsWith("\\")).map(line => Math.max(0, line.length - 1));
        const range = RANGE.exec(lines[0] ?? "");
        const last = (start?: string, count = "1") => Number(start ?? 0) + Number(count) - 1;
        const widest = range ? Math.max(last(range[1], range[2]), last(range[3], range[4])) : 0;
        return { lines, patch, code, widest, trailing: end < 0 ? "" : lines.slice(end).join("\n").trim() };
      });
      const gutter: Gutter = { shape: section, lines: digits(Math.max(...hunks.map(hunk => hunk.widest))), hunks: [], width: -1, digits: 0 };
      for (const [hunkIndex, { lines, patch, code, trailing }] of hunks.entries()) {
        // Hunks are budgeted in document order, so what the user reads first keeps its colours. A hunk that does not fit what is
        // left is skipped, and smaller hunks after it can still be highlighted.
        const detected = pathToFiletype(path ?? "");
        const grammar = detected && parserFiletypes.has(detected) ? detected : undefined;
        const skipped = !!grammar && highlightedChars + patch.length > highlightLimits.totalChars;
        const filetype = skipped ? undefined : grammar;
        if (filetype) highlightedChars += patch.length;
        text(`${id}-hunk-${hunkIndex}`, skipped ? `${lines[0] ?? ""}  (diff too large to highlight)` : lines[0] ?? "", theme.hunk);
        const diffId = `${id}-diff-${hunkIndex}`;
        const diff = header + patch;
        const block: Block = {
          id: diffId, shape: diff, gutter,
          estimate: (width, count) => wrapped(code, width - count - GUTTER),
          create: minDigits => {
            const renderable = new DiffRenderable(this.ctx, {
              id: diffId, width: "100%", diff, filetype, syntaxStyle: this.syntax, gutter: { minDigits },
              lineNumberFg: theme.muted, lineNumberBg: theme.bg,
              addedLineNumberBg: theme.addedGutter, removedLineNumberBg: theme.removedGutter,
              view: "unified", showLineNumbers: true, wrapMode: "word", flexShrink: 0,
              fg: theme.text, addedBg: theme.addedBg, removedBg: theme.removedBg, contextBg: theme.bg,
              addedContentBg: theme.addedBg, removedContentBg: theme.removedBg, contextContentBg: theme.bg,
              addedSignColor: theme.addedSign, removedSignColor: theme.removedSign,
            });
            // Streaming code keeps its highlighted text on screen while a changed hunk is highlighted again.
            const code = renderable.findDescendantById(`${diffId}-left-code`);
            if (code instanceof CodeRenderable) code.streaming = true;
            return renderable;
          },
          update: (existing, minDigits) => {
            if (!(existing instanceof DiffRenderable) || existing.filetype !== filetype) return false;
            existing.gutter = { minDigits };
            if (existing.diff === diff) return true;
            const code = existing.findDescendantById(`${diffId}-left-code`);
            // The first highlight has already drawn, so later text waits for its highlight instead of flashing unstyled.
            if (code instanceof CodeRenderable) code.drawUnstyledText = false;
            existing.diff = diff;
            return true;
          },
        };
        gutter.hunks.push(block);
        blocks.push(block);
        if (patch.includes("\\ No newline at end of file")) text(`${id}-newline-${hunkIndex}`, "\\ No newline at end of file", theme.muted, {});
        if (trailing) text(`${id}-after-${hunkIndex}`, highlightJjText(trailing, this.prefixes, theme), theme.text);
      }
    }
    return blocks;
  }

  override destroy() {
    super.destroy();
    this.syntax.destroy();
  }
}
