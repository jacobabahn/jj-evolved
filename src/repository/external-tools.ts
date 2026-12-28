import type { InteractiveAction, Revision } from "./model";
import { literalPath } from "./mutation";
import { editorWrite } from "./write";

async function foreground(root: string, args: string[], env: NodeJS.ProcessEnv, failure: (code: number) => string) {
  const child = Bun.spawn(args, { cwd: root, stdin: "inherit", stdout: "inherit", stderr: "inherit", env });
  const interrupt = () => { child.kill("SIGINT"); };
  process.on("SIGINT", interrupt);
  try {
    const code = await child.exited;
    if (code !== 0) throw new Error(failure(code));
  } finally { process.off("SIGINT", interrupt); }
}

// A non-terminal client can supply its own launcher. Keep it on the action so
// Repository.interactive still validates both commits and expands renamed paths.
export type EditorAction = InteractiveAction & { launch?: (args: string[]) => Promise<void> };

export async function runInteractive(root: string, action: EditorAction, reviewed: string): Promise<void> {
  // Paths are passed as literal filesets, so spaces and wildcard characters name exactly one file.
  const paths = (action.kind === "squash" || action.kind === "split") && action.files?.length ? ["--", ...action.files.map(literalPath)] : [];
  const args = action.kind === "squash"
    ? ["squash", "--interactive", "--from", action.revision.commitId, "--into", action.destination.commitId, ...paths]
    : action.kind === "split"
      ? ["split", "--interactive", "--revision", action.revision.commitId, ...paths]
      : action.kind === "describe"
        ? ["describe", "--editor", action.revision.commitId]
        : ["resolve", "--revision", action.revision.commitId];
  await editorWrite(root, reviewed, args, args => action.launch ? action.launch(args)
    : foreground(root, ["jj", "--no-pager", ...args], { ...process.env, JJ_INTERACTIVE: "1" },
      code => `Interactive ${action.kind} did not complete (exit code ${code}).`));
}

export function hunkCommand(revision: Revision): [string, string, string] {
  const options = { PATH: process.env.PATH ?? "" };
  const executable = process.platform === "win32"
    ? Bun.which("hunk.exe", options) ?? Bun.which("hunk.cmd", options)
    : Bun.which("hunk", options);
  if (!executable) throw new Error("Hunk is not installed or is not on PATH. Install it with npm install -g hunkdiff, then try again.");
  return [executable, "show", revision.commitId];
}

export async function openHunk(root: string, revision: Revision): Promise<void> {
  await foreground(root, hunkCommand(revision), process.env, code => `Hunk exited with code ${code}.`);
}

export async function editDescription(root: string, revision: Revision, reviewed: string): Promise<void> {
  await editorWrite(root, reviewed, ["describe", "--editor", revision.commitId], args => foreground(root, ["jj", "--no-pager", ...args],
    { ...process.env, JJ_INTERACTIVE: "1" },
    code => `Description editor did not complete (exit code ${code}).`));
}
