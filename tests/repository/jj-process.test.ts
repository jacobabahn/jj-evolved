import { expect, test } from "bun:test";
import { chmod, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { CancelledError, forgetInstalledJj, MINIMUM_JJ, NETWORK_TIMEOUT_MS, requireSupportedJj, run } from "../../src/repository/jj-process";
import { fixture } from "../fixture";

test("an aborted command stops with CancelledError, and a timeout names its limit", async () => {
  const f = await fixture();
  try {
    const controller = new AbortController();
    controller.abort();
    await expect(run(f.path, ["log", "-r", "all()"], false, {}, { signal: controller.signal })).rejects.toEqual(new CancelledError(false));
    const running = new AbortController();
    const stopped = run(f.path, ["util", "exec", "--", "sleep", "30"], false, {}, { signal: running.signal });
    await Bun.sleep(100);
    running.abort();
    await expect(stopped).rejects.toMatchObject({ name: "CancelledError", started: true });
    await expect(run(f.path, ["log", "-r", "all()"], false, {}, { timeoutMs: 1 })).rejects.toThrow("exceeded 0.001 seconds");
    expect(await run(f.path, ["log", "-r", "@", "--no-graph", "-T", "description"], false, {}, { timeoutMs: NETWORK_TIMEOUT_MS })).toBe("Next change\n");
  } finally { await f.cleanup(); }
});

test("an older jj is refused with the version it needs, and 0.47 or later, or an unreadable version, is let through", async () => {
  const dir = await mkdtemp(join(tmpdir(), "jj-evolved-version-"));
  const path = process.env.PATH;
  process.env.PATH = `${dir}:${path}`;
  const reporting = async (version: string) => {
    await writeFile(join(dir, "jj"), `#!/bin/sh\necho '${version}'\n`);
    await chmod(join(dir, "jj"), 0o755);
    forgetInstalledJj();
    return requireSupportedJj();
  };
  try {
    for (const version of ["jj 0.45.1-7c41cdeb16b6b321c64e789a966b6adf723816a5", "jj 0.46.0", "jj 0.9.99"]) {
      await expect(reporting(version)).rejects.toThrow(`jj ${version.split(/[ -]/)[1]} is too old: jj-evolved needs jj ${MINIMUM_JJ} or later.`);
    }
    for (const version of ["jj 0.47.0", "jj 0.47.1-d16ee1fc88a72c54142241b079a34bbf3b033bc0", "jj 0.100.0", "jj 1.0.0", "jj (custom build)"]) {
      await reporting(version);
    }
  } finally {
    process.env.PATH = path;
    forgetInstalledJj();
    await rm(dir, { recursive: true, force: true });
  }
});
