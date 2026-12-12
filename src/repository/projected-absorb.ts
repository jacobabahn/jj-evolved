import { label, type AbsorbPreview, type ChangedFile, type Mutation } from "./model";
import { run } from "./jj-process";
import { mutationArgs } from "./mutation";
import { projectOperation, projectedConflicts } from "./projected-operation";

// Only the absorb command knows which ancestors received edits, as opposed
// to being rebased. Pin its commit summary to one line per recipient.
const recipient = `change_id.shortest(8) ++ " " ++ description.first_line()`;
const sourceTemplate = `'{"commitId":' ++ json(commit_id) ++ ',"parents":' ++ json(parents.map(|p| p.commit_id())) ++ ',"files":[' ++
  self.diff().files().map(|f| '{"path":' ++ json(f.path()) ++ ',"status":' ++ json(f.status())
    ++ if(f.status() == "renamed", ',"source":' ++ json(f.source().path())) ++ '}').join(",")
  ++ ']}' ++ "\\n"`;

function recipientsFromReport(diagnostics: string, newConflicts: number): Pick<AbsorbPreview, "recipients" | "rebased"> | undefined {
  // Fall back to the full report for unfamiliar output. Known conflict
  // diagnostics have a fixed warning above the overview and stay in Details.
  const lines = diagnostics.split(/\r?\n/);
  const count = Number(lines.shift()?.match(/^Absorbed changes into (\d+) revisions?:$/)?.[1]);
  if (!count || count > lines.length) return;
  const recipients = [];
  for (const line of lines.splice(0, count)) {
    const match = line.match(/^\s*([k-z]{8,})(?: (.*))?$/);
    if (!match) return;
    recipients.push({ changeId: match[1]!, title: match[2] || "(no description)" });
  }
  const rebased = lines[0]?.match(/^Rebased (\d+) descendant commits?\.$/);
  if (rebased) lines.shift();
  if (!(newConflicts && lines[0]?.startsWith("New conflicts appeared in "))
    && lines.some(line => line && line !== "Remaining changes:" && !/^[AMDRC] /.test(line))) return;
  return { recipients, rebased: Number(rebased?.[1] ?? 0) };
}

type Source = { commitId: string; parents: string[]; files: ChangedFile[] };
type Absorb = Extract<Mutation, { kind: "absorb" }>;

async function overview(root: string, action: Absorb, source: Source | undefined,
  projected: Awaited<ReturnType<typeof projectOperation>>, unchanged: boolean, newConflicts: number): Promise<AbsorbPreview | undefined> {
  const { revision, files = [] } = action;
  const report = unchanged ? { recipients: [], rebased: 0 } : recipientsFromReport(projected.diagnostics, newConflicts);
  if (!report) return;
  const retained = new Set(source?.files.map(f => f.path));
  const selected = files.filter(path => retained.has(path));
  const preview: AbsorbPreview = { ...report, remaining: source?.files ?? null, selectedRemaining: selected.length, partial: [] };
  if (unchanged || !source || !selected.length) return preview;
  if (files.length === 1) return { ...preview, partial: selected };
  // A selected path still in the source may have moved some edits or none.
  // Only moved edits appear in the delta between old and new parent trees.
  const delta = await run(root, ["--at-op", projected.operationId, "diff",
    ...revision.parents.flatMap(id => ["--from", id]), ...source.parents.flatMap(id => ["--to", id]), "-T", 'json(path) ++ "\\n"']);
  const moved = new Set(delta.split("\n").filter(Boolean).map(line => JSON.parse(line) as string));
  return { ...preview, partial: selected.filter(path => moved.has(path)) };
}

/**
 * The absorb `action` would make, projected at `operationId` without changing the repository. An absorb limited to some
 * files projects the same limited command, so the preview shows only their edits moving; the source keeps the rest.
 */
export async function projectedAbsorb(root: string, action: Absorb, operationId: string, structured: boolean) {
  const { revision, files = [] } = action;
  const args = mutationArgs(action);
  if (structured) args.unshift("--config", `templates.commit_summary=${JSON.stringify(recipient)}`);
  const projected = await projectOperation(root, operationId, args);
  const unchanged = projected.operationId === operationId;
  const [changes, sources, newConflicts] = await Promise.all([
    unchanged ? Promise.resolve("Nothing to absorb. No changes will move.") :
      run(root, ["--at-op", operationId, ...(structured ? ["--config", 'templates.op_summary="id.short(12)"'] : []),
        "op", "diff", "--from", operationId, "--to", projected.operationId,
        "--no-graph", "--git", "--patch", "--show-changes-in", "all()"]),
    run(root, ["--at-op", projected.operationId, "log", "--no-graph", "-r", `present(${revision.changeId})`,
      "-T", structured ? sourceTemplate : 'commit_id ++ "\n"']),
    projectedConflicts(root, operationId, projected.operationId),
  ]);
  const rows: Source[] = sources.trim().split("\n").filter(Boolean)
    .map(line => structured ? JSON.parse(line) : { commitId: line, parents: [], files: [] });
  const remainingDiff = async ({ commitId }: Source) => {
    if (!/^[0-9a-f]{40,64}$/.test(commitId)) throw new Error("Unexpected source commit ID in absorb preview.");
    const diff = await run(root, ["--at-op", projected.operationId, "diff", "-r", commitId, "--git"]);
    return `${commitId.slice(0, 12)}\n${diff.trim() || "Empty change. No file differences remain."}`;
  };
  const [remaining, preview] = await Promise.all([
    Promise.all(rows.map(remainingDiff)),
    structured && rows.length <= 1 ? overview(root, action, rows[0], projected, unchanged, newConflicts) : undefined,
  ]);
  const scope = files.length
    ? `Only ${files.length === 1 ? "this file's" : `these ${files.length} files'`} edits can move; other files' edits stay in the source:\n${files.map(path => `  ${path}`).join("\n")}\n\n`
    : "";
  const caution = newConflicts ? `Absorbing these edits will create ${newConflicts} new conflict${newConflicts === 1 ? "" : "s"}.` : undefined;
  const diagnostics = !preview || newConflicts || (unchanged && projected.diagnostics !== "Nothing changed.");
  // JJ's diagnostic lists only the roots of new conflicts. The warning
  // above counts every newly conflicted revision, including descendants.
  const report = structured && newConflicts
    ? projected.diagnostics.replace(/^New conflicts appeared in \d+ commits?:$/m, "JJ reports these conflict roots (descendants counted above):")
    : projected.diagnostics;
  const intro = diagnostics
    ? `Move eligible edits into mutable ancestors. Edits JJ cannot assign stay in the source.\n\n${report}\n\n`
    : preview.recipients.length ? `Receiving revisions:\n${preview.recipients.map(r => `${r.changeId}  ${r.title}`).join("\n")}\n\n` : "";
  const abandoned = "The source becomes empty and is abandoned." + (revision.workingCopy ? " JJ creates a new empty working-copy revision." : "");
  const summary = `${caution ? `Warning: ${caution}\n\n` : ""}Absorb from ${label(revision)}\n\n${scope}${intro}Projected changes:\n${changes}\n\nRemaining in source:\n${remaining.join("\n\n") || abandoned}`;
  return { summary, absorb: structured ? { newConflicts, overview: preview } : undefined, caution };
}
