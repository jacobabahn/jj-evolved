//! Repository operations and change versions share a master/detail reader. Keep
//! JJ's full output: both commands interleave metadata and patches.
use crate::{
    Page, Popup, State, Tab,
    model::Draft,
    style::{Palette, button, control, label, mono, primary, rule, spacer},
};
use rune::{
    Cursor, Cx, El, GrowthSpec, Key, KeyEvent, Keybind, LineFill, ScrollPos, ScrollSpec, Span,
    TextStyle, Tx, col, el, icon, row,
};
use rune_kit::{ScrollBar, ScrollBarStyle, Spinner};
use rune_theme_opencode::{icons as ic, kit};
use serde::Deserialize;
use serde_json::Value;
use std::{cell::Cell, rc::Rc};

const PAGE: usize = 50;
const DETAILS: &str = "timeline-details";
const SCROLL: &str = "timeline-output";
const LINE: f32 = 21.;
const BLOCK: usize = 16;

#[derive(Default, PartialEq)]
enum Mode {
    #[default]
    Operations,
    Evolution,
    Status,
    LastError,
    Report(String),
}

impl Mode {
    fn title(&self) -> &str {
        match self {
            Self::Operations => "Operation history",
            Self::Evolution => "Change evolution",
            Self::Status => "Working-copy status",
            Self::LastError => "Last error",
            Self::Report(title) => title,
        }
    }

    fn history(&self) -> bool {
        matches!(self, Self::Operations | Self::Evolution)
    }
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Entry {
    #[serde(alias = "commitId")]
    id: String,
    description: String,
    time: String,
    #[serde(default)]
    current: bool,
    #[serde(default)]
    operation_description: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct EvolutionPage {
    entries: Vec<Entry>,
    has_more: bool,
}

#[derive(Default)]
pub struct Timeline {
    mode: Mode,
    entries: Vec<Entry>,
    selected: usize,
    more: bool,
    requesting_page: bool,
    document: Rc<Document>,
    scroll: Rc<Cell<ScrollPos>>,
}

pub fn open(t: &mut Tab, action: &str) {
    let mode = match action {
        "operations" => Mode::Operations,
        "evolution" if t.revision().is_some() => Mode::Evolution,
        "status" => Mode::Status,
        "last-error" => Mode::LastError,
        _ => return,
    };
    t.page = Page::Timeline;
    t.error = None;
    t.timeline = Timeline {
        mode,
        ..Default::default()
    };
    match t.timeline.mode {
        Mode::LastError => t.timeline.document = Document::new(t.last_error.clone()),
        Mode::Status => t.ask("status", "", 0, ""),
        _ => load_page(t),
    }
}

pub fn report(t: &mut Tab, title: &str, message: &str) {
    t.page = Page::Timeline;
    t.error = None;
    t.timeline = Timeline {
        mode: Mode::Report(title.into()),
        document: Document::new(message.into()),
        ..Default::default()
    };
}

fn load_page(t: &mut Tab) {
    let limit = t.timeline.entries.len() + PAGE;
    t.timeline.requesting_page = true;
    t.error = None;
    match t.timeline.mode {
        Mode::Operations => t.ask("operations", "", limit + 1, ""),
        // The bridge pins both evolution and version to the open snapshot.
        Mode::Evolution => {
            if let Some(rev) = t.revision() {
                t.ask("evolution", &rev.commit_id.clone(), limit, "");
            }
        }
        _ => {}
    }
}

fn older(t: &mut Tab) {
    if t.timeline.more && !(t.query_loading && t.timeline.requesting_page) {
        load_page(t);
    }
}

fn inspect(t: &mut Tab, index: usize) {
    let Some(entry) = t.timeline.entries.get(index) else {
        return;
    };
    let id = entry.id.clone();
    let kind = if t.timeline.mode == Mode::Operations {
        "operation"
    } else {
        "version"
    };
    t.timeline.selected = index;
    t.timeline.requesting_page = false;
    t.timeline.document = Rc::default();
    t.error = None;
    t.ask(kind, &id, 0, "");
}

fn retry(t: &mut Tab) {
    if t.timeline.mode == Mode::Status {
        open(t, "status");
    } else if t.timeline.requesting_page {
        load_page(t);
    } else {
        inspect(t, t.timeline.selected);
    }
}

fn restore(t: &mut Tab) {
    let history = &t.timeline;
    if history.mode == Mode::Operations
        && !t.query_loading
        && t.error.is_none()
        && let Some(entry) = history.entries.get(history.selected)
    {
        t.start_review(Draft {
            kind: "restore".into(),
            operation_id: entry.id.clone(),
            ..Default::default()
        });
    }
}

pub fn receive(t: &mut Tab, kind: &str, value: Value) {
    if let Err(error) = decode(t, kind, value) {
        t.error = Some(format!("Invalid {kind} response: {error}"));
    }
}

fn decode(t: &mut Tab, kind: &str, value: Value) -> serde_json::Result<()> {
    let h = &mut t.timeline;
    let (entries, more) = match kind {
        "operations" => {
            let mut entries: Vec<Entry> = serde_json::from_value(value)?;
            let limit = h.entries.len() + PAGE;
            let more = entries.len() > limit;
            entries.truncate(limit);
            (entries, more)
        }
        "evolution" => {
            let page: EvolutionPage = serde_json::from_value(value)?;
            (page.entries, page.has_more)
        }
        "operation" | "version" | "status" => {
            h.document = Document::new(serde_json::from_value(value)?);
            return Ok(());
        }
        _ => return Ok(()),
    };
    // Start at the first older item, even if new operations appeared at the head.
    let next = h
        .entries
        .last()
        .and_then(|last| entries.iter().position(|e| e.id == last.id))
        .map_or(h.entries.len(), |i| i + 1);
    let selected = next.min(entries.len().saturating_sub(1));
    h.entries = entries;
    h.more = more;
    h.requesting_page = false;
    if h.entries.is_empty() {
        h.selected = 0;
        h.document = Rc::default();
    } else {
        inspect(t, selected);
    }
    Ok(())
}

fn close(t: &mut Tab) {
    t.timeline = Timeline::default();
    t.leave_page();
}

pub fn key(s: &mut State, e: &KeyEvent, tx: &mut Tx) -> bool {
    let action = s.bindings.action("menu", e);
    let action = action.as_deref();
    match action {
        Some("pending" | "ignore") => return true,
        Some("help") => {
            s.popup(Popup::Help);
            return true;
        }
        _ => {}
    }
    let t = s.tab_mut();
    let h = &t.timeline;
    let list = h.mode.history() && !tx.focus_within(DETAILS);
    let pos = h.scroll.get();
    let scroll = |tx: &mut Tx, delta| tx.scroll_to_y(SCROLL, pos.offset[1] + delta);
    let c = match &e.key {
        Key::Text(c) if !e.mods.ctrl && !e.mods.cmd && action.is_none() => c.as_str(),
        _ => "",
    };
    // On macOS physical Control is distinct from the primary Command modifier.
    let command = match &e.key {
        Key::Command(c) => Some(*c),
        Key::Text(c) if e.mods.ctrl && c.len() == 1 => c.chars().next(),
        _ => None,
    };
    if action.is_none()
        && let Some(command) = command
    {
        match command {
            'n' => scroll(tx, LINE),
            'p' => scroll(tx, -LINE),
            'd' => scroll(tx, pos.viewport[1] / 2.),
            'u' => scroll(tx, -pos.viewport[1] / 2.),
            'l' if !tx.key_repeat() => older(t),
            'r' if h.mode == Mode::Status || t.error.is_some() => retry(t),
            _ => return false,
        }
        return true;
    }
    match &e.key {
        Key::Escape if !tx.key_repeat() => close(t),
        _ if c == "d" && !h.mode.history() && !tx.key_repeat() => close(t),
        Key::PageUp => tx.scroll_page(SCROLL, -1),
        Key::PageDown => tx.scroll_page(SCROLL, 1),
        Key::Enter if t.error.is_some() && !tx.key_repeat() => retry(t),
        Key::Tab if h.mode.history() && !e.mods.ctrl && !e.mods.cmd => {
            if list {
                tx.focus(DETAILS, true)
            } else {
                tx.blur()
            }
        }
        Key::Right | Key::Enter if list => tx.focus(DETAILS, true),
        _ if c == "l" && list => tx.focus(DETAILS, true),
        _ if (e.key == Key::Left || action == Some("back")) && !tx.key_repeat() => {
            if tx.focus_within(DETAILS) && h.mode.history() {
                tx.blur()
            } else {
                close(t)
            }
        }
        _ if c == "r" && !tx.key_repeat() => restore(t),
        Key::Home if !list => tx.scroll_to_y(SCROLL, 0.),
        Key::End if !list => tx.scroll_to_bottom_instant(SCROLL),
        _ => {
            let down = e.key == Key::Down || action == Some("down");
            let up = e.key == Key::Up || action == Some("up");
            if !list && (down || up) {
                scroll(tx, if down { LINE } else { -LINE });
                return true;
            }
            let last = h.entries.len().saturating_sub(1);
            let index = match e.key {
                Key::Home => 0,
                Key::End => last,
                _ if up => h.selected.saturating_sub(1),
                _ if down => (h.selected + 1).min(last),
                _ => return false,
            };
            if index != h.selected {
                inspect(t, index)
            }
        }
    }
    true
}

// Store one copy and a sparse byte index. Even a minified file shouldn't
// force Rune to shape the entire patch just to draw the first viewport.
#[derive(Default)]
struct Document {
    text: String,
    starts: Vec<usize>,
}

impl Document {
    fn new(text: String) -> Rc<Self> {
        let mut starts = vec![0];
        for end in text
            .match_indices('\n')
            .map(|(i, _)| i + 1)
            .skip(BLOCK - 1)
            .step_by(BLOCK)
            .chain([text.len()])
        {
            let mut start = *starts.last().unwrap();
            while end - start > 8192 {
                start = text.floor_char_boundary(start + 8192);
                starts.push(start);
            }
            if start < end {
                starts.push(end);
            }
        }
        Rc::new(Self { text, starts })
    }

    fn block(&self, i: usize, p: Palette, error: bool, status: bool) -> El {
        let text = &self.text[self.starts[i]..self.starts[i + 1]];
        let text = text.strip_suffix('\n').unwrap_or(text);
        let mut spans = Vec::new();
        let mut fills = Vec::new();
        let mut start = 0;
        for line in text.split('\n') {
            let end = start + line.len();
            let span = Span::new(start, end);
            if (error && self.starts[i] + start == 0) || line.starts_with("Error:") {
                spans.push(span.bold().color(p.danger));
            } else if line.starts_with("diff --git ")
                || line.ends_with(':') && !line.starts_with([' ', '+', '-'])
            {
                spans.push(span.bold().color(p.text));
                fills.push(
                    LineFill::new(start, end)
                        .radius(0.)
                        .outset_x(14.)
                        .bg(p.raised),
                );
            } else if status && line.starts_with("Working copy ") {
                spans.push(span.bold().color(p.accent));
            } else if line.starts_with("@@")
                || status && line.starts_with("M ")
                || line.starts_with("Warning:")
            {
                spans.push(span.color(p.warning));
            } else if line.starts_with(['+', '-'])
                || status && (line.starts_with("A ") || line.starts_with("D "))
            {
                let ink = if line.starts_with(['+', 'A']) {
                    p.accent
                } else {
                    p.danger
                };
                spans.push(span.color(ink));
                fills.push(
                    LineFill::new(start, end)
                        .radius(0.)
                        .outset_x(14.)
                        .bg(ink.alpha(0.08))
                        .left_bar(2., ink.alpha(0.65)),
                );
            } else if line.starts_with("index ")
                || line.starts_with("args:")
                || line.starts_with("Commit ")
            {
                spans.push(span.color(p.dim));
            }
            start = end + 1;
        }
        mono(text, 13., p.text)
            .font(TextStyle::new(13., 450.).mono().lh(LINE))
            .w_full()
            .min_h(LINE)
            .wrap_anywhere()
            .by_line()
            .spans(spans)
            .line_fills(fills)
            .selectable(true)
    }
}

fn viewport(key: &str) -> El {
    col()
        .key(key)
        .w_full()
        .grow(1.)
        .min_h(0.)
        .scroll(ScrollSpec {
            stick_bottom: false,
        })
}

fn bars(p: Palette) -> ScrollBarStyle {
    ScrollBarStyle::native(p.dim.alpha(0.55), p.muted).inside()
}

fn output(t: &Tab, dark: bool, p: Palette) -> El {
    let h = &t.timeline;
    let scroll = h.scroll.clone();
    let viewport = viewport(SCROLL).on_scroll_offset(move |pos| scroll.set(pos));
    if let Some(error) = &t.error {
        return viewport
            .child(
                col()
                    .w_full()
                    .padding(20.)
                    .gap(12.)
                    .child(label("Unable to load details", 15., 640., p.danger))
                    .child(
                        label(error, 13., 480., p.muted)
                            .w_full()
                            .wrap_anywhere()
                            .selectable(true),
                    )
                    .child(button("timeline-retry", "Retry", p, |s| retry(s.tab_mut()))),
            )
            .scroll_bar_styled(bars(p));
    }
    if h.document.text.is_empty() {
        let mut empty = col().w_full().grow(1.).min_h(0.).center().gap(10.);
        let message = if t.query_loading {
            empty = empty.child(Spinner::new().color(p.accent).build(kit(dark)));
            "Loading…"
        } else {
            match h.mode {
                Mode::LastError => "No errors recorded",
                Mode::Operations if h.entries.is_empty() => "No operations available",
                Mode::Evolution if h.entries.is_empty() => "No versions available for this change",
                Mode::Report(_) => "No report details",
                _ => "No changes to show",
            }
        };
        return empty.child(label(message, 13., 500., p.muted));
    }
    let doc = h.document.clone();
    let copy = doc.clone();
    let error = h.mode == Mode::LastError;
    let status = h.mode == Mode::Status;
    let count = doc.starts.len() - 1;
    let blocks = col()
        .key("timeline-blocks")
        .w_full()
        .growth(GrowthSpec::default())
        .selection_group(true)
        .virtual_rows(
            count,
            BLOCK as f32 * LINE,
            |_: &State, i| format!("block-{i}").into(),
            move |_: &State, i| doc.block(i, p, error, status),
        )
        .virtual_rows_version(count)
        .virtual_overscan(0.8, 0.3)
        .virtual_document_copy(h.selected as u64, move |range| {
            let (a, b) = (range.start(), range.end());
            let start = copy.starts.get(a.row_index())? + a.byte_offset();
            let end = copy.starts.get(b.row_index())? + b.byte_offset();
            copy.text.get(start..end).map(str::to_owned)
        });
    viewport
        .child(col().w_full().px(18.).py(14.).child(blocks))
        .scroll_bar_styled(bars(p))
}

fn short(id: &str) -> &str {
    id.get(..12).unwrap_or(id)
}

fn entry_row(t: &Tab, i: usize, height: f32, p: Palette) -> El {
    let h = &t.timeline;
    let entry = &h.entries[i];
    let selected = h.selected == i;
    let version = h.mode == Mode::Evolution;
    let current = entry.current || version && t.revision().is_some_and(|r| r.commit_id == entry.id);
    let ink = if selected || current { p.accent } else { p.dim };
    let title = entry
        .description
        .trim()
        .lines()
        .next()
        .unwrap_or("(no description)");
    let mut meta = row()
        .w_full()
        .items_center()
        .gap(8.)
        .child(mono(short(&entry.id), 11.5, ink));
    if current {
        meta = meta.child(label(
            if version {
                "Selected revision"
            } else {
                "Current"
            },
            11.5,
            600.,
            p.accent,
        ));
    }
    meta = meta
        .child(spacer())
        .child(label(&entry.time, 11.5, 450., p.muted).shrink().truncate());
    let mut info = col().grow(1.).min_w(0.).gap(3.).child(
        label(title, 13.5, if selected { 640. } else { 510. }, p.text)
            .w_full()
            .truncate()
            .help_when_truncated(title),
    );
    if version {
        info = info.child(
            label(&entry.operation_description, 12., 450., p.muted)
                .w_full()
                .truncate()
                .help_when_truncated(&entry.operation_description),
        );
    }
    let segment = |visible| {
        el().grow(1.).w(1.5).fill(if visible {
            p.line
        } else {
            rune::Color::TRANSPARENT
        })
    };
    let dot = el()
        .size(11., 11.)
        .radius(5.5)
        .border(2., ink)
        .center()
        .child(el().size(5., 5.).radius(2.5).fill(if selected {
            ink
        } else {
            rune::Color::TRANSPARENT
        }));
    let id = entry.id.clone();
    row()
        .w_full()
        .h(height)
        .items_center()
        .pl(14.)
        .pr(18.)
        .gap(12.)
        .role("option")
        .label(format!("{title} · {} · {}", short(&id), entry.time))
        .a11y_selected(selected)
        .cursor(Cursor::Pointer)
        .fill(if selected { p.selected } else { p.bg })
        .hover_fill(if selected {
            p.selected.mix(p.accent, 0.05)
        } else {
            p.hover
        })
        .press_fill(p.selected)
        .child(
            col()
                .h_full()
                .items_center()
                .child(segment(i > 0))
                .child(dot)
                .child(segment(i + 1 < h.entries.len() || h.more)),
        )
        .child(info.child(meta))
        .on_press(move |s: &mut State, tx: &mut Tx| {
            tx.blur();
            let t = s.tab_mut();
            if let Some(index) = t.timeline.entries.iter().position(|e| e.id == id)
                && (index != t.timeline.selected || t.error.is_some())
            {
                inspect(t, index);
            }
        })
}

fn list(t: &Tab, width: f32, p: Palette) -> El {
    let h = &t.timeline;
    let versions = h.mode == Mode::Evolution;
    let height = if versions { 76. } else { 56. };
    let rows = col()
        .key("timeline-rows")
        .w_full()
        .role("listbox")
        .label(h.mode.title())
        .growth(GrowthSpec::default())
        .virtual_rows(
            h.entries.len(),
            height,
            |_: &State, i| format!("timeline-entry-{i}").into(),
            move |s: &State, i| entry_row(s.tab(), i, height, p),
        )
        .virtual_rows_version(h.entries.len())
        .reveal_selected(true)
        .virtual_selected_row(Some(&format!("timeline-entry-{}", h.selected)));
    let mut pane = col()
        .key("timeline-list")
        .fill(p.bg)
        .w(width)
        .h_full()
        .min_h(0.)
        .clip_soft(0.)
        .child(
            viewport("timeline-scroll")
                .child(rows)
                .scroll_bar_styled(bars(p)),
        );
    if h.more {
        let text = if versions {
            "Load older versions"
        } else {
            "Load older operations"
        };
        let more = if h.requesting_page && t.query_loading {
            label("Loading older entries…", 12.5, 500., p.muted)
        } else {
            button("timeline-more", text, p, |s| older(s.tab_mut())).child(mono(
                &Keybind::new("mod+l").label(),
                11.,
                p.muted,
            ))
        };
        pane = pane
            .child(rule(p))
            .child(row().w_full().h(48.).center().child(more));
    }
    pane
}

fn header(t: &Tab, p: Palette) -> El {
    let h = &t.timeline;
    let mut bar = row()
        .w_full()
        .h(52.)
        .px(14.)
        .items_center()
        .gap(10.)
        .fill(p.panel)
        .child(
            control("timeline-back", "Back", p)
                .px(6.)
                .help("Back to history · Esc")
                .child(icon(&ic::ARROW_LEFT, 17.).color(p.muted))
                .on_press(|s: &mut State| close(s.tab_mut())),
        )
        .child(
            label(
                h.mode.title(),
                16.,
                650.,
                if h.mode == Mode::LastError {
                    p.danger
                } else {
                    p.text
                },
            )
            .shrink()
            .truncate(),
        );
    if h.mode == Mode::Evolution
        && let Some(rev) = t.revision()
    {
        bar = bar.child(mono(rev.short(), 12.5, p.accent));
    }
    if h.mode.history() && !h.entries.is_empty() {
        let count = format!("{}{}", h.entries.len(), if h.more { "+" } else { "" });
        bar = bar.child(mono(&count, 12., p.dim));
    }
    bar = bar.child(spacer());
    if let Some(entry) = h.entries.get(h.selected) {
        let id = entry.id.clone();
        let copy = if h.mode == Mode::Operations {
            "Copy operation ID"
        } else {
            "Copy commit ID"
        };
        bar = bar.child(
            control("timeline-copy-id", copy, p)
                .help(format!("{copy} · {id}"))
                .child(mono(short(&id), 12., p.muted))
                .child(icon(&ic::COPY, 13.).color(p.dim))
                .on_press(move |_: &mut State, tx: &mut Tx| tx.copy(id.clone())),
        );
    }
    if h.mode == Mode::Status {
        bar = bar.child(
            control("timeline-refresh", "Refresh status", p)
                .help("Refresh status")
                .child(icon(&ic::REFRESH, 16.).color(p.muted))
                .on_press(|s: &mut State| open(s.tab_mut(), "status")),
        );
    }
    let copy = control("timeline-copy", "Copy all", p)
        .fill(p.raised)
        .child(icon(&ic::COPY, 14.).color(p.muted))
        .child(label("Copy all", 12.5, 550., p.text))
        .on_press(|s: &mut State, tx: &mut Tx| tx.copy(s.tab().timeline.document.text.clone()));
    bar = bar.child(if h.document.text.is_empty() || t.error.is_some() {
        copy.disabled(true).inert().opacity(0.5)
    } else {
        copy
    });
    if h.mode == Mode::Operations && !h.entries.is_empty() {
        let review = primary("timeline-restore", "Review restore", p, |s| {
            restore(s.tab_mut())
        })
        .help("Review restoring repository state and local bookmarks · r");
        bar = bar.child(if t.query_loading || t.error.is_some() {
            review.disabled(true).inert().opacity(0.5)
        } else {
            review
        });
    }
    bar
}

pub fn view(s: &State, cx: &mut Cx<State>, dark: bool) -> El {
    let p = Palette::new(dark);
    let t = s.tab();
    let h = &t.timeline;
    let mut body = row().key("timeline-body").grow(1.).min_h(0.).w_full();
    let mut footer = row()
        .w_full()
        .h(32.)
        .px(16.)
        .items_center()
        .gap(8.)
        .fill(p.panel);
    if h.mode.history() {
        let width = (cx.window_size().0 * 0.36).clamp(330., 540.).round();
        body = body
            .child(list(t, width, p))
            .child(el().w(1.).h_full().fill(p.line));
        footer = footer
            .child(label(
                if h.mode == Mode::Operations {
                    "Operation details"
                } else {
                    "Version changes"
                },
                11.5,
                550.,
                p.muted,
            ))
            .child(spacer())
            .child(mono("↑ ↓", 11.5, p.muted))
            .child(label("Navigate", 11.5, 450., p.dim))
            .child(mono("Tab", 11.5, p.muted))
            .child(label("Switch pane", 11.5, 450., p.dim));
        if h.mode == Mode::Operations {
            footer = footer.child(mono("R", 11.5, p.muted)).child(label(
                "Review restore",
                11.5,
                450.,
                p.dim,
            ));
        }
    } else {
        footer = footer.child(spacer());
    }
    footer = footer
        .child(mono("PgUp PgDn", 11.5, p.muted))
        .child(label("Scroll", 11.5, 450., p.dim))
        .child(mono("Esc", 11.5, p.muted))
        .child(label("Back", 11.5, 450., p.dim));
    let details = col()
        .key(DETAILS)
        .role("region")
        .label(h.mode.title())
        .grow(1.)
        .min_w(0.)
        .min_h(0.)
        .h_full()
        .clip_soft(0.)
        .fill(p.panel)
        .focusable(true)
        .focus_ring(1., -1., p.accent)
        .child(
            col()
                .key(format!("document-{}", h.selected))
                .w_full()
                .grow(1.)
                .min_h(0.)
                .child(output(t, dark, p)),
        );
    col()
        .key(format!("timeline-{}", s.active))
        .w_full()
        .grow(1.)
        .min_h(0.)
        .child(header(t, p))
        .child(rule(p).key("timeline-header-rule"))
        .child(body.child(details))
        .child(rule(p).key("timeline-footer-rule"))
        .child(footer)
}
