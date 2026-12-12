import { chmod, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { hunkCommand, type EditorAction } from "../src/repository/external-tools";
import { CancelledError, jjEnv, run } from "../src/repository/jj-process";
import type { Revision } from "../src/repository/model";
import type { Repository } from "../src/repository/repository";

// Ask jj for the effective configuration, including environment overrides,
// command arrays, and the programs behind named merge tools like vimdiff.
async function editors(root: string, signal?: AbortSignal) {
  const template = `if(name.starts_with("ui.editor") || name.starts_with("ui.diff-editor") ||
    name.starts_with("ui.merge-editor") || (name.starts_with("merge-tools.") && name.ends_with(".program")),
    json(self) ++ "\\n")`;
  const output = await run(root, ["config", "list", "--include-defaults", "-T", template], false, {}, { signal });
  const config = new Map<string, string | string[]>();
  for (const line of output.trim().split("\n").filter(Boolean)) {
    const { name, value } = JSON.parse(line);
    config.set(name, value);
  }
  return function check(key: string) {
    const tool = config.get(key) ?? config.get(`${key}.command`) ?? ":builtin";
    if (key === "ui.merge-editor" && tool === ":editor") return check("ui.editor");
    const named = typeof tool === "string" && key !== "ui.editor"
      ? config.get(`merge-tools.${tool}.program`) ?? config.get(`merge-tools.${JSON.stringify(tool)}.program`) : undefined;
    const program = typeof named === "string" ? named : Array.isArray(tool) ? tool[0]
      : tool.trim().match(/^(?:"([^"]+)"|'([^']+)'|(\S+))/)?.slice(1).find(Boolean);
    const name = program?.split(/[/\\]/).pop()?.replace(/\.(exe|cmd|bat)$/i, "");
    if (!name || /^(?::builtin|vi|vim|vimdiff|nvim|nvimdiff|nano|pico|hx|helix|micro|kak|emacs-nox)$/i.test(name)) {
      throw new Error(`JJ's ${key} (${name || "unset"}) needs a terminal. Set ${key} to a graphical editor that waits for changes, or run jj in a terminal.`);
    }
  };
}

async function launch(repo: Repository, action: EditorAction, args: string[], signal?: AbortSignal) {
  const check = await editors(repo.root, signal);
  if (action.kind === "resolve") check("ui.merge-editor");
  if (action.kind === "split" || action.kind === "squash") check("ui.diff-editor");
  if (action.kind === "describe" || action.kind === "split") check("ui.editor");
  // A squash combines descriptions only if the source disappears.
  if (action.kind === "squash" && action.revision.description && action.destination.description &&
      (!action.files?.length || (await repo.files(action.revision)).every(file => action.files!.includes(file.path)))) {
    check("ui.editor");
  }
  // The normal jj runner disconnects stdin and captures both output streams.
  // Give a human editing changes substantially longer than the 30s read limit.
  try {
    await run(repo.root, args, false, {}, { timeoutMs: 24 * 60 * 60_000, signal, killTree: true });
  } catch (error) {
    if (error instanceof CancelledError) throw error;
    throw new Error(`${error instanceof Error ? error.message : error}\nDesktop editors must work without a terminal and wait for changes.`);
  }
}

// Hunk is itself a TUI. Open a fresh terminal with the service's PATH (which
// includes the bundled jj) and repository, never the service's JSON pipes.
async function openHunk(root: string, revision: Revision, signal?: AbortSignal) {
  const command = hunkCommand(revision);
  const env = jjEnv();
  let args: string[] = ["x-terminal-emulator", "-e", ...command];
  let directory: string | undefined;
  try {
    if (process.platform === "darwin") {
      directory = await mkdtemp(join(tmpdir(), "jj-evolved-hunk-"));
      const script = join(directory, "Hunk.command");
      const quote = (s: string) => "'" + s.replaceAll("'", "'\\''") + "'";
      await Bun.write(script, `#!/bin/sh
/bin/rm -f "$0"
/bin/rmdir ${quote(directory)}
cd ${quote(root)} || exit 1
export PATH=${quote(env.PATH ?? "")}
exec ${command.map(quote).join(" ")}
`);
      await chmod(script, 0o700);
      args = ["/usr/bin/open", "-a", "Terminal", script];
    } else if (process.platform === "win32") {
      // Start-Process opens a console for both a native binary and npm's .cmd shim.
      [env.JJE_HUNK, env.JJE_COMMAND, env.JJE_COMMIT] = command;
      env.JJE_ROOT = root;
      const shell = join(env.SystemRoot ?? "C:\\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
      args = [shell, "-NoProfile", "-NonInteractive", "-Command",
        "Start-Process -FilePath $env:JJE_HUNK -ArgumentList $env:JJE_COMMAND,$env:JJE_COMMIT -WorkingDirectory $env:JJE_ROOT -ErrorAction Stop"];
    }
    if (signal?.aborted) throw new CancelledError(false);
    // Some terminals stay in the foreground until Hunk exits. Give them a
    // short startup window to report failures, never a pipe back to the tab.
    const launcher = process.platform === "darwin" || process.platform === "win32";
    const child = Bun.spawn(args, {
      cwd: root, env, stdin: "ignore", stdout: "ignore", stderr: "ignore",
      detached: !launcher, windowsHide: true, ...(launcher && { signal, timeout: 5000 }),
    });
    const code = launcher ? await child.exited : await Promise.race([child.exited, Bun.sleep(150)]);
    if (code === undefined) child.unref();
    else if (code !== 0) throw new Error(`Exit code ${code}`);
  } catch (error) {
    if (directory) await rm(directory, { recursive: true, force: true });
    if (signal?.aborted) throw new CancelledError(false);
    throw new Error(`Could not open Hunk with ${args[0]}. Run hunk show ${revision.commitId} in a terminal.\n${error}`);
  }
}

export async function external(repo: Repository, kind: string, revision: Revision, destination: Revision | undefined, files: string[], signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) throw new CancelledError(false);
  let action: EditorAction;
  switch (kind) {
    case "hunk": return openHunk(repo.root, revision, signal);
    case "describe": case "resolve": action = { kind, revision }; break;
    case "split": action = { kind, revision, files }; break;
    case "squash":
      if (!destination) throw new Error("Choose a squash destination.");
      action = { kind, revision, destination, files }; break;
    default: throw new Error("Unsupported external action.");
  }
  action.launch = args => launch(repo, action, args, signal);
  await repo.interactive(action);
}
