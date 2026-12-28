import { label, rebaseScopeSummary, rebaseTargetSummary, type RebaseMutation, isRealRemote, shortChangeId, type TrunkRebase, type Remote, type PublishBookmarks, type EvolutionEntry, type EvolutionPage, type Revision, type Snapshot, type Mutation, type InteractiveAction, type Operation, type Bookmark, type Resolution, type RevsetAlias, type ChangedFile, type PreparedMutation } from "./model";
import { remoteList, defaultPushRemote, publishBookmarks, generatedBookmarkName, prepareRemote, prepareDeletion, applyRemote, prepareFetchAll, applyFetchAll, newConflicts, withConflicts, type NetworkScope } from "./remotes";
import { read } from "./jj-helper";
import { CancelledError, requireSupportedJj, run } from "./jj-process";
import { logChangeIds, logSnapshot, logRevisions, searchRevisions } from "./log-snapshot";
import { literalPath, mutationArgs } from "./mutation";
import { projectedAbsorb } from "./projected-absorb";
import { projectedRestore } from "./projected-restore";
import { projectedTree } from "./projected-tree";
import { runInteractive, openHunk, editDescription } from "./external-tools";
import { runSplit, splitRefusal } from "./split";
import { projectOperation } from "./projected-operation";
import { diskChanges, guardedWrite, readableOperation } from "./write";
import { terminalText } from "../terminal-text";

function string(value: unknown): string {
  if (typeof value !== "string") throw new Error("Unexpected jj template field.");
  return value;
}
function boolean(value: unknown): boolean {
  if (typeof value !== "boolean") throw new Error("Unexpected jj template field.");
  return value;
}
function number(value: unknown): number {
  if (typeof value !== "number") throw new Error("Unexpected jj template field.");
  return value;
}
function array(value: unknown): unknown[] {
  if (!Array.isArray(value)) throw new Error("Unexpected jj template record.");
  return value;
}
function tuples(output: string): unknown[][] {
  return output.split("\n").filter(Boolean).map(line => array(JSON.parse(line)));
}
/** The alias from a `revset-aliases.<key>` config path; the key is a bare, basic, or literal TOML key. */
function aliasName(path: string): string {
  const key = path.slice("revset-aliases.".length);
  if (key.startsWith("'")) return key.slice(1, -1);
  if (key.startsWith('"')) { try { return string(JSON.parse(key)); } catch { return ""; } }
  return key;
}
/**
 * Every revision that changes exactly `path`, across the whole repository rather than one line of history. The path is a
 * literal fileset, so spaces, `*`, `?` and `[` are part of the name. A rename is followed only under its current path.
 */
export function fileHistoryRevset(path: string): string { return `files(${literalPath(path)})`; }
const diffKey = (revision: Revision, files: string[]) => [revision.commitId, ...files].join("\0");
/** One diff read and the callers waiting on it. It is stopped only once every caller has gone and the grace has passed. */
type SharedDiff = { result: Promise<string>; abandon: () => void; waiting: number; settled: boolean; timer?: Timer };
export class Repository {
  // A commit ID fixes the diff against its parents, but config such as conflict-marker style can change the text; refreshes clear it.
  diffCacheLimits = { entries: 64, chars: 16_000_000, entryChars: 2_000_000 };
  private readonly diffs = new Map<string, string>();
  /**
   * How long a diff nobody waits for keeps running before it is killed. Killing a helper read costs a cold process, about
   * 130 ms on a Linux-sized repository, and most diffs take a few milliseconds, so a stale read usually finishes first
   * and its result is cached. A slow one is stopped, so it holds up the helper's later reads by this much, not seconds.
   */
  diffCancelGraceMs = 150;
  private readonly pendingDiffs = new Map<string, SharedDiff>();
  private diffChars = 0;
  private diffGeneration = 0;
  private networkAbort: AbortController | null = null;
  /** Called when a fetch or push starts or finishes, so the app can show or hide its cancel key. */
  onNetworkChange: (() => void) | null = null;
  private constructor(readonly root: string) {}

  static async open(path: string): Promise<Repository> {
    await requireSupportedJj();
    // Whitespace can distinguish two sibling workspaces. Strip only the
    // line ending printed by jj, never any part of the actual path.
    const root = await run(path, ["root"]);
    return new Repository(root.replace(process.platform === "win32" ? /\r?\n$/ : /\n$/, ""));
  }

  async snapshot(revset: string, readOnly = false, limit = 200): Promise<Snapshot> {
    return logSnapshot(this.root, revset, readOnly, limit);
  }

  // The revset `jj log` shows without -r, so the default view matches jj and jjui.
  async logRevset(): Promise<string> {
    const configured = await run(this.root, ["--ignore-working-copy", "config", "get", "revsets.log"]).catch(() => "");
    return configured.trim() || "all()";
  }

  /**
   * Resolves a typed revision or revset through jj, as `jj log -r` would: a bookmark, tag, change or commit ID, or any
   * expression. jj's own error, such as an unknown name, an ambiguous ID prefix or a syntax error, becomes the message.
   */
  async resolve(revset: string, limit = 100, operationId = "@"): Promise<Resolution> {
    let revisions: Revision[];
    try { revisions = await logRevisions(this.root, revset, operationId, limit + 1); }
    catch (error) {
      const text = error instanceof Error ? error.message : String(error);
      // A syntax error is followed by a caret diagram of the expression, which does not fit the one-line message.
      return { kind: "none", message: (text.split("\n").find(line => line.trim()) ?? "jj could not resolve this revset.").replace(/^Error: /, "") };
    }
    if (revisions.length === 1) return { kind: "one", revision: revisions[0]! };
    if (!revisions.length) return { kind: "none", message: `\`${revset}\` resolves to no revisions.` };
    return { kind: "several", count: Math.min(revisions.length, limit), more: revisions.length > limit };
  }

  async navigationRevisions(revset: string, operationId = "@", limit?: number): Promise<Revision[]> {
    return logRevisions(this.root, revset, operationId, limit, !limit);
  }

  async search(revset: string, operationId: string, text: string, signal: AbortSignal) {
    return searchRevisions(this.root, revset, operationId, text, signal);
  }

  async rebaseScope(revision: Revision, operationId = "@"): Promise<Revision[]> {
    return logRevisions(this.root, `${revision.commitId}::`, operationId, undefined, true);
  }

  async rebaseScopeIds(revision: Revision, operationId: string): Promise<string[]> {
    return logChangeIds(this.root, `${revision.commitId}::`, operationId);
  }

  // `jj rebase -b X -d D` is `-s roots(D..X) -d D`, so a stack with one root is the existing rebase with descendants.
  async trunkRebase(revision: Revision): Promise<TrunkRebase> {
    const id = revision.commitId, name = shortChangeId(revision);
    const [trunks, roots, immutable, fallback] = await Promise.all([
      logRevisions(this.root, "trunk()"), logRevisions(this.root, `roots(trunk()..${id})`), logRevisions(this.root, `${id} & immutable()`),
      logRevisions(this.root, "trunk() & root()"),
    ]);
    const [trunk] = trunks, [root] = roots;
    if (!trunk) throw new Error("trunk() does not resolve to a revision in this repository.");
    // Without a main, master or trunk bookmark on a remote, trunk() falls back to the root commit, which is no trunk to sync with.
    if (fallback.length) return { kind: "no-trunk", reason: "No trunk bookmark found, so there is nothing to rebase onto." };
    if (trunk.commitId === id) return { kind: "blocked", reason: `${name} is trunk itself, so there is no stack to sync.` };
    if (immutable.length) return { kind: "blocked", reason: `${name} is immutable, so its stack cannot be rebased onto trunk.` };
    if (!root) return { kind: "current", reason: "Already part of trunk; nothing to rebase." };
    if (roots.length > 1) return { kind: "blocked", reason: `This stack has ${roots.length} roots, which the rebase preview cannot show. Run jj rebase -b ${name} -d 'trunk()' in a terminal.` };
    if (root.parents.length === 1 && root.parents[0] === trunk.commitId) return { kind: "current", reason: `Already based on trunk (${shortChangeId(trunk)}); nothing to rebase.` };
    return { kind: "rebase", action: { kind: "rebase", revision: root, destination: trunk, descendants: true } };
  }

  /** Callers passing the same revision and files share one read. Aborting `signal` rejects this call with CancelledError. */
  async diff(revision: Revision, files: string[] = [], { signal }: { signal?: AbortSignal } = {}): Promise<string> {
    const cached = this.cachedDiff(revision, files);
    if (cached !== undefined) return cached;
    if (signal?.aborted) throw new CancelledError(false);
    const key = diffKey(revision, files);
    let shared = this.pendingDiffs.get(key);
    if (!shared) this.pendingDiffs.set(key, shared = this.readDiff(key, revision, files));
    return this.awaitDiff(shared, signal);
  }

  private readDiff(key: string, revision: Revision, files: string[]): SharedDiff {
    const generation = this.diffGeneration;
    const paths = files.map(literalPath);
    const stop = new AbortController();
    const result = read(this.root, { kind: "diff", commitId: revision.commitId, paths },
      () => run(this.root, ["--ignore-working-copy", "--at-op=@", "diff", "--revision", revision.commitId, "--git", "--", ...paths], false, {}, { signal: stop.signal }),
      { signal: stop.signal }).then(output => {
      const text = terminalText(output);
      const { entries, chars, entryChars } = this.diffCacheLimits;
      if (generation !== this.diffGeneration || text.length > entryChars) return text;
      this.diffs.set(key, text);
      this.diffChars += text.length;
      for (const [oldest, value] of this.diffs) {
        if (this.diffs.size <= entries && this.diffChars <= chars) break;
        this.diffs.delete(oldest);
        this.diffChars -= value.length;
      }
      return text;
    }).finally(() => {
      shared.settled = true;
      clearTimeout(shared.timer);
      if (this.pendingDiffs.get(key) === shared) this.pendingDiffs.delete(key);
    });
    // Once everyone has left, nobody handles the rejection a stopped read ends in.
    result.catch(() => {});
    const shared: SharedDiff = { result, waiting: 0, settled: false, abandon: () => {
      // A caller arriving from now on starts a fresh read rather than join one that is being killed.
      if (this.pendingDiffs.get(key) === shared) this.pendingDiffs.delete(key);
      stop.abort();
    } };
    return shared;
  }

  private awaitDiff(shared: SharedDiff, signal: AbortSignal | undefined): Promise<string> {
    ++shared.waiting;
    clearTimeout(shared.timer);
    if (!signal) return shared.result;
    return new Promise<string>((resolve, reject) => {
      const leave = () => {
        reject(new CancelledError(true));
        if (--shared.waiting > 0 || shared.settled) return;
        shared.timer = setTimeout(shared.abandon, this.diffCancelGraceMs);
      };
      signal.addEventListener("abort", leave, { once: true });
      shared.result.then(resolve, reject).finally(() => signal.removeEventListener("abort", leave));
    });
  }

  clearDiffs() {
    ++this.diffGeneration;
    this.diffs.clear();
    this.pendingDiffs.clear();
    this.diffChars = 0;
  }

  cachedDiff(revision: Revision, files: string[] = []): string | undefined {
    const key = diffKey(revision, files);
    const cached = this.diffs.get(key);
    if (cached !== undefined) { this.diffs.delete(key); this.diffs.set(key, cached); }
    return cached;
  }

  async status(): Promise<string> {
    return terminalText(await run(this.root, ["status"]));
  }

  async operationId(): Promise<string> {
    return (await read(this.root, { kind: "opId" },
      () => run(this.root, ["--ignore-working-copy", "--at-op=@", "op", "log", "--no-graph", "--limit", "1", "-T", "id"]))).trim();
  }

  // Snapshots pending working-copy edits first, so external file changes produce a new ID.
  async snapshotOperationId(): Promise<string> {
    return (await run(this.root, ["op", "log", "--no-graph", "--limit", "1", "-T", "id"])).trim();
  }

  async operations(limit = 50): Promise<Operation[]> {
    const output = await run(this.root, ["--ignore-working-copy", "--at-op=@", "op", "log", "--no-graph", "--limit", String(limit), "-T",
      `'[' ++ json(id) ++ ',' ++ json(description) ++ ',' ++ json(time.end().ago()) ++ ',' ++ json(current_operation) ++ ']\n'`]);
    return tuples(output).map(([id, description, time, current]) => ({ id: string(id), description: shortOperationIds(string(description)), time: string(time), current: boolean(current) }));
  }

  async operationDiff(operation: Operation): Promise<string> {
    return shortOperationIds(terminalText(readableOperation(await run(this.root, ["--ignore-working-copy", "--at-op=@", "op", "show", operation.id, "--no-graph", "--git", "-p"]))));
  }

  async evolution(revision: Revision, options: { limit?: number; operationId?: string } = {}): Promise<EvolutionPage> {
    const limit = options.limit ?? 50;
    const operationId = options.operationId ?? await this.operationId();
    const output = await run(this.root, ["--at-op", operationId, "evolog", "--config", "ui.log-word-wrap=false", "--no-graph", "-r", revision.commitId,
      "--limit", String(limit + 1), "-T",
      `'[' ++ json(commit.commit_id()) ++ ',' ++ json(commit.description()) ++ ',' ++ json(operation.description()) ++ ',' ++ json(operation.time().end().ago()) ++ ']\n'`]);
    const entries = tuples(output).map(([id, description, operationDescription, time]) => {
      const commitId = string(id);
      if (!/^[0-9a-f]{40,64}$/.test(commitId)) throw new Error("Unexpected commit ID in jj evolution output.");
      return { commitId, description: string(description), operationDescription: shortOperationIds(string(operationDescription)), time: string(time) };
    });
    return { operationId, entries: entries.slice(0, limit), hasMore: entries.length > limit };
  }

  async evolutionDiff(operationId: string, entry: EvolutionEntry): Promise<string> {
    const patch = await run(this.root, ["--at-op", operationId, "evolog", "--no-graph", "-r", entry.commitId,
      "--limit", "1", "--git", "--patch", "-T", '""']);
    return terminalText(`${entry.description.trimEnd() || "(no description)"}\n\nCommit ${entry.commitId}\n${entry.operationDescription}\n${entry.time}\n\nChanges introduced in this version:\n${patch.trim() || "No content or description changes in this version."}`);
  }

  async bookmarks(): Promise<Bookmark[]> {
    // JJ counts from the remote's side, so its "behind" is how far the local bookmark is ahead. Only tracked remotes have counts.
    const template = (targets: string) => `'[' ++ json(name) ++ ',' ++ json(if(remote, stringify(remote), "")) ++ ',' ++ json(${targets}) ++ ',' ++ json(conflict) ++ ',' ++ json(tracked) ++ if(remote && tracked, ',' ++ json(tracking_behind_count.lower()) ++ ',' ++ json(tracking_ahead_count.lower())) ++ ']\n'`;
    // The targets are the present ones: a conflicted bookmark deleted on one side lists that side as an unset target,
    // which is left out. The helper prints the same target IDs without loading each target commit; see native/PROTOCOL.md.
    const [output, remotes] = await Promise.all([
      read(this.root, { kind: "bookmarks", template: template("jj_evolved_added_target_ids") },
        () => run(this.root, ["--ignore-working-copy", "--at-op=@", "bookmark", "list", "--all-remotes", "-T", template("added_targets.filter(|c| c).map(|c| c.commit_id())")])),
      this.remotes().catch(() => [])]);
    const bookmarks = tuples(output).map(([name, remote, targets, conflict, tracked, ahead, behind]): Bookmark => ({
      tracked: boolean(tracked), name: string(name), remote: string(remote), targets: array(targets).map(string), conflict: boolean(conflict),
      ...(ahead === undefined ? {} : { ahead: number(ahead), behind: number(behind) }),
    }));
    if (!remotes.length) return bookmarks;
    // Any remote bookmark of the name counts, tracked or not: the name is on that remote already.
    const pushed = new Set(bookmarks.filter(item => isRealRemote(item) && item.targets.length).map(item => item.name));
    return bookmarks.map(item => item.remote || !item.targets.length || pushed.has(item.name) ? item : { ...item, localOnly: true });
  }

  /** Local tags and configured revset aliases, for revset completion. jj's internal `builtin_` aliases are omitted. */
  async revsetSymbols(): Promise<{ tags: string[]; aliases: RevsetAlias[] }> {
    const tagTemplate = 'if(!remote, json(name) ++ "\\n")';
    const [tags, aliases] = await Promise.all([
      read(this.root, { kind: "tags", template: tagTemplate }, () => run(this.root, ["--ignore-working-copy", "--at-op=@", "tag", "list", "-T", tagTemplate])),
      run(this.root, ["--ignore-working-copy", "config", "list", "--include-defaults", "revset-aliases", "-T", '"[" ++ json(name) ++ "," ++ json(value) ++ "]\\n"']),
    ]);
    return {
      tags: tags.split("\n").filter(Boolean).map(line => string(JSON.parse(line))),
      aliases: tuples(aliases).map(([key, value]) => ({ name: aliasName(string(key)), definition: typeof value === "string" ? value : JSON.stringify(value) }))
        .filter(alias => alias.name && !alias.name.startsWith("builtin_")),
    };
  }

  async remotes(): Promise<Remote[]> { return remoteList(this.root); }

  async defaultPushRemote(remotes: Remote[]): Promise<Remote | undefined> { return defaultPushRemote(this.root, remotes); }

  async publishBookmarks(revision: Revision, bookmarks: Bookmark[]): Promise<PublishBookmarks> { return publishBookmarks(this.root, revision, bookmarks); }

  async generatedBookmarkName(revision: Revision): Promise<string> { return generatedBookmarkName(this.root, revision); }

  async files(revision: Revision): Promise<ChangedFile[]> {
    const template = `'[' ++ json(path) ++ ',' ++ json(status) ++ ',' ++ json(source.path()) ++ ']\n'`;
    const output = await read(this.root, { kind: "files", commitId: revision.commitId, template },
      () => run(this.root, ["--ignore-working-copy", "diff", "-r", revision.commitId, "-T", template]));
    return tuples(output).map(([path, status, source]) => {
      const file: ChangedFile = { path: string(path), status: string(status) };
      if (file.status === "renamed" && string(source) !== file.path) file.source = string(source);
      return file;
    });
  }

  /** The auto-merged parents may already contain the conflicts, so `diff -r`
   * alone can be empty. This is an explicit comparison, never a mutation input. */
  async conflictDiff(revision: Revision, signal?: AbortSignal): Promise<string> {
    const first = revision.parents[0];
    if (!revision.conflict || !first) return "";
    const args = ["--ignore-working-copy", "--at-op=@"];
    const paths = await run(this.root, [...args, "file", "list", "-r", revision.commitId,
      "-T", 'if(conflict, json(path) ++ "\\n")'], false, {}, { signal });
    const files = paths.split("\n").filter(Boolean).map(line => literalPath(string(JSON.parse(line))));
    if (!files.length) return "";
    return run(this.root, [...args, "diff", "--git", "--from", first, "--to", revision.commitId, "--", ...files],
      false, {}, { signal });
  }

  /**
   * `paths` with the old path of each renamed file among them, so a split or squash moves the rename whole instead of
   * moving the new file and leaving the old one's deletion behind.
   */
  private async withRenameSources(revision: Revision, paths: string[]): Promise<string[]> {
    if (!paths.length) return paths;
    const sources = (await this.files(revision)).flatMap(file => file.source && paths.includes(file.path) ? [file.source] : []);
    return [...paths, ...sources.filter(source => !paths.includes(source))];
  }

  /** A restore of renamed files also restores their old paths, so the rename is undone whole, as the review shows. */
  private async withRestoredRenames(action: Extract<Mutation, { kind: "restore-files" }>): Promise<Extract<Mutation, { kind: "restore-files" }>> {
    const renameSources = (await this.withRenameSources(action.revision, action.files)).slice(action.files.length);
    return renameSources.length ? { ...action, renameSources } : action;
  }

  /** Callers snapshot the working copy first, so these reads can skip it. */
  private async assertCurrent(revisions: Revision[], operationId = "@") {
    const visible = await Promise.all(revisions.map(revision => logRevisions(this.root, `present(${revision.changeId})`, operationId)));
    if (revisions.some((revision, index) => !visible[index]!.some(current => current.commitId === revision.commitId))) {
      throw new Error("The selected revision has changed. Refresh and select it again.");
    }
  }

  async interactive(action: InteractiveAction): Promise<void> {
    await this.status();
    const operationId = await this.operationId();
    await this.assertCurrent(action.kind === "squash" ? [action.revision, action.destination] : [action.revision], operationId);
    await runInteractive(this.root, (action.kind === "split" || action.kind === "squash") && action.files?.length
      ? { ...action, files: await this.withRenameSources(action.revision, action.files) } : action, operationId);
  }

  async editDescription(revision: Revision): Promise<void> {
    await this.status();
    const operationId = await this.operationId();
    await this.assertCurrent([revision], operationId);
    await editDescription(this.root, revision, operationId);
  }

  async openHunk(revision: Revision): Promise<void> {
    await openHunk(this.root, revision);
  }

  // Keep full records only for the summary. Large desktop previews still need every change ID for the
  // native graph and counts, and the anchor may be older than the entire summary window.
  private async previewScope(revset: string, operationId: string, native: boolean, anchor?: Revision) {
    const limit = 200;
    const shown = await logRevisions(this.root, revset, operationId, limit + 1, native);
    const truncated = shown.length > limit;
    if (truncated) shown.pop();
    const ids = native && truncated ? await logChangeIds(this.root, revset, operationId) : undefined;
    if (anchor && ids?.includes(anchor.changeId) && !shown.some(r => r.commitId === anchor.commitId)) {
      shown[limit - 1] = anchor;
    }
    return { shown, truncated, ids };
  }

  /**
   * The existing revisions an insert moves besides the rebased ones: before moves the destination and its
   * descendants, after the destination's descendants, between the second boundary and its descendants.
   */
  private async targetMoves(action: RebaseMutation, operationId: string, native: boolean) {
    const target = action.target ?? "onto";
    const anchor = target === "between" ? action.insertBefore! : action.destination;
    const moving = action.revision.commitId + (action.descendants ? "::" : "");
    const revset = `(${target === "after" ? `${anchor.commitId}+::` : `${anchor.commitId}::`}) ~ (${moving})`;
    const { shown, truncated, ids } = await this.previewScope(revset, operationId, native, target === "after" ? undefined : anchor);
    const heading = target === "after" ? `Descendants of ${shortChangeId(anchor)}` : `${shortChangeId(anchor)} and its descendants`;
    if (!shown.length) return { text: `${heading}: none move.`, shown, ids };
    const count = ids ? `${ids.length}; showing ${shown.length}` : truncated ? `more than ${shown.length}` : shown.length;
    return { text: `${heading} also move onto the rebased changes (${count}):\n${shown.map(revision => "↳ " + label(revision)).join("\n")}`, shown, ids };
  }

  async prepare(action: Mutation, { revisionTrees = false } = {}): Promise<PreparedMutation> {
    await this.status();
    const operationId = await this.operationId();
    const targets = "revision" in action ? [action.revision] : action.kind === "new" ? [action.parent] : [];
    if ("destination" in action) targets.push(action.destination);
    if (action.kind === "restore-files" && action.from) targets.push(action.from);
    if (action.kind === "rebase" && action.insertBefore) targets.push(action.insertBefore);
    await this.assertCurrent(targets, operationId);
    let summary: string;
    let absorb: PreparedMutation["absorb"];
    let remoteUrl: string | undefined;
    let caution: string | undefined;
    let rebasing: Revision[] = [];
    let movingIds: string[] | undefined;
    // Existing revisions an insert moves onto the rebased ones; the trees mark them ↳.
    let following: Revision[] = [];
    let followingIds: string[] | undefined;
    let prepared: Mutation = action;
    switch (action.kind) {
      case "git-fetch":
      case "git-push":
      case "git-publish":
      case "bookmark-track":
      case "bookmark-untrack": {
        const preview = await prepareRemote(this.root, action, await this.bookmarks(), operationId, this.withNetwork);
        summary = preview.summary; remoteUrl = preview.remoteUrl; caution = preview.caution;
        break;
      }
      case "git-fetch-all": summary = (await prepareFetchAll(this.root, action)).summary; break;
      case "describe": summary = `Describe ${label(action.revision)}\n\n${action.description}`; break;
      case "new": summary = `Create an empty child of ${label(action.parent)}`; break;
      case "edit": summary = `Make this change the working copy:\n${label(action.revision)}`; break;
      case "absorb": ({ summary, absorb, caution } = await projectedAbsorb(this.root, action, operationId, revisionTrees)); break;
      case "abandon":
      case "rebase": {
        summary = `${action.kind === "abandon" ? "Abandon" : "Rebase"} ${label(action.revision)}\n`;
        if (action.kind === "rebase") summary += `${rebaseTargetSummary(action)}\nScope: ${action.descendants ? "selected revision and descendants" : "selected revision only; descendants fill the gap"}\n`;
        if (action.kind === "rebase" && action.descendants) {
          if (revisionTrees) {
            const scope = await this.previewScope(`${action.revision.commitId}::`, operationId, true, action.revision);
            rebasing = scope.shown;
            movingIds = scope.ids;
          } else rebasing = await this.rebaseScope(action.revision, operationId);
          summary += movingIds
            ? `\n● Will rebase ${movingIds.length} changes, including the source; showing ${rebasing.length}:\n${rebasing.map(r => "● " + label(r)).join("\n")}\n\nTrees show up to 40 revisions.`
            : `\n${rebaseScopeSummary(rebasing)}\n\nTrees show up to 40 revisions; the list above includes the full rebase scope.`;
        } else {
          // Only the selected change moves; the trees mark it.
          if (action.kind === "rebase") rebasing = [action.revision];
          const affected = await logRevisions(this.root, `${action.revision.commitId}::`, operationId, 200);
          summary += `\nAffected revision/descendant context (up to 200):\n${affected.map(label).join("\n")}`;
        }
        if (action.kind === "rebase" && (action.target ?? "onto") !== "onto") {
          const moved = await this.targetMoves(action, operationId, revisionTrees);
          summary += `\n\n${moved.text}`;
          following = moved.shown;
          followingIds = moved.ids;
        }
        summary += "\n\nDescendants may be rewritten and conflicts may result.";
        break;
      }
      case "restore-files": {
        const restore = await this.withRestoredRenames(action);
        summary = await projectedRestore(this.root, restore, operationId);
        prepared = restore;
        break;
      }
      case "squash":
        rebasing = [action.revision];
        summary = `Squash from ${label(action.revision)}\nInto ${label(action.destination)}\nFiles: ${action.files.length ? action.files.join(", ") : "all"}\nThe source is abandoned if emptied.\nDestination description:\n${action.description}\n\n${await this.diff(action.revision, action.files)}`;
        break;
      case "split": {
        const files = await this.files(action.revision);
        if (!action.files.length || action.files.length >= files.length || action.files.some(path => !files.some(file => file.path === path))) throw new Error("Select some, but not all, changed files to split.");
        const refusal = splitRefusal(action);
        if (refusal) throw new Error(refusal);
        summary = `Split ${label(action.revision)}\n\nFirst change: ${action.description}\n${action.files.join("\n")}\n\nSecond change: ${action.secondDescription}\n${files.filter(file => !action.files.includes(file.path)).map(file => file.path).join("\n")}\n\nThe combined file contents are preserved.`;
        break;
      }
      case "bookmark-create": summary = `Create local bookmark ${action.name} at\n${label(action.revision)}`; break;
      case "bookmark-move":
      case "bookmark-delete":
      case "bookmark-rename": {
        const bookmarks = await this.bookmarks();
        const bookmark = bookmarks.find(item => !item.remote && item.name === action.name);
        if (!bookmark) throw new Error("This local bookmark no longer exists. Reload bookmarks.");
        summary = `${action.kind} ${action.name}\nCurrent targets: ${bookmark.targets.join(", ") || "deleted"}`;
        if (action.kind === "bookmark-move") summary += `\nNew target: ${label(action.revision)}`;
        if (action.kind === "bookmark-rename") summary += `\nNew name: ${action.newName}`;
        if (action.kind === "bookmark-delete") {
          const preview = await prepareDeletion(this.root, action, bookmarks);
          summary += `\n${preview.summary}`; remoteUrl = preview.remoteUrl;
        }
        break;
      }
      case "undo":
        if (operationId !== action.operation.id) throw new Error("The latest operation changed. Open operation history again.");
        summary = `Undo this exact operation by applying its inverse:\n\n${await this.operationDiff(action.operation)}`;
        break;
      case "restore": summary = `Restore repository state and local bookmarks to:\n${action.operation.description}\n${action.operation.id.slice(0, 12)} · ${action.operation.time}\n\nLater changes leave the current view but remain in operation history. Remote-tracking state is preserved.`; break;
      default: { const exhaustive: never = action; throw new Error(`Unknown action ${exhaustive}`); }
    }
    // The preview and the command move a renamed file's old path with its new one. Absorb is left out on purpose: jj
    // never absorbs a rename's new path, but given the old path too it moves the old path's deletion into the ancestor
    // and leaves the new file added in the source, splitting the rename. With only the new path the rename stays whole.
    if ((action.kind === "split" || action.kind === "squash") && action.files.length) prepared = { ...action, files: await this.withRenameSources(action.revision, action.files) };
    // Undo, abandon and squash can take edits out of the files on disk, so the review starts with which.
    if (prepared.kind === "undo" || prepared.kind === "abandon" || prepared.kind === "squash") {
      const projected = await projectOperation(this.root, operationId, mutationArgs(prepared));
      summary = await diskChanges(this.root, operationId, projected.operationId) + summary;
    }
    const trees = prepared.kind === "rebase" || prepared.kind === "squash"
      ? await projectedTree(this.root, prepared, operationId, rebasing, following, revisionTrees) : null;
    if (trees?.revisions) {
      if (movingIds) trees.revisions.moving = movingIds;
      if (followingIds) trees.revisions.following = followingIds;
    }
    if (await this.operationId() !== operationId) throw new Error("Repository changed while preparing the preview. Try again.");
    return { action: prepared, operationId, summary: terminalText(summary), trees, ...(absorb && { absorb }), ...(remoteUrl === undefined ? {} : { remoteUrl }), ...(caution ? { caution } : {}) };
  }

  /** Applies a prepared mutation; remote actions return a short report of what changed. */
  async apply(prepared: PreparedMutation): Promise<string | null> {
    await this.status();
    if (await this.operationId() !== prepared.operationId) throw new Error("Repository changed since this preview. Review the action again before applying.");
    if (prepared.action.kind === "git-fetch-all" || prepared.action.kind === "git-fetch") {
      const before = await this.bookmarks();
      let report: string | null;
      try {
        report = prepared.action.kind === "git-fetch-all"
          ? await applyFetchAll(this.root, prepared.action, prepared.operationId, this.withNetwork)
          : await applyRemote(this.root, prepared, before, this.withNetwork);
      } finally { await this.updateAfterFetch(); }
      // The fetch already happened, so failing to read the bookmarks again only leaves its conflicts unreported.
      const after = await this.bookmarks().catch(() => before);
      return report === null ? null : withConflicts(report, newConflicts(before, after));
    }
    if (prepared.remoteUrl !== undefined) return await applyRemote(this.root, prepared, await this.bookmarks(), this.withNetwork);
    const { action, operationId } = prepared;
    // Bookmark changes leave the files alone, so they can run on exactly the reviewed state.
    const pinned = action.kind.startsWith("bookmark-");
    const result = action.kind === "split" ? await runSplit(this.root, action, operationId)
      : await guardedWrite(this.root, operationId, mutationArgs(action), args => run(this.root, args), { pinned });
    return result === "unchanged" ? "Nothing changed" : null;
  }

  /**
   * A fetch runs pinned to the reviewed operation, where jj leaves the files on disk alone. One that rewrites the working
   * copy's change therefore leaves it stale, and every later jj command would fail. apply() read the status just before,
   * so it was not stale already.
   */
  private async updateAfterFetch() {
    try { await this.status(); }
    catch (error) {
      if (/working copy is stale/i.test(error instanceof Error ? error.message : "")) await run(this.root, ["workspace", "update-stale"]);
    }
  }

  /** True while a fetch or push can be stopped with cancelNetwork(). */
  get networkActive() { return this.networkAbort !== null; }

  /** Stops the running fetch or push, if any. */
  cancelNetwork() { this.networkAbort?.abort(); }

  /** Makes only the fetch or push itself cancellable, not the local steps around it such as tracking changes. */
  private readonly withNetwork: NetworkScope = async work => {
    const controller = new AbortController();
    this.networkAbort = controller;
    try {
      this.onNetworkChange?.();
      // A stop queued during validation must precede even the local bookmark
      // edits at the start of a publish or remote deletion.
      if (controller.signal.aborted) throw new CancelledError(false);
      return await work(controller.signal);
    }
    finally { if (this.networkAbort === controller) { this.networkAbort = null; this.onNetworkChange?.(); } }
  };
}

/**
 * jj writes operation IDs in full, 128 hex characters, in descriptions such as "revert operation <id>". They are
 * shortened to the 12 characters jj's op log shows, which still name the operation.
 */
export function shortOperationIds(text: string) {
  return text.replace(/\b[0-9a-f]{64,}\b/g, id => id.slice(0, 12));
}
