import { terminalText } from "../terminal-text";

export interface RunOptions {
  /** Milliseconds before the command is killed. */
  timeoutMs?: number;
  signal?: AbortSignal;
  /** Stop the editor or Git/SSH descendants along with jj. */
  killTree?: boolean;
}

/** A backstop for fetch and push, which the user cancels with Escape: long enough for a large fetch, short enough that a hung connection ends. */
export const NETWORK_TIMEOUT_MS = 10 * 60_000;

/** The environment every jj-reading process runs in: never prompt, whatever the user's terminal allows. */
export function jjEnv(env: NodeJS.ProcessEnv = {}): NodeJS.ProcessEnv {
  return { ...process.env, JJ_INTERACTIVE: "0", GIT_TERMINAL_PROMPT: "0", ...env };
}

export function timeoutMessage(timeoutMs: number): string {
  return `jj command exceeded ${timeoutMs >= 60_000 ? `${timeoutMs / 60_000} minutes` : `${timeoutMs / 1000} seconds`} and was stopped.`;
}

async function terminate(proc: Bun.Subprocess, tree: boolean) {
  if (proc.exitCode !== null || proc.signalCode !== null) return;
  try {
    if (process.platform !== "win32") {
      // Signal only the private group created below. A waiting editor can
      // ignore SIGTERM and outlive jj; don't retry a recycled group ID later.
      process.kill(-proc.pid, tree ? "SIGKILL" : "SIGTERM");
      return;
    }
    if (tree) {
      // Windows needs the parent alive to identify its descendants. Keep
      // servicing requests (including Stop) while taskkill walks that tree.
      const taskkill = `${process.env.SystemRoot ?? "C:\\Windows"}\\System32\\taskkill.exe`;
      const child = Bun.spawn([taskkill, "/PID", String(proc.pid), "/T", "/F"], {
        stdin: "ignore", stdout: "ignore", stderr: "ignore", windowsHide: true, timeout: 3000,
      });
      if (await child.exited === 0) return;
    }
  } catch { /* Fall back to the direct process if the group is unavailable. */ }
  if (proc.exitCode === null && proc.signalCode === null) proc.kill("SIGKILL");
}

// A GUI or credential helper may keep its inherited output handles open
// after jj finishes. Drain the final diagnostics without waiting for that
// independent process to quit (or trying to signal it after jj is gone).
async function toolOutput(stream: ReadableStream<Uint8Array>, exited: Promise<number>) {
  const reader = stream.getReader();
  const chunks: Uint8Array[] = [];
  let timer: Timer | undefined;
  let done = false;
  void exited.then(() => {
    if (!done) timer = setTimeout(() => { void reader.cancel(); }, 250);
  });
  try {
    for (;;) {
      const chunk = await reader.read();
      if (chunk.done) return Buffer.concat(chunks).toString();
      chunks.push(chunk.value);
    }
  } finally {
    done = true;
    clearTimeout(timer);
  }
}

export async function run(path: string, args: string[], diagnostics = false, env: NodeJS.ProcessEnv = {}, options: RunOptions = {}): Promise<string> {
  if (!Bun.which("jj")) throw new Error("jj is not installed. Install Jujutsu, then run jj-evolved again.");
  if (options.signal?.aborted) throw new CancelledError(false);
  const proc = Bun.spawn(["jj", "--no-pager", "--color=never", ...args], {
    // On Unix each jj leads its own process group (setsid), so a timeout or cancellation signals the whole group and also
    // stops the git and ssh processes jj starts; killing only jj leaves them running, and a cancelled push could
    // still complete. Detaching also takes jj out of the terminal's session, so Ctrl-C and closing the terminal no
    // longer reach it. Instead the app cancels network commands when it quits, and every command has a timeout.
    // On Windows detaching would also let jj escape the parent's lifetime.
    cwd: path, stdin: "ignore", stdout: "pipe", stderr: "pipe", detached: process.platform !== "win32", windowsHide: true,
    env: jjEnv(env),
  });
  const { timeoutMs = 30_000, signal, killTree = false } = options;
  let timedOut = false;
  let stopping: Promise<void> | undefined;
  const stop = () => { stopping ??= terminate(proc, killTree); };
  const timer = setTimeout(() => { timedOut = true; stop(); }, timeoutMs);
  signal?.addEventListener("abort", stop, { once: true });
  try {
    const output = (stream: ReadableStream<Uint8Array>) => killTree ? toolOutput(stream, proc.exited) : new Response(stream).text();
    const [stdout, stderr, code] = await Promise.all([output(proc.stdout), output(proc.stderr), proc.exited]);
    await stopping;
    if (code !== 0 && signal?.aborted) throw new CancelledError(true);
    if (code !== 0 && timedOut) throw new Error(`${timeoutMessage(timeoutMs)}${stderr.trim() ? `\n${terminalText(stderr.trim())}` : ""}`);
    if (code !== 0) throw new Error(terminalText(stderr.trim()) || "jj command failed.");
    return diagnostics ? stdout + stderr : stdout;
  } finally { clearTimeout(timer); signal?.removeEventListener("abort", stop); }
}

/**
 * The oldest jj whose output and behaviour this app handles. jj 0.46 opens one editor for both split descriptions, and
 * jj 0.47 lists absent targets of conflicted bookmarks, which an older jj's templates can't spell the same way.
 */
export const MINIMUM_JJ = "0.47.0";

/** The release from `jj 0.47.1-<commit>`, or a bare `0.47.1`; the commit is not part of it. */
export function jjRelease(version: string): string | undefined {
  return /^(?:jj\s+)?(\d+\.\d+\.\d+)/.exec(version.trim())?.[1];
}

let installedRelease: Promise<string | undefined> | undefined;
/** The installed jj's release, from one `jj --version` per process, run outside any repository. */
export function installedJjRelease(): Promise<string | undefined> {
  installedRelease ??= run("/", ["--version"]).then(jjRelease, () => undefined);
  return installedRelease;
}
/** Reads `jj --version` again on the next call. For tests. */
export function forgetInstalledJj() { installedRelease = undefined; }

/** Refuses a jj older than {@link MINIMUM_JJ}. A version it can't read, such as a custom build's, is let through. */
export async function requireSupportedJj(): Promise<void> {
  const release = await installedJjRelease();
  if (!release) return;
  const [found, minimum] = [release, MINIMUM_JJ].map(version => version.split(".").map(Number)) as [number[], number[]];
  const older = found.findIndex((part, index) => part !== minimum[index]);
  if (older >= 0 && found[older]! < minimum[older]!) {
    throw new Error(`jj ${release} is too old: jj-evolved needs jj ${MINIMUM_JJ} or later. Upgrade jj, then run jj-evolved again.`);
  }
}

/** Thrown when a command was stopped through its abort signal; `started` is false when it was cancelled before it ran. */
export class CancelledError extends Error {
  constructor(readonly started: boolean) { super("Cancelled."); this.name = "CancelledError"; }
}
