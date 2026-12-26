import { BoxRenderable, ScrollBoxRenderable, TextRenderable, measureEditText, type OptimizedBuffer, type RenderContext, type Renderable, type TextOptions, type WidthMethod } from "@opentui/core";

export const ELLIPSIS = "…";

/**
 * The columns OpenTUI draws one line of text in, under `widthMethod`: the renderer's `widthMethod`, which it picks for
 * the terminal and can change after startup, when the terminal's replies arrive (the renderer's `capabilities` event).
 * Anything the app measures or fits itself goes through this, so it agrees with what OpenTUI draws: a tab takes two
 * columns, and some symbols, emoji sequences and invisible code points take other widths than `Bun.stringWidth` gives
 * them. Pass text without control characters (see `terminalText`), which the editor measure would count as `^X`.
 */
export function textWidth(text: string, widthMethod: WidthMethod): number {
  return measureEditText(text, { widthMethod });
}

/** The screen column just past the area where `node` shows its children: inside its right border, or its scroll viewport. */
function clipRight(node: Renderable) {
  if (node instanceof ScrollBoxRenderable) return node.viewport.screenX + node.viewport.width;
  const border = node instanceof BoxRenderable ? node.border : false;
  return node.screenX + node.width - (border === true || (Array.isArray(border) && border.includes("right")) ? 1 : 0);
}

/**
 * Text that does not fit is cut at the end, and its last visible column becomes "…". This is the one rule for cutting
 * text. opentui's own `truncate` cuts in the middle with "...", and clipped text just stops at the edge.
 *
 * The text keeps its full content, so layout measures it at full width and it grows back when there is room again.
 * Each line is cut on its own and never wraps. The cut falls where the text stops being visible: its own right edge,
 * or the edge of an ancestor that clips it, such as a row that a bookmark badge runs past.
 */
export class EllipsisText extends TextRenderable {
  constructor(ctx: RenderContext, options: TextOptions) {
    super(ctx, { ...options, wrapMode: "none", truncate: false });
  }

  /** The screen column just past the last one that shows this text. */
  private visibleRight() {
    let right = this.screenX + this.width;
    for (let ancestor: Renderable | null = this.parent; ancestor; ancestor = ancestor.parent) {
      // A scroll box always clips, to its viewport; any other box clips inside its border, but not its padding.
      if (ancestor.overflow === "visible" && !(ancestor instanceof ScrollBoxRenderable)) continue;
      right = Math.min(right, clipRight(ancestor));
    }
    return right;
  }

  protected override renderSelf(buffer: OptimizedBuffer) {
    super.renderSelf(buffer);
    const right = this.visibleRight();
    if (right <= 0) return;
    const widths = this.lineInfo.lineWidthCols;
    for (let row = 0; row < Math.min(this.height, widths.length - this.scrollY); row++) {
      if (this.screenX + (widths[row + this.scrollY] ?? 0) - this.scrollX > right) {
        buffer.drawText(ELLIPSIS, right - 1, this.screenY + row, this.colorAt(row + this.scrollY, right - 1 - this.screenX + this.scrollX));
      }
    }
  }

  /**
   * The colour of the text at `column` of `line`, so the … takes the colour of what it replaces. Styled content sets
   * colours per chunk, and the renderable's own colour applies only where a chunk sets none.
   */
  private colorAt(line: number, column: number) {
    let row = 0, start = 0, last = this.fg;
    for (const chunk of this.content.chunks) {
      for (const [index, part] of chunk.text.split("\n").entries()) {
        if (index > 0) { row++; start = 0; }
        if (row > line) return last;
        const width = textWidth(part, this.ctx.widthMethod);
        if (row === line && width) {
          if (column < start + width) return chunk.fg ?? this.fg;
          last = chunk.fg ?? this.fg;
        }
        start += width;
      }
    }
    // A column past the measured end of the line takes the colour of the line's last text.
    return last;
  }
}

/**
 * Cuts a string to `width` terminal columns by the same rule, for widgets that draw their strings themselves. It
 * measures with `widthMethod` (the renderer's), so a caller re-fits its strings when that changes. `keep: "end"` cuts
 * the start instead, with the … first, for paths whose file name matters most.
 */
export function fitText(text: string, width: number, widthMethod: WidthMethod, keep: "start" | "end" = "start"): string {
  if (textWidth(text, widthMethod) <= width) return text;
  if (width <= 0) return "";
  // Printable ASCII has one column per grapheme in every width method, and none can join the ellipsis.
  if (Number.isInteger(width) && !/[^\x20-\x7e]/.test(text)) {
    return keep === "start" ? text.slice(0, width - 1) + ELLIPSIS : ELLIPSIS + text.slice(text.length - width + 1);
  }
  const bounds = [0, ...[...new Intl.Segmenter().segment(text)].map(({ index, segment }) => index + segment.length)];
  const part = (count: number) => keep === "start" ? text.slice(0, bounds[count]) : text.slice(bounds[bounds.length - 1 - count]);
  const cut = (count: number) => keep === "start" ? part(count) + ELLIPSIS : ELLIPSIS + part(count);
  // Each grapheme of the part adds columns and never takes any away, so the longest part that fits on its own is found
  // by bisection over grapheme boundaries: a handful of measures, even for the long rows of a destination list.
  let low = 0, high = bounds.length - 1;
  while (low < high) {
    const mid = Math.ceil((low + high) / 2);
    if (textWidth(part(mid), widthMethod) <= width) low = mid;
    else high = mid - 1;
  }
  // The … is then measured with the part it joins. A code point at the cut, such as a variation selector, can change
  // how wide the two are together, so a cut can be wider than a longer one: step down from the longest part that fits
  // to the longest cut that does.
  while (low > 0 && textWidth(cut(low), widthMethod) > width) low--;
  return cut(low);
}

/**
 * `text` in exactly `width` drawn columns, for a column the text after it lines up on: cut by `fitText`'s rule when it
 * is wider, and padded with spaces to the width OpenTUI draws it in, which a wide character or a combining mark makes
 * differ from its length.
 */
export function padText(text: string, width: number, widthMethod: WidthMethod): string {
  const fitted = fitText(text, width, widthMethod);
  return fitted + " ".repeat(Math.max(0, width - textWidth(fitted, widthMethod)));
}
