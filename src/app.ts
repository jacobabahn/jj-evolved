import { ListSearch, RevisionSearch, matchingRevisions } from "./ui/revision-search";
import { GroupedSelect } from "./ui/grouped-select";
import { contextView, loadHistory, searchScope, type LoadedHistory, type NavigationView, type Search } from "./revisions/history-view";
import { bindingLabel, defaultBindings, KeySequence, keyLabel, keymap, presetNames, scopeActions, type Action, type Keybindings, type Keymap, type Scope } from "./ui/keybindings";
import { applyCompletion, bookmarkNameCompletions, historyCompletions, revsetCompletions, type Completion } from "./revisions/revset-completion";
import { memoryRevsetHistory, recordRevset, type RevsetHistoryStore } from "./revisions/revset-history";
import { MutationReview } from "./history/mutation-review";
import { PreviewSession } from "./preview/preview-session";
import { getTheme, setTerminalColors, setTheme, themeScrollbars, themes, themeNames, themeLabels, type ThemeName, type Theme } from "./ui/theme";
import { highlightJjText, revisionPrefixes } from "./ui/jj-highlighting";
import { ChangePreview } from "./preview/change-preview";
import {
  BorderChars, BoxRenderable, RendererControlState, TextAttributes, InputRenderable, ScrollBoxRenderable, SelectRenderable, StyledText,
  TextRenderable, TextareaRenderable, bg, fg, type BorderSides, type CliRenderer, type KeyEvent, type TerminalColors, type WidthMethod,
} from "@opentui/core";
import { TreeComparisonView } from "./history/tree-comparison";
import { ActionOverlay } from "./ui/action-overlay";
import { joinKeys, keyPair, shortcutBar, type Shortcut, type ShortcutLine } from "./ui/shortcut-bar";
import { HistoryForm } from "./history/history-form";
import { RevisionLog } from "./revisions/revision-log";
import { FileList, statusLetter, type FileListState, type FileTargets } from "./revisions/file-list";
import { Repository, fileHistoryRevset } from "./repository/repository";
import { terminalText } from "./terminal-text";
import { EllipsisText, fitText, padText, textWidth } from "./ui/ellipsis-text";
import { homedir } from "node:os";
import { isRealRemote, pushRoute, sameTarget, shortChangeId, rebaseTargets, rebaseTargetName, rebaseTargetText, type RebaseTarget, type InteractiveAction, type Mutation, type PreparedMutation, type Revision, type Snapshot, type Bookmark, type ChangedFile, type Remote, type RevsetAlias } from "./repository/model";

type Choice = { name: string; description: string; choose: () => void; preview?: (signal: AbortSignal) => Promise<string>; key?: string; hotkey?: boolean; header?: boolean };
/** One extra key a review offers besides apply, such as also deleting a bookmark on its remote. */
type ReviewOption = { key: string; hint: string; choose: () => void };
/** What follows a review once it has been applied: it may open the next review, or return a note for the message line. */
type ReviewStep = () => Promise<string | void>;
/** What a review adds to apply and cancel: an extra key, a next step, and footer labels for Enter and Escape. */
// `cancelled` is the message when the review is closed without applying, for a review that follows work already done.
type ReviewExtras = { option?: ReviewOption; then?: ReviewStep; labels?: { apply: string; cancel: string }; cancelled?: string };

/**
 * Choosing a rebase destination in the graph. A between rebase picks two boundaries in turn: `after` first, then the
 * revision to insert before; each one chosen stays while the other is picked again.
 */
type InlineRebase = { kind: "rebase"; descendants: boolean; scope: Revision[]; target: RebaseTarget; picking: "after" | "before"; after: Revision | null; before: Revision | null };

type Prompt =
  | { kind: "browse" }
  | { kind: "theme"; original: Theme }
  | { kind: "inline"; source: Revision; action: InlineRebase | { kind: "squash" } }
  | { kind: "form"; form: HistoryForm }
  | { kind: "search"; view: NavigationView; previous: Search; returnPoint: NavigationView | null }
  | { kind: "revset" }
  | { kind: "describe"; revision: Revision; original: string; discard: boolean }
  | { kind: "picker"; title: string; all: Choice[]; choices: Choice[]; attach?: () => void; source: boolean }
  // `typing` holds the filter from before the one being typed, which Escape restores; null when no filter is being typed.
  | { kind: "files"; revision: Revision; files: ChangedFile[]; typing: string | null }
  | { kind: "text"; label: string; accept: (value: string) => void }
  // Typing a bookmark name into the revision's row, with suggestions beneath it in the graph.
  | { kind: "bookmark"; revision: Revision }
  | { kind: "help" }
  | { kind: "confirm"; action: Mutation; edit: (() => void) | null; back: (() => void) | null; extras: ReviewExtras };
/** The changed-files browser as an action started from it found it, so cancelling the action can put it back. */
type FilesReturn = FileListState & { revision: Revision; files: ChangedFile[]; path: string | undefined };

const noRemotes = "No Git remotes are configured. Add one in your terminal with jj git remote add <name> <url>.";
// How many rows `text` takes when wrapped at word boundaries to `width` columns.
function wrappedLines(text: string, width: number, widthMethod: WidthMethod) {
  let rows = 0;
  for (const line of text.split("\n")) {
    let used = 0;
    rows++;
    for (const word of line.split(" ")) {
      const size = textWidth(word, widthMethod);
      if (used && used + 1 + size > width) { rows++; used = 0; }
      used = used ? used + 1 + size : size;
      while (used > width) { rows++; used -= width; }
    }
  }
  return rows;
}
/**
 * jj points at a revset's syntax error with a caret under the query. The prompt's field shows the query directly above
 * the feedback rows, so the caret goes under the field, with jj's note beside it and the error on the next row; the
 * full text stays one key away. Other errors are shown as they are.
 */
export function revsetErrorFeedback(text: string, query: string, widthMethod: WidthMethod, indent = 0, width = Infinity) {
  const column = /--> 1:(\d+)/.exec(text)?.[1];
  const marker = /^\s*\|\s(\s*)(\^-*\^?)\s*$/m.exec(text);
  const mark = marker?.[2];
  if (!column || !mark) return text;
  const note = /^\s*= (.+)$/m.exec(text)?.[1] ?? "";
  const summary = (text.split("\n")[0] ?? "").replace(/^Error: /, "");
  const extra = note && !summary.endsWith(note) ? note : "";
  // jj counts characters; the field draws wide ones in two cells. A caret that would fall past the field's edge, where
  // the field scrolls, has nothing to point at, so the column goes into the message instead.
  const at = indent + textWidth([...query].slice(0, Number(column) - 1).join(""), widthMethod);
  if (indent + textWidth(query, widthMethod) > width || at + mark.length > width) return `${summary} at column ${column}${extra ? `: ${extra}` : ""}`;
  const caret = `${" ".repeat(at)}${mark}`;
  return `${caret}${extra ? fitText(` ${extra}`, width - textWidth(caret, widthMethod), widthMethod) : ""}\n${summary}`;
}
const menuActions = new Set<Action>(["edit", "new", "describe", "describeExternal", "rebase", "squash", "split", "git", "publish", "abandon", "files", "absorb", "evolution", "status", "undo", "loadMore"]);
function helpSections(scopes: Record<Scope, Keybindings>): { title: string; rows: [string, string][] }[] {
  const bindings = scopes.revisions, files = scopes.files, menu = scopes.menu, prompt = scopes.prompt;
  // "/" pairs a row's actions as the footer does ("j/k" for down and up), and ", " separates further sets of keys for
  // the same actions ("j/k, down/up"). Sets are lined up from the last key, so an action's extra key comes first on
  // its own ("Tab, ^N/^P" for next and previous suggestion).
  const keys = (actions: Action[], table = bindings) => {
    const bound = actions.filter(action => table[action].length);
    if (!bound.length) return actions.some(action => menuActions.has(action)) ? "(Space menu)" : "(unbound)";
    // One action's keys are alternatives, written as the footer writes them ("l/Right").
    if (bound.length === 1) return joinKeys(table[bound[0]!].map(bindingLabel));
    const depth = Math.max(...bound.map(action => table[action].length));
    const at = (action: Action, index: number) => table[action][index - (depth - table[action].length)];
    const sets = Array.from({ length: depth }, (_, index) => bound.flatMap(action => at(action, index) ?? []).map(bindingLabel));
    return sets.map(joinKeys).join(", ");
  };
  const slash = (...labels: string[]) => labels.filter(label => label !== "unbound").join("/");
  // Every key for one action, and any fixed ones after them, as the footer writes alternatives.
  const either = (table: Keybindings, action: Action, ...fixed: string[]) => joinKeys([...table[action].map(bindingLabel), ...fixed]);
  // An unbound file action is still in the file browser's action menu.
  const fileKeys = (action: Action) => files[action].length ? keys([action], files) : files.fileActions.length ? `(${keyLabel(files, "fileActions", true)} menu)` : "(unbound)";
  return [
    { title: "Navigate", rows: [
      [keys(["down", "up"]), "Move through revisions"],
      [keys(["focus"]), "Switch focus between the revisions and the preview"],
      [keys(["workingCopy", "parent", "child"]), "Jump to the working copy / parent / child; choose when there are several"],
      [keys(["return"]), "Return from a temporary reveal, or from a file's history to its revset and files, to the previous view"],
      [keys(["loadMore"]), "Load 200 more revisions, keeping the selection"],
      [keys(["refresh"]), "Refresh history now; external changes also refresh automatically"],
      [keys(["help"]), "Show this help"],
      [keys(["lastError"]), `Show the last error in full; Esc or ${keyLabel(bindings, "diff")} returns to the diff`],
      [either(bindings, "quit", "^C"), "Quit"],
    ] },
    { title: "Preview pane", rows: [
      [keys(["togglePreview"]), "Hide or show the preview; the graph expands when hidden"],
      [keys(["pageDown", "pageUp"]), "Scroll the preview by page"],
      [keys(["previewDown", "previewUp"]), "Scroll the preview by line, keeping graph focus"],
      [keys(["previewHalfDown", "previewHalfUp"]), "Scroll the preview by half page"],
      [keys(["diff"]), "Show the selected revision's diff"],
      [keys(["files"]), `Expand changed files under the revision; ${slash(keyLabel(files, "down", true), keyLabel(files, "up", true))} file, Enter focus diff, ${either(files, "back", "Esc")} collapse`],
      [keys(["selectFile"], files), "In changed files, select or unselect the highlighted file, marked ✓; the footer counts the selection"],
      [keys(["clearSelection"], files), "In changed files, unselect every file"],
      [keys(["filterFiles"], files), `In changed files, show only paths containing the typed text, ignoring case; selections stay when hidden, and ${either(files, "back", "Esc")} clears the filter before collapsing`],
      [fileKeys("split"), "In changed files, split the selected files, or the highlighted one when none are, into a first change: the split chooser opens with them ticked"],
      [fileKeys("squash"), "In changed files, squash the selected files, or the highlighted one, in the squash form with them as its files"],
      [fileKeys("absorb"), "In changed files, preview absorbing only the selected files' edits, or the highlighted one's, into mutable ancestors"],
      [keys(["fileHistory"], files), `In changed files, show the history of the highlighted file: every revision that changes that exact path, as the revset files(root-file:"…"); ${keyLabel(bindings, "return")} returns to the revset and files you had`],
      [keys(["restoreFiles"], files), "In changed files, preview restoring the selected files, or the highlighted one, from the change's parent, undoing the change's own edits to them; the actions menu also restores them from a revision you choose"],
      [keys(["fileActions"], files), "In changed files, the actions for the selected files, or the highlighted one: split or squash in the app or in JJ's diff editor, offering only those files, absorb only them, or restore them from the parent or another revision. The footer says which files they act on; cancelling returns to the files with the selection and filter kept"],
      [keys(["status"]), "Working-copy status; Esc returns to the change preview"],
      [keys(["theme"]), "Choose a theme, preview and save"],
    ] },
    { title: "Search & revsets", rows: [
      [keys(["filter"]), "Enter a revset; empty restores the jj log default; recent revsets are suggested on open"],
      [keys(["search"]), "Search descriptions, bookmarks and ID prefixes in the active revset"],
      [keys(["nextMatch", "previousMatch"]), "Next / previous search match, wrapping"],
      [keys(["clearSearch"]), "Clear the accepted search"],
      ["/ in pickers", "Search all revisions in destination lists by text, tag or ID, or type a revset that names one revision"],
    ] },
    { title: "Edit changes", rows: [
      [keys(["describe"]), "Describe the selected change in the app, including multiline text"],
      [keys(["describeExternal"]), "Describe the selected change in JJ's configured editor"],
      [keys(["new"]), "Create an empty child of the selection immediately"],
      [keys(["edit"]), "Make the selection the working copy immediately"],
      [keys(["rebase"]), "Choose a rebase destination in the graph"],
      [keys(["rebaseScope"]), `While choosing a rebase destination, include descendants; ${keyLabel(bindings, "loadMore")} and ${keyLabel(bindings, "togglePreview")} also apply`],
      [keys(["rebaseTarget"]), "While choosing a rebase destination, switch the target: onto it, insert before it, insert after it, or between two revisions (Enter picks the one to go after, then the one to go before; Esc goes back to the first)"],
      [keys(["squash"]), "Choose a squash destination in the graph"],
      ["Drag change", "Drop a change onto another change to preview a rebase"],
      [keys(["split"]), "Split selected files into a new first change"],
      [keys(["abandon"]), "Preview abandoning the selected change"],
      [keys(["absorb"]), "Preview absorbing edits into mutable ancestors"],
      [keys(["actions"]), "Action menu grouped by task, showing each item's key; / filters by name"],
    ] },
    { title: "History & recovery", rows: [
      [keys(["evolution"]), "Browse the selected change's evolution and each version's rewrite diff"],
      [keys(["operations"]), "Operation history: inspect an operation or restore its state"],
      [keys(["undo"]), "Preview undo of the latest operation"],
    ] },
    { title: "Bookmarks & remotes", rows: [
      [keys(["setBookmark"]), "Set a bookmark on the selected change: type a new name to create one, or Tab to an existing one to move it here"],
      [keys(["bookmarks"]), "Bookmarks with their sync state: move, rename, push, track or untrack; delete locally or also on the remote"],
      [keys(["git"]), "Git menu: p pushes the selected change under its bookmark, advancing the nearest ancestor bookmark or asking for a name; n pushes it under another name; f fetches; F fetches from every remote; s fetches, then previews rebasing the selected stack onto trunk(); r browses remotes"],
      ["Drag [bookmark]", "Drop a local bookmark onto another change to preview a move; Esc or dropping outside the graph cancels"],
    ] },
    { title: "Symbols", rows: [
      ["@", "Working copy"],
      ["!", "Conflict"],
      ["●", "Change that will move in the pending rebase or squash"],
      ["↳", "Existing change a rebase before, after or between moves onto the rebased changes"],
      ["*", "Search match"],
      ["+", "Revision outside the active revset in a temporary view"],
      ["~", "Omitted history in the ancestry lines"],
      ["[bookmark]", "Local bookmark label, in step with its remote if it has one; drag it to move the bookmark"],
      ["[name ↑2↓1]", "Local bookmark 2 commits ahead of and 1 behind its tracked remote"],
      ["[name*]", "Local bookmark that is on no remote yet"],
      ["[name@remote]", "Remote bookmark that is untracked or at a different change than the local one"],
    ] },
    { title: "In menus and prompts", rows: [
      [keys(["down", "up"], menu), "Choose an item; arrows always work"],
      ["Enter", "Apply / confirm; newline in the description editor"],
      [keys(["saveDescription"], prompt), "Save the description"],
      [keys(["nextCompletion", "previousCompletion"], prompt), "Next / previous revset suggestion (functions, aliases, bookmarks, tags, recent revsets); Shift-Tab and arrows also work"],
      ["PgDn/PgUp", "Scroll the overlay preview"],
      [either(menu, "back", "Esc"), "Go back one level in a menu, or cancel at the top"],
      ["Esc", "Cancel a prompt; press twice to discard description edits; cancels a half-typed key sequence anywhere"],
    ] },
  ];
}

/** How a local bookmark stands against one remote bookmark of the same name, for the bookmark browser. */
function syncState(local: Bookmark, remote: Bookmark) {
  if (!remote.tracked) return `untracked on ${remote.remote}`;
  // jj counts against one of a conflicted bookmark's targets, so its counts would mislead.
  if (local.conflict) return `conflicted with ${remote.remote}`;
  if (sameTarget(local, remote)) return `in sync with ${remote.remote}`;
  const { ahead = 0, behind = 0 } = remote;
  return ahead && behind ? `diverged from ${remote.remote} (ahead ${ahead}, behind ${behind})`
    : ahead ? `ahead of ${remote.remote} by ${ahead}` : behind ? `behind ${remote.remote} by ${behind}` : `differs from ${remote.remote}`;
}

/** A group header in a picker: drawn as a heading, skipped by movement, and never chosen. */
function groupHeader(name: string): Choice {
  return { name, description: "", header: true, choose: () => {} };
}
function fieldColors(colors: Theme) {
  return { textColor: colors.text, focusedTextColor: colors.text, backgroundColor: colors.panel, focusedBackgroundColor: colors.panel };
}
function bookmarkFieldColors(colors: Theme) {
  return { textColor: colors.bookmark, focusedTextColor: colors.bookmark, backgroundColor: colors.graphSelected, focusedBackgroundColor: colors.graphSelected, placeholderColor: colors.muted };
}
/** A path inside the home directory, written from `~`. */
export function homePath(path: string, home = homedir()) {
  return home && (path === home || path.startsWith(`${home}/`)) ? `~${path.slice(home.length)}` : path;
}
function chooserColors(colors: Theme) {
  return { ...fieldColors(colors), descriptionColor: colors.muted, selectedBackgroundColor: colors.selected, selectedTextColor: colors.selectedText, selectedDescriptionColor: colors.selectedText };
}
export function createApp(renderer: CliRenderer, repository: Repository, theme: Theme = themes.terminal, saveTheme: (name: ThemeName) => Promise<void> = async () => {}, keys: Keybindings | Keymap = defaultBindings, options: { refreshIntervalMs?: number; snapshotIntervalMs?: number; preset?: string; revsetHistory?: RevsetHistoryStore; reviewPauseMs?: number } = {}) {
  const tables = ("scopes" in keys ? keys : keymap(keys)).scopes;
  const bindings = tables.revisions;
  const actionKeys = (action: Action) => keyLabel(bindings, action);
  const presetLabel = options.preset ?? (keys === defaultBindings ? "jjui" : "custom");
  // Keys typed toward a multi-key binding, and the action the current key press resolved to in its scope.
  const sequence = new KeySequence();
  let keyAction: Action | undefined;
  setTheme(renderer, theme);
  paintSelection();
  let colors = theme;
  const applyTerminalColors = (detected: TerminalColors) => { setTerminalColors(renderer, detected); applyTheme(colors); };
  const app = new BoxRenderable(renderer, { id: "app", width: "100%", height: "100%", flexDirection: "column", backgroundColor: colors.bg });
  const header = new EllipsisText(renderer, { id: "header", height: 1, flexShrink: 0, fg: colors.accent, content: terminalText(`jj-evolved  ·  ${homePath(repository.root)}`) });
  // The revset, the status message and the search share one row: the revset on the left, cut with "…" when the message
  // or the search needs the room, so neither ever pushes the panes down.
  const statusRow = new BoxRenderable(renderer, { id: "status-row", height: 1, flexShrink: 0, flexDirection: "row" });
  const filter = new EllipsisText(renderer, { id: "revset", height: 1, flexGrow: 1, flexShrink: 1, minWidth: 0, fg: colors.muted, content: "revset:" });
  const body = new BoxRenderable(renderer, { id: "body", flexDirection: "row", flexGrow: 1, minHeight: 1 });
  // The revisions pane takes 42% of the terminal; layout rounds it to whole cells.
  const revisionPaneWidth = "42%";
  // The status message may take the revset row up to the revset's first few columns.
  const statusWidth = () => Math.max(8, renderer.width - 16);
  const listBox = new BoxRenderable(renderer, { id: "revision-pane", width: revisionPaneWidth, minWidth: 26, flexShrink: 0, border: true, customBorderChars: { ...BorderChars.single, topRight: "┬", bottomRight: "┴" }, borderColor: colors.accent, title: " Revisions ", backgroundColor: colors.panel });
  const list = new RevisionLog(renderer);
  list.height = 0;
  list.flexGrow = 1;
  const fileList = new FileList(renderer);
  // The revisions pane draws the shared divider. A focused preview draws its own left edge over it, one column to the
  // left so its content stays put, and so the divider follows focus.
  const previewSides: BorderSides[] = ["top", "right", "bottom"];
  const preview = new ScrollBoxRenderable(renderer, { id: "preview", flexGrow: 1, width: 0, minWidth: 1, border: previewSides, customBorderChars: { ...BorderChars.single, topLeft: "┬", bottomLeft: "┴" }, borderColor: colors.border, focusedBorderColor: colors.border, title: " Change preview ", scrollY: true, scrollX: true, contentOptions: { width: "100%", minHeight: 0 } });
  const detail = new ChangePreview(renderer, "preview-text", "Loading repository…");
  const input = new InputRenderable(renderer, { id: "prompt-input", flexGrow: 1, width: 0, minWidth: 1, ...fieldColors(colors), placeholderColor: colors.muted });
  // The overlay's text field: its input behind a "›" glyph, so it reads as a place to type.
  const promptField = new BoxRenderable(renderer, { id: "prompt-field", visible: false, marginTop: 1, height: 1, flexShrink: 0, flexDirection: "row" });
  const promptGlyph = new TextRenderable(renderer, { id: "prompt-glyph", content: "› ", fg: colors.accent, flexShrink: 0 });
  promptField.add(promptGlyph);
  promptField.add(input);
  const descriptionInput = new TextareaRenderable(renderer, { id: "description-input", visible: false, height: 0, flexGrow: 1, minHeight: 1, wrapMode: "word", ...fieldColors(colors) });
  const searchInput = new InputRenderable(renderer, { id: "search-input", visible: false, flexGrow: 1, minWidth: 1, placeholder: "Search active revset", ...fieldColors(colors), placeholderColor: colors.muted });
  const searchPrefix = new TextRenderable(renderer, { id: "search-prefix", visible: false, flexShrink: 0, marginLeft: 2, fg: colors.accent, content: "/" });
  const searchStatus = new EllipsisText(renderer, { id: "search-status", visible: false, height: 1, flexShrink: 0, marginLeft: 2, fg: colors.accent });
  // The changed-files filter is typed in the same place as a search, and once kept shows there as "/text  3 of 10 files".
  const fileFilterPrefix = new TextRenderable(renderer, { id: "file-filter-prefix", visible: false, flexShrink: 0, marginLeft: 2, fg: colors.accent, content: "/" });
  const fileFilterInput = new InputRenderable(renderer, { id: "file-filter-input", visible: false, flexGrow: 1, minWidth: 1, placeholder: "Filter changed files", ...fieldColors(colors), placeholderColor: colors.muted });
  const fileFilterStatus = new EllipsisText(renderer, { id: "file-filter-status", visible: false, height: 1, flexShrink: 0, marginLeft: 2, fg: colors.accent });
  const navigationStatus = new TextRenderable(renderer, { id: "navigation-status", visible: false, height: 1, fg: colors.accent, content: "temporary view (up to 40) · + outside filter" });
  // The one status slot: progress, results, errors and a kept search's position all report here, at the right end of the
  // revset row. While a search is typed, its field takes the message's place.
  const message = new EllipsisText(renderer, { id: "message", height: 1, flexShrink: 0, marginLeft: 2, maxWidth: statusWidth(), fg: colors.muted, content: "Loading history…" });
  for (const child of [filter, message, searchPrefix, searchInput, searchStatus, fileFilterPrefix, fileFilterInput, fileFilterStatus]) statusRow.add(child);
  const inlineHint = new TextRenderable(renderer, { id: "inline-action", height: 2, flexShrink: 0, visible: false, fg: colors.accent });
  const shortcuts = new TextRenderable(renderer, { id: "shortcuts", height: 2, wrapMode: "none", fg: colors.accent });
  const chooser = new GroupedSelect(renderer, { id: "action-choices", visible: false, width: "100%", height: "45%", minHeight: 2, options: [], ...chooserColors(colors), showDescription: true, itemSpacing: 0, wrapSelection: false });
  chooser.isHeader = index => prompt.kind === "picker" && Boolean(prompt.choices[index]?.header);
  const overlay = new ActionOverlay(renderer, "action-overlay");
  overlay.visible = false;
  overlay.onKeys = paintShortcuts;
  repository.onNetworkChange = () => { if (!stopped) paintShortcuts(); };
  const overlayPreview = new ScrollBoxRenderable(renderer, { id: "overlay-preview", flexGrow: 1, flexBasis: 0, minHeight: 1, contentOptions: { width: "100%", minHeight: 0 }, border: true, borderColor: colors.border, title: " Preview " });
  const overlayText = new ChangePreview(renderer, "overlay-preview-text");
  const comparison = new TreeComparisonView(renderer, "confirmation-trees");
  const helpBox = new BoxRenderable(renderer, { id: "help", visible: false, width: "100%", paddingRight: 1, flexDirection: "column", flexShrink: 0 });
  overlayPreview.add(comparison);
  overlayPreview.add(overlayText);
  overlayPreview.add(helpBox);
  paintScrollbars();
  overlay.fields.add(promptField);
  overlay.body.add(descriptionInput);
  const suggestions = new EllipsisText(renderer, { id: "revset-suggestions", visible: false, height: 5, fg: colors.text });
  const bookmarkInput = new InputRenderable(renderer, { id: "bookmark-input", flexGrow: 1, minWidth: 16, marginLeft: 1, placeholder: "bookmark name", ...bookmarkFieldColors(colors) });
  const bookmarkSuggestions = new EllipsisText(renderer, { id: "bookmark-suggestions", width: "100%", selectable: false });
  overlay.body.add(suggestions);
  overlay.body.add(chooser);
  overlay.body.add(overlayPreview);
  listBox.add(list);
  preview.add(detail);
  body.add(listBox);
  body.add(preview);
  for (const child of [header, statusRow, navigationStatus, inlineHint, body, shortcuts, overlay]) app.add(child);
  // Dim everything behind an open overlay except the footer, which shows the overlay's keys.
  overlay.onVisibility = visible => {
    for (const child of [header, statusRow, navigationStatus, inlineHint, body]) child.opacity = visible ? 0.35 : 1;
  };
  renderer.root.add(app);

  let revisions: Revision[] = [];
  let historyLimit = 200;
  let refreshRequest = 0;
  let defaultRevset = "all()";
  let revset = defaultRevset;
  let currentSnapshot: Snapshot = { root: repository.root, revisions: [], graph: [] };
  let currentBookmarks: Bookmark[] = [];
  let outsideFilter: ReadonlySet<string> = new Set();
  let returnPoint: NavigationView | null = null;
  // Each file history opened from the changed-files browser, latest last: the revset it replaced and the browser as it
  // was, which the return key puts back. Any other change of revset forgets them.
  let revsetReturns: { revset: string; back: FilesReturn }[] = [];
  let search: Search = { query: "", matches: [] };
  let searchCandidates: Revision[] = [];
  let searchBookmarks: Bookmark[] = [];
  let searchRequest = 0;
  let searchTimer: ReturnType<typeof setTimeout> | undefined;
  let pickerSearch: RevisionSearch | ListSearch<Choice> | null = null;
  let prompt: Prompt = { kind: "browse" };
  let helpReturn: Extract<Prompt, { kind: "files" }> | null = null;
  // Set while an action started from the changed-files browser is open: cancelling it returns there instead of the graph.
  let filesReturn: FilesReturn | null = null;
  let footer: { signature: string; colors: Theme } | null = null;
  let levels: (() => void)[] = [];
  let completionItems: Completion[] = [];
  let completionOriginal = "";
  let completionIndex = -1;
  // The value the revset prompt opened with: until it changes, the suggestions are the recent revsets.
  let revsetOpened = "";
  // The revset prompt opens on the active revset, shown muted until it is edited: typing first replaces it, while
  // moving the cursor or deleting keeps it to edit.
  let revsetPrefilled = false;
  function editRevset() {
    revsetPrefilled = false;
    input.focusedTextColor = input.textColor = colors.text;
  }
  let revsetHistory: string[] = [];
  let revsetSymbols: { tags: string[]; aliases: RevsetAlias[] } = { tags: [], aliases: [] };
  const historyStore = options.revsetHistory ?? memoryRevsetHistory();
  let historySaved = Promise.resolve();
  let completing = false;
  // The input applied by the last Tab: the input reports that change again after a render, which must keep the cycle.
  let completed: { value: string; cursor: number } | null = null;
  let busy = false;
  let running: Promise<void> | null = null;
  let stopped = false;
  let activity = 0;
  let refreshTimer: ReturnType<typeof setInterval> | undefined;
  let checkingUpdates = false;
  let observedOperation: string | null = null;
  // When the working copy was last snapshotted, so idle polls know when one is due.
  let lastSnapshot = 0;
  // Set by input after a quiet spell: the user may be back from editing files elsewhere, so the next check snapshots.
  let snapshotRequested = false;
  let lastInput = Date.now();
  const refreshInterval = options.refreshIntervalMs ?? 2000;
  let refreshError = "";
  // Enter applies a review only as a press of its own: not while it is held down from the step before, which most
  // terminals send as further presses, and not before the review could be seen.
  const reviewPause = options.reviewPauseMs ?? 0;
  let reviewShown = -Infinity;
  let lastEnter = -Infinity;
  let heldEnter = false;
  let heldBack = false;
  let replacing = false;
  let focusRefreshPending = false;
  let lastSelection = -Infinity;
  let previewTitle = "Change preview";
  let lastError = "";
  overlay.onError = text => { lastError = text; };
  let shown = "";
  // The last report from a remote, which keeps its room in the message slot.
  let remoteReport = "";
  let shownError = false;
  const review = new MutationReview(repository, refreshAfterMutation);
  const previews = new PreviewSession(({ target, text, title, keepScroll }) => {
    if (target === "overlay") {
      comparison.setTrees(null);
      helpBox.visible = false;
      overlayText.visible = true;
      overlayPreview.title = ` ${title} `;
      overlayText.content = text;
      overlayPreview.scrollTo(0);
    } else {
      setPreviewTitle(title);
      detail.content = text;
      if (!keepScroll) preview.scrollTo(0);
    }
  });
  function isBusy() { return busy || review.applying; }
  // Help is a read-only overlay and expanded files stay in the graph, so refreshes continue underneath both.
  // Help opened from the files view pauses refreshes, so the expanded files are still there when it closes.
  const idle = () => prompt.kind === "browse" || (prompt.kind === "help" && !helpReturn) || prompt.kind === "files";
  const statusShown = () => ["Working-copy status", "Status error"].includes(previewTitle);
  let focus: "list" | "preview" = "list";

  function selected() { return revisions[list.getSelectedIndex()]; }
  // An error, or what a fetch or push reported, takes the room it needs and the revset gives way, as before. Other
  // messages, such as what a local action did, fit beside the revset and are cut with … instead.
  function fitMessage() {
    const used = textWidth(filter.plainText, renderer.widthMethod) + [searchStatus, fileFilterStatus].reduce((total, status) => total + (status.visible ? 2 + textWidth(status.plainText, renderer.widthMethod) : 0), 0);
    const wide = shownError || (remoteReport !== "" && shown === remoteReport);
    message.maxWidth = wide ? statusWidth() : Math.max(8, Math.min(statusWidth(), renderer.width - used - 2));
  }
  function setMessage(text: string, error = false) {
    shown = text;
    shownError = error;
    fitMessage();
    message.fg = error ? colors.conflict : colors.muted;
    message.content = terminalText(text);
  }
  function errorSummary(text: string) {
    const suffix = `  ${actionKeys("lastError")} full error`;
    const line = text.split("\n")[0] ?? "";
    const room = Math.max(8, statusWidth() - suffix.length);
    return `${fitText(terminalText(line), room, renderer.widthMethod)}${suffix}`;
  }
  function report(text: string, error = false) {
    if (stopped) return;
    if (error) lastError = text;
    if (overlay.visible) {
      setMessage("");
      overlay.report(error && prompt.kind === "revset" ? revsetErrorFeedback(text, input.value, renderer.widthMethod, textWidth(promptGlyph.plainText, renderer.widthMethod), overlay.innerWidth) : text, error);
      // The overlay keeps what it shows as the last error; the full-error key shows jj's whole message.
      if (error) lastError = text;
      return;
    }
    setMessage(error ? errorSummary(text) : text, error);
  }
  function setPreviewTitle(title: string) {
    previewTitle = title;
    preview.title = ` ${title}${focus === "preview" ? " (focused)" : ""} `;
  }
  function paintPanes() {
    listBox.borderColor = prompt.kind === "inline" || prompt.kind === "bookmark" ? colors.mode : focus === "list" ? colors.accent : colors.border;
    // The app's focus decides the colour, not OpenTUI's: a click focuses the preview without moving keyboard focus.
    preview.borderColor = preview.focusedBorderColor = focus === "preview" ? colors.accent : colors.border;
    preview.border = focus === "preview" ? true : previewSides;
    preview.marginLeft = focus === "preview" ? -1 : 0;
    setPreviewTitle(previewTitle);
    paintShortcuts();
  }
  // Runs after every key and prompt change, so it only re-renders when the shown keys or the width change.
  function paintShortcuts() {
    // Actions a user has unbound drop out of the footer rather than reading "unbound".
    const bound = (items: Shortcut[] = []) => items.filter(([keys]) => !keys.includes("unbound"));
    const lines = shortcutLines().map(({ left, right }) => ({ left: bound(left), right: bound(right) }));
    const signature = JSON.stringify([lines, renderer.width, renderer.widthMethod]);
    if (footer?.signature === signature && footer.colors === colors) return;
    footer = { signature, colors };
    shortcuts.height = lines.length;
    shortcuts.content = shortcutBar(lines, renderer.width, colors, renderer.widthMethod);
  }
  // A pair with one unbound half still shows the half that works; a fully unbound pair reads "unbound" and is dropped.
  function bothKeys(first: string, second: string) {
    return first === "unbound" ? second : second === "unbound" ? first : keyPair(first, second);
  }
  // Each mode lists the keys that work in it, most important first; the right group stays pinned at any width.
  function shortcutLines(): ShortcutLine[] {
    // While a fetch or push runs, Escape cancels it and the mode's other keys wait, so that is the only key shown.
    // The footer keeps its height so the layout does not shift.
    if (repository.networkActive) return modeShortcutLines().map((_, index, lines) => index === lines.length - 1 ? { left: [], right: [["Esc", "cancel"]] } : { left: [] });
    // Halfway through a key sequence, the footer lists the keys that can finish it.
    const scope = keyScope(), typed = sequence.pendingIn(prompt);
    if (scope && typed.length) {
      const next = sequence.continuations(tables[scope], scopeActions[scope]).map(([key, action]): Shortcut => [bindingLabel(key), action]);
      return modeShortcutLines().map((_, index) => index ? { left: [] } : { left: [[`${bindingLabel(typed.join(" "))} …`, "then"], ...next], right: [["Esc", "cancel"]] });
    }
    return modeShortcutLines();
  }
  function modeShortcutLines(): ShortcutLine[] {
    const table = tables[keyScope() ?? "revisions"];
    const key = (action: Action) => keyLabel(table, action, true);
    const pair = (first: Action, second: Action) => bothKeys(key(first), key(second));
    const move = pair("down", "up"), page = pair("pageDown", "pageUp");
    const togglePreview: Shortcut = [key("togglePreview"), preview.visible ? "hide preview" : "show preview"];
    const quit: Shortcut[] = [[key("help"), "help"], [key("quit"), "quit"]];
    switch (prompt.kind) {
      case "browse": break;
      case "files": {
        if (prompt.typing !== null) return [{ left: [["Enter", "keep filter"]], right: [["Esc", "cancel"]] }, { left: [] }];
        const marked = fileList.markedPaths.length;
        return [
          { left: focus === "preview"
            ? [[move, "scroll"], [page, "page"], [pair("previewHalfDown", "previewHalfUp"), "half page"], [key("focus"), "focus files"], togglePreview]
            : [[move, "file"], [key("filterFiles"), "filter"], [key("fileHistory"), "history"], [preview.visible ? bothKeys("Enter", key("focus")) : "Enter", "focus diff"], [page, "scroll diff"], togglePreview] },
          // The actions key says what file actions act on: the selected files, or the highlighted one.
          { left: [[joinKeys(["Esc", ...[key("back"), key("files")].filter(label => label !== "unbound")]), fileList.filter ? "clear filter" : "collapse"],
            [key("selectFile"), "select"], ...(marked ? [[key("clearSelection"), "clear"] as Shortcut] : []),
            [key("fileActions"), `actions · ${fileList.targets()?.label ?? "no file"}`]], right: quit },
        ];
      }
      case "inline": return [{
        // Short labels, so Enter and the target still fit at 80 columns.
        left: [[move, "destination"], ...(prompt.action.kind === "rebase" ? [[key("rebaseScope"), "descendants"], [key("rebaseTarget"), `target: ${prompt.action.target}`]] as Shortcut[] : []),
          ["Enter", prompt.action.kind === "rebase" && prompt.action.target === "between" && prompt.action.picking === "after" ? "next" : "preview"],
          [key("search"), "search"], [key("loadMore"), "load more"], [page, "scroll preview"], togglePreview],
        right: [["Esc", prompt.action.kind === "rebase" && prompt.action.picking === "before" ? "back" : "cancel"]],
      }];
      case "search": return [{ left: [["Enter", "keep"]], right: [["Esc", "cancel"]] }];
      case "bookmark": return [{ left: [["Enter", "set"], [bothKeys(key("nextCompletion"), "Shift-Tab"), "complete"]], right: [["Esc", "cancel"]] }];
      case "help": return [{ left: [[move, "scroll"], ["PgDn/PgUp", "page"]], right: [[bothKeys("Esc", key("help")), "close"]] }];
      case "form": return [prompt.form.keys];
      default: return [pickerSearch?.active ? { left: [["^N/^P", "choose"], ["Enter", "select"]], right: [["Esc", "clear"]] } : overlay.keys];
    }
    if (focus === "preview") return [
      { left: [[move, "scroll"], [page, "page"], [pair("previewHalfDown", "previewHalfUp"), "half page"]] },
      { left: [[key("focus"), "back to revisions"], togglePreview], right: [[key("actions"), "actions"], ...quit] },
    ];
    const searching = search.query.length > 0;
    return [
      { left: [[move, "move"], ...(returnPoint || revsetReturns.length ? [[key("return"), "return"] as Shortcut] : []), [key("filter"), "revset"], [key("search"), "search"],
        preview.visible ? [key("focus"), "focus preview"] : togglePreview,
        ...(searching ? [[pair("nextMatch", "previousMatch"), "match"], [key("clearSearch"), "clear search"]] as Shortcut[] : []), [pair("parent", "child"), "parent/child"], [key("workingCopy"), "working copy"]] },
      { left: [[key("describe"), "describe"], [key("diff"), "diff"], [key("new"), "new"], [key("edit"), "edit"], [key("rebase"), "rebase"], [key("squash"), "squash"]],
        right: [[key("actions"), "actions"], ...quit] },
    ];
  }
  function setFocus(next: typeof focus) {
    if (!preview.visible) next = "list";
    focus = next;
    paintPanes();
    if (next === "list") { if (prompt.kind === "files") fileList.focus(); else list.focus(); } else preview.focus();
  }
  function setPreviewVisible(visible: boolean) {
    preview.visible = visible;
    listBox.width = visible ? revisionPaneWidth : "100%";
    listBox.customBorderChars = visible
      ? { ...BorderChars.single, topRight: "┬", bottomRight: "┴" }
      : BorderChars.single;
    if (!visible) { preview.blur(); setFocus("list"); }
    updateFilesTitle();
  }
  function showOverlay(text: string, title: string) {
    previews.show({ target: "overlay", text, title });
  }
  // Says why a command has nothing to offer, such as Git with no remotes. It opens as an overlay level of its own, so it
  // shows whether or not a picker was open, and Escape returns to that picker or closes.
  function notice(title: string, text: string) {
    pick(title, []);
    chooser.visible = false;
    overlay.context.visible = false;
    // The box fits the wrapped message: its lines, the border and the margin below them.
    overlay.place(wrappedLines(text, overlay.innerWidth, renderer.widthMethod) + 3);
    // The message is the whole overlay, so it goes without a box of its own.
    overlayPreview.visible = true;
    overlayPreview.border = false;
    showOverlay(text, "");
    overlay.keys = { left: [["Enter", "dismiss"]], right: [exit("close")] };
  }
  /**
   * Opens the overlay, or moves it to a new level. `source` shows the selected revision above the content, for
   * overlays that act on it; repository-wide ones (revsets, bookmarks, operations) leave it out, and so do the levels
   * opened from them. Without `source`, a level keeps what the level below it showed.
   */
  function activateOverlay(title: string, cancelPreview = true, source = overlay.visible ? overlay.context.visible : true) {
    if (cancelPreview) previews.cancel();
    if (!overlay.visible) {
      const revision = selected();
      overlay.context.content = revision ? highlightJjText(`Source ${shortChangeId(revision)} / ${revision.commitId.slice(0, 12)}\n${revision.description.split("\n")[0] || "(no description)"}`, revisionPrefixes([revision]), colors) : "Repository actions";
    }
    overlay.title = ` ${title} `;
    overlay.context.visible = source;
    overlayPreview.border = true;
    overlayPreview.marginTop = 0;
    overlay.place("84%");
    overlay.body.marginBottom = 1;
    overlayPreview.visible = true;
    chooser.flexGrow = 0;
    overlay.visible = true;
    setMessage("");
    list.mouseSelectionEnabled = false;
    overlay.report("");
    overlay.keys = { left: [["Enter", "select"], previewScroll], right: [["Esc", "cancel"]] };
    list.blur();
    preview.blur();
  }
  function show(text: string, title: string) {
    previews.show({ target: "main", text, title });
  }
  async function loadPreview(debounce?: number) {
    const revision = selected();
    if (!revision) { show(`No revisions match this revset. Press ${actionKeys("filter")} to change it.`, "No revisions"); return; }
    const metadata = terminalText(`${revision.description.trimEnd() || "(no description)"}\n\nChange    ${revision.changeId}\nCommit    ${revision.commitId.slice(0, 12)}\nAuthor    ${revision.author}\nBookmarks ${revision.bookmarks || "none"}\nParents   ${revision.parents.map(id => id.slice(0, 12)).join(", ") || "none"}\n${revision.workingCopy ? "Working copy  " : ""}${revision.conflict ? `! conflict\n${actionKeys("actions")} → Resolve conflicts opens your configured merge tool.` : ""}`.trimEnd() + "\n\n");
    await previews.load({ target: "main", title: "Change preview", loading: "Loading diff…",
      prefix: metadata, read: signal => repository.diff(revision, [], { signal }), empty: "Empty change. No file differences.",
      cached: repository.cachedDiff(revision), delay: debounce, key: `change ${revision.changeId}` });
  }
  function errorText(error: unknown) { return terminalText(error instanceof Error ? error.message : String(error)); }
  async function refresh(nextRevset = revset, workingCopy = false, preserveView = false) {
    ++activity;
    focusRefreshPending = false;
    const request = ++refreshRequest;
    const limit = nextRevset === revset ? historyLimit : 200;
    list.cancelDrag();
    // Read the ID before the view so a concurrent change costs one extra reload, never a missed one.
    lastSnapshot = Date.now();
    const operation = await repository.snapshotOperationId();
    snapshotRequested = false;
    const loaded = await loadHistory(repository, { revset: nextRevset, limit, previous: captureView, selectWorkingCopy: workingCopy, query: preserveView ? search.query : "" });
    if (stopped || request !== refreshRequest) return;
    observedOperation = operation;
    const previous = selected();
    if (nextRevset !== revset) revsetReturns = [];
    revset = nextRevset;
    historyLimit = limit;
    showHistory(loaded, preserveView);
    await followPreview(previous, { keepPane: preserveView, force: true });
  }

  function onTerminalFocus() {
    if (stopped) return;
    repository.clearDiffs();
    focusRefreshPending = true;
    if (!idle() && !review.applying) {
      review.cancel();
      const warning = "Preview may be stale. Press p to review again.";
      if (prompt.kind === "form") prompt.form.report(warning, true);
      else report(prompt.kind === "confirm" ? warning : "Focus returned; refresh pending. Input preserved.", true);
    }
    scheduleFocusRefresh();
  }
  function scheduleFocusRefresh() {
    // Wait for synchronous prompt transitions to finish before deciding whether to refresh.
    queueMicrotask(() => {
      if (stopped || !focusRefreshPending || isBusy() || !idle()) return;
      if (returnPoint) {
        report(`Focus refresh pending: ${actionKeys("return")} returns to the active revset and refreshes.`);
        return;
      }
      void run(null, () => refresh(revset, false, true));
    });
  }
  function updateFilter() {
    filter.content = terminalText(`revset: ${revset}  ·  ${revisions.length} revisions${returnPoint ? " · context view" : currentSnapshot.hasMore ? ` · ${actionKeys("loadMore")} load 200 more` : ""}`);
    fitMessage();
  }
  async function loadMoreHistory() {
    if (returnPoint) { report(`Press ${actionKeys("return")} to return to history before loading more.`); return; }
    if (!currentSnapshot.hasMore) { report("All revisions in this revset are loaded."); return; }
    const before = currentSnapshot;
    const request = ++refreshRequest;
    const limit = historyLimit + 200;
    const { view } = await loadHistory(repository, { revset, limit, previous: captureView, bookmarks: currentBookmarks });
    if (stopped || request !== refreshRequest || currentSnapshot !== before || returnPoint) return;
    historyLimit = limit;
    displayView(view);
    updateInlineHint();
  }
  /**
   * Reloads when the repository changed since the last view. A snapshot scans the working copy and, when colocated, imports
   * every Git ref, which on a large repository costs hundreds of milliseconds even when nothing changed. With
   * `snapshot: false` it first reads the operation ID without one, which only catches other jj commands, and snapshots
   * only when that ID moved. The timer snapshots every `snapshotIntervalMs`, and focus, reloads and the app's own
   * actions snapshot too, so a file edit seen by none of them waits at most that long. Not every terminal reports focus,
   * so input after a quiet spell also asks for a snapshot (`noteInput`).
   */
  async function checkForUpdates({ snapshot = true }: { snapshot?: boolean } = {}) {
    if (stopped || checkingUpdates || isBusy() || !idle() || list.dragActive) return;
    checkingUpdates = true;
    const generation = activity;
    const valid = () => !stopped && activity === generation && !isBusy() && idle() && !list.dragActive;
    const unchanged = () => { if (refreshError) { report("Ready."); refreshError = ""; } };
    try {
      if (!snapshot) {
        const latest = await repository.operationId();
        if (!valid()) return;
        if (latest === observedOperation) return unchanged();
      }
      lastSnapshot = Date.now();
      let operation = await repository.snapshotOperationId();
      snapshotRequested = false;
      if (!valid()) return;
      if (operation === observedOperation) return unchanged();
      // status snapshots too, so it must precede the ID that the re-check compares against.
      const status = statusShown() ? await repository.status() : undefined;
      if (status !== undefined) operation = await repository.operationId();
      if (!valid()) return;
      const previous = selected();
      const loaded = await loadHistory(repository, {
        revset, limit: historyLimit, previous: captureView, keepPosition: true, query: search.query,
        context: returnPoint && previous ? { returnPoint, revision: previous } : null,
      });
      // A command or user interaction during the read invalidates this result.
      if (await repository.operationId() !== operation || !valid()) return;
      observedOperation = operation;
      if (refreshError) report("Ready.");
      refreshError = "";
      showHistory(loaded, true);
      await followPreview(previous, { keepPane: true, force: false, status });
    } catch (error) {
      const text = errorText(error);
      if (valid() && text !== refreshError) {
        refreshError = text;
        report(`Auto-refresh failed; will retry. ${text}`, true);
      }
    } finally { checkingUpdates = false; }
  }
  /**
   * A key or mouse event after at least one poll interval without input stands in for focus returning. The check it
   * starts may be cancelled by the next key; the request stays set, so the next timer tick snapshots instead.
   */
  function noteInput() {
    const now = Date.now();
    const quiet = now - lastInput >= refreshInterval;
    lastInput = now;
    if (!quiet || refreshInterval <= 0 || stopped) return;
    snapshotRequested = true;
    setTimeout(() => { void checkForUpdates(); }, 0);
  }
  // The one place a reload replaces the view, the search and the return point.
  function showHistory(loaded: LoadedHistory, keepScroll: boolean) {
    ++searchRequest;
    clearTimeout(searchTimer);
    if (loaded.search) search = { ...loaded.search, matches: inGraphOrder(loaded.search.matches, (loaded.returnPoint ?? loaded.view).snapshot.revisions) };
    returnPoint = loaded.returnPoint;
    displayView(loaded.view, keepScroll);
  }
  // After a reload, brings the preview up to date. keepPane keeps a status or error pane. Reloading what the preview
  // already shows keeps its scroll position (see PreviewSession), so the new text is painted where the old text was.
  async function followPreview(previous: Revision | undefined, { keepPane, force, status }: { keepPane: boolean; force: boolean; status?: string }) {
    if (keepPane && statusShown()) {
      if (status === undefined) await previews.load({ target: "main", title: "Working-copy status", loading: "Loading status…", read: () => repository.status(), errorTitle: "Status error", key: "status" });
      else previews.show({ target: "main", text: status, title: "Working-copy status", keepScroll: true }, "status");
    } else if (prompt.kind === "files") await followFiles();
    else if (keepPane && previewTitle === "Last error") return;
    else if (force || JSON.stringify(previous) !== JSON.stringify(selected())) await loadPreview();
  }
  function captureView(): NavigationView {
    return { snapshot: currentSnapshot, bookmarks: currentBookmarks, index: list.getSelectedIndex(), top: list.scrollTop, outside: outsideFilter };
  }
  function displayView(view: NavigationView, keepScroll = true) {
    currentSnapshot = view.snapshot;
    currentBookmarks = view.bookmarks;
    outsideFilter = view.outside;
    revisions = currentSnapshot.revisions;
    detail.prefixes = overlayText.prefixes = revisionPrefixes(revisions);
    replacing = true;
    list.setSnapshot(currentSnapshot, currentBookmarks);
    list.setSelectedIndex(view.index);
    if (keepScroll) list.scrollTop = view.top;
    replacing = false;
    updateFilter();
    updateSearchStatus();
  }
  function updateSearchStatus() {
    navigationStatus.visible = returnPoint !== null;
    const typing = prompt.kind === "search";
    searchStatus.visible = search.query.length > 0 || typing;
    const typingFilter = prompt.kind === "files" && prompt.typing !== null;
    message.visible = !typing && !typingFilter;
    // While a search or a files filter is typed, its field starts right after the revset and takes the rest of the row.
    filter.flexGrow = typing || typingFilter ? 0 : 1;
    searchPrefix.visible = typing;
    const index = search.matches.findIndex(item => item.commitId === selected()?.commitId);
    const count = search.matches.length;
    const position = count ? (index < 0 ? `${count} ${count === 1 ? "match" : "matches"}` : `${index + 1} of ${count}`) : search.query ? "No matches" : "Type to search";
    // While typing, the query is in the input beside it.
    searchStatus.content = terminalText(typing ? position : `/${search.query}  ${position}`);
    fitMessage();
    list.markNavigation(new Set(search.matches.map(item => item.commitId)), outsideFilter);
    paintShortcuts();
  }
  async function navigate(target: Revision, request?: number) {
    let index = revisions.findIndex(item => item.commitId === target.commitId);
    if (index < 0) {
      const context = await contextView(repository, target, revset, repository.bookmarks());
      if (stopped || (request !== undefined && request !== searchRequest)) return;
      index = context.snapshot.revisions.findIndex(item => item.commitId === target.commitId);
      if (index < 0) throw new Error("Target no longer exists. Refresh history.");
      returnPoint ??= captureView();
      displayView({ ...context, index, top: 0 });
    }
    replacing = true;
    list.setSelectedIndex(index);
    replacing = false;
    updateSearchStatus();
    await loadPreview();
  }
  // Matches come in jj's --no-graph order, which can differ from the graph's rows. Stepping and the "n of N" count
  // follow the graph's rows instead; matches beyond the loaded graph keep jj's order after them. The order is fixed
  // when the matches are found, against the revset's graph rather than a context view opened to reveal one of them,
  // so stepping into and out of context views does not reorder them.
  function inGraphOrder(matches: Revision[], graph: Revision[]) {
    const rows = new Map(graph.map((item, index) => [item.commitId, index]));
    return matches.map((item, order) => ({ item, order, row: rows.get(item.commitId) ?? Infinity }))
      .sort((a, b) => a.row - b.row || a.order - b.order).map(entry => entry.item);
  }
  async function updateSearch() {
    const request = ++searchRequest;
    const query = searchInput.value;
    search = { query, matches: query ? inGraphOrder(matchingRevisions(searchCandidates, searchBookmarks, query), (returnPoint?.snapshot ?? currentSnapshot).revisions) : [] };
    updateSearchStatus();
    const first = search.matches[0];
    if (first) await navigate(first, request);
  }
  function queueSearch() {
    if (prompt.kind !== "search") return;
    ++searchRequest;
    clearTimeout(searchTimer);
    searchStatus.content = "Searching…";
    searchTimer = setTimeout(() => {
      void updateSearch().catch(error => report(errorText(error), true));
    }, 100);
  }
  function beginSearch() {
    void run("Loading search scope…", async () => {
      const { candidates, bookmarks } = await searchScope(repository, revset);
      if (stopped) return;
      searchCandidates = candidates;
      searchBookmarks = bookmarks;
      prompt = { kind: "search", view: captureView(), previous: search, returnPoint };
      searchInput.value = search.query;
      searchInput.visible = true;
      list.mouseSelectionEnabled = false;
      list.blur(); preview.blur(); searchInput.focus();
      updateSearchStatus();
    }, true);
  }
  async function finishSearch(cancel: boolean) {
    const state = prompt;
    if (state.kind !== "search") return;
    clearTimeout(searchTimer);
    ++searchRequest;
    if (cancel) {
      search = state.previous;
      returnPoint = state.returnPoint;
      displayView(state.view);
    } else {
      await updateSearch();
      if (stopped || prompt !== state) return;
    }
    searchInput.blur(); searchInput.visible = false;
    closePrompt();
    updateSearchStatus();
    await loadPreview();
  }
  function nextMatch(direction: number) {
    void run("Finding match…", async () => {
      const index = search.matches.findIndex(item => item.commitId === selected()?.commitId);
      const next = index < 0 ? (direction > 0 ? 0 : search.matches.length - 1) : (index + direction + search.matches.length) % search.matches.length;
      const target = search.matches[next];
      if (target) await navigate(target);
    }, true);
  }
  function jump(direction: "parent" | "child" | "working copy") {
    const source = selected();
    if (!source && direction !== "working copy") { report(`No ${direction}.`); return; }
    void run("Finding revision…", async () => {
      const expression = direction === "working copy" ? "@" : `${direction === "parent" ? "parents" : "children"}(${source?.commitId})`;
      const [targets, included] = await Promise.all([repository.navigationRevisions(expression), repository.navigationRevisions(`(${expression}) & (${revset})`)]);
      if (stopped) return;
      const target = targets[0];
      if (!target) { show(`No ${direction}.`, "Navigation"); return; }
      if (targets.length === 1) { await navigate(target); return; }
      const ids = new Set(included.map(item => item.commitId));
      pick(`Choose ${direction}`, targets.map(item => ({
        name: `${shortChangeId(item)} ${item.description.split("\n")[0] || "(no description)"}`,
        description: `${item.commitId.slice(0, 12)} ${ids.has(item.commitId) ? "" : "+ outside filter"}`,
        preview: async signal => `${item.description}\n\n${await repository.diff(item, [], { signal })}`,
        choose: () => { closePrompt(); void run("Navigating…", () => navigate(item), true); },
      })));
    }, true);
  }
  // Quiet actions (navigation, overlay loads, previews) restore the message line instead of announcing completion.
  // Without a label the action is silent: the message line changes only to report an error or clear an old one.
  async function run(label: string | null, action: () => Promise<void>, quiet = false) {
    if (isBusy() || stopped) return;
    busy = true;
    const done = Promise.withResolvers<void>();
    running = done.promise;
    const previous = shown, previousError = shownError;
    if (label !== null) report(label);
    try {
      await action();
      if (label === null) { if (shownError) report("Ready."); }
      else if (!quiet) { if (overlay.visible) overlay.report(""); else report("Ready."); }
      else if (overlay.visible) overlay.report("");
      else if (shown === label) setMessage(previous, previousError);
    }
    catch (error) {
      if (prompt.kind === "confirm" && prompt.edit) prompt.edit();
      report(errorText(error), true);
    }
    finally { busy = false; running = null; done.resolve(); scheduleFocusRefresh(); }
  }
  function completionInput() { return prompt.kind === "bookmark" ? bookmarkInput : input; }
  function updateCompletions() {
    if ((prompt.kind !== "revset" && prompt.kind !== "bookmark") || completing) return;
    const field = completionInput();
    if (completed && field.value === completed.value && field.cursorOffset === completed.cursor) return;
    completed = null;
    completionOriginal = field.value;
    completionIndex = -1;
    if (prompt.kind === "bookmark") { completionItems = bookmarkNameCompletions(field.value, currentBookmarks, prompt.revision.commitId); renderCompletions(); return; }
    const untouched = input.value === revsetOpened;
    const recent = historyCompletions(input.value, revsetHistory, untouched);
    completionItems = untouched && recent.length ? recent
      : [...recent, ...revsetCompletions(input.value, input.cursorOffset, { bookmarks: currentBookmarks, ...revsetSymbols })];
    renderCompletions();
  }
  function renderCompletions() {
    if (prompt.kind === "bookmark") { renderBookmarkSuggestions(prompt.revision); return; }
    suggestions.visible = prompt.kind === "revset";
    if (!completionItems.length) { suggestions.content = "No suggestions"; return; }
    const first = Math.max(0, completionIndex - 3);
    const visible = completionItems.slice(first, first + 4);
    const width = labelWidth(visible);
    const recent = completionItems[0]!.kind === "history" && completionItems.every(item => item.kind === "history");
    suggestions.content = new StyledText([
      ...visible.flatMap((item, index) => [
        fg(colors.text)(`${first + index === completionIndex ? ">" : " "} ${padText(terminalText(item.label), width, renderer.widthMethod)}  `),
        fg(colors.muted)(terminalText(item.detail) + "\n"),
      ]),
      fg(colors.muted)(`${completionItems.length} ${recent ? "recent revset" : "suggestion"}${completionItems.length === 1 ? "" : "s"}`),
    ]);
  }
  // The label column is as wide as the widest label shown, in the columns OpenTUI draws it in, up to 36; a wider label is cut.
  function labelWidth(items: readonly Completion[]) {
    return Math.min(36, Math.max(...items.map(item => textWidth(terminalText(item.label), renderer.widthMethod))));
  }
  // Up to four names under the row, continuing the graph's lanes, with the one Tab chose highlighted.
  function renderBookmarkSuggestions(revision: Revision) {
    const index = revisions.findIndex(item => item.commitId === revision.commitId);
    if (!completionItems.length) { list.collapse(); return; }
    const first = Math.max(0, completionIndex - 3);
    const visible = completionItems.slice(first, first + 4);
    const more = completionItems.length - first - visible.length;
    const width = labelWidth(visible);
    const lane = terminalText(`  ${list.continuationPrefix(index)}`);
    bookmarkSuggestions.height = visible.length + (more > 0 ? 1 : 0);
    bookmarkSuggestions.content = new StyledText([
      ...visible.flatMap((item, offset) => {
        const name = ` ${padText(terminalText(item.label), width, renderer.widthMethod)} `;
        return [
          fg(colors.muted)(lane),
          first + offset === completionIndex ? bg(colors.selected)(fg(colors.selectedText)(name)) : fg(colors.bookmark)(name),
          fg(colors.muted)(` ${terminalText(item.detail)}\n`),
        ];
      }),
      ...(more > 0 ? [fg(colors.muted)(`${lane} +${more} more`)] : []),
    ]);
    if (!bookmarkSuggestions.parent) list.expand(index, bookmarkSuggestions, false);
  }
  function completeRevset(backwards: boolean) {
    if (!completionItems.length) return;
    editRevset();
    completionIndex = (completionIndex + (backwards ? (completionIndex < 0 ? 0 : -1) : 1) + completionItems.length) % completionItems.length;
    const result = applyCompletion(completionOriginal, completionItems[completionIndex]!);
    const field = completionInput();
    completed = { value: result.value, cursor: result.cursor };
    completing = true;
    field.value = result.value;
    field.cursorOffset = result.cursor;
    completing = false;
    renderCompletions();
  }
  // Enter and Escape are fixed in overlays; movement, going back and completion follow the menu and prompt bindings.
  const choose = bothKeys(keyLabel(tables.menu, "down", true), keyLabel(tables.menu, "up", true));
  const promptKey = (action: Action) => keyLabel(tables.prompt, action, true);
  const previewScroll: Shortcut = ["PgDn/PgUp", "scroll preview"];
  function exit(top: string): Shortcut { return ["Esc", levels.length ? "back" : top]; }
  function pushLevel() {
    const current = prompt;
    if (current.kind === "picker") {
      const chosen = current.choices[chooser.getSelectedIndex()], keys = overlay.keys;
      levels.push(() => {
        pick(current.title, current.all, { attach: current.attach, replace: true, source: current.source });
        let index = chosen ? current.all.indexOf(chosen) : -1;
        if (index < 0 && chosen) index = current.all.findIndex(choice => choice.name === chosen.name && choice.description === chosen.description);
        if (index >= 0) chooser.setSelectedIndex(index);
        overlay.keys = keys;
      });
    } else if (current.kind === "text") {
      const value = input.value;
      levels.push(() => openPrompt(current, current.label, value));
    } else if (current.kind === "inline") levels.push(() => resumeInline(current));
  }
  function goBack() {
    const level = levels.pop();
    if (!level) { closeToBase(); return; }
    pickerSearch?.dispose();
    pickerSearch = null;
    review.cancel();
    descriptionInput.blur();
    descriptionInput.visible = false;
    prompt = { kind: "browse" };
    level();
  }
  // Closes the last overlay level: back to the changed-files browser when the action started there, else to the graph.
  function closeToBase() {
    const back = filesReturn;
    closePrompt();
    if (back) reopenFiles(back); else void loadPreview();
  }
  function closePrompt() {
    filesReturn = null;
    pickerSearch?.dispose();
    pickerSearch = null;
    suggestions.visible = false;
    bookmarkInput.blur();
    list.detachInline();
    if (prompt.kind === "form") prompt.form.dispose();
    const keepPreview = prompt.kind === "help";
    prompt = { kind: "browse" };
    levels = [];
    review.cancel();
    if (!keepPreview) previews.cancel();
    overlay.visible = false;
    helpBox.visible = false;
    overlayText.visible = true;
    inlineHint.visible = false;
    list.markSource(null);
    list.mouseSelectionEnabled = true;
    input.blur();
    descriptionInput.blur();
    descriptionInput.visible = false;
    chooser.blur();
    chooser.visible = false;
    fileList.blur();
    fileFilterInput.blur();
    fileFilterPrefix.visible = fileFilterInput.visible = fileFilterStatus.visible = false;
    list.collapse();
    listBox.title = " Revisions ";
    promptField.visible = false;
    setFocus(focus);
    scheduleFocusRefresh();
  }
  function openPrompt(next: Exclude<Prompt, { kind: "browse" }>, label: string, value = "") {
    if (prompt.kind === "bookmark") { bookmarkInput.blur(); list.detachInline(); list.collapse(); }
    pushLevel();
    pickerSearch?.dispose();
    pickerSearch = null;
    editRevset();
    // A revset and an undo are not about the selected revision, and Describe names its change in the title. A restore's
    // source is another revision than the selected one, so its review names both instead of showing it as the source.
    const repositoryWide = next.kind === "revset" || next.kind === "describe" || (next.kind === "confirm" && (next.action.kind === "undo" || next.action.kind === "restore-files"));
    activateOverlay(label, true, repositoryWide ? false : undefined);
    // The field's top margin separates it from the source lines, and a short prompt drops their two rows with them.
    promptField.marginTop = overlay.context.visible ? 1 : 0;
    const contextRows = overlay.context.visible ? 0 : -2;
    chooser.visible = false;
    prompt = next;
    suggestions.visible = false;
    completed = null;
    if (next.kind === "describe" || next.kind === "revset" || next.kind === "text") {
      overlay.place(12 + contextRows);
      overlayPreview.visible = false;
    }
    if (next.kind === "describe" || next.kind === "revset" || next.kind === "text") showOverlay(label, "Action");
    if (next.kind === "text") overlay.keys = { left: [["Enter", "apply"]], right: [exit("cancel")] };
    input.placeholder = "";
    input.value = terminalText(value);
    descriptionInput.visible = next.kind === "describe";
    promptField.visible = next.kind !== "confirm" && next.kind !== "describe";
    if (!promptField.visible) { list.blur(); preview.blur(); } else input.focus();
    if (next.kind === "describe") {
      overlay.place("65%");
      overlay.body.marginBottom = 0;
      descriptionInput.setText(terminalText(value));
      descriptionInput.gotoBufferEnd();
      descriptionInput.focus();
      next.original = descriptionInput.plainText;
      overlay.keys = { left: [[promptKey("saveDescription"), "save"], ["Enter", "newline"]], right: [exit("cancel")] };
    }
    if (next.kind === "revset") {
      overlay.place(15 + contextRows);
      overlay.keys = { left: [["Enter", "apply"], [bothKeys(promptKey("nextCompletion"), "Shift-Tab"), "complete"]], right: [exit("cancel")] };
      revsetOpened = input.value;
      revsetPrefilled = input.value !== "";
      if (revsetPrefilled) input.focusedTextColor = input.textColor = colors.muted;
      updateCompletions();
      // Tags and aliases arrive after the prompt opens; bookmarks come from the last refresh.
      void repository.revsetSymbols().then(symbols => {
        revsetSymbols = symbols;
        if (prompt === next && completionIndex < 0) updateCompletions();
      }).catch(() => {});
    }
    if (next.kind === "confirm") {
      const { option, then, labels } = next.extras;
      overlay.keys = {
        left: [["Enter", labels?.apply ?? (then ? "apply and continue" : "apply")], ...(option ? [[option.key, option.hint] as Shortcut] : []), ["p", "refresh preview"], previewScroll],
        right: [labels ? ["Esc", labels.cancel] : exit("cancel")],
      };
    }
  }
  async function submit() {
    if (isBusy()) return;
    const current = prompt;
    const value = current.kind === "describe" ? descriptionInput.plainText : input.value;
    if (current.kind === "text") { current.accept(value); return; }
    if (current.kind === "bookmark") { submitBookmark(current.revision); return; }
    let note = "";
    if (current.kind === "confirm") {
      await run(networkLabel(current.action) ?? "Applying jj operation…", async () => { note = await applyReviewed(current.extras.then) ?? ""; });
      if (note && !stopped && prompt.kind === "browse") report(note);
      return;
    }
    if (current.kind === "revset") await run("Loading revset…", async () => {
      await refresh(value.trim() || defaultRevset);
      closePrompt();
      revsetHistory = recordRevset(revsetHistory, value);
      // Recording waits for the startup load, so the loaded entries can't replace this one.
      historySaved = historySaved.then(() => historyStore.record(value)).then(entries => { revsetHistory = entries; })
        .catch(error => report(`Couldn't save revset history: ${errorText(error)}`, true));
    });
    else if (current.kind === "describe") await run("Applying jj operation…", async () => {
      if (await review.prepare({ kind: "describe", revision: current.revision, description: value })) note = await applyReviewed() ?? "";
    });
    if (note && !stopped && prompt.kind === "browse") report(note);
  }
  async function refreshAfterMutation(action: Mutation) {
    if (stopped) return;
    const followWorkingCopy = ["new", "edit", "restore", "undo", "split"].includes(action.kind);
    await refresh(followWorkingCopy ? defaultRevset : revset, followWorkingCopy);
    if (stopped) return;
    const target = action.kind === "squash" ? action.destination : "revision" in action ? action.revision : null;
    if (!followWorkingCopy && target) {
      let index = revisions.findIndex(revision => revision.changeId === target.changeId);
      if (index < 0 && action.kind === "absorb") {
        await refresh("all()");
        if (stopped) return;
        index = revisions.findIndex(revision => revision.changeId === target.changeId);
        if (index < 0) index = revisions.findIndex(revision => revision.workingCopy);
      }
      if (index >= 0) { list.setSelectedIndex(index); await loadPreview(); }
    }
  }
  /** Applies the prepared action, then runs its next step, which may return a note for the message line. */
  async function applyReviewed(then?: ReviewStep): Promise<string | void> {
    const outcome = await review.apply();
    if (outcome.kind === "not-ready") {
      // Only the review screen and history form bind p to a fresh preview; elsewhere p toggles the preview pane.
      const reviewing = prompt.kind === "confirm" || prompt.kind === "form";
      throw new Error(reviewing ? "Review the action again before applying. Press p to refresh the preview." : "The action was interrupted before it ran. Try it again.");
    }
    if (outcome.kind !== "applied" || stopped) return;
    closePrompt();
    // Also skips the next step, such as the rebase after a fetch, which was planned for the reviewed state.
    if (outcome.warning) throw new Error(outcome.refreshError ? `${outcome.warning}\nRefreshing failed too: ${outcome.refreshError}` : outcome.warning);
    if (outcome.refreshError) {
      const retry = bindings.refresh.length ? `Press ${keyLabel(bindings, "refresh", true)}; do not repeat the action.` : "Do not repeat the action.";
      throw new Error(`Operation succeeded, but refresh failed. ${retry} ${outcome.refreshError}`);
    }
    // What happened goes in the message slot, the one place status is shown; a next step's note replaces it.
    if (outcome.report) remoteReport = sentences(outcome.report);
    return await then?.() ?? (outcome.report ? remoteReport : completedText(outcome.action));
  }
  // A remote's report is a few short lines ("Fetched origin" / "left@origin new"), joined into one sentence for the
  // one-row message slot. Later lines can start with a bookmark name, so their case is kept.
  function sentences(report: string) {
    const text = terminalText(report).split("\n").map(line => line.trim()).filter(Boolean).join(", ");
    return /[.!?]$/.test(text) ? text : `${text}.`;
  }
  function completedText(action: Mutation): string {
    const id = (revision: Revision) => shortChangeId(revision);
    switch (action.kind) {
      case "new": return `Created a new change on ${id(action.parent)}.`;
      case "edit": return `${id(action.revision)} is now the working copy.`;
      case "describe": return `Saved the description of ${id(action.revision)}.`;
      case "abandon": return `Abandoned ${id(action.revision)}.`;
      case "absorb": return action.files?.length
        ? `Absorbed ${fileCount(action.files.length)} of ${id(action.revision)} into its ancestors.`
        : `Absorbed ${id(action.revision)} into its ancestors.`;
      case "rebase": return `Rebased ${id(action.revision)}${action.descendants ? " and its descendants" : ""} ${rebaseTargetText(action, id)}.`;
      case "squash": return `Squashed ${id(action.revision)} into ${id(action.destination)}.`;
      case "restore-files": return `Restored ${fileCount(action.files.length)} of ${id(action.revision)} from ${action.from ? id(action.from) : "its parent"}.`;
      case "split": return `Split ${id(action.revision)}.`;
      case "bookmark-create": return `Created bookmark ${action.name}.`;
      case "bookmark-move": return `Moved bookmark ${action.name} to ${id(action.revision)}.`;
      case "bookmark-rename": return `Renamed bookmark ${action.name} to ${action.newName}.`;
      case "bookmark-delete": return `Deleted bookmark ${action.name}${action.push && action.remotes?.length ? ` here and on ${action.remotes.join(", ")}` : ""}.`;
      case "bookmark-track": return `Tracking ${action.name}@${action.remote}.`;
      case "bookmark-untrack": return `Stopped tracking ${action.name}@${action.remote}.`;
      case "undo": return "Undid the last operation.";
      case "restore": return "Restored the repository to the chosen operation.";
      default: return `${operationLabel(action.kind)} completed.`;
    }
  }
  function operationLabel(kind: Mutation["kind"]) {
    return kind.replace("restore-files", "restore files").replace("bookmark-", "Bookmark ").replace("git-", "Git ").replace(/^[a-z]/, letter => letter.toUpperCase());
  }
  // An absorb from the changed-files browser names how many files it is limited to, a restore how many and from where.
  function fileScope(action: Mutation) {
    if (action.kind === "restore-files") return ` · ${fileCount(action.files.length)} from ${action.from ? shortChangeId(action.from) : "parent"}`;
    return action.kind === "absorb" && action.files?.length ? ` · ${fileCount(action.files.length)}` : "";
  }
  function fileCount(count: number) { return `${count} ${count === 1 ? "file" : "files"}`; }
  function openReview(action: Mutation, prepared: PreparedMutation, edit: (() => void) | null, back: (() => void) | null, extras: ReviewExtras = {}) {
    // A rebase names its target in the title, so the review says how the changes will be placed before any scrolling.
    const title = `${operationLabel(action.kind)} preview${action.kind === "rebase" && action.target && action.target !== "onto" ? ` · ${rebaseTargetName(action.target).toLowerCase()}` : ""}${fileScope(action)}`;
    showOverlay(prepared.summary, title);
    comparison.setTrees(prepared.trees, action.kind === "rebase" || action.kind === "squash" ? action.kind : undefined);
    openPrompt({ kind: "confirm", action, edit, back, extras }, `Review before applying · ${title}`);
    reviewShown = performance.now();
    // The overlay's title names the preview, so the preview needs no box of its own inside it; a blank row keeps it
    // apart from the source lines above.
    overlayPreview.border = false;
    overlayPreview.marginTop = 1;
  }
  /** Where Escape and a failed apply return to from a review opened over the current prompt. */
  function reviewReturns() {
    const previous = prompt, typed = bookmarkInput.value;
    const back = previous.kind === "inline" ? () => resumeInline(previous)
      : previous.kind === "bookmark" ? () => editBookmark(previous.revision, typed)
      : previous.kind === "confirm" ? previous.back : null;
    const edit = back || (previous.kind === "text" ? goBack : previous.kind === "confirm" ? previous.edit : null);
    return { back, edit };
  }
  /** The status shown while a fetch or push runs; the footer shows the key that cancels it. */
  function networkLabel(action: Mutation): string | null {
    if (action.kind === "git-fetch") return `Fetching from ${action.remote}…`;
    if (action.kind === "git-fetch-all") return `Fetching from ${action.remotes.map(item => item.name).join(", ")}…`;
    if (action.kind === "git-push" || action.kind === "git-publish") return `Pushing ${action.name} to ${action.remote}…`;
    if (action.kind === "bookmark-delete" && action.push && action.remotes?.length) return `Deleting ${action.name} here and on ${action.remotes.join(", ")}…`;
    return null;
  }
  function confirm(action: Mutation, extras: ReviewExtras = {}) {
    const previous = prompt;
    const { back, edit } = reviewReturns();
    // Refreshing the preview reviews the same action again, so its option, next step and labels stay.
    if (previous.kind === "confirm" && previous.action === action) extras = { ...previous.extras, ...extras };
    void run("Preparing operation preview…", async () => {
      const prepared = await review.prepare(action);
      if (!prepared) return;
      openReview(action, prepared, edit, back, extras);
      if (back) {
        inlineHint.visible = false;
        if (action.kind === "rebase" || action.kind === "squash") {
          const context = action.kind === "rebase" && action.descendants
            ? "● source and descendants will rebase; scroll for full list"
            : action.revision.description.split("\n")[0] || "(no description)";
          overlay.context.content = highlightJjText(`Source ${shortChangeId(action.revision)} / ${action.revision.commitId.slice(0, 12)}\n${context}`, revisionPrefixes([action.revision]), colors);
        }
        overlay.keys = { ...overlay.keys, right: [["Esc", "choose destination"]] };
      }
    }, true);
  }
  function ask(label: string, value: string, accept: (value: string) => void) {
    openPrompt({ kind: "text", label, accept }, label, value);
  }
  // Text dragged over with the mouse takes the theme's selection colours. Left to OpenTUI, a selection inverts its
  // cells, which on the terminal's own background can give black text on a dark screen.
  function paintSelection() {
    const resolved = getTheme(renderer);
    renderer.setSelectionColors(resolved.selection, resolved.selectionText);
  }
  function applyTheme(theme: Theme) {
    colors = theme;
    setTheme(renderer, theme);
    paintSelection();
    const themed: [object[], (colors: Theme) => object][] = [
      [[app], c => ({ backgroundColor: c.bg })],
      [[suggestions], c => ({ fg: c.text })],
      [[header, navigationStatus, searchPrefix, searchStatus, fileFilterPrefix, fileFilterStatus, inlineHint, shortcuts, promptGlyph], c => ({ fg: c.accent })],
      [[filter, message], c => ({ fg: c.muted })],
      [[listBox], c => ({ backgroundColor: c.panel })],
      [[overlayPreview], c => ({ borderColor: c.border })],
      [[input, descriptionInput, searchInput, fileFilterInput], fieldColors],
      [[input, searchInput, fileFilterInput], c => ({ placeholderColor: c.muted })],
      [[bookmarkInput], bookmarkFieldColors],
      [[chooser], chooserColors],
    ];
    for (const [widgets, style] of themed) for (const widget of widgets) Object.assign(widget, style(colors));
    paintPanes();
    for (const widget of [list, fileList, detail, overlay, overlayText, comparison]) widget.applyTheme();
    paintScrollbars();
  }
  // The preview sits on the screen background; the overlay's preview on the overlay's panel.
  function paintScrollbars() {
    themeScrollbars(preview, "bg");
    themeScrollbars(overlayPreview, "panel");
  }

  function previewTheme() {
    const name = themeNames[chooser.getSelectedIndex()];
    if (!name) return;
    applyTheme(themes[name]);
    overlay.context.content = `Previewing ${themeLabels[name]}`;
    showOverlay(`diff --git a/example.ts b/example.ts
--- a/example.ts
+++ b/example.ts
@@ -1 +1 @@
-export const greeting = "Hello";
+export const greeting = "Hello, Jujutsu!";
`, "Theme preview");
  }

  function pickTheme() {
    const original = colors;
    activateOverlay("Theme", false);
    prompt = { kind: "theme", original };
    input.blur();
    promptField.visible = false;
    chooser.visible = true;
    chooser.showDescription = false;
    chooser.options = themeNames.map(name => ({
      name: `${themeLabels[name]}${themes[name] === original ? "  (current)" : ""}`,
      description: "",
    }));
    chooser.setSelectedIndex(Math.max(0, themeNames.findIndex(name => themes[name] === original)));
    chooser.focus();
    overlay.keys = { left: [[choose, "preview"], ["Enter", "save"]], right: [["Esc", "restore"]] };
    previewTheme();
  }

  async function keepTheme() {
    const name = themeNames[chooser.getSelectedIndex()];
    if (!name || isBusy()) return;
    busy = true;
    try {
      await saveTheme(name);
      if (stopped) return;
      closePrompt();
      report(`Theme: ${themeLabels[name]}`);
    } catch (error) {
      if (!stopped) overlay.report(`Could not save theme: ${errorText(error)}`, true);
    } finally {
      busy = false;
    }
  }

  function previewChoice() {
    if (prompt.kind === "theme") { previewTheme(); return; }
    if (prompt.kind !== "picker") return;
    const choice = prompt.choices[chooser.getSelectedIndex()];
    if (!choice) { previews.cancel(); return; }
    if (choice.preview) void previews.load({ target: "overlay", title: "Selection preview",
      loading: `${choice.name}\n\n${choice.description}`, read: choice.preview });
    else showOverlay(`${choice.name}\n\n${choice.description}`, "Selection");
  }
  function showChoices(choices: Choice[]) {
    if (prompt.kind !== "picker") return;
    prompt.choices = choices;
    fitChoices();
    chooser.setSelectedIndex(Math.max(0, choices.findIndex(choice => !choice.header)));
    previewChoice();
  }
  // The chooser draws its rows itself, so their text is cut to its width here, by the same rule as other text.
  function fitChoices() {
    if (prompt.kind !== "picker") return;
    // The chooser fills the overlay inside its border, and draws text after a column of padding and the "▶ " indicator.
    const room = overlay.innerWidth - 3;
    // The key column is as wide as the widest key in the whole list, so filtering does not move the names.
    const width = Math.max(0, ...prompt.all.map(choice => textWidth(terminalText(choice.key ?? ""), renderer.widthMethod)));
    // Every row is two lines, name and description. A header is drawn on its second line, so the blank line above
    // separates it from the group before rather than from its own first item.
    chooser.options = prompt.choices.map(choice => choice.header ? { value: choice.name, name: "", description: fitText(terminalText(`── ${choice.name} ──`), room, renderer.widthMethod) } : {
      value: choice.name,
      name: fitText(terminalText(width ? `${padText(terminalText(choice.key ?? ""), width, renderer.widthMethod)}  ${choice.name}` : choice.name), room, renderer.widthMethod),
      description: fitText(terminalText(width ? `${" ".repeat(width + 2)}${choice.description}` : choice.description), room, renderer.widthMethod),
    });
  }
  function moveChoice(direction: 1 | -1) {
    if (prompt.kind !== "picker") return;
    let index = chooser.getSelectedIndex() + direction;
    while (prompt.choices[index]?.header) index += direction;
    if (prompt.choices[index]) chooser.setSelectedIndex(index);
  }
  function pick(title: string, choices: Choice[], options: { attach?: () => void; replace?: boolean; source?: boolean } = {}) {
    if (!options.replace) pushLevel();
    pickerSearch?.dispose();
    pickerSearch = null;
    activateOverlay(title, true, options.source);
    input.blur();
    promptField.visible = false;
    prompt = { kind: "picker", title, all: choices, choices, attach: options.attach, source: overlay.context.visible };
    chooser.visible = true;
    chooser.showDescription = true;
    // A Selection pane that would only repeat the highlighted row's name and one-line description gives its rows to the list.
    const repeatsRow = choices.every(choice => !choice.preview && !choice.description.includes("\n"));
    overlayPreview.visible = !repeatsRow;
    chooser.flexGrow = repeatsRow ? 1 : 0;
    chooser.focus();
    overlay.keys = { left: [[choose, "choose"], ["Enter", "select"], ...(repeatsRow ? [] : [previewScroll])], right: [exit("close")] };
    showChoices(choices);
    options.attach?.();
  }
  function destination(title: string, source: Revision | null, accept: (revision: Revision) => void, searchImmediately = false) {
    void run("Loading destinations…", async () => {
      const [candidates, bookmarks] = await Promise.all([repository.navigationRevisions("all()"), repository.bookmarks()]);
      if (stopped) return;
      const revisions = candidates.filter(item => item.commitId !== source?.commitId);
      overlayText.prefixes = revisionPrefixes(revisions);
      const choices = (items: Revision[]): Choice[] => items.map(item => ({
        name: `${item.changeId.slice(0, 8)} ${item.description.split("\n")[0] || "(no description)"}`,
        description: [item.commitId.slice(0, 12), item.bookmarks, item.tags && `tags ${item.tags}`].filter(Boolean).join(" "),
        choose: () => { pickerSearch?.dispose(); pickerSearch = null; accept(item); },
        preview: signal => repository.diff(item, [], { signal }),
      }));
      pick(title, choices(revisions), { attach: () => {
        const search = new RevisionSearch(renderer, "destination-search", chooser, revisions, bookmarks, (matches, status) => {
          if (prompt.kind !== "picker") return;
          showChoices(choices(matches));
          if (!matches.length) showOverlay(status, "Destinations");
          overlay.report(status, !matches.length);
        }, query => repository.resolve(query), source ?? undefined);
        search.onAccept = chooseSelected;
        search.onActiveChange = paintShortcuts;
        pickerSearch = search;
        overlay.fields.add(search.field);
        overlay.keys = { ...overlay.keys, left: [[choose, "choose"], ["Enter", "select"], ["/", "search all destinations"], previewScroll] };
      } });
      if (searchImmediately) pickerSearch?.start();
    }, true);
  }
  // `preselected` paths start ticked, as the changed-files browser's targets do.
  function chooseFiles(revision: Revision, title: string, accept: (paths: string[]) => void, preselected: string[] = []) {
    void run("Loading changed files…", async () => {
      const files = await repository.files(revision);
      if (stopped) return;
      const chosen = new Set(preselected.filter(path => files.some(file => file.path === path)));
      function renderFiles(replace = false) {
        // The files come first, so the list opens on one to select, and each shows the status letter the files list uses.
        // Continuing comes last, once there is something to continue with.
        const count = `${chosen.size} file${chosen.size === 1 ? "" : "s"}`;
        pick(title, [
          ...files.map(file => ({ name: `${chosen.has(file.path) ? "[x]" : "[ ]"} ${statusLetter(file.status)} ${file.path}`, description: "",
            choose: () => { const index = chooser.getSelectedIndex(); chosen.has(file.path) ? chosen.delete(file.path) : chosen.add(file.path); renderFiles(true); chooser.setSelectedIndex(index); },
            preview: (signal: AbortSignal) => repository.diff(revision, [file.path], { signal }),
          })),
          { key: "c", hotkey: true, name: chosen.size ? `Continue with ${count}` : "Continue", description: chosen.size ? "Review the selected group" : "Select at least one file first", choose: () => {
            if (!chosen.size) { renderFiles(true); chooser.setSelectedIndex(files.length); overlay.report("Select at least one file.", true); return; }
            accept([...chosen]);
          } },
        ], { replace });
        // In a long list Continue is off screen, so it has a key of its own.
        overlay.keys = { ...overlay.keys, left: [...overlay.keys.left, ["c", "continue"]] };
      }
      renderFiles();
    }, true);
  }
  function browseFiles(revision: Revision) {
    void run("Loading changed files…", async () => {
      const files = await repository.files(revision);
      if (stopped) return;
      closePrompt();
      openFiles(revision, files);
    }, true);
  }
  // `back` puts the marks, the filter and the highlight back as an action from the browser found them.
  function openFiles(revision: Revision, files: ChangedFile[], back?: FilesReturn) {
    prompt = { kind: "files", revision, files, typing: null };
    list.mouseSelectionEnabled = false;
    list.blur();
    fileList.reset(back);
    expandFiles(revision, files, back?.path);
    setFocus("list");
    if (files.length) void loadFilePreview(); else show("Empty change. No changed files.", "Changed files");
  }
  function reopenFiles(back: FilesReturn) {
    const index = revisions.findIndex(item => item.changeId === back.revision.changeId);
    if (index < 0) { report("Collapsed changed files: the change left the graph."); void loadPreview(); return; }
    list.setSelectedIndex(index);
    openFiles(back.revision, back.files, back);
    // The change may have been rewritten meanwhile, by a refresh after an editor; its files then reload.
    void followFiles().catch(error => report(errorText(error), true));
  }
  /** What an action from the changed-files browser acts on, and the browser as it is, to put back if the action is cancelled. */
  function fileTargets(): { revision: Revision; targets: FileTargets; back: FilesReturn } | undefined {
    if (prompt.kind !== "files") return;
    const targets = fileList.targets();
    if (!targets) {
      report(fileList.fileCount ? `No file to act on: no changed files match ${JSON.stringify(fileList.filter)}.` : "No file to act on: the change is empty.", true);
      return;
    }
    return { revision: prompt.revision, targets, back: { ...fileList.saved, revision: prompt.revision, files: prompt.files, path: fileList.selectedFile?.path } };
  }
  /** Starts split, squash or absorb on the browser's target files: in the app's chooser, form or review, or in JJ's diff editor. */
  function fileAction(kind: "split" | "squash" | "absorb", editor: boolean, revision: Revision, targets: FileTargets, back: FilesReturn) {
    const files = targets.paths;
    if (kind === "absorb") { filesReturn = back; confirm({ kind: "absorb", revision, files }); return; }
    if (kind === "squash" && !editor) { openHistory(revision, "squash", false, files, back); return; }
    filesReturn = back;
    if (kind === "split" && !editor) splitChange(revision, files, targets.label);
    else if (kind === "split") editInteractively({ kind: "split", revision, files }, back);
    else destination(`Squash ${targets.label} in diff editor into`, revision, destination => editInteractively({ kind: "squash", revision, destination, files }, back));
  }
  /** Previews restoring the browser's target files in `revision` from its parent, or from a revision chosen in the graph. */
  function restoreFiles(revision: Revision, targets: FileTargets, back: FilesReturn, choose: boolean) {
    const files = targets.paths;
    filesReturn = back;
    if (!choose) { confirm({ kind: "restore-files", revision, files }); return; }
    destination(`Restore ${targets.label} of ${shortChangeId(revision)} from`, revision, from => confirm({ kind: "restore-files", revision, files, from }));
  }
  function fileActions(revision: Revision, targets: FileTargets, back: FilesReturn) {
    const key = (action: Action) => tables.files[action].length ? keyLabel(tables.files, action, true) : "—";
    const { label } = targets;
    // The selection pane lists the files each action acts on.
    const paths = `${targets.paths.length === 1 ? "File" : "Files"}:\n${targets.paths.map(path => `  ${terminalText(path)}`).join("\n")}`;
    const entry = (kind: "split" | "squash", editor: boolean, description: string): Choice => ({
      key: editor ? "—" : key(kind), name: `${kind === "split" ? "Split" : "Squash"}${editor ? " in diff editor" : ""} · ${label}`,
      description, preview: async () => paths, choose: () => fileAction(kind, editor, revision, targets, back),
    });
    filesReturn = back;
    pick(`File actions · ${label}`, [
      entry("split", false, "Put these files in a first change; the split file chooser opens with them ticked"),
      entry("split", true, "Choose hunks of only these files in JJ's configured diff editor"),
      entry("squash", false, "Open the squash form with these files as its files"),
      entry("squash", true, "Choose a destination, then hunks of only these files in JJ's configured diff editor"),
      { key: key("absorb"), name: `Absorb · ${label}`, description: "Preview moving only these files' edits into mutable ancestors",
        preview: async () => paths, choose: () => fileAction("absorb", false, revision, targets, back) },
      { key: key("restoreFiles"), name: `Restore from parent · ${label}`, description: "Preview undoing this change's own edits to these files",
        preview: async () => paths, choose: () => restoreFiles(revision, targets, back, false) },
      { key: "—", name: `Restore from another revision · ${label}`, description: "Choose a revision in the graph, then preview giving these files its content here",
        preview: async () => paths, choose: () => restoreFiles(revision, targets, back, true) },
    ]);
  }
  /** Sets the revset to the revisions that change the highlighted file; the return key puts back the revset and this browser. */
  function showFileHistory(state: Extract<Prompt, { kind: "files" }>) {
    const file = fileList.selectedFile;
    if (!file) {
      report(fileList.fileCount ? `No file to show history for: no changed files match ${JSON.stringify(fileList.filter)}.` : "No file to show history for: the change is empty.", true);
      return;
    }
    const history = fileHistoryRevset(file.path);
    const back: FilesReturn = { ...fileList.saved, revision: state.revision, files: state.files, path: file.path };
    // Asked again for the history already shown, there is no new revset to return from.
    const returns = history === revset ? revsetReturns : [...revsetReturns, { revset, back }];
    void run(`Loading history of ${file.path}…`, async () => {
      // The browsed revision changes the file, so it stays selected in the history.
      closeFiles();
      await refresh(history);
      if (stopped || revset !== history) return;
      revsetReturns = returns;
      paintShortcuts();
      // The header names the path and counts the revisions.
      report(`${actionKeys("return")} goes back.`);
    }, true);
  }
  function leaveFileHistory() {
    const last = revsetReturns.at(-1);
    if (!last) return;
    const rest = revsetReturns.slice(0, -1);
    void run("Loading revset…", async () => {
      await refresh(last.revset);
      if (stopped || revset !== last.revset) return;
      revsetReturns = rest;
      paintShortcuts();
      reopenFiles(last.back);
    });
  }
  // The result is how many marked files left the change.
  function expandFiles(revision: Revision, files: ChangedFile[], selectPath?: string) {
    const index = revisions.findIndex(item => item.commitId === revision.commitId);
    const dropped = fileList.setFiles(files, list.continuationPrefix(index), maxFileRows(), selectPath);
    list.expand(index, fileList);
    list.scrollChildIntoView(fileList.id);
    updateFilesTitle();
    updateFileFilterStatus();
    return dropped;
  }
  // A third of the graph, so a large change scrolls within its list and the surrounding history stays in view.
  function maxFileRows() { return Math.max(3, Math.floor(list.viewport.height / 3)); }
  // Keeps expanded files on their change across refreshes: a rewritten commit reloads its files, a vanished change collapses them.
  // force re-expands even when the commit is unchanged, for a refresh that landed while help covered the files.
  async function followFiles(force = false) {
    if (prompt.kind !== "files") return;
    const current = prompt;
    const revision = selected();
    if (!revision || revision.changeId !== current.revision.changeId) {
      closeFiles();
      report("Collapsed changed files: the change left the graph.");
      return;
    }
    const unchanged = revision.commitId === current.revision.commitId;
    if (unchanged && !force) return;
    const files = unchanged ? current.files : await repository.files(revision);
    if (stopped || prompt !== current) return;
    prompt = { ...current, revision, files };
    const dropped = expandFiles(revision, files, fileList.selectedFile?.path);
    if (dropped) report(`${dropped} selected ${dropped === 1 ? "file" : "files"} left the change.`);
    if (files.length) await loadFilePreview(); else show("Empty change. No changed files.", "Changed files");
  }
  function fitTitle(text: string, width: number, keepEnd = false) {
    text = terminalText(text).replace(/\n/g, " ");
    return fitText(text, Math.max(6, width - 6), renderer.widthMethod, keepEnd ? "end" : "start");
  }
  function paneWidth(total = renderer.width, previewVisible = preview.visible) { return previewVisible ? Math.max(26, Math.floor(total * 0.42)) : total; }
  function fileTitle(path: string, total = renderer.width) { return fitTitle(path, total - paneWidth(total, true), true); }
  function updateFilesTitle(total?: number) {
    if (prompt.kind !== "files") return;
    const { revision } = prompt;
    listBox.title = ` ${fitTitle(`Revisions · files of ${revision.changeId.slice(0, 8)}`, paneWidth(total))} `;
    const file = fileList.selectedFile;
    if (file) setPreviewTitle(fileTitle(file.path, total));
  }
  async function loadFilePreview() {
    if (prompt.kind !== "files") return;
    const { revision, files } = prompt;
    const file = fileList.selectedFile;
    if (!file) {
      // The filter hides every file. (For an empty change, the callers show that it is empty.)
      if (files.length) show(`No changed files match ${JSON.stringify(fileList.filter)}.`, "Changed files");
      return;
    }
    await previews.load({ target: "main", title: () => fileTitle(file.path), loading: "Loading diff…", read: signal => repository.diff(revision, [file.path], { signal }), empty: `No differences in ${file.path}.`, key: `file ${revision.changeId} ${file.path}` });
  }
  // The files filter's place in the status row: its field while typed, then "/text  3 of 10 files" while it applies.
  function updateFileFilterStatus() {
    const browsing = prompt.kind === "files", typing = prompt.kind === "files" && prompt.typing !== null;
    fileFilterPrefix.visible = fileFilterInput.visible = typing;
    fileFilterStatus.visible = typing || (browsing && fileList.filter !== "");
    const position = `${fileList.visibleCount} of ${fileList.fileCount} ${fileList.fileCount === 1 ? "file" : "files"}`;
    fileFilterStatus.content = terminalText(typing ? position : `/${fileList.filter}  ${position}`);
    updateSearchStatus();
  }
  function beginFileFilter(state: Extract<Prompt, { kind: "files" }>) {
    state.typing = fileList.filter;
    fileFilterInput.value = fileList.filter;
    if (focus === "preview") setFocus("list");
    updateFileFilterStatus();
    fileList.blur();
    fileFilterInput.focus();
  }
  // Enter keeps the typed filter; Escape puts back the one from before.
  function finishFileFilter(state: Extract<Prompt, { kind: "files" }>, cancel: boolean) {
    if (state.typing === null) return;
    if (cancel) fileList.setFilter(state.typing);
    state.typing = null;
    fileFilterInput.blur();
    fileList.focus();
    updateFileFilterStatus();
  }
  function onFileFilterInput() {
    if (prompt.kind !== "files" || prompt.typing === null) return;
    fileList.setFilter(fileFilterInput.value);
    updateFileFilterStatus();
    // With every file hidden there is no highlight to change, so the preview names the text as it is typed.
    if (!fileList.selectedFile) void loadFilePreview();
  }
  function closeFiles() {
    if (prompt.kind !== "files") return;
    const { revision } = prompt;
    const index = revisions.findIndex(item => item.commitId === revision.commitId);
    if (index >= 0) list.setSelectedIndex(index);
    closePrompt();
    void loadPreview();
  }
  function showRemotes() {
    void run("Loading remotes…", async () => {
      const remotes = await repository.remotes();
      if (stopped) return;
      if (!remotes.length) { notice("Git remotes", noRemotes); return; }
      // Remotes are repository-wide, wherever the list is opened from.
      pick("Git remotes", [...fetchAllChoice(remotes), ...remotes.map(remote => ({
        name: remote.name, description: remote.url,
        choose: () => pick(`Remote ${remote.name}`, [
          { name: "Fetch", description: "Fetch bookmarks and commits from this remote", choose: () => applyNow({ kind: "git-fetch", remote: remote.name }) },
          { name: "Push bookmark", description: "Choose one bookmark to publish", choose: () => {
            void run("Loading push bookmarks…", async () => {
              const bookmarks = await repository.bookmarks();
              if (stopped) return;
              const names = [...new Set(bookmarks.filter(item => !item.remote || item.remote === remote.name && item.tracked).map(item => item.name))];
              if (!names.length) { notice("Push bookmark", "No local or tracked deleted bookmarks to push."); return; }
              // jj will not create a remote bookmark while the local one tracks another remote, so those go through a
              // publish, which tracks it first; the publish needs the revision the bookmark is on.
              const routes = await Promise.all(names.map(async name => {
                const route = pushRoute(name, remote.name, bookmarks);
                if (route.kind !== "publish") return route;
                const found = await repository.resolve(route.commitId, 1);
                return found.kind === "one" ? { ...route, revision: found.revision } : { kind: "push" as const };
              }));
              if (stopped) return;
              pick(`Push to ${remote.name}`, names.map((name, index): Choice => {
                const route = routes[index]!;
                if (route.kind === "refuse") return { name, description: `Track ${name}@${remote.name} first`, choose: () => notice("Push bookmark", route.reason) };
                if (route.kind === "publish") return { name, description: `Track ${name}@${remote.name}, then publish this bookmark`, choose: () => applyNow({ kind: "git-publish", remote: remote.name, name, revision: route.revision }) };
                return { name, description: bookmarks.some(item => item.name === name && !item.remote && item.targets.length) ? "Publish this bookmark" : "Delete the remote bookmark after a review",
                  choose: () => applyNow({ kind: "git-push", remote: remote.name, name }) };
              }));
            }, true);
          } },
        ]),
      }))], { source: false });
    }, true);
  }
  // With more than one remote, an entry fetches from every one of them, listed by name so the scope is explicit.
  function fetchAllChoice(remotes: Remote[], key?: string): Choice[] {
    if (remotes.length < 2) return [];
    return [{ ...(key ? { key, hotkey: true } : {}), name: "Fetch all remotes", description: `Fetch from ${remotes.map(item => item.name).join(", ")}, one at a time`,
      choose: () => applyNow({ kind: "git-fetch-all", remotes }) }];
  }
  // Acts on the default push remote, or asks which remote when there is no default.
  function eachRemote(remotes: Remote[], preferred: Remote | undefined, title: string, choose: (remote: Remote) => void) {
    if (preferred) choose(preferred);
    else pick(title, remotes.map(remote => ({ name: remote.name, description: remote.url, choose: () => choose(remote) })));
  }
  // The second half of a sync, run once its fetch has been applied: reviews `jj rebase -b <target> -d 'trunk()'` as an
  // ordinary rebase. Escape there skips the rebase and leaves the fetch in place.
  async function rebaseOntoTrunk(target: Revision, remote: Remote): Promise<string | void> {
    const fetched = `Fetched from ${remote.name}.`;
    try {
      // The fetch reloaded history, so follow the change in case its commit was rewritten.
      const current = revisions.find(item => item.changeId === target.changeId) ?? target;
      const plan = await repository.trunkRebase(current);
      if (stopped) return;
      if (plan.kind !== "rebase") return `${fetched} ${plan.reason}`;
      const prepared = await review.prepare(plan.action);
      if (!prepared) return;
      openReview(plan.action, prepared, null, null, { labels: { apply: "apply rebase", cancel: "skip rebase" }, cancelled: `${fetched} Skipped the rebase onto trunk().` });
      overlay.context.content = terminalText(`${fetched} Rebase the stack of ${shortChangeId(current)} onto trunk()\nSkipping the rebase keeps the fetch.`);
    } catch (error) { throw new Error(`${fetched} The rebase onto trunk could not be previewed: ${errorText(error)}`); }
  }
  // jjui's git menu: g opens it, then p pushes the selected change and f fetches.
  function showGit(revision: Revision | undefined, only?: "publish") {
    // The standalone publish runs once this load has finished, because applying is a run of its own.
    let direct: (() => void) | undefined;
    void run("Loading remotes…", async () => {
      const [remotes, bookmarks] = await Promise.all([repository.remotes(), repository.bookmarks()]);
      const [preferred, inferred] = await Promise.all([repository.defaultPushRemote(remotes), revision ? repository.publishBookmarks(revision, bookmarks) : null]);
      if (stopped) return;
      if (!remotes.length) { notice("Git", noRemotes); return; }
      const each = (title: string, choose: (remote: Remote) => void) => eachRemote(remotes, preferred, title, choose);
      const { names, advance } = inferred ?? { names: [], advance: false };
      // Like every push, a publish applies at once and stops for review only when it would move the remote bookmark backward or sideways.
      const push = (target: Revision, remote: Remote, name: string) => applyNow({ kind: "git-publish", remote: remote.name, name, revision: target });
      // Starts from the name jj itself would give this change with `jj git push --change`.
      const askName = (target: Revision, remote: Remote) => void run("Loading bookmark name…", async () => {
        const generated = await repository.generatedBookmarkName(target);
        if (!stopped) ask(`Bookmark to push to ${remote.name}`, generated, value => push(target, remote, value.trim()));
      }, true);
      const publish = (target: Revision) => each("Push to remote", remote => {
        if (names.length === 1) push(target, remote, names[0]!);
        else if (names.length) pick(`Bookmark to push to ${remote.name}`, [
          ...names.map(name => ({ name, description: advance ? "Advance this bookmark to the selected change, then push it" : "Already on the selected change", choose: () => push(target, remote, name) })),
          { name: "Other name…", description: "Create or move a bookmark by name", choose: () => askName(target, remote) },
        ]);
        else askName(target, remote);
      });
      if (only && revision) { direct = () => publish(revision); return; }
      const to = preferred ? ` ${preferred.name}` : "";
      const [inferredName] = names, after = `to${to || " a remote"}`;
      const entry = names.length > 1 ? { name: "Push this change", description: `Choose ${names.join(", ")} or another name, then push ${after}` }
        : !inferredName ? { name: "Push this change", description: `Name a bookmark here, track it and push ${after}` }
        : advance ? { name: `Advance ${inferredName} here and push`, description: `Move bookmark ${inferredName} forward to this change, then push ${after}` }
        : { name: `Push ${inferredName}`, description: `Track and push bookmark ${inferredName} ${after}` };
      // With one inferred bookmark, p pushes it at once, so another name has an entry of its own.
      const otherName = revision && names.length === 1
        ? [{ key: "n", hotkey: true, name: "Push under another name", description: `Name a bookmark here instead of ${inferredName}, then push ${after}`, choose: () => each("Push to remote", remote => askName(revision, remote)) }] : [];
      // A stack that can never be rebased is refused before fetching; whether it needs a rebase is decided after the fetch.
      const sync = (target: Revision) => {
        let ready = false;
        void run("Checking the stack…", async () => {
          const plan = await repository.trunkRebase(target);
          if (plan.kind === "blocked") throw new Error(plan.reason);
          ready = true;
        }, true).then(() => {
          // The rebase is the fetch's next step, so a failed or cancelled fetch never reaches it.
          if (ready && !stopped) each("Fetch from remote", remote => applyNow({ kind: "git-fetch", remote: remote.name }, undefined, () => rebaseOntoTrunk(target, remote)));
        });
      };
      pick("Git", [
        ...(revision ? [{ key: "p", hotkey: true, ...entry, choose: () => publish(revision) }] : []),
        ...otherName,
        { key: "f", hotkey: true, name: `Fetch${to}`, description: "Fetch bookmarks and commits", choose: () => each("Fetch from remote", remote => applyNow({ kind: "git-fetch", remote: remote.name })) },
        ...fetchAllChoice(remotes, "F"),
        ...(revision ? [{ key: "s", hotkey: true, name: "Sync with trunk", description: `Fetch${to || " from a remote"}, then preview rebasing this change's stack onto trunk()`, choose: () => sync(revision) }] : []),
        { key: "r", hotkey: true, name: "Remotes", description: "Push another bookmark or a deletion, or fetch from a chosen remote", choose: showRemotes },
      ]);
    }, true).then(() => { if (!stopped) direct?.(); });
  }
  // One row per bookmark name: its local bookmark with the state of each remote, or the remotes alone.
  function showBookmarks() {
    void run("Loading bookmarks…", async () => {
      const [bookmarks, remotes] = await Promise.all([repository.bookmarks(), repository.remotes()]);
      // Targets outside the loaded graph, such as old or remote-only bookmarks, are read in one query.
      const known = new Map(revisions.map(item => [item.commitId, item]));
      const missing = [...new Set(bookmarks.flatMap(item => item.targets))].filter(id => !known.has(id));
      const [preferred, outside] = await Promise.all([repository.defaultPushRemote(remotes),
        missing.length ? repository.navigationRevisions(missing.map(id => `present(${id})`).join(" | ")).catch(() => []) : []]);
      if (stopped) return;
      for (const item of outside) known.set(item.commitId, item);
      // Targets are named as the graph names them: by change ID and description, or by change ID alone when a
      // conflicted bookmark has several, so they all fit on the row.
      const short = (bookmark: Bookmark) => bookmark.targets.map(id => {
        const revision = known.get(id);
        if (!revision) return `commit ${id.slice(0, 12)}`;
        return bookmark.targets.length > 1 ? shortChangeId(revision) : `${shortChangeId(revision)} ${revision.description.split("\n")[0] || "(no description)"}`;
      }).join(", ");
      // The revisions a conflicted local bookmark points at, each of which resolves the conflict by moving it there.
      const conflictTargets = [...new Set(bookmarks.filter(item => !item.remote && item.conflict).flatMap(item => item.targets))];
      const found = await Promise.all(conflictTargets.map(id => repository.resolve(id, 1)));
      if (stopped) return;
      const targets = new Map(found.flatMap(item => item.kind === "one" ? [[item.revision.commitId, item.revision] as const] : []));
      // Names each target by the tracked remote bookmarks on it; one target no remote has is the local side.
      const resolveChoices = (name: string, local: Bookmark, named: Bookmark[]): Choice[] => {
        if (!local.conflict) return [];
        const remotesAt = (id: string) => named.filter(item => isRealRemote(item) && item.tracked && item.targets.length === 1 && item.targets[0] === id).map(item => `${name}@${item.remote}`);
        const unnamed = local.targets.filter(id => !remotesAt(id).length).length;
        return local.targets.flatMap((id): Choice[] => {
          const revision = targets.get(id);
          if (!revision) return [];
          const there = remotesAt(id);
          return [{
            name: there.length ? `Set to ${there.join(", ")}` : unnamed === 1 ? "Keep local" : `Set to ${id.slice(0, 12)}`,
            description: `Resolve the conflict: move ${name} to ${shortChangeId(revision)} ${revision.description.split("\n")[0] || "(no description)"}`,
            choose: () => confirm({ kind: "bookmark-move", name, revision }),
          }];
        });
      };
      const rows = [...new Set(bookmarks.map(item => item.name))].map((name): Choice => {
        const named = bookmarks.filter(item => item.name === name);
        const local = named.find(item => !item.remote && item.targets.length);
        const others = named.filter(item => isRealRemote(item) && item.targets.length);
        const tracking = (remote: Bookmark): Choice => ({
          name: `${remote.tracked ? "Untrack" : "Track"} ${name}@${remote.remote}`,
          description: !remote.tracked ? "Create or merge a local bookmark and follow future updates"
            : local ? "Keep the local bookmark; stop following remote updates"
            : `Keep ${name}@${remote.remote} on the remote; a later push will no longer delete it`,
          choose: () => confirm({ kind: remote.tracked ? "bookmark-untrack" : "bookmark-track", name, remote: remote.remote }),
        });
        if (!local) return {
          name,
          description: others.map(remote => `remote only on ${remote.remote} (${remote.tracked ? "tracked, deleted locally" : "untracked"}) ${short(remote)}`).join(" · ") || "Local Git bookmark",
          choose: () => {
            if (!others.length) { notice("Local Git bookmark", "The @git bookmark reflects the local Git repository. Manage it with Git."); return; }
            pick(name, others.flatMap(remote => [
              ...(remote.tracked ? [{ name: `Push deletion to ${remote.remote}`, description: "Delete this bookmark on the remote after a review", choose: () => applyNow({ kind: "git-push", remote: remote.remote, name }) }] : []),
              tracking(remote),
            ]));
          },
        };
        const tracked = others.filter(remote => remote.tracked).map(remote => remote.remote);
        const where = tracked.join(", ");
        // A local-only delete is the default; r adds or drops the remote deletion, on every tracking remote, in the same review.
        const remove = (push: boolean): void => confirm({ kind: "bookmark-delete", name, ...(tracked.length ? { remotes: tracked, push } : {}) },
          tracked.length ? { option: { key: "r", hint: push ? `keep it on ${where}` : `also delete on ${where}`, choose: () => remove(!push) } } : {});
        return {
          name: `${name}${local.conflict ? " !" : ""}`,
          // A tracked remote's state already says "conflicted with" it.
          description: `${local.conflict && !tracked.length ? "conflicted · " : ""}${others.map(remote => syncState(local, remote)).join(" · ") || (local.localOnly ? "local only" : "local")} · ${short(local)}`,
          choose: () => pick(name, [
            ...resolveChoices(name, local, named),
            { name: "Move bookmark", description: "Choose a new target revision", choose: () => {
              destination("Bookmark target", null, revision => confirm({ kind: "bookmark-move", name, revision }));
            } },
            { name: "Rename bookmark", description: "Give it a new name; it stays where it is", choose: () => ask("New bookmark name", name, newName => confirm({ kind: "bookmark-rename", name, newName })) },
            { name: "Delete bookmark", description: tracked.length ? `Delete the local bookmark, and optionally ${tracked.map(remote => `${name}@${remote}`).join(", ")}` : "Delete the local bookmark", choose: () => remove(false) },
            ...(local.conflict ? [] : others.filter(remote => remote.tracked && remote.ahead).map(remote => ({
              name: `Push to ${remote.remote}`, description: `Push the ${remote.ahead} ${remote.ahead === 1 ? "commit" : "commits"} ${remote.remote} lacks`,
              choose: () => applyNow({ kind: "git-push", remote: remote.remote, name }),
            }))),
            ...(local.localOnly && !local.conflict && !others.length ? [{
              name: `Push to ${preferred?.name ?? "a remote"}`, description: "Add this bookmark to the remote and track it",
              choose: () => eachRemote(remotes, preferred, "Push to remote", remote => applyNow({ kind: "git-push", remote: remote.name, name })),
            }] : []),
            ...others.map(tracking),
          ]),
        };
      });
      // Headers keep the remotes command apart from the bookmark rows, as the action menu groups its actions.
      pick("Bookmarks", [groupHeader("Remotes"), { name: "Git remotes", description: "Fetch and push", choose: showRemotes },
        ...(rows.length ? [groupHeader("Bookmarks"), ...rows] : [])], { source: false });
    }, true);
  }
  function showOperations(limit = 50) {
    void run("Loading operation history…", async () => {
      const operations = await repository.operations(limit);
      if (stopped) return;
      const choices: Choice[] = operations.map(operation => ({
        name: `${operation.current ? "@ " : ""}${operation.description}`,
        description: `${operation.id.slice(0, 12)} ${operation.time}`,
        preview: () => repository.operationDiff(operation),
        choose: () => pick("Operation actions", [
          { name: "Inspect operation", description: operation.id.slice(0, 12), preview: () => repository.operationDiff(operation), choose: () => { void previews.load({ target: "overlay", title: "Operation details", loading: "Loading operation…", read: () => repository.operationDiff(operation) }); } },
          { name: "Restore this operation", description: "Restore repository state and local bookmarks", choose: () => confirm({ kind: "restore", operation }) },
        ]),
      }));
      if (operations.length === limit) choices.push({ name: "Load older operations", description: `Show up to ${limit + 50} operations`, choose: () => showOperations(limit + 50) });
      pick("Operation history", choices, { replace: limit > 50, source: false });
    }, true);
  }
  function showEvolution(revision: Revision, limit = 50, operationId?: string, selectedIndex = 0) {
    void run("Loading change evolution…", async () => {
      const page = await repository.evolution(revision, { limit, operationId });
      if (stopped) return;
      if (!page.entries.length) { notice("Change evolution", "No evolution history is available for this revision."); return; }
      const choices: Choice[] = page.entries.map(entry => ({
        name: `${entry.commitId === revision.commitId ? "Selected · " : ""}${entry.commitId.slice(0, 12)} ${entry.description.split("\n")[0] || "(no description)"}`,
        description: `${entry.operationDescription} · ${entry.time}`,
        preview: () => repository.evolutionDiff(page.operationId, entry),
        choose: () => previewChoice(),
      }));
      if (page.hasMore) choices.push({
        name: "Load older versions", description: `Show up to ${limit + 50} versions`,
        choose: () => showEvolution(revision, limit + 50, page.operationId, page.entries.length),
      });
      pick("Change evolution", choices, { replace: operationId !== undefined });
      chooser.setSelectedIndex(selectedIndex);
      overlay.keys = { ...overlay.keys, left: [[choose, "version"], ["Enter", "preview"], ["PgDn/PgUp", "scroll"]] };
    }, true);
  }
  function undo() {
    void run("Loading latest operation…", async () => {
      const operation = (await repository.operations(1))[0];
      if (!operation) throw new Error("No operation to undo.");
      const action: Mutation = { kind: "undo", operation };
      const prepared = await review.prepare(action);
      if (prepared) openReview(action, prepared, null, null);
    }, true);
  }
  // `files` preselects the squash form's files; `back` is the changed-files browser to return to if the form is closed.
  function openHistory(revision: Revision, kind: "rebase" | "squash", descendants = false, files: string[] = [], back: FilesReturn | null = null) {
    closePrompt();
    filesReturn = back;
    const form = new HistoryForm(renderer, repository, revision,
      kind === "rebase" ? { kind, descendants } : { kind, files, description: "", keepDescription: true },
      review, async () => {
        try { report(await applyReviewed() ?? "Ready."); }
        catch (error) { if (prompt.kind === "browse") report(errorText(error), true); throw error; }
      }, moving => list.markSource(revisions.findIndex(item => item.commitId === revision.commitId), new Set(moving.map(item => item.commitId))));
    form.onError = text => { lastError = text; };
    form.onKeys = paintShortcuts;
    app.add(form);
    prompt = { kind: "form", form };
    paintShortcuts();
    setMessage("");
    list.mouseSelectionEnabled = false;
    list.blur();
    preview.blur();
  }
  function describe(revision: Revision) {
    openPrompt({ kind: "describe", revision, original: "", discard: false }, `Describe ${revision.changeId.slice(0, 8)}`, revision.description.replace(/\n$/, ""));
  }
  function editInteractively(action: InteractiveAction, back: FilesReturn | null = null) {
    const editor = action.kind === "describe" ? "description editor" : action.kind === "resolve" ? "merge tool" : "diff editor";
    openExternal(`JJ's ${editor} for ${action.kind}`, () => repository.interactive(action), action.kind === "describe" || action.kind === "resolve", back);
  }
  // `back` is the changed-files browser the action started from: when the editor leaves that change as it was, because
  // it was quit or failed, the app returns there.
  function openExternal(name: string, launch: () => Promise<void>, preserveSelection = false, back: FilesReturn | null = null) {
    void run(`Opening ${name}…`, async () => {
      closePrompt();
      const failed = (error: unknown) => {
        throw new Error(`Refreshing after ${name} failed. Press ${actionKeys("refresh")} to reload before repeating the action. ${errorText(error)}`);
      };
      // A suspension that fails stops the launch: the program would share the terminal with the app. Only a renderer that
      // was suspended is resumed, so a failed suspension's error is the one reported.
      try {
        await renderer.suspend();
        await launch();
      } finally {
        if (renderer.controlState === RendererControlState.EXPLICIT_SUSPENDED) await renderer.resume();
        const follow = !preserveSelection && !back;
        await refresh(follow ? defaultRevset : revset, follow).catch(failed);
        if (back && revisions.some(item => item.commitId === back.revision.commitId)) reopenFiles(back);
        else if (back && !preserveSelection) await refresh(defaultRevset, true).catch(failed);
      }
    });
  }

  /** Applies an action without stopping at the review screen, unless its preview carries a caution. */
  function applyNow(action: Mutation, label = networkLabel(action) ?? "Applying jj operation…", then?: ReviewStep) {
    const { back, edit } = reviewReturns();
    let note = "";
    void run(label, async () => {
      const prepared = await review.prepare(action);
      if (!prepared) return;
      if (prepared.caution) openReview(action, prepared, edit, back, { then });
      else note = await applyReviewed(then) ?? "";
    }).then(() => { if (note && !stopped && prompt.kind === "browse") report(note); });
  }
  /** Like jjui's B: the name is typed into the revision's row, with existing local bookmarks offered beneath it. */
  function editBookmark(revision: Revision, value = "") {
    closePrompt();
    if (!list.attachInline(revisions.findIndex(item => item.commitId === revision.commitId), bookmarkInput)) { report("Select a revision first.", true); return; }
    prompt = { kind: "bookmark", revision };
    list.mouseSelectionEnabled = false;
    listBox.title = " Set bookmark ";
    setMessage("");
    completing = true;
    bookmarkInput.value = terminalText(value);
    completing = false;
    completed = null;
    // Keys go to the revisions pane while the name is typed, so it holds focus and the divider takes its mode colour.
    focus = "list";
    list.blur();
    preview.blur();
    bookmarkInput.focus();
    paintPanes();
    updateCompletions();
  }
  // A new name is created at once (u undoes it); moving an existing bookmark is reviewed, since it may go backwards.
  function submitBookmark(revision: Revision) {
    const name = bookmarkInput.value.trim();
    if (!name) { report("Type a bookmark name.", true); return; }
    const local = currentBookmarks.find(item => !item.remote && item.name === name);
    if (local?.targets.length === 1 && local.targets[0] === revision.commitId) { report(`${name} is already on this change.`, true); return; }
    if (local) confirm({ kind: "bookmark-move", name, revision });
    else applyNow({ kind: "bookmark-create", name, revision }, "Creating bookmark…");
  }
  function createChild(parent: Revision) { applyNow({ kind: "new", parent }, "Creating child change…"); }
  function matchingChoices(choices: Choice[], query: string) {
    const needle = query.toLowerCase();
    const matches: Choice[] = [];
    for (const choice of choices) {
      if (choice.header && matches.at(-1)?.header) matches.pop();
      if (choice.header || choice.name.toLowerCase().includes(needle)) matches.push(choice);
    }
    if (matches.at(-1)?.header) matches.pop();
    return matches;
  }
  function actions(revision: Revision) {
    const key = (action?: Action) => action && bindings[action].length ? keyLabel(bindings, action, true) : "—";
    const choices: Choice[] = [
      groupHeader("Edit"),
      { key: key("describe"), name: "Describe", description: "Edit the selected change's description in the app", choose: () => describe(revision) },
      { key: key("describeExternal"), name: "Describe in editor", description: "Edit the full multiline description in JJ's configured editor", choose: () => describeExternally(revision) },
      { key: key("edit"), name: "Edit (make working copy)", description: "Make the selected change the working copy", choose: () => confirm({ kind: "edit", revision }) },
      { key: key("new"), name: "New child", description: "Create an empty child of the selected change immediately", choose: () => createChild(revision) },
      groupHeader("History"),
      { key: key("rebase"), name: "Rebase", description: "Choose source, destination, scope and preview in a form", choose: () => openHistory(revision, "rebase", false) },
      { key: key(), name: "Rebase with descendants", description: "Move the selected change and its descendants", choose: () => openHistory(revision, "rebase", true) },
      { key: key("squash"), name: "Squash", description: "Choose destination, files and description in a form", choose: () => openHistory(revision, "squash") },
      { key: key(), name: "Squash in diff editor", description: "Choose a destination, then files or hunks in JJ's configured diff editor", choose: () => destination("Squash in diff editor into", revision, destination => editInteractively({ kind: "squash", revision, destination })) },
      { key: key("split"), name: "Split (choose files)", description: "Put selected files in a first change", choose: () => splitChange(revision) },
      { key: key(), name: "Split in diff editor", description: "Choose files or hunks in JJ's configured diff editor", choose: () => editInteractively({ kind: "split", revision }) },
      { key: key("absorb"), name: "Absorb into ancestors", description: "Preview automatic fixups into mutable ancestors", choose: () => confirm({ kind: "absorb", revision }) },
      { key: key("abandon"), name: "Abandon", description: "Remove the selected change and rebase its descendants", choose: () => confirm({ kind: "abandon", revision }) },
      ...(revision.conflict ? [{ key: key(), name: "Resolve conflicts", description: "Open JJ's configured merge tool for this change", choose: () => editInteractively({ kind: "resolve", revision }) }] : []),
      groupHeader("Bookmarks & remotes"),
      { key: key("setBookmark"), name: "Set bookmark", description: "Create a bookmark on the selected change, or move an existing one here", choose: () => editBookmark(revision) },
      { key: key("publish"), name: "Publish change", description: "Push under this change's bookmark, advance the nearest one, or name a new one", choose: () => showGit(revision, "publish") },
      { key: key("git"), name: "Git", description: "Push the selected change, fetch, sync its stack with trunk, or browse remotes", choose: () => showGit(revision) },
      groupHeader("Inspect"),
      { key: key("files"), name: "Browse changed files", description: "Preview one file at a time", choose: () => browseFiles(revision) },
      { key: key(), name: "Open in Hunk", description: "Review the selected change in the external Hunk viewer", choose: () => openExternal("Hunk", () => repository.openHunk(revision)) },
      { key: key("evolution"), name: "Change evolution", description: "Browse previous versions and their rewrite diffs", choose: () => showEvolution(revision) },
      groupHeader("Repository"),
      { key: key("status"), name: "Working-copy status", description: "Show jj status in the preview", choose: () => { closePrompt(); showStatus(); } },
      { key: key("undo"), name: "Undo", description: "Preview undo of the latest operation", choose: undo },
      { key: key("loadMore"), name: "Load more revisions", description: "Load 200 more revisions, keeping selection", choose: () => { closePrompt(); void run("Loading more history…", loadMoreHistory); } },
    ];
    pick("Actions", choices, { attach: () => {
      pickerSearch = new ListSearch(renderer, "action-search", { moveDown: () => moveChoice(1), moveUp: () => moveChoice(-1), focus: () => chooser.focus() }, choices, matchingChoices, matches => {
        showChoices(matches);
        overlay.report(matches.length ? "" : "No matching actions. Edit the filter or press Escape to clear it.");
      }, "Filter actions by name");
      pickerSearch.onActiveChange = paintShortcuts;
      overlay.fields.add(pickerSearch.field);
      overlay.keys = { ...overlay.keys, left: [[choose, "choose"], ["Enter", "select"], ["/", "filter"]] };
    } });
  }
  function describeExternally(revision: Revision) {
    openExternal("JJ's description editor", () => repository.editDescription(revision), true);
  }
  // `files` start ticked in the chooser, and `target` names them in its title ("2 selected").
  function splitChange(revision: Revision, preselected: string[] = [], target?: string) {
    chooseFiles(revision, target ? `Split files · ${target}` : "Split files", files => ask("First change description", "", description => pick("Second change description", [
      { name: "Keep original description", description: revision.description || "(no description)", choose: () => confirm({ kind: "split", revision, files, description, secondDescription: revision.description }) },
      { name: "Edit second description", description: "Enter a replacement description", choose: () => ask("Second change description", revision.description.trim().includes("\n") ? "" : revision.description.trim(), secondDescription => confirm({ kind: "split", revision, files, description, secondDescription })) },
    ])), preselected);
  }
  function showStatus() {
    setPreviewVisible(true);
    void previews.load({ target: "main", title: "Working-copy status", loading: "Loading status…",
      read: () => repository.status(), errorTitle: "Status error", key: "status" });
  }
  function buildHelp() {
    for (const child of helpBox.getChildren()) child.destroyRecursively();
    const sections = helpSections(tables);
    const column = Math.max(...sections.flatMap(section => section.rows.map(([key]) => key.length))) + 2;
    sections.forEach((section, index) => {
      helpBox.add(new TextRenderable(renderer, { id: `help-${index}`, content: section.title, fg: colors.accent, attributes: TextAttributes.BOLD | TextAttributes.UNDERLINE, flexShrink: 0, marginTop: index ? 1 : 0 }));
      for (const [key, text] of section.rows) {
        const row = new BoxRenderable(renderer, { flexDirection: "row", width: "100%", flexShrink: 0 });
        // Keys take the footer's colour and weight.
        row.add(new TextRenderable(renderer, { content: key, width: column, flexShrink: 0, fg: colors.accent, attributes: TextAttributes.BOLD }));
        row.add(new TextRenderable(renderer, { content: text, flexGrow: 1, width: 0, minWidth: 1, wrapMode: "word", flexShrink: 0, fg: colors.text }));
        helpBox.add(row);
      }
    });
    const source = presetLabel === "custom" ? "Keys: custom bindings from keybindings.json." : `Keys: ${presetLabel} preset.`;
    helpBox.add(new TextRenderable(renderer, { id: "help-footer", content: terminalText(`${source} Switch: --keys ${presetNames.join("|")}, JJ_EVOLVED_KEYS, keybindings.json\nCommands use your installed jj and its repository rules.`), fg: colors.muted, flexShrink: 0, marginTop: 1 }));
  }
  function showHelp() {
    helpReturn = prompt.kind === "files" ? prompt : null;
    activateOverlay(`Help · ${presetLabel} keys`, false);
    prompt = { kind: "help" };
    input.blur();
    promptField.visible = chooser.visible = false;
    comparison.setTrees(null);
    overlayText.visible = false;
    buildHelp();
    helpBox.visible = true;
    // The border title is the only heading; the preset and how to switch it end the reference. The help needs no box
    // of its own inside the overlay's.
    overlayPreview.title = "";
    overlayPreview.border = false;
    overlayPreview.scrollTo(0);
    overlay.context.visible = false;
  }
  // Help over the files view returns to it; from anywhere else it closes like any prompt.
  function closeHelp() {
    const files = helpReturn;
    helpReturn = null;
    if (!files) { closePrompt(); return; }
    overlay.visible = false;
    helpBox.visible = false;
    overlayText.visible = true;
    prompt = files;
    setFocus(focus);
    // A refresh that started before help opened may have redrawn the graph without the files.
    void followFiles(true).catch(error => report(errorText(error), true));
    scheduleFocusRefresh();
  }
  // A change cannot move onto itself, nor, with its descendants, onto one of them; the same holds for every boundary.
  function movesItself(state: Extract<Prompt, { kind: "inline" }>, destination: Revision) {
    const moving = state.action.kind === "rebase" && state.action.descendants ? state.action.scope : [state.source];
    return moving.some(revision => revision.commitId === destination.commitId);
  }
  function updateInlineHint() {
    if (prompt.kind !== "inline") return;
    const source = prompt.source;
    const destination = selected();
    const moving = prompt.action.kind === "rebase" && prompt.action.descendants ? prompt.action.scope : [prompt.source];
    const visible = new Set(revisions.map(revision => revision.commitId));
    const outside = moving.filter(revision => !visible.has(revision.commitId)).length;
    list.markSource(revisions.findIndex(revision => revision.commitId === source.commitId), new Set(moving.map(revision => revision.commitId)));
    const scope = prompt.action.kind === "rebase"
      ? `${prompt.action.descendants ? "[x]" : "[ ]"} include descendants (${prompt.action.scope.length} changes)${outside ? ` · ${outside} outside view` : ""}`
      : "All files · Keep destination description";
    // The cursor starts on the source, which cannot be its own destination, so the hint asks for one until it moves.
    const cursor = destination && !movesItself(prompt, destination) ? destination.changeId.slice(0, 8) : null;
    const rebase = prompt.action.kind === "rebase" ? prompt.action : null;
    const target = !rebase || rebase.target === "onto" ? cursor ?? "choose a destination"
      : rebase.target !== "between" ? `insert ${rebase.target} ${cursor ?? "(choose a revision)"}`
      : rebase.picking === "after" ? `after ${cursor ?? "(choose a revision)"}, then choose one to go before`
      : `after ${rebase.after ? rebase.after.changeId.slice(0, 8) : "?"}, before ${cursor ?? "(choose a revision)"}`;
    const mode = rebase ? ` · target: ${rebaseTargetName(rebase.target).toLowerCase()}` : "";
    inlineHint.content = terminalText(`${prompt.action.kind === "rebase" ? "Rebase" : "Squash"} from ● ${source.changeId.slice(0, 8)} → ${target}\n${scope}${mode}`);
    listBox.title = ` ${fitTitle(inlineTitle(prompt), paneWidth())} `;
  }
  function inlineTitle(state: Extract<Prompt, { kind: "inline" }>) {
    if (state.action.kind !== "rebase") return "Squash: choose destination";
    switch (state.action.target) {
      case "onto": return "Rebase: choose destination";
      case "before": case "after": return `Rebase: insert ${state.action.target}`;
      // The hint above the graph says which boundary this is, in full.
      case "between": return `Rebase between: ${state.action.picking}`;
    }
  }
  function startInline(source: Revision, kind: "rebase" | "squash") {
    if (kind === "squash") { resumeInline({ kind: "inline", source, action: { kind } }); return; }
    void run("Loading rebase scope…", async () => {
      const scope = await repository.rebaseScope(source);
      if (!stopped) resumeInline({ kind: "inline", source, action: { kind, descendants: false, scope, target: "onto", picking: "after", after: null, before: null } });
    }, true);
  }
  function resumeInline(state: Extract<Prompt, { kind: "inline" }>) {
    closePrompt();
    prompt = state;
    list.markSource(revisions.findIndex(revision => revision.commitId === state.source.commitId));
    inlineHint.visible = true;
    setMessage("");
    setFocus("list");
    updateInlineHint();
  }
  function onSelection() {
    if (!replacing && (prompt.kind === "browse" || prompt.kind === "inline")) {
      ++activity;
      updateInlineHint();
      updateSearchStatus();
      // Uncached diffs load at once for an isolated move and wait out a run of rapid moves.
      const now = performance.now();
      void loadPreview(now - lastSelection < 150 ? 75 : 0);
      lastSelection = now;
    }
  }
  function onFileSelection() {
    if (prompt.kind !== "files") return;
    ++activity;
    void loadFilePreview();
  }
  function onResize(width: number) {
    fitMessage();
    fitChoices();
    updateFilesTitle(width);
    paintPanes();
    // The graph's new height is known once layout runs; the cap follows then, before the frame paints.
    if (prompt.kind === "files") list.afterLayout(() => { if (prompt.kind === "files") fileList.setMaxRows(maxFileRows()); });
  }
  // The renderer picks its width method for the terminal, and can change it once the terminal's replies arrive. OpenTUI
  // measures its own text again; the strings the app cut or padded itself (titles, the status message, choices,
  // completion rows, the shortcut bar) are fitted again here, as after a resize. Overlays cut their own titles and rows again.
  let widthMethod = renderer.widthMethod;
  function onCapabilities() {
    if (renderer.widthMethod === widthMethod) return;
    widthMethod = renderer.widthMethod;
    onResize(renderer.width);
    if (prompt.kind === "revset" || prompt.kind === "bookmark") renderCompletions();
  }
  // Arrow keys always move; the bound up/down keys move too.
  function moveKey(key: KeyEvent): -1 | 0 | 1 {
    return key.name === "down" || keyAction === "down" ? 1 : key.name === "up" || keyAction === "up" ? -1 : 0;
  }
  function scrollPage(key: KeyEvent, pane: ScrollBoxRenderable) {
    pane.scrollBy((key.name === "pageup" ? -1 : 1) * Math.max(1, pane.height - 3));
  }
  type KeyHandlers = { [K in Prompt["kind"]]: (key: KeyEvent, state: Extract<Prompt, { kind: K }>) => void };
  const keyHandlers: KeyHandlers = {
    browse: browseKey, files: filesKey, inline: inlineKey, search: searchKey, theme: themeKey, help: helpKey,
    form: (key, state) => {
      if (key.name === "return" && heldEnter && state.form.applies) { heldBack = true; key.preventDefault(); return; }
      if (state.form.handleKey(key, keyAction) === "close") closeToBase();
    },
    picker: pickerKey, describe: describeKey, confirm: confirmKey, revset: completionKey, bookmark: completionKey, text: dialogKey,
  };
  function onKey(key: KeyEvent) {
    if (stopped) return;
    ++activity;
    noteInput();
    list.cancelDrag();
    if (key.ctrl && key.name === "c") { key.preventDefault(); stop(); renderer.destroy(); return; }
    if (key.name === "escape" && repository.networkActive) { key.preventDefault(); repository.cancelNetwork(); report("Cancelling…"); return; }
    if (key.name === "return") {
      const now = performance.now();
      heldEnter = !!key.repeated || now - reviewShown < reviewPause || now - lastEnter < reviewPause * (heldBack ? 0.3 : 1.6);
      lastEnter = now;
      heldBack = false;
    }
    keyAction = undefined;
    const scope = keyScope();
    if (scope) {
      const result = sequence.feed(tables[scope], scopeActions[scope], key, prompt);
      // A key that starts or breaks a sequence goes nowhere else, so a prefix never runs an action of its own.
      if (result.kind !== "action" && result.kind !== "none") {
        key.preventDefault();
        const typed = bindingLabel(result.keys.join(" "));
        if (result.kind === "cancelled") report(`Cancelled ${typed}.`);
        else if (result.kind === "unbound") report(`${typed} is not bound.`, true);
        paintShortcuts();
        return;
      }
      if (result.kind === "action") keyAction = result.action;
    } else sequence.cancel();
    (keyHandlers[prompt.kind] as (key: KeyEvent, state: Prompt) => void)(key, prompt);
    if (!stopped) paintShortcuts();
  }
  /** Where the current prompt's keys are looked up, or null while text is typed into a search field or keys are fixed. */
  function keyScope(): Scope | null {
    switch (prompt.kind) {
      case "browse": return "revisions";
      case "files": return prompt.typing === null ? "files" : null;
      case "inline": return "destination";
      case "picker": return pickerSearch?.active ? null : "menu";
      case "theme": case "help": return "menu";
      case "form": return prompt.form.typing ? null : "menu";
      case "revset": case "bookmark": case "describe": case "text": case "search": return "prompt";
      case "confirm": return null;
    }
  }
  function searchKey(key: KeyEvent) {
    if (key.name === "escape") { key.preventDefault(); void finishSearch(true); }
    else if (key.name === "return") { key.preventDefault(); void finishSearch(false).catch(error => report(errorText(error), true)); }
  }
  function themeKey(key: KeyEvent, state: Extract<Prompt, { kind: "theme" }>) {
    key.preventDefault();
    if (isBusy()) return;
    const move = moveKey(key);
    if (key.name === "escape") {
      applyTheme(state.original);
      closePrompt();
    } else if (move > 0) chooser.moveDown();
    else if (move < 0) chooser.moveUp();
    else if (key.name === "return") void keepTheme();
  }
  function helpKey(key: KeyEvent) {
    key.preventDefault();
    const move = moveKey(key);
    if (key.name === "escape" || keyAction === "help") closeHelp();
    else if (move) overlayPreview.scrollBy(move);
    else if (key.name === "pageup" || key.name === "pagedown") scrollPage(key, overlayPreview);
  }
  function filesKey(key: KeyEvent, state: Extract<Prompt, { kind: "files" }>) {
    // While the filter is typed, the field takes every key but Enter and Escape.
    if (state.typing !== null) {
      if (key.name === "escape" || key.name === "return") { key.preventDefault(); finishFileFilter(state, key.name === "escape"); }
      return;
    }
    const action = keyAction;
    if (action === "togglePreview") { key.preventDefault(); setPreviewVisible(!preview.visible); return; }
    if (key.name === "escape" || action === "back" || action === "files") {
      key.preventDefault();
      // The first press clears a filter, showing every file again with its selection; the next collapses.
      if (fileList.filter) { fileList.setFilter(""); updateFileFilterStatus(); return; }
      if (!isBusy()) closeFiles();
      return;
    }
    if (action === "selectFile") { key.preventDefault(); if (fileList.selectedFile) fileList.toggleMark(); else report("No file to select."); return; }
    if (action === "clearSelection") {
      key.preventDefault();
      const count = fileList.clearMarks();
      report(count ? `Unselected ${count} ${count === 1 ? "file" : "files"}.` : "No files are selected.");
      return;
    }
    if (action === "filterFiles") { key.preventDefault(); beginFileFilter(state); return; }
    if (action === "fileHistory") { key.preventDefault(); if (!isBusy()) showFileHistory(state); return; }
    if (action === "split" || action === "squash" || action === "absorb" || action === "restoreFiles" || action === "fileActions") {
      key.preventDefault();
      if (isBusy()) return;
      const target = fileTargets();
      if (!target) return;
      if (action === "fileActions") fileActions(target.revision, target.targets, target.back);
      else if (action === "restoreFiles") restoreFiles(target.revision, target.targets, target.back, false);
      else fileAction(action, false, target.revision, target.targets, target.back);
      return;
    }
    if (action === "quit") { key.preventDefault(); stop(); renderer.destroy(); return; }
    if (action === "help") { key.preventDefault(); showHelp(); return; }
    if (action === "focus" || key.name === "return") {
      key.preventDefault();
      if (key.name === "return" && !preview.visible) setPreviewVisible(true);
      setFocus(action === "focus" && focus === "preview" ? "list" : "preview");
      return;
    }
    if (action === "down" || action === "up") {
      key.preventDefault();
      const direction = action === "up" ? -1 : 1;
      if (focus === "preview") preview.scrollBy(direction);
      else if (direction < 0) fileList.moveUp(); else fileList.moveDown();
      return;
    }
    if (action === "pageUp" || action === "pageDown" || action === "previewHalfUp" || action === "previewHalfDown" || action === "previewUp" || action === "previewDown") {
      key.preventDefault();
      const direction = action === "pageUp" || action === "previewHalfUp" || action === "previewUp" ? -1 : 1;
      preview.scrollBy(direction * (action === "previewUp" || action === "previewDown" ? 1 : action === "pageUp" || action === "pageDown" ? Math.max(1, preview.height - 3) : Math.max(1, Math.floor((preview.height - 2) / 2))));
    }
  }
  function inlineKey(key: KeyEvent, state: Extract<Prompt, { kind: "inline" }>) {
    key.preventDefault();
    const action = keyAction;
    if (action === "togglePreview") { setPreviewVisible(!preview.visible); return; }
    if (isBusy()) return;
    if (key.name === "escape" && state.action.kind === "rebase" && state.action.picking === "before") {
      // Back to the first boundary of a between rebase, keeping the second for when it is picked again.
      const rebase = state.action;
      rebase.picking = "after";
      updateInlineHint();
      if (rebase.after) { const after = rebase.after; void run("Loading destination…", async () => { await navigate(after); updateInlineHint(); }, true); }
    }
    else if (key.name === "escape") { closePrompt(); report("Cancelled."); void loadPreview(); }
    else if (action === "loadMore") void run("Loading more history…", loadMoreHistory);
    else if (action === "search") {
      destination("Choose destination", state.source, target => {
        resumeInline(state);
        void run("Loading destination…", async () => { await navigate(target); updateInlineHint(); }, true);
      }, true);
    }
    else if (action === "down") list.moveDown();
    else if (action === "up") list.moveUp();
    else if (action === "pageUp" || action === "pageDown") preview.scrollBy((action === "pageUp" ? -1 : 1) * Math.max(1, preview.height - 3));
    else if (action === "rebaseScope" && state.action.kind === "rebase") {
      state.action.descendants = !state.action.descendants;
      updateInlineHint();
    } else if (action === "rebaseTarget" && state.action.kind === "rebase") {
      // The scope and any boundary already chosen stay; a between rebase starts again from its first boundary.
      state.action.target = rebaseTargets[(rebaseTargets.indexOf(state.action.target) + 1) % rebaseTargets.length]!;
      state.action.picking = "after";
      updateInlineHint();
    } else if (key.name === "return") {
      const destination = selected();
      if (!destination || movesItself(state, destination)) { report("Choose another destination.", true); return; }
      if (state.action.kind === "squash") { confirm({ kind: "squash", revision: state.source, destination, files: [], description: destination.description }); return; }
      const rebase = state.action;
      if (rebase.target !== "between") {
        confirm({ kind: "rebase", revision: state.source, destination, descendants: rebase.descendants, ...(rebase.target === "onto" ? {} : { target: rebase.target }) });
        return;
      }
      if (rebase.picking === "after") {
        rebase.after = destination;
        rebase.picking = "before";
        setMessage("");
        updateInlineHint();
        // A second boundary chosen before stays chosen, so correcting the first goes straight back to it.
        if (rebase.before) { const before = rebase.before; void run("Loading destination…", async () => { await navigate(before); updateInlineHint(); }, true); }
        return;
      }
      rebase.before = destination;
      confirm({ kind: "rebase", revision: state.source, destination: rebase.after!, insertBefore: destination, descendants: rebase.descendants, target: "between" });
    }
  }
  /** Keys shared by the overlay dialogs: Esc goes back, PgDn/PgUp scroll the preview, Enter submits. */
  function dialogKey(key: KeyEvent) {
    if (isBusy()) { key.preventDefault(); return; }
    if (key.name === "escape") { key.preventDefault(); goBack(); }
    else if (key.name === "pageup" || key.name === "pagedown") { key.preventDefault(); scrollPage(key, overlayPreview); }
    else if (key.name === "return") { key.preventDefault(); void submit(); }
  }
  function completionKey(key: KeyEvent) {
    if (prompt.kind === "revset" && revsetPrefilled && !isBusy()) {
      // One printable character, an emoji included; Backspace and Delete edit the revset instead.
      const typed = [...key.sequence].length === 1 && key.sequence >= " " && key.sequence !== "\x7f"
        && !key.ctrl && !key.meta && key.name !== "backspace" && key.name !== "delete";
      if (typed) input.value = "";
      if (typed || !["return", "escape", "tab", "up", "down"].includes(key.name)) editRevset();
    }
    const backwards = key.name === "up" || keyAction === "previousCompletion" || (key.name === "tab" && key.shift);
    const forwards = key.name === "down" || keyAction === "nextCompletion";
    if (!isBusy() && (backwards || forwards)) { key.preventDefault(); completeRevset(backwards); }
    else dialogKey(key);
  }
  function confirmKey(key: KeyEvent, state: Extract<Prompt, { kind: "confirm" }>) {
    if (key.name === "return" && heldEnter) { heldBack = true; key.preventDefault(); }
    else if (!isBusy() && key.name === "escape" && state.back) { key.preventDefault(); state.back(); void loadPreview(); }
    else if (!isBusy() && key.name === "escape" && state.extras.cancelled) { key.preventDefault(); goBack(); report(state.extras.cancelled); }
    else if (!isBusy() && key.name === "p") { key.preventDefault(); confirm(state.action); }
    else if (!isBusy() && state.extras.option && !key.ctrl && !key.meta && key.sequence === state.extras.option.key) { key.preventDefault(); state.extras.option.choose(); }
    else dialogKey(key);
  }
  function chooseSelected() {
    if (prompt.kind !== "picker") return;
    const choice = prompt.choices[chooser.getSelectedIndex()];
    if (choice && !choice.header) choice.choose();
  }
  function pickerKey(key: KeyEvent, state: Extract<Prompt, { kind: "picker" }>) {
    if (!isBusy() && pickerSearch?.handleKey(key)) return;
    key.preventDefault();
    if (isBusy()) return;
    const move = moveKey(key);
    // A notice has nothing to choose, so Enter dismisses it like Escape.
    if (key.name === "escape" || keyAction === "back" || (key.name === "return" && !state.all.length)) goBack();
    else if (key.name === "pageup" || key.name === "pagedown") scrollPage(key, overlayPreview);
    else if (move) moveChoice(move);
    else if (key.name === "return") chooseSelected();
    else if (!key.ctrl && !key.meta) state.choices.find(choice => choice.hotkey && choice.key === key.sequence)?.choose();
  }
  function describeKey(key: KeyEvent, state: Extract<Prompt, { kind: "describe" }>) {
    if (isBusy()) { key.preventDefault(); return; }
    if (state.discard && key.name !== "escape") { state.discard = false; overlay.report(""); }
    if (key.name === "escape" && !state.discard && descriptionInput.plainText !== state.original) { key.preventDefault(); state.discard = true; report(`Unsaved changes. Esc again discards${tables.prompt.saveDescription.length ? `, ${promptKey("saveDescription")} saves` : ""}.`, true); }
    else if (key.name === "escape") { key.preventDefault(); goBack(); }
    else if (key.name === "return") { key.preventDefault(); descriptionInput.newLine(); }
    else if (keyAction === "saveDescription" && !key.shift) { key.preventDefault(); void submit(); }
  }
  function browseKey(key: KeyEvent) {
    const action = keyAction;
    if (action === "togglePreview") { key.preventDefault(); setPreviewVisible(!preview.visible); return; }
    if (key.name === "escape" && previewTitle === "Last error") { key.preventDefault(); void loadPreview(); return; }
    if (!action) return;
    if (action === "quit") { key.preventDefault(); stop(); renderer.destroy(); return; }
    if (action === "focus") { key.preventDefault(); setFocus(focus === "list" ? "preview" : "list"); return; }
    if (["down", "up", "pageUp", "pageDown"].includes(action)) {
      key.preventDefault();
      const direction = action === "up" || action === "pageUp" ? -1 : 1;
      if (action === "pageUp" || action === "pageDown") preview.scrollBy(direction * Math.max(1, preview.height - 3));
      else if (focus === "preview") preview.scrollBy(direction);
      else if (direction < 0) list.moveUp(); else list.moveDown();
      return;
    }
    if (["previewUp", "previewDown", "previewHalfUp", "previewHalfDown"].includes(action)) {
      key.preventDefault();
      const direction = action === "previewUp" || action === "previewHalfUp" ? -1 : 1;
      preview.scrollBy(direction * (action === "previewUp" || action === "previewDown" ? 1 : Math.max(1, Math.floor((preview.height - 2) / 2))));
      return;
    }
    if (action === "help") { key.preventDefault(); showHelp(); return; }
    if (action === "lastError") {
      key.preventDefault();
      if (!lastError) { report("No error has been reported."); return; }
      setPreviewVisible(true);
      show(`${lastError}\n\nEsc or ${actionKeys("diff")} returns to the diff.`, "Last error");
      return;
    }
    if (action === "status") { key.preventDefault(); showStatus(); return; }
    if (isBusy()) return;
    if (action === "loadMore") { key.preventDefault(); void run("Loading more history…", loadMoreHistory); return; }
    if (action === "search") { key.preventDefault(); beginSearch(); return; }
    if (action === "nextMatch" || action === "previousMatch") { key.preventDefault(); nextMatch(action === "nextMatch" ? 1 : -1); return; }
    if (action === "return") {
      key.preventDefault();
      if (returnPoint) { const view = returnPoint; returnPoint = null; displayView(view); void loadPreview(); scheduleFocusRefresh(); }
      else if (revsetReturns.length) leaveFileHistory();
      return;
    }
    if (action === "clearSearch") { key.preventDefault(); search = { query: "", matches: [] }; updateSearchStatus(); if (statusShown() || previewTitle === "Last error") void loadPreview(); return; }
    if (["workingCopy", "parent", "child"].includes(action)) {
      key.preventDefault(); jump(action === "workingCopy" ? "working copy" : action === "parent" ? "parent" : "child"); return;
    }
    if (action === "theme") { key.preventDefault(); pickTheme(); return; }
    if (action === "rebase" || action === "squash") {
      key.preventDefault();
      const revision = selected();
      if (revision) startInline(revision, action === "rebase" ? "rebase" : "squash");
      return;
    }
    if (action === "actions") { key.preventDefault(); const revision = selected(); if (revision) actions(revision); return; }
    if (action === "bookmarks") { key.preventDefault(); showBookmarks(); return; }
    if (action === "setBookmark") { key.preventDefault(); const revision = selected(); if (revision) editBookmark(revision); return; }
    if (action === "git") { key.preventDefault(); showGit(selected()); return; }
    if (action === "publish") { key.preventDefault(); const revision = selected(); if (revision) showGit(revision, "publish"); return; }
    if (action === "operations") { key.preventDefault(); showOperations(); return; }
    if (action === "undo") { key.preventDefault(); undo(); return; }
    if (action === "files") { key.preventDefault(); const revision = selected(); if (revision) browseFiles(revision); return; }
    if (action === "absorb" || action === "abandon" || action === "split" || action === "describeExternal" || action === "evolution") {
      key.preventDefault();
      const revision = selected();
      if (!revision) { report("Select a revision first.", true); return; }
      if (action === "absorb") confirm({ kind: "absorb", revision });
      else if (action === "abandon") confirm({ kind: "abandon", revision });
      else if (action === "split") splitChange(revision);
      else if (action === "describeExternal") describeExternally(revision);
      else showEvolution(revision);
      return;
    }
    if (action === "diff") { key.preventDefault(); setPreviewVisible(true); void loadPreview(); return; }
    if (action === "refresh") { key.preventDefault(); repository.clearDiffs(); void run(null, () => refresh()); }
    else if (action === "filter") { key.preventDefault(); openPrompt({ kind: "revset" }, "Revset", revset); }
    else if (action === "describe" || action === "new" || action === "edit") {
      key.preventDefault();
      const revision = selected();
      if (!revision) { report("Select a revision first.", true); return; }
      if (action === "describe") { describe(revision); return; }
      if (action === "new") { createChild(revision); return; }
      applyNow({ kind: "edit", revision }, "Switching working copy…");
    }
  }
  function stop() {
    if (stopped) return;
    stopped = true;
    repository.onNetworkChange = null;
    // jj runs detached from the terminal, so a fetch or push still running would outlive the app.
    repository.cancelNetwork();
    renderer.off("palette", applyTerminalColors);
    clearInterval(refreshTimer);
    clearTimeout(searchTimer);
    ++searchRequest;
    if (prompt.kind === "form") prompt.form.dispose();
    pickerSearch?.dispose();
    previews.dispose();
    review.dispose();
    renderer.off("focus", onTerminalFocus);
    renderer.off("resize", onResize);
    renderer.off("capabilities", onCapabilities);
    renderer.keyInput.off("keypress", onKey);
    list.off("selectionChanged", onSelection);
    fileList.off("selectionChanged", onFileSelection);
    chooser.off("selectionChanged", previewChoice);
    app.destroyRecursively();
  }
  // A paste is not a key, so it replaces a pre-filled revset here, as typing does.
  input.on("input", () => {
    if (revsetPrefilled && input.value !== revsetOpened) {
      editRevset();
      if (input.value.startsWith(revsetOpened)) input.value = input.value.slice(revsetOpened.length);
    }
    updateCompletions();
  });
  input.onCursorChange = updateCompletions;
  bookmarkInput.on("input", updateCompletions);
  bookmarkInput.onCursorChange = updateCompletions;
  searchInput.on("input", queueSearch);
  fileFilterInput.on("input", onFileFilterInput);
  list.canDrag = () => !stopped && !isBusy() && prompt.kind === "browse";
  list.onRebaseDrop = (revision, destination) => confirm({ kind: "rebase", revision, destination, descendants: false });
  list.onBookmarkDrop = (name, revision) => confirm({ kind: "bookmark-move", name, revision });
  let heldMessage: [string, boolean] | null = null;
  list.onDragHint = text => {
    if (text) { heldMessage ??= [shown, shownError]; report(text); }
    else if (heldMessage) { setMessage(...heldMessage); heldMessage = null; }
  };
  app.onMouse = event => { ++activity; noteInput(); list.handleDragMouse(event); };
  renderer.on("focus", onTerminalFocus);
  renderer.on("resize", onResize);
  renderer.on("capabilities", onCapabilities);
  renderer.keyInput.on("keypress", onKey);
  list.on("selectionChanged", onSelection);
  fileList.on("selectionChanged", onFileSelection);
  chooser.on("selectionChanged", previewChoice);
  return { start: async () => {
    setFocus("list");
    // Palette events arrive when the terminal switches between light and dark. The startup palette is applied
    // from the result, because the renderer may already have cached it and a cached palette emits no event.
    renderer.on("palette", applyTerminalColors);
    void renderer.getPalette().then(detected => { if (!stopped) applyTerminalColors(detected); }).catch(() => {});
    historySaved = historyStore.load().then(entries => { revsetHistory = entries; }).catch(error => report(`Couldn't read revset history: ${errorText(error)}`, true));
    await run("Loading history…", async () => { defaultRevset = await repository.logRevset(); await refresh(defaultRevset); });
    const snapshotInterval = options.snapshotIntervalMs ?? 30_000;
    const poll = () => { void checkForUpdates({ snapshot: snapshotRequested || Date.now() - lastSnapshot >= snapshotInterval }); };
    if (!stopped && refreshInterval > 0) { refreshTimer = setInterval(poll, refreshInterval); refreshTimer.unref(); }
  }, stop, checkForUpdates,
  // Silent refreshes leave no message to wait for, so tests wait here instead, including for a focus refresh queued as a microtask.
  async settled() { do { await Promise.resolve(); await running; } while (running); } };
}
