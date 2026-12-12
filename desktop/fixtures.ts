import { mkdir, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { parseArgs } from "node:util";

const maya = "Maya Chen", leo = "Leo Park", nina = "Nina Patel", sam = "Sam Rivera";
const email = (name: string) => `${name.split(" ")[0]!.toLowerCase()}@atlas.example`;

const rank = `import type { Place } from "./place";
import { fold } from "./text";
import { MATCH } from "./weights";

function score(name: string, query: string) {
  const label = fold(name);
  return label.includes(query) ? MATCH : 0;
}

export function rank(place: Place, query: string) {
  const names = [place.name, ...place.aliases];
  const scores = names.map(n => score(n, query));
  return Math.max(...scores);
}
`;

const ranked = `import type { Place } from "./place";
import { fold } from "./text";

function score(name: string, query: string) {
  const label = fold(name);
  if (label === query) return 100;
  if (label.startsWith(query)) return 70;
  return label.includes(query) ? 30 : 0;
}

export function rank(place: Place, query: string) {
  const primary = score(place.name, query);
  if (primary === 100) return primary;

  let best = primary;
  for (const alias of place.aliases) {
    const points = score(alias, query);
    best = Math.max(best, points * 0.8);
  }
  return best;
}
`;

const search = (pipeline: string) => `import type { Place } from "./place";
import { LIMIT } from "./config";
import { fold } from "./text";
import { rank } from "./rank";

export function search(
  places: Place[],
  text: string,
) {
  const query = fold(text);
  if (!query) return [];

  return places
${pipeline}
    .slice(0, LIMIT);
}
`;

const fold = `export function fold(text: string) {
  return text.trim().toLowerCase();
}
`;

type Files = Record<string, string | null>;

export async function fixture(large = 0) {
  if (!Number.isSafeInteger(large) || large < 0) throw new Error("Expected --large N (number of extra revisions)");
  const directory = await mkdtemp(join(tmpdir(), "jj-desktop-"));
  const root = join(directory, "atlas");
  let configDir: string | undefined;
  async function cleanup() {
    await rm(directory, { recursive: true, force: true });
    // JJ 0.47 stores each repo's config and metadata in a separate, path-keyed directory.
    if (configDir) await rm(configDir, { recursive: true, force: true });
  }

  const now = Date.now();
  let author = maya, minutesAgo = 3 * 24 * 60;
  async function run(cmd: string[], input?: string) {
    const proc = Bun.spawn(cmd, {
      cwd: root, stdin: input ? Buffer.from(input) : "ignore", stdout: "pipe", stderr: "pipe",
      env: {
        ...process.env, JJ_CONFIG: "", JJ_USER: author, JJ_EMAIL: email(author),
        JJ_TIMESTAMP: new Date(now - minutesAgo * 60_000).toISOString(),
      },
    });
    const [out, err, code] = await Promise.all([
      new Response(proc.stdout).text(), new Response(proc.stderr).text(), proc.exited,
    ]);
    if (code !== 0) throw new Error(`${cmd.join(" ")}: ${err}`);
    return out.trim();
  }
  const jj = (...args: string[]) => run(["jj", "--no-pager", "--color=never", ...args]);

  async function change(ago: number, by: string, message: string, files: Files, bookmark?: string, parents = ["@"]) {
    author = by;
    minutesAgo = ago;
    await jj("new", ...parents, "-m", message);
    for (const [path, data] of Object.entries(files)) {
      if (data === null) await rm(join(root, path));
      else await Bun.write(join(root, path), data);
    }
    // Snapshot under this change's identity and time, before switching to the next author.
    if (bookmark) await jj("bookmark", "create", bookmark);
    else await jj("status");
  }

  try {
    await mkdir(root);
    await jj("git", "init", "--colocate");
    const path = await jj("config", "path", "--repo");
    if (/[/\\]repos[/\\][a-f0-9]+[/\\]config\.toml$/.test(path)) configDir = dirname(path);
    await jj("config", "set", "--repo", "user.name", maya);
    await jj("config", "set", "--repo", "user.email", email(maya));
    await jj("config", "set", "--repo", "revsets.log", "all()");

    // Bulk history goes below the hand-authored graph, in one Git import rather than N jj processes.
    if (large) {
      const end = Math.floor(now / 1000) - 4 * 86400;
      const commits = [];
      for (let i = 1; i <= large; i++) {
        const message = `Refresh place catalog #${i}\n`;
        const data = `${i}\n`;
        commits.push(`commit refs/heads/catalog
committer ${leo} <${email(leo)}> ${end - large + i} +0000
data ${message.length}
${message}M 100644 inline data/version
data ${data.length}
${data}
`);
      }
      await run(["git", "fast-import", "--quiet"], commits.join(""));
    }

    await change(3890, maya, "Start Atlas place search", {
      "README.md": "# Atlas\n\nOffline place search for TypeScript.\n",
      "package.json": '{\n  "name": "atlas",\n  "type": "module",\n  "private": true\n}\n',
    }, undefined, [large ? "catalog" : "root()"]);
    if (large) await jj("bookmark", "delete", "catalog");
    await change(3800, nina, "Define the place schema", {
      "src/place.ts": `export type Place = {
  name: string;
  country: string;
  aliases: string[];
};
`,
    });
    await change(3685, leo, "Seed the North American catalog", {
      "data/us.json": `[
  {"name":"Yorktown","country":"US","aliases":[]},
  {"name":"York","country":"US","aliases":[]}
]
`,
    });
    await change(3100, sam, "Normalize whitespace and case", { "src/text.ts": fold });
    await change(3040, sam, "Cover mixed case queries", {
      "tests/text.test.ts": `import { expect, test } from "bun:test";
import { fold } from "../src/text";

test("ignores case and padding", () => {
  expect(fold("  Lima ")).toBe("lima");
});
`,
    });
    await change(2895, leo, "Load places from bundled JSON", {
      "src/catalog.ts": `import us from "../data/us.json";
import type { Place } from "./place";

export const places: Place[] = [...us];
`,
    }, undefined, ["@--"]);
    await change(2830, maya, "Merge query normalization", {}, undefined, ["@", "description(substring:'Cover mixed case')"]);
    await change(2670, maya, "Score partial name matches", {
      "src/weights.ts": "export const MATCH = 10;\n",
      "src/rank.ts": rank.replace("[place.name, ...place.aliases]", "[place.name]"),
    });
    await change(1630, nina, "Cap search results at twenty", {
      "src/config.ts": "export const LIMIT = 20;\n",
      "src/search.ts": search("    .filter(p => rank(p, query) > 0)"),
    });
    await change(1510, leo, "Expose the catalog and search API", {
      "src/index.ts": `export { places } from "./catalog";
export { search } from "./search";
export type { Place } from "./place";
`,
    });
    await change(1455, sam, "Document the place schema", {
      "docs/places.md": "# Places\n\nEach entry has a name, a two-letter country code and a list of aliases.\n",
    });
    await change(1340, sam, "Add a quickstart for offline search", {
      "docs/search.md": `# Offline search

\`\`\`ts
import { places, search } from "../src";

const results = search(places, "York");
\`\`\`
`,
    }, "docs");
    await change(490, nina, "Test empty searches", {
      "tests/search.test.ts": `import { expect, test } from "bun:test";
import { places, search } from "../src";

test("skips empty queries", () => {
  expect(search(places, "  ")).toEqual([]);
});
`,
    }, undefined, ["docs--"]);
    await change(419, leo, "Show more results on the map", {
      "src/config.ts": "export const LIMIT = 50;\n",
    }, "map");
    await change(362, nina, "Trim suggestions on mobile", {
      "src/config.ts": "export const LIMIT = 6;\n",
    }, "mobile", ["map-"]);
    await change(285, nina, "Reconcile map and mobile limits", {}, "limits", ["map", "mobile"]);
    await change(221, sam, "Fold accents in place names", {
      "src/text.ts": `export function fold(text: string) {
  return text.trim().toLowerCase()
    .normalize("NFD")
    .replace(/\\p{M}/gu, "");
}
`,
    }, "main", ["map-"]);
    await change(156, leo, "Import European city names", {
      "data/eu.json": `[
  {
    "name": "Munich",
    "country": "DE",
    "aliases": ["München"]
  },
  {
    "name": "Rome",
    "country": "IT",
    "aliases": ["Roma"]
  }
]
`,
    }, undefined, ["main-"]);
    await change(102, leo, "Include Europe in offline search", {
      "src/catalog.ts": `import eu from "../data/eu.json";
import us from "../data/us.json";
import type { Place } from "./place";

export const places: Place[] = [...us, ...eu];
`,
    });
    await change(67, maya, "Merge the European catalog", {}, undefined, ["main", "@"]);
    await change(26, maya, "Match alternate city names", { "src/rank.ts": rank }, "search");
    await change(3, maya, "Rank exact matches above prefixes", {
      "src/rank.ts": ranked,
      "src/search.ts": search(`    .map(p => ({ place: p, score: rank(p, query) }))
    .filter(hit => hit.score > 0)
    .sort((a, b) => b.score - a.score)
    .map(hit => hit.place)`),
      "src/weights.ts": null,
      "tests/rank.test.ts": `import { expect, test } from "bun:test";
import { places, search } from "../src";

test("exact names outrank prefixes", () => {
  const [first] = search(places, "york");
  expect(first?.name).toBe("York");
});
`,
    });
    return { root, cleanup };
  } catch (error) {
    await cleanup();
    throw error;
  }
}

if (import.meta.main) {
  const { values } = parseArgs({ args: Bun.argv.slice(2), options: { large: { type: "string" } } });
  console.log((await fixture(Number(values.large ?? 0))).root);
}
