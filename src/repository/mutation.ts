import type { Mutation, RebaseMutation } from "./model";

export function literalPath(path: string): string { return `root-file:${JSON.stringify(path)}`; }

// Bookmark and remote arguments are parsed as jj string expressions, where `|`, `&`, `@`, `(`, `,` and `'` are syntax,
// so every name is written as a string literal. A bare-name argument takes the literal, a pattern argument `exact:` it.
export function literalName(name: string): string { return JSON.stringify(name); }
export function exactName(name: string): string { return `exact:${literalName(name)}`; }

/**
 * A new bookmark name as a jj argument. Quoted, jj accepts any name, but Git cannot store one that breaks its ref-name
 * rules (git check-ref-format --branch), so the bookmark could never be exported or pushed; such a name is refused.
 */
export function newBookmarkName(name: string): string {
  const reason = !name ? "it is empty"
    : /[\x00-\x20\x7f~^:?*[\\]/.test(name) ? "it contains a space, a control character, or one of ~ ^ : ? * [ \\"
    : name.includes("..") || name.includes("@{") || name === "@" ? "it contains .. or @{, or is @"
    : name.startsWith("-") ? "it starts with -"
    : name.split("/").some(part => !part || part.startsWith(".") || part.endsWith(".lock")) || name.endsWith(".")
      ? "a part between slashes is empty, starts with a dot or ends with .lock, or the name ends with a dot"
    : "";
  if (reason) throw new Error(`Git cannot use the bookmark name ${JSON.stringify(name)}: ${reason}.`);
  return literalName(name);
}

function rebaseTargetArgs(action: RebaseMutation): string[] {
  switch (action.target ?? "onto") {
    case "onto": return ["--onto", action.destination.commitId];
    case "before": return ["--insert-before", action.destination.commitId];
    case "after": return ["--insert-after", action.destination.commitId];
    case "between":
      if (!action.insertBefore) throw new Error("Choose the revision to insert before.");
      return ["--insert-after", action.destination.commitId, "--insert-before", action.insertBefore.commitId];
  }
}

export function mutationArgs(action: Mutation): string[] {
  let args: string[];
  switch (action.kind) {
    case "git-fetch": args = ["git", "fetch", "--remote", exactName(action.remote)]; break;
    // One `jj git fetch` per remote, so a failure or cancel can say which remotes were fetched; see applyFetchAll.
    case "git-fetch-all": throw new Error("A fetch from every remote is not a single jj command.");
    case "git-publish":
    // Since jj 0.46 push's --remote is a pattern too, which could name several remotes, so it is the one remote exactly.
    case "git-push": args = ["git", "push", "--remote", exactName(action.remote), "--bookmark", exactName(action.name)]; break;
    case "bookmark-track":
    case "bookmark-untrack": args = ["bookmark", action.kind === "bookmark-track" ? "track" : "untrack", "--remote", exactName(action.remote), "--", exactName(action.name)]; break;
    case "describe": args = ["describe", action.revision.commitId, `--message=${action.description}`]; break;
    case "new": args = ["new", action.parent.commitId]; break;
    case "edit": args = ["edit", action.revision.commitId]; break;
    case "absorb": args = ["absorb", "--from", action.revision.commitId, ...(action.files?.length ? ["--", ...action.files.map(literalPath)] : [])]; break;
    case "abandon": args = ["abandon", action.revision.commitId]; break;
    case "rebase":
    case "squash": args = action.kind === "rebase"
      ? ["rebase", action.descendants ? "--source" : "--revisions", action.revision.commitId, ...rebaseTargetArgs(action)]
      : ["squash", "--from", action.revision.commitId, "--into", action.destination.commitId,
        // The message jj already has, byte for byte, unless it was edited.
        action.description === action.destination.description ? "--use-destination-message" : `--message=${action.description}`, "--", ...action.files.map(literalPath)]; break;
    case "split": args = ["split", "--revision", action.revision.commitId, `--message=${action.description}`, "--", ...action.files.map(literalPath)]; break;
    case "restore-files":
      // Without paths jj would restore every file, so an empty list is refused rather than passed on.
      if (!action.files.length) throw new Error("Choose at least one file to restore.");
      args = ["restore", ...(action.from ? ["--from", action.from.commitId, "--into", action.revision.commitId] : ["--changes-in", action.revision.commitId]),
        "--", ...[...action.files, ...action.renameSources ?? []].map(literalPath)]; break;
    case "bookmark-create": args = ["bookmark", "create", "--revision", action.revision.commitId, "--", newBookmarkName(action.name)]; break;
    case "bookmark-move": args = ["bookmark", "set", "--allow-backwards", "--revision", action.revision.commitId, "--", newBookmarkName(action.name)]; break;
    case "bookmark-delete": args = ["bookmark", "delete", "--", exactName(action.name)]; break;
    case "bookmark-rename": args = ["bookmark", "rename", "--", literalName(action.name), newBookmarkName(action.newName)]; break;
    case "undo": args = ["op", "revert", action.operation.id, "--what", "repo"]; break;
    case "restore": args = ["op", "restore", action.operation.id, "--what", "repo"]; break;
    default: { const exhaustive: never = action; throw new Error(`Unknown action ${exhaustive}`); }
  }
  return args;
}
