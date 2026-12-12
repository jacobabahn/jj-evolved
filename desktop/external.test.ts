import { expect, test } from "bun:test";
import { chmod, copyFile, mkdtemp, rename, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { Readable } from "node:stream";
import { Repository } from "../src/repository/repository";
import { fixture } from "../tests/fixture";
import { DesktopSession } from "./bridge";
import { external } from "./external";

async function promptly<T>(result: Promise<T>) {
  let timer: Timer | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error("Timed out waiting for the repository service or its child")), 3000);
  });
  try { return await Promise.race([result, timeout]); }
  finally { clearTimeout(timer); }
}

// A real socket tells us when the tool actually exits, even if jj has
// already closed its pipes and the service has replied.
function stalledTool() {
  const connected = Promise.withResolvers<void>(), disconnected = Promise.withResolvers<void>();
  const server = Bun.listen({ hostname: "127.0.0.1", port: 0, socket: {
    open() { connected.resolve(); }, data() {}, close() { disconnected.resolve(); },
  } });
  const editor = JSON.stringify([process.execPath, "-e", `
    process.on("SIGTERM", () => {});
    const socket = require("node:net").connect(${server.port}, "127.0.0.1");
    socket.on("close", () => process.exit(1));
    setTimeout(() => process.exit(1), 8000);
  `]);
  return { server, editor, connected: connected.promise, disconnected: disconnected.promise };
}

function client(command: string[], cwd: string, env: NodeJS.ProcessEnv = {}) {
  const child = Bun.spawn(command, {
    cwd, stdin: "pipe", stdout: "pipe", stderr: "inherit",
    env: { ...process.env, JJ_CONFIG: "", JJ_EVOLVED_HELPER: "off", JJ_EDITOR: undefined, ...env },
  });
  const lines = createInterface({ input: Readable.from(child.stdout) })[Symbol.asyncIterator]();
  let requestId = 0;
  async function request(fields: object) {
    child.stdin.write(JSON.stringify({ requestId: ++requestId, ...fields }) + "\n");
    await child.stdin.flush();
    const line = await lines.next();
    if (line.done) throw new Error("Repository service closed before replying.");
    const reply = JSON.parse(line.value);
    expect(reply.requestId).toBe(requestId);
    if (reply.error) throw new Error(reply.error);
    return reply.result;
  }
  return { child, request };
}

test("stop interrupts the waiting editor and queued edit, then permits a fresh edit", async () => {
  const f = await fixture(), tool = stalledTool();
  const session = new DesktopSession();
  try {
    await f.jj("config", "set", "--repo", "ui.editor", tool.editor);
    const open = { op: "open", path: f.path, limit: 1, revset: "@" } as const;
    const snapshot = await session.request(open);
    if (typeof snapshot !== "object" || !("root" in snapshot)) throw new Error("Missing snapshot.");
    const id = snapshot.revisions[0]!.commitId;
    const edit = () => session.request({ op: "external", kind: "describe", id, files: [], destination: "" });
    const active = edit();
    expect(await promptly(Promise.race([tool.connected, active]))).toBeUndefined();
    const queued = edit();
    expect(await session.request({ op: "stop" })).toBe(true);
    const results = await promptly(Promise.allSettled([active, queued]));
    for (const result of results) expect(result).toMatchObject({ status: "rejected", reason: { message: "Cancelled." } });
    await promptly(tool.disconnected);
    expect(await f.jj("log", "--no-graph", "-r", "@", "-T", "commit_id")).toBe(id);
    const retry = [process.execPath, "-e", `await Bun.write(process.argv.at(-1), "Retried\\n")`];
    await f.jj("config", "set", "--repo", "ui.editor", JSON.stringify(retry));
    expect(await edit()).toBe(true);
    expect(await f.jj("log", "--no-graph", "-r", "@", "-T", "description")).toBe("Retried\n");
  } finally { session.stop(); tool.server.stop(true); await f.cleanup(); }
}, 12_000);

test("an editor helper retaining the output pipes cannot hold the write queue after jj succeeds", async () => {
  const f = await fixture(), tool = stalledTool();
  try {
    const editor = [process.execPath, "-e", `
      const helper = Bun.spawn(${tool.editor}, { stdin: "ignore", stdout: "inherit", stderr: "inherit" });
      helper.unref();
      await Bun.write(process.argv.at(-1), "Saved\\n");
    `];
    await f.jj("config", "set", "--repo", "ui.editor", JSON.stringify(editor));
    const repo = await Repository.open(f.path);
    const [revision] = (await repo.snapshot("@")).revisions;
    await promptly(Promise.all([tool.connected, external(repo, "describe", revision!, undefined, [])]));
    expect(await f.jj("log", "--no-graph", "-r", "@", "-T", "description")).toBe("Saved\n");
  } finally { tool.server.stop(true); await f.cleanup(); }
}, 8_000);

for (const kind of ["editor", "fetch"]) {
  test(`repository service EOF stops an in-flight ${kind} and its child`, async () => {
    const f = await fixture(), tool = stalledTool();
    const { child, request } = client([process.execPath, join(import.meta.dir, "bridge.ts")], f.path);
    try {
      if (kind === "editor") await f.jj("config", "set", "--repo", "ui.editor", tool.editor);
      else await f.jj("git", "remote", "add", "slow", `git://127.0.0.1:${tool.server.port}/repo`);
      const result = await request({ op: "open", path: f.path, limit: 1, revset: "@" });
      const id = result.revisions[0].commitId;
      const pending = kind === "editor"
        ? request({ op: "external", kind: "describe", id, files: [], destination: "" })
        : request({ op: "apply", token: (await request({ op: "prepare", kind: "git-fetch", remote: "slow" })).token });
      expect(await promptly(Promise.race([tool.connected, pending]))).toBeUndefined();
      child.stdin.end();
      await expect(promptly(pending)).rejects.toThrow(kind === "editor" ? "Cancelled." : "Fetch cancelled.");
      await promptly(tool.disconnected);
      expect(await promptly(child.exited)).toBe(0);
    } finally {
      tool.server.stop(true);
      if (child.exitCode === null) child.kill();
      await child.exited;
      await f.cleanup();
    }
  }, 12_000);
}

test("packaged service isolates editor I/O and applies both split descriptions with only bundled jj on PATH", async () => {
  const f = await fixture();
  const dir = await mkdtemp(join(tmpdir(), "JJ Evolved's package "));
  const suffix = process.platform === "win32" ? ".exe" : "";
  const service = join(dir, "jj-evolved-repository" + suffix);
  try {
    const build = Bun.spawn([process.execPath, "build", "--compile", "--no-compile-autoload-dotenv",
      "--no-compile-autoload-bunfig", join(import.meta.dir, "bridge.ts"), "--outfile", service],
      { stdout: "ignore", stderr: "inherit" });
    expect(await build.exited).toBe(0);
    await copyFile(Bun.which("jj")!, join(dir, "jj" + suffix));
    const editor = join(dir, "editor tool.ts");
    await Bun.write(editor, `
      console.log("not a JSON reply");
      if (require("node:fs").readFileSync(0).length) throw Error("read bridge input");
      await Bun.write(process.argv.at(-1), "From the editor\\n");
    `);
    await f.jj("config", "set", "--repo", "ui.editor", JSON.stringify([process.execPath, editor]));
    const file = "selected [1].txt";
    await Bun.write(join(f.path, file), "selected\n");
    await Bun.write(join(f.path, "other"), "remaining\n");
    const { child, request } = client([service], dir, { PATH: dir, TMPDIR: dir, TMP: dir, TEMP: dir });
    try {
      const open = { op: "open", path: f.path, revset: "@", limit: 1 };
      const initial = (await request(open)).revisions[0];
      expect(await request({ op: "external", kind: "describe", id: initial.commitId, destination: "", files: [] })).toBe(true);
      const edited = (await request(open)).revisions[0];
      expect(edited.description.trim()).toBe("From the editor");
      const description = "First 'quoted' part", secondDescription = "Second\n\nMore 🎉";
      const { token } = await request({ op: "prepare", kind: "split", id: edited.commitId, files: [file], description, secondDescription });
      expect(await request({ op: "apply", token })).toBe(true);
      expect(await f.jj("log", "--no-graph", "-r", "@- | @", "-T", "description")).toBe(`${secondDescription}\n${description}\n`);
      await f.jj("undo");
      expect((await request(open)).revisions[0].commitId).toBe(edited.commitId);
      await Bun.write(editor, `console.log("not JSON"); console.error("editor failed"); process.exit(1);`);
      await expect(request({ op: "external", kind: "describe", id: edited.commitId, destination: "", files: [] }))
        .rejects.toThrow("editor failed");
      expect((await request(open)).revisions[0].commitId).toBe(edited.commitId);

      const hunk = { op: "external", kind: "hunk", id: edited.commitId, destination: "", files: [] };
      await expect(request(hunk)).rejects.toThrow("npm install -g hunkdiff");
      if (process.platform === "linux") {
        // Emulate a separate terminal rather than opening a window during tests.
        const terminal = join(dir, "x-terminal-emulator"), tool = join(dir, "hunk");
        await Bun.write(terminal, `#!/bin/sh\n[ "$1" = -e ] || exit 1\nshift\nexec "$@"\n`);
        await Bun.write(tool, `#!/bin/sh
echo "terminal output"
printf '%s\\n' "$PWD" "$@" > "$TMPDIR/call"
for i in 1 2 3 4 5 6 7 8 9 10; do
  [ -f "$TMPDIR/release" ] && break
  /bin/sleep 0.2
done
echo done > "$TMPDIR/finished"
`);
        await Promise.all([chmod(terminal, 0o755), chmod(tool, 0o755)]);
        expect(await request(hunk)).toBe(true);
        expect(await Bun.file(join(dir, "call")).text()).toBe(`${f.path}\nshow\n${edited.commitId}\n`);
        expect((await request(open)).revisions[0].commitId).toBe(edited.commitId);
      }
      child.stdin.end();
      expect(await child.exited).toBe(0);
      if (process.platform === "linux") {
        const finished = () => Bun.file(join(dir, "finished")).exists();
        expect(await finished()).toBe(false);
        await Bun.write(join(dir, "release"), "");
        for (let i = 0; i < 100 && !await finished(); i++) await Bun.sleep(10);
        expect(await finished()).toBe(true);
      }
    } finally {
      if (child.exitCode === null) child.kill();
      await child.exited;
    }
  } finally { await f.cleanup(); await rm(dir, { recursive: true, force: true }); }
}, 30_000);

for (const kind of ["split", "squash"]) {
  test(`external ${kind} offers only the selected rename, including its original path`, async () => {
    const f = await fixture();
    const dir = await mkdtemp(join(tmpdir(), "diff tool "));
    try {
      const editor = join(dir, "editor.ts"), offered = join(dir, "offered.json");
      await Bun.write(editor, `
        const [path, left, right] = process.argv.slice(2);
        const list = dir => require("node:fs").readdirSync(dir).filter(name => !name.startsWith("JJ-"));
        if (right) await Bun.write(path, JSON.stringify([list(left), list(right)]));
      `);
      await f.jj("config", "set", "--repo", "ui.diff-editor", "gui");
      await f.jj("config", "set", "--repo", "merge-tools.gui.program", process.execPath);
      await f.jj("config", "set", "--repo", "merge-tools.gui.edit-args", JSON.stringify([editor, offered, "$left", "$right"]));
      await f.jj("config", "set", "--repo", "ui.editor", JSON.stringify([process.execPath, editor]));
      const moved = "moved [v1].txt";
      await rename(join(f.path, "hello.txt"), join(f.path, moved));
      await Bun.write(join(f.path, "other"), "kept\n");
      const repo = await Repository.open(f.path);
      const [revision, destination] = (await repo.snapshot("@ | @-")).revisions;
      await external(repo, kind, revision!, destination, [moved]);
      expect(await Bun.file(offered).json()).toEqual([["hello.txt"], [moved]]);
      expect(await f.jj("file", "list", "-r", "@-")).toBe(`${moved}\n`);
      expect(await f.jj("file", "list", "-r", "@")).toContain("other");
      await expect(external(repo, kind, revision!, destination, [moved])).rejects.toThrow("selected revision has changed");
    } finally { await f.cleanup(); await rm(dir, { recursive: true, force: true }); }
  }, 10_000);
}

test("terminal-only editors are refused before launch; a configured merge editor resolves the selected conflict", async () => {
  const f = await fixture();
  try {
    await Bun.write(join(f.path, "hello.txt"), "left\n");
    await f.jj("bookmark", "create", "left");
    await f.jj("new", "feature");
    await Bun.write(join(f.path, "hello.txt"), "right\n");
    await f.jj("new", "left", "@");
    const repo = await Repository.open(f.path);
    const revision = (await repo.snapshot("@")).revisions[0]!;
    expect(revision.conflict).toBe(true);
    const launch = (kind: string) => external(repo, kind, revision, undefined, []);
    await f.jj("config", "set", "--repo", "ui.editor", '["/usr/bin/vim", "-f"]');
    await f.jj("config", "set", "--repo", "ui.diff-editor", ":builtin");
    await f.jj("config", "set", "--repo", "ui.merge-editor", "vimdiff");
    await expect(launch("describe")).rejects.toThrow(/ui.editor.*terminal/);
    await expect(launch("split")).rejects.toThrow(/ui.diff-editor.*terminal/);
    await expect(launch("resolve")).rejects.toThrow(/ui.merge-editor.*terminal/);
    await f.jj("config", "set", "--repo", "ui.merge-editor",
      JSON.stringify([process.execPath, "-e", `await Bun.write(process.argv.at(-1), "merged\\n")`, "$output"]));
    await launch("resolve");
    expect(await Bun.file(join(f.path, "hello.txt")).text()).toBe("merged\n");
    expect((await repo.snapshot("@")).revisions[0]!.conflict).toBe(false);
  } finally { await f.cleanup(); }
}, 10_000);
