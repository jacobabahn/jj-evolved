import type { Revision, Snapshot, GraphRow } from "./model";
import { read } from "./jj-helper";
import { CancelledError, jjEnv, run, timeoutMessage } from "./jj-process";
import { terminalText } from "../terminal-text";

const REVISION_TEMPLATE = `'{'
  ++ '"commitId":' ++ json(commit_id)
  ++ ',"changeId":' ++ json(change_id)
  ++ ',"changePrefix":' ++ json(change_id.shortest().prefix())
  ++ ',"description":' ++ json(description)
  ++ ',"author":' ++ json(author.name())
  ++ if(!root, ',"authorTimestamp":{"short":' ++ json(author.timestamp().format("%b %-d"))
    ++ ',"full":' ++ json(author.timestamp().format("%b %-d, %Y %H:%M:%S %:z")) ++ '}')
  ++ ',"bookmarks":' ++ json(stringify(bookmarks))
  ++ ',"tags":' ++ json(stringify(tags))
  ++ ',"parents":' ++ json(parents.map(|p| p.commit_id()))
  ++ ',"workingCopy":' ++ json(current_working_copy)
  ++ ',"conflict":' ++ json(conflict)
  ++ '}\n'`;
const LOG_TEMPLATE = REVISION_TEMPLATE + ` ++ '::jj-evolved-description::\n'`;

function parseRevision(value: unknown): Revision {
  if (
    typeof value !== "object" || value === null ||
    !("commitId" in value) || typeof value.commitId !== "string" || !/^[0-9a-f]{40,64}$/.test(value.commitId) ||
    !("changeId" in value) || typeof value.changeId !== "string" || !/^[k-z]+$/.test(value.changeId) ||
    !("changePrefix" in value) || typeof value.changePrefix !== "string" || !/^[k-z]+$/.test(value.changePrefix) || !value.changeId.startsWith(value.changePrefix) ||
    !("description" in value) || typeof value.description !== "string" ||
    !("author" in value) || typeof value.author !== "string" ||
    !("bookmarks" in value) || typeof value.bookmarks !== "string" ||
    !("tags" in value) || typeof value.tags !== "string" ||
    !("parents" in value) || !Array.isArray(value.parents) ||
    !("workingCopy" in value) || typeof value.workingCopy !== "boolean" ||
    !("conflict" in value) || typeof value.conflict !== "boolean"
  ) throw new Error("Unexpected jj log output. This version was tested with jj 0.47.1.");
  let authorTimestamp: Revision["authorTimestamp"];
  if ("authorTimestamp" in value) {
    const timestamp = value.authorTimestamp;
    if (typeof timestamp !== "object" || timestamp === null ||
      !("short" in timestamp) || typeof timestamp.short !== "string" ||
      !("full" in timestamp) || typeof timestamp.full !== "string"
    ) throw new Error("Unexpected author timestamp in jj log output.");
    authorTimestamp = { short: timestamp.short, full: timestamp.full };
  }
  const parents: string[] = [];
  for (const parent of value.parents) {
    if (typeof parent !== "string" || !/^[0-9a-f]{40,64}$/.test(parent)) {
      throw new Error("Unexpected parent commit ID in jj log output.");
    }
    parents.push(parent);
  }
  return {
    commitId: value.commitId, changeId: value.changeId, changePrefix: value.changePrefix,
    description: value.description, author: value.author, authorTimestamp,
    bookmarks: value.bookmarks, tags: value.tags, parents,
    workingCopy: value.workingCopy, conflict: value.conflict,
  };
}

export async function logSnapshot(root: string, revset: string, readOnly = false, limit = 200): Promise<Snapshot> {
  if (!Number.isSafeInteger(limit) || limit < 1) throw new Error("History limit must be a positive integer.");
  const cliLog = () => run(root, [...(readOnly ? ["--ignore-working-copy", "--at-op=@"] : []), "log", "--config", "ui.log-word-wrap=false", "--limit", String(limit), "--revisions", revset, "--template", LOG_TEMPLATE]);
  const countMore = () => run(root, ["--ignore-working-copy", "--at-op=@", "log", "--no-graph", "--limit", String(limit + 1), "-r", revset, "-T", '"x"']);
  // Only a read-only log can use the helper, which never snapshots.
  const log = readOnly ? read(root, { kind: "log", revset, template: LOG_TEMPLATE, limit, graph: true }, cliLog) : cliLog();
  // A snapshotting log may create a new operation, so only a read-only log can race the probe.
  const probe = readOnly ? read(root, { kind: "log", revset, template: '"x"', limit: limit + 1, graph: false }, countMore) : undefined;
  probe?.catch(() => {});
  const output = await log;
  const revisions: Revision[] = [];
  const graph: GraphRow[] = [];
  for (const line of output.split("\n").filter(Boolean)) {
    const recordStart = line.indexOf('{"commitId":');
    const descriptionStart = line.indexOf("::jj-evolved-description::");
    if (recordStart >= 0) {
      const value: unknown = JSON.parse(line.slice(recordStart));
      const revision = parseRevision(value);
      graph.push({ kind: "revision", revision, prefix: terminalText(line.slice(0, recordStart)) });
      revisions.push(revision);
    } else if (descriptionStart >= 0 && revisions.length) {
      const revision = revisions.at(-1);
      if (revision) graph.push({ kind: "description", revision, prefix: terminalText(line.slice(0, descriptionStart)) });
    } else {
      graph.push({ kind: "edge", text: terminalText(line) });
    }
  }
  const more = revisions.length === limit && (await (probe ?? countMore())).length > limit;
  return { root, revisions, graph, hasMore: more };
}

export function parsePrefixes(output: string): ReadonlyMap<string, string> {
  const prefixes = new Map<string, string>();
  for (const line of output.split("\n").filter(Boolean)) {
    const row: unknown = JSON.parse(line);
    if (!Array.isArray(row) || row.length !== 2 || typeof row[0] !== "string" || typeof row[1] !== "string") {
      throw new Error("Unexpected jj prefix record.");
    }
    prefixes.set(row[0], row[1]);
  }
  return prefixes;
}

/** `bulk` marks a read that can walk a whole history, which must not hold up the short reads behind it. */
export async function logRevisions(root: string, revset: string, operationId = "@", limit?: number, bulk = false): Promise<Revision[]> {
  const output = await read(root, { kind: "log", revset, template: REVISION_TEMPLATE, ...(limit ? { limit } : {}), graph: false, op: operationId },
    () => run(root, ["--ignore-working-copy", "--at-op", operationId, "log", "--no-graph", ...(limit ? ["--limit", String(limit)] : []), "-r", revset, "-T", REVISION_TEMPLATE]), { bulk });
  return output.split("\n").filter(Boolean).map(line => parseRevision(JSON.parse(line)));
}

/** A preview marks both sides by change ID, even for revisions omitted from its abbreviated list. */
export async function logChangeIds(root: string, revset: string, operationId: string): Promise<string[]> {
  const template = 'change_id ++ "\\n"';
  const output = await read(root, { kind: "log", revset, template, graph: false, op: operationId },
    () => run(root, ["--ignore-working-copy", "--at-op", operationId, "log", "--no-graph", "--config", "ui.log-word-wrap=false",
      "-r", revset, "-T", template]), { bulk: true });
  const ids = output.split("\n");
  if (ids.pop() !== "" || ids.some(id => !/^[k-z]+$/.test(id))) throw new Error("Unexpected change ID in preview scope.");
  return ids;
}

// Match the desktop picker's fields literally. In particular, ambiguous ID prefixes are useful search terms,
// even though passing them to the commit_id() or change_id() revset functions would be an error.
function searchTemplate(query: string): string {
  const needle = JSON.stringify(query);
  const matches = [
    ...(query === "@" ? ["current_working_copy"] : []),
    `stringify(change_id).starts_with(${needle})`, `stringify(commit_id).starts_with(${needle})`,
    ...["description", "author.name()", "stringify(bookmarks)", "stringify(tags)"].map(field => `${field}.lower().contains(${needle})`),
  ];
  return `if(${matches.join(" || ")}, ${REVISION_TEMPLATE})`;
}

/** `jj log --limit` counts *before* template filtering. Stream matches directly rather than buffering an
 * entire log (including in the helper's reply frame), and stop this read as soon as we know there's more. */
export async function searchRevisions(root: string, revset: string, operationId: string, text: string, signal: AbortSignal) {
  const limit = 200;
  const query = text.trim().toLowerCase();
  if (signal.aborted) throw new CancelledError(false);
  const timeoutMs = 30_000;
  const timeout = AbortSignal.timeout(timeoutMs);
  const proc = Bun.spawn(["jj", "--no-pager", "--color=never", "--ignore-working-copy", "--at-op", operationId,
    "log", "--no-graph", "--config", "ui.log-word-wrap=false", "-r", revset,
    ...(query ? ["-T", searchTemplate(query)] : ["--limit", String(limit + 1), "-T", REVISION_TEMPLATE])], {
    cwd: root, stdin: "ignore", stdout: "pipe", stderr: "pipe", windowsHide: true, env: jjEnv(),
    signal: AbortSignal.any([signal, timeout]),
  });
  const diagnostics = new Response(proc.stderr).text();
  const revisions: Revision[] = [];
  const decoder = new TextDecoder();
  let tail = "";
  try {
    for await (const chunk of proc.stdout) {
      const lines = (tail + decoder.decode(chunk, { stream: true })).split("\n");
      tail = lines.pop()!;
      for (const line of lines) {
        if (revisions.length === limit) return { revisions, hasMore: true };
        revisions.push(parseRevision(JSON.parse(line)));
      }
    }
    const code = await proc.exited;
    if (signal.aborted) throw new CancelledError(true);
    if (timeout.aborted) throw new Error(timeoutMessage(timeoutMs));
    if (code !== 0) throw new Error(terminalText((await diagnostics).trim()) || "jj search failed.");
    if (tail) throw new Error("Incomplete jj search result.");
    return { revisions, hasMore: false };
  } finally {
    if (proc.exitCode === null) proc.kill();
    await Promise.all([proc.exited, diagnostics]);
  }
}
