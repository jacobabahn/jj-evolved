import { parsePreset, presetNames, readKeybindings } from "./ui/keybindings";
import { readThemePreference, saveThemePreference } from "./ui/theme-preference";
import { parseArgs } from "node:util";
import { parseThemeName, themes, themeNames } from "./ui/theme";
import { createCliRenderer } from "@opentui/core";
import { createApp } from "./app";
import { fileRevsetHistory } from "./revisions/revset-history";
import { Repository } from "./repository/repository";

const args = process.argv.slice(2);
if (args.includes("--help") || args.includes("-h")) {
  process.stdout.write(`Usage: bun start [--theme NAME] [--keys PRESET] [repository-path]\n\nA keyboard-driven Jujutsu workspace. Requires jj on PATH.\nThemes: ${themeNames.join(", ")}.\nTheme defaults to JJ_EVOLVED_THEME, saved preference, or terminal.\nKey presets: ${presetNames.join(", ")}. Preset defaults to JJ_EVOLVED_KEYS, the keybindings file, or jjui.\nDefault keys follow jjui; t changes themes and ? opens keyboard help showing the active preset.\nKeybindings: $XDG_CONFIG_HOME/jj-evolved/keybindings.json (default ~/.config) with preset "jjui" or "legacy" and per-action overrides, scoped overrides and key sequences such as \"g f\".\n`);
} else {
  try {
    const { values, positionals } = parseArgs({
      args, allowPositionals: true, options: { theme: { type: "string" }, keys: { type: "string" } },
    });
    if (positionals.length > 1) throw new Error("Expected at most one repository path.");
    const theme = themes[parseThemeName(values.theme ?? process.env.JJ_EVOLVED_THEME ?? await readThemePreference())];
    const requestedPreset = values.keys ?? process.env.JJ_EVOLVED_KEYS;
    const keys = await readKeybindings(undefined, requestedPreset === undefined ? undefined : parsePreset(requestedPreset, values.keys === undefined ? "JJ_EVOLVED_KEYS" : "--keys"));
    const repository = await Repository.open(positionals[0] ?? process.cwd());
    const renderer = await createCliRenderer({ exitOnCtrlC: false });
    try {
      const app = createApp(renderer, repository, theme, saveThemePreference, keys, {
        preset: keys.custom ? "custom" : keys.preset, revsetHistory: fileRevsetHistory(repository.root), reviewPauseMs: 500,
      });
      // Closing the terminal hangs up the app but not jj, which runs detached; stopping the app cancels a running fetch or push.
      process.once("SIGHUP", () => { app.stop(); process.exit(129); });
      await app.start();
    } catch (error) {
      renderer.destroy();
      throw error;
    }
  } catch (error) {
    process.stderr.write(`jj-evolved: ${error instanceof Error ? error.message : String(error)}\n`);
    process.exitCode = 1;
  }
}
