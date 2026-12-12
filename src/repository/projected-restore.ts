import { label, shortChangeId, type Mutation } from "./model";
import { run } from "./jj-process";
import { logRevisions } from "./log-snapshot";
import { literalPath, mutationArgs } from "./mutation";
import { projectOperation } from "./projected-operation";

const descendantLimit = 200;

/**
 * The review of restoring files: the source, the destination change, each path it overwrites, and the diff it makes to
 * the destination, read from the restore projected at `operationId` without changing the repository or the working copy.
 * The old path of each renamed file, in `action.renameSources`, is listed and restored with it.
 */
export async function projectedRestore(root: string, action: Extract<Mutation, { kind: "restore-files" }>, operationId: string): Promise<string> {
  const { revision, from } = action;
  const files = [...action.files, ...action.renameSources ?? []];
  const paths = files.map(literalPath);
  const [parents, descendants, projected] = await Promise.all([
    from ? Promise.resolve([]) : logRevisions(root, `parents(${revision.commitId})`, operationId),
    logRevisions(root, `${revision.commitId}+::`, operationId, descendantLimit + 1),
    projectOperation(root, operationId, mutationArgs(action)),
  ]);
  const source = from ? label(from)
    : parents.length === 1 ? `its parent ${label(parents[0]!)}`
    : `the merge of its parents\n${parents.map(parent => `  ${label(parent)}`).join("\n")}`;
  const unchanged = projected.operationId === operationId;
  // The destination keeps its change ID, so at the projected operation it names the restored commit.
  const compare = (format: string[]) => run(root, ["--ignore-working-copy", "--at-op", projected.operationId, "diff",
    "--from", revision.commitId, "--to", revision.changeId, ...format, "--", ...paths]);
  const [changed, diff] = unchanged ? ["", ""] : await Promise.all([
    compare(["-T", `'[' ++ json(path) ++ ',' ++ json(status) ++ ',' ++ json(source.path()) ++ ']\n'`]),
    compare(["--git"]),
  ]);
  const touched = new Map<string, string>();
  for (const line of changed.split("\n").filter(Boolean)) {
    const [path, status, old] = JSON.parse(line) as [string, string, string];
    // Undoing a rename removes its current path and restores the old one.
    if (status === "renamed") touched.set(old, "removed");
    touched.set(path, status);
  }
  const count = files.length === 1 ? "this path" : `these ${files.length} paths`;
  const overwrite = files.every(path => touched.get(path) === "modified");
  const listed = files.map(path => {
    if (overwrite) return `  ${path}`;
    switch (touched.get(path)) {
      case "removed": return `  Delete ${path} (absent from the source)`;
      case "modified": return `  Overwrite ${path}`;
      case undefined: return `  ${path}  (already matches the source)`;
      default: return `  Restore ${path}`;
    }
  }).join("\n");
  const shown = descendants.slice(0, descendantLimit);
  const rebased = unchanged || !descendants.length ? "No descendants are rebased."
    : `Descendants of ${shortChangeId(revision)} are rebased onto the result (${descendants.length > descendantLimit ? `more than ${descendantLimit}` : descendants.length}):\n${shown.map(item => "↳ " + label(item)).join("\n")}`;
  return [
    `From ${source}\nInto ${label(revision)}`,
    overwrite ? `Overwrites ${count} in ${shortChangeId(revision)} with the source's content:\n${listed}`
      : `Paths in ${shortChangeId(revision)}:\n${listed}`,
    rebased,
    projected.diagnostics,
    unchanged ? "Nothing to restore. The files already match the source." : `Changes to ${shortChangeId(revision)}:\n${diff.trim()}`,
  ].filter(Boolean).join("\n\n");
}
