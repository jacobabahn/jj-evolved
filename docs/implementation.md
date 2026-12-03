# MVP implementation

The current build implements the local history-management workflows in the [feature specification](features.md). The split flow accepts descriptions for both resulting changes.

## Implemented workflows

- Selectable revision graph and changed-file browsing, colored diffs, status, revset filtering, and refresh.
- Describing a change, creating a child, editing a change, and abandoning a change.
- Rebasing one revision or a revision with its descendants onto a selected destination.
- Squashing all files or a selected file group, with an explicit description choice.
- Splitting selected whole files with descriptions for both changes, optionally preserving the original description on the second.
- Listing bookmarks with their sync state against each remote, and creating, moving, renaming, pushing, or deleting them, locally or also on the remote.
- Named-remote fetch, exact-bookmark push validated by a JJ dry run, and remote bookmark tracking/untracking.
- One-step publish: create, advance, or move a bookmark on the selected change, track it, and push, inferring the bookmark where it can.
- Sync with trunk: fetch, then a previewed rebase of the selected change's stack onto `trunk()`.
- Operation-history browsing with incremental expansion, operation inspection, undo, and restore.
- Absorb with a projected operation patch, remaining source edits, and confirmation.
- Change evolution with incremental expansion and native patches for individual historical versions.
- Action discovery through Space and help, confirmation previews, stale-action rejection, and conflict markers with CLI resolution guidance.

## Architecture

The entry point opens `Repository`, creates an OpenTUI renderer, and starts `createApp(renderer, repository)`. Tests supply a real renderer and a repository in a temporary directory.

The repository module owns subprocess arguments, JSON templates, validation, command timeouts, and operation previews. Callers import `repository/repository.ts` for operations and `repository/model.ts` for domain types. Internal modules own command execution, log parsing, mutation arguments, projected trees, and external tool lifetime. Projected previews and apply share command construction through `mutationArgs`.

File-level split collects both descriptions before confirmation. When replacing the second description, a temporary noninteractive description editor fills the single file `jj split --editor` opens for both commits (since jj 0.46), keeping JJ’s `JJ: describe <commit>` header for each and putting the reviewed message under it, so both land in one transaction. JJ drops lines starting with `JJ:` from that file, so a replacement with such a line is refused at review. Keeping the original uses `--message` alone, which leaves the second description untouched. Temporary files are removed after execution, and undo reverses the complete split.

`Mutation` is a discriminated union of supported actions. `prepare(action)` returns a `PreparedMutation` containing the action, the current operation ID, and review text. `apply(prepared)` checks that repository state still matches before running the command.

Rebase and squash previews run the same command arguments at the captured operation with `--no-integrate-operation`, then render `jj log` at the returned operation. These detached operations create repository objects but leave the live operation log and working copy unchanged. Context includes up to 200 original affected changes, with up to 40 displayed revisions and their immediate parents. Local bookmark names omit remote synchronization decorations. Newly generated change IDs can differ when the operation is applied. Preview preparation rejects invalid operations before confirmation.

Preparing an action snapshots pending working-copy edits and verifies that revision targets remain visible. Before applying, the repository snapshots again and compares operation IDs. An external command or file edit invalidates the confirmation. This check does not lock out external jj processes; jj still owns concurrency handling if another process writes during execution.

`rebaseScope` reads the source and all descendants at a fixed operation without the main graph's 200-revision limit. Inline rebase and the history form mark scope members by full commit ID. Confirmation recomputes the scope at its captured operation and includes every member in the summary. The projected trees use stable change IDs to mark the corresponding before and after versions. The form refreshes scope with its preview; request counters and disposal checks prevent late reads from restoring old markers.

A rebase mutation carries an optional `target` (`onto` when absent, `before`, `after` or `between`) and, for between, `insertBefore`; `mutationArgs` turns them into `--onto`, `--insert-before`, `--insert-after`, or both insert flags. Its preview runs that same command through `projectOperation`, so jj decides the result and refuses what it refuses. For an insert, `prepare` also lists the existing revisions it moves along (`D::`, `D+::` or `B::` without the rebased ones) at the captured operation, and the projected trees mark those `↳` beside the `●` of the rebased changes. Changing the target in the form or inline mode keeps the scope and both boundaries but cancels the pending review, so Apply always follows a preview of the current target.

Revision commands use captured full commit IDs. File selections use literal root-relative filesets, so spaces and glob characters in filenames retain their meaning. A file history from the changed-files browser is the revset `files(root-file:"PATH")` (`fileHistoryRevset`), applied through the normal revset refresh; the app keeps a stack of the revsets it replaced, each with the browser state to reopen, which the return key pops and any other revset change clears. Bookmark deletion uses an exact name pattern. Commands use argument arrays without a shell, disable paging and color, and time out after 30 seconds, except network commands, which time out after 10 minutes and are cancelled through an abort signal. Each command runs in its own process group so a timeout or cancellation also stops the `git` and `ssh` processes JJ starts. That also detaches JJ from the terminal, so Ctrl-C and a closed terminal no longer reach it; quitting, and the hangup a closed terminal sends the app, cancel a running fetch or push instead.

Restoring files from the changed-files browser is its own mutation, `restore-files` (the `restore` kind restores an operation). It carries the destination revision, the target `files`, an optional `from` revision, and the `renameSources` that `prepare` adds: the old paths of renamed files among the targets. `mutationArgs` turns it into `jj restore --changes-in REV` without `from`, or `--from SRC --into REV` with it, followed by every path as a literal fileset, and refuses an empty path list, which jj would take as every file. The review (`projectedRestore`) runs that same command through `projectOperation`, then diffs the destination's captured commit against its change at the projected operation for the paths it overwrites, and lists the destination's descendants at the captured operation as the ones jj rebases.

Operation and bookmark inspection use read-only command options. Undo applies the inverse of the exact latest operation displayed in the preview. Restore selects an explicit operation ID. Both restore repository state and local bookmarks while preserving remote-tracking state.

Absorb uses `confirm({ kind: "absorb", revision })` through the existing mutation flow; from the changed-files browser it also carries `files`, which the projection and the command both pass as literal paths, so the preview matches what applying does. Its projection shares the detached-operation helper with rebase and squash. The preview combines JJ's distribution report, `op diff` for the projected result, and the resulting source diff. A no-op states that no edits move. Applying uses the same captured source commit and the standard stale-operation check. Target validation resolves the visible versions of a change and checks the captured commit ID; resolving a full commit ID alone can still find an obsolete version.

The evolution picker calls `Repository.evolution(revision, options)` for an `EvolutionPage` containing `operationId`, `entries`, and `hasMore`. Each `EvolutionEntry` contains its commit ID, description, operation description, and time. The repository reads one extra row to detect another page. Later pages retain the first page's operation ID. `Repository.evolutionDiff(operationId, entry)` uses one-entry `jj evolog --patch`, which handles actual predecessor relationships and description patches. Adjacent picker rows are never used as a comparison baseline.

The design keeps both features in `Repository` and the existing overlays. A separate client and capability-session design was considered, but it duplicated mutation coordination and required changes to startup and existing callers. The chosen design retains its useful constraints: fixed-operation evolution reads, explicit absorb no-op feedback, and working-copy selection when the source disappears. Absorb uses textual patches because its main effect is distributing edits, while ancestry usually stays the same. Patches are buffered and history pagination refetches a larger prefix, matching the existing operation browser.

`navigationRevisions(revset)` reads uncapped metadata with `--ignore-working-copy --at-op=@`. Search matches descriptions and structured local and remote bookmark names case-insensitively, and IDs by prefix. Search request counters prevent superseded queries from replacing the view. Temporary navigation uses `snapshot(revset, true)` with the same read-only flags. Explicit refresh retains its existing working-copy snapshot behavior.

`snapshot(revset)` reads graph-prefixed JSON metadata and a marked description row from one `jj log` command. The adapter retains jj's graph prefixes and connector rows. Word wrapping is disabled for the metadata protocol. Each node and description row references its parsed revision.

`RevisionLog` displays the graph in a scrollable pane, highlights a selected revision's two rows, and skips connectors during keyboard navigation. Lines truncate to the available width instead of wrapping and breaking the graph. The app owns selection, focus, inputs, menus, and confirmations. Prompt variants distinguish browsing, text entry, selection, confirmation, and a history-editing form. A selected action captures its source before opening subsequent pickers.

`PreviewSession` owns request replacement, stale successes and failures, and disposal. The main pane and overlay share one session: changing the active preview invalidates work for either pane, matching the existing interaction. Rendering stays in `ChangePreview`. `MutationReview` serializes writes through refresh; the app separately excludes overlapping menu and loading work.

`TreeComparisonView` renders captured before/after graph text in equal-width columns inside the shared preview scroller. Graph lines do not wrap; long labels are clipped. Both confirmation dialogs and history forms use this view.

`ActionOverlay` supplies the shared dialog layout: source context, fields, local feedback, preview, and keyboard hints. Quick inputs use a smaller height. The background graph stays visible and its mouse selection is disabled until the overlay closes.

`HistoryForm` owns rebase and squash drafts. Destination, scope or files, description, and Apply remain in one form. Editing a field returns to that form. Both the form and ordinary confirmations use the same `MutationReview` instance. The review module owns prepared-operation validity, ignores superseded preparation results, and requires fresh preparation after failure. Confirmation prompts retain the selected action for editing but do not hold a second prepared operation. Failed operations preserve the draft and require a refreshed preview. Quick-input failures return to the editable input with its value intact. Success closes the overlay and shows a short result message above the graph.

After a successful write, `MutationReview` returns an applied result even if refresh fails. Both interaction paths close their overlay and report that the operation succeeded, directing the user to refresh instead of repeating the action. Working-copy-changing actions reset the filter to the default revset and select the working copy. Other actions preserve the active revset and recover selection by commit ID, then a unique change ID.

## Read helper

Each `jj` spawn loads the repository from scratch, which dominates the cost of hot reads on large repositories. `jj-evolved-helper` (`native/`, contract in [`native/PROTOCOL.md`](../native/PROTOCOL.md)) is an optional, long-lived, strictly read-only process built on `jj-cli` and `jj-lib`. Its payloads are byte-identical to the stdout of the CLI command each request mirrors, so the parsers are the same on both paths.

Build it with `cargo build --release --manifest-path native/Cargo.toml`. `JJ_EVOLVED_HELPER` overrides the binary at `native/target/release/jj-evolved-helper` with another path, or disables it with `off`. With no binary the app runs on the CLI alone, silently.

`repository/jj-helper.ts` is internal to the repository module. `read(root, request, fallback)` wraps a CLI invocation at its call site. Routed reads are read-only `logSnapshot` with its `hasMore` probe, `logRevisions`, `Repository.diff`, `files`, `operationId`, the `jj bookmark list` part of `bookmarks`, the remote list behind `remotes` (which `bookmarks` also reads), and the tag list behind `revsetSymbols`.

Each root has two lanes, each its own process and FIFO with one request in flight: `fast` by default, and `bulk`, spawned on first use, for reads that can walk a whole history (`navigationRevisions`, `rebaseScope`), so a search cannot hold up selection reads. Processes are unreferenced, so they never keep the event loop open, and exit on stdin EOF. A lane idle for 60 seconds is killed; the next read starts another. Stdout is read through a stream reader and each payload decoded once, because `Response.text()` costs seconds of main-thread CPU on very large payloads.

Invariants:

- The helper never snapshots or writes. Anything that may snapshot, `--no-integrate-operation`, and any call with a custom `env` stay on the CLI. Working-copy edits reach it only after a CLI command snapshots them, which `snapshotOperationId` does before every reload. Idle polls read `opId` through the helper and call `snapshotOperationId` only every 30 seconds or when that ID moved, since a snapshot of a large colocated repository costs hundreds of milliseconds even when nothing changed.
- A request's template may use the helper-only methods in `PROTOCOL.md`, with the plain jj spelling in its CLI fallback. `bookmarks` does, so 50,000 bookmarks cost 37 ms instead of 285 ms of loading each target commit.
- The CLI is the only source of user-visible errors. `ok:false`, a crash, an unexpected exit, a malformed frame and `ready:false` all re-run the read through its fallback, and the caller cannot tell. That covers invalid revsets, old operations and divergent operation heads.
- A helper's `jjVersion` and protocol must match `jj --version`, read once per process. The app follows whatever `jj` the user has, so a mismatch disables the helper for the session instead of reading a repository with another jj-lib.
- Exit 75 means config changed: the read in flight retries once on a new process. Three crashes for a root, across both lanes, end the helper for that root and send its queue to the CLI.
- A timeout, counted from when a request reaches the head of its lane, kills the lane and throws the same message as `run()` without a CLI fallback, since the CLI would be slower still. A helper that never became ready counts as a crash instead. Requests queued behind a killed lane run on a fresh process.
- Cancellation withdraws a queued request for free and kills the lane for one in flight, without counting as a crash or running the CLI. Previews pass `PreviewSession`'s abort signal to `Repository.diff`, which shares one read among callers with the same revision and files. When the last caller leaves, the read keeps running for `diffCancelGraceMs` (150 ms) before it is killed. Most diffs finish within that and are cached, so the process stays warm. A slow one, such as a 100,000-line rewrite that takes about 6 s, stops holding up later reads on the lane. A caller that arrives during the grace takes over the read.

`tests/repository/jj-helper.test.ts` scripts `tests/fake-helper.ts`, a Bun process speaking the protocol, through each failure, so it needs no Rust build. `tests/repository/jj-helper-real.test.ts` compares both paths on a real repository and skips without the binary.

## Source organization

| Directory or file | Ownership |
| --- | --- |
| `src/app.ts` | Navigation, focus, selection recovery, and connecting modules |
| `src/history/` | Mutation review, editable history forms, and tree comparison |
| `src/preview/` | Preview request lifetime and text or diff rendering |
| `src/revisions/` | Revision graph rendering, selection, and dragging; loading history and keeping the user's place across reloads |
| `src/repository/` | Repository operations and their internal jj implementation |
| `src/ui/` | Shared overlays, highlighting, themes, and theme preferences |
| `src/terminal-text.ts` | Terminal-control filtering shared by command output and rendering |

Tests follow these directories. `tests/app.test.ts` retains complete user workflows; `tests/ui-tooling.test.ts` and `tooling/` retain scenario recording and styled snapshots. Lifecycle tests use delayed adapters for deterministic ordering and disposable jj repositories for actual writes.

Run `bun run check:architecture` to verify that imports resolve, the source graph has no cycles, and callers only import the repository's entry point or domain model. Run `rg --files src tests | sort` to list the current tree.

## Current limits

Initial revision graphs load 200 revisions and expand with `Ctrl+L` (`L` in the `legacy` keybinding preset). Destination pickers use uncapped metadata and share the `RevisionSearch` controller for filtering and keyboard handling. Search reads the entire active revset without that limit and buffers revision metadata in memory. Navigation reveals a target with up to 39 immediate relatives, preserving the original graph and scroll position for return. Operation history and change evolution start with 50 entries and can load more. Automatic refresh polls every two seconds while browsing with one `jj op log --limit 1` call, which snapshots working-copy edits and returns the operation ID; `jj status` runs only when the status view is open. Every full load records the operation ID read before its view, so idle polls after startup, refreshes, and in-app actions do not reload. It reads replacement views before applying them, checks the operation ID again, and discards results after intervening user activity. Updates preserve selection, searches, scroll positions, and temporary return views. Prompts, actions, external tools, and drags defer checks; disposal clears the timer. Diffs are buffered in memory. Descriptions use a scrolling OpenTUI text area where Enter adds a line and `Ctrl+S` saves; other quick inputs are single-line. Describe also supports JJ’s configured external editor, and conflicted revisions can launch JJ’s merge tool. Both use the interactive command target validation and foreground lifecycle, then refresh the current revset and retain selection. Squash can preserve an existing multiline description without flattening it. Split can edit the second description or preserve its original multiline text.

Destination search covers the full history and also resolves the query with `jj log -r`, offering it only when it names exactly one revision. Conflict resolution uses JJ’s configured external merge tool.

## Verification

Verified on Linux with Bun 1.4.2 and jj 0.47.1 (jj 0.45.1 and earlier were verified on macOS):

- `bun run typecheck` and `bun run check:architecture` pass.
- `bun test` passes, including renderer snapshots.
- Repository tests verify bookmark targets, edit/abandon behavior, operation inspection without writes, undo/restore, and rebase parent relationships in both move modes.
- File-level split and squash tests compare the final repository contents with the original. Literal filenames include spaces and wildcard characters. Partial squash verifies that unselected files remain in the source.
- Graph tests compare branches, merges, filtered ancestry, and empty results with native jj output. Renderer tests verify commit selection, narrow layout, and scrolling through long graphs.
- Tests cover rebase-created conflicts, immutable targets, external operations and file edits invalidating confirmations, and stale asynchronous diffs.
- Absorb tests verify two recipients, source leftovers, source abandonment, immutable ancestors, no-op results, and stale selections. Evolution tests cover description and content rewrites, combined predecessors, fixed-operation pagination, user word wrapping, and unsnapshotted edits. Renderer tests keep operation notes visible after diffs and reject outdated evolution previews.
- Overlay tests cover 80-column input placement, graph visibility, correcting duplicate bookmark names, and preserving rebase fields after stale-confirmation failures.
- Keyboard tests drive bookmark creation/rename/undo, operation history, cancellation, stale confirmation, and a complete split-then-squash flow through the actual OpenTUI renderer.
- `bun run demo` starts in a real PTY. The action menu renders and Ctrl-C restores the terminal and exits successfully.

Tests create disposable repositories and never initialize the source checkout as a jj workspace.

### Configurable keys

`ui/keybindings.ts` defines the action map, the scopes (`revisions`, `files`,
`destination`, `menu`, `prompt`) and the actions each listens to, the strict JSON
configuration loader, key-event matching, and display labels. Startup loads the
optional XDG `jj-evolved/keybindings.json` before creating the renderer and passes
the resolved keymap, one table per scope, to the app. Configuration errors identify
the file, the scope, and the conflicting actions or the binding that a shorter one
would shadow.

`onKey` maps the current prompt to a scope (none while keys go to a picker's filter,
the rebase and squash form's search or description, or a review) and feeds the key to
a `KeySequence`. A key that starts a sequence, breaks one, or is Escape during one
stops there, so a prefix never reaches a handler; otherwise the handler receives the
resolved action. The pending keys belong to the prompt they were typed in and reset
when it changes. Ctrl-C remains an emergency exit. Tests cover parsing, scopes,
collisions, prefixes, terminal aliases, missing and invalid files, and renderer
behavior through `tests/key-sequences.test.ts` and the `keybindings` and
`key-sequences` UI scenarios.

## Terminal focus refresh

The app subscribes to the renderer's terminal `focus` event. Focus requests are coalesced and deferred while a prompt, operation, or repository load is active. Existing external-tool and mutation refreshes consume requests already queued, avoiding a duplicate reload on resume. A focus event during an ongoing read queues one follow-up read. Returning focus invalidates prepared reviews without changing the action draft; `p` prepares a fresh review.

Automatic refresh retains the active revset, selected commit (falling back to a unique change ID after rewrites), graph scroll, preview scroll, and accepted search query with recalculated matches. It reloads an open working-copy status view and keeps keyboard help visible. Temporary navigation views retain their selection and return path by deferring refresh until Ctrl-O, with a visible notice. No filesystem watcher is installed; `r` remains the fallback for terminals that do not report focus. Stop removes the focus listener, and late reads cannot update a disposed app.

The `automatic-refresh` UI scenario captures external CLI changes appearing on focus return and an open draft waiting for refresh. Renderer integration tests exercise external descriptions and files, retained filters and drafts, review invalidation, event coalescing, temporary navigation, help, and disposal.


### Expanded history and destination search

The graph initially loads 200 revisions; `L` increases the limit by 200 and rerenders JJ's native graph for that complete window. Keeping the native graph intact avoids splicing branch/merge lanes from separate pages. A bounded metadata probe reports whether older results remain. Expansion preserves selection, scroll, and accepted search markers; it discards a result if the view changed while loading. Normal refresh retains the expanded limit, while changing revsets resets it. Temporary ancestry/search context views retain their existing return point and require returning before expansion.

Rebase/squash form destinations, interactive squash, and bookmark destinations read uncapped revision metadata, then filter locally by case-insensitive description, bookmark text, or change/commit ID. The source commit is excluded where appropriate. `/` enters search, arrows navigate results, Enter selects, and Escape clears the filter. Empty results cannot trigger an action. Inline rebase/squash expose the same picker with `/`.

`bun run ui record large-history` records a 205-revision fixture, destination search beyond the first page, a cancelled preview, and an expanded graph. Repository and renderer tests exercise the page boundary, search cancellation/source exclusion, and selection changes during an in-flight expansion.

## Remote workflows

Remote actions use the existing mutation-review lifecycle. Fetch and push are prepared and applied in one step once the remote and bookmark are chosen, without showing the review screen; tracking changes are reviewed. Push preparation parses the dry run's bookmark line, and a deletion or a backward or sideways move sets `caution` on the prepared mutation, which makes the app open the review instead of applying. JJ prints non-ASCII bookmark names as quoted string literals, so the parser unquotes them. A dry run that neither shows the bookmark's change nor says `Nothing changed.` also sets `caution`, so an unrecognized output format opens the review. Applying a remote action returns a short report parsed from JJ's output (the push's old and new targets, or the bookmarks a fetch changed), which replaces the generic completion message. Push preparation runs `jj git push --bookmark exact:<name> --dry-run` at the captured operation, without publishing or changing tracking state. Apply checks the operation and remote URL, then pins that same operation so concurrent local edits cannot substitute different push targets. JJ checks remote leases at push time. Deleted tracked bookmarks remain selectable for explicit deletion reviews; conflicted bookmarks are rejected. Tracking status appears in the bookmark browser. Git's synthetic `@git` bookmark is informational.

Publish (`git-publish`) combines three commands and applies like any other push. A dry run cannot describe a bookmark that does not exist yet, so the preview is computed from bookmark state and `::<commit> ~ ::remote_bookmarks(remote=<remote>)` at the captured operation, and it rejects commits JJ would refuse (no description, conflicts) so a doomed push does not leave a bookmark behind. When the tracked remote bookmark exists and the commit does not descend from it, the preview sets `caution` (backward or sideways), so the publish stops at its review like a risky `git-push`. Apply runs `jj bookmark create` or `set`, `jj bookmark track`, then `jj git push --bookmark exact:<name>` pinned to the operation those local steps produced. The local steps run with `--ignore-working-copy`, and after each one the new head operation must have the previous operation (starting from the reviewed one) as its only parent; otherwise another jj process wrote in between, and the push is refused instead of publishing that process's state. The steps are separate operations: a failed push leaves the tracked local bookmark, and publishing again skips the completed steps.

`Repository.publishBookmarks` infers the bookmark so the usual publish needs no name: the local bookmarks on the revision, else those on `heads(::<commit> & bookmarks() & mutable())`. Conflicted bookmarks are skipped, since the push would refuse them. The `mutable()` term keeps a change stacked on `main` from being offered "advance main". One name publishes at once, several open a picker, and none opens the name prompt with `Repository.generatedBookmarkName`, which evaluates the `templates.git_push_bookmark` setting as `jj git push --change` does. The Git menu then also offers `n` to push under another name. When the bookmark's current target is an ancestor of the revision, the review (if one opens) counts `<old>..<commit>` and states the advance.

`Repository.bookmarks()` reads sync state in the same `jj bookmark list` process: a tracked remote row carries `tracking_behind_count` and `tracking_ahead_count`, stored from the local bookmark's side as `ahead` and `behind`. A parallel `jj git remote list` tells whether the repository has remotes. It is not cached, so a remote added in another terminal changes the labels on the next reload. A local bookmark with no real remote bookmark of the same name (tracked or not) is then marked `localOnly`. `RevisionLog` turns this into one badge per local bookmark (`*`, `↑n`, `↓n`) and skips the badge of a tracked remote, or of `@git`, at the same commit. A conflicted local bookmark gets no counts, since jj counts against just one of its targets, and its `@git` badge is skipped when it sits on one of the local targets: Git cannot store the conflict and keeps one side. Badge IDs keep each bookmark's position among all bookmarks on the revision, so they do not shift when a badge is skipped. The bookmark browser groups the same list by name. For a conflicted local bookmark it shows "conflicted with <remote>" instead of counts, and offers a `bookmark-move` to each target, named after the tracked remotes on it, or **Keep local** for the one target no remote has. jj's fetch output says only `[updated]` for the remote bookmark, so `Repository.apply` compares local conflicts before and after a fetch (`newConflicts`) and `withConflicts` adds a `now conflicted:` line to the report. Its push entries use the same immediate apply and caution as the Remotes picker.

`bookmark-delete` takes the `remotes` that track the bookmark and a `push` flag. Without `push` it is the local `jj bookmark delete`, and the review names each tracking remote, where a later push would delete it. With it, the review is computed from bookmark state, because a dry run cannot show the push of a deletion that has not happened, and it is refused if the set of tracking remotes changed since the browser listed them; apply deletes locally, then pushes `exact:<name>` to each remote in turn, each push pinned to the operation before it (the local deletion for the first), with the same parent check as publish. Like fetch-all, a failure or cancel names the remotes already pushed and those that still have the bookmark. The whole action runs under the network scope, so Escape cancels it and the result is a push report. The deletion and the push are two operations, and undo reverts the push's operation, which changes nothing locally (JJ reports "Nothing changed"), so the review says to restore the operation before the deletion from operation history instead. A failed push reports that the local bookmark is gone and the remote one remains.

Sync with trunk (`g` `s`) chains the fetch and an ordinary rebase review instead of adding a mutation. `Repository.trunkRebase` resolves `trunk()`, `roots(trunk()..<commit>)` and `<commit> & immutable()`. When `trunk()` falls back to `root()` it reports that no trunk bookmark was found. Because `jj rebase -b X -d D` is `jj rebase -s 'roots(D..X)' -d D`, a stack with one root is the existing `rebase` mutation with descendants from that root onto trunk, so the preview, projected trees and apply are unchanged. The result is that rebase, `current` (the root's only parent is trunk, or there is no trunk bookmark), or `blocked` (trunk itself, immutable, or several roots, which one `--source` cannot express). The app checks for `blocked` before fetching. The fetch goes through `applyNow` with a `ReviewStep`, a continuation that runs only once the action has been applied: a failed or cancelled fetch throws first, so the rebase never starts. The step calls `trunkRebase` again on the fetched history and opens the rebase review, or returns a note for the message line when there is nothing to rebase.

Network failures preserve JJ diagnostics and offer authentication, rejected-push, and interrupted-connection recovery instructions. Interactive Git credential prompting is disabled. Network operations time out after 10 minutes; `Repository.cancelNetwork()`, bound to Escape while one runs, stops the fetch or push (or its dry run). Only those commands are cancellable, so Escape keeps its usual meaning during tracking changes and local preparation. A publish, and a deletion that also pushes, is cancellable as a whole: Escape during its local bookmark steps lets them finish and stops the push before it starts. Remote configuration is currently managed through the JJ CLI. Repository tests use disposable local bare Git remotes to verify preview purity, exact push scope, deletion, tracking, stale local state, changed remote URLs, concurrent remote updates, and inaccessible remotes. The `remotes` UI scenario records remote selection, stepping back from the bookmark list, an immediate push with its report, and tracking review/application.

### External description editing

The Space menu exposes **Describe in editor**, while `d` opens the in-app multiline editor. `Repository.editDescription` snapshots pending working-copy changes and rejects a stale selected commit before running `jj describe --editor <commit-id>` in the foreground. JJ owns editor configuration, description parsing, and the single description rewrite operation. The renderer suspends while the editor runs and resumes on success or failure. Refresh preserves the active revset and recovers the selected revision by its stable change ID. Editors that exit successfully without changes leave the description unchanged; nonzero exits report failure without applying the draft.

Repository and renderer tests launch a real configured fake editor to verify multiline and Unicode preservation, unchanged exit, failed exit, stale selection rejection, selection/filter retention, and keyboard recovery. The `multiline-description` UI scenario records the action menu and saved multiline result.
