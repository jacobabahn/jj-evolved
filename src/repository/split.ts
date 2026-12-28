import { readFileSync, writeFileSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Mutation } from "./model";
import { mutationArgs } from "./mutation";
import { run } from "./jj-process";
import { guardedWrite } from "./write";

type Split = Extract<Mutation, { kind: "split" }>;

/**
 * Why jj can't write this split's descriptions exactly, or "" when it can. Keeping the original second description
 * needs no editor. Replacing it goes through jj's editor file, and jj drops every line there that starts with `JJ:`.
 */
export function splitRefusal(action: Split): string {
  if (action.secondDescription === action.revision.description) return "";
  const comment = [action.description, action.secondDescription].some(text => /^JJ:/m.test(text));
  // Two lines of the review's message at 80 columns.
  return comment ? "jj drops lines that start with \"JJ:\" from split descriptions it reads from its editor. Reword the line, or keep the original second description." : "";
}

// jj opens one editor session for both descriptions of a split:
//
//   JJ: describe <first commit> -------
//   <first description>
//
//   JJ: describe <second commit> -------
//   <second description>
//
// with `JJ:` comment lines around them. The editor below replaces the file with the two headers jj wrote, in order, each
// followed by its reviewed description. jj then trims blank lines at either end of each one, drops `JJ:` lines (which
// splitRefusal turns away), and writes both within the split's own transaction, so undo restores both.
const EDITOR = "--jj-evolved-split-editor";
// In a standalone build process.execPath is the service itself, not a Bun interpreter.
// Finish the editor invocation during module initialization, before the service reads stdin.
if ((import.meta.main || Bun.isStandaloneExecutable) && process.argv[2] === EDITOR) {
  const descriptions = JSON.parse(readFileSync(process.argv[3]!, "utf8"));
  const path = process.argv[4]!;
  // The first two are jj's: the first description holds no JJ: line, but the original one, shown under the second, may.
  const headers = readFileSync(path, "utf8").split(/\r?\n/).filter(line => /^JJ: describe \S+ -+$/.test(line)).slice(0, 2);
  if (headers.length !== 2) throw new Error("jj-evolved expected jj's editor file to describe both commits of the split.");
  writeFileSync(path, headers.map((header, index) => header + "\n" + descriptions[index] + "\n").join("\n"));
  process.exit(0);
}

export async function runSplit(root: string, action: Split, reviewed: string) {
  const refusal = splitRefusal(action);
  if (refusal) throw new Error(refusal);
  // With --message and no --editor, jj sets the first description and the second keeps the original one.
  if (action.secondDescription === action.revision.description) {
    return await guardedWrite(root, reviewed, mutationArgs(action), args => run(root, args));
  }
  const directory = await mkdtemp(join(tmpdir(), "jj-evolved-split-"));
  try {
    const descriptions = join(directory, "descriptions.json");
    await Bun.write(descriptions, JSON.stringify([action.description, action.secondDescription]));
    // Pass an argv array, not a shell command: paths may contain spaces, quotes and Windows separators.
    const editor = [process.execPath, ...(Bun.isStandaloneExecutable ? [] : [import.meta.path]), EDITOR, descriptions];
    const args = mutationArgs(action);
    args.splice(args.indexOf("--"), 0, "--editor");
    return await guardedWrite(root, reviewed, args, args => run(root, ["--config", `ui.editor=${JSON.stringify(editor)}`, ...args]));
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}
