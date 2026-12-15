//! The revision, changed files and review surface all belong to the active tab.
use crate::model::Revision;
use crate::style::{Palette, control, label, mono, rule, spacer};
use crate::{Page, State, Tab, files};
use rune::{
    Cursor, Cx, El, GrowthSpec, Key, KeyEvent, Phase, ScrollSpec, TextStyle, Tx, col, el, icon, row,
};
use rune_kit::diff::{DiffLook, DiffMode, DiffState, DiffView, FileStatus, Hunk, parse};
use rune_kit::syntax::{Syntax, SyntaxTheme};
use rune_kit::{Kit, ScrollBar, ScrollBarStyle, Spinner};
use rune_theme_opencode::{file_icons, icons as ic, kit};
use std::{cell::Cell, collections::HashMap};

const FILE_H: f32 = 27.;
const LINE_H: f32 = 20.;
const HEADER_H: f32 = 33.;
// DiffView puts the scroll viewport inside a ScrollBar when bars are enabled.
pub const DIFF_SCROLL: &str = "diff/scroll-scroll-area/scroll";

#[derive(Default)]
pub struct Inspector {
    diff: DiffState,
    viewport: Cell<Option<[f32; 4]>>,
    collapsed: bool,
    file_height: Option<f32>,
    counts: HashMap<String, (usize, usize)>,
    total: (usize, usize),
    invalid_patch: bool,
}

/// Parsed on the dispatcher thread before waking Rune. The display state
/// (including folds, text selection and scroll position) stays on the UI thread.
#[derive(Debug)]
pub struct Patch {
    files: Vec<ParsedFile>,
    counts: HashMap<String, (usize, usize)>,
    total: (usize, usize),
    invalid: bool,
}

// FileDiff itself is !Send: full-text diffs can hold Rc-backed sources.
// A patch has no such sources. Move only the header fields and paired hunks.
#[derive(Debug)]
struct ParsedFile {
    old_path: Option<String>,
    new_path: Option<String>,
    status: FileStatus,
    similarity: Option<u8>,
    old_mode: Option<String>,
    new_mode: Option<String>,
    binary: bool,
    hunks: Vec<Hunk>,
}

impl Patch {
    pub fn parse(patch: String) -> Self {
        let files = parse(&patch);
        let invalid = files.is_empty() && !patch.trim().is_empty();
        let mut counts = HashMap::new();
        let mut total = (0, 0);
        for file in &files {
            let stats = (file.additions(), file.deletions());
            total.0 += stats.0;
            total.1 += stats.1;
            counts.insert(file.path().to_owned(), stats);
        }
        let files = files
            .into_iter()
            .map(|f| ParsedFile {
                old_path: f.old_path,
                new_path: f.new_path,
                status: f.status,
                similarity: f.similarity,
                old_mode: f.old_mode,
                new_mode: f.new_mode,
                binary: f.binary,
                hunks: f.hunks,
            })
            .collect();
        Self {
            files,
            counts,
            total,
            invalid,
        }
    }
}

impl Inspector {
    pub fn scroll_preview(&self, tx: &mut Tx, direction: f32, half_page: bool) {
        let Some([x, y, w, h]) = self.viewport.get() else {
            return;
        };
        let step = if half_page {
            ((h - HEADER_H) / 2.).max(LINE_H)
        } else {
            LINE_H
        };
        // DiffView owns its scroll handler. Read the drawn list origin only
        // on keypress, so wheel scrolling doesn't trigger view rebuilds.
        tx.elements_at_in_any(DIFF_SCROLL, x + w / 2., y + h / 2., move |hits, tx| {
            if let Some(rows) = hits.iter().find(|el| el.key() == Some("rows")) {
                tx.scroll_to_y(DIFF_SCROLL, y - rows.rect()[1] + direction * step);
            }
        });
    }

    pub fn reset_file_counts(&mut self) {
        self.counts.clear();
    }

    pub fn set_patch(&mut self, patch: Patch) {
        // A single-file preview updates just that row. The next file summary
        // invalidates these counts, including on a working-copy rewrite.
        self.counts.extend(patch.counts);
        self.total = patch.total;
        self.invalid_patch = patch.invalid;
        // Keep the tab's mode and wrapping, but discard old selections and folds.
        // Rune's empty patch constructor is private; using from_texts would
        // incorrectly enable expanding context beyond the hunks supplied by jj.
        let empty = parse("diff --git a/file b/file\n").pop().unwrap();
        self.diff.set_files(
            patch
                .files
                .into_iter()
                .map(|f| {
                    let mut file = empty.clone();
                    file.old_path = f.old_path;
                    file.new_path = f.new_path;
                    file.status = f.status;
                    file.similarity = f.similarity;
                    file.old_mode = f.old_mode;
                    file.new_mode = f.new_mode;
                    file.binary = f.binary;
                    file.hunks = f.hunks;
                    file
                })
                .collect(),
        );
    }
}

pub fn key(s: &mut State, event: &KeyEvent, tx: &mut Tx) -> bool {
    let tab = s.tab_mut();
    if tx.text_focused()
        || tab.diff_loading
        || tab.diff_error.is_some()
        || tab.revision().is_none()
        || tab.inspector.diff.files().is_empty()
    {
        return false;
    }
    if tab.inspector.diff.key(event, tx) {
        return true;
    }
    if event.mods.cmd || event.mods.ctrl || event.mods.alt || event.mods.shift {
        return false;
    }
    match event.key {
        Key::PageDown => tx.scroll_page(DIFF_SCROLL, 1),
        Key::PageUp => tx.scroll_page(DIFF_SCROLL, -1),
        Key::Home => tx.scroll_to_y(DIFF_SCROLL, 0.),
        Key::End => tx.scroll_to_bottom_instant(DIFF_SCROLL),
        // DiffState returns false at the first/last hunk or file. Don't let
        // that boundary press switch revisions underneath a focused review.
        Key::Text(ref t)
            if tx.focus_within("diff") && matches!(t.as_str(), "j" | "k" | "[" | "]") => {}
        _ => return false,
    }
    true
}

pub fn view(s: &State, cx: &mut Cx<State>, dark: bool) -> El {
    let p = Palette::new(dark);
    let k = kit(dark);
    let tab = s.tab();
    let inspector = &tab.inspector;
    let [width, height] = cx
        .layout_size("inspector")
        .unwrap_or([500., cx.window_size().1]);
    let mut pane = col()
        .key("inspector")
        .role("region")
        .label("Revision details")
        .grow(1.)
        .h_full()
        .min_h(0.)
        .min_w(0.)
        .clip_soft(0.)
        .fill(p.panel);
    let expand = expand_button(s.expanded, p);
    let Some(rev) = tab.revision() else {
        return pane
            .child(
                row()
                    .w_full()
                    .h(44.)
                    .px(12.)
                    .items_center()
                    .child(spacer())
                    .child(expand),
            )
            .child(message(
                icon(&ic::BRANCH, 22.).color(p.dim),
                "Select a revision to see its changes",
                p,
            ));
    };
    pane = pane
        .child(details(rev, expand, width, p))
        .child(rule(p).key("metadata-rule"));
    if rev.conflict {
        let (caption, action) = if tab.conflicts {
            ("Conflicts vs first parent", "Show changes")
        } else {
            ("Unresolved conflicts", "Show conflicts")
        };
        pane = pane.child(
            row()
                .key("conflict-banner")
                .w_full()
                .h(38.)
                .px(14.)
                .gap(8.)
                .items_center()
                .fill(p.danger.alpha(0.07))
                .child(icon(&ic::WARNING, 15.).color(p.danger))
                .child(
                    label(caption, 12., 570., p.danger)
                        .shrink()
                        .truncate()
                        .help_when_truncated(caption),
                )
                .child(spacer())
                .child(
                    crate::style::button("toggle-conflicts", action, p, |s| {
                        s.file_focus = false;
                        let t = s.tab_mut();
                        t.browser = Default::default();
                        t.inspector.reset_file_counts();
                        t.request_diff(None, !t.conflicts);
                    })
                    .h(25.),
                )
                .child(if tab.page == Page::Browse && tab.can_act() {
                    crate::style::button("resolve-conflicts", "Resolve…", p, |s| {
                        s.begin("resolve")
                    })
                    .h(25.)
                    .help("Open JJ’s configured merge editor")
                } else {
                    el()
                }),
        );
    }
    if !tab.files.is_empty() {
        let collapsed = inspector.collapsed && tab.file.is_none();
        pane = pane.child(files_header(tab, collapsed, width, p).key("files-heading"));
        if !collapsed {
            let n = tab.browser.count(tab.files.len());
            if !tab.browser.filter.is_empty() {
                pane = pane.child(filter_bar(tab, n, p));
            }
            // Fit small changes exactly, and reserve room for reviewing code even
            // when the user drags the splitter to the bottom of a short window.
            let max = (height - 310.).max(FILE_H).min(n.max(1) as f32 * FILE_H);
            let h = inspector.file_height.unwrap_or(5. * FILE_H).min(max);
            pane = pane.child(file_list(tab, h, p));
            if max > FILE_H {
                pane = pane.child(splitter(h, max, p));
            }
        }
        pane = pane.child(rule(p).key("files-rule"));
    }
    if tab.diff_loading {
        return pane.child(message(
            Spinner::new().color(p.accent).build(k),
            "Loading changes…",
            p,
        ));
    }
    let error = tab.diff_error.as_deref().or_else(|| {
        inspector
            .invalid_patch
            .then_some("Unrecognized patch format")
    });
    if let Some(error) = error {
        return pane.child(
            col()
                .key("diff-error")
                .w_full()
                .grow(1.)
                .min_h(0.)
                .scroll(ScrollSpec {
                    stick_bottom: false,
                })
                .child(
                    col()
                        .w_full()
                        .padding(18.)
                        .gap(8.)
                        .child(
                            row()
                                .items_center()
                                .gap(6.)
                                .child(icon(&ic::WARNING, 16.).color(p.danger))
                                .child(label("Couldn’t load changes", 13., 600., p.danger)),
                        )
                        .child(
                            label(error, 12.5, 450., p.muted)
                                .w_full()
                                .wrap()
                                .selectable(true),
                        ),
                )
                .scroll_bar(k),
        );
    }
    if inspector.diff.files().is_empty() {
        if rev.conflict {
            let text = if tab.conflicts {
                "Conflicts unchanged from first parent"
            } else {
                "No changes relative to merged parents"
            };
            return pane.child(message(icon(&ic::WARNING, 22.).color(p.danger), text, p));
        }
        let title = if tab.file.is_some() {
            "No changes in this file"
        } else {
            "No changes in this revision"
        };
        return pane.child(message(icon(&ic::CIRCLE_CHECK, 22.).color(p.dim), title, p));
    }
    // Keep the viewport stable through presentation changes, but start each
    // new patch at the top, even when it has the same row keys as the last.
    inspector.viewport.set(cx.layout(DIFF_SCROLL));
    pane.child(toolbar(inspector, width, p)).child(
        col()
            .key(format!("patch-{}-{:?}", rev.commit_id, tab.file))
            .w_full()
            .grow(1.)
            .min_h(0.)
            .clip_soft(0.)
            .child(diff(s, k, p)),
    )
}

fn message(glyph: El, title: &str, p: Palette) -> El {
    col()
        .key("diff-status")
        .w_full()
        .grow(1.)
        .min_h(0.)
        .center()
        .gap(10.)
        .child(glyph)
        .child(label(title, 13., 500., p.muted))
}

fn tool(id: &str, title: &str, p: Palette) -> El {
    control(id, title, p)
        .focusable(true)
        .keyboard_focus_only()
        .focus_ring(1., -1., p.accent)
        .h(26.)
        .px(6.)
        .gap(5.)
        .radius(5.)
}

fn expand_button(expanded: bool, p: Palette) -> El {
    let (glyph, hint) = if expanded {
        (&ic::LAYOUT_LEFT, "Show revision graph")
    } else {
        (&ic::OUTLINE_MAXIMIZE, "Expand inspector")
    };
    tool("inspector-expand", hint, p)
        .help(hint)
        .child(icon(glyph, 16.).color(p.muted))
        .on_press(|s: &mut State| s.expanded = !s.expanded)
}

fn details(rev: &Revision, expand: El, width: f32, p: Palette) -> El {
    let mut heading = row().w_full().items_center().gap(8.).child(
        label(rev.title(), 16., 650., p.text)
            .grow(1.)
            .truncate()
            .help_when_truncated(rev.title())
            .selectable(true),
    );
    if rev.conflict {
        heading = heading.child(label("Conflict", 12., 600., p.danger).key("conflict"));
    }
    let mut metadata = row().w_full().items_center().gap(6.);
    if rev.working_copy {
        metadata = metadata.child(
            row()
                .key("working-copy-badge")
                .h(20.)
                .px(6.)
                .radius(4.)
                .items_center()
                .fill(p.selected)
                .child(mono("@", 12., p.accent))
                .child(label(
                    if width >= 450. { "  Working copy" } else { "" },
                    11.,
                    600.,
                    p.accent,
                )),
        );
    }
    let author = if rev.author.is_empty() {
        "Unknown author"
    } else {
        &rev.author
    };
    metadata = metadata
        .child(
            label(author, 12., 500., p.muted)
                .truncate()
                .shrink()
                .help_when_truncated(author),
        )
        .child(el().size(1., 12.).fill(p.line));
    let commit = rev.commit_id.get(..8).unwrap_or(&rev.commit_id);
    for (id, hint, short, full, color) in [
        (
            "copy-change",
            "Copy change ID",
            rev.short(),
            &rev.change_id,
            p.accent,
        ),
        (
            "copy-commit",
            "Copy commit ID",
            commit,
            &rev.commit_id,
            p.muted,
        ),
    ] {
        let value = full.clone();
        metadata = metadata.child(
            tool(id, hint, p)
                .h(22.)
                .px(4.)
                .shrink()
                .help(format!("{hint} · {value}"))
                .child(mono(short, 12., color).truncate().shrink())
                .child(icon(&ic::COPY, 12.).color(p.dim))
                .on_press(move |_: &mut State, tx: &mut Tx| tx.copy(value.clone())),
        );
    }
    let mut details = col()
        .key("revision-details")
        .w_full()
        .px(16.)
        .py(12.)
        .gap(5.)
        .child(heading.child(expand));
    if let Some((_, body)) = rev.description.trim().split_once('\n') {
        details = details.child(
            col()
                .key("revision-body")
                .w_full()
                .max_h(68.)
                .scroll(ScrollSpec {
                    stick_bottom: false,
                })
                .child(
                    label(body.trim(), 12.5, 450., p.muted)
                        .w_full()
                        .wrap()
                        .selectable(true),
                )
                .scroll_bar_styled(bars(p)),
        );
    }
    details = details.child(metadata);
    if !rev.bookmarks.is_empty() || !rev.tags.is_empty() {
        let refs = [rev.bookmarks.as_str(), rev.tags.as_str()]
            .into_iter()
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join("  ·  ");
        details = details.child(
            row()
                .key("references")
                .w_full()
                .items_center()
                .gap(5.)
                .child(icon(&ic::BRANCH, 14.).color(p.warning))
                .child(
                    mono(&refs, 11.5, p.warning)
                        .truncate()
                        .shrink()
                        .help_when_truncated(refs),
                ),
        );
    }
    details
}

fn files_header(tab: &Tab, collapsed: bool, width: f32, p: Palette) -> El {
    let chevron = if collapsed {
        &ic::CHEVRON_RIGHT
    } else {
        &ic::CHEVRON_DOWN
    };
    let toggle = tool("files-toggle", "Changed files", p)
        .expanded(!collapsed)
        .child(icon(chevron, 16.).color(p.muted))
        .child(label("Changed files", 12.5, 600., p.text))
        .child(
            row()
                .px(6.)
                .h(18.)
                .center()
                .radius(5.)
                .fill(p.raised)
                .child(mono(&tab.files.len().to_string(), 11., p.muted)),
        )
        .on_press(move |s: &mut State| {
            s.tab_mut().inspector.collapsed = !collapsed;
            if !collapsed
                && (s.tab().file.is_some()
                    || !s.tab().browser.selected.is_empty()
                    || !s.tab().browser.filter.is_empty())
            {
                files::close(s);
            }
        });
    let mut header = row()
        .w_full()
        .h(36.)
        .px(8.)
        .items_center()
        .child(toggle)
        .child(spacer());
    if tab.page == Page::Browse {
        let n = tab.browser.selected.len();
        let compact = width < 540.;
        if n > 0 {
            let title = if compact {
                n.to_string()
            } else {
                format!("{n} selected")
            };
            header = header.child(
                tool("clear-selection", "Clear file selection", p)
                    .help("Clear file selection")
                    .fill(p.selected)
                    .child(label(&title, 12., 550., p.accent))
                    .child(icon(&ic::CLOSE, 13.).color(p.accent))
                    .on_press(|s: &mut State| s.tab_mut().browser.selected.clear()),
            );
        }
        header = header.child(
            tool("filter-files", "Filter changed files", p)
                .help("Filter changed files")
                .child(
                    icon(&ic::MAGNIFYING_GLASS, 16.).color(if tab.browser.filter.is_empty() {
                        p.muted
                    } else {
                        p.accent
                    }),
                )
                .on_press(|s: &mut State| files::open(s, "filter-files")),
        );
        if tab.file.is_some() && tab.browser.count(tab.files.len()) > 0 {
            header = header.child(
                tool("file-history", "Show file history", p)
                    .help("History of the highlighted file")
                    .child(icon(&ic::OUTLINE_LIST_CHANGELOG, 16.).color(p.muted))
                    .on_press(|s: &mut State| files::open(s, "file-history")),
            );
        }
        if tab.file.is_some() || n > 0 {
            let mut menu = tool("file-actions", "File actions", p)
                .help("File actions")
                .child(icon(&ic::OUTLINE_DOTS, 16.).color(p.muted))
                .on_press(|s: &mut State| files::open(s, "file-actions"));
            if !compact {
                menu = menu.child(label("Actions", 12., 550., p.muted));
            }
            header = header.child(menu);
        }
    }
    if tab.file.is_some() {
        let mut all = tool("file-all", "Show all files", p)
            .help("Return to the full diff and clear file selection")
            .child(icon(&ic::ARROW_LEFT, 14.).color(p.accent))
            .on_press(files::close);
        if width >= 540. || tab.browser.selected.is_empty() {
            all = all.child(label("All files", 12., 550., p.accent));
        }
        header = header.child(all);
    }
    header
}

fn filter_bar(tab: &Tab, n: usize, p: Palette) -> El {
    row()
        .key("active-file-filter")
        .w_full()
        .h(30.)
        .px(10.)
        .gap(8.)
        .items_center()
        .child(
            tool("edit-file-filter", "Edit file filter", p)
                .grow(1.)
                .min_w(0.)
                .fill(p.selected)
                .child(
                    mono(&format!("/{}", tab.browser.filter), 12., p.accent)
                        .grow(1.)
                        .min_w(0.)
                        .truncate()
                        .help_when_truncated(&tab.browser.filter),
                )
                .child(label(
                    &format!("{n} of {} files", tab.files.len()),
                    12.,
                    500.,
                    p.muted,
                ))
                .on_press(|s: &mut State| files::open(s, "filter-files")),
        )
        .child(
            tool("clear-file-filter", "Clear file filter", p)
                .help("Clear file filter")
                .child(icon(&ic::CLOSE, 15.).color(p.muted))
                .on_press(|s: &mut State| s.tab_mut().browser.clear_filter()),
        )
}

fn bars(p: Palette) -> ScrollBarStyle {
    ScrollBarStyle::native(p.dim.alpha(0.55), p.muted).inside()
}

fn file_list(tab: &Tab, height: f32, p: Palette) -> El {
    let n = tab.browser.count(tab.files.len());
    if n == 0 {
        return row()
            .key("no-files")
            .w_full()
            .h(height)
            .px(16.)
            .items_center()
            .child(label("No matching files", 12.5, 500., p.muted));
    }
    let rows = col()
        .key("file-rows")
        .role("listbox")
        .label("Changed files")
        .w_full()
        .growth(GrowthSpec::default())
        .virtual_rows(
            n,
            FILE_H,
            |s: &State, row| format!("file-{}", s.tab().browser.index(row)).into(),
            move |s: &State, row| file_row(s.tab(), s.tab().browser.index(row), p),
        )
        .virtual_rows_version((tab.revision().map(|r| &r.commit_id), &tab.browser.filter))
        .reveal_selected(true)
        .virtual_selected_row(tab.file.map(|i| format!("file-{i}")).as_deref());
    col()
        .key("files-scroll")
        .w_full()
        .h(height)
        .px(8.)
        .scroll(ScrollSpec {
            stick_bottom: false,
        })
        .child(rows)
        .scroll_bar_styled(bars(p))
}

fn file_row(tab: &Tab, i: usize, p: Palette) -> El {
    let file = &tab.files[i];
    let selected = tab.file == Some(i);
    let (status, color) = match file.status.as_str() {
        "added" => ("A", p.accent),
        "removed" => ("D", p.danger),
        "modified" => ("M", p.warning),
        "renamed" => ("R", p.muted),
        "copied" => ("C", p.muted),
        _ => ("?", p.dim),
    };
    let (dir, name) = file.path.rsplit_once('/').unwrap_or(("", &file.path));
    let path = match &file.source {
        Some(old) => format!("{old} → {}", file.path),
        None => file.path.clone(),
    };
    let mut item = row()
        .w_full()
        .h(FILE_H)
        .px(9.)
        .items_center()
        .gap(8.)
        .radius(5.)
        .role("option")
        .a11y_selected(selected)
        .label(format!("{} {path}", file.status))
        .help(path)
        .focusable(true)
        .keyboard_focus_only()
        .focus_ring(1., -1., p.accent)
        .cursor(Cursor::Pointer)
        .fill(if selected { p.selected } else { p.panel })
        .hover_fill(if selected {
            p.selected.mix(p.accent, 0.05)
        } else {
            p.hover
        })
        .press_fill(p.selected)
        .on_press(move |s: &mut State, tx: &mut Tx| {
            files::select(s, i, tx.mods().primary(), tx.mods().shift);
        });
    if tab.page == Page::Browse {
        let checked = tab.browser.selected.contains(&file.path);
        item = item
            .on_secondary_press(move |s: &mut State, _, _| {
                files::select(s, i, false, false);
                files::open(s, "file-actions");
            })
            .child(
                control(
                    &format!("file-check-{i}"),
                    &format!("Select {}", file.path),
                    p,
                )
                .role("checkbox")
                .checked(checked)
                .px(3.)
                .h(23.)
                .help("Toggle selection · Shift-click to select a range")
                .child(files::checkbox(checked, p))
                .on_press(move |s: &mut State, tx: &mut Tx| {
                    files::select(s, i, true, tx.mods().shift);
                }),
            );
    }
    item = item
        .child(icon(file_icons::file(name), 16.))
        .child(
            label(name, 12.5, 500., if selected { p.accent } else { p.text })
                .shrink()
                .truncate_middle(),
        )
        .child(label(dir, 11.5, 450., p.dim).grow(1.).truncate_head());
    if let Some(&counts) = tab.inspector.counts.get(&file.path) {
        item = item.child(stats(counts, p));
    }
    item.child(row().w(16.).center().child(mono(status, 12., color)))
}

fn splitter(height: f32, max: f32, p: Palette) -> El {
    row()
        .key("files-resize")
        .w_full()
        .h(9.)
        .center()
        .cursor(Cursor::ResizeRow)
        .role("separator")
        .label("Resize file list")
        .focusable(true)
        .focus_ring(1., -1., p.accent)
        .hover_fill(p.hover)
        .press_fill(p.selected)
        .child(el().size(32., 3.).radius(1.5).fill(p.dim.alpha(0.55)))
        .on_drag(move |s: &mut State, drag, _| {
            if drag.clicks == 2 {
                s.tab_mut().inspector.file_height = None;
                return;
            }
            if drag.phase == Phase::Down {
                drag.data = height;
                return;
            }
            let next = if drag.cancelled() {
                drag.data
            } else {
                drag.data + drag.dy
            };
            s.tab_mut().inspector.file_height = Some(next.clamp(FILE_H, max));
        })
        .on_key(move |s: &mut State, event, _| {
            let next = match event.key {
                Key::Up => height - FILE_H,
                Key::Down => height + FILE_H,
                _ => return false,
            };
            s.tab_mut().inspector.file_height = Some(next.clamp(FILE_H, max));
            true
        })
}

fn stats((added, removed): (usize, usize), p: Palette) -> El {
    let mut counts = row().gap(7.).items_center();
    if added > 0 {
        counts = counts.child(mono(&format!("+{added}"), 11.5, p.accent));
    }
    if removed > 0 {
        counts = counts.child(mono(&format!("−{removed}"), 11.5, p.danger));
    }
    counts
}

fn toolbar(inspector: &Inspector, width: f32, p: Palette) -> El {
    let mut modes = row()
        .padding(2.)
        .gap(2.)
        .radius(6.)
        .fill(p.bg)
        .border(1., p.line);
    for (mode, id, title, glyph) in [
        (DiffMode::Unified, "diff-unified", "Unified", &ic::UNIFIED),
        (DiffMode::Split, "diff-split", "Split", &ic::SPLIT),
    ] {
        let active = inspector.diff.mode() == mode;
        let ink = if active { p.accent } else { p.muted };
        let mut button = tool(id, title, p)
            .h(23.)
            .px(8.)
            .a11y_selected(active)
            .fill(if active { p.selected } else { p.bg })
            .child(icon(glyph, 14.).color(ink))
            .on_press(move |s: &mut State| s.tab_mut().inspector.diff.set_mode(mode));
        if width >= 380. {
            button = button.child(label(title, 11.5, 550., ink));
        } else {
            button = button.help(title);
        }
        modes = modes.child(button);
    }
    let wrap = inspector.diff.wrap();
    let toggle = tool("diff-wrap", "Wrap lines", p)
        .role("checkbox")
        .checked(wrap)
        .help(if wrap {
            "Turn off line wrapping"
        } else {
            "Wrap long lines"
        })
        .fill(if wrap { p.selected } else { p.panel })
        .child(icon(&ic::TEXT_WRAP, 16.).color(if wrap { p.accent } else { p.muted }))
        .on_press(move |s: &mut State| s.tab_mut().inspector.diff.set_wrap(!wrap));
    row()
        .key("diff-toolbar")
        .w_full()
        .h(42.)
        .pl(16.)
        .pr(10.)
        .gap(10.)
        .items_center()
        .child(
            label("Diff", 12.5, 600., p.text)
                .help("Click inside the diff, then use J / K for hunks and [ / ] for files"),
        )
        .child(stats(inspector.total, p))
        .child(spacer())
        .child(modes)
        .child(toggle)
}

fn diff(s: &State, k: &Kit, p: Palette) -> El {
    let tints = |ink, light: [&str; 3]| {
        if k.dark {
            [0.055, 0.105, 0.195].map(|amount| p.panel.mix(ink, amount))
        } else {
            light.map(|code| rune::color::hex(code).unwrap())
        }
    };
    let [added, added_gutter, added_word] = tints(p.accent, ["#e3f7ed", "#cef1e1", "#ace9cd"]);
    let [removed, removed_gutter, removed_word] =
        tints(p.danger, ["#fff0f1", "#ffdee2", "#ffc6cc"]);
    let look = DiffLook::from_kit(k)
        .bg(p.panel)
        .header(p.raised)
        .text(p.text)
        .muted(p.muted)
        .faint(p.dim)
        .border(p.line)
        .hover(p.text.alpha(0.045))
        .gap(p.bg)
        .empty(p.bg)
        .accent(p.accent, p.on_accent)
        .selected(p.selected, p.selected.mix(p.accent, 0.08))
        .added(added, added_gutter, added_word)
        .removed(removed, removed_gutter, removed_word)
        .added_number(p.accent)
        .removed_number(p.danger)
        .added_count(p.accent)
        .added_bar(p.accent)
        .removed_count(p.danger)
        .removed_bar(p.danger);
    // DiffState's built-in highlighter lexes the old/new sides by path, lazily.
    let syntax = SyntaxTheme::from_kit(k)
        .with(Syntax::Variable, p.text)
        .with(Syntax::Parameter, p.text)
        .with(Syntax::Comment, p.dim)
        .with(Syntax::Punctuation, p.muted)
        .with(Syntax::Number, p.warning)
        .with(Syntax::Type, p.accent);
    DiffView::new(
        |s: &State| &s.tab().inspector.diff,
        |s: &mut State| &mut s.tab_mut().inspector.diff,
    )
    .key("diff")
    .header_height(HEADER_H)
    .look(look)
    .syntax_theme(syntax)
    .code_font(TextStyle::new(13., 400.).mono().lh(LINE_H))
    .scroll_bar_styled(bars(p))
    .build(s, k)
    .focusable(true)
    .focus_ring(1., -1., p.accent)
    .on_key(key)
}
