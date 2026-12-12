use crate::model::{Bookmark, Draft, Revision};
use crate::style::{Palette, button, label, mono, spacer};
use crate::{Page, State, Tab};
use rune::{
    Color, Cursor, Cx, DragPayload, El, GrowthSpec, Icon, ScrollSpec, Span, Tx, col, el, icon,
    memo, row,
};
use rune_kit::{ScrollBar, ScrollBarStyle, glyphs};
use std::{cell::RefCell, collections::HashMap};

const VIEWPORT: &str = "revision-scroll";
const HEIGHT: f32 = 54.0;

static BOOKMARK: Icon = Icon {
    name: "revision-bookmark",
    view: 16.0,
    body: r#"<path d="M3.5 14V3.5Q3.5 2 5 2H11Q12.5 2 12.5 3.5V14L8 11Z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>"#,
};

#[derive(Clone, Copy, PartialEq)]
struct Source {
    epoch: u64,
    row: usize,
    bookmark: usize,
}

#[derive(Default)]
pub struct Drag {
    source: Option<Source>,
    target: Option<usize>,
    labels: RefCell<Labels>,
}

pub fn dragging(t: &Tab) -> bool {
    t.drag.source.is_some()
}

pub fn cancel_drag(t: &mut Tab) -> bool {
    t.drag.target = None;
    t.drag.source.take().is_some()
}

fn can_drag(s: &State) -> bool {
    s.popup.is_none() && !s.expanded && s.tab().page == Page::Browse && s.tab().can_act()
}

fn drop_target(item: El, i: usize) -> El {
    item.accepts_payload(move |s: &State, payload| {
        let t = s.tab();
        can_drag(s)
            && t.drag.source.is_some_and(|source| {
                source.epoch == t.epoch
                    && source.row != i
                    && payload.downcast_ref() == Some(&source)
            })
    })
    .on_payload_hover(move |s: &mut State, hover, tx| {
        if !hover.entered() && !hover.left() {
            tx.live_only();
        } else if let Some(t) = s.tabs.get_mut(s.active) {
            t.drag.target = hover.entered().then_some(i);
            tx.instant();
        }
    })
    // Rune hit-tests again at release, even if the last hover was on a different row.
    .on_payload_drop_as(move |s: &mut State, source: &Source, _, _| {
        let t = s.tab_mut();
        t.start_review(Draft {
            kind: "bookmark-move".into(),
            id: t.snapshot.revisions[i].commit_id.clone(),
            name: t.snapshot.bookmarks[source.bookmark].name.clone(),
            ..Default::default()
        });
    })
}

fn key(index: usize) -> String {
    format!("revision-{index}")
}

pub fn reveal(tx: &mut Tx, index: usize) {
    tx.scroll_into_view_in(VIEWPORT, key(index));
}

pub fn view(s: &State, cx: &mut Cx<State>, dark: bool) -> El {
    let tab = s.tab();
    let p = Palette::new(dark);
    let count = tab.snapshot.revisions.len();
    let more = tab.snapshot.has_more && tab.page == Page::Browse;
    let viewport = col()
        .key(VIEWPORT)
        .w_full()
        .grow(1.)
        .min_h(0.)
        .min_w(0.)
        .fill(p.bg);

    if count == 0 && !more {
        let message = if tab.loading {
            "Loading revisions…"
        } else {
            "No revisions in this view"
        };
        return viewport.center().child(label(message, 13., 500., p.muted));
    }

    let compact = cx
        .layout_with(VIEWPORT, |rect| rect[2] < 400.)
        .unwrap_or(false);
    let rows = col()
        .key("revision-rows")
        .role("listbox")
        .label("Revisions")
        .w_full()
        .growth(GrowthSpec::default())
        .virtual_rows(
            count + usize::from(more),
            HEIGHT,
            move |_: &State, i| {
                if i == count {
                    "history-tail".into()
                } else {
                    key(i).into()
                }
            },
            move |s: &State, i| {
                if i < count {
                    return revision(s, i, dark, compact, p);
                }
                let content = if s.tab().loading {
                    label("Loading more revisions…", 12.5, 500., p.muted)
                } else {
                    button("load-more", "Load more revisions", p, State::load_more)
                };
                row().w_full().h(HEIGHT).center().child(content)
            },
        )
        .virtual_rows_version(tab.epoch)
        .virtual_row_set_pos(move |i| Some((i + 1, (!more).then_some(count))))
        .virtual_overscan(0.75, 0.25);

    let scroll = viewport
        .scroll(ScrollSpec {
            stick_bottom: false,
        })
        .child(rows);
    scroll.scroll_bar_styled(ScrollBarStyle::native(p.dim.alpha(0.55), p.muted).inside())
}

fn revision(s: &State, i: usize, dark: bool, compact: bool, p: Palette) -> El {
    let tab = s.tab();
    let rev = &tab.snapshot.revisions[i];
    let selected = tab.selected == i;
    let matched = tab.matches.contains(&rev.commit_id);
    let browse = tab.page == Page::Browse;
    let source = tab
        .drag
        .source
        .filter(|source| source.epoch == tab.epoch && can_drag(s));
    let drop = source.is_some() && tab.drag.target == Some(i);
    let moving = source
        .filter(|source| {
            tab.snapshot.bookmarks[source.bookmark]
                .targets
                .contains(&rev.commit_id)
        })
        .map(|source| source.bookmark);
    let destination = tab.draft.as_ref().filter(|draft| {
        matches!(
            draft.kind.as_str(),
            "rebase" | "squash" | "external-squash" | "restore-files"
        )
    });
    let marker = match destination {
        _ if drop => Some(if compact {
            "Preview"
        } else {
            "Release to preview"
        }),
        Some(draft) if draft.id == rev.commit_id => Some("Source"),
        Some(d)
            if tab.page == Page::Target
                && d.kind == "rebase"
                && d.descendants
                && tab.scope.contains(&rev.change_id) =>
        {
            Some("Moving")
        }
        Some(_) if selected => Some("Target"),
        _ => None,
    };
    // The snapshot owns the lane geometry and bookmarks. Selection and search
    // can change independently, without rebuilding every visible lane.
    let version = (
        &tab.snapshot.root,
        tab.epoch,
        &rev.commit_id,
        dark,
        &s.prefs.theme,
        compact,
        selected,
        matched,
        marker,
        browse,
        moving,
    );
    memo(key(i), version, || {
        let bg = if drop {
            p.selected.mix(p.accent, 0.18)
        } else if selected {
            p.selected
        } else if matched {
            p.bg.mix(p.warning, 0.09)
        } else {
            p.bg
        };
        let mut item = row()
            .role("option")
            .a11y_selected(selected)
            .w_full()
            .h(HEIGHT)
            .pl(9.)
            .pr(15.)
            .gap(6.)
            .center_y()
            .fill(bg)
            .hover_fill(if drop {
                bg
            } else if selected {
                bg.mix(p.accent, 0.06)
            } else {
                p.hover
            })
            .press_fill(p.selected.mix(p.accent, 0.1))
            .cursor(Cursor::Pointer)
            .on_press(move |s: &mut State| s.select(i))
            .on_secondary_press(move |s: &mut State, _, _| {
                s.select(i);
                s.actions();
            });
        if browse {
            item = drop_target(item, i);
        }
        if selected || drop {
            item = item.border_sides([0., 0., 0., 3.], p.accent);
        }
        let details = col()
            .grow(1.)
            .min_w(0.)
            .gap(2.)
            .child(heading(rev, selected, matched, marker, compact, p))
            .child(metadata(tab, i, moving, compact, p));
        item.child(tab.lanes.cell(i, HEIGHT, dark, selected))
            .child(details)
    })
}

fn badge(key: &str, ink: Color) -> El {
    row()
        .key(key)
        .h(18.)
        .px(5.)
        .gap(3.)
        .center_y()
        .radius(4.)
        .fill(ink.alpha(0.12))
}

// Index the typed drag sources once per snapshot. Decorated labels aren't
// identifiers, and searching all refs on every hover would defeat virtual rows.
#[derive(Default)]
struct Labels {
    epoch: Option<u64>,
    by_commit: HashMap<String, Vec<(usize, String)>>,
}

#[derive(Default)]
struct Tracking<'a> {
    local: Option<&'a Bookmark>,
    ahead: u64,
    behind: u64,
}

impl Labels {
    fn rebuild(&mut self, all: &[Bookmark], epoch: u64) {
        let mut groups = HashMap::<&str, Tracking>::new();
        for b in all {
            let group = groups.entry(&b.name).or_default();
            if b.remote.is_empty() {
                group.local = Some(b);
            } else if b.tracked && b.remote != "git" && !b.targets.is_empty() {
                group.ahead = group.ahead.max(b.ahead.unwrap_or(0));
                group.behind = group.behind.max(b.behind.unwrap_or(0));
            }
        }
        self.by_commit.clear();
        for (j, b) in all.iter().enumerate() {
            if let Some(text) = bookmark_text(b, &groups[b.name.as_str()]) {
                for id in &b.targets {
                    self.by_commit
                        .entry(id.clone())
                        .or_default()
                        .push((j, text.clone()));
                }
            }
        }
        self.epoch = Some(epoch);
    }
}

fn bookmark_text(b: &Bookmark, group: &Tracking) -> Option<String> {
    let conflict = if b.conflict { "!" } else { "" };
    if !b.remote.is_empty() {
        // An untracked remote still gets its own read-only badge, even when in sync.
        if let Some(local) = group.local {
            let mirror = b.remote == "git";
            if (mirror || b.tracked) && !local.conflict && !b.conflict && local.targets == b.targets
                || mirror && local.conflict && b.targets.iter().all(|id| local.targets.contains(id))
            {
                return None;
            }
        }
        return Some(format!("{}@{}{}", b.name, b.remote, conflict));
    }
    let star = if b.local_only { "*" } else { "" };
    let mut text = format!("{}{star}{conflict}", b.name);
    if !b.conflict {
        if group.ahead > 0 {
            text.push_str(&format!(" ↑{}", group.ahead));
        }
        if group.behind > 0 {
            text.push_str(&format!(" ↓{}", group.behind));
        }
    }
    Some(text)
}

fn bookmarks(tab: &Tab, i: usize, moving: Option<usize>, p: Palette) -> Option<El> {
    let all = &tab.snapshot.bookmarks;
    let id = &tab.snapshot.revisions[i].commit_id;
    let mut labels = tab.drag.labels.borrow_mut();
    if labels.epoch != Some(tab.epoch) {
        labels.rebuild(all, tab.epoch);
    }
    let entries = labels.by_commit.get(id)?;
    let mut strip = row().key("bookmarks").h(18.).shrink().scroll_x().gap(4.);
    for (position, &(j, ref text)) in entries.iter().enumerate() {
        let ink = if moving == Some(j) {
            p.accent
        } else {
            p.muted.mix(p.accent, 0.45)
        };
        let mut chip = badge(&format!("bookmark-{i}-{position}"), ink)
            .max_w(172.)
            .shrink_by(0.)
            .child(icon(&BOOKMARK, 12.).color(ink))
            .child(label(text, 11., 550., ink).truncate_middle());
        if all[j].remote.is_empty() && tab.page == Page::Browse {
            let text = text.clone();
            let source = Source {
                epoch: tab.epoch,
                row: i,
                bookmark: j,
            };
            chip = chip
                .help(format!(
                    "{text}\nDrag onto a revision to preview a move · Esc to cancel"
                ))
                .cursor(Cursor::Grab)
                .hover_fill(p.accent.alpha(0.22))
                .on_press(move |s: &mut State| s.select(i))
                .on_drag_payload(move |s: &State| {
                    (can_drag(s) && s.tab().epoch == source.epoch).then(|| DragPayload::new(source))
                })
                .drag_preview(move |_: &State| {
                    badge("moving-bookmark", p.accent)
                        .w_full()
                        .fill(p.accent)
                        .child(icon(&BOOKMARK, 12.).color(p.on_accent))
                        .child(label(&text, 11., 550., p.on_accent).truncate_middle())
                })
                .on_payload_drag_start(move |s: &mut State, _, tx| {
                    s.tab_mut().drag.source = Some(source);
                    tx.instant();
                })
                .on_payload_drag_end(|s: &mut State, _, tx| {
                    // The source may have scrolled away or its tab lost focus.
                    for t in &mut s.tabs {
                        cancel_drag(t);
                    }
                    tx.instant();
                });
        } else {
            chip = chip.help(text);
        }
        strip = strip.child(chip);
    }
    Some(strip)
}

fn heading(
    rev: &Revision,
    selected: bool,
    matched: bool,
    marker: Option<&str>,
    compact: bool,
    p: Palette,
) -> El {
    let title = rev.title();
    let ink = if matched {
        p.warning
    } else if rev.description.trim().is_empty() {
        p.muted
    } else {
        p.text
    };
    let weight = if selected || rev.working_copy {
        600.
    } else {
        500.
    };
    let mut line = row().w_full().h(19.).center_y().gap(5.).child(
        label(title, 13.5, weight, ink)
            .grow(1.)
            .truncate()
            .help_when_truncated(title),
    );
    if rev.working_copy {
        let mut working = badge("working", p.accent).child(mono("@", 12., p.accent));
        if !compact && marker.is_none() && !rev.conflict {
            working = working.child(label("Working copy", 10.5, 600., p.accent));
        }
        line = line.child(working.help("Working copy"));
    }
    if rev.conflict {
        let mut conflict = badge("conflict", p.danger).child(
            icon(&glyphs::WARNING, 13.)
                .color(p.danger)
                .icon_stroke_scale(1.5),
        );
        if !compact && (marker.is_none() || !rev.working_copy) {
            conflict = conflict.child(label("Conflict", 10.5, 600., p.danger));
        }
        line = line.child(conflict.help("Conflict"));
    }
    if let Some(name) = marker {
        let color = if matches!(name, "Source" | "Moving") {
            p.warning
        } else {
            p.accent
        };
        line = line.child(badge(name, color).child(label(name, 10.5, 600., color)));
    }
    line
}

fn metadata(tab: &Tab, i: usize, moving: Option<usize>, compact: bool, p: Palette) -> El {
    let rev = &tab.snapshot.revisions[i];
    let prefix = Span::new(0, rev.change_prefix.len()).bold().color(p.accent);
    let id = mono(rev.short(), 11.5, p.muted)
        .spans([prefix])
        .truncate()
        .min_w(56.)
        .help_when_truncated(&rev.change_id);
    let mut line = row().w_full().h(18.).center_y().gap(7.).child(id);
    if !rev.author.is_empty() {
        line = line
            .child(el().key("dot").size(2.5, 2.5).radius(1.25).fill(p.dim))
            .child(
                label(&rev.author, 11.5, 450., p.muted)
                    .key("author")
                    .truncate()
                    .min_w(28.)
                    .help_when_truncated(&rev.author),
            );
    }
    if let Some(strip) = bookmarks(tab, i, moving, p) {
        line = line.child(strip);
    }
    if !compact && let Some(timestamp) = &rev.author_timestamp {
        line = line.child(spacer().key("date-spacer")).child(
            label(&timestamp.short, 11.5, 450., p.dim)
                .key("author-date")
                .shrink_by(0.)
                .help(&timestamp.full),
        );
    }
    line
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::{Repo, desktop, settle};
    use rune::{Env, Key, Runtime};

    #[test]
    fn remote_badges_and_rebase_targets_are_read_only() {
        let mut t = Tab::default();
        t.snapshot = serde_json::from_value(serde_json::json!({
            "root": "test", "operationId": "op", "hasMore": false, "revset": "all()",
            "revisions": [],
            "bookmarks": [
                {"name":"topic","remote":"","targets":["a"],"conflict":false},
                {"name":"topic","remote":"origin","targets":["a"],"conflict":false,"tracked":true},
                {"name":"topic","remote":"fork","targets":["a"],"conflict":false}
            ]
        }))
        .unwrap();
        for (commit, change) in [("a", "x"), ("b", "y")] {
            t.snapshot.revisions.push(Revision {
                commit_id: commit.into(),
                change_id: change.into(),
                ..Default::default()
            });
        }
        let mut rt = Runtime::new(
            State {
                tabs: vec![t],
                ..Default::default()
            },
            |s, cx| view(s, cx, false),
            (560., 300.),
            Env::new(false, 1.),
        );
        rt.frame(0.);
        // The tracked remote folds into the local; the fork stays visible.
        assert!(rt.find("bookmark-0-2").is_none());
        let (x, y) = rt.find("bookmark-0-1").unwrap();
        let (tx, ty) = rt.find("revision-1").unwrap();
        rt.pointer_down(x, y);
        rt.pointer_move(tx, ty);
        assert!(!rt.is_app_dragging());
        rt.pointer_up(tx, ty);
        rt.update(|s, _| {
            let t = s.tab_mut();
            t.page = Page::Target;
            t.scope.insert("x".into());
            t.draft = Some(Draft {
                kind: "rebase".into(),
                id: "b".into(),
                descendants: true,
                ..Default::default()
            });
        });
        rt.frame(1. / 60.);
        assert!(rt.find("revision-0/Moving").is_some());
        let (x, y) = rt.find("bookmark-0-0").unwrap();
        rt.pointer_down(x, y);
        rt.pointer_move(tx, ty);
        assert!(!rt.is_app_dragging());
        rt.pointer_up(tx, ty);
        rt.update(|s, _| s.toggle_scope());
        rt.frame(1. / 60.);
        assert!(rt.find("revision-0/Moving").is_none());
    }

    #[test]
    fn bookmark_drag_previews_only_the_released_label_and_revision() {
        if !crate::tests::have_jj() {
            return;
        }
        let repo = Repo::new();
        repo.jj(&["bookmark", "create", "aaa", "feature", "-r", "@-"]);
        let mut rt = desktop();
        repo.open(&mut rt);
        let source = repo.commit("@-");
        let tip = repo.commit("@");
        let (x, y) = rt.find("bookmark-1-1").unwrap();
        let (tx, ty) = rt.find("revision-0").unwrap();
        let (bx, by) = rt.find("revision-2").unwrap();
        for (dx, dy, escape) in [(x, y, false), (tx, ty, true), (1100., ty, false)] {
            rt.pointer_down(x, y);
            rt.pointer_move(tx, ty);
            settle(&mut rt);
            assert_eq!(rt.state.tab().drag.target, Some(0));
            assert!(rt.find("revision-0/Release to preview").is_some());
            rt.pointer_move(bx, by);
            settle(&mut rt);
            assert!(rt.find("revision-0/Release to preview").is_none());
            assert!(rt.find("revision-2/Release to preview").is_some());
            if escape {
                rt.key(Key::Escape.into());
                settle(&mut rt);
                assert!(!dragging(rt.state.tab()));
            }
            rt.pointer_up(dx, dy);
            settle(&mut rt);
            assert!(rt.state.tab().page == Page::Browse);
            assert!(!dragging(rt.state.tab()));
            assert!(rt.find("Release to preview").is_none());
        }

        rt.pointer_down(x, y);
        rt.pointer_move(bx, by);
        settle(&mut rt);
        assert_eq!(rt.state.tab().drag.target, Some(2));
        rt.pointer_up(tx, ty);
        settle(&mut rt);
        assert!(rt.state.tab().page == Page::Review);
        assert_eq!(repo.commit("feature"), source);
        rt.click("review-apply");
        settle(&mut rt);
        assert_eq!(repo.commit("feature"), tip);
        assert_eq!(repo.commit("aaa"), source);
    }
}
