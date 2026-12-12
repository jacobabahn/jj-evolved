import { run } from "./jj-process";

export async function projectOperation(root: string, operationId: string, args: string[]) {
  const output = await run(root, ["--at-op", operationId, "--no-integrate-operation", ...args], true);
  const announcement = /Operation left uncommitted because --no-integrate-operation was requested: ([0-9a-f]+)/;
  const projectedOperation = output.match(announcement)?.[1];
  if (!projectedOperation && !output.includes("Nothing changed.")) {
    throw new Error("jj did not return a preview operation ID. Cannot inspect the result.");
  }
  return { operationId: projectedOperation || operationId, diagnostics: output.replace(announcement, "").trim() };
}

/** Compare only the commits replaced or introduced by the detached operation.
 * A rewrite can conflict siblings outside the source stack, and JJ's diagnostic
 * counts conflict roots rather than every newly conflicted revision. */
export async function projectedConflicts(root: string, before: string, after: string): Promise<number> {
  if (before === after) return 0;
  const oldHeads = `at_operation(${before}, visible_heads())`;
  const newHeads = `at_operation(${after}, visible_heads())`;
  const changed = `(${oldHeads}..${newHeads} | ${newHeads}..${oldHeads}) & conflicts()`;
  const rows = await run(root, ["--at-op", after, "log", "--no-graph", "-r", changed,
    "-T", 'if(hidden, "-", "+") ++ change_id ++ "\\n"']);
  const old = new Set<string>(), current = new Set<string>();
  for (const row of rows.split("\n")) {
    if (row) (row.startsWith("-") ? old : current).add(row.slice(1));
  }
  for (const id of old) current.delete(id);
  return current.size;
}
