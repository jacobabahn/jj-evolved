//! The same keybindings.json vocabulary and scoped defaults as src/ui/keybindings.ts.
use rune::{Key, KeyEvent};
use serde::Deserialize;
use std::{
    collections::BTreeMap,
    env, fs, io,
    path::Path,
    time::{Duration, Instant},
};

const SEQUENCE_TIMEOUT: Duration = Duration::from_secs(1);
const REVISIONS: u8 = 1;
const FILES: u8 = 2;
const DESTINATION: u8 = 4;
const MENU: u8 = 8;
const PROMPT: u8 = 16;
const BROWSE: u8 = REVISIONS | FILES;
const SCOPES: &[(&str, u8)] = &[
    ("revisions", REVISIONS),
    ("files", FILES),
    ("destination", DESTINATION),
    ("menu", MENU),
    ("prompt", PROMPT),
];

// Config action, scopes, jjui keys, legacy keys. Alternatives in these presets
// are single keys. User overrides are arrays and can contain sequences.
const ACTIONS: &[(&str, u8, &str, &str)] = &[
    ("down", BROWSE | DESTINATION | MENU, "j down", "j down"),
    ("up", BROWSE | DESTINATION | MENU, "k up", "k up"),
    ("focus", BROWSE, "tab", "tab"),
    ("pageUp", BROWSE | DESTINATION, "pageup", "pageup"),
    ("pageDown", BROWSE | DESTINATION, "pagedown", "pagedown"),
    ("previewUp", BROWSE, "ctrl+p", ""),
    ("previewDown", BROWSE, "ctrl+n", ""),
    ("previewHalfUp", BROWSE, "ctrl+u", "ctrl+u"),
    ("previewHalfDown", BROWSE, "ctrl+d", "ctrl+d"),
    ("status", REVISIONS, "w", "s"),
    ("refresh", REVISIONS, "ctrl+r", "r"),
    ("loadMore", REVISIONS | DESTINATION, "ctrl+l", "L"),
    ("filter", REVISIONS, "L", "/"),
    ("search", REVISIONS | DESTINATION, "/", "ctrl+f"),
    ("nextMatch", REVISIONS, "'", "ctrl+n"),
    ("previousMatch", REVISIONS, "\"", "ctrl+p"),
    ("workingCopy", REVISIONS, "@", "@"),
    ("parent", REVISIONS, "[", "["),
    ("child", REVISIONS, "]", "]"),
    ("return", REVISIONS, "ctrl+o", "ctrl+o"),
    ("clearSearch", REVISIONS, "escape", "escape"),
    ("describe", REVISIONS, "return", "d"),
    ("describeExternal", REVISIONS, "D", ""),
    ("edit", REVISIONS, "e", "e"),
    ("rebase", REVISIONS, "r", "R"),
    ("squash", BROWSE, "S", "S"),
    ("rebaseScope", DESTINATION, "tab", "tab"),
    ("rebaseTarget", DESTINATION, "m", "m"),
    ("abandon", REVISIONS, "a", ""),
    ("absorb", BROWSE, "A", "a"),
    ("split", BROWSE, "s", ""),
    ("evolution", REVISIONS, "v", "v"),
    ("new", REVISIONS, "n", "n"),
    ("actions", REVISIONS, "space", "space"),
    ("bookmarks", REVISIONS, "b", "b"),
    ("setBookmark", REVISIONS, "B", "B"),
    ("git", REVISIONS, "g", ""),
    ("publish", REVISIONS, "", ""),
    ("operations", REVISIONS, "o", "o"),
    ("undo", REVISIONS, "u", "u"),
    ("files", BROWSE, "l right", "f"),
    // Desktop also expands the inspector with d in the file browser.
    ("diff", BROWSE, "d", "return"),
    ("togglePreview", BROWSE | DESTINATION, "p", "p"),
    ("theme", REVISIONS, "t", "t"),
    ("help", BROWSE | MENU, "?", "?"),
    ("lastError", REVISIONS, "ctrl+e", "ctrl+e"),
    ("quit", BROWSE, "q", "q"),
    ("back", FILES | MENU, "h left", "h left"),
    ("selectFile", FILES, "space", "space"),
    ("clearSelection", FILES, "c", "c"),
    ("filterFiles", FILES, "/", "/"),
    ("fileActions", FILES, "m", "m"),
    ("fileHistory", FILES, "H", "H"),
    ("restoreFiles", FILES, "r", "r"),
    ("nextCompletion", PROMPT, "tab ctrl+n", "tab ctrl+n"),
    ("previousCompletion", PROMPT, "ctrl+p", "ctrl+p"),
    ("saveDescription", PROMPT, "ctrl+s ctrl+d", "ctrl+s ctrl+d"),
];

type Overrides = BTreeMap<String, Vec<String>>;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    #[serde(default = "default_preset")]
    preset: String,
    #[serde(default)]
    bindings: Overrides,
    #[serde(default)]
    scopes: BTreeMap<String, Overrides>,
}

fn default_preset() -> String {
    "jjui".into()
}

fn legacy(preset: &str, source: &str) -> Result<bool, String> {
    match preset {
        "legacy" => Ok(true),
        "jjui" => Ok(false),
        _ => Err(format!(
            "Unknown preset {preset:?} in {source}. Choose jjui or legacy."
        )),
    }
}

fn fixed(key: &str) -> bool {
    matches!(
        key,
        "up" | "down" | "left" | "right" | "tab" | "return" | "escape"
    )
}

fn validate(action: &str, binding: &str, defaults: &str, scope: &str) -> Result<(), String> {
    if binding.split(' ').count() > 3 {
        return Err(format!(
            "Sequence {binding:?} for {action} is too long; use at most 3 keys."
        ));
    }
    for key in binding.split(' ') {
        let control = key
            .strip_prefix("ctrl+")
            .is_some_and(|c| c.len() == 1 && c.as_bytes()[0].is_ascii_lowercase());
        let function = key.strip_prefix('f').is_some_and(|n| {
            matches!(
                n,
                "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "10" | "11" | "12"
            )
        });
        let printable = key.len() == 1 && key.as_bytes()[0].is_ascii_graphic();
        if !control
            && !function
            && !printable
            && !fixed(key)
            && !matches!(key, "space" | "home" | "end" | "pageup" | "pagedown")
        {
            return Err(format!(
                "Invalid key {key:?} for {action} in {scope}. Use printable ASCII, a named key or ctrl+a through ctrl+z; separate keys with single spaces."
            ));
        }
        if (fixed(key) && (key != binding || !defaults.split_whitespace().any(|d| d == key)))
            || matches!(
                key,
                "ctrl+c" | "ctrl+i" | "ctrl+j" | "ctrl+m" | "ctrl+h" | "ctrl+z"
            )
        {
            return Err(format!(
                "Key {key} is reserved in {scope}; choose another key for {action}."
            ));
        }
        if scope == "prompt"
            && !(key == "tab"
                || function
                || control
                    && !matches!(
                        key,
                        "ctrl+a" | "ctrl+b" | "ctrl+e" | "ctrl+f" | "ctrl+k" | "ctrl+u" | "ctrl+w"
                    ))
        {
            return Err(format!(
                "Key {key} for {action} would interfere with text editing in prompts."
            ));
        }
    }
    Ok(())
}

fn desktop_id(action: &str) -> String {
    let mut id = String::new();
    for c in action.chars() {
        if c.is_ascii_uppercase() {
            id.push('-');
        }
        id.push(c.to_ascii_lowercase());
    }
    id
}

// New file-browser defaults yield to old configurations. A global edit binding
// intended for revisions also yields to file-specific keys unless set in files.
fn priority(scope: u8, action: &str, global: bool, local: bool) -> u8 {
    if local {
        0
    } else if scope == FILES && matches!(action, "split" | "squash" | "absorb" | "diff") {
        2
    } else if !global
        && matches!(
            action,
            "back"
                | "selectFile"
                | "clearSelection"
                | "filterFiles"
                | "fileActions"
                | "fileHistory"
                | "restoreFiles"
        )
    {
        1
    } else {
        0
    }
}

fn prefix(short: &str, long: &str) -> bool {
    long.strip_prefix(short)
        .is_some_and(|rest| rest.starts_with(' '))
}

struct Binding {
    id: String,
    keys: String,
    priority: u8,
}

impl Config {
    fn check_actions(&self, legacy: bool) -> Result<(), String> {
        let check = |table: &Overrides, name: &str, scope: u8| {
            for (action, bindings) in table {
                let Some(&(_, scopes, jjui, old)) = ACTIONS.iter().find(|a| a.0 == action) else {
                    return Err(format!("Unknown keybinding action: {action}"));
                };
                if scopes & scope == 0 {
                    return Err(format!(
                        "Action {action} does not apply in the {name} scope."
                    ));
                }
                for binding in bindings {
                    validate(
                        action,
                        binding,
                        if legacy { old } else { jjui },
                        if scopes == PROMPT { "prompt" } else { name },
                    )?;
                }
            }
            Ok(())
        };
        check(&self.bindings, "global", u8::MAX)?;
        for (name, table) in &self.scopes {
            let Some(&(_, scope)) = SCOPES.iter().find(|s| s.0 == name) else {
                return Err(format!(
                    "Unknown keybinding scope: {name}. Choose revisions, files, destination, menu or prompt."
                ));
            };
            check(table, name, scope)?;
        }
        Ok(())
    }

    fn table(&self, name: &str, scope: u8, legacy: bool) -> Result<Vec<Binding>, String> {
        let mut entries = Vec::new();
        for &(action, scopes, jjui, old) in ACTIONS {
            if scopes & scope == 0 {
                continue;
            }
            let defaults = if legacy { old } else { jjui };
            let global = self.bindings.get(action);
            let local = self.scopes.get(name).and_then(|t| t.get(action));
            let priority = priority(scope, action, global.is_some(), local.is_some());
            let keys = local
                .or(global)
                .cloned()
                .unwrap_or_else(|| defaults.split_whitespace().map(str::to_owned).collect());
            for keys in keys {
                entries.push(Binding {
                    id: desktop_id(action),
                    keys,
                    priority,
                });
            }
        }
        entries.sort_by_key(|b| b.priority);
        let mut result: Vec<Binding> = Vec::new();
        'next: for b in entries {
            for other in &result {
                if b.keys == other.keys
                    || prefix(&b.keys, &other.keys)
                    || prefix(&other.keys, &b.keys)
                {
                    if b.priority > other.priority {
                        continue 'next;
                    }
                    return Err(format!(
                        "Key conflict in {name}: {:?} ({}) and {:?} ({}) overlap. Bind both actions to distinct keys; neither can start the other.",
                        other.keys, other.id, b.keys, b.id
                    ));
                }
            }
            result.push(b);
        }
        Ok(result)
    }
}

pub struct Bindings {
    tables: BTreeMap<&'static str, Vec<Binding>>,
    pending: Option<(&'static str, String, Instant)>,
    pub error: Option<String>,
}

impl Default for Bindings {
    fn default() -> Self {
        Self::parse(b"{}", None).expect("built-in jjui keybindings")
    }
}

impl Bindings {
    pub fn load() -> Self {
        let path = crate::prefs::path().map(|p| p.with_file_name("keybindings.json"));
        let preset = env::var("JJ_EVOLVED_KEYS").ok();
        Self::read(path.as_deref(), preset.as_deref())
    }

    fn read(path: Option<&Path>, preset: Option<&str>) -> Self {
        let bytes = match path.map(fs::read).transpose() {
            Ok(Some(bytes)) => Ok(bytes),
            Ok(None) => Ok(b"{}".to_vec()),
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(b"{}".to_vec()),
            Err(e) => Err(e.to_string()),
        };
        bytes
            .and_then(|b| Self::parse(&b, preset))
            .unwrap_or_else(|error| {
                let source = path.map_or_else(|| "keybindings".into(), |p| p.display().to_string());
                Self {
                    error: Some(format!(
                        "Cannot load {source}: {error} Using jjui defaults."
                    )),
                    ..Self::default()
                }
            })
    }

    fn parse(bytes: &[u8], preset: Option<&str>) -> Result<Self, String> {
        // Serde also accepts a positional array for a struct, including [].
        if !bytes.trim_ascii_start().starts_with(b"{") {
            return Err("Expected a JSON object with preset, bindings or scopes.".into());
        }
        let config: Config = serde_json::from_slice(bytes).map_err(|e| e.to_string())?;
        let mut old = legacy(&config.preset, "keybindings.json")?;
        if let Some(requested) = preset {
            old = legacy(requested, "JJ_EVOLVED_KEYS")?;
        }
        config.check_actions(old)?;
        let mut tables = BTreeMap::new();
        for &(name, scope) in SCOPES {
            tables.insert(name, config.table(name, scope, old)?);
        }
        Ok(Self {
            tables,
            pending: None,
            error: None,
        })
    }

    pub fn cancel(&mut self) {
        self.pending = None;
    }

    pub fn enter_expands(&self) -> bool {
        self.tables["revisions"]
            .iter()
            .any(|b| b.id == "diff" && b.keys == "return")
    }

    pub fn action(&mut self, scope: &str, event: &KeyEvent) -> Option<String> {
        self.action_at(scope, event, Instant::now())
    }

    fn action_at(&mut self, scope: &str, event: &KeyEvent, now: Instant) -> Option<String> {
        // Native navigation and workspace shortcuts belong to keys::handle.
        // In particular, Mod+P opens Actions even where Mod is Control.
        if matches!(
            event.key,
            Key::Up | Key::Down | Key::Left | Key::Right | Key::Escape | Key::Enter | Key::Tab
        ) || (matches!(scope, "revisions" | "files")
            && matches!(
                event.key,
                Key::Command('o' | 'k' | 't' | 'w' | 'f' | 'r' | 'l' | 'p' | 'e' | 'z')
            ))
        {
            self.cancel();
            return None;
        }
        let pending = self.pending.take().filter(|(owner, _, last)| {
            *owner == scope && now.duration_since(*last) < SEQUENCE_TIMEOUT
        });
        let (&owner, table) = self.tables.get_key_value(scope)?;
        let Some(mut typed) = key_name(event) else {
            return pending.map(|_| "ignore".into());
        };
        if let Some((_, previous, _)) = &pending {
            typed = format!("{previous} {typed}");
        }
        for b in table {
            if b.keys == typed {
                return Some(b.id.clone());
            }
            if prefix(&typed, &b.keys) {
                self.pending = Some((owner, typed, now));
                return Some("pending".into());
            }
        }
        pending.map(|_| "ignore".into())
    }

    pub fn hint(&self, scope: &str, action: &str) -> String {
        self.tables
            .get(scope)
            .into_iter()
            .flatten()
            .filter(|b| b.id == action)
            // On Windows/Linux Mod+O and Mod+P open native UI instead of
            // navigating back / scrolling the preview / moving to a match.
            .filter(|b| {
                cfg!(target_os = "macos")
                    || !matches!(scope, "revisions" | "files")
                    || !matches!(b.keys.as_str(), "ctrl+o" | "ctrl+p")
            })
            .map(|b| b.keys.split(' ').map(label).collect::<Vec<_>>().join(" "))
            .collect::<Vec<_>>()
            .join(" / ")
    }
}

fn key_name(event: &KeyEvent) -> Option<String> {
    let m = event.mods;
    // AltGr (Ctrl+Alt on Windows) and macOS Option produce literal punctuation
    // on some layouts, including @, [ and ]. Rune sends the composed Text.
    if m.alt
        && !m.logo
        && (m.ctrl || cfg!(target_os = "macos") && !m.cmd)
        && let Key::Text(t) = &event.key
        && t.len() == 1
        && t.as_bytes()[0].is_ascii_punctuation()
    {
        return Some(t.clone());
    }
    if m.logo || m.alt || (m.cmd && !m.ctrl) {
        return None;
    }
    // Rune reports Ctrl as Command off macOS, with both cmd and ctrl set.
    // On macOS a physical Control chord arrives as Text with ctrl only.
    if m.ctrl {
        let c = match &event.key {
            Key::Command(c) => *c,
            Key::Text(t) if t.len() == 1 => t.chars().next()?,
            _ => return None,
        };
        return c
            .is_ascii_alphabetic()
            .then(|| format!("ctrl+{}", c.to_ascii_lowercase()));
    }
    match &event.key {
        Key::Text(t) if t == " " => Some("space".into()),
        Key::Text(t) if t.len() == 1 && t.is_ascii() => Some(if m.shift {
            t.to_ascii_uppercase()
        } else {
            t.clone()
        }),
        _ if m.shift => None,
        Key::PageUp => Some("pageup".into()),
        Key::PageDown => Some("pagedown".into()),
        Key::Home => Some("home".into()),
        Key::End => Some("end".into()),
        Key::Function(n @ 1..=12) => Some(format!("f{n}")),
        _ => None,
    }
}

fn label(key: &str) -> String {
    match key {
        "space" => "Space".into(),
        "return" => "Enter".into(),
        "escape" => "Esc".into(),
        "tab" => "Tab".into(),
        "pageup" => "PgUp".into(),
        "pagedown" => "PgDn".into(),
        "left" => "←".into(),
        "right" => "→".into(),
        "up" => "↑".into(),
        "down" => "↓".into(),
        "home" => "Home".into(),
        "end" => "End".into(),
        _ if key.starts_with("ctrl+") => format!("Ctrl {}", key[5..].to_ascii_uppercase()),
        _ if key.len() > 1 => key.to_ascii_uppercase(),
        _ if key.as_bytes()[0].is_ascii_uppercase() => format!("Shift {key}"),
        _ => key.into(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(value: &str) -> KeyEvent {
        Key::Text(value.to_owned()).into()
    }

    #[test]
    fn defaults_keep_desktop_keys_and_translate_scoped_actions() {
        let mut b = Bindings::default();
        for (key, id) in [
            ("@", "working-copy"),
            ("[", "parent"),
            ("]", "child"),
            ("'", "next-match"),
            ("\"", "previous-match"),
            (" ", "actions"),
            ("?", "help"),
            ("L", "filter"),
            ("D", "describe-external"),
            ("B", "set-bookmark"),
            ("p", "toggle-preview"),
            ("d", "diff"),
            ("t", "theme"),
            ("r", "rebase"),
        ] {
            assert_eq!(b.action("revisions", &text(key)).as_deref(), Some(id));
        }
        for (key, id) in [
            (" ", "select-file"),
            ("r", "restore-files"),
            ("m", "file-actions"),
            ("d", "diff"),
            ("H", "file-history"),
        ] {
            assert_eq!(b.action("files", &text(key)).as_deref(), Some(id));
        }
        assert_eq!(
            b.action("destination", &text("m")).as_deref(),
            Some("rebase-target")
        );
        assert_eq!(b.action("destination", &text("a")), None);
        assert_eq!(b.hint("revisions", "actions"), "Space");
        assert_eq!(b.hint("revisions", "set-bookmark"), "Shift B");
        for key in [
            Key::Enter,
            Key::Tab,
            Key::Escape,
            Key::Up,
            Key::Down,
            Key::Left,
            Key::Right,
        ] {
            assert_eq!(b.action("revisions", &key.into()), None);
        }
    }

    #[test]
    fn rune_modifiers_distinguish_control_from_command_and_text() {
        let mut b = Bindings::default();
        let mut e = text("s");
        e.mods.shift = true;
        assert_eq!(b.action("revisions", &e).as_deref(), Some("squash"));
        e.mods.alt = true;
        assert_eq!(b.action("revisions", &e), None);
        let mut primary = KeyEvent::from(Key::Command('p'));
        primary.mods.cmd = true;
        primary.mods.ctrl = true;
        assert_eq!(b.action("revisions", &primary), None);
        if !cfg!(target_os = "macos") {
            assert_eq!(b.hint("revisions", "return"), "");
            assert_eq!(b.hint("revisions", "preview-up"), "");
        }
        let mut alt_gr = text("@");
        alt_gr.mods.ctrl = true;
        alt_gr.mods.alt = true;
        assert_eq!(
            b.action("revisions", &alt_gr).as_deref(),
            Some("working-copy")
        );
        for key in [Key::Command('n'), Key::Text("n".into())] {
            let mut e = KeyEvent::from(key);
            e.mods.cmd = matches!(e.key, Key::Command(_));
            e.mods.ctrl = true;
            assert_eq!(b.action("revisions", &e).as_deref(), Some("preview-down"));
            e.mods.ctrl = false;
            e.mods.cmd = true;
            e.mods.logo = true;
            assert_eq!(b.action("revisions", &e), None);
        }
        assert_eq!(b.action("revisions", &text("ab")), None);
    }

    #[test]
    fn environment_overrides_file_preset_but_keeps_global_and_scoped_bindings() {
        let config = br#"{
            "preset":"jjui", "bindings":{"help":[],"down":["x","down"]},
            "scopes":{"files":{"down":["f2"]},"destination":{"down":["J"]}}
        }"#;
        let mut b = Bindings::parse(config, Some("legacy")).unwrap();
        assert_eq!(
            b.action("revisions", &text("d")).as_deref(),
            Some("describe")
        );
        assert_eq!(
            b.action("revisions", &text("r")).as_deref(),
            Some("refresh")
        );
        assert_eq!(b.action("revisions", &text("a")).as_deref(), Some("absorb"));
        assert_eq!(b.action("revisions", &text("x")).as_deref(), Some("down"));
        assert_eq!(b.action("files", &text("x")), None);
        assert_eq!(
            b.action("files", &Key::Function(2).into()).as_deref(),
            Some("down")
        );
        assert_eq!(b.action("destination", &text("J")).as_deref(), Some("down"));
        assert_eq!(b.hint("files", "down"), "F2");
        assert_eq!(b.hint("revisions", "help"), "");
        assert_eq!(b.action("revisions", &text("?")), None);
    }

    #[test]
    fn sequences_require_completion_and_never_leak_to_another_scope() {
        let mut b = Bindings::parse(
            br#"{"bindings":{"git":["g g"],"theme":["g t x"],"actions":["space","g a"]}}"#,
            None,
        )
        .unwrap();
        for (key, expected) in [
            ("g", "pending"),
            ("t", "pending"),
            ("x", "theme"),
            ("g", "pending"),
            ("j", "ignore"),
            ("j", "down"),
            ("g", "pending"),
            ("g", "git"),
            ("g", "pending"),
        ] {
            assert_eq!(b.action("revisions", &text(key)).as_deref(), Some(expected));
        }
        assert_eq!(b.hint("revisions", "actions"), "Space / g a");
        assert_eq!(b.action("files", &text("j")).as_deref(), Some("down"));
        assert_eq!(
            b.action("revisions", &text("g")).as_deref(),
            Some("pending")
        );
        assert_eq!(b.action("revisions", &Key::Escape.into()), None);
        assert_eq!(
            b.action("revisions", &text("a")).as_deref(),
            Some("abandon")
        );
        b.action("revisions", &text("g"));
        b.cancel();
        assert_eq!(
            b.action("revisions", &text("a")).as_deref(),
            Some("abandon")
        );
    }

    #[test]
    fn sequence_timeout_resets_per_key_and_processes_the_next_key_normally() {
        let mut b =
            Bindings::parse(br#"{"bindings":{"git":["g a"],"theme":["g t x"]}}"#, None).unwrap();
        let start = Instant::now();
        let mut press =
            |key, ms| b.action_at("revisions", &text(key), start + Duration::from_millis(ms));
        assert_eq!(press("g", 0).as_deref(), Some("pending"));
        assert_eq!(press("t", 750).as_deref(), Some("pending"));
        assert_eq!(press("x", 1500).as_deref(), Some("theme"));
        assert_eq!(press("g", 2000).as_deref(), Some("pending"));
        assert_eq!(press("a", 3000).as_deref(), Some("abandon"));
        assert_eq!(press("g", 4000).as_deref(), Some("pending"));
        assert_eq!(press("j", 6000).as_deref(), Some("down"));
    }

    #[test]
    fn file_defaults_step_aside_for_older_customizations() {
        let mut b = Bindings::parse(
            br#"{"bindings":{"help":["h"],"split":["c"]},"scopes":{"files":{"down":["r x"]}}}"#,
            None,
        )
        .unwrap();
        assert_eq!(b.action("revisions", &text("c")).as_deref(), Some("split"));
        assert_eq!(
            b.action("files", &text("c")).as_deref(),
            Some("clear-selection")
        );
        assert_eq!(b.action("files", &text("h")).as_deref(), Some("help"));
        assert_eq!(b.action("files", &text("r")).as_deref(), Some("pending"));
        assert_eq!(b.hint("files", "restore-files"), "");
    }

    #[test]
    fn invalid_configuration_reports_the_problem_and_falls_back_atomically() {
        for (json, reason) in [
            ("[]", "object"),
            (r#"{"preset":"vim"}"#, "vim"),
            (r#"{"bindings":{"help":"x"}}"#, "sequence"),
            (r#"{"bindings":{"help":["f13"]}}"#, "f13"),
            (
                r#"{"bindings":{"theme":["bad"]},"scopes":{"revisions":{"theme":[]}}}"#,
                "bad",
            ),
            (r#"{"bindings":{"typo":[]}}"#, "typo"),
            (r#"{"bindings":{"help":["j"]}}"#, "down"),
            (r#"{"bindings":{"theme":["g t"]}}"#, "git"),
            (r#"{"bindings":{"theme":["z  t"]}}"#, "single spaces"),
            (r#"{"bindings":{"theme":["z escape"]}}"#, "reserved"),
            (r#"{"bindings":{"theme":["z x x x"]}}"#, "too long"),
            (r#"{"scopes":{"files":{"rebase":[]}}}"#, "does not apply"),
            (r#"{"scopes":{"unknown":{}}}"#, "unknown"),
            (
                r#"{"scopes":{"files":{"down":["c"],"clearSelection":["c"]}}}"#,
                "conflict",
            ),
            (
                r#"{"scopes":{"prompt":{"saveDescription":["x"]}}}"#,
                "editing",
            ),
        ] {
            let message = Bindings::parse(json.as_bytes(), None).err().expect(json);
            assert!(message.contains(reason), "{json}: {message}");
        }
        let missing = Path::new(env!("CARGO_MANIFEST_DIR")).join("missing-keybindings.json");
        let b = Bindings::read(Some(&missing), Some("legacy"));
        assert!(b.error.is_none());
        assert_eq!(b.hint("revisions", "refresh"), "r");
        let b = Bindings::read(Some(&missing), Some("bad"));
        let error = b.error.as_deref().unwrap();
        assert!(error.contains("missing-keybindings.json") && error.contains("JJ_EVOLVED_KEYS"));
        assert_eq!(b.hint("revisions", "refresh"), "Ctrl R");
    }
}
