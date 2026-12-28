// The original's repository code behind the probe's JSON-lines protocol, for difftest.py. Usage: bun oracle.ts < requests
import { createInterface } from "node:readline";
import type { Mutation, PreparedMutation, Revision } from "../../src/repository/model";
import { mutationArgs } from "../../src/repository/mutation";
import { Repository } from "../../src/repository/repository";
import { fileRevsetHistory } from "../../src/revisions/revset-history";

let repository: Repository | undefined;
let prepared: PreparedMutation | undefined;
const seen = new Map<string, Revision>();
const revision = (id: string) => {
  const found = seen.get(id);
  if (!found) throw new Error(`probe: unknown revision ${id}`);
  return found;
};

async function answer(req: any): Promise<object> {
  if (req.op === "open") { repository = await Repository.open(req.path); return { root: repository.root }; }
  if (!repository) throw new Error("probe: open a repository first");
  switch (req.op) {
    case "snapshot": {
      const { revisions } = await repository.snapshot(req.revset, req.readOnly ?? false, req.limit);
      for (const item of revisions) seen.set(item.commitId, item);
      return { operationId: await repository.operationId(), revisions: revisions.map(({ commitId, changeId, changePrefix, description, bookmarks, parents, workingCopy, conflict }) =>
        ({ commitId, changeId, changePrefix, description, bookmarks, parents, workingCopy, conflict })) };
    }
    case "scope": return { commitIds: (await repository.rebaseScope(revision(req.revision))).map(item => item.commitId) };
    case "diff": return { text: await repository.diff(revision(req.revision), req.files ?? []) };
    case "files": return { files: (await repository.files(revision(req.revision))).map(({ path, status, source }) => ({ path, status, source: source ?? null })) };
    case "revisions": {
      const found = await repository.navigationRevisions(req.revset);
      for (const item of found) seen.set(item.commitId, item);
      return { commitIds: found.map(item => item.commitId) };
    }
    case "bookmarks": return { bookmarks: (await repository.bookmarks()).map(({ name, remote, targets, conflict, tracked, ahead, behind, localOnly }) =>
      ({ name, remote, targets, conflict, tracked: tracked ?? false, ahead: ahead ?? 0, behind: behind ?? 0, localOnly: localOnly ?? false })) };
    case "symbols": return repository.revsetSymbols();
    case "status": return { text: await repository.status() };
    case "recent": return { revsets: await fileRevsetHistory(repository.root).load().catch(() => []) }; // the app then has none either
    case "disk": return { disk: null }; // the original doesn't say which files change
    case "prepare": {
      prepared = undefined;
      let action: Mutation;
      if (req.kind === "undo") {
        const operation = (await repository.operations(1))[0];
        if (!operation) throw new Error("No operation to undo.");
        action = { kind: "undo", operation };
      } else if (req.kind === "new") action = { kind: "new", parent: revision(req.revision) };
      else if (req.kind === "edit" || req.kind === "abandon") action = { kind: req.kind, revision: revision(req.revision) };
      else if (req.kind === "describe") action = { kind: "describe", revision: revision(req.revision), description: req.description };
      else if (req.kind === "squash") {
        const destination = revision(req.destination);
        // As confirm() in app.ts and mutation() in history-form.ts keep a description: the snapshot's, which is not cleaned.
        action = { kind: "squash", revision: revision(req.revision), destination, files: req.files ?? [], description: req.description ?? destination.description };
      } else action = { kind: "rebase", revision: revision(req.revision), destination: revision(req.destination), descendants: req.descendants, target: req.target,
        ...(req.insertBefore ? { insertBefore: revision(req.insertBefore) } : {}) };
      prepared = await repository.prepare(action);
      const { trees } = prepared;
      return { operationId: prepared.operationId, summary: prepared.summary, args: mutationArgs(prepared.action), trees: trees && {
        before: trees.before, after: trees.after, newConflicts: trees.newConflicts,
        beforePrefixes: Object.fromEntries(trees.beforePrefixes), afterPrefixes: Object.fromEntries(trees.afterPrefixes) } };
    }
    case "apply":
      if (!prepared) throw new Error("probe: nothing is prepared");
      await repository.apply(prepared);
      return { ok: true };
    default: throw new Error(`probe: unknown request ${req.op}`);
  }
}

for await (const line of createInterface({ input: process.stdin })) {
  if (!line.trim()) continue;
  let reply: object;
  try { reply = await answer(JSON.parse(line)); }
  catch (error) { reply = { error: error instanceof Error ? error.message : String(error) }; }
  process.stdout.write(JSON.stringify(reply) + "\n");
}
process.exit(0); // an idle helper would otherwise keep the process alive