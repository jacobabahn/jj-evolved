use crate::{Page, Popup, State, name, style::*};
use rune::{Cursor, El, GrowthSpec, ScrollSpec, col, el, icon, row};
use rune_kit::{ScrollBar, TextArea, TextInput};
use rune_theme_opencode::icons;

const COMMANDS: &[(&str, &str, &str)] = &[
    ("new", "New child", "N"),
    ("edit", "Edit · make working copy", "E"),
    ("describe", "Describe revision", "Enter"),
    ("rebase", "Rebase…", "R"),
    ("squash", "Squash…", "Shift S"),
    ("abandon", "Abandon…", "A"),
    ("undo", "Undo latest operation…", "U"),
    ("split", "Split into two revisions…", "s"),
    ("absorb", "Absorb into ancestors…", "Shift A"),
    ("file-actions", "Changed file actions…", "m"),
    ("file-history", "Show file history", "Shift H"),
    ("restore-files", "Restore files from parent…", ""),
    ("restore-from", "Restore files from another revision…", ""),
    ("bookmarks", "Browse bookmarks…", "b"),
    ("bookmark-set", "Set bookmark on revision…", "Shift B"),
    ("git", "Git remotes…", "g"),
    ("publish", "Publish change…", "g p"),
    ("fetch", "Fetch from remote…", "g f"),
    ("fetch-all", "Fetch all remotes…", "g F"),
    ("sync", "Sync stack with trunk…", "g s"),
    ("operations", "Operation history and restore…", "o"),
    ("evolution", "Change evolution…", "v"),
    ("status", "Working copy status", "w"),
    (
        "describe-external",
        "Describe in external editor",
        "Shift D",
    ),
    ("external-split", "Split in diff editor", ""),
    ("external-squash", "Squash in diff editor…", ""),
    ("resolve", "Resolve conflicts in merge tool", ""),
    ("hunk", "Open in Hunk", ""),
    ("search", "Find revision", "/"),
    ("filter", "Filter by revset", "Shift L"),
    ("switch", "Switch repository", "Mod K"),
    ("return", "Back to previous location", "Alt ←"),
    ("theme", "Choose theme…", "t"),
    ("last-error", "Show last error", "Mod E"),
    ("help", "Keyboard shortcuts", "?"),
];

fn path_row(path: &str, selected: bool, p: Palette) -> El {
    let target = path.to_string();
    let display = if path.trim_end() == path {
        path.to_string()
    } else {
        format!("{path:?}")
    };
    row()
        .role("option")
        .label(path)
        .a11y_selected(selected)
        .h(48.)
        .w_full()
        .center_y()
        .px(12.)
        .gap(10.)
        .radius(6.)
        .fill(if selected { p.selected } else { p.panel })
        .hover_fill(p.hover)
        .cursor(Cursor::Pointer)
        .on_press(move |s: &mut State| s.open(target.clone()))
        .child(icon(&icons::FOLDER, 18.).color(p.accent))
        .child(
            col()
                .grow(1.)
                .min_w(0.)
                .gap(2.)
                .child(label(name(path), 13., 600., p.text).truncate())
                .child(label(&display, 11.5, 430., p.muted).truncate_middle()),
        )
}

fn open_folder(p: Palette) -> El {
    control("folder", "Open folder", p)
        .fill(p.accent)
        .hover_fill(p.accent.mix(p.on_accent, 0.1))
        .child(icon(&icons::FOLDER, 15.).color(p.on_accent))
        .child(label("Open folder…", 12.5, 640., p.on_accent))
        .on_press_tx(State::folder)
}

pub fn welcome(s: &State, p: Palette) -> El {
    let mut card = col()
        .w(478.)
        .gap(14.)
        .child(
            row()
                .items_center()
                .gap(10.)
                .child(icon(&crate::chrome::LOGO, 36.).color(p.accent))
                .child(label("jj-evolved", 20., 680., p.text)),
        )
        .child(el().h(8.));
    let tab = s.tabs.get(s.active);
    if tab.is_some_and(|t| t.loading) {
        card = card.child(label("Opening repository…", 20., 600., p.text));
    } else {
        card = card
            .child(label("Open a Jujutsu repository", 23., 650., p.text))
            .child(label(
                "Choose an existing workspace to explore its history.",
                14.,
                430.,
                p.muted,
            ));
        if let Some(msg) = s
            .error
            .as_ref()
            .or_else(|| tab.and_then(|t| t.error.as_ref()))
        {
            card = card.child(label(msg, 13., 500., p.danger).wrap().max_h(118.));
        }
        card = card.child(row().gap(8.).child(open_folder(p)).child(button(
            "enter-path",
            "Enter path…",
            p,
            |s| s.popup(Popup::Switch),
        )));
        if !s.prefs.recent.is_empty() {
            card = card
                .child(rule(p))
                .child(label("Recent workspaces", 12., 550., p.muted));
            for path in s.prefs.recent.iter().take(3) {
                card = card.child(path_row(path, false, p));
            }
        }
    }
    col().grow(1.).center().child(card)
}

pub fn panel(title: &str, p: Palette) -> El {
    col()
        .key("dialog")
        .label(title)
        .role("dialog")
        .modal(true, State::back)
        .w(590.)
        .radius(14.)
        .fill(p.panel)
        .border(1., p.line)
        .shadow(12., 32., p.bg.alpha(0.5))
        .padding(18.)
        .gap(12.)
        .child(
            row()
                .center_y()
                .child(label(title, 16., 650., p.text))
                .child(spacer())
                .child(
                    control("dismiss", "Close", p)
                        .px(5.)
                        .h(24.)
                        .child(icon(&icons::CLOSE, 16.).color(p.muted))
                        .on_press(State::back),
                ),
        )
}

fn editor(s: &State, p: Palette, dark: bool) -> El {
    let t = s.tab();
    let squash = t.page == Page::Squash;
    let title = if squash {
        "Squash into revision"
    } else {
        "Describe revision"
    };
    let mut body = panel(title, p);
    if let Some(r) = if squash {
        t.destination.as_ref()
    } else {
        t.revision()
    } {
        body = body.child(
            row()
                .gap(8.)
                .center_y()
                .child(mono(r.short(), 12., p.accent))
                .child(
                    label(r.title(), 13., 500., p.muted)
                        .grow(1.)
                        .min_w(0.)
                        .truncate(),
                ),
        );
    }
    if squash {
        let draft = t.draft.as_ref().unwrap();
        let scope = if draft.files.is_empty() {
            label(
                if t.loading_source {
                    "Loading…"
                } else {
                    "All files · select paths to limit"
                },
                12.,
                500.,
                p.muted,
            )
        } else {
            button(
                "all-files",
                &format!("{} selected · Reset", draft.files.len()),
                p,
                |s| s.tab_mut().draft.as_mut().unwrap().files.clear(),
            )
        };
        body = body.child(
            row()
                .center_y()
                .child(label("Changes to move", 13., 600., p.text))
                .child(spacer())
                .child(scope),
        );
        if !t.source_files.is_empty() {
            let n = t.source_files.len();
            let files = col()
                .key("squash-files")
                .h((n as f32 * 26.).min(120.))
                .scroll(ScrollSpec {
                    stick_bottom: false,
                })
                .child(
                    col()
                        .growth(GrowthSpec::default())
                        .virtual_rows(
                            n,
                            26.,
                            |_: &State, i| format!("move-{i}").into(),
                            move |s: &State, i| {
                                let path = s.tab().source_files[i].path.clone();
                                let checked = s.tab().draft.as_ref().unwrap().files.contains(&path);
                                let mut check =
                                    el().size(15., 15.).radius(4.).border(1., p.dim).center();
                                if checked {
                                    check = check.fill(p.accent).border(1., p.accent).child(
                                        icon(&rune_kit::glyphs::CHECK, 12.).color(p.on_accent),
                                    );
                                }
                                control(&format!("move-{i}"), &path, p)
                                    .h(26.)
                                    .role("checkbox")
                                    .checked(checked)
                                    .child(check)
                                    .child(
                                        label(&path, 12.5, 500., p.text)
                                            .grow(1.)
                                            .min_w(0.)
                                            .truncate_middle(),
                                    )
                                    .on_press(move |s: &mut State| {
                                        let paths = &mut s.tab_mut().draft.as_mut().unwrap().files;
                                        if checked {
                                            paths.retain(|f| f != &path);
                                        } else {
                                            paths.push(path.clone());
                                        }
                                    })
                            },
                        )
                        .virtual_rows_version(n),
                )
                .scroll_bar(rune_theme_opencode::kit(dark));
            body = body.child(files);
        }
        body = body.child(label("Resulting description", 12.5, 550., p.muted));
    }
    body = body.child(
        TextArea::new(&t.description)
            .width(None)
            .read_only(t.preparing || t.applying)
            .label("Description")
            .placeholder("Describe this change…")
            .rows(if squash { 4 } else { 7 })
            .return_inserts_newline(true)
            .on_edit(|s: &mut State| &mut s.tab_mut().description)
            .on_change(|s: &mut State, _| {
                s.tab_mut().error = None;
                s.tab_mut().discard = false
            })
            .build(rune_theme_opencode::kit(dark))
            .key("description"),
    );
    if let Some(e) = &t.error {
        body = body.child(
            label(e, 12.5, 500., p.danger)
                .key("editor-warning")
                .wrap()
                .max_h(78.),
        );
    }
    let save = if t.preparing || t.applying {
        "Saving…"
    } else if squash {
        "Preview squash"
    } else if t.discard {
        "Save instead"
    } else {
        "Save description"
    };
    let save = primary("save-description", save, p, State::prepare);
    let save = if t.loading_source || t.applying || t.preparing {
        save.inert().disabled(true).opacity(0.55)
    } else {
        save
    };
    body.child(
        row()
            .key("editor-actions")
            .center_y()
            .gap(8.)
            .child(label(
                if cfg!(target_os = "macos") {
                    "⌘ Enter"
                } else {
                    "Ctrl Enter"
                },
                12.,
                480.,
                p.dim,
            ))
            .child(spacer())
            .child(button(
                "cancel-editor",
                if t.discard { "Discard" } else { "Cancel" },
                p,
                State::back,
            ))
            .child(save),
    )
}

impl State {
    fn paths(&self) -> Vec<String> {
        let input = self.input.text.as_str();
        let q = input.to_lowercase();
        let mut paths = Vec::new();
        // Make the literal path the selected row, so Enter, arrows and clicks
        // all agree even when only a longer path is in the recent list.
        if std::path::Path::new(input).is_absolute() {
            paths.push(input.to_owned());
        }
        for path in self
            .tabs
            .iter()
            .map(|t| &t.path)
            .chain(self.prefs.recent.iter())
        {
            if path.to_lowercase().contains(&q) && !paths.contains(path) {
                if path == input {
                    paths.insert(0, path.clone());
                } else {
                    paths.push(path.clone());
                }
            }
        }
        paths
    }

    fn commands(&self) -> Vec<(&'static str, &'static str, &'static str)> {
        let q = self.input.text.to_lowercase();
        let tab = self.tab();
        COMMANDS
            .iter()
            .copied()
            .filter(|(id, title, _)| {
                let available = match *id {
                    "resolve" => tab.revision().is_some_and(|r| r.conflict),
                    "file-history" | "restore-files" | "restore-from" => tab.file.is_some(),
                    "file-actions" => !tab.files.is_empty(),
                    "return" => tab.navigation.available(),
                    "last-error" => !tab.last_error.is_empty(),
                    "undo" | "status" | "operations" | "bookmarks" | "git" | "fetch"
                    | "fetch-all" | "switch" | "filter" | "search" | "theme" | "help" => true,
                    _ => tab.revision().is_some(),
                };
                available && title.to_lowercase().contains(&q)
            })
            .collect()
    }

    pub fn choices(&self) -> usize {
        match self.popup {
            Some(Popup::Commands) => self.commands().len(),
            Some(Popup::Switch) => self.paths().len(),
            Some(Popup::Search) if self.tab().resolving => 0,
            Some(Popup::Search) => self.tab().results.revisions.len(),
            Some(Popup::Themes) => theme_count(),
            _ => 0,
        }
    }

    pub fn submit(&mut self) {
        let input = self.input.text.trim().to_owned();
        match self.popup {
            Some(Popup::Themes) => apply_theme(self, self.cursor),
            Some(Popup::Commands) => {
                if let Some((id, _, _)) = self.commands().get(self.cursor) {
                    match *id {
                        "search" => self.popup(Popup::Search),
                        "filter" => self.popup(Popup::Filter),
                        "switch" => self.popup(Popup::Switch),
                        "help" => self.popup(Popup::Help),
                        _ => self.begin(id),
                    }
                }
            }
            Some(Popup::Switch) => {
                let path = self
                    .paths()
                    .get(self.cursor)
                    .cloned()
                    .unwrap_or_else(|| self.input.text.clone());
                self.open(path);
            }
            Some(Popup::Search) => {
                self.search_hits();
                if self.tab().searching || self.tab().resolving {
                    self.submit_when_ready = true;
                    return;
                }
                if let Some(rev) = self.tab().results.revisions.get(self.cursor).cloned() {
                    self.file_focus = false;
                    let browsing = self.tab().page == Page::Browse;
                    self.tab_mut().jump(&rev);
                    if browsing {
                        self.tab_mut().accept_search(input);
                    }
                    self.dismiss();
                }
            }
            Some(Popup::Filter) => {
                self.error = None;
                self.tab_mut().load(input, 200);
            }
            _ => self.dismiss(),
        }
    }
}

fn picker(s: &State, p: Palette, dark: bool, mode: Popup, height: f32) -> El {
    let (title, placeholder) = match mode {
        Popup::Commands => ("Actions", "Search actions…"),
        Popup::Switch => (
            "Open or switch repository",
            "Search workspaces or enter a full path…",
        ),
        Popup::Search if s.tab().page == Page::Target => (
            "Find a destination",
            "Search all revisions or enter a revset…",
        ),
        Popup::Search => ("Find revision", "Description, bookmark, author or ID…"),
        Popup::Filter => return crate::revsets::view(s, p, dark, height),
        Popup::Help => return help(s, p, height),
        Popup::Themes => return themes(s, p),
    };
    let mut body = panel(title, p).child(
        TextInput::new(&s.input)
            .width(None)
            .height(36.)
            .label(title)
            .placeholder(placeholder)
            .leading_icon(&icons::MAGNIFYING_GLASS)
            .on_edit(|s: &mut State| &mut s.input)
            .on_change(|s: &mut State, _| {
                s.cursor = 0;
                s.error = None;
            })
            .on_submit(|s: &mut State, _| s.submit())
            .build(rune_theme_opencode::kit(dark))
            .key("query"),
    );
    if mode == Popup::Search && s.tab().page == Page::Target {
        use crate::navigation::Resolution;
        let tab = s.tab();
        let message = match tab.resolution.as_ref() {
            Some(Resolution::One { revision })
                if tab
                    .draft
                    .as_ref()
                    .is_some_and(|d| d.id == revision.commit_id) =>
            {
                "That revision is the source.".into()
            }
            Some(Resolution::One { revision }) => {
                format!("Revset → {}  {}", revision.short(), revision.title())
            }
            Some(Resolution::Several { count, more }) => format!(
                "Revset matches {count}{} revisions. Choose one.",
                if *more { "+" } else { "" }
            ),
            Some(Resolution::None { message }) if s.choices() == 0 && !tab.searching => {
                message.clone()
            }
            _ if tab.resolving => "Resolving revision…".into(),
            _ => String::new(),
        };
        if !message.is_empty() {
            body = body.child(
                label(&message, 12., 500., p.muted)
                    .key("resolution")
                    .truncate()
                    .help(&message),
            );
        }
    }
    let count = s.choices();
    let row_h = if mode == Popup::Switch { 48. } else { 36. };
    let mut list = col().key("choices").role("listbox");
    if count > 0 {
        let rows = col()
            .key("options")
            .growth(GrowthSpec::default())
            .virtual_rows(
                count,
                row_h,
                |_: &State, i| format!("choice-{i}").into(),
                move |s: &State, i| choice(s, p, mode, i),
            )
            .virtual_rows_version(count)
            .reveal_selected(true)
            .virtual_selected_row(Some(&format!("choice-{}", s.cursor)));
        list = list
            .h((count as f32 * row_h).min((height - 250.).min(440.)))
            .scroll(ScrollSpec::default())
            .child(rows)
            .scroll_bar(rune_theme_opencode::kit(dark));
    } else {
        let message = if mode == Popup::Switch {
            "Enter a workspace path or choose a folder."
        } else if mode == Popup::Search && (s.tab().searching || s.tab().resolving) {
            "Searching history…"
        } else if mode == Popup::Search {
            s.tab().search_error.as_deref().unwrap_or("No matches")
        } else {
            "No matches"
        };
        list = list.child(
            label(message, 13., 480., p.muted)
                .truncate()
                .help_when_truncated(message),
        );
    }
    body = body.child(list).child(rule(p));
    let mut bottom = row()
        .center_y()
        .gap(12.)
        .child(label(
            "↑ ↓  Select      Enter  Open      Esc  Cancel",
            12.,
            500.,
            p.dim,
        ))
        .child(spacer());
    if mode == Popup::Switch {
        bottom = bottom.child(open_folder(p))
    } else if mode == Popup::Search && count > 0 && s.tab().results.has_more {
        bottom = bottom.child(label(
            &format!("First {count} · Refine search for more"),
            12.,
            500.,
            p.muted,
        ));
    } else if count > 0 {
        bottom = bottom.child(mono(&format!("{} / {count}", s.cursor + 1), 12., p.muted))
    }
    body.child(bottom)
}

fn choice(s: &State, p: Palette, mode: Popup, i: usize) -> El {
    let active = i == s.cursor;
    let item = row()
        .role("option")
        .a11y_selected(active)
        .w_full()
        .px(10.)
        .h(36.)
        .center_y()
        .gap(12.)
        .radius(6.)
        .cursor(Cursor::Pointer)
        .hover_fill(p.hover)
        .fill(if active { p.selected } else { p.panel })
        .on_press(move |s: &mut State| {
            s.cursor = i;
            s.submit()
        });
    match mode {
        Popup::Switch => path_row(&s.paths()[i], active, p),
        Popup::Commands => {
            let (id, title, key) = s.commands()[i];
            let hint = s.shortcut(id, key);
            item.label(title)
                .child(label(title, 13., 540., p.text))
                .child(spacer())
                .child(mono(&hint, 12., p.muted))
        }
        _ => {
            let r = &s.tab().results.revisions[i];
            item.child(mono(r.short(), 12., p.accent))
                .child(
                    label(r.title(), 13., 520., p.text)
                        .grow(1.)
                        .min_w(0.)
                        .truncate(),
                )
                .child(
                    label(&r.bookmarks, 11.5, 530., p.muted)
                        .max_w(110.)
                        .truncate(),
                )
        }
    }
}

fn help(s: &State, p: Palette, height: f32) -> El {
    let mut body = col()
        .key("help-list")
        .max_h((height - 190.).min(585.))
        .gap(10.)
        .scroll(ScrollSpec::default());
    for error in s.bindings.error.iter().chain(&s.prefs.error) {
        body = body.child(label(error, 12., 500., p.danger).wrap());
    }
    for (title, key) in [
        ("Navigate revisions", "↑ ↓"),
        ("Inspect files · return to graph", "→  ·  ←"),
        ("Save description · apply review", "Mod Enter"),
        (
            "Open folder · switch · close tab",
            "Mod O  ·  Mod K  ·  Mod W",
        ),
        ("Scroll diff", "PgUp / PgDn"),
        ("Refresh · step back", "Mod R  ·  Esc"),
    ] {
        body = body.child(
            row()
                .center_y()
                .child(label(title, 13., 490., p.text))
                .child(spacer())
                .child(mono(key, 12.5, p.accent)),
        );
    }
    for (scope, actions) in [
        (
            "revisions",
            &[
                ("actions", "Actions"),
                ("diff", "Expand inspector"),
                ("toggle-preview", "Show or hide inspector"),
                ("preview-up", "Scroll diff up one line"),
                ("preview-down", "Scroll diff down one line"),
                ("preview-half-up", "Scroll diff up half a page"),
                ("preview-half-down", "Scroll diff down half a page"),
                ("working-copy", "Working copy"),
                ("parent", "Parent"),
                ("child", "Child"),
                ("next-match", "Next match"),
                ("previous-match", "Previous match"),
            ][..],
        ),
        (
            "files",
            &[
                ("select-file", "Toggle selected file"),
                ("clear-selection", "Clear file selection"),
                ("filter-files", "Filter paths"),
                ("file-actions", "File actions"),
                ("file-history", "File history"),
                ("restore-files", "Restore from parent"),
            ][..],
        ),
        (
            "destination",
            &[
                ("rebase-scope", "Include descendants"),
                ("rebase-target", "Cycle rebase target"),
            ][..],
        ),
    ] {
        body = body.child(rule(p));
        for (id, title) in actions {
            let hint = s.bindings.hint(scope, id);
            if !hint.is_empty() {
                body = body.child(
                    row()
                        .center_y()
                        .child(label(title, 13., 490., p.text))
                        .child(spacer())
                        .child(mono(&hint, 12.5, p.accent)),
                );
            }
        }
    }
    body = body.child(rule(p));
    for (id, title, key) in COMMANDS {
        if matches!(*id, "file-actions" | "file-history" | "restore-files") {
            continue;
        }
        let hint = s.shortcut(id, key);
        if !hint.is_empty() {
            body = body.child(
                row()
                    .center_y()
                    .child(label(title, 13., 490., p.text))
                    .child(spacer())
                    .child(mono(&hint, 12.5, p.accent)),
            );
        }
    }
    panel("Keyboard shortcuts", p)
        .child(body)
        .child(rule(p))
        .child(label(
            "Mod: Command on macOS, Control on Windows and Linux.",
            12.,
            450.,
            p.muted,
        ))
}

pub fn overlay(s: &State, dark: bool, p: Palette, height: f32) -> Option<El> {
    if let Some(mode) = s.popup {
        return Some(picker(s, p, dark, mode, height));
    }
    if !s.tabs.is_empty() && s.tab().page == Page::Files {
        return Some(crate::files::overlay(s, dark, p, height));
    }
    if !s.tabs.is_empty() && matches!(s.tab().page, Page::Describe | Page::Squash) {
        return Some(editor(s, p, dark));
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Tab;

    #[test]
    fn absolute_input_is_a_choice_even_when_only_a_longer_path_is_known() {
        let mut s = State::default();
        let path = if cfg!(windows) {
            r"C:\work\repo"
        } else {
            "/work/repo"
        };
        let longer = format!("{path}-old");
        s.prefs.recent.push(longer.clone());
        s.popup(Popup::Switch);
        s.input.text = path.into();
        assert_eq!(s.paths(), [path, &longer]);

        // Both paths now have tabs; an exact match still wins by default.
        for p in [&longer[..], path] {
            let mut tab = Tab::default();
            tab.path = p.into();
            tab.snapshot.root = p.into();
            s.tabs.push(tab);
        }
        assert_eq!(s.paths(), [path, &longer]);
        s.submit();
        assert_eq!(s.tab().path, path);
        s.popup(Popup::Switch);
        s.input.text = path.into();
        s.cursor = 1;
        s.submit();
        assert_eq!(s.tab().path, longer);
        s.popup(Popup::Switch);
        s.input.text = format!("{path} ");
        assert_eq!(s.paths(), [format!("{path} ")]);
    }

    #[test]
    fn exact_relative_path_precedes_substrings_but_partial_queries_keep_recent_order() {
        let mut s = State::default();
        s.prefs.recent = vec!["repo-old".into(), "repo".into()];
        s.input.text = "repo".into();
        assert_eq!(s.paths(), ["repo", "repo-old"]);
        s.input.text = "REP".into();
        assert_eq!(s.paths(), ["repo-old", "repo"]);
    }
}
