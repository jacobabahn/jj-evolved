//! Read-only review of an operation prepared by the repository service.
use crate::{
    State, Tab,
    lanes::Lanes,
    model::{AbsorbPreview, Draft, Review, Revision},
    style::{Palette, button, label, mono, primary, rule, spacer},
};
use rune::{
    Color, Cx, El, GrowthSpec, Icon, Keybind, LineFill, ScrollSpec, Span, TextStyle, col, el, icon,
    memo, oklch, row, text,
};
use rune_kit::{ScrollBar, ScrollBarStyle, glyphs};
use rune_theme_opencode::{file_icons, icons as ic};

const ROW_HEIGHT: f32 = 54.;
const PANE_HEADER: f32 = 38.;
const HEADING: f32 = 72.;
const ACTIONS: f32 = 58.;
const MIN_COMPARISON: f32 = HEADING + ACTIONS + PANE_HEADER + ROW_HEIGHT + 4.;
static BOOKMARK: Icon = Icon {
    name: "review-bookmark",
    view: 16.,
    body: r#"<path d="M4 2.5h8v11L8 11l-4 2.5z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>"#,
};

pub fn view(s: &State, cx: &mut Cx<State>, dark: bool) -> El {
    let t = s.tab();
    let draft = t.draft.as_ref().expect("review requires a draft");
    let p = Palette::new(dark);
    let (width, height) = cx.window_size();
    let height = height - cx.layout_size("tab-bar").map_or(48., |size| size[1]) - 1.;
    let trees = ready(t).filter(|_| matches!(draft.kind.as_str(), "rebase" | "squash"));
    let footer = actions(t, draft, trees, p);
    let page = col()
        .key("review")
        .instant_changes()
        .w_full()
        .h_full()
        .shrink()
        .min_h(0.)
        .fill(p.bg);

    if t.preparing || t.applying {
        let message = if t.stopping {
            "Stopping network operation…"
        } else if t.applying {
            match draft.kind.as_str() {
                "git-push" => "Pushing bookmark…",
                "git-publish" => "Publishing revision…",
                "git-fetch" => "Fetching from remote…",
                "git-fetch-all" => "Fetching from all remotes…",
                "bookmark-delete" if draft.push => "Deleting bookmark and pushing deletion…",
                _ => "Applying changes…",
            }
        } else {
            "Preparing preview…"
        };
        let mut progress = col()
            .key("review-progress")
            .grow(1.)
            .min_h(0.)
            .px(24.)
            .center()
            .gap(10.)
            .child(icon(&glyphs::CLOCK, 24.).color(p.accent))
            .child(label(message, 15., 600., p.text));
        if draft.network() && !t.notice.is_empty() && !t.stopping {
            progress = progress.child(label(&t.notice, 13., 450., p.muted).truncate());
        }
        return page
            .child(progress)
            .child(rule(p).key("review-progress-rule"))
            .child(footer);
    }

    let Some(r) = trees else {
        return page
            .center()
            .child(dialog(t, draft, footer, width, height, p));
    };
    let graph = Comparison {
        review: r,
        source: original(r, &draft.id).or_else(|| t.revision().filter(|v| v.commit_id == draft.id)),
        destination: original(r, &draft.destination),
        boundary: original(r, &draft.insert_before).filter(|_| draft.target == "between"),
        dark,
        p,
    };
    // Keep the actions near short trees. Longer histories use the entire workspace.
    let rows = r.before.len().max(r.after.len()).max(1);
    let graph_height = PANE_HEADER + 1. + rows as f32 * ROW_HEIGHT;
    let natural_height = HEADING + graph_height + ACTIONS + 2.;
    let compact = r.caution.is_none()
        && natural_height + 96. <= height
        && height >= MIN_COMPARISON + 144. + 48.;
    let mut sheet = col()
        .key("review-comparison")
        .w_full()
        .min_h(0.)
        .fill(p.panel);
    let mut extra_height = 0.;
    let body = row()
        .key("review-trees")
        .w_full()
        .min_w(0.)
        .min_h(0.)
        .grow(1.)
        .child(graph.pane("Before", &r.before, false))
        .child(el().key("tree-divider").w(1.).fill(p.line))
        .child(graph.pane("After", &r.after, true));
    sheet = sheet.child(graph.header(draft, t.review_details));
    if let Some(message) = r.caution.as_deref() {
        sheet = sheet.child(caution(message, height, p));
    }
    sheet = sheet.child(rule(p).key("review-heading-rule")).child(body);
    if t.review_details {
        extra_height = (height * 0.32)
            .clamp(80., 280.)
            .min((height - MIN_COMPARISON).max(40.));
        let id = format!("review-summary-{}", r.token);
        sheet = sheet.child(rule(p).key("review-summary-rule")).child(
            scroller(&id, "Operation details", true, p)
                .h(extra_height)
                .fill(p.bg)
                .child(
                    col()
                        .w_full()
                        .px(20.)
                        .py(14.)
                        .child(document(t, summary, true, p)),
                )
                .scroll_bar_styled(bars(p)),
        );
    } else if draft.kind == "squash" && compact {
        extra_height = 144.;
        sheet = sheet
            .child(rule(p).key("squash-outcome-rule"))
            .child(graph.squash_outcome(draft, t, extra_height));
    }
    sheet = sheet.child(rule(p).key("review-action-rule")).child(footer);
    if compact {
        page.center().padding(24.).child(
            sheet
                .h(natural_height
                    + if extra_height > 0. {
                        extra_height + 1.
                    } else {
                        0.
                    })
                .shrink()
                .max_w(1120.)
                .radius(12.)
                .clip_rounded(12.)
                .border(1., p.line),
        )
    } else {
        page.child(sheet.grow(1.))
    }
}

fn ready(t: &Tab) -> Option<&Review> {
    t.review
        .as_ref()
        .filter(|_| !t.preparing && !t.applying && !t.stopping && t.error.is_none())
}

// Rune handles arrows, Space, Page Up/Down and Home/End directly on a focused
// scroll view, including remounting virtual rows without rebuilding the page.
fn scroller(id: &str, title: &str, focus: bool, p: Palette) -> El {
    let view = col()
        .key(id)
        .role("region")
        .label(title)
        .focusable(true)
        .focus_ring(1., -1., p.accent)
        .min_h(0.)
        .w_full()
        .scroll(ScrollSpec {
            stick_bottom: false,
        });
    if focus {
        let id = id.to_owned();
        view.on_mount(move |_: &mut State, tx| tx.focus(id.clone(), false))
    } else {
        view
    }
}

fn bars(p: Palette) -> ScrollBarStyle {
    ScrollBarStyle::native(p.dim.alpha(0.55), p.muted).inside()
}

fn caution(message: &str, height: f32, p: Palette) -> El {
    scroller("review-caution", "Warning", false, p)
        .max_h(height * 0.22)
        .fill(p.danger.alpha(0.1))
        .child(
            col().w_full().px(22.).py(12.).child(
                label(message, 14., 600., p.danger)
                    .w_full()
                    .wrap_anywhere()
                    .selectable(true),
            ),
        )
        .scroll_bar_styled(bars(p))
}

fn summary(t: &Tab) -> &str {
    let Some(review) = ready(t) else {
        return t
            .error
            .as_deref()
            .unwrap_or("Prepare a new preview to continue.");
    };
    // The plain-text report can include the warning already pinned above it.
    let body = review.summary.as_str();
    review
        .caution
        .as_deref()
        .and_then(|warning| {
            body.strip_prefix("Warning: ")?
                .strip_prefix(warning)?
                .strip_prefix("\n\n")
        })
        .unwrap_or(body)
}

fn block(value: &str, code: bool, p: Palette) -> El {
    let font = if code {
        TextStyle::new(13., 450.).mono()
    } else {
        TextStyle::new(14., 450.)
    };
    let mut spans = Vec::new();
    let mut fills = Vec::new();
    let mut start = 0;
    for line in value.split('\n') {
        let end = start + line.len();
        let span = Span::new(start, end);
        if line.starts_with("Warning:")
            || line.starts_with("Overwrites ")
            || line.starts_with("  Delete ")
        {
            spans.push(span.bold().color(p.warning));
        } else if line.starts_with("First change:")
            || line.starts_with("Second change:")
            || line.starts_with("diff --git ")
        {
            spans.push(span.bold());
            fills.push(LineFill::new(start, end).outset_x(12.).bg(p.raised));
        } else if code && line.starts_with("@@") {
            spans.push(span.color(p.warning));
        } else if code && line.starts_with(['+', '-']) {
            let ink = if line.starts_with('+') {
                p.accent
            } else {
                p.danger
            };
            spans.push(span.color(ink));
            fills.push(
                LineFill::new(start, end)
                    .radius(0.)
                    .outset_x(12.)
                    .bg(ink.alpha(0.08)),
            );
        } else if code && line.starts_with("index ") {
            spans.push(span.color(p.dim));
        }
        start = end + 1;
    }
    text(value)
        .font(font.lh(20.))
        .color(p.text)
        .spans(spans)
        .line_fills(fills)
        .w_full()
        .min_h(20.)
        .wrap_anywhere()
        .by_line()
        .selectable(true)
}

// Keep the short, selectable paragraphs intact. For long previews, index the
// immutable prepared text once, then shape just the visible blocks. Bound both
// lines and bytes: a minified file (or squash path list) can be a single line.
fn document(t: &Tab, source: impl Fn(&Tab) -> &str + 'static, code: bool, p: Palette) -> El {
    const BYTES: usize = 1024;
    const LINES: usize = 8;
    let value = source(t);
    if value.len() <= BYTES && value.lines().take(LINES + 1).count() <= LINES {
        return block(value, code, p);
    }
    let token = ready(t).map(|r| r.token);
    let inks = [p.text, p.accent, p.warning, p.danger, p.raised, p.dim]
        .map(|c| [c.r, c.g, c.b].map(f32::to_bits));
    let version = (&t.path, token, &t.error, code, inks);
    memo("review-document", version, || {
        let mut ranges = Vec::new();
        let mut heights = Vec::new();
        let mut start = 0;
        while start < value.len() {
            let limit = value.floor_char_boundary((start + BYTES).min(value.len()));
            let slice = &value[start..limit];
            let end = slice
                .match_indices('\n')
                .nth(LINES - 1)
                .map(|(i, _)| i)
                .or_else(|| (limit < value.len()).then(|| slice.rfind('\n')).flatten())
                .map_or(limit, |i| start + i + 1);
            let chunk = &value[start..end];
            heights.push(chunk.lines().count() as f32 * 20.);
            ranges.push(start..end - usize::from(chunk.ends_with('\n')));
            start = end;
        }
        col()
            .w_full()
            .selection_group(true)
            .growth(GrowthSpec::default())
            .virtual_rows(
                ranges.len(),
                20.,
                |_: &State, i| format!("block-{i}").into(),
                move |s: &State, i| {
                    let value = source(s.tab()).get(ranges[i].clone()).unwrap_or_default();
                    block(value, code, p)
                },
            )
            .virtual_rows_version(token)
            .virtual_overscan(0.8, 0.3)
            .virtual_row_estimates(move |_: &State, i| heights[i])
            .virtual_row_estimates_version(token)
    })
}

fn action_title(d: &Draft) -> &'static str {
    match d.kind.as_str() {
        "undo" => "Undo operation",
        "abandon" => "Abandon revision",
        "squash" => "Apply squash",
        "rebase" => "Apply rebase",
        "git-push" => "Push bookmark",
        "git-publish" => "Publish revision",
        "git-fetch" if d.sync => "Fetch and preview rebase",
        "git-fetch" => "Fetch from remote",
        "git-fetch-all" => "Fetch from all remotes",
        "bookmark-create" => "Create bookmark",
        "bookmark-rename" => "Rename bookmark",
        "bookmark-move" => "Move bookmark",
        "bookmark-delete" if d.push => "Delete locally and remotely",
        "bookmark-delete" => "Delete bookmark",
        "bookmark-track" => "Track bookmark",
        "bookmark-untrack" => "Untrack bookmark",
        "restore" => "Restore operation",
        "restore-files" => "Restore files",
        "split" => "Split revision",
        "absorb" => "Absorb changes",
        _ => "Apply changes",
    }
}

fn destructive(d: &Draft, r: &Review) -> bool {
    r.new_conflicts > 0
        || r.caution.is_some()
        || matches!(
            d.kind.as_str(),
            "undo" | "abandon" | "bookmark-delete" | "restore" | "restore-files"
        )
}

fn details_button(expanded: bool, collapse: &str, p: Palette) -> El {
    let (title, arrow) = if expanded {
        (collapse, &glyphs::CHEVRON_UP)
    } else {
        ("Show details", &glyphs::CHEVRON_DOWN)
    };
    button("review-details", title, p, |s| {
        let t = s.tab_mut();
        t.review_details = !t.review_details;
    })
    .expanded(expanded)
    .child(icon(arrow, 16.).color(p.muted))
}

fn absorb_summary(t: &Tab, draft: &Draft, preview: &AbsorbPreview, p: Palette) -> El {
    let revision = |id: &str, title: &str| {
        row()
            .items_center()
            .gap(12.)
            .w_full()
            .h(27.)
            .child(mono(id, 13., p.accent).selectable(true))
            .child(
                label(title, 14., 540., p.text)
                    .grow(1.)
                    .min_w(0.)
                    .truncate()
                    .help_when_truncated(title)
                    .selectable(true),
            )
    };
    let mut source = col()
        .gap(5.)
        .w_full()
        .child(label("Source", 12.5, 560., p.muted));
    let original = t
        .snapshot
        .revisions
        .iter()
        .find(|v| v.commit_id == draft.id);
    if let Some(rev) = original {
        source = source.child(revision(rev.short(), rev.title()).help(&rev.description));
    } else {
        source = source.child(
            mono(&draft.id, 13., p.accent)
                .truncate_middle()
                .selectable(true),
        );
    }
    if preview.recipients.is_empty() && preview.remaining.as_ref().is_some_and(Vec::is_empty) {
        return source
            .key("absorb-summary")
            .child(label("Nothing to absorb", 14., 600., p.text))
            .child(label(
                "This revision has no file changes.",
                13.,
                450.,
                p.muted,
            ));
    }
    let scope = match draft.files.as_slice() {
        [] => "All changed files".to_owned(),
        [path] if preview.partial.contains(path) => {
            format!("Only some edits in {path} will move.")
        }
        [path] => format!("Selected file: {path}"),
        files => format!("{} selected files: {}", files.len(), files.join(", ")),
    };
    source = source.child(
        label(&scope, 13., 460., p.muted)
            .truncate_middle()
            .help_when_truncated(&scope),
    );
    if draft.files.len() > 1 && !preview.recipients.is_empty() {
        let full = draft.files.len() - preview.selected_remaining;
        let partial = preview.partial.len();
        let kept = preview.selected_remaining - partial;
        let outcome =
            format!("{full} fully absorbed  ·  {partial} partly absorbed  ·  {kept} unchanged");
        source = source.child(label(&outcome, 13., 460., p.muted));
    }
    let mut targets = col().w_full().gap(5.);
    if preview.recipients.is_empty() {
        let reason = match draft.files.as_slice() {
            [path]
                if preview
                    .remaining
                    .iter()
                    .flatten()
                    .any(|f| &f.path == path && f.source.is_some()) =>
            {
                "The rename stays in the source. JJ can’t absorb it by its new path."
            }
            _ => "JJ couldn’t assign these edits to a mutable ancestor.",
        };
        targets = targets
            .child(label("Nothing to absorb", 14., 600., p.text))
            .child(label(reason, 13., 450., p.muted).wrap_anywhere());
    } else {
        targets = targets.child(label("Move eligible edits to", 12.5, 560., p.muted));
        for dest in preview.recipients.iter().take(6) {
            targets = targets.child(revision(&dest.change_id, &dest.title));
        }
        if preview.recipients.len() > 6 {
            targets = targets.child(label(
                &format!("{} more ancestors in details", preview.recipients.len() - 6),
                13.,
                450.,
                p.muted,
            ));
        }
        if preview.rebased > 0 {
            let noun = if preview.rebased == 1 {
                "revision"
            } else {
                "revisions"
            };
            targets = targets.child(label(
                &format!("JJ will rebase {} descendant {noun}.", preview.rebased),
                13.,
                450.,
                p.muted,
            ));
        }
    }
    let heading = if preview.remaining.as_ref().is_some_and(|f| !f.is_empty()) {
        "Remaining in source"
    } else {
        "Source after absorb"
    };
    let mut remaining = col()
        .w_full()
        .gap(4.)
        .child(label(heading, 12.5, 560., p.muted));
    match preview.remaining.as_deref() {
        None => {
            let outcome = if original.is_some_and(|v| v.working_copy) {
                "JJ will abandon the source after moving all its edits. Your working copy will be a new empty revision."
            } else {
                "JJ will abandon the source after all its edits move."
            };
            remaining = remaining.child(label(outcome, 14., 500., p.warning).wrap_anywhere())
        }
        Some([]) => {
            remaining = remaining.child(label(
                "The revision will be empty and keep its description.",
                14.,
                450.,
                p.text,
            ))
        }
        Some(files) => {
            for file in files.iter().take(8) {
                let path = file
                    .source
                    .as_ref()
                    .map_or_else(|| file.path.clone(), |old| format!("{old} → {}", file.path));
                let (status, ink) = match file.status.as_str() {
                    _ if preview.partial.contains(&file.path) => ("Some edits stay", p.warning),
                    "added" => ("Added", p.accent),
                    "modified" => ("Modified", p.warning),
                    "removed" => ("Deleted", p.danger),
                    "renamed" => ("Renamed", p.muted),
                    "copied" => ("Copied", p.muted),
                    _ => (file.status.as_str(), p.muted),
                };
                remaining = remaining.child(
                    row()
                        .w_full()
                        .items_center()
                        .gap(9.)
                        .h(25.)
                        .child(icon(file_icons::file(crate::name(&file.path)), 16.))
                        .child(
                            mono(&path, 12.5, p.text)
                                .grow(1.)
                                .min_w(0.)
                                .truncate_middle()
                                .help_when_truncated(path)
                                .selectable(true),
                        )
                        .child(label(status, 12., 520., ink)),
                );
            }
            if files.len() > 8 {
                remaining = remaining.child(label(
                    &format!("{} more files in details", files.len() - 8),
                    13.,
                    450.,
                    p.muted,
                ));
            }
        }
    }
    col()
        .key("absorb-summary")
        .w_full()
        .gap(15.)
        .child(source)
        .child(rule(p))
        .child(targets)
        .child(rule(p))
        .child(remaining)
}

fn dialog(t: &Tab, d: &Draft, footer: El, width: f32, height: f32, p: Palette) -> El {
    let review = ready(t);
    let danger = review.is_none_or(|r| destructive(d, r));
    let (id, title) = if review.is_none() {
        ("review-error", "Preview unavailable")
    } else {
        let title = match d.kind.as_str() {
            "git-fetch" if d.sync => "Sync with trunk",
            "bookmark-delete" if d.push => "Delete local and remote bookmarks",
            "restore" => "Restore repository to operation",
            _ => action_title(d),
        };
        ("review-confirmation", title)
    };
    let glyph = match d.kind.as_str() {
        _ if danger => &glyphs::WARNING,
        "git-fetch" | "git-fetch-all" => &ic::DOWNLOAD,
        "git-push" | "git-publish" => &ic::CLOUD_UPLOAD,
        kind if kind.starts_with("bookmark-") => &BOOKMARK,
        _ => &ic::BRANCH,
    };
    let mut heading = row()
        .key("dialog-heading")
        .items_center()
        .gap(10.)
        .px(22.)
        .h(58.)
        .child(icon(glyph, 20.).color(if danger { p.danger } else { p.accent }))
        .child(label(
            title,
            18.,
            650.,
            if review.is_none() { p.danger } else { p.text },
        ));
    let context = match d.kind.as_str() {
        "bookmark-rename" => format!("{} → {}", d.name, d.new_name),
        "restore" | "undo" => d.operation_id.chars().take(12).collect(),
        _ if !d.name.is_empty() && !d.remote.is_empty() => format!("{}@{}", d.name, d.remote),
        _ if !d.name.is_empty() => d.name.clone(),
        _ => d.remote.clone(),
    };
    if !context.is_empty() {
        heading = heading.child(spacer()).child(
            mono(&context, 12.5, p.muted)
                .shrink()
                .truncate_middle()
                .help_when_truncated(context),
        );
    }
    let absorb = review.and_then(|r| r.absorb.as_deref());
    if absorb.is_some() {
        heading =
            heading
                .child(spacer())
                .child(details_button(t.review_details, "Show summary", p));
    }
    let code = review.is_some() && matches!(d.kind.as_str(), "undo" | "absorb" | "restore-files");
    let overview = absorb.filter(|_| !t.review_details);
    let wide = overview.is_none() && (code || summary(t).len() > 1024);
    let id = if absorb.is_some() && t.review_details {
        "absorb-details"
    } else {
        id
    };
    let content = scroller(id, title, true, p)
        .shrink()
        .max_h((height - 156.).clamp(48., 640.))
        .child(
            col()
                .w_full()
                .px(22.)
                .py(16.)
                .child(if let Some(preview) = overview {
                    absorb_summary(t, d, preview, p)
                } else {
                    document(t, summary, code, p)
                }),
        )
        .scroll_bar_styled(bars(p));
    let mut sheet = col()
        .key("review-dialog")
        .role("dialog")
        .label(title)
        .w(if wide { 900. } else { 660. })
        .max_w((width - 40.).max(0.))
        .max_h((height - 24.).max(0.))
        .radius(14.)
        .fill(p.panel)
        .border(1., p.line)
        .shadow(12., 32., p.bg.alpha(0.5))
        .clip_rounded(14.)
        .child(heading);
    if let Some(message) = review.and_then(|r| r.caution.as_deref()) {
        sheet = sheet.child(caution(message, height, p));
    } else {
        sheet = sheet.child(rule(p).key("dialog-heading-rule"));
    }
    sheet
        .child(content)
        .child(rule(p).key("review-dialog-rule"))
        .child(footer)
}

// Draft boundaries identify commits. Follow their stable change IDs through rewrites.
fn original<'a>(r: &'a Review, id: &str) -> Option<&'a Revision> {
    r.before
        .iter()
        .find(|v| v.commit_id == id || v.change_id == id)
}

fn status(glyph: &'static Icon, message: &str, color: Color) -> El {
    row()
        .items_center()
        .gap(7.)
        .child(icon(glyph, 16.).color(color))
        .child(label(message, 13., 600., color))
}

fn actions(t: &Tab, d: &Draft, trees: Option<&Review>, p: Palette) -> El {
    let mut bar = row()
        .key("review-actions")
        .items_center()
        .h(ACTIONS)
        .px(20.)
        .gap(10.)
        .fill(p.panel);
    if let Some(r) = trees {
        bar = bar.child(
            match r.new_conflicts {
                0 => status(&glyphs::CIRCLE_CHECK, "No new conflicts", p.accent),
                1 => status(&glyphs::WARNING, "1 new conflict", p.danger),
                n => status(&glyphs::WARNING, &format!("{n} new conflicts"), p.danger),
            }
            .key("review-conflicts"),
        );
        if d.kind == "rebase" {
            let mut scope = format!("{} moving", r.moving.len());
            if !r.following.is_empty() {
                scope.push_str(&format!("  ·  {} following", r.following.len()));
            }
            bar = bar
                .child(el().key("scope-divider").size(1., 14.).fill(p.line))
                .child(label(&scope, 12.5, 500., p.muted).key("review-scope"));
        } else if let Some(source) = original(r, &d.id) {
            // Absence from a capped history alone doesn't prove abandonment.
            let outcome = if r.after.iter().any(|v| v.change_id == source.change_id) {
                Some(("Source remains", p.muted))
            } else if r.after.len() < 40 && !r.after.is_empty() {
                Some(("Source will be abandoned", p.warning))
            } else {
                None
            };
            if let Some((text, ink)) = outcome {
                bar = bar
                    .child(el().key("scope-divider").size(1., 14.).fill(p.line))
                    .child(label(text, 12.5, 550., ink).key("review-source-outcome"));
            }
        }
    }
    let esc = Keybind::new("esc").label();
    let stop_available = d.network() && (t.preparing || t.applying);
    let mut back = button("review-back", "Back", p, State::back);
    if !stop_available && !t.applying {
        back = back
            .shortcut_hint(&esc)
            .child(label(&esc, 11., 500., p.muted));
    }
    bar = bar
        .child(spacer().key("action-space"))
        .child(if t.applying {
            back.inert().disabled(true).opacity(0.5)
        } else {
            back
        });
    if t.applying || t.preparing {
        if stop_available {
            let title = if t.stopping {
                "Stopping…"
            } else {
                "Stop network operation"
            };
            let stop = button("review-stop", title, p, State::stop_network)
                .focusable(true)
                .focus_ring(1., 2., p.accent);
            bar = bar.child(if t.stopping {
                stop.inert().disabled(true).opacity(0.5)
            } else {
                stop.shortcut_hint(&esc)
                    .child(label(&esc, 11., 500., p.muted))
            });
        }
        bar
    } else if let Some(r) = ready(t) {
        if r.nothing_to_absorb() {
            return bar;
        }
        let apply = Keybind::new("mod+enter").label();
        let p = if destructive(d, r) {
            Palette {
                accent: p.danger,
                ..p
            }
        } else {
            p
        };
        // Tokens belong to a repository worker, not the entire window.
        let token = r.token;
        let path = t.path.clone();
        bar.child(
            primary("review-apply", action_title(d), p, move |s| {
                if s.tab().path == path && ready(s.tab()).is_some_and(|r| r.token == token) {
                    s.apply();
                }
            })
            .shortcut_hint(&apply)
            .child(label(&apply, 11., 550., p.on_accent.alpha(0.8))),
        )
    } else {
        bar.child(primary("review-retry", "Prepare again", p, State::prepare))
    }
}

struct Comparison<'a> {
    review: &'a Review,
    source: Option<&'a Revision>,
    destination: Option<&'a Revision>,
    boundary: Option<&'a Revision>,
    dark: bool,
    p: Palette,
}

impl Comparison<'_> {
    fn header(&self, d: &Draft, expanded: bool) -> El {
        let p = self.p;
        let name = |revision: Option<&Revision>, id: &str| match revision {
            Some(v) if !v.description.trim().is_empty() => format!("“{}”", v.title()),
            Some(v) => v.short().to_owned(),
            None => id.chars().take(12).collect(),
        };
        let source = name(self.source, &d.id);
        let destination = name(self.destination, &d.destination);
        let (title, subtitle) = if d.kind == "squash" {
            let title = match d.files.len() {
                0 => "Squash all files".into(),
                1 => "Squash 1 file".into(),
                n => format!("Squash {n} files"),
            };
            (title, format!("From {source} into {destination}"))
        } else {
            let n = self.review.moving.len();
            let title = if n == 1 {
                "Rebase 1 revision".into()
            } else {
                format!("Rebase {n} revisions")
            };
            let target = match d.target.as_str() {
                "between" => format!(
                    "after {destination} and before {}",
                    name(self.boundary, &d.insert_before)
                ),
                "before" => format!("before {destination}"),
                "after" => format!("after {destination}"),
                _ => format!("onto {destination}"),
            };
            let scope = if d.descendants && n > 1 {
                " and its descendants"
            } else {
                ""
            };
            let title = if d.sync {
                format!("Sync with trunk · {title}")
            } else {
                title
            };
            (title, format!("Move {source}{scope} {target}"))
        };
        row()
            .key("review-heading")
            .items_center()
            .h(HEADING)
            .px(20.)
            .gap(16.)
            .child(
                col()
                    .key("review-intent")
                    .grow(1.)
                    .min_w(0.)
                    .gap(4.)
                    .child(label(&title, 18., 650., p.text))
                    .child(
                        label(&subtitle, 13., 450., p.muted)
                            .truncate()
                            .help_when_truncated(subtitle),
                    ),
            )
            .child(details_button(expanded, "Hide details", p))
    }

    fn squash_outcome(&self, d: &Draft, t: &Tab, height: f32) -> El {
        let p = self.p;
        let projected = self.destination.and_then(|dest| {
            self.review
                .after
                .iter()
                .position(|v| v.change_id == dest.change_id)
        });
        let heading = if projected.is_some() {
            "Destination description"
        } else {
            "Requested description"
        };
        let result = col()
            .key("squash-description")
            .w_frac(0.5)
            .shrink()
            .px(20.)
            .py(16.)
            .gap(8.)
            .child(label(heading, 12.5, 600., p.muted))
            .child(
                scroller("squash-message", heading, false, p)
                    .grow(1.)
                    .child(document(
                        t,
                        move |tab| {
                            let description = projected
                                .and_then(|i| tab.review.as_ref()?.after.get(i))
                                .map(|v| v.description.as_str())
                                .or_else(|| tab.draft.as_ref().map(|d| d.description.as_str()))
                                .unwrap_or_default()
                                .trim();
                            if description.is_empty() {
                                "(no description)"
                            } else {
                                description
                            }
                        },
                        false,
                        p,
                    ))
                    .scroll_bar_styled(bars(p)),
            );

        // The tab captures the source's paths before selection moves to the destination.
        let count = if d.files.is_empty() {
            t.source_files.len()
        } else {
            d.files.len()
        };
        let mut files = scroller("squash-paths", "Files", false, p).grow(1.);
        if count == 0 {
            files = files.child(label("All changed files", 13., 450., p.text).key("all-files"));
        } else {
            files = files.child(
                col()
                    .growth(GrowthSpec::default())
                    .virtual_rows(
                        count,
                        21.,
                        |_: &State, i| format!("path-{i}").into(),
                        move |s: &State, i| {
                            let tab = s.tab();
                            let selection = &tab.draft.as_ref().unwrap().files;
                            let path = if selection.is_empty() {
                                &tab.source_files[i].path
                            } else {
                                &selection[i]
                            };
                            mono(path, 12.5, p.text)
                                .w_full()
                                .h(21.)
                                .truncate_middle()
                                .help_when_truncated(path)
                        },
                    )
                    .virtual_rows_version(count),
            );
        }
        let title = if count == 0 {
            "Files".into()
        } else {
            format!("Files ({count})")
        };
        row()
            .key("squash-outcome")
            .w_full()
            .h(height)
            .child(result)
            .child(el().key("squash-divider").w(1.).fill(p.line))
            .child(
                col()
                    .key("squash-files")
                    .w_frac(0.5)
                    .shrink()
                    .px(20.)
                    .py(16.)
                    .gap(8.)
                    .child(label(&title, 12.5, 600., p.muted))
                    .child(files.scroll_bar_styled(bars(p))),
            )
    }

    fn pane(&self, title: &str, rows: &[Revision], after: bool) -> El {
        let p = self.p;
        let lanes = Lanes::new(rows);
        let mut list = scroller(
            &format!("review-{}-{title}", self.review.token),
            title,
            after,
            p,
        )
        .grow(1.);
        for (i, v) in rows.iter().enumerate() {
            list = list.child(
                self.revision(
                    v,
                    lanes.cell(i, ROW_HEIGHT, self.dark, self.is_source(v)),
                    after,
                )
                .key(format!("review-{title}-{}", v.commit_id)),
            );
        }
        if rows.is_empty() {
            list = list.child(col().key("empty-history").py(24.).center().child(label(
                "No revisions",
                13.,
                450.,
                p.muted,
            )));
        }
        col()
            .key(format!("review-{title}"))
            .w_frac(0.5)
            .shrink()
            .clip_soft(0.)
            .min_h(0.)
            .fill(p.panel)
            .child(
                row()
                    .h(PANE_HEADER)
                    .px(20.)
                    .items_center()
                    .gap(8.)
                    .fill(p.bg)
                    .child(label(
                        title,
                        13.5,
                        650.,
                        if after { p.accent } else { p.text },
                    ))
                    .child(spacer())
                    .child(label(&format!("{} shown", rows.len()), 12., 500., p.dim)),
            )
            .child(rule(p))
            .child(list.scroll_bar_styled(bars(p)))
    }

    fn is_source(&self, v: &Revision) -> bool {
        self.source
            .is_some_and(|source| source.change_id == v.change_id)
    }

    fn revision(&self, v: &Revision, graph: El, after: bool) -> El {
        let p = self.p;
        let source = self.is_source(v);
        let follows = self.review.following.contains(&v.change_id);
        let following = oklch(if self.dark { 0.8 } else { 0.48 }, 0.115, 300.);
        let (role, ink, background) = if source {
            ("Source", p.warning, p.warning.alpha(0.14))
        } else if self.boundary.is_some_and(|b| v.change_id == b.change_id) {
            (
                if follows {
                    "Insert before · Following"
                } else {
                    "Insert before"
                },
                p.accent,
                p.selected,
            )
        } else if self.destination.is_some_and(|b| v.change_id == b.change_id) {
            (
                if self.boundary.is_some() {
                    "Insert after"
                } else if follows {
                    "Destination · Following"
                } else {
                    "Destination"
                },
                p.accent,
                p.selected,
            )
        } else if self.review.moving.contains(&v.change_id) {
            ("Moving", p.warning, p.warning.alpha(0.065))
        } else if follows {
            ("Following", following, following.alpha(0.065))
        } else {
            ("", p.muted, Color::TRANSPARENT)
        };
        let mut title = row().w_full().h(19.).items_center().gap(8.).child(
            label(
                v.title(),
                13.5,
                if source || v.working_copy { 600. } else { 500. },
                p.text,
            )
            .grow(1.)
            .truncate()
            .help_when_truncated(v.title()),
        );
        if !role.is_empty() {
            title = title.child(label(role, 11.5, 650., ink).key("role"));
        }
        let mut item = row()
            .w_full()
            .h(ROW_HEIGHT)
            .items_center()
            .gap(6.)
            .pl(9.)
            .pr(20.)
            .hover(p.text.alpha(0.035));
        if !role.is_empty() {
            item = item.border_sides([0., 0., 0., 3.], ink).fill(background);
        }
        item.child(graph).child(
            col()
                .min_w(0.)
                .grow(1.)
                .gap(2.)
                .child(title)
                .child(self.metadata(v, after)),
        )
    }

    fn metadata(&self, v: &Revision, after: bool) -> El {
        let p = self.p;
        let prefix = Span::new(0, v.change_prefix.len()).bold().color(p.accent);
        let mut meta = row().w_full().h(18.).items_center().gap(7.).child(
            mono(v.short(), 11.5, p.muted)
                .spans([prefix])
                .truncate()
                .min_w(56.)
                .help(&v.commit_id),
        );
        if v.working_copy {
            meta = meta.child(
                mono("@", 12., p.accent)
                    .key("working-copy")
                    .help("Working copy"),
            );
        }
        if !v.author.is_empty() {
            meta = meta
                .child(
                    el().key("author-divider")
                        .size(2.5, 2.5)
                        .radius(1.25)
                        .fill(p.dim),
                )
                .child(
                    label(&v.author, 11.5, 450., p.muted)
                        .key("author")
                        .truncate()
                        .help_when_truncated(&v.author),
                );
        }
        let bookmarks = v
            .bookmarks
            .split_whitespace()
            .filter(|name| !name.contains('@'))
            .map(|name| name.trim_end_matches('*'))
            .collect::<Vec<_>>()
            .join("  ");
        if !bookmarks.is_empty() {
            let ink = p.muted.mix(p.accent, 0.45);
            meta = meta.child(
                row()
                    .key("bookmarks")
                    .items_center()
                    .gap(3.)
                    .shrink()
                    .h(18.)
                    .px(5.)
                    .radius(4.)
                    .fill(ink.alpha(0.12))
                    .child(icon(&BOOKMARK, 12.).color(ink))
                    .child(label(&bookmarks, 11., 550., ink).truncate_middle())
                    .help(bookmarks),
            );
        }
        if v.conflict {
            let new = after
                && self.review.new_conflicts > 0
                && !self
                    .review
                    .before
                    .iter()
                    .any(|b| b.change_id == v.change_id && b.conflict);
            meta = meta.child(spacer().key("conflict-space")).child(
                label(
                    if new { "New conflict" } else { "Conflict" },
                    11.5,
                    650.,
                    p.danger,
                )
                .key("conflict"),
            );
        }
        meta
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rune::{Env, Key, Runtime};

    #[test]
    fn absorb_uses_the_draft_source_and_keeps_the_warning_visible_in_details() {
        let mut state = State::default();
        let mut tab = Tab::default();
        tab.page = crate::Page::Review;
        tab.snapshot.revisions = vec![
            Revision {
                commit_id: "selected".into(),
                description: "Other revision".into(),
                ..Default::default()
            },
            Revision {
                commit_id: "source".into(),
                description: "Original edits".into(),
                ..Default::default()
            },
        ];
        tab.draft = Some(Draft {
            kind: "absorb".into(),
            id: "source".into(),
            files: vec!["a".into(), "b".into(), "new".into()],
            ..Draft::default()
        });
        tab.review = Some(serde_json::from_value(serde_json::json!({
            "token": 1, "newConflicts": 1, "caution": "1 new conflict",
            "summary": "Warning: 1 new conflict\n\nProjected changes:",
            "before": [], "after": [], "moving": [], "following": [],
            "absorb": {
                "recipients": [{"changeId":"zzzzzzzz", "title":"Ancestor"}],
                "rebased": 1, "selectedRemaining": 2, "partial": ["b"],
                "remaining": [{"path":"b", "status":"modified"}, {"path":"new", "source":"old", "status":"renamed"}]
            }
        })).unwrap());
        state.tabs.push(tab);
        let mut rt = Runtime::new(
            state,
            |s, cx| view(s, cx, false),
            (920., 740.),
            Env::default(),
        );
        rt.frame(0.016);
        let elements = rt.elements();
        let shows = |text| elements.iter().any(|e| e.text.as_deref() == Some(text));
        assert!(shows("Original edits") && !shows("Other revision"));
        assert!(shows("old → new"));
        assert!(shows(
            "1 fully absorbed  ·  1 partly absorbed  ·  1 unchanged"
        ));
        let apply = elements
            .iter()
            .find(|e| e.key.as_deref() == Some("review-apply"))
            .unwrap();
        assert_eq!(apply.fill, Palette::new(false).danger);
        rt.click("review-details");
        rt.frame(0.016);
        assert!(rt.find("absorb-details").is_some());
        assert!(rt.find("review-caution").is_some());
        assert!(
            rt.elements()
                .iter()
                .any(|e| e.text.as_deref() == Some("Projected changes:"))
        );
    }

    #[test]
    fn large_review_scrolls_under_fixed_warning_and_actions() {
        let mut state = State::default();
        let mut tab = Tab::default();
        tab.page = crate::Page::Review;
        tab.draft = Some(Draft {
            kind: "git-push".into(),
            ..Draft::default()
        });
        tab.review = Some(Review {
            token: 1,
            absorb: None,
            caution: Some("Remote history will change.".into()),
            summary: format!(
                "Warning: Remote history will change.\n\nRemote: origin\n{}\n{}\nEnd of preview",
                "項".repeat(10_000),
                "+π\n-π\n".repeat(5000)
            ),
            before: vec![],
            after: vec![],
            moving: Default::default(),
            following: Default::default(),
            new_conflicts: 0,
        });
        state.tabs.push(tab);
        let mut rt = Runtime::new(
            state,
            |s, cx| view(s, cx, false),
            (920., 400.),
            Env::default(),
        );
        rt.frame(0.016);
        let warning = rt.find("review-caution").unwrap();
        let apply = rt.find("review-apply").unwrap();
        assert!(warning.1 > 0. && apply.1 < 400.);
        let mounted = |rt: &Runtime<State>, needle: &str| {
            rt.elements()
                .iter()
                .any(|e| e.text.as_deref().is_some_and(|t| t.contains(needle)))
        };
        assert!(mounted(&rt, "Remote: origin"));
        assert!(!mounted(&rt, "Warning: Remote history"));
        assert!(!mounted(&rt, "End of preview"));
        rt.key(Key::End.into());
        rt.frame(0.016);
        assert!(mounted(&rt, "End of preview"));
        assert_eq!(rt.find("review-caution"), Some(warning));
        assert_eq!(rt.find("review-apply"), Some(apply));
        rt.update(|s, _| s.tab_mut().applying = true);
        rt.frame(0.016);
        assert!(rt.find("review-stop").is_some());
        assert!(rt.find("review-apply").is_none());
        rt.update(|s, _| {
            s.tab_mut().applying = false;
            s.tab_mut().error = Some("Preview expired".into());
        });
        rt.frame(0.016);
        assert!(rt.find("review-retry").is_some());
        assert!(rt.find("review-apply").is_none());
    }
}
