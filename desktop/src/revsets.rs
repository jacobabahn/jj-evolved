//! Revset completion mirrors src/revisions/revset-completion.ts. JJ validates the expression.
use crate::{State, Tab, dialogs::panel, model::Bookmark, style::*};
use rune::{Cursor, El, GrowthSpec, Key, KeyEvent, ScrollSpec, TextEdit, TextStyle, Tx, col, row};
use rune_kit::{ScrollBar, TextInput};
use rune_theme_opencode::icons;
use serde::Deserialize;
use std::{collections::HashSet, ops::Range, rc::Rc};

const FUNCTIONS: &[(&str, &str)] = &[
    ("all()", "All visible commits"),
    ("none()", "No commits"),
    ("root()", "The virtual root commit"),
    ("visible_heads()", "All visible heads"),
    ("working_copies()", "Working copies in all workspaces"),
    ("mine()", "Commits authored by you"),
    ("merges()", "Merge commits"),
    ("forks()", "Commits with several children"),
    ("empty()", "Commits modifying no files"),
    ("conflicts()", "Commits with conflicted files"),
    ("divergent()", "Divergent changes"),
    ("signed()", "Signed commits"),
    ("parents(x, [depth])", "Parents of x, like x-"),
    ("children(x, [depth])", "Children of x, like x+"),
    ("ancestors(x, [depth])", "Ancestors of x, like ::x"),
    ("descendants(x, [depth])", "Descendants of x, like x::"),
    ("first_parent(x, [depth])", "First parents only"),
    ("first_ancestors(x, [depth])", "Ancestors via first parents"),
    (
        "reachable(srcs, domain)",
        "Reachable from srcs within domain",
    ),
    ("connected(x)", "Same as x::x"),
    ("heads(x)", "Commits in x without descendants in x"),
    ("roots(x)", "Commits in x without ancestors in x"),
    ("latest(x, [count])", "Latest commits in x"),
    ("fork_point(x)", "Common ancestor of x"),
    ("merge_point(x)", "Common descendant of x"),
    ("bisect(x)", "Midpoint candidates in x"),
    ("exactly(x, count)", "Require exactly count commits in x"),
    ("present(x)", "x, or none() if missing"),
    ("coalesce(revsets...)", "First non-empty revset"),
    ("at_operation(op, x)", "Evaluate x at an operation"),
    ("change_id(prefix)", "Match a change ID prefix"),
    ("commit_id(prefix)", "Match a commit ID prefix"),
    ("bookmarks([pattern])", "Local bookmark targets"),
    (
        "remote_bookmarks([name_pattern], [[remote=]remote_pattern])",
        "Remote bookmark targets",
    ),
    (
        "tracked_remote_bookmarks([name_pattern], [[remote=]remote_pattern])",
        "Tracked remote bookmarks",
    ),
    (
        "untracked_remote_bookmarks([name_pattern], [[remote=]remote_pattern])",
        "Untracked remote bookmarks",
    ),
    ("tags([pattern])", "Tag targets"),
    (
        "remote_tags([name_pattern], [[remote=]remote_pattern])",
        "Remote tag targets",
    ),
    ("description(pattern)", "Match the description"),
    ("subject(pattern)", "Match the first line"),
    ("author(pattern)", "Match author name or email"),
    ("author_name(pattern)", "Match author name"),
    ("author_email(pattern)", "Match author email"),
    ("author_date(pattern)", "Match author date"),
    ("committer(pattern)", "Match committer name or email"),
    ("committer_date(pattern)", "Match committer date"),
    ("files(expression)", "Commits modifying matching paths"),
    ("diff_lines(text, [files])", "Match diff lines"),
];

#[derive(Default)]
pub struct Revsets {
    symbols: Vec<Rc<Item>>,
    cycle: Option<Cycle>,
}

#[derive(Default, Deserialize)]
struct Symbols {
    tags: Vec<String>,
    aliases: Vec<Alias>,
}

#[derive(Deserialize)]
struct Alias {
    name: String,
    definition: String,
}

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Recent,
    Bookmark,
    Remote,
    Tag,
    Alias,
    Function,
}

struct Item {
    kind: Kind,
    name: String,
    detail: String,
    insert: String,
}

impl Item {
    fn function(kind: Kind, name: &str, detail: &str) -> Self {
        let insert = match name.split_once('(') {
            Some((id, _)) => format!("{}()", id.trim_end()),
            None => name.to_owned(),
        };
        Self {
            kind,
            name: name.into(),
            detail: detail.into(),
            insert,
        }
    }
}

fn quote(name: &str) -> String {
    if !name.is_empty()
        && name
            .bytes()
            .enumerate()
            .all(|(i, c)| c == b'_' || c.is_ascii_alphabetic() || (i > 0 && c.is_ascii_digit()))
    {
        name.to_owned()
    } else {
        serde_json::to_string(name).unwrap()
    }
}

fn catalog(bookmarks: &[Bookmark], data: Symbols) -> Vec<Rc<Item>> {
    let mut items = Vec::new();
    for b in bookmarks.iter().filter(|b| !b.targets.is_empty()) {
        let (kind, name, insert) = if b.remote.is_empty() {
            (Kind::Bookmark, b.name.clone(), quote(&b.name))
        } else {
            (
                Kind::Remote,
                format!("{}@{}", b.name, b.remote),
                format!("{}@{}", quote(&b.name), quote(&b.remote)),
            )
        };
        items.push(Item {
            kind,
            name,
            insert,
            detail: String::new(),
        });
    }
    for name in data.tags {
        items.push(Item {
            kind: Kind::Tag,
            insert: quote(&name),
            name,
            detail: String::new(),
        });
    }
    for alias in data.aliases {
        let detail = alias
            .definition
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ");
        items.push(Item::function(Kind::Alias, &alias.name, &detail));
    }
    for &(name, detail) in FUNCTIONS {
        items.push(Item::function(Kind::Function, name, detail));
    }
    // Prefer a workspace's own names to built-ins with the same insertion.
    let mut seen = HashSet::new();
    items.retain(|item| seen.insert(item.insert.clone()));
    items.sort_by(|a, b| a.name.cmp(&b.name));
    items.into_iter().map(Rc::new).collect()
}

pub fn open(s: &mut State) {
    let t = s.tab_mut();
    t.revsets.cycle = None;
    t.revsets.symbols = catalog(&t.snapshot.bookmarks, Symbols::default());
    t.ask("symbols", "", 0, "");
}

pub fn receive(t: &mut Tab, value: serde_json::Value) {
    if let Ok(data) = serde_json::from_value(value) {
        t.revsets.symbols = catalog(&t.snapshot.bookmarks, data);
    }
}

pub fn remember(s: &mut State) {
    let expression = s.tab().snapshot.revset.trim().to_owned();
    if expression.is_empty() {
        return;
    }
    let path = s.tab().path.clone();
    let recent = s.prefs.revsets.entry(path).or_default();
    recent.retain(|old| old != &expression);
    recent.insert(0, expression);
    recent.truncate(50);
    s.prefs.save();
}

// Rune selections are UTF-8 byte offsets. A quoted name (possibly unfinished)
// and its @remote form one token. A single dot belongs to a name, unlike '..'.
fn token(text: &str, caret: usize) -> (Range<usize>, String) {
    let mut start = 0;
    let mut delimiter = None;
    let mut escaped = false;
    let mut prefix = String::new();
    for (i, c) in text.char_indices() {
        if escaped {
            escaped = false;
        } else if let Some(q) = delimiter {
            if c == q {
                delimiter = None;
                continue;
            }
            if c == '\\' && q == '"' {
                escaped = true;
                continue;
            }
        } else if matches!(c, '"' | '\'') {
            delimiter = Some(c);
            continue;
        } else if c.is_whitespace()
            || "():,|&~+*=<>".contains(c)
            || (c == '.' && (text[..i].ends_with('.') || text[i + 1..].starts_with('.')))
        {
            if i >= caret {
                return (start..i, prefix);
            }
            start = i + c.len_utf8();
            prefix.clear();
            continue;
        }
        if i < caret {
            prefix.push(c);
        }
    }
    (start..text.len(), prefix)
}

struct Suggestions {
    draft: String,
    range: Range<usize>,
    items: Vec<Rc<Item>>,
}

impl Suggestions {
    fn new(input: &TextEdit, history: &[String], symbols: &[Rc<Item>]) -> Self {
        let text = &input.text;
        let typed = text.trim();
        let (start, end) = input.range();
        let selected_all = start == 0 && end == text.len();
        let mut items = Vec::new();
        for name in history {
            if name != typed && (selected_all || name.starts_with(typed)) {
                items.push(Rc::new(Item {
                    kind: Kind::Recent,
                    name: name.clone(),
                    insert: name.clone(),
                    detail: String::new(),
                }));
            }
        }
        let (range, prefix) = if start != end {
            (start..end, String::new())
        } else {
            token(text, start)
        };
        if !selected_all || items.is_empty() || typed.is_empty() {
            let raw = &text[range.start..start];
            let names_only = raw.contains(['@', '"', '\'']);
            items.extend(
                symbols
                    .iter()
                    .filter(|item| {
                        !(names_only && matches!(item.kind, Kind::Function | Kind::Alias))
                            && (item.name.starts_with(&prefix) || item.insert.starts_with(raw))
                    })
                    .cloned(),
            );
        }
        Self {
            draft: text.clone(),
            range,
            items,
        }
    }

    fn replacement(&self, i: usize) -> (String, usize) {
        let item = &self.items[i];
        if item.kind == Kind::Recent {
            return (item.insert.clone(), item.insert.len());
        }
        let mut text = self.draft.clone();
        let mut insert = item.insert.as_str();
        let mut inside = false;
        if matches!(item.kind, Kind::Function | Kind::Alias)
            && let Some(id) = insert.strip_suffix("()")
        {
            if text[self.range.end..].starts_with('(') {
                insert = id;
            } else {
                inside = !item.name.ends_with("()");
            }
        }
        text.replace_range(self.range.clone(), insert);
        (text, self.range.start + insert.len() - usize::from(inside))
    }
}

// Keep the original draft and list through repeated Tab presses, even if the
// symbols reply arrives mid-cycle. Editing or moving the caret starts a new list.
struct Cycle {
    suggestions: Rc<Suggestions>,
    text: String,
    caret: usize,
}

fn suggestions(s: &State) -> (Rc<Suggestions>, Option<usize>) {
    let t = s.tab();
    if let Some(cycle) = &t.revsets.cycle
        && cycle.text == s.input.text
        && s.input.range() == (cycle.caret, cycle.caret)
    {
        return (cycle.suggestions.clone(), Some(s.cursor));
    }
    let history = s
        .prefs
        .revsets
        .get(&t.path)
        .map(Vec::as_slice)
        .unwrap_or_default();
    (
        Rc::new(Suggestions::new(&s.input, history, &t.revsets.symbols)),
        None,
    )
}

fn replace(s: &mut State, text: &str, caret: usize) {
    s.input.undo_group(|edit| {
        edit.set_selection(0, edit.text.len());
        edit.insert(text);
        edit.set_caret(caret);
    });
    s.focus_input = true;
    s.error = None;
}

fn choose(s: &mut State, suggestions: Rc<Suggestions>, i: usize) {
    let (text, caret) = suggestions.replacement(i);
    replace(s, &text, caret);
    s.cursor = i;
    s.tab_mut().revsets.cycle = Some(Cycle {
        suggestions,
        text,
        caret,
    });
}

fn changed(s: &mut State, tx: &mut Tx) {
    s.tab_mut().revsets.cycle = None;
    s.cursor = 0;
    s.error = None;
    tx.scroll_to("revset-list", 0., 0.);
}

pub fn key(s: &mut State, e: &KeyEvent, tx: &mut Tx) -> bool {
    if s.tab().loading {
        return e.key != Key::Escape;
    }
    if s.input.preedit().is_some() {
        return false;
    }
    let action = s.bindings.action("prompt", e);
    let backwards = match e.key {
        Key::Tab => e.mods.shift,
        Key::Up => true,
        Key::Down => false,
        _ => match action.as_deref() {
            Some("next-completion") => false,
            Some("previous-completion") => true,
            Some("pending" | "ignore") => return true,
            _ => return false,
        },
    };
    let (list, active) = suggestions(s);
    let n = list.items.len();
    if n > 0 {
        let i = if backwards {
            (active.unwrap_or(0) + n - 1) % n
        } else {
            active.map_or(0, |i| (i + 1) % n)
        };
        choose(s, list, i);
        tx.scroll_into_view_in("revset-list", format!("suggestion-{i}"));
    }
    true
}

fn option(list: &Rc<Suggestions>, i: usize, active: bool, p: Palette) -> El {
    let item = &list.items[i];
    let kind = match item.kind {
        Kind::Recent => "Recent",
        Kind::Bookmark => "Bookmark",
        Kind::Remote => "Remote",
        Kind::Tag => "Tag",
        Kind::Alias => "Alias",
        Kind::Function => "Function",
    };
    let hint = if item.detail.is_empty() {
        format!("{kind} · {}", item.name)
    } else {
        format!("{kind} · {} · {}", item.name, item.detail)
    };
    let source = list.clone();
    let mut line = row()
        .role("option")
        .label(&hint)
        .help(&hint)
        .a11y_selected(active)
        .w_full()
        .h(ROW)
        .center_y()
        .px(10.)
        .gap(10.)
        .radius(6.)
        .cursor(Cursor::Pointer)
        .fill(if active { p.selected } else { p.panel })
        .hover_fill(if active { p.selected } else { p.hover })
        .on_press(move |s: &mut State| choose(s, source.clone(), i))
        .child(
            label(
                kind,
                11.5,
                550.,
                if active || item.kind == Kind::Recent {
                    p.accent
                } else {
                    p.dim
                },
            )
            .w(68.),
        )
        .child(
            mono(&item.name, 12.5, if active { p.accent } else { p.text })
                .grow(1.)
                .min_w(0.)
                .truncate(),
        );
    if !item.detail.is_empty() {
        line = line.child(label(&item.detail, 12., 460., p.muted).w(254.).truncate());
    }
    line
}

const ROW: f32 = 32.;

pub fn view(s: &State, p: Palette, dark: bool, height: f32) -> El {
    let kit = rune_theme_opencode::kit(dark);
    let (list, active) = suggestions(s);
    let count = list.items.len();
    let mut body = panel("Filter history", p).w(660.).child(
        TextInput::new(&s.input)
            .width(None)
            .height(36.)
            .text_style(TextStyle::new(13., 500.).mono())
            .label("Revset")
            .leading_icon(&icons::CODE)
            .placeholder("Leave empty for the default revset")
            .clear_button()
            .clear_button_label("Clear to restore the default")
            .invalid(s.error.is_some())
            .active_descendant(active.map(|i| format!("suggestion-{i}")))
            .on_edit(|s: &mut State| &mut s.input)
            .on_change(changed)
            .on_submit(|s: &mut State, _| s.submit())
            .build(kit)
            .key("query"),
    );
    if let Some(error) = &s.error {
        body = body.child(
            col()
                .key("filter-error")
                .max_h(96.)
                .scroll(ScrollSpec::default())
                .child(mono(error, 12., p.danger).wrap_anywhere())
                .scroll_bar(kit),
        );
    }
    let mut presets = row().key("presets").gap(6.);
    for (i, (title, q)) in [
        ("Default", ""),
        ("All", "all()"),
        ("Mine", "mine()"),
        ("Conflicts", "conflicts()"),
        ("Bookmarks", "bookmarks()"),
    ]
    .into_iter()
    .enumerate()
    {
        let selected = s.input.text.trim() == q;
        presets = presets.child(
            control(&format!("preset-{i}"), title, p)
                .h(28.)
                .fill(if selected { p.selected } else { p.raised })
                .child(label(
                    title,
                    12.,
                    550.,
                    if selected { p.accent } else { p.text },
                ))
                .on_press(move |s: &mut State, tx: &mut Tx| {
                    replace(s, q, q.len());
                    changed(s, tx);
                }),
        );
    }
    let recent = count > 0 && list.items.iter().all(|item| item.kind == Kind::Recent);
    let heading = if recent {
        "Recent revsets"
    } else {
        "Suggestions"
    };
    let position = active.map_or_else(|| count.to_string(), |i| format!("{} / {count}", i + 1));
    let available = height - 304. - if s.error.is_some() { 108. } else { 0. };
    let list_h = (available / ROW).floor().clamp(3., 10.) * ROW;
    let mut choices = col().key("revset-list").h(list_h);
    if count == 0 {
        choices = choices
            .center()
            .child(label("No suggestions", 13., 480., p.muted));
    } else {
        choices = choices
            .scroll(ScrollSpec::default())
            .child(
                col()
                    .key("revset-options")
                    .role("listbox")
                    .label(heading)
                    .growth(GrowthSpec::default())
                    .virtual_rows(
                        count,
                        ROW,
                        |_: &State, i| format!("suggestion-{i}").into(),
                        move |_: &State, i| option(&list, i, active == Some(i), p),
                    )
                    .virtual_rows_version(count),
            )
            .scroll_bar(kit);
    }
    let mut actions = row().key("filter-actions").center_y().gap(8.);
    if s.tab().loading {
        body = body.inert();
        actions =
            actions.child(label("Filtering history…", 12., 500., p.muted).key("filter-progress"));
    } else {
        actions = actions.child(label(
            "Tab / ↑ ↓  Complete      Enter  Apply      Esc  Cancel",
            12.,
            500.,
            p.dim,
        ));
    }
    body.child(presets)
        .child(
            col()
                .key("revset-suggestions")
                .gap(6.)
                .child(
                    row()
                        .center_y()
                        .child(label(heading, 12., 600., p.muted))
                        .child(spacer())
                        .child(mono(&position, 11.5, p.dim)),
                )
                .child(choices),
        )
        .child(rule(p).key("filter-rule"))
        .child(
            actions
                .child(spacer())
                .child(button("cancel-filter", "Cancel", p, State::back))
                .child(primary("apply-filter", "Apply revset", p, State::submit)),
        )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn replaces_only_the_cursor_token_and_keeps_existing_arguments() {
        let symbols = catalog(&[], Symbols::default());
        for (before, after) in [
            ("@..anc^ | @", "@..ancestors(^) | @"),
            ("@::anc^(@)", "@::ancestors^(@)"),
            (
                "description(\"日本\") & mi^NE",
                "description(\"日本\") & mine()^",
            ),
        ] {
            let (start, rest) = before.split_once('^').unwrap();
            let mut input = TextEdit::new(format!("{start}{rest}"));
            input.set_caret(start.len());
            let (mut result, caret) = Suggestions::new(&input, &[], &symbols).replacement(0);
            result.insert(caret, '^');
            assert_eq!(result, after);
        }
    }

    #[test]
    fn quotes_remote_components_and_cycles_from_the_original_draft() {
        let mut s = State::default();
        s.tabs.push(Tab::default());
        s.tab_mut().snapshot.bookmarks = serde_json::from_value(serde_json::json!([
            {"name":"topic","remote":"","targets":[],"conflict":false},
            {"name":"topic/one","remote":"my-remote","targets":["abc"],"conflict":false}
        ]))
        .unwrap();
        receive(
            s.tab_mut(),
            serde_json::json!({
                "aliases":[{"name":"topic(x)","definition":"descendants(x)"}],
                "tags":["topic.2"]
            }),
        );
        s.input = TextEdit::new("@ | top");
        let (list, _) = suggestions(&s);
        assert_eq!(list.items.len(), 3);
        choose(&mut s, list, 0);
        assert_eq!(s.input.text, "@ | topic()");
        assert_eq!(s.input.focus, "@ | topic(".len());
        let (list, active) = suggestions(&s);
        assert_eq!(active, Some(0));
        choose(&mut s, list, 1);
        assert_eq!(s.input.text, "@ | \"topic.2\"");
        let (list, _) = suggestions(&s);
        choose(&mut s, list, 2);
        assert_eq!(s.input.text, "@ | \"topic/one\"@\"my-remote\"");
        s.input.set_caret("@ | \"topic/one\"@\"my".len());
        let (list, active) = suggestions(&s);
        assert_eq!(active, None);
        assert_eq!(list.items.len(), 1);
    }

    #[test]
    fn history_is_per_workspace_and_replaces_the_whole_expression() {
        let mut s = State::default();
        s.tabs.push(Tab::default());
        for (path, expression) in [
            ("a", "mine()"),
            ("b", "all()"),
            ("a", "mine() | @"),
            ("a", "mine()"),
        ] {
            s.tab_mut().path = path.into();
            s.tab_mut().snapshot.revset = expression.into();
            remember(&mut s);
        }
        assert_eq!(s.prefs.revsets["a"], ["mine()", "mine() | @"]);
        s.input = TextEdit::new("mine()");
        s.input.anchor = 0;
        let (list, _) = suggestions(&s);
        assert_eq!(list.items.len(), 1);
        s.input = TextEdit::new("mine() | ");
        let (list, _) = suggestions(&s);
        choose(&mut s, list, 0);
        assert_eq!(s.input.text, "mine() | @");
    }
}
