use crate::style::*;
use crate::{Page, Popup, State, dialogs, graph, inspector, name, review};
use rune::{Chrome, ChromeInsets, Cursor, Cx, El, Icon, Phase, col, el, icon, row};
use rune_theme_opencode::icons as ic;

const TAB_HEIGHT: f32 = 48.;
const TAB_PADDING: f32 = 14.;
pub const WINDOW: Chrome = Chrome {
    traffic_lights: Some((TAB_PADDING, (TAB_HEIGHT - Chrome::TRAFFIC_LIGHT) / 2.)),
    drag_regions: true,
    ..Chrome::DEFAULT
};

pub static LOGO: Icon = Icon {
    name: "fork",
    view: 24.,
    body: r##"<g stroke="currentColor" stroke-width="2.5" fill="none"><path d="M6 6v12m0-3c0-6 12 0 12-9"/><circle cx="6" cy="4.5" r="2.4"/><circle cx="6" cy="19.5" r="2.4"/></g><circle cx="18" cy="4.5" r="3.4" fill="#ffb552"/>"##,
};
static THEME: Icon = Icon {
    name: "theme",
    view: 20.,
    body: r#"<circle cx="10" cy="10" r="7.5" stroke="currentColor" stroke-width="1.5" fill="none"/><path d="M10 3a7 7 0 0 0 0 14Z" fill="currentColor"/>"#,
};
static BOOKMARK: Icon = Icon {
    name: "bookmarks",
    view: 16.,
    body: r#"<path d="M4 2.5h8v11L8 11l-4 2.5z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>"#,
};
static SQUASH: Icon = Icon {
    name: "squash",
    view: 18.,
    body: r#"<path d="M2 9h14M9 1v5m-3-3 3 3 3-3M9 17v-5m-3 3 3-3 3 3" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" stroke-linecap="round" fill="none"/>"#,
};
static FILTER: Icon = Icon {
    name: "filter",
    view: 18.,
    body: r#"<path d="M2 4h14M5 9h8m-6 5h4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>"#,
};

fn tool(
    id: &str,
    hint: &str,
    image: &'static Icon,
    p: Palette,
    action: impl Fn(&mut State) + 'static,
) -> El {
    control(id, hint, p)
        .px(0.)
        .w(30.)
        .help(hint)
        .child(icon(image, 17.).color(p.muted))
        .on_press(action)
}

fn tabs(s: &State, p: Palette, dark: bool, width: f32, insets: ChromeInsets) -> El {
    let mut strip = row()
        .key("tabs")
        .scroll_x()
        .min_w(0.)
        .grow(1.)
        .center_y()
        .gap(3.)
        .h(38.);
    for (i, t) in s.tabs.iter().enumerate() {
        let active = i == s.active;
        let color = if active { p.text } else { p.muted };
        let base = name(&t.path);
        let mut title = if base.trim() == base {
            base.to_owned()
        } else {
            format!("{base:?}")
        };
        if s.tabs
            .iter()
            .enumerate()
            .any(|(j, other)| j != i && name(&other.path) == base)
            && let Some(parent) = std::path::Path::new(&t.path)
                .parent()
                .and_then(|p| p.file_name())
        {
            title = format!("{title} · {}", parent.to_string_lossy());
        }
        let tab = row()
            .key(format!("workspace-{i}"))
            .center_y()
            .h(31.)
            .radius(6.)
            .gap(2.)
            .pr(4.)
            .fill(if active { p.raised } else { p.panel })
            .hover_fill(p.hover)
            .child(
                row()
                    .key(format!("tab-{i}"))
                    .center_y()
                    .h_full()
                    .pl(10.)
                    .pr(6.)
                    .gap(7.)
                    .role("tab")
                    .a11y_selected(active)
                    .label(&t.path)
                    .help(&t.path)
                    .cursor(Cursor::Pointer)
                    .child(icon(&ic::FOLDER, 15.).color(if active { p.accent } else { p.dim }))
                    .child(
                        label(&title, 13., 590., color)
                            .max_w(166.)
                            .truncate_middle(),
                    )
                    .on_press(move |s: &mut State| s.switch(i)),
            )
            .child(
                tool(
                    &format!("close-{i}"),
                    "Close tab",
                    &ic::CLOSE,
                    p,
                    move |s| s.close(i),
                )
                .size(20., 20.),
            );
        strip = strip.child(tab);
    }
    strip = strip.child(tool("open", "Open a repository", &ic::PLUS, p, |s| {
        s.popup(Popup::Switch)
    }));
    let mut top = row()
        .h(TAB_HEIGHT + insets.top)
        .pt(insets.top)
        .w_full()
        .window_drag()
        .center_y()
        .gap(12.)
        .pl(TAB_PADDING + insets.leading)
        .pr(TAB_PADDING + insets.trailing)
        .fill(p.panel)
        .child(
            control("switch", "Switch repository", p)
                .px(2.)
                .help("Switch repository")
                .child(icon(&LOGO, 22.).color(p.accent))
                .child(label("jj-evolved", 14., 690., p.text))
                .child(icon(&ic::CHEVRON_DOWN, 13.).color(p.muted))
                .on_press(|s: &mut State| s.popup(Popup::Switch)),
        )
        .child(el().w(1.).h(18.).fill(p.line))
        .child(strip);
    if !s.tabs.is_empty() && !s.tab().snapshot.root.is_empty() && s.tab().page == Page::Browse {
        top = top
            .child(
                control("actions", "Actions", p)
                    .border(1., p.line)
                    .gap(12.)
                    .child(label("Actions", 12., 550., p.muted))
                    .child(
                        mono(
                            &if width > 1050. && !s.file_focus {
                                s.shortcut("actions", "")
                            } else {
                                "…".into()
                            },
                            11.,
                            p.dim,
                        )
                        .max_w(76.)
                        .truncate(),
                    )
                    .on_press(State::actions),
            )
            .child(tool(
                "refresh",
                "Refresh repository",
                &ic::REFRESH,
                p,
                |s| s.tab_mut().refresh(),
            ));
    }
    if let Some(error) = s.prefs.error.as_ref().or(s.bindings.error.as_ref()) {
        top = top.child(
            control("settings-error", "Show configuration error", p)
                .help(error)
                .child(icon(&rune_kit::glyphs::WARNING, 16.).color(p.warning))
                .child(label("Settings", 12., 550., p.warning))
                .on_press(|s: &mut State| s.popup(Popup::Help)),
        );
    }
    top.child(tool(
        "theme",
        if dark {
            "Use light theme"
        } else {
            "Use dark theme"
        },
        &THEME,
        p,
        move |s| toggle_theme(s, dark),
    ))
    .child(
        control("help", "Keyboard shortcuts", p)
            .w(26.)
            .px(0.)
            .child(label("?", 15., 650., p.muted))
            .on_press(|s: &mut State| s.popup(Popup::Help)),
    )
}

fn tooltip(title: &str, shortcut: String) -> String {
    if shortcut.is_empty() {
        title.to_owned()
    } else {
        format!("{title}  ·  {shortcut}")
    }
}

fn toolbar(s: &State, p: Palette, width: f32) -> El {
    let tab = s.tab();
    let mut bar = row()
        .key("toolbar")
        .h(48.)
        .px(14.)
        .center_y()
        .gap(4.)
        .w_full()
        .fill(p.panel);
    if tab.page == Page::Target {
        let d = tab.draft.as_ref().unwrap();
        let source = tab
            .snapshot
            .revisions
            .iter()
            .find(|r| r.commit_id == d.id)
            .unwrap();
        let rebase = d.kind == "rebase";
        let picking = d.target == "between" && d.destination.is_empty();
        bar = bar
            .child(label(
                match d.kind.as_str() {
                    "rebase" => "Rebase",
                    "restore-files" => "Restore files",
                    "external-squash" => "Squash in editor",
                    _ => "Squash",
                },
                14.,
                650.,
                p.text,
            ))
            .child(mono(source.short(), 13., p.accent))
            .child(el().w(8.));
        if rebase {
            let title = match d.target.as_str() {
                "before" => "Insert before",
                "after" => "Insert after",
                "between" => "Between",
                _ => "Onto",
            };
            bar = bar
                .child(
                    button("target", title, p, State::cycle_target)
                        .help(tooltip(
                            "Cycle rebase target",
                            s.bindings.hint("destination", "rebase-target"),
                        ))
                        .child(icon(&ic::CHEVRON_DOWN, 13.).color(p.muted)),
                )
                .child(
                    button(
                        "descendants",
                        if d.descendants {
                            "✓ Include descendants"
                        } else {
                            "Include descendants"
                        },
                        p,
                        State::toggle_scope,
                    )
                    .fill(if d.descendants { p.selected } else { p.raised })
                    .help("Toggle scope · Tab"),
                );
        }
        let hint = if picking {
            "Pick after boundary"
        } else if d.target == "between" {
            "Pick before boundary"
        } else if d.kind == "restore-files" {
            "Select a revision to restore from"
        } else {
            "Select a destination"
        };
        let hint = if d.descendants && !tab.scope.is_empty() {
            let visible = tab
                .snapshot
                .revisions
                .iter()
                .filter(|r| tab.scope.contains(&r.change_id))
                .count();
            let hidden = tab.scope.len().saturating_sub(visible);
            if hidden > 0 {
                format!("{} moving · {hidden} outside view", tab.scope.len())
            } else {
                format!("{} moving · {hint}", tab.scope.len())
            }
        } else {
            hint.into()
        };
        return bar
            .child(spacer())
            .child(
                label(&hint, 12., 500., p.muted)
                    .shrink()
                    .truncate()
                    .help(&hint),
            )
            .child(el().w(8.))
            .child(button("cancel", "Back", p, State::back))
            .child(primary(
                "preview",
                if picking || matches!(d.kind.as_str(), "squash" | "external-squash") {
                    "Continue"
                } else {
                    "Preview"
                },
                p,
                State::choose,
            ));
    }
    for (id, title, image, key) in [
        ("new", "New", &ic::PLUS, "N"),
        ("edit", "Edit", &ic::EDIT, "E"),
        ("describe", "Describe", &ic::PENCIL_LINE, "Enter"),
        ("rebase", "Rebase", &ic::BRANCH, "R"),
        ("squash", "Squash", &SQUASH, "Shift S"),
        ("undo", "Undo", &ic::OUTLINE_UNDO, "U"),
    ] {
        let emphasized = id == "new";
        let color = if emphasized { p.on_accent } else { p.text };
        let mut btn = control(id, title, p)
            .help(tooltip(title, s.shortcut(id, key)))
            .child(icon(image, 16.).color(if emphasized { color } else { p.muted }))
            .child(label(title, 12.5, 570., color));
        if emphasized {
            btn = btn
                .fill(p.accent)
                .hover_fill(p.accent.mix(p.on_accent, 0.1))
                .press_fill(p.accent.mix(p.on_accent, 0.2))
        }
        if id == "undo" || id == "rebase" {
            bar = bar.child(el().w(1.).h(16.).fill(p.line))
        }
        let enabled = tab.can_act() && (id == "undo" || tab.revision().is_some());
        bar = bar.child(if enabled {
            btn.on_press(move |s: &mut State| s.begin(id))
        } else {
            btn.inert().disabled(true).opacity(0.45)
        });
    }
    bar = bar.child(el().w(1.).h(16.).fill(p.line));
    for (id, title, image, shortcut) in [
        ("bookmarks", "Bookmarks", &BOOKMARK, "b"),
        ("git", "Git", &ic::BRANCH, "g"),
        ("operations", "Operations", &rune_kit::glyphs::CLOCK, "o"),
    ] {
        let mut btn = control(id, title, p)
            .help(tooltip(title, s.shortcut(id, shortcut)))
            .child(icon(image, 16.).color(p.muted));
        if width > 1210. {
            btn = btn.child(label(title, 12.5, 570., p.text));
        } else {
            btn = btn.w(30.).px(0.);
        }
        bar = bar.child(if tab.can_act() {
            btn.on_press(move |s: &mut State| s.begin(id))
        } else {
            btn.inert().disabled(true).opacity(0.45)
        });
    }
    bar.child(spacer()).child(
        control("search", "Find revision", p)
            .w((width - 744.).clamp(154., 218.))
            .max_w(260.)
            .border(1., p.line)
            .fill(p.bg)
            .child(icon(&ic::MAGNIFYING_GLASS, 16.).color(p.dim))
            .child(
                label(
                    if tab.query.is_empty() {
                        "Find revision…"
                    } else {
                        &tab.query
                    },
                    12.5,
                    450.,
                    p.muted,
                )
                .grow(1.)
                .min_w(0.)
                .truncate(),
            )
            .child(mono(&s.shortcut("search", "/"), 12., p.dim))
            .on_press(|s: &mut State| s.popup(Popup::Search)),
    )
}

fn workspace(s: &State, cx: &mut Cx<State>, dark: bool, p: Palette) -> El {
    let width = cx.window_size().0;
    let tab = s.tab();
    let w = (width * tab.ratio)
        .clamp(324., (width - 430.).max(324.))
        .round();
    let mut header = row().w_full().center_y().h(44.).px(14.).gap(9.).fill(p.bg);
    if tab.page == Page::Browse && tab.navigation.available() {
        header = header.child(
            tool(
                "go-back",
                "Back to previous location · Alt ←",
                &ic::ARROW_LEFT,
                p,
                |s| s.tab_mut().go_back(),
            )
            .w(24.),
        );
    }
    header = header
        .child(label("History", 14., 640., p.text))
        .child(mono(
            &format!(
                "{}{}",
                tab.snapshot.revisions.len(),
                if tab.snapshot.has_more { "+" } else { "" }
            ),
            11.5,
            p.dim,
        ))
        .child(spacer());
    if tab.page == Page::Target {
        header = header.child(button("search", "Find destination…", p, |s| {
            s.popup(Popup::Search)
        }));
    } else {
        header = header
            .child(
                control("filter", "Filter history by revset", p)
                    .px(8.)
                    .h(26.)
                    .fill(p.raised)
                    .child(icon(&FILTER, 14.).color(p.muted))
                    .child(
                        mono(&tab.snapshot.revset, 11.5, p.text)
                            .max_w(
                                (w - if tab.navigation.available() {
                                    273.
                                } else {
                                    240.
                                })
                                .max(42.),
                            )
                            .truncate()
                            .help_when_truncated(&tab.snapshot.revset),
                    )
                    .child(icon(&ic::CHEVRON_DOWN, 12.).color(p.dim))
                    .help(tooltip("Filter by revset", s.shortcut("filter", "")))
                    .on_press(|s: &mut State| s.popup(Popup::Filter)),
            )
            .child(
                control("working-copy", "Jump to working copy", p)
                    .px(5.)
                    .h(26.)
                    .help("Jump to working copy")
                    .child(mono("@", 15., p.accent))
                    .on_press(State::working_copy),
            );
    }
    if tab.hide_preview {
        header = header.child(button(
            "reveal-preview",
            "Show inspector",
            p,
            State::toggle_preview,
        ));
    }
    let left = col()
        .key("history")
        .w(w)
        .h_full()
        .min_h(0.)
        .clip_rounded(0.)
        .child(header)
        .child(rule(p))
        .child(graph::view(s, cx, dark));
    if tab.hide_preview {
        return row()
            .key("workspace")
            .w_full()
            .grow(1.)
            .min_h(0.)
            .child(left.w_full());
    }
    let splitter = el()
        .key("splitter")
        .role("separator")
        .label("Resize history")
        .help("Drag to resize history · Double-click to reset")
        .w(7.)
        .h_full()
        .cursor(Cursor::ResizeColumn)
        .center()
        .hover_fill(p.accent.alpha(0.35))
        .press_fill(p.accent)
        .child(el().w(1.).h_full().fill(p.line))
        .on_drag(move |s: &mut State, d, _| {
            if d.phase == Phase::Down {
                d.data = w
            }
            let pos = if d.cancelled() { d.data } else { d.data + d.dx };
            let ratio = if d.clicks == 2 {
                0.42
            } else {
                pos.clamp(324., (width - 430.).max(324.)) / width
            };
            s.tab_mut().ratio = ratio;
            if d.phase == Phase::Up {
                s.prefs.ratio = Some(ratio);
                s.prefs.save();
            }
        });
    let right = col()
        .key("details")
        .h_full()
        .grow(1.)
        .min_w(0.)
        .min_h(0.)
        .clip_rounded(0.)
        .fill(p.panel)
        .child(inspector::view(s, cx, dark));
    let mut body = row().key("workspace").w_full().grow(1.).min_h(0.);
    if !s.expanded {
        body = body.child(left).child(splitter);
    }
    body.child(right)
}

fn footer(s: &State, p: Palette) -> El {
    let tab = s.tab();
    let mut row = row()
        .key("status")
        .w_full()
        .center_y()
        .h(30.)
        .px(15.)
        .gap(8.)
        .fill(p.panel);
    if tab.external_running {
        let message = if tab.stopping {
            "Stopping external operation…"
        } else if !tab.notice.is_empty() {
            &tab.notice
        } else {
            "Waiting for the external editor to close…"
        };
        row = row
            .child(el().size(6., 6.).radius(3.).fill(p.warning))
            .child(label(message, 12., 520., p.text).key("external-status"))
            .child(spacer());
        if !tab.stopping {
            row = row.child(
                button("stop-external", "Stop operation", p, State::stop_external)
                    .h(24.)
                    .help("Stop this JJ command and its editor process. Unsaved edits may be lost.")
                    .child(mono("Esc", 11., p.muted)),
            );
        }
        return row;
    }
    let status = if tab.applying {
        "Applying…"
    } else if tab.preparing {
        "Preparing…"
    } else if tab.loading {
        "Refreshing…"
    } else if !tab.notice.is_empty() {
        &tab.notice
    } else if s.file_focus {
        "Files"
    } else {
        "History"
    };
    row = row
        .child(el().size(6., 6.).radius(3.).fill(p.accent))
        .child(
            label(status, 11.5, 560., p.muted)
                .max_w(280.)
                .truncate()
                .help_when_truncated(status),
        );
    if let Some(err) = &tab.error {
        return row
            .child(
                label(err.lines().next().unwrap_or_default(), 12., 500., p.danger)
                    .grow(1.)
                    .min_w(0.)
                    .truncate()
                    .help(err),
            )
            .child(if tab.page == Page::Browse && !tab.last_error.is_empty() {
                button("show-error", "Details", p, |s| s.begin("last-error")).h(24.)
            } else {
                el()
            })
            .child(tool("dismiss-error", "Dismiss", &ic::CLOSE, p, |s| {
                s.tab_mut().error = None
            }));
    }
    if !tab.query.is_empty() {
        let count = match (tab.matches.len(), tab.more_matches) {
            (1, false) => "1 match".to_owned(),
            (n, false) => format!("{n} matches"),
            (n, true) => format!("{n}+ matches"),
        };
        row = row.child(label(&count, 11.5, 550., p.accent)).child(tool(
            "clear-search",
            "Clear search",
            &ic::CLOSE,
            p,
            State::clear_search,
        ));
    }
    row = row.child(spacer());
    let hints: &[(&str, &str)] = if tab.page == Page::Target {
        if tab.draft.as_ref().is_some_and(|d| d.kind == "rebase") {
            &[
                ("↑ ↓", "Destination"),
                ("Tab", "Scope"),
                ("rebase-target", "Target"),
                ("↵", "Preview"),
                ("Esc", "Back"),
            ]
        } else {
            &[
                ("↑ ↓", "Destination"),
                ("search", "Find"),
                ("↵", "Continue"),
                ("Esc", "Back"),
            ]
        }
    } else if s.file_focus {
        &[
            ("↑ ↓", "Files"),
            ("select-file", "Select"),
            ("filter-files", "Filter"),
            ("file-actions", "Actions"),
            ("file-history", "History"),
            ("Esc", "All files"),
        ]
    } else {
        &[
            ("↑ ↓", "Navigate"),
            ("describe", "Describe"),
            ("rebase", "Rebase"),
            ("squash", "Squash"),
            ("actions", "Actions"),
        ]
    };
    for (key, desc) in hints {
        let scope = if tab.page == Page::Target {
            "destination"
        } else if s.file_focus {
            "files"
        } else {
            "revisions"
        };
        let hint = if key.starts_with(|c: char| c.is_ascii_lowercase()) {
            s.bindings.hint(scope, key)
        } else {
            key.to_string()
        };
        if hint.is_empty() {
            continue;
        }
        row = row
            .child(
                mono(&hint, 11.5, p.muted)
                    .max_w(82.)
                    .truncate()
                    .help_when_truncated(&hint),
            )
            .child(label(desc, 11.5, 450., p.dim))
            .child(el().w(6.));
    }
    row
}

pub fn view(s: &State, cx: &mut Cx<State>) -> El {
    let dark = sync_theme(s, cx.system_dark());
    let p = Palette::new(dark);
    let width = cx.window_size().0;
    let mut insets = cx.chrome_insets();
    // Rune's headless macOS overlay on other platforms reports only the titlebar inset.
    if insets.leading == 0. && insets.trailing == 0. {
        insets.leading = cx.titlebar_inset();
    }
    let mut body = col()
        .key("app")
        .instant_changes()
        .w_full()
        .h_full()
        .fill(p.bg)
        .child(tabs(s, p, dark, width, insets).key("tab-bar"))
        .child(rule(p).key("top-rule"));
    if s.tabs.is_empty() || s.tab().snapshot.root.is_empty() {
        body = body.child(dialogs::welcome(s, p).key("welcome"));
    } else if s.tab().page == Page::Refs {
        body = body.child(crate::refs::view(s, cx, dark));
    } else if s.tab().page == Page::Timeline {
        body = body.child(crate::timeline::view(s, cx, dark));
    } else if s.tab().page == Page::Review {
        body = body.child(
            col()
                .key("review-page")
                .w_full()
                .grow(1.)
                .min_h(0.)
                .child(review::view(s, cx, dark)),
        );
    } else {
        body = body
            .child(toolbar(s, p, width))
            .child(rule(p).key("toolbar-rule"))
            .child(workspace(s, cx, dark, p))
            .child(rule(p).key("footer-rule"))
            .child(footer(s, p));
    }
    if let Some(content) = dialogs::overlay(s, dark, p, cx.window_size().1) {
        body = body.child(
            col()
                .key("overlay")
                .absolute(0., 0.)
                .w_full()
                .h_full()
                .center()
                .fill(rune::color::hex("#030914").unwrap().alpha(0.53))
                .child(content),
        );
    }
    body
}
