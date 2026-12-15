# JJ Evolved desktop

Open a Jujutsu workspace, select a revision on the left, and inspect its changes on the right. The desktop client uses Rust and [Rune](https://github.com/anomalyco/rune) for the window, drawing, input, and accessibility. It shares repository operations with the [terminal client](../README.md).

**[Build or install a test package](PACKAGING.md)** for Linux x64 (AppImage, Debian package or portable archive), Apple Silicon macOS or Windows x64. The packages include jj 0.47.1 and the repository service. The standalone app needs neither Bun nor a system jj installation. The macOS package is ad-hoc signed; the Linux and Windows packages are unsigned.

## Run from source

Use Git, rustup, Bun 1.4.2, and jj 0.47.1 on `PATH`. On Ubuntu, install `build-essential pkg-config libwayland-dev libxkbcommon-dev libxkbcommon-x11-0 libvulkan1` and a Vulkan driver. Install Xcode command line tools on macOS or the MSVC C++ build tools and Windows SDK on Windows. Run these commands at the repository root:

```sh
rustup toolchain install
bun install --frozen-lockfile
cargo run --locked --manifest-path desktop/Cargo.toml
```

Choose **Open folder** or enter a workspace path. The switcher uses full paths literally, including trailing spaces, and gives them priority over partial matches. Opening a subdirectory of an existing workspace returns to its tab, preserving any draft. To start with multiple tabs, append `-- --repo /path/to/first --repo /path/to/second` to the Cargo command.

For a disposable workspace, run `bun desktop/fixtures.ts` and open the printed `atlas` path. This command leaves the temporary directory in place for interactive testing. Add `--large 10000` to generate another 10,000 revisions (requires Git). The automated tests clean up their own workspaces.

## Try a history rewrite

1. In Atlas, select **Trim suggestions on mobile**, press `r`, then select **Show more results on the map**. Press Enter. The proposed graph shows a new conflict because both revisions changed the same line. Press Escape twice to return to the original selection.
2. Select **Document the place schema**, press `r`, then Tab to include descendants. Select the `main` bookmark and press Enter. Compare where the two highlighted revisions land. **Show details** lists the scope. Apply with **Mod+Enter** or go back with Escape.
3. Press `u` to review the inverse of the latest JJ operation. Check what it changes before applying: the latest operation can come from another client.

**New** and **Edit** run immediately after validation. Edit makes the selection the working copy. **Describe** saves only on request. History rewrites, file operations, bookmark updates, and Git commands have a review step. A review is valid for one application. If the repository changes, refresh and prepare a new review. External editors use their own save or cancel workflow.

## Controls

**Mod** is Command on macOS and Control on Windows and Linux. Press `?` for the shortcut sheet or Space to search actions.

| Task | Shortcut |
| --- | --- |
| Open folder / switch workspace or enter a path / close tab | Mod+O / Mod+K / Mod+W |
| Next / previous tab | Ctrl+Tab / Ctrl+Shift+Tab |
| Refresh / load 200 more revisions | Mod+R / Mod+L |
| Move down / up, jump to working copy | `j` / `k` or arrows, `@` |
| Parent / child / go back to the previous location | `[` / `]` / Alt+← |
| Find revision / next match / previous match | `/` or Mod+F / `'` / `"` |
| Filter history by revset | Shift+L |
| Inspect files / return to history | → / ← |
| Expand inspector / hide or show inspector / scroll diff | `d` / `p` / Page Up, Page Down |
| Scroll diff half a page up / down | Ctrl+U / Ctrl+D |
| New child / edit / describe | `n` / `e` / Enter |
| Rebase / change scope / cycle onto, before, after, between | `r` / Tab / `m` |
| Squash / abandon / undo | Shift+S / `a` / `u` |
| Split revision / absorb into ancestors | `s` / Shift+A |
| Bookmarks / set bookmark / Git | `b` / Shift+B / `g` |
| Operation history / change evolution / working-copy status | `o` / `v` / `w` |
| Describe with an external editor / show last error | Shift+D / Mod+E |
| Choose theme / search actions | `t` / Mod+P |
| Save description or apply a reviewed operation / go back | Mod+Enter / Escape |

Drag the vertical divider to resize history or double-click to reset it. Drag the handle below the file list to change its height. Click a file to isolate its patch, or **All files** to return. Switch between **Unified** and **Split**, and toggle wrapping in the diff toolbar. With the diff focused, `j` and `k` move between hunks and `[` and `]` between files. Escape returns keyboard control to the workspace.

Search covers the whole active revset, including unloaded rows. The picker returns the first 200 matches; refine the query to narrow a long list. Selecting a distant match brings it and its parents into the graph without loading every intervening revision. Destination search covers `all()` and accepts JJ expressions such as `parents(@-)`. Shift+L filters the graph. Tab or ↑/↓ cycles through functions, aliases, bookmarks, tags, and recent revsets for this workspace. Press Enter to apply. Clear the filter to restore JJ's configured `revsets.log`. A dotted edge indicates ancestry outside the drawn graph, including edges that exceed the seven available tracks.

### Work with files

Click a checkbox or press Space in the file list to select a path. Shift-click to select a range, `c` to clear checkmarks, `/` to filter paths, and `m` or right-click for actions. Checked paths remain selected even when filtered out. With no checkmarks, the highlighted file is the target. Shift+H shows history for its exact path across branches. Alt+← restores the previous graph, highlight, filter, and checkmarks.

- `s` splits a revision. Check the files for the first change; the rest go into the second. Tab between the list and both descriptions, then Mod+Enter to preview. **Split** in the diff toolbar only changes the layout.
- Shift+S squashes into another revision. From the graph, all files move by default. From the file list, the targeted paths are preselected. Review the resulting description and graph.
- Shift+A absorbs eligible edits into mutable ancestors. The preview identifies recipients, highlights partially moved files, and warns about new conflicts. **Show details** includes the full projected patch.
- `r` in the file list restores paths from the parent. Choose **Restore from another revision** in file actions to pick a source instead.

### Bookmarks and Git

Shift+B creates a bookmark or moves an existing one to the highlighted revision. You can also drag a local bookmark onto another row. In **Bookmarks**, filter with `/`, select a name, and press Enter for move, rename, delete, tracking, push, and conflict choices. Tracked deletion lets you choose whether to also push the deletion.

Press `g` for Git, then `p` to publish, `n` for another name, `f` to fetch, `F` to fetch all remotes, `r` to choose a remote, or `s` to sync with trunk. Sync reviews the fetch first, then checks the updated `trunk()` and offers a separate rebase review. Cancelling the rebase keeps the fetch. Escape interrupts an active network request; check the report for partial effects. Remote workflows use the system Git installation and its configured authentication.

### Recover and inspect

`o` lists JJ operations; `v` shows versions of one change and what each rewrite introduced. Navigate with `j`/`k`, Tab into details, and use Mod+L for older entries. Press `r` in operation history to review restoring that state. Mod+E reopens the most recent error for the current tab.

For unresolved merges, **Conflicts vs first parent** shows conflicted paths relative to that parent. **Show changes** returns to JJ's ordinary diff against the auto-merged parents, which can be empty. **Resolve…** launches JJ's merge tool.

### External tools

Use graphical tools that wait until editing finishes. Configure `ui.editor` for descriptions, `ui.diff-editor` for interactive split and squash, and `ui.merge-editor` for conflicts. Interactive operations can also require the description editor. The desktop service has no terminal for JJ's built-in interactive tools.

While an editor is open you can switch tabs. Finish in the editor, or press Escape in the waiting tab or click **Stop operation** to interrupt JJ and its child processes. This can discard unsaved edits in the editor. The app reloads the workspace before you continue. **Open in Hunk** launches a separately installed `hunk` in a new terminal and leaves the tab available.

### Preferences

While browsing, the active workspace checks for JJ operations every two seconds and snapshots working-copy edits every 30 seconds. These checks pause when the window loses focus and resume with a fresh snapshot when focus returns.

Recent paths and revsets, theme choice, and history width are stored in:

- macOS: `~/Library/Application Support/jj-evolved/desktop.json`
- Windows: `%APPDATA%\jj-evolved\desktop.json`
- Linux: `$XDG_CONFIG_HOME/jj-evolved/desktop.json` (default `~/.config/jj-evolved/desktop.json`)

Set `JJ_EVOLVED_DESKTOP_CONFIG` to a directory to use `preferences.json` there, or to an empty string to disable persistence during tests. When multiple instances save, the app combines recent paths and revsets and preserves unrelated settings. It preserves a file it cannot read or parse. Click the **Settings** warning for details, correct the file, and restart to reload it. Choose System, Dark, Light, Gruvbox Dark, Tokyo Night, Catppuccin Mocha, or Vesper with `t`.

Place `keybindings.json` next to the preferences file and restart the app. Use the [terminal binding vocabulary](../src/ui/keybindings.ts), including `jjui` (default) and `legacy` presets, global and scoped overrides, and sequences of up to three keys. A pending sequence expires after one second of inactivity. `JJ_EVOLVED_KEYS` overrides the file's preset. Native navigation keys and desktop Mod shortcuts take precedence. Invalid configuration falls back to defaults; open `?` for the error and active bindings.

```json
{
  "preset": "jjui",
  "bindings": { "publish": ["x p"] },
  "scopes": { "files": { "fileHistory": ["x h"] } }
}
```

## Implementation and verification

- [Workspace state](src/workspace.rs) owns the selection, draft, and pending requests for each tab. A [Rust worker](src/bridge.rs) uses private JSON lines over pipes to a [repository service](bridge.ts), built with `bun build --compile` for distribution. In a development checkout it starts `bun desktop/bridge.ts`. Replies are matched by request ID. Superseded diffs are cancelled and writes are never automatically replayed.
- [Graph lanes](src/lanes.rs) connect exact parent commit IDs from structured JJ records. The [history list](src/graph.rs), file lists, search results, and [Rune Kit diff](src/inspector.rs) render visible rows. Patch parsing runs off the UI thread. Search streams matches from JJ at the displayed operation and cancels superseded queries.
- The shared [Repository](../src/repository/repository.ts) validates revisions and prepares mutations. Rebase and squash [project a detached JJ operation](../src/repository/projected-tree.ts) and compare the two histories. Graph context is limited to 40 rows per side and includes the source and destination boundaries when present. Rebase details list up to 200 revisions per group; movement and conflict counts use the wider affected scope. The service retains the prepared action and checks the operation again before applying. Opening or refreshing a workspace can snapshot edits just like `jj status`.
- [File actions](src/files.rs), [bookmarks and Git](src/refs.rs), [history](src/timeline.rs) and [revsets](src/revsets.rs) use the same per-tab service. [External tool launches](external.ts) keep tool output separate from the service protocol.

```sh
bun run typecheck
bun run check:architecture
bun test desktop
cargo fmt --manifest-path desktop/Cargo.toml --check
cargo test --locked --manifest-path desktop/Cargo.toml
cargo clippy --locked --all-targets --manifest-path desktop/Cargo.toml -- -D warnings
cargo build --locked --manifest-path desktop/Cargo.toml
bun desktop/e2e.ts
```

The Rust tests drive Rune without a window. Repository tests need jj 0.47+; the Rust fixture tests skip when it is missing or too old. The end-to-end suite drives the debug binary using Rune's renderer and records input scripts, element trees, PNGs, and JJ operation and graph snapshots in `artifacts/desktop/run-*/`. It needs a working graphics backend; [Linux CI](../.github/workflows/desktop.yml) uses Mesa software Vulkan. Run `bun test` for the full shared and terminal suite.
