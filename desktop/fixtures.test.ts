import { expect, test } from "bun:test";
import { fixture } from "./fixtures";

test("Atlas opens at the ranking diff and supports clean and conflicting rewrites", async () => {
  const { root, cleanup } = await fixture();
  async function jj(...args: string[]) {
    return (await Bun.$`JJ_CONFIG="" jj --no-pager --color=never ${args}`.cwd(root).quiet()).text().trim();
  }
  const conflicts = () => jj("log", "--no-graph", "-r", "conflicts()", "-T", 'bookmarks ++ "\\n"');
  try {
    const log = await jj("log", "-T", '"|" ++ if(current_working_copy, "@", stringify(bookmarks)) ++ "\\n"');
    const rows = log.split("\n").filter(line => line.includes("|")).map(line => line.split("|").at(-1));
    expect(rows.length).toBeGreaterThan(20);
    expect(rows[0]).toBe("@");
    expect(rows[6]).toBe("limits");
    expect(await conflicts()).toBe("limits");
    expect(await jj("diff", "--summary")).toBe("M src/rank.ts\nM src/search.ts\nD src/weights.ts\nA tests/rank.test.ts");

    await jj("rebase", "-s", "docs-", "-d", "main");
    await jj("squash", "--from", "docs", "--into", "docs-", "-m", "Document offline search");
    expect(await conflicts()).toBe("limits");

    await jj("rebase", "-r", "mobile", "-d", "map");
    expect(await conflicts()).toContain("mobile");
  } finally {
    await cleanup();
  }
});
