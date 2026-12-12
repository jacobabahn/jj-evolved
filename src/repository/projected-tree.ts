import type { Revision, Mutation, TreeComparison } from "./model";
import { run } from "./jj-process";
import { mutationArgs } from "./mutation";
import { logRevisions, parsePrefixes } from "./log-snapshot";
import { terminalText } from "../terminal-text";
import { projectOperation, projectedConflicts } from "./projected-operation";

/** `rebasing` are marked ● in both trees, and `following`, the existing revisions an insert moves along, ↳. */
export async function projectedTree(root: string, action: Extract<Mutation, { kind: "rebase" | "squash" }>, operationId: string, rebasing: Revision[], following: Revision[] = [], revisionTrees = false): Promise<TreeComparison> {
  const second = action.kind === "rebase" ? action.insertBefore : undefined;
  const originalContext = await run(root, ["--at-op", operationId, "log", "--no-graph", "--limit", "200",
    "-r", `${action.revision.commitId}:: | ${action.destination.commitId}:: | parents(${action.revision.commitId})${second ? ` | ${second.commitId}::` : ""}`, "-T", 'change_id ++ "\n"']);
  const changes = originalContext.trim().split("\n");
  if (changes.some(change => !/^[k-z]+$/.test(change))) throw new Error("Unexpected change ID in preview context.");
  const projected = await projectOperation(root, operationId, mutationArgs(action));
  const present = (ids: string[]) => ids.map(id => `present(${id})`).join(" | ");
  const focus = [action.revision.changeId, action.destination.changeId, ...(second ? [second.changeId] : [])];
  const affected = `(${present(changes)} | ${focus.map(id => `present(${id})::`).join(" | ")})`;
  // Reserve rows for both ends of a move, even if 200 newer descendants hid them in the context query.
  const visible = revisionTrees && changes.length >= 40 ? [...new Set([...focus, ...changes])].slice(0, 40) : null;
  const context = `${affected} | parents(${affected})`;
  // Even a short stack can overflow the cap once we include merge parents.
  // Bound the extra context, never the source or either insertion boundary.
  const pinned = `(${present(focus)})`;
  const treeRevset = visible ? present(visible) : revisionTrees
    ? `${pinned} | latest((${context}) ~ ${pinned}, ${40 - focus.length})` : context;
  const among = (revisions: Revision[]) => {
    // Keep the CLI template bounded independently of the scopes returned to the native graph.
    const ids = revisions.map(r => r.changeId).filter(id => !visible || visible.includes(id));
    return `${JSON.stringify(" " + ids.join(" ") + " ")}.contains(" " ++ change_id ++ " ")`;
  };
  const marker = rebasing.length || following.length
    ? `if(${rebasing.length ? among(rebasing) : "false"}, "● ", if(${following.length ? among(following) : "false"}, "↳ ", "")) ++ ` : "";
  const args = ["log", "--config", "ui.log-word-wrap=false", "--limit", "40", "-r", treeRevset, "-T",
    marker + 'change_id.shortest(8) ++ " " ++ local_bookmarks.map(|b| "[" ++ b.name() ++ if(b.conflict(), "!") ++ "]").join(" ") ++ if(conflict, " ! conflict") ++ "\\n" ++ coalesce(description.first_line(), "(no description)") ++ "\\n"'];
  const prefixArgs = [...args.slice(0, -1), '"[" ++ json(change_id) ++ "," ++ json(change_id.shortest().prefix()) ++ "]" ++ "\\n"', "--no-graph"];
  const metadata = async (op: string) => {
    if (!revisionTrees) return { prefixes: parsePrefixes(await run(root, ["--at-op", op, ...prefixArgs])) };
    const rows = await logRevisions(root, treeRevset, op, 40);
    return { rows, prefixes: new Map(rows.map(row => [row.changeId, row.changePrefix])) };
  };
  const [before, after, beforeIds, afterIds, newConflicts] = await Promise.all([
    run(root, ["--at-op", operationId, ...args]),
    run(root, ["--at-op", projected.operationId, ...args]),
    metadata(operationId),
    metadata(projected.operationId),
    projectedConflicts(root, operationId, projected.operationId),
  ]);
  return { before: terminalText(before), after: terminalText(after), newConflicts,
    beforePrefixes: beforeIds.prefixes,
    afterPrefixes: afterIds.prefixes,
    ...(beforeIds.rows && afterIds.rows ? { revisions: {
      before: beforeIds.rows, after: afterIds.rows,
      moving: rebasing.map(r => r.changeId), following: following.map(r => r.changeId),
    } } : {}),
  };
}
