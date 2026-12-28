import { isRealRemote, label, pushRoute, type Bookmark, type Mutation, type PreparedMutation, type PublishBookmarks, type Remote, type RemoteMutation, type Revision } from "./model";
import { CancelledError, NETWORK_TIMEOUT_MS, run } from "./jj-process";
import { read } from "./jj-helper";
import { logRevisions } from "./log-snapshot";
import { exactName, mutationArgs, newBookmarkName } from "./mutation";
import { guardedWrite } from "./write";

// jj prints a bookmark or remote name bare, or as a quoted string literal when it is not a plain symbol, such as `"é"`,
// `"a b"` or `"my|origin"`.
const quotedName = String.raw`"(?:[^"\\]|\\.)*"`;
const quotedOrBare = String.raw`${quotedName}|\S+`;
const bookmarkName = String.raw`(${quotedName}|\S+?)`;
function unquote(name: string): string {
  if (!name.startsWith('"')) return name;
  try { return String(JSON.parse(name)); } catch { return name.slice(1, -1); }
}

// jj quotes a remote name that is not a plain symbol, such as `"é"` or `"my|origin"`. The app keeps names unquoted, as
// bookmark remotes are, and mutationArgs quotes each argument for the syntax that argument takes.
export async function remoteList(root: string): Promise<Remote[]> {
  const output = await read(root, { kind: "remotes" }, () => run(root, ["--ignore-working-copy", "git", "remote", "list"]));
  return output.trim().split("\n").filter(Boolean).map(line => {
    const match = new RegExp(String.raw`^(${quotedOrBare})\s+(.+)$`).exec(line);
    if (!match?.[1] || !match[2]) throw new Error("Unexpected jj remote list output.");
    return { name: unquote(match[1]), url: match[2] };
  });
}

/**
 * The remote `jj git push` uses without --remote, when that is exactly one remote. Unset, git.push means the only
 * remote, else origin. Set, it is a name pattern or a list of them (since jj 0.46), and pushes to every remote it
 * matches; the one it matches is the default, and when it matches several, none, or is written in a form
 * {@link namePatternMatcher} doesn't read, there is no default and the app asks.
 */
export async function defaultPushRemote(root: string, remotes: Remote[]): Promise<Remote | undefined> {
  const listed = await run(root, ["--ignore-working-copy", "config", "list", "git.push", "-T", 'json(value) ++ "\\n"']).catch(() => "");
  const line = listed.trim().split("\n").at(-1);
  if (!line) return remotes.length === 1 ? remotes[0] : remotes.find(item => item.name === "origin");
  let value: unknown;
  try { value = JSON.parse(line); } catch { return undefined; }
  const patterns = typeof value === "string" ? [value] : Array.isArray(value) && value.every(item => typeof item === "string") ? value as string[] : [];
  const matchers = patterns.map(namePatternMatcher);
  if (!matchers.length || matchers.some(matcher => !matcher)) return undefined;
  const matched = remotes.filter(remote => matchers.some(matcher => matcher!(remote.name)));
  return matched.length === 1 ? matched[0] : undefined;
}

/**
 * Reads one jj name pattern: `exact:`, `glob:` or `substring:` (each with an `-i` form that ignores ASCII case, as jj
 * does) followed by a name, quoted or bare, or a name alone, which jj treats as a glob. It reads only what jj's grammar
 * (jj-dsl's revset.pest) accepts: a bare name is a jj identifier, so an unquoted `?` is not read; surrounding
 * whitespace is jj's (space, tab, CR, LF, form feed); a double-quoted name takes only the escapes `\"`, `\\`, `\t`,
 * `\r` and `\n`. Anything else, such as `regex:`, `|`, `~`, parentheses, other escapes, or a glob with `**`, a
 * character class or braces, gives undefined rather than a guess.
 */
export function namePatternMatcher(text: string): ((name: string) => boolean) | undefined {
  const parsed = /^[ \t\r\n\f]*(?:(exact|glob|substring)(-i)?:)?("(?:[^"\\]|\\["\\trn])*"|'[^']*'|[\p{XID_Continue}_*/]+(?:(?:\.|-+|\+)[\p{XID_Continue}_*/]+)*)[ \t\r\n\f]*$/u.exec(text);
  if (!parsed) return undefined;
  const [, kind = "glob", insensitive, raw = ""] = parsed;
  const escapes: Record<string, string> = { t: "\t", r: "\r", n: "\n" };
  const value = raw.startsWith('"') ? raw.slice(1, -1).replace(/\\(.)/gs, (_, char: string) => escapes[char] ?? char)
    : raw.startsWith("'") ? raw.slice(1, -1) : raw;
  // jj folds ASCII letters only (str_util's eq_ignore_ascii_case), so é and É stay different.
  const fold = (name: string) => insensitive ? name.replace(/[A-Z]/g, letter => letter.toLowerCase()) : name;
  const wanted = fold(value);
  if (kind === "exact") return name => fold(name) === wanted;
  if (kind === "substring") return name => fold(name).includes(wanted);
  // Only * and ? are read in a glob; `**` (which may match nothing before a /), character classes, braces and
  // escapes are left to jj.
  if (/[[\]{}\\]|\*\*/.test(value)) return undefined;
  // jj matches globs against UTF-8 bytes, so ? is one byte: both sides go through latin1, one character per byte.
  const bytes = (name: string) => Buffer.from(name).toString("latin1");
  const source = bytes(wanted).replace(/[.+^${}()|[\]\\/]/g, "\\$&").replaceAll("*", ".*").replaceAll("?", ".");
  const glob = new RegExp(`^${source}$`, "s");
  return name => glob.test(bytes(fold(name)));
}

// Immutable ancestors are left out, so a change stacked on main is never offered "advance main and push". Conflicted
// bookmarks, local or remote, are left out too, since the push would refuse them.
export async function publishBookmarks(root: string, revision: Revision, bookmarks: Bookmark[]): Promise<PublishBookmarks> {
  const conflicted = new Set(bookmarks.filter(item => item.conflict).map(item => item.name));
  const on = (commitId: string) => bookmarks.filter(item => !item.remote && !conflicted.has(item.name) && item.targets.includes(commitId)).map(item => item.name);
  const here = on(revision.commitId);
  if (here.length) return { names: here, advance: false };
  const ancestors = await logRevisions(root, `heads(::${revision.commitId} & bookmarks() & mutable())`);
  return { names: [...new Set(ancestors.flatMap(item => on(item.commitId)))], advance: true };
}

// The name `jj git push --change` would create, from the templates.git_push_bookmark setting.
export async function generatedBookmarkName(root: string, revision: Revision): Promise<string> {
  const template = (await run(root, ["--ignore-working-copy", "config", "get", "templates.git_push_bookmark"]).catch(() => "")).trim();
  if (!template) return "";
  return (await run(root, ["--ignore-working-copy", "log", "--no-graph", "-r", revision.commitId, "-T", template]).catch(() => "")).trim();
}

type PublishAction = Extract<RemoteMutation, { kind: "git-publish" }>;
function publishState(action: PublishAction, bookmarks: Bookmark[]) {
  const local = bookmarks.find(item => !item.remote && item.name === action.name);
  const remote = bookmarks.find(item => item.remote === action.remote && item.name === action.name);
  if (local?.conflict || remote?.conflict) throw new Error("Resolve this bookmark's conflict before pushing.");
  if (remote && !remote.tracked) throw new Error(`${action.name}@${action.remote} already exists and is not tracked. Track it from the bookmark browser, or choose another name.`);
  return { local, remote, placed: local?.targets.length === 1 && local.targets[0] === action.revision.commitId };
}

// A publish has no dry run to read, so it gets the same caution as a push from the remote bookmark's ancestry.
async function publishCaution(root: string, action: PublishAction, previous: string, operationId: string): Promise<string | undefined> {
  const target = action.revision.commitId;
  if (!previous || previous === target) return undefined;
  if ((await logRevisions(root, `${previous} & ::${target}`, operationId)).length) return undefined;
  const direction = (await logRevisions(root, `${target} & ::${previous}`, operationId)).length ? "backward" : "sideways";
  return `This moves ${action.name}@${action.remote} ${direction}; commits now on the remote bookmark will no longer be reachable from it.`;
}

async function preparePublish(root: string, action: PublishAction, bookmarks: Bookmark[], operationId: string): Promise<{ summary: string; caution?: string }> {
  if (!action.name) throw new Error("Enter a bookmark name.");
  newBookmarkName(action.name);
  const { local, remote, placed } = publishState(action, bookmarks);
  const target = action.revision.commitId;
  const commits = await logRevisions(root, `(::${target} ~ ::remote_bookmarks(remote=${exactName(action.remote)})) ~ root()`, operationId);
  // JJ rejects these at push time, after the bookmark would already have been created.
  const blocked = commits.find(item => item.conflict || !item.description.trim());
  if (blocked) throw new Error(`JJ will not push ${label(blocked)} because it ${blocked.conflict ? "has conflicts. Resolve them" : "has no description. Describe it"} first.`);
  const previous = remote?.targets.join(", ");
  // A bookmark on an ancestor advances. The ancestor's own row proves the ancestry and is not counted.
  const old = !placed && local?.targets.length === 1 ? local.targets[0]! : "";
  const path = old ? await logRevisions(root, `(${old} & ::${target}) | ${old}..${target}`, operationId) : [];
  const advance = path.some(item => item.commitId === old) ? path.length - 1 : 0;
  // Keep each commit on one row. A description body can itself contain
  // headings such as "Tracking:" that look like part of this review.
  const subject = (item: Revision) => label(item).split(/\r?\n/, 1)[0]!;
  let summary = `Publish ${subject(action.revision)}\n\n`;
  const count = `${advance} ${advance === 1 ? "commit" : "commits"}`;
  if (advance) summary += `Advance bookmark ${action.name} by ${count} to this change, then push it.\n  from ${old}\n  to   ${target}\n\n`;
  summary += `Bookmark: ${action.name} (${placed ? "already on this change" : advance ? `advance ${count}` : local?.targets.length ? `move from ${local.targets.join(", ")}` : "create"})\n`;
  summary += `Tracking: ${remote ? "already tracking" : "start tracking"} ${action.name}@${action.remote}\n`;
  summary += `Push:     ${previous === target ? "remote is already up to date" : previous ? `move ${action.name}@${action.remote} from ${previous} to ${target}` : `add ${action.name}@${action.remote} at ${target}`}\n\n`;
  summary += commits.length ? `Commits to publish (${commits.length}):\n${commits.map(item => `  ${subject(item)}`).join("\n")}` : "No new commits to publish.";
  const caution = await publishCaution(root, action, remote?.targets.length === 1 ? remote.targets[0]! : "", operationId);
  return { summary, ...(caution ? { caution } : {}) };
}

// The whole publish is cancellable, so Escape during its local steps stops the push before it starts; the local
// commands themselves never receive the signal, so none of them is interrupted halfway.
async function applyPublish(root: string, action: PublishAction, bookmarks: Bookmark[], operationId: string, signal: AbortSignal): Promise<string> {
  const { local, remote, placed } = publishState(action, bookmarks);
  const interrupted = `Another jj command changed the repository during this publish, so nothing was pushed to ${action.remote}. Check the bookmark ${action.name}, then publish again.`;
  let pinned = operationId;
  if (!placed) pinned = await localStep(root, ["bookmark", ...(local ? ["set", "--allow-backwards"] : ["create"]), "--revision", action.revision.commitId, "--", newBookmarkName(action.name)], pinned, interrupted);
  if (!remote) pinned = await localStep(root, mutationArgs({ kind: "bookmark-track", remote: action.remote, name: action.name }), pinned, interrupted);
  try { return pushReport("Published", action, await network(root, ["--at-op", pinned, ...mutationArgs(action)], signal)); }
  catch (error) {
    const kept = `The local bookmark ${action.name} is set and tracks ${action.remote}`;
    if (error instanceof CancelledError && !error.started) throw new Error(`Publish cancelled before the push started; nothing was sent to ${action.remote}.\n${kept}. Publish again to push it.`);
    const reason = error instanceof CancelledError ? "Push cancelled. The remote may already have the new target; fetch to check" : error instanceof Error ? error.message : String(error);
    throw new Error(`${reason}\n${kept}; only the push failed. Publish again to retry.`);
  }
}

type DeleteAction = Extract<Mutation, { kind: "bookmark-delete" }>;
const plural = (count: number, one: string, many: string) => count === 1 ? one : many;
const listed = (items: string[]) => items.length < 3 ? items.join(" and ") : `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`;
/** The remotes that track a bookmark: those a later push of its deletion would delete it on. */
function trackingRemotes(name: string, bookmarks: Bookmark[]): Bookmark[] {
  return bookmarks.filter(item => item.name === name && isRealRemote(item) && item.tracked && item.targets.length);
}
// Identifies the remotes a reviewed deletion pushes to, so apply refuses if any of them was removed or repointed.
const deletionKey = (remotes: Remote[]) => remotes.map(item => `${item.name} ${item.url}`).join("\n");
async function deletionRemotes(root: string, action: DeleteAction): Promise<Remote[]> {
  const configured = await remoteList(root);
  return (action.remotes ?? []).map(name => {
    const remote = configured.find(item => item.name === name);
    if (!remote) throw new Error("This Git remote no longer exists. Reload remotes.");
    return remote;
  });
}

// A dry run cannot show the push of a deletion that has not happened yet, so the review is computed from bookmark state.
// The review names every remote that tracks the bookmark, since a later push to any of them would delete it there.
export async function prepareDeletion(root: string, action: DeleteAction, bookmarks: Bookmark[]): Promise<{ summary: string; remoteUrl?: string }> {
  const tracked = trackingRemotes(action.name, bookmarks);
  const there = tracked.map(item => `${action.name}@${item.remote}`);
  if (!action.push) return { summary: tracked.length ? `Local deletion only. ${listed(there)} ${plural(tracked.length, "stays on the remote, where a later push of this bookmark would delete it", "stay on their remotes, where a later push of this bookmark to each would delete it there")}.` : "Local deletion only. Remote bookmarks are not pushed." };
  const chosen = action.remotes ?? [];
  const missing = chosen.find(remote => !tracked.some(item => item.remote === remote));
  if (missing !== undefined || !chosen.length) throw new Error(`${action.name}@${missing ?? "a remote"} is no longer a tracked remote bookmark. Reload bookmarks.`);
  const added = tracked.filter(item => !chosen.includes(item.remote));
  if (added.length) throw new Error(`${listed(added.map(item => `${action.name}@${item.remote}`))} now ${plural(added.length, "tracks", "track")} this bookmark too. Reload bookmarks.`);
  const remotes = await deletionRemotes(root, action);
  const line = (remote: Remote) => `delete ${action.name}@${remote.name}, last fetched at ${tracked.find(item => item.remote === remote.name)!.targets.join(", ")}`;
  const where = remotes.length === 1
    ? `Then push the deletion to ${remotes[0]!.name} (${remotes[0]!.url}):\n  ${line(remotes[0]!)}`
    : `Then push the deletion to each of the ${remotes.length} remotes that track it, one at a time:\n${remotes.map(remote => `  ${remote.name} (${remote.url}): ${line(remote)}`).join("\n")}\n\nIf a push fails, the remotes before it keep the deletion and the ones after it are not pushed.`;
  const names = listed(remotes.map(item => item.name));
  return { remoteUrl: deletionKey(remotes), summary: `${where}\n\nDeleting the bookmark on ${names} cannot be undone locally. Undo does not bring back the local bookmark either: the deletion and the ${plural(remotes.length, "push", "pushes")} are separate operations, and undo reverts the ${plural(remotes.length, "push", "last push")}, which changes nothing here. To get the local bookmark back, restore the operation before the deletion from operation history. JJ rejects a push if the remote changed since the last fetch.` };
}

/**
 * Deletes the bookmark locally, then pushes the deletion to each remote in turn, under one cancellable scope. Each push
 * is pinned to the operation before it, starting from the local deletion, so a concurrent jj command stops the rest
 * instead of being pushed with them. Like fetch-all, a failure or cancel says exactly which remotes were pushed.
 */
async function applyDeletion(root: string, action: DeleteAction, remotes: string[], operationId: string, signal: AbortSignal): Promise<string> {
  const name = action.name;
  const retry = `To retry, open the bookmark browser and choose ${name}, then Push deletion. To keep the bookmark instead, restore the operation before the deletion from operation history.`;
  const done: string[] = [];
  const was: string[] = [];
  const left = () => remotes.slice(done.length);
  // A push cancelled after it started may or may not have deleted its remote bookmark, so that one is left out.
  const kept = (uncertain = false) => {
    const rest = left().slice(uncertain ? 1 : 0).map(remote => `${name}@${remote}`);
    const gone = `The local bookmark ${name} was deleted${done.length ? `, and so was ${listed(done.map(remote => `${name}@${remote}`))}` : ""}`;
    return rest.length ? `${gone}, but ${listed(rest)} still ${plural(rest.length, "exists", "exist")}` : gone;
  };
  const interrupted = () => `Another jj command changed the repository during this deletion, so nothing was pushed to ${listed(left())}. ${kept()}. ${retry}`;
  let pinned = await localStep(root, mutationArgs(action), operationId, interrupted());
  for (const remote of remotes) {
    const others = remotes.length > 1 && left().length > 1 ? ` Not pushed: ${left().slice(1).join(", ")}.` : "";
    try {
      const output = await network(root, ["--at-op", pinned, ...mutationArgs({ kind: "git-push", remote, name })], signal);
      assertMatched(name, remote, output);
      done.push(remote);
      const change = pushChanges(output).find(item => item.name === name);
      if (change?.kind === "delete") was.push(remotes.length === 1 ? short(change.from) : `${short(change.from)} on ${remote}`);
      if (left().length) pinned = await nextOperation(root, pinned, interrupted());
    }
    catch (error) {
      if (done.includes(remote)) throw error;
      if (error instanceof CancelledError && !error.started) throw new Error(`Deletion cancelled before the push to ${remote} started; nothing was sent to ${remote}.${others}\n${kept()}. ${retry}`);
      if (error instanceof CancelledError) throw new Error(`Push cancelled. ${name}@${remote} may already be deleted; fetch to check.${others}\n${kept(true)}. ${retry}`);
      throw new Error(`${error instanceof Error ? error.message : String(error)}\n${kept()}; only the push${remotes.length > 1 ? ` to ${remote}` : ""} failed.${others} ${retry}`);
    }
  }
  return `Deleted ${name} here and on ${remotes.join(", ")}${was.length ? `\nwas ${was.join(", ")}` : ""}`;
}

/**
 * Runs one local step of a publish or remote deletion and returns the operation it created, which the push is then pinned to.
 * That operation must directly follow `parent`, starting from the reviewed one: if another jj process wrote in between,
 * the head would include its changes and the push would publish them, so `interrupted` is thrown instead. The step
 * ignores the working copy so that a snapshot of file edits cannot slip in as an operation of its own.
 */
async function localStep(root: string, args: string[], parent: string, interrupted: string): Promise<string> {
  // Pinned, so a move of the same bookmark in between becomes a conflict jj reports instead of being overwritten.
  await run(root, ["--ignore-working-copy", "--at-op", parent, ...args]);
  return await nextOperation(root, parent, interrupted);
}

/** The operation the last command created, which must directly follow `parent`, or `interrupted` is thrown. */
async function nextOperation(root: string, parent: string, interrupted: string): Promise<string> {
  const output = await run(root, ["--ignore-working-copy", "op", "log", "--no-graph", "--limit", "1", "-T", 'id ++ " " ++ parents.map(|p| p.id()).join(",")']);
  const [id = "", parents = ""] = output.trim().split(" ");
  // jj makes no operation when there was nothing to change, such as deleting a bookmark that is already deleted.
  if (id !== parent && parents !== parent) throw new Error(interrupted);
  return id;
}

/** Runs the network part of a remote action, giving it the signal that cancels it. */
export type NetworkScope = <T>(work: (signal: AbortSignal) => Promise<T>) => Promise<T>;
const uncancellable: NetworkScope = work => work(new AbortController().signal);

// jj refuses these before it contacts the remote, and its own hint says what to do, so they get no network hint.
const localRefusal = /^Error: (?:Refusing to create new remote bookmark|Non-tracking remote bookmark|No git remote named|No git remotes to fetch from|Won't push commit|Bookmark .+ is conflicted)/m;

/** The hint for a failed fetch or push, or "" when jj refused it locally and the failure did not come from the remote. */
export function remoteFailureHint(message: string): string {
  return localRefusal.test(message) ? "" : "Remote operation failed. For authentication, configure Git credentials or SSH in your terminal. After a rejected push, fetch and push again. If the connection was interrupted, fetch to check the remote before retrying.";
}

// A large fetch can take minutes, so network commands get a long backstop timeout and the caller cancels them through the signal.
async function network(root: string, args: string[], signal?: AbortSignal): Promise<string> {
  try { return await run(root, args, true, {}, { timeoutMs: NETWORK_TIMEOUT_MS, signal, killTree: true }); }
  catch (error) {
    if (error instanceof CancelledError) throw error;
    // jj announces a fetch on stderr before it starts ("Fetching from Git remotes: origin"); a failure is the rest.
    const message = (error instanceof Error ? error.message : String(error)).replace(/^Fetching from Git remotes: .*\n/m, "");
    const hint = remoteFailureHint(message);
    throw new Error(hint ? `${message}\n${hint}` : message);
  }
}

export interface PushChange { name: string; kind: "add" | "forward" | "backward" | "sideways" | "delete"; from?: string; to?: string }


/** Reads the bookmark lines `jj git push` prints, with or without --dry-run. */
export function pushChanges(output: string): PushChange[] {
  const changes: PushChange[] = [];
  const pattern = new RegExp(String.raw`^\s*bookmark: ${bookmarkName} \[(?:add to ([0-9a-f]+)|move (forward|backward|sideways) from ([0-9a-f]+) to ([0-9a-f]+)|delete from ([0-9a-f]+))\]`);
  for (const line of output.split("\n")) {
    const match = pattern.exec(line);
    if (!match) continue;
    const [, quoted = "", added, direction, from, to, deleted] = match;
    const name = unquote(quoted);
    if (added) changes.push({ name, kind: "add", to: added });
    else if (deleted) changes.push({ name, kind: "delete", from: deleted });
    else changes.push({ name, kind: direction as PushChange["kind"], from, to });
  }
  return changes;
}

const short = (id = "") => id.slice(0, 8);
function describeChange(change: PushChange): string {
  switch (change.kind) {
    case "add": return `added at ${short(change.to)}`;
    case "delete": return `deleted (was ${short(change.from)})`;
    default: return `moved ${change.kind} ${short(change.from)} → ${short(change.to)}`;
  }
}

// jj prints this, and no bookmark line, when the remote already has the pushed target.
const unchanged = (output: string) => /^Nothing changed\.$/m.test(output);

// jj also prints "Nothing changed." when --bookmark matched no bookmark at all, after this warning. That push did
// nothing, so it is a failure, never "already up to date".
function assertMatched(name: string, remote: string, output: string): void {
  if (/^Warning: No matching bookmarks/m.test(output)) throw new Error(`jj found no bookmark named ${name} to push to ${remote}, so nothing was pushed. Reload bookmarks.\n${output.trim()}`);
}

/**
 * Why a push should stop for review: it deletes the remote bookmark or drops commits from it.
 * A dry run whose effect on the bookmark cannot be read also stops, so an unexpected output format fails safe. A dry
 * run that matched no bookmark throws.
 */
export function pushCaution(name: string, remote: string, dryRun: string): string | undefined {
  assertMatched(name, remote, dryRun);
  const change = pushChanges(dryRun).find(item => item.name === name);
  if (!change) return unchanged(dryRun) ? undefined : `jj's dry run does not say how this push changes ${name}@${remote}; check its output below.`;
  if (change.kind === "delete") return `This deletes ${change.name} on ${remote}.`;
  if (change.kind === "backward" || change.kind === "sideways") return `This moves ${change.name}@${remote} ${change.kind}; commits now on the remote bookmark will no longer be reachable from it.`;
  return undefined;
}

function pushReport(verb: string, action: { remote: string; name: string }, output: string): string {
  assertMatched(action.name, action.remote, output);
  const change = pushChanges(output).find(item => item.name === action.name);
  if (change) return `${verb} ${action.name} to ${action.remote}\n${describeChange(change)}`;
  return unchanged(output) ? `${action.name} is already up to date on ${action.remote}` : `${verb} ${action.name} to ${action.remote}`;
}

/** Reads the bookmark lines `jj git fetch` prints, such as `bookmark: main@origin [updated] tracked`. */
function fetchedBookmarks(output: string): { name: string; state: string }[] {
  return [...output.matchAll(new RegExp(String.raw`^bookmark: ${bookmarkName}@(?:${quotedOrBare}) +\[(\w+)\]`, "gm"))].map(match => ({ name: unquote(match[1] ?? ""), state: match[2] ?? "" }));
}

function changedReport(fetched: string, changes: string[]): string {
  if (!changes.length) return `Fetched ${fetched}\nalready up to date`;
  const shown = changes.slice(0, 3).join(", ");
  return `Fetched ${fetched} · ${changes.length} bookmark${changes.length === 1 ? "" : "s"} changed\n${shown}${changes.length > 3 ? `, +${changes.length - 3} more` : ""}`;
}

/** The local bookmarks conflicted after a fetch that were not before it, which the fetch report names. */
export function newConflicts(before: Bookmark[], after: Bookmark[]): string[] {
  const was = new Set(before.filter(item => !item.remote && item.conflict).map(item => item.name));
  return after.filter(item => !item.remote && item.conflict && !was.has(item.name)).map(item => item.name);
}

/**
 * Adds a line naming the bookmarks a fetch left conflicted to its report. jj's own fetch output says only that the
 * remote bookmark was updated, so without this a conflict reads as an ordinary update. It is a line of its own so the
 * first line still fits on one row of the revision panel.
 */
export function withConflicts(report: string, conflicted: string[]): string {
  if (!conflicted.length) return report;
  return `${report}\nnow conflicted: ${conflicted.slice(0, 3).join(", ")}${conflicted.length > 3 ? `, +${conflicted.length - 3} more` : ""}`;
}

/** Summarizes what one fetch changed. */
export function fetchReport(remote: string, output: string): string {
  return changedReport(remote, fetchedBookmarks(output).map(item => `${item.name} ${item.state}`));
}

/**
 * Summarizes a fetch from several remotes, naming each bookmark with its remote since the same name can come from more
 * than one. The first line counts the remotes rather than naming them, which keeps the status message short; the menu
 * entry and the running status already named them.
 */
export function fetchAllReport(results: { remote: string; output: string }[]): string {
  return changedReport(`${results.length} remote${results.length === 1 ? "" : "s"}`, results.flatMap(({ remote, output }) => fetchedBookmarks(output).map(item => `${item.name}@${remote} ${item.state}`)));
}

type FetchAllAction = Extract<Mutation, { kind: "git-fetch-all" }>;
const remoteKey = (remotes: Remote[]) => remotes.map(item => `${item.name} ${item.url}`).sort().join("\n");

// The remotes as configured now must be the ones the user chose to fetch from, so a remote added, removed or
// repointed in another terminal is never fetched without being seen.
async function assertSameRemotes(root: string, action: FetchAllAction): Promise<void> {
  if (!action.remotes.length) throw new Error("No Git remotes configured. Add one with jj git remote add in your terminal.");
  if (remoteKey(await remoteList(root)) !== remoteKey(action.remotes)) throw new Error("Remote configuration changed since these remotes were listed. Open the Git menu again.");
}

export async function prepareFetchAll(root: string, action: FetchAllAction): Promise<{ summary: string }> {
  await assertSameRemotes(root, action);
  const list = action.remotes.map(item => `  ${item.name}  ${item.url}`).join("\n");
  return { summary: `Fetch from all ${action.remotes.length} remotes, one at a time:\n${list}\n\nFetch bookmarks and commits from each remote. Tracked bookmarks may update local bookmarks and the working copy. No local commits are pushed.` };
}

/**
 * Fetches each remote in turn, under one cancellable scope. A single `jj git fetch` with several --remote flags stops
 * at the first remote that fails and leaves what the others fetched to be imported by whichever jj command runs next,
 * so fetching one remote at a time is what lets a failure or a cancel say exactly which remotes were fetched.
 */
export async function applyFetchAll(root: string, action: FetchAllAction, operationId: string, scope = uncancellable): Promise<string> {
  await assertSameRemotes(root, action);
  const results: { remote: string; output: string }[] = [];
  const progress = (failed: string) => {
    const rest = action.remotes.slice(results.length + 1).map(item => item.name);
    return [results.length ? `Fetched ${results.map(item => item.remote).join(", ")}.` : "Nothing was fetched.",
      `${failed}${rest.length ? `; not fetched: ${rest.join(", ")}` : ""}.`].join(" ");
  };
  return await scope(async signal => {
    for (const remote of action.remotes) {
      // Only the first fetch is pinned to the reviewed operation; each later one builds on the operation the previous
      // fetch created, since pinning them all to the same operation would fork the operation log.
      // Those skip the working copy, which the first may have left stale; Repository.apply updates it at the end.
      const pin = results.length ? ["--ignore-working-copy"] : ["--at-op", operationId];
      try { results.push({ remote: remote.name, output: await network(root, [...pin, ...mutationArgs({ kind: "git-fetch", remote: remote.name })], signal) }); }
      catch (error) {
        if (error instanceof CancelledError) throw new Error(`Fetch cancelled. ${progress(`Cancelled during ${remote.name}`)}`);
        throw new Error(`${error instanceof Error ? error.message : String(error)}\n${progress(`Failed on ${remote.name}`)}`);
      }
    }
    return fetchAllReport(results);
  });
}

export async function prepareRemote(root: string, action: RemoteMutation, bookmarks: Bookmark[], operationId: string, scope = uncancellable) {
  const remote = (await remoteList(root)).find(item => item.name === action.remote);
  if (!remote) throw new Error("This Git remote no longer exists. Reload remotes.");
  let summary = `Remote: ${remote.name}\nURL: ${remote.url}\n\n`;
  let caution: string | undefined;
  if (action.kind === "git-fetch") {
    summary += "Fetch bookmarks and commits from this remote. Tracked bookmarks may update local bookmarks and the working copy. No local commits are pushed.";
  } else if (action.kind === "git-publish") {
    const publish = await preparePublish(root, action, bookmarks, operationId);
    caution = publish.caution;
    summary = `${caution ? `Warning: ${caution}\n\n` : ""}${summary}${publish.summary}`;
    summary += "\n\nThis publishes commits to the remote. Local undo cannot undo a push. JJ rejects a push if the remote changed since the last fetch.";
  } else if (action.kind === "git-push") {
    const local = bookmarks.find(item => !item.remote && item.name === action.name);
    const previous = bookmarks.find(item => item.remote === remote.name && item.name === action.name);
    if (!local && !previous?.tracked) throw new Error("No local or tracked deleted bookmark to push.");
    if (local?.conflict || previous?.conflict) throw new Error("Resolve this bookmark's conflict before pushing.");
    const route = pushRoute(action.name, remote.name, bookmarks);
    if (route.kind === "refuse") throw new Error(route.reason);
    if (route.kind === "publish") throw new Error(`${action.name} tracks ${route.tracking.join(", ")}, so jj will not create ${action.name}@${remote.name} until it is tracked. Push it from Git remotes › ${remote.name} › Push bookmark, which tracks it first.`);
    summary += `Push only bookmark: ${action.name}\nLast fetched target: ${previous?.targets.join(", ") || "(absent)"}\nNew target: ${local?.targets.join(", ") || "(delete remote bookmark)"}\n\n`;
    const dryRun = await scope(signal => network(root, ["--at-op", operationId, ...mutationArgs(action), "--dry-run"], signal));
    caution = pushCaution(action.name, remote.name, dryRun);
    if (caution) summary = `Warning: ${caution}\n\n${summary}`;
    summary += dryRun;
    summary += "\nThis publishes commits to the remote. Local undo cannot undo a push. JJ rejects a push if the remote changed since the last fetch.";
  } else {
    const bookmark = bookmarks.find(item => item.remote === remote.name && item.name === action.name);
    if (!bookmark) throw new Error("This remote bookmark no longer exists. Fetch and reload bookmarks.");
    summary += `${action.kind === "bookmark-track" ? "Track" : "Untrack"} ${action.name}@${remote.name}\nTargets: ${bookmark.targets.join(", ")}\n\n`;
    const local = bookmarks.some(item => !item.remote && item.name === action.name && item.targets.length);
    summary += action.kind === "bookmark-track"
      ? "Import this remote bookmark as a local bookmark. Future fetches update it; a differing local bookmark may become conflicted."
      : local ? "Stop propagating future remote updates to the local bookmark. The local bookmark and remote target remain."
      // Untracking is what drops a pending deletion: jj only pushes the deletion of a bookmark it still tracks.
      : `There is no local bookmark ${action.name}: it was deleted here, and a push would delete ${action.name}@${remote.name} on the remote too. Untracking cancels that: ${action.name}@${remote.name} stays on the remote, and a later push will no longer delete it.`;
  }
  return { summary, remoteUrl: remote.url, ...(caution ? { caution } : {}) };
}

/** Applies a reviewed remote action and returns a short report of what changed, or null for tracking changes. */
export async function applyRemote(root: string, prepared: PreparedMutation, bookmarks: Bookmark[], scope = uncancellable): Promise<string | null> {
  const action = prepared.action;
  if (action.kind === "bookmark-delete") {
    const remotes = await deletionRemotes(root, action);
    if (!remotes.length || deletionKey(remotes) !== prepared.remoteUrl) throw new Error("Remote configuration changed since this preview. Review the action again.");
    return await scope(signal => applyDeletion(root, action, remotes.map(item => item.name), prepared.operationId, signal));
  }
  if (!("remote" in action)) throw new Error("Expected a remote action.");
  const remote = (await remoteList(root)).find(item => item.name === action.remote);
  if (!remote || remote.url !== prepared.remoteUrl) throw new Error("Remote configuration changed since this preview. Review the action again.");
  if (action.kind === "git-publish") return await scope(signal => applyPublish(root, action, bookmarks, prepared.operationId, signal));
  // Pin the operation so concurrent local edits cannot change the reviewed push targets.
  const args = ["--at-op", prepared.operationId, ...mutationArgs(action)];
  if (action.kind === "git-fetch") {
    try { return fetchReport(action.remote, await scope(signal => network(root, args, signal))); }
    catch (error) { if (error instanceof CancelledError) throw new Error("Fetch cancelled."); throw error; }
  }
  if (action.kind === "git-push") {
    try { return pushReport("Pushed", action, await scope(signal => network(root, args, signal))); }
    catch (error) {
      if (error instanceof CancelledError) throw new Error(error.started ? `Push cancelled. ${action.name}@${action.remote} may already have the new target; fetch to check before pushing again.` : `Push cancelled before it started; nothing was sent to ${action.remote}.`);
      throw error;
    }
  }
  await guardedWrite(root, prepared.operationId, mutationArgs(action), args => run(root, args), { pinned: true });
  return null;
}
