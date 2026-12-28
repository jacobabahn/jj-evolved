/**
 * Compares how the Blood app and this one read a keybindings file, over random files.
 *   bun bench/blood/keymap_diff.ts PROBE [COUNT] [SEED]
 */
import { jjuiBindings, legacyBindings, loadKeybindings, scopeActions, scopeNames, type Action, type Preset, type Scope } from "../../src/ui/keybindings";

const [probe, count = "5000", seedText = "1"] = process.argv.slice(2);
if (!probe) throw new Error("Give the path of the probe.");
let seed = Number(seedText);
const random = () => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648; };
const pick = <T>(items: readonly T[]) => items[Math.floor(random() * items.length)]!;
const chance = (percent: number) => random() * 100 < percent;

const actions = Object.keys(jjuiBindings) as Action[];
const usual = [...new Set([...Object.values(jjuiBindings), ...Object.values(legacyBindings)].flat())];
const odd = ["f1", "f5", "f12", "f13", "f0", "z", "Z", "x", "ctrl+x", "ctrl+t", "ctrl+c", "ctrl+i", "ctrl+a", "home", "", " ", "é", "Ctrl+x", "ctrl+", "ctrl+1", "enter", "~", "!"];
const key = () => chance(85) ? pick(usual) : pick(odd);
const binding = () => chance(80) ? key() : Array.from({ length: chance(90) ? 2 : 4 }, key).join(" ");
const keys = (): unknown => chance(2) ? pick([null, "j", 3, [1], {}, ["j", null]]) : Array.from({ length: Math.floor(random() * 3) }, binding);
const table = (names: readonly string[]) => Object.fromEntries(Array.from({ length: 1 + Math.floor(random() * 3) }, () => [chance(98) ? pick(names) : pick(["nope", "Down", ...actions]), keys()]));
function config(): unknown {
  if (chance(1)) return pick([null, [], 1, "x"]);
  const value: Record<string, unknown> = {};
  if (chance(30)) value.preset = chance(95) ? pick(["jjui", "legacy"]) : pick(["vim", null, 1]);
  if (chance(80)) value.bindings = chance(98) ? table(actions) : pick([null, [], 1]);
  if (chance(50)) value.scopes = chance(98) ? Object.fromEntries(Array.from({ length: 1 + Math.floor(random() * 2) }, () => {
    const scope = chance(98) ? pick(scopeNames) : "nope";
    return [scope, chance(98) ? table(scopeActions[scope as Scope] ?? actions) : 1];
  })) : pick([null, []]);
  if (chance(1)) value.extra = 1;
  return value;
}

function expected(value: unknown, preset?: Preset): string {
  try {
    const map = loadKeybindings(value, preset);
    return `${map.custom ? "custom" : map.preset}\n` + scopeNames.map(scope => scopeActions[scope].map(action => `${scope}.${action}=${map.scopes[scope][action].join("|")}\n`).join("")).join("");
  } catch (error) { return `error: ${(error as Error).message}`; }
}

const cases = Array.from({ length: Number(count) }, () => ({ value: config(), preset: chance(20) ? pick(["jjui", "legacy"] as const) : undefined }));
const child = Bun.spawnSync([probe], { stdin: Buffer.from(cases.map(({ value, preset }) => JSON.stringify({ op: "keymap", path: JSON.stringify(value), name: preset ?? "" }) + "\n").join("")) });
const answers = child.stdout.toString().trimEnd().split("\n").map(line => JSON.parse(line) as { text?: string; error?: string });
if (answers.length !== cases.length) throw new Error(`Asked ${cases.length} times and got ${answers.length} answers.`);
let differences = 0, refused = 0;
cases.forEach(({ value, preset }, index) => {
  const want = expected(value, preset), got = answers[index]!.text ?? `error: ${answers[index]!.error}`;
  if (want.startsWith("error")) ++refused;
  if (want === got) return;
  if (++differences <= 5) {
    const a = want.split("\n"), b = got.split("\n"), at = a.findIndex((line, i) => line !== b[i]);
    console.log(`${JSON.stringify(value)} ${preset ?? ""}\n  expected ${a[at]}\n  got      ${b[at]}`);
  }
});
console.log(`${cases.length} files, ${refused} refused by the original, ${differences} differences`);
process.exitCode = differences ? 1 : 0;
