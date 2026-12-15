# jj-evolved

Two keyboard-driven clients for [Jujutsu](https://jj-vcs.dev/). Browse your revision graph, review diffs, and reshape a stack with previews of the resulting history.

- **[Native desktop](desktop/README.md)** — Rust and [Rune](https://github.com/anomalyco/rune), with repository tabs, a visual graph, unified and split diffs, file actions, bookmark and Git workflows, operation history, and side-by-side rewrite previews. [Linux, macOS and Windows test packages](desktop/PACKAGING.md) bundle jj.
- **Terminal** — TypeScript, [Bun](https://bun.sh/), and [OpenTUI](https://github.com/anomalyco/opentui). The guide below covers the terminal client. It runs independently of the desktop build.

![The revision graph with the login change selected. The diff in nav.js shows guests a login link instead of an account link.](docs/images/login-diff.png)

## Why jj-evolved?

Choosing a JJ client is largely about how you like to work with history. jj-evolved focuses on making the effects of an edit visible before you apply it, while keeping the revision graph at the center of the workflow.

Select a change, choose where it should go, and compare the proposed graph with the current one. Rebase and squash previews include bookmarks and conflict markers. With descendant rebasing, the app marks the moving changes and shows the full scope, including revisions outside the visible graph. Menus and editing forms keep the graph visible behind them so you can retain your place. In nested menus, Escape steps back one level and restores the previous selection; at the top level it closes the menu.

In the example above, `main` has advanced by two changes since the login work began. To move the login change and its test together, select `Show login link to guests`, press `r`, then `Tab` to include descendants. Choose `main` as the destination and press `Enter` to preview the rebase:

![Current tree and rebase preview. The two marked changes, Show login link to guests and Test guest navigation, move from a side branch to the top of main.](docs/images/rebase-preview.png)

On the right, both changes marked `●` now sit above `main`, with the test still on top. Press `Enter` again to apply or `Esc` to choose another destination. The preview leaves your working copy and operation history unchanged.

Recovery is part of that workflow: inspect earlier versions of a change, review an undo, or restore a repository operation from the same interface. For detailed file editing, the app hands off to your configured JJ tools.

If your everyday work centers on reviewing and reshaping local stacks, that is the experience this project is built around. It also supports fetch/push and configurable browse keys; scripted workflows and custom themes are still outside its scope. See [current scope](#current-scope) for the remaining limits.

## What you can do

- **Explore your history.** Browse JJ’s native graph, inspect changed files and diffs, filter with revsets using completion and recent-revset history, and search descriptions, bookmarks, or IDs across the active revset.
- **Edit a stack.** Create, describe, edit, rebase, squash, split, absorb, and abandon changes. Rebase and squash show the proposed and current graphs side by side before you apply.
- **Manage bookmarks.** Create, rename, delete, or move bookmarks, including by dragging a bookmark onto another revision. Labels in the graph show whether a bookmark is in step with its remote, ahead or behind (`[name ↑2↓1]`), or not pushed yet (`[name*]`).
- **Sync with remotes.** Publish a change in one step (bookmark, track, push), fetch, bring a stack up to date with trunk (fetch, then a previewed rebase), push a selected bookmark, and manage bookmark tracking.
- **Review and recover.** Browse a change’s evolution, inspect repository operations, undo the latest operation, or restore an earlier state.
- **Use your existing editors.** Open JJ’s configured description, diff, and merge tools for external editing, interactive splits and squashes, and conflict resolution.

The app refreshes automatically as you work in other terminals. You can hide the preview to give the graph more room and choose from seven built-in themes, including one that uses your terminal’s colors.

## Try it

Run from source with **Bun 1.3.14+** and **`jj` 0.47 or later on your PATH**. An older `jj` stops at startup with the version it needs: jj 0.46 and 0.47 changed how `jj split` asks for descriptions and how bookmark targets are listed. The verified toolchain is Bun 1.4.2 and jj 0.47.1; later JJ versions are not yet guaranteed.

```bash
git clone https://github.com/jacobabahn/jj-evolved.git
cd jj-evolved
bun install
bun run demo
```

The demo opens a temporary repository with example changes. Experiment freely: the repository and your demo edits are deleted when you quit.

To open your own existing JJ repository, run this from the source checkout:

```bash
bun start /path/to/your/jj-repository
```

With no path, the app opens the current directory. It does not initialize a JJ repository for you. Press `q` or `Ctrl+C` to quit.

## Getting around

The default keys follow [jjui](https://github.com/idursun/jjui), so existing jjui users can keep their habits. Press `?` for scrollable help showing the active preset; Escape closes it. Use `--keys legacy` or `JJ_EVOLVED_KEYS=legacy` to switch presets. See [custom keybindings](docs/usage.md#custom-keybindings) to change shortcuts, bind multi-key sequences such as `g f`, override keys for one view or prompt, or switch to the `legacy` preset with jj-evolved's earlier keys.

| Key | Action |
| --- | --- |
| `j` / `k`, arrows | Select a revision |
| `Tab` | Switch between the graph and preview |
| `p` | Hide or show the preview |
| `d` | Show the selected revision's diff |
| `l` / Right | Expand the changed files beneath the revision; `j` / `k` preview one file at a time, `h` / Left collapses |
| `Space` / `c` / `/` in changed files | Select or unselect the highlighted file / unselect all / filter paths by text (`h` / Left clears the filter first) |
| `s` / `S` / `m` in changed files | Split / squash the selected files, or the highlighted file when none are, with them preselected / list file actions, including split and squash in the diff editor limited to those files; Escape returns with the selection kept |
| `A` in changed files | Preview absorbing only the selected files' edits, or the highlighted file's, into mutable ancestors; the other files' edits stay in the source |
| `r` in changed files | Preview restoring the selected files, or the highlighted file, from the change's parent, undoing the change's own edits to them; `m` also offers **Restore from another revision**, picked in the graph |
| `H` in changed files | Show the highlighted file's history: the graph's revset becomes every revision that changes that exact path; `Ctrl+O` returns to the previous revset and the files |
| `L` | Filter the graph with a revset |
| `/` | Search revisions; `'` / `"` step through matches |
| `Ctrl+L` | Load 200 more revisions |
| `Ctrl+R` | Refresh immediately |
| `@`, `[` / `]` | Jump to the working copy, a parent, or a child |
| `Space` | Open the grouped action menu; each item shows its key and `/` filters by name |
| Enter / `D` | Edit a multiline description in the app (Enter adds a line, `Ctrl+S` or `Ctrl+D` saves) / in JJ's editor |
| `e` / `n` | Immediately make the selected revision the working copy / create an empty child; `u` previews an undo |
| `r` / `S` | Choose a rebase / squash destination in the graph; Tab includes descendants |
| `s` / `a` | Split selected files / preview abandoning the change |
| `A` / `v` | Preview absorb / browse change evolution |
| `B` | Set a bookmark on the selected change (new name creates, existing name moves) |
| `b` / `g` / `o` / `u` | Bookmarks / Git menu / operation history / undo preview |
| `g` `p` | Publish the selected change: push its bookmark, advance the nearest ancestor bookmark to it, or name a new one |
| `g` `f` | Fetch from the default remote |
| `g` `F` | Fetch from every configured remote, one at a time (shown with two or more remotes) |
| `g` `s` | Sync with trunk: fetch, then preview rebasing the selected change's stack onto `trunk()` |
| `w` | Show working-copy status |
| `t` | Choose a theme |
| `?` | Show keyboard help |
| `Ctrl-E` | Reopen the last error in full |

For a first history edit, select a change, press `r`, and select its new parent. Press Enter to review the proposed graph, then Enter again to apply. Escape backs out before applying. Use `u` to review an undo afterward.

See the [usage guide](docs/usage.md) for all controls, search and navigation behavior, editor integration, and theme settings.

## Current scope

jj-evolved is under active development and focuses on local repository work. It runs your installed `jj` executable and follows JJ’s configuration and repository rules.

- **Remote operations:** `g` opens the Git menu, as in jjui: `p` publishes the selected change, `f` fetches, `F` fetches from every remote, `s` fetches and then previews a rebase of the selected stack onto `trunk()`, and `r` browses remotes to push another bookmark. The bookmark browser (`b`) lists each bookmark once with its sync state and offers push, track, untrack, and deletion on the remote. Configure remotes and authentication through the CLI.
- **Hunks and conflicts:** interactive hunk selection and conflict resolution use JJ’s configured external tools. There is no built-in hunk or merge editor.
- **Customization:** keybindings are configurable, with `jjui` and `legacy` presets, multi-key sequences, and per-scope overrides for the file browser, menus, and prompts; Enter, Escape, arrows and text editing stay fixed. Revset completion covers functions, aliases, bookmarks, and tags; scripted workflows and custom themes are not implemented.
- **Large histories:** the graph starts with 200 revisions; `Ctrl+L` loads more. Search and destination pickers cover the full history, and destination pickers also accept a revset; diffs and search metadata are buffered in memory.
- **Compatibility:** broader platform, terminal, and JJ-version coverage is still being established.

While browsing, automatic refresh snapshots pending working-copy edits every 30 seconds, when focus returns to the app, and on your first key after a pause; jj commands run elsewhere show up within two seconds. Reviewed actions reject stale repository state if another command or file edit changes it before confirmation. JJ remains responsible for validating operations.

## Development

```bash
bun install
bun dev /path/to/your/jj-repository
```

Before submitting a change, run:

```bash
bun run typecheck
bun run check:architecture
bun test
```

Tests require `jj` 0.47 or later on your PATH and use disposable repositories. They exercise real JJ operations and the OpenTUI renderer, including keyboard workflows and snapshots.

Reads can optionally go through a small Rust helper, which avoids spawning `jj` for each one on large repositories. Build it with `cargo build --release --manifest-path native/Cargo.toml`; it needs to match your `jj` version, and the app uses `jj` directly when it doesn't, or when the helper is absent. Set `JJ_EVOLVED_HELPER` to another path, or to `off`. See [the implementation notes](docs/implementation.md#read-helper).

To inspect recorded UI scenarios:

```bash
bun run ui gallery
bun run ui record rebase
```

The commands print a path to a browsable HTML gallery or recording. See [UI tooling](docs/ui-tooling.md) for adding scenarios and updating snapshots.

Bug reports and pull requests are welcome. For bugs, include your OS, terminal, Bun and JJ versions, and steps to reproduce with a small example repository when possible.

## Documentation

- [Usage guide](docs/usage.md) — controls, themes, and detailed workflows.
- [Feature specification](docs/features.md) — scope and acceptance criteria.
- [Implementation notes](docs/implementation.md) — architecture and repository operation handling.
- [UI tooling](docs/ui-tooling.md) — renderer tests, snapshots, and recordings.

Inline rebase and squash label the destination pane. Tab marks preview focus and shows scrolling controls in the footer. Errors remain available with `Ctrl-E`; Escape or the diff key returns to the selected change.
