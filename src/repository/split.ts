import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Mutation } from "./model";
import { mutationArgs } from "./mutation";
import { run } from "./jj-process";

type Split = Extract<Mutation, { kind: "split" }>;

/**
 * Why jj can't write this split's descriptions exactly, or "" when it can. Keeping the original second description
 * needs no editor. Replacing it goes through jj's editor file, and jj drops every line there that starts with `JJ:`.
 */
export function splitRefusal(action: Split): string {
  if (action.secondDescription === action.revision.description) return "";
  const comment = [action.description, action.secondDescription].some(text => /^JJ:/m.test(text));
  return comment ? "jj removes description lines that start with \"JJ:\" when it reads them from its editor, so it can't replace the second description in this split. Keep the original second description, or reword the line." : "";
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
const EDITOR = String.raw`
const [descriptionsPath, path] = process.argv.slice(2);
const descriptions = await Bun.file(descriptionsPath).json();
// The first two are jj's: the first description holds no JJ: line, but the original one, shown under the second, may.
const headers = (await Bun.file(path).text()).split("\n").filter(line => /^JJ: describe \S+ -+$/.test(line)).slice(0, 2);
if (headers.length !== 2) {
  process.stderr.write("jj-evolved expected jj's editor file to describe both commits of the split.\n");
  process.exit(1);
}
await Bun.write(path, headers.map((header, index) => header + "\n" + descriptions[index] + "\n").join("\n"));
`;

export async function runSplit(root: string, action: Split) {
  const refusal = splitRefusal(action);
  if (refusal) throw new Error(refusal);
  // With --message and no --editor, jj sets the first description and the second keeps the original one.
  if (action.secondDescription === action.revision.description) {
    await run(root, mutationArgs(action));
    return;
  }
  const directory = await mkdtemp(join(tmpdir(), "jj-evolved-split-"));
  try {
    const editor = join(directory, "editor.ts");
    const descriptions = join(directory, "descriptions.json");
    await Bun.write(descriptions, JSON.stringify([action.description, action.secondDescription]));
    await Bun.write(editor, EDITOR);
    const quote = (value: string) => "'" + value.replaceAll("'", "'\\''") + "'";
    const args = mutationArgs(action);
    args.splice(args.indexOf("--"), 0, "--editor");
    await run(root, args, false, { JJ_EDITOR: [process.execPath, editor, descriptions].map(quote).join(" ") });
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}
