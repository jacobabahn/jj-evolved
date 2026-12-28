import { readdir, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { CancelledError, run } from "./jj-process";
import { CompletedWithWarning } from "./model";

/**
 * jj commands that change the repository. Between the check of a reviewed action and jj's own start, a saved file or another
 * jj command can still rewrite the revisions it names. jj accepts the commit ID of a rewritten revision, so without a guard
 * it would change the old version beside the new one, or change nothing, and exit 0 either way.
 */

const commitId = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
/** Makes jj refuse a revision argument that is no longer visible. Other arguments are quoted or prefixed, so none is a bare commit ID. */
export function guarded(args: string[]): string[] {
  return args.map(arg => commitId.test(arg) ? `exactly(${arg} & ::visible_heads(), 1)` : arg);
}

const MARKER = "--config=jje.write=";
/** Identifies one command in jj's operation log, where another command can look the same. It is not a jj setting. */
function newMarker(): string {
  return MARKER + String(Math.floor(Math.random() * 9e11) + 1e11);
}

/** The arguments jj recorded for an operation, as the user would have typed them: without the marker and the guards. */
export function readableOperation(text: string): string {
  // Only jj's own args line, which comes before the changes; the same text in a diff stays as it is.
  return text.replace(/^args: .*$/m, line => line
    .replace(/ '--config=jje\.write=\d+'/, "")
    .replace(/'exactly\(([0-9a-f]{40}|[0-9a-f]{64}) & ::visible_heads\(\), 1\)'/g, "$1")
    .replace(/([a-z][a-z0-9+.-]*:\/\/[^\s:@\/']*):[^\s@\/']+@/gi, "$1:***@"));
}

export const REWRITTEN = "This change was rewritten after you reviewed it, by a saved file or another jj command. Nothing was changed. Review the action again.";

interface OperationRow { id: string; parents: string[]; snapshot: boolean; ours: boolean }
const LOOKBACK = 20;
async function operationsSince(root: string, marker: string): Promise<OperationRow[]> {
  const output = await run(root, ["--ignore-working-copy", "op", "log", "--no-graph", "--limit", String(LOOKBACK), "-T",
    `"[" ++ json(self.id()) ++ "," ++ json(self.parents().map(|p| p.id())) ++ "," ++ json(self.snapshot()) ++ "," ++ json(self.attributes()) ++ "]\\n"`]);
  return output.split("\n").filter(Boolean).map(line => {
    const [id, parents, snapshot, attributes] = JSON.parse(line) as [string, string[], boolean, string];
    return { id, parents, snapshot,
      // The snapshot our own command takes first records the same arguments, but it isn't the action.
      ours: !snapshot && String(attributes).includes(`'${marker}'`) };
  });
}

/** What jj's operation log says about one write. `alone` is false when anything but jj's own snapshot came in between. */
type Outcome = { kind: "none" } | { kind: "done"; alone: boolean };
async function outcome(root: string, reviewed: string, marker: string, snapshotsAllowed: boolean): Promise<Outcome> {
  const rows = await operationsSince(root, marker);
  const byId = new Map(rows.map(row => [row.id, row]));
  const ours = rows.find(row => row.ours);
  if (!ours) {
    if (reviewed !== rows[0]?.id && !byId.has(reviewed)) throw new Error("The reviewed operation is too far back.");
    return { kind: "none" };
  }
  const chain = new Set([ours.id]);
  let at: OperationRow | undefined = ours;
  for (;;) {
    const parent: string | undefined = at.parents.length === 1 ? at.parents[0] : undefined;
    if (parent === undefined) return { kind: "done", alone: false };
    if (parent === reviewed) break;
    at = byId.get(parent);
    if (!at?.snapshot || !snapshotsAllowed) return { kind: "done", alone: false };
    chain.add(at.id);
  }
  // Another command that started from the same state is a sibling, which jj has merged with ours.
  const sibling = rows.some(row => !chain.has(row.id) && row.parents.some(id => id === reviewed || id !== ours.id && chain.has(id)));
  return { kind: "done", alone: !sibling };
}

const BETWEEN = "but another jj command or a saved file changed the repository at the same moment. Check the graph: a change may have two versions, or others may have moved. The operation history shows both steps.";
const text = (error: unknown) => error instanceof Error ? error.message : String(error);

/**
 * Runs a write once and confirms from jj's operation log what it did, whatever its exit code: jj can fail after it has
 * committed, and can exit 0 without doing anything. Answers "unchanged" when jj made no operation.
 */
export async function guardedWrite(root: string, reviewed: string, args: string[], start: (args: string[]) => Promise<unknown>, settings: { pinned?: boolean } = {}): Promise<"changed" | "unchanged"> {
  const marker = newMarker(), command = guarded(args);
  const hasGuard = command.some((arg, index) => arg !== args[index]);
  let failure: unknown;
  try { await start([marker, ...(settings.pinned ? ["--ignore-working-copy", "--at-op", reviewed] : []), ...command]); }
  catch (error) { failure = error ?? new Error("jj command failed."); }
  let result: Outcome;
  try { result = await outcome(root, reviewed, marker, hasGuard); }
  catch (error) {
    throw new CompletedWithWarning(`${failure ? `${text(failure)}\n` : ""}Whether this action was applied could not be checked. Look at the graph before repeating it.\n${text(error)}`);
  }
  if (result.kind === "none") {
    if (!failure) return "unchanged";
    if (/revset has fewer than the expected 1 revisions/.test(text(failure))) throw new Error(REWRITTEN);
    throw failure;
  }
  if (failure) throw new CompletedWithWarning(`The action was applied, but jj then reported an error. Do not repeat it; check the graph and jj status.\n${text(failure)}`);
  if (!result.alone) throw new CompletedWithWarning(`The action was applied, ${BETWEEN}`);
  return "changed";
}

/** Like guardedWrite, for a command that hands the terminal to an editor, which can stay open for minutes. */
export async function editorWrite(root: string, reviewed: string, args: string[], start: (args: string[]) => Promise<unknown>): Promise<void> {
  const began = Date.now();
  try { await guardedWrite(root, reviewed, args, start); }
  catch (error) {
    if (error instanceof CompletedWithWarning || error instanceof CancelledError || text(error) === REWRITTEN) throw error;
    // jj names the kept text on the terminal, which the app then draws over.
    const kept = await keptDraft(began);
    if (kept && !text(error).includes(kept)) throw new Error(`${text(error)}\njj kept its editor file, with anything you saved in it: ${kept}`);
    throw error;
  }
}

async function keptDraft(since: number): Promise<string | null> {
  const directory = tmpdir();
  let newest: { path: string; time: number } | null = null;
  for (const name of await readdir(directory).catch(() => [])) {
    if (!/^editor-.*\.jjdescription$/.test(name)) continue;
    const path = join(directory, name), info = await stat(path).catch(() => null);
    if (info && info.mtimeMs >= since - 1000 && info.mtimeMs > (newest?.time ?? 0)) newest = { path, time: info.mtimeMs };
  }
  return newest?.path ?? null;
}

/** The files an action would change on disk: how the working copy differs between the reviewed operation and its preview. */
export async function diskChanges(root: string, before: string, after: string): Promise<string> {
  if (before === after) return "";
  const output = await run(root, ["--ignore-working-copy", "--at-op", after, "diff", "--from", `at_operation(${before}, @)`, "--to", "@",
    "-T", `"[" ++ json(self.status()) ++ "," ++ json(self.source().path()) ++ "," ++ json(self.path()) ++ "]\\n"`]);
  const deleted = new Set<string>(), written = new Set<string>();
  for (const line of output.split("\n").filter(Boolean)) {
    const [status, source, path] = JSON.parse(line) as [string, string, string];
    if (status === "removed") deleted.add(path);
    else { written.add(path); if (status === "renamed") deleted.add(source); }
  }
  for (const path of written) deleted.delete(path);
  const lines = (paths: Set<string>, what: string) => [...paths].slice(0, 20).map(path => `  ${what} ${/[\x00-\x1f\x7f-\x9f]/.test(path) ? JSON.stringify(path) : path}`)
    .concat(paths.size > 20 ? [`  …and ${paths.size - 20} more ${what}`] : []);
  const count = deleted.size + written.size;
  return count ? `This changes ${count} ${count === 1 ? "file" : "files"} in your working folder:\n${[...lines(deleted, "deleted"), ...lines(written, "rewritten")].join("\n")}\n\n` : "";
}
