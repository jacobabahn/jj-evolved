use crate::State;
use rune::{Color, Cursor, El, TextStyle, col, color::hex, el, icon, row, text};
use std::cell::Cell;

// Each view sets its palette before building the inspector and other child views.
thread_local! {
    static NAMED: Cell<Option<Palette>> = const { Cell::new(None) };
}

#[derive(Clone, Copy)]
pub struct Palette {
    pub bg: Color,
    pub panel: Color,
    pub raised: Color,
    pub hover: Color,
    pub selected: Color,
    pub line: Color,
    pub text: Color,
    pub muted: Color,
    pub dim: Color,
    pub accent: Color,
    pub warning: Color,
    pub danger: Color,
    pub on_accent: Color,
}

impl Palette {
    pub fn new(dark: bool) -> Self {
        NAMED.get().unwrap_or_else(|| Self::standard(dark))
    }

    fn standard(dark: bool) -> Self {
        let pair = |a, b| hex(if dark { a } else { b }).unwrap();
        Self {
            bg: pair("#10151d", "#f6f8fa"),
            panel: pair("#151c26", "#ffffff"),
            raised: pair("#212c39", "#edf1f6"),
            hover: pair("#293749", "#e3eaf2"),
            selected: pair("#163b39", "#d8f3ed"),
            line: pair("#2a3644", "#d6dfe6"),
            text: pair("#edf3f9", "#182334"),
            muted: pair("#a7b6ca", "#485b70"),
            dim: pair("#8598af", "#64748b"),
            accent: pair("#5ae0be", "#00775f"),
            warning: pair("#ffc475", "#97500a"),
            danger: pair("#ff909c", "#ba3146"),
            on_accent: pair("#0a2826", "#ffffff"),
        }
    }

    // Tokens from src/ui/theme.ts, with intermediate shades for native controls.
    fn named(name: &str) -> Option<Self> {
        let [
            bg,
            panel,
            text,
            muted,
            accent,
            line,
            selected,
            warning,
            danger,
        ] = match name {
            "gruvbox" => [
                "#282828", "#282828", "#ebdbb2", "#a89984", "#8ec07c", "#665c54", "#504945",
                "#fabd2f", "#fb4934",
            ],
            "tokyonight" => [
                "#1a1b26", "#16161e", "#c0caf5", "#a9b1d6", "#7dcfff", "#414868", "#292e42",
                "#e0af68", "#f7768e",
            ],
            "catppuccin" => [
                "#1e1e2e", "#181825", "#cdd6f4", "#a6adc8", "#94e2d5", "#585b70", "#45475a",
                "#f9e2af", "#f38ba8",
            ],
            "vesper" => [
                "#101010", "#161616", "#ffffff", "#a0a0a0", "#ffc799", "#505050", "#232323",
                "#99ffe4", "#ff8080",
            ],
            _ => return None,
        }
        .map(|value| hex(value).unwrap());
        Some(Self {
            bg,
            panel,
            text,
            muted,
            accent,
            line,
            selected,
            warning,
            danger,
            raised: panel.mix(line, 0.28),
            hover: panel.mix(line, 0.58),
            dim: muted.mix(panel, 0.22),
            on_accent: bg,
        })
    }
}

const THEMES: &[(&str, &str)] = &[
    ("system", "System"),
    ("dark", "Dark"),
    ("light", "Light"),
    ("gruvbox", "Gruvbox Dark"),
    ("tokyonight", "Tokyo Night"),
    ("catppuccin", "Catppuccin Mocha"),
    ("vesper", "Vesper"),
];

pub fn theme_count() -> usize {
    THEMES.len()
}

pub fn theme_index(s: &State) -> usize {
    // Older preferences only recorded an explicit light/dark choice.
    let name = s.prefs.theme.as_deref().unwrap_or(match s.prefs.dark {
        None => "system",
        Some(true) => "dark",
        Some(false) => "light",
    });
    THEMES.iter().position(|&(id, _)| name == id).unwrap_or(0)
}

pub fn sync_theme(s: &State, system_dark: bool) -> bool {
    let name = THEMES[theme_index(s)].0;
    NAMED.set(Palette::named(name));
    match name {
        "system" => system_dark,
        "light" => false,
        _ => true,
    }
}

fn save_theme(s: &mut State, name: &str) {
    s.prefs.theme = Some(name.to_owned());
    s.prefs.dark = None;
    s.prefs.save();
}

pub fn toggle_theme(s: &mut State, dark: bool) {
    save_theme(s, if dark { "light" } else { "dark" });
}

pub fn apply_theme(s: &mut State, index: usize) {
    if let Some(&(name, _)) = THEMES.get(index) {
        save_theme(s, name);
        s.dismiss();
    }
}

pub fn themes(s: &State, p: Palette) -> El {
    let mut list = col().gap(2.);
    let current = theme_index(s);
    for (i, &(name, title)) in THEMES.iter().enumerate() {
        let preview = Palette::named(name).unwrap_or_else(|| Palette::standard(name != "light"));
        let mut sample = row()
            .center_y()
            .px(8.)
            .gap(5.)
            .h(26.)
            .radius(6.)
            .fill(preview.bg)
            .border(1., p.line);
        let colors = if name == "system" {
            let light = Palette::standard(false);
            [preview.text, preview.accent, light.accent, light.text]
        } else {
            [
                preview.text,
                preview.accent,
                preview.warning,
                preview.danger,
            ]
        };
        for color in colors {
            sample = sample.child(el().size(11., 11.).radius(6.).fill(color));
        }
        let mut choice = row()
            .key(format!("theme-{name}"))
            .role("option")
            .label(title)
            .a11y_selected(i == s.cursor)
            .w_full()
            .h(42.)
            .center_y()
            .px(10.)
            .gap(12.)
            .radius(6.)
            .fill(if i == s.cursor { p.selected } else { p.panel })
            .hover_fill(p.hover)
            .cursor(Cursor::Pointer)
            .on_press(move |s: &mut State| apply_theme(s, i))
            .child(sample)
            .child(label(title, 13., 540., p.text))
            .child(spacer());
        if i == current {
            choice = choice.child(icon(&rune_kit::glyphs::CHECK, 16.).color(p.accent));
        }
        list = list.child(choice);
    }
    crate::dialogs::panel("Color theme", p)
        .w(410.)
        .child(list)
        .child(rule(p))
        .child(label(
            "↑ ↓  Select      Enter  Apply      Esc  Cancel",
            12.,
            500.,
            p.dim,
        ))
}

pub fn label(value: &str, size: f32, weight: f32, color: Color) -> El {
    text(value).font(TextStyle::new(size, weight)).color(color)
}

pub fn mono(value: &str, size: f32, color: Color) -> El {
    text(value)
        .font(TextStyle::new(size, 500.).mono())
        .color(color)
}

pub fn control(id: &str, title: &str, p: Palette) -> El {
    row()
        .key(id)
        .role("button")
        .label(title)
        .center()
        .h(30.)
        .px(10.)
        .gap(6.)
        .radius(6.)
        .cursor(Cursor::Pointer)
        .hover_fill(p.hover)
        .press_fill(p.selected)
        .press_scale(0.98)
}

pub fn button(id: &str, title: &str, p: Palette, action: impl Fn(&mut State) + 'static) -> El {
    control(id, title, p)
        .fill(p.raised)
        .child(label(title, 12.5, 550., p.text))
        .on_press(action)
}

pub fn primary(id: &str, title: &str, p: Palette, action: impl Fn(&mut State) + 'static) -> El {
    control(id, title, p)
        .fill(p.accent)
        .hover_fill(p.accent.mix(p.on_accent, 0.09))
        .press_fill(p.accent.mix(p.on_accent, 0.18))
        .child(label(title, 12.5, 650., p.on_accent))
        .on_press(action)
}

pub fn rule(p: Palette) -> El {
    el().h(1.).w_full().fill(p.line)
}

pub fn spacer() -> El {
    el().grow(1.)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn old_preferences_and_system_keep_original_palettes() {
        let mut s = State {
            prefs: serde_json::from_str(r#"{"dark":false}"#).unwrap(),
            ..Default::default()
        };
        assert!(!sync_theme(&s, true));
        assert_eq!(Palette::new(false).accent, hex("#00775f").unwrap());
        toggle_theme(&mut s, false);
        assert!(sync_theme(&s, false));
        assert_eq!(Palette::new(true).accent, hex("#5ae0be").unwrap());
        apply_theme(&mut s, 0);
        assert!(!sync_theme(&s, false));
        assert!(sync_theme(&s, true));
    }

    #[test]
    fn named_theme_round_trips_and_resets_when_switching_views() {
        let mut s = State::default();
        for i in 3..theme_count() {
            apply_theme(&mut s, i);
            s.prefs = serde_json::from_slice(&serde_json::to_vec(&s.prefs).unwrap()).unwrap();
            assert_eq!(theme_index(&s), i);
            assert!(sync_theme(&s, false));
            assert_ne!(Palette::new(true).bg, Palette::standard(true).bg);
        }
        assert_eq!(Palette::new(true).accent, hex("#ffc799").unwrap());
        assert!(!sync_theme(&State::default(), false));
        assert_eq!(Palette::new(false).bg, Palette::standard(false).bg);
    }
}
