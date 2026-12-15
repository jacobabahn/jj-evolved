//! File navigation belongs to a revision. Checkmarks follow paths across
//! refreshes; the highlight (and therefore the diff) is independent of them.
use crate::model::{Draft, File};
use crate::style::{Palette, button, control, label, mono, primary, rule, spacer};
use crate::{Page, State, Tab};
use rune::{El, GrowthSpec, Key, KeyEvent, Keybind, ScrollSpec, TextEdit, Tx, col, el, icon, row};
use rune_kit::{ScrollBar, TextArea, TextInput};
use rune_theme_opencode::{file_icons, icons as ic, kit};
use std::collections::HashSet;

#[derive(Clone, Default)]
pub struct Browser {
    pub selected: HashSet<String>,
    pub filter: String,
    // Sorted source indices. No per-frame scan or allocation for an unfiltered list.
    visible: Vec<usize>,
    anchor: Option<usize>,
    dialog: Box<Dialog>,
}

#[derive(Clone, Copy, Default, PartialEq)]
enum Mode {
    #[default]
    Menu,
    Filter,
    Split,
}

#[derive(Clone, Default)]
struct Dialog {
    mode: Mode,
    menu: usize,
    paths: Vec<String>,
    cursor: usize,
    query: TextEdit,
    matches: Vec<usize>,
    picked: HashSet<String>,
    first: TextEdit,
    second: TextEdit,
}

impl Browser {
    pub fn count(&self, total: usize) -> usize {
        if self.filter.is_empty() || total == 0 {
            total
        } else {
            self.visible.len()
        }
    }

    pub fn index(&self, row: usize) -> usize {
        if self.filter.is_empty() {
            row
        } else {
            self.visible[row]
        }
    }

    fn row(&self, index: usize) -> Option<usize> {
        if self.filter.is_empty() {
            Some(index)
        } else {
            self.visible.binary_search(&index).ok()
        }
    }

    pub fn clear_filter(&mut self) {
        self.filter.clear();
        self.visible.clear();
        self.anchor = None;
    }
}

fn matching(files: &[File], query: &str) -> Vec<usize> {
    let q = query.to_lowercase();
    files
        .iter()
        .enumerate()
        .filter(|(_, f)| q.is_empty() || f.path.to_lowercase().contains(&q))
        .map(|(i, _)| i)
        .collect()
}

pub fn reconcile(t: &mut Tab) {
    let b = &mut t.browser;
    b.anchor = None;
    if !b.selected.is_empty() {
        let paths: HashSet<_> = t.files.iter().map(|f| &f.path).collect();
        let before = b.selected.len();
        b.selected.retain(|path| paths.contains(path));
        let dropped = before - b.selected.len();
        if dropped > 0 {
            let noun = if dropped == 1 {
                "selection"
            } else {
                "selections"
            };
            t.notice = format!("Dropped {dropped} file {noun} after refresh");
        }
    }
    if !b.filter.is_empty() {
        b.visible = matching(&t.files, &b.filter);
    }
    if t.page == Page::Files && b.dialog.mode == Mode::Filter {
        b.dialog.matches = matching(&t.files, &b.dialog.query.text);
    } else if t.page == Page::Browse {
        // A completed review can reload the same change. Don't retain its
        // descriptions or path list in subsequent file-history entries.
        *b.dialog = Dialog::default();
    }
}

fn highlighted(t: &Tab) -> Option<usize> {
    t.file
        .filter(|&i| i < t.files.len() && t.browser.row(i).is_some())
}

fn ordered(files: &[File], selected: &HashSet<String>) -> Vec<String> {
    files
        .iter()
        .filter(|f| selected.contains(&f.path))
        .map(|f| f.path.clone())
        .collect()
}

pub fn targets(t: &Tab) -> Vec<String> {
    if t.browser.selected.is_empty() {
        highlighted(t)
            .map(|i| vec![t.files[i].path.clone()])
            .unwrap_or_default()
    } else {
        ordered(&t.files, &t.browser.selected)
    }
}

fn step_row(current: usize, step: isize, n: usize) -> usize {
    current.saturating_add_signed(step).min(n.saturating_sub(1))
}

pub fn navigate(s: &mut State, step: isize) {
    let t = s.tab();
    let b = &t.browser;
    let n = b.count(t.files.len());
    if n == 0 {
        return;
    }
    let row = t
        .file
        .and_then(|i| b.row(i))
        .map_or(0, |r| step_row(r, step, n));
    let i = b.index(row);
    if t.file != Some(i) {
        s.select_file(Some(i));
    }
}

fn toggle(set: &mut HashSet<String>, path: &str) {
    if !set.remove(path) {
        set.insert(path.to_owned());
    }
}

pub fn select(s: &mut State, i: usize, check: bool, extend: bool) {
    let t = s.tab_mut();
    if i >= t.files.len() {
        return;
    }
    if t.page == Page::Browse {
        let b = &mut t.browser;
        if extend
            && let Some((start, end)) = b
                .anchor
                .or(t.file)
                .and_then(|anchor| b.row(anchor))
                .zip(b.row(i))
        {
            b.anchor = Some(b.index(start));
            for row in start.min(end)..=start.max(end) {
                b.selected.insert(t.files[b.index(row)].path.clone());
            }
        } else {
            b.anchor = Some(i);
            if check || extend {
                toggle(&mut b.selected, &t.files[i].path);
            }
        }
    }
    if t.file != Some(i) || !s.file_focus {
        s.select_file(Some(i));
    }
}

pub fn close(s: &mut State) {
    let t = s.tab_mut();
    t.browser.clear_filter();
    t.browser.selected.clear();
    s.select_file(None);
}

pub fn open(s: &mut State, action: &str) {
    s.dismiss();
    let t = s.tab();
    if !matches!(t.page, Page::Browse | Page::Files) || !t.can_act() {
        return;
    }
    let Some(rev) = t.revision() else { return };
    if action == "filter-files" {
        let t = s.tab_mut();
        let mut query = TextEdit::new(&t.browser.filter);
        query.anchor = 0;
        let matches = matching(&t.files, &query.text);
        let cursor = t
            .file
            .and_then(|i| matches.binary_search(&i).ok())
            .unwrap_or(0);
        *t.browser.dialog = Dialog {
            mode: Mode::Filter,
            query,
            matches,
            cursor,
            ..Default::default()
        };
        t.page = Page::Files;
        t.focus_field = Some("file-query".into());
        return;
    }
    if action == "file-history" {
        if highlighted(t).is_some() {
            s.tab_mut().file_history();
        } else {
            s.tab_mut().notice = "Highlight a changed file to see its history".into();
        }
        return;
    }
    let scoped = s.file_focus
        || matches!(action, "file-actions" | "restore-files" | "restore-from")
        || (t.page == Page::Files && t.browser.dialog.mode == Mode::Menu);
    let files = if scoped { targets(t) } else { vec![] };
    // Empty paths mean the *entire revision* to jj. Never widen an empty
    // filtered selection to all files, even while a refresh is in flight.
    if files.is_empty() && scoped {
        s.tab_mut().notice = "Select a changed file first".into();
        return;
    }
    match action {
        "file-actions" => {
            let t = s.tab_mut();
            *t.browser.dialog = Dialog {
                paths: files,
                ..Default::default()
            };
            t.page = Page::Files;
        }
        "split" => {
            let mut dialog = Dialog {
                mode: Mode::Split,
                cursor: highlighted(t).unwrap_or(0),
                picked: files.into_iter().collect(),
                second: TextEdit::new(&rev.description),
                ..Default::default()
            };
            let t = s.tab_mut();
            if t.page == Page::Files {
                dialog.menu = t.browser.dialog.menu;
                dialog.paths = std::mem::take(&mut t.browser.dialog.paths);
            }
            *t.browser.dialog = dialog;
            t.page = Page::Files;
            t.focus_field = (t.files.len() > 1).then(|| "split-list".into());
        }
        "absorb" | "restore-files" => {
            let draft = Draft {
                kind: action.into(),
                id: rev.commit_id.clone(),
                files,
                ..Default::default()
            };
            s.tab_mut().start_review(draft);
        }
        "squash" | "external-squash" | "restore-from" => {
            s.expanded = false;
            let kind = if action == "restore-from" {
                "restore-files"
            } else {
                action
            };
            s.tab_mut().start_target(kind, files);
        }
        "external-split" => s.tab_mut().external("split", files, String::new()),
        _ => {}
    }
}

pub fn unsaved(t: &Tab) -> bool {
    let d = &t.browser.dialog;
    d.mode == Mode::Split
        && (t.page == Page::Files
            || (t.page == Page::Review && t.draft.as_ref().is_some_and(|d| d.kind == "split")))
        && (!d.first.text.is_empty()
            || t.revision().is_some_and(|r| d.second.text != r.description))
}

fn edited(s: &mut State, _: &mut Tx) {
    let t = s.tab_mut();
    t.discard = false;
    t.error = None;
}

pub fn back(t: &mut Tab) {
    if !t.discard && unsaved(t) {
        t.confirm_discard();
        return;
    }
    t.discard = false;
    t.focus_field = None;
    let d = std::mem::take(t.browser.dialog.as_mut());
    if d.mode == Mode::Split && !d.paths.is_empty() {
        t.browser.dialog.menu = d.menu;
        t.browser.dialog.paths = d.paths;
    } else {
        t.leave_page();
    }
}

fn apply_filter(s: &mut State) {
    let t = s.tab_mut();
    let b = &mut t.browser;
    let d = std::mem::take(b.dialog.as_mut());
    let index = d.matches.get(d.cursor).copied();
    b.clear_filter();
    b.filter = d.query.text.clone();
    if !b.filter.is_empty() {
        b.visible = d.matches;
    }
    t.focus_field = None;
    t.leave_page();
    // Keep the last preview when nothing matches, but don't target it.
    if let Some(i) = index
        .or(t.file)
        .or_else(|| (!t.files.is_empty()).then_some(0))
    {
        select(s, i, false, false);
    }
}

fn pick(t: &mut Tab, i: usize) {
    if let Some(f) = t.files.get(i) {
        let d = &mut t.browser.dialog;
        d.cursor = i;
        toggle(&mut d.picked, &f.path);
    }
}

fn preview(s: &mut State) {
    let t = s.tab_mut();
    let Some(rev) = t.revision() else { return };
    let d = &t.browser.dialog;
    let files = ordered(&t.files, &d.picked);
    if files.is_empty() || files.len() == t.files.len() {
        return;
    }
    t.start_review(Draft {
        kind: "split".into(),
        id: rev.commit_id.clone(),
        files,
        description: d.first.text.clone(),
        second_description: d.second.text.clone(),
        ..Default::default()
    });
}

const ACTIONS: &[(&str, &str)] = &[
    ("split", "Split"),
    ("external-split", "Split in diff editor"),
    ("squash", "Squash"),
    ("external-squash", "Squash in diff editor"),
    ("absorb", "Absorb into ancestors"),
    ("restore-files", "Restore from parent"),
    ("restore-from", "Restore from another revision"),
];

fn choose(s: &mut State, i: usize) {
    s.tab_mut().browser.dialog.menu = i;
    open(s, ACTIONS[i].0);
}

pub fn action(s: &mut State, action: &str) -> bool {
    if !s.file_focus || s.tab().page != Page::Browse {
        return false;
    }
    match action {
        "back" | "files" => {
            if !s.tab().browser.filter.is_empty() {
                s.tab_mut().browser.clear_filter();
            } else {
                close(s);
            }
        }
        "select-file" => {
            if let Some(i) = highlighted(s.tab()) {
                select(s, i, true, false);
            }
        }
        "clear-selection" => s.tab_mut().browser.selected.clear(),
        "filter-files" | "file-actions" | "split" | "squash" | "absorb" | "file-history"
        | "restore-files" => open(s, action),
        _ => return false,
    }
    true
}

pub fn key(s: &mut State, e: &KeyEvent, tx: &mut Tx) -> bool {
    if s.tab().page != Page::Files {
        return false;
    }
    if e.key == Key::Escape {
        s.bindings.cancel();
        if !tx.key_repeat() {
            s.back();
        }
        return true;
    }
    let mode = s.tab().browser.dialog.mode;
    if mode == Mode::Split {
        if s.tab().files.len() < 2 {
            if e.key == Key::Left {
                if !tx.key_repeat() {
                    s.back();
                }
                return true;
            }
            return false;
        }
        if matches!(e.key, Key::Command('s' | 'd')) || (e.key == Key::Enter && e.mods.primary()) {
            if !tx.key_repeat() {
                preview(s);
            }
            return true;
        }
        if e.key == Key::Tab {
            let fields = ["split-list", "split-first", "split-second"];
            let i = fields
                .iter()
                .position(|key| tx.focus_within(key))
                .unwrap_or_default();
            tx.focus(fields[(i + if e.mods.shift { 2 } else { 1 }) % 3], true);
            return true;
        }
        if tx.text_focused() {
            return false;
        }
    }
    let binding = match mode {
        Mode::Filter => None,
        Mode::Menu => s.bindings.action("files", e),
        Mode::Split => s.bindings.action("menu", e),
    };
    let action = binding.as_deref().unwrap_or_default();
    let d = &s.tab().browser.dialog;
    let step = match e.key {
        Key::Up => -1,
        Key::Down => 1,
        _ if mode == Mode::Filter => 0,
        Key::Home => isize::MIN,
        Key::End => isize::MAX,
        _ if action == "down" => 1,
        _ if action == "up" => -1,
        _ => 0,
    };
    if step != 0 {
        let t = s.tab_mut();
        let d = &mut t.browser.dialog;
        let (cursor, n) = match mode {
            Mode::Menu => (&mut d.menu, ACTIONS.len()),
            Mode::Filter => (&mut d.cursor, d.matches.len()),
            Mode::Split => (&mut d.cursor, t.files.len()),
        };
        *cursor = step_row(*cursor, step, n);
    } else if mode != Mode::Filter && (e.key == Key::Left || action == "back") {
        if !tx.key_repeat() {
            s.back();
        }
    } else if e.key == Key::Enter
        || (mode != Mode::Filter && matches!(&e.key, Key::Text(c) if c == " "))
    {
        if !tx.key_repeat() {
            match mode {
                Mode::Menu => choose(s, d.menu),
                Mode::Filter => apply_filter(s),
                Mode::Split => {
                    let i = d.cursor;
                    pick(s.tab_mut(), i);
                }
            }
        }
    } else if mode == Mode::Menu
        && let Some(i) = ACTIONS.iter().position(|a| a.0 == action)
    {
        if !tx.key_repeat() {
            choose(s, i);
        }
    } else {
        return matches!(action, "pending" | "ignore");
    }
    true
}

pub fn checkbox(checked: bool, p: Palette) -> El {
    let box_ = el().size(15., 15.).radius(4.).center();
    if checked {
        box_.fill(p.accent)
            .child(icon(&ic::CHECK, 14.).color(p.on_accent))
    } else {
        box_.border(1., p.dim)
    }
}

pub fn overlay(s: &State, dark: bool, p: Palette, height: f32) -> El {
    let t = s.tab();
    let d = &t.browser.dialog;
    let (id, title, width) = match d.mode {
        Mode::Filter => ("file-filter", "Filter changed files", 590.),
        Mode::Menu => ("file-menu", "File actions", 550.),
        Mode::Split => ("split-revision", "Split revision", 780.),
    };
    let pane = crate::dialogs::panel(title, p).key(id).w(width);
    match d.mode {
        Mode::Menu => menu(s, pane, dark, p, height),
        Mode::Filter => filter(t, pane, dark, p, height),
        Mode::Split => split(t, pane, dark, p, height),
    }
}

const ROW: f32 = 29.;

// The filter, action scope and split picker can each contain every changed path.
fn path_list(t: &Tab, height: f32, dark: bool, p: Palette) -> El {
    let d = &t.browser.dialog;
    let n = match d.mode {
        Mode::Menu => d.paths.len(),
        Mode::Filter => d.matches.len(),
        Mode::Split => t.files.len(),
    };
    let list = col().key("file-paths").h(height).w_full().min_h(0.);
    if n == 0 {
        let text = match d.mode {
            Mode::Filter => "No matching paths",
            _ if t.diff_loading => "Loading changed files…",
            _ => "No changed files",
        };
        return list.center().child(label(text, 13., 500., p.dim));
    }
    let selected = (d.mode != Mode::Menu).then(|| format!("path-{}", d.cursor));
    list.scroll(ScrollSpec::default())
        .child(
            col()
                .growth(GrowthSpec::default())
                .w_full()
                .virtual_rows(
                    n,
                    ROW,
                    |_: &State, i| format!("path-{i}").into(),
                    move |s: &State, i| path_row(s.tab(), i, p),
                )
                .virtual_rows_version(n)
                .reveal_selected(true)
                .virtual_selected_row(selected.as_deref()),
        )
        .scroll_bar(kit(dark))
}

fn path_row(t: &Tab, i: usize, p: Palette) -> El {
    let d = &t.browser.dialog;
    let path = match d.mode {
        Mode::Menu => &d.paths[i],
        Mode::Filter => &t.files[d.matches[i]].path,
        Mode::Split => &t.files[i].path,
    };
    let mut item = row()
        .w_full()
        .h(ROW)
        .items_center()
        .px(8.)
        .gap(8.)
        .radius(5.)
        .label(path)
        .help(path);
    if d.mode != Mode::Menu {
        item = item
            .cursor(rune::Cursor::Pointer)
            .fill(if d.cursor == i { p.selected } else { p.panel })
            .hover_fill(p.hover)
            .press_fill(p.selected);
        if d.mode == Mode::Split {
            let checked = d.picked.contains(path);
            item = item
                .role("checkbox")
                .checked(checked)
                .child(checkbox(checked, p))
                .on_press(move |s: &mut State, tx: &mut Tx| {
                    tx.blur();
                    pick(s.tab_mut(), i);
                });
        } else {
            item =
                item.role("option")
                    .a11y_selected(d.cursor == i)
                    .on_press(move |s: &mut State| {
                        s.tab_mut().browser.dialog.cursor = i;
                        apply_filter(s);
                    });
            if t.browser.selected.contains(path) {
                item = item.child(icon(&ic::CHECK, 14.).color(p.accent));
            }
        }
    }
    item.child(icon(file_icons::file(crate::name(path)), 16.))
        .child(
            label(path, 12.5, 500., p.text)
                .grow(1.)
                .min_w(0.)
                .truncate_middle(),
        )
}

fn menu(s: &State, pane: El, dark: bool, p: Palette, height: f32) -> El {
    let t = s.tab();
    let d = &t.browser.dialog;
    let n = d.paths.len();
    let scope = if t.browser.selected.is_empty() {
        "Highlighted file".into()
    } else if t.browser.filter.is_empty() {
        format!("{n} selected")
    } else {
        format!("{n} selected across all files")
    };
    let mut items = col().role("listbox").label("File actions").w_full();
    for (i, &(id, name)) in ACTIONS.iter().enumerate() {
        let active = d.menu == i;
        let ink = if active { p.accent } else { p.text };
        let mut item = control(id, name, p)
            .w_full()
            .h(35.)
            .role("option")
            .a11y_selected(active)
            .fill(if active { p.selected } else { p.panel })
            .child(label(name, 13., 540., ink))
            .on_press(move |s: &mut State| choose(s, i));
        if id.starts_with("external-") {
            item = item
                .child(icon(&ic::ARROW_UP_RIGHT, 15.).color(p.dim))
                .help("Open JJ’s configured diff editor");
        }
        items = items.child(item.child(spacer()).child(mono(
            &s.bindings.hint("files", id),
            12.,
            p.muted,
        )));
    }
    pane.child(
        col()
            .gap(4.)
            .child(label(&scope, 12., 550., p.muted))
            .child(path_list(
                t,
                (n as f32 * ROW).min((height - 450.).clamp(ROW, 145.)),
                dark,
                p,
            )),
    )
    .child(rule(p))
    .child(items)
    .child(rule(p))
    .child(label(
        "↑ ↓  Select      Enter  Open      Esc  Back",
        12.,
        500.,
        p.dim,
    ))
}

fn filter(t: &Tab, pane: El, dark: bool, p: Palette, height: f32) -> El {
    let d = &t.browser.dialog;
    let n = d.matches.len();
    let input = TextInput::new(&d.query)
        .width(None)
        .height(36.)
        .label("Filter paths")
        .placeholder("Match any part of a path…")
        .leading_icon(&ic::MAGNIFYING_GLASS)
        .on_edit(|s: &mut State| &mut s.tab_mut().browser.dialog.query)
        .on_change(|s: &mut State, _| {
            let t = s.tab_mut();
            let d = &mut t.browser.dialog;
            d.matches = matching(&t.files, &d.query.text);
            d.cursor = 0;
        })
        .on_submit(|s, _| apply_filter(s))
        .build(kit(dark))
        .key("file-query");
    let h = (t.files.len() as f32 * ROW).clamp(ROW * 2., (height - 245.).clamp(ROW * 2., 380.));
    pane.child(input)
        .child(path_list(t, h, dark, p))
        .child(rule(p))
        .child(
            row()
                .items_center()
                .gap(8.)
                .child(label(
                    &format!("{n} of {} files", t.files.len()),
                    12.5,
                    500.,
                    p.muted,
                ))
                .child(spacer())
                .child(button("cancel-filter", "Cancel", p, State::back))
                .child(primary("keep-filter", "Apply filter", p, apply_filter)),
        )
}

fn split(t: &Tab, pane: El, dark: bool, p: Palette, height: f32) -> El {
    let d = &t.browser.dialog;
    let n = t.files.len();
    if n < 2 {
        let message = if n == 0 && t.diff_loading {
            "Loading changed files…"
        } else if n == 0 {
            "This revision has no changed files to split."
        } else {
            "To split a single file, choose the lines to move in JJ’s diff editor."
        };
        let mut footer =
            row()
                .gap(8.)
                .child(spacer())
                .child(button("cancel-split", "Back", p, State::back));
        if n == 1 {
            footer = footer.child(primary("split-editor", "Split in diff editor", p, |s| {
                open(s, "external-split");
            }));
        }
        return pane
            .child(label(message, 13., 500., p.muted))
            .child(rule(p))
            .child(footer);
    }
    let first = d.picked.len();
    let second = n.saturating_sub(first);
    let original = t.revision().map_or("", |r| r.description.as_str());
    let unchanged = d.second.text == original;
    let field_h = ((height - 330.) * 0.5).clamp(98., 170.);
    let paths = col()
        .key("split-list")
        .focusable(true)
        .role("group")
        .label("Split files")
        .w(346.)
        .gap(8.)
        .child(
            row()
                .items_center()
                .h(24.)
                .child(label("Files in the first change", 13., 600., p.text))
                .child(spacer())
                .child(
                    button("split-clear", "Clear", p, |s| {
                        s.tab_mut().browser.dialog.picked.clear();
                    })
                    .h(24.),
                ),
        )
        .child(path_list(t, 40. + 2. * field_h, dark, p));
    let mut second_header = row()
        .items_center()
        .h(24.)
        .child(label(
            &format!("Second change · {second}"),
            13.,
            600.,
            p.text,
        ))
        .child(spacer());
    second_header = if unchanged {
        second_header.child(label("Original description", 12., 500., p.dim))
    } else {
        second_header.child(
            button("split-reset", "Use original", p, |s| {
                let t = s.tab_mut();
                if let Some(r) = t.revision() {
                    t.browser.dialog.second = TextEdit::new(&r.description);
                }
                t.error = None;
                t.discard = false;
            })
            .h(24.),
        )
    };
    let descriptions = col()
        .grow(1.)
        .min_w(0.)
        .gap(8.)
        .child(row().items_center().h(24.).child(label(
            &format!("First change · {first}"),
            13.,
            600.,
            p.text,
        )))
        .child(
            TextArea::new(&d.first)
                .width(None)
                .rows(8)
                .max_height(field_h)
                .label("First description")
                .placeholder("Describe the selected files…")
                .return_inserts_newline(true)
                .on_edit(|s: &mut State| &mut s.tab_mut().browser.dialog.first)
                .on_change(edited)
                .build(kit(dark))
                .key("split-first"),
        )
        .child(second_header)
        .child(
            TextArea::new(&d.second)
                .width(None)
                .rows(8)
                .max_height(field_h)
                .label("Second description")
                .placeholder("Describe the remaining files…")
                .return_inserts_newline(true)
                .on_edit(|s: &mut State| &mut s.tab_mut().browser.dialog.second)
                .on_change(edited)
                .build(kit(dark))
                .key("split-second"),
        );
    let valid = first > 0 && second > 0;
    let hint = if t.discard {
        "Discard unsaved edits? Press Escape again to discard."
    } else if !valid {
        "Choose at least one file for each change."
    } else {
        "Space  Toggle file      Tab  Edit descriptions"
    };
    let preview = primary("preview-split", "Preview split", p, preview).child(label(
        &Keybind::new("mod+enter").label(),
        11.,
        550.,
        p.on_accent,
    ));
    let footer = row()
        .items_center()
        .gap(8.)
        .child(label(
            hint,
            12.,
            500.,
            if t.discard {
                p.danger
            } else if valid {
                p.dim
            } else {
                p.muted
            },
        ))
        .child(spacer())
        .child(button(
            "cancel-split",
            if t.discard { "Discard" } else { "Back" },
            p,
            State::back,
        ))
        .child(if valid {
            preview
        } else {
            preview.inert().disabled(true).opacity(0.5)
        });
    pane.child(rule(p))
        .child(
            row()
                .w_full()
                .gap(18.)
                .child(paths)
                .child(el().w(1.).fill(p.line))
                .child(descriptions),
        )
        .child(rule(p))
        .child(footer)
}

#[test]
fn split_from_filtered_selection_preserves_the_source_and_both_descriptions() {
    use crate::tests::{Repo, desktop, have_jj, settle};
    use std::{fs, path::PathBuf};

    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    let root = PathBuf::from(repo.jj(&["root"]));
    for path in ["a.txt", "b [1].txt", "c.txt"] {
        fs::write(root.join(path), path).unwrap();
    }
    repo.jj(&["describe", "-m", "Subject\n\nBody"]);
    let mut rt = desktop();
    repo.open(&mut rt);
    let text = |s: &str| Key::Text(s.into()).into();
    rt.click("file-check-2");
    settle(&mut rt);
    rt.key(text("/"));
    settle(&mut rt);
    rt.paste(" [1].TXT");
    settle(&mut rt);
    rt.key(Key::Enter.into());
    settle(&mut rt);
    assert_eq!(rt.state.tab().file, Some(1));
    rt.key(text(" "));
    settle(&mut rt);
    assert_eq!(targets(rt.state.tab()), ["b [1].txt", "c.txt"]);
    rt.key(text("m"));
    settle(&mut rt);
    rt.key(Key::Enter.into());
    settle(&mut rt);
    assert!(!unsaved(rt.state.tab()));
    rt.key(Key::Tab.into());
    settle(&mut rt);
    rt.paste("First\n\nDetails");
    settle(&mut rt);
    rt.click("preview-split");
    settle(&mut rt);
    let t = rt.state.tab();
    let draft = t.draft.as_ref().unwrap();
    assert_eq!(draft.files, ["b [1].txt", "c.txt"]);
    assert_eq!(draft.description, "First\n\nDetails");
    assert_eq!(draft.second_description, t.revision().unwrap().description);
    assert!(unsaved(t));
    rt.key(Key::Escape.into());
    settle(&mut rt);
    rt.key(Key::Escape.into());
    rt.frame(1. / 60.);
    assert!(rt.state.tab().discard);
    rt.key(Key::Escape.into());
    settle(&mut rt);
    assert!(rt.find("file-menu").is_some());
    rt.key(Key::Escape.into());
    settle(&mut rt);
    assert_eq!(targets(rt.state.tab()), ["b [1].txt", "c.txt"]);
    assert_eq!(rt.state.tab().browser.filter, " [1].TXT");
}

#[test]
fn revision_actions_and_file_actions_keep_distinct_scopes() {
    use crate::tests::{Repo, desktop, have_jj, settle};
    use std::{fs, path::PathBuf};

    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    let root = PathBuf::from(repo.jj(&["root"]));
    fs::write(root.join("base.txt"), "fix base\n").unwrap();
    fs::write(root.join("feature.txt"), "fix feature\n").unwrap();
    let mut rt = desktop();
    repo.open(&mut rt);
    let text = |s: &str| Key::Text(s.into()).into();
    rt.key(text("A"));
    settle(&mut rt);
    assert!(rt.state.tab().draft.as_ref().unwrap().files.is_empty());
    rt.key(Key::Escape.into());
    settle(&mut rt);
    rt.key(text("s"));
    settle(&mut rt);
    assert!(rt.state.tab().browser.dialog.picked.is_empty());
    rt.key(Key::Escape.into());
    settle(&mut rt);
    rt.key(Key::Right.into());
    settle(&mut rt);
    rt.key(text(" "));
    rt.key(text("j"));
    settle(&mut rt);
    for (key, kind) in [("A", "absorb"), ("r", "restore-files"), ("S", "squash")] {
        rt.key(text(key));
        settle(&mut rt);
        let d = rt.state.tab().draft.as_ref().unwrap();
        assert_eq!(d.kind, kind);
        assert_eq!(d.files, ["base.txt"]);
        rt.key(Key::Escape.into());
        settle(&mut rt);
        assert!(rt.state.file_focus);
        assert_eq!(rt.state.tab().file, Some(1));
    }
    rt.key(text("m"));
    settle(&mut rt);
    rt.click("restore-from");
    settle(&mut rt);
    assert!(rt.state.tab().page == Page::Target);
    rt.key(Key::Enter.into());
    settle(&mut rt);
    let d = rt.state.tab().draft.as_ref().unwrap();
    assert_eq!(d.files, ["base.txt"]);
    assert_eq!(d.destination, repo.commit("@-"));
    for _ in 0..2 {
        rt.key(Key::Escape.into());
        settle(&mut rt);
    }
    assert!(rt.find("file-menu").is_some());
    assert_eq!(targets(rt.state.tab()), ["base.txt"]);
}
