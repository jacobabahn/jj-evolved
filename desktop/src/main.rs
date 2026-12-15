#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

mod bindings;
mod bridge;
mod chrome;
mod dialogs;
mod files;
mod graph;
mod inspector;
mod keys;
mod lanes;
mod model;
mod navigation;
mod prefs;
mod refs;
mod review;
mod revsets;
mod style;
#[cfg(test)]
mod tests;
mod timeline;
mod workspace;

use prefs::Prefs;
use rune::{App, AppSpec, TextEdit, Tx, Waker};
use std::{path::Path, time::Duration};
use workspace::{Page, Tab};

#[derive(Clone, Copy, PartialEq)]
enum Popup {
    Switch,
    Commands,
    Search,
    Filter,
    Help,
    Themes,
}

#[derive(Default)]
struct State {
    wake: Option<Waker>,
    tabs: Vec<Tab>,
    active: usize,
    unfocused: bool,
    prefs: Prefs,
    bindings: bindings::Bindings,
    expanded: bool,
    popup: Option<Popup>,
    input: TextEdit,
    cursor: usize,
    focus_input: bool,
    error: Option<String>,
    file_focus: bool,
    resolved_text: Option<String>,
    submit_when_ready: bool,
}

fn name(path: &str) -> &str {
    Path::new(path)
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or(path)
}

impl State {
    fn setup(&mut self, wake: Waker) {
        self.wake = Some(wake);
        self.prefs = Prefs::load();
        self.bindings = bindings::Bindings::load();
        self.error = self
            .prefs
            .error
            .clone()
            .or_else(|| self.bindings.error.clone());
        let mut args = rune::extra_args().iter();
        while let Some(arg) = args.next() {
            if arg == "--repo" {
                if let Some(path) = args.next() {
                    self.open(path.clone());
                }
            } else if !arg.starts_with('-') {
                self.open(arg.clone());
            }
        }
    }

    fn tab(&self) -> &Tab {
        &self.tabs[self.active]
    }
    fn tab_mut(&mut self) -> &mut Tab {
        &mut self.tabs[self.active]
    }

    fn open(&mut self, path: String) {
        if path.trim().is_empty() {
            return;
        }
        if let Some(index) = self.tabs.iter().position(|t| t.path == path) {
            self.switch(index);
            if self.tab().snapshot.root.is_empty() {
                self.tab_mut().refresh();
            }
            return;
        }
        let mut tab = Tab::open(path, self.wake.clone().unwrap());
        tab.ratio = self.prefs.ratio.unwrap_or(0.42);
        self.tabs.push(tab);
        self.switch(self.tabs.len() - 1);
    }

    fn switch(&mut self, index: usize) {
        if let Some(t) = self.tabs.get_mut(self.active) {
            graph::cancel_drag(t);
        }
        self.dismiss();
        self.expanded = false;
        self.file_focus = false;
        self.active = index;
        if !self.tabs.is_empty() {
            self.file_focus = self.tab().file.is_some();
            let tab = self.tab_mut();
            tab.refresh_on_focus = true;
            tab.reveal = true;
            tab.focus_editor = matches!(tab.page, Page::Describe | Page::Squash);
        }
    }

    fn close(&mut self, index: usize) {
        let tab = &self.tabs[index];
        if tab.applying || tab.preparing || tab.page != Page::Browse {
            self.switch(index);
            self.tab_mut().explain_pending();
            return;
        }
        self.tabs.remove(index);
        self.switch(
            (self.active - usize::from(index < self.active)).min(self.tabs.len().saturating_sub(1)),
        );
    }

    // jj root resolves subdirectories and symlinks off the UI thread. Only
    // discard a just-opened tab, never a live editor or pending review.
    fn reuse_workspace(&mut self, opened: usize) {
        let root = &self.tabs[opened].snapshot.root;
        let Some((existing, _)) = self
            .tabs
            .iter()
            .enumerate()
            .find(|(i, tab)| *i != opened && &tab.snapshot.root == root)
        else {
            return;
        };
        self.tabs.remove(opened);
        if self.active == opened {
            self.switch(existing - usize::from(existing > opened));
        } else if self.active > opened {
            self.active -= 1;
        }
    }

    // The native window and macOS application menu can close all tabs at once.
    // Bring the affected editor or pending write forward before closing.
    fn can_exit(&mut self) -> bool {
        if let Some(i) = self.tabs.iter().position(|t| {
            t.applying
                || (t.preparing
                    && (t.draft.as_ref().is_some_and(model::Draft::network)
                        || matches!(t.page, Page::Describe | Page::Browse)))
        }) {
            self.switch(i);
            if self.tab().external_running {
                self.tab_mut().explain_pending();
            } else {
                self.stop_network();
            }
            return false;
        }
        if let Some(i) = self.tabs.iter().position(Tab::unsaved_description) {
            self.switch(i);
            if self.tab().page == Page::Review {
                self.back();
            }
            self.tab_mut().confirm_discard();
            return false;
        }
        true
    }

    fn folder(&mut self, tx: &mut Tx) {
        tx.open_folder(
            rune::FileDialogOptions::new(),
            |s: &mut State, result, _| match result {
                Ok(Some(path)) => s.open(path.to_string_lossy().into_owned()),
                Err(e) => s.error = Some(e.to_string()),
                _ => {}
            },
        );
    }

    fn popup(&mut self, mode: Popup) {
        if matches!(mode, Popup::Filter | Popup::Search) && !self.tab().can_act() {
            return;
        }
        self.bindings.cancel();
        self.input = TextEdit::default();
        self.cursor = 0;
        self.popup = Some(mode);
        self.error = None;
        self.focus_input = !matches!(mode, Popup::Help | Popup::Themes);
        self.resolved_text = None;
        self.submit_when_ready = false;
        if mode == Popup::Filter {
            self.input = TextEdit::new(self.tab().snapshot.revset.clone());
            self.input.anchor = 0;
            revsets::open(self);
        } else if mode == Popup::Themes {
            self.cursor = style::theme_index(self);
        } else if mode == Popup::Search {
            self.search_hits();
        }
    }

    fn dismiss(&mut self) {
        self.bindings.cancel();
        if self.popup == Some(Popup::Search)
            && !self.tabs.is_empty()
            && self.active < self.tabs.len()
        {
            self.tab_mut().dismiss_search();
        }
        self.submit_when_ready = false;
        self.popup = None;
        self.focus_input = false;
        self.error = None;
    }

    fn actions(&mut self) {
        if self.tab().page == Page::Browse {
            self.popup(Popup::Commands)
        }
    }

    fn select(&mut self, index: usize) {
        self.file_focus = false;
        self.tab_mut().select(index);
    }

    fn select_file(&mut self, index: Option<usize>) {
        self.tab_mut().hide_preview = false;
        self.file_focus = index.is_some() && self.tab().page == Page::Browse;
        self.tab_mut().select_file(index);
    }

    fn stop_network(&mut self) {
        self.tab_mut().stop_network();
    }

    fn stop_external(&mut self) {
        self.tab_mut().stop_external();
    }

    fn load_more(&mut self) {
        let tab = self.tab_mut();
        if tab.snapshot.has_more && !tab.loading && tab.page == Page::Browse {
            tab.load(tab.snapshot.revset.clone(), tab.limit + 200);
        }
    }

    fn begin(&mut self, kind: &str) {
        self.dismiss();
        if !self.tab().can_act() || self.tab().page != Page::Browse {
            return;
        }
        self.expanded = false;
        self.tab_mut().hide_preview = false;
        match kind {
            "operations" | "status" | "last-error" | "evolution" => {
                return timeline::open(self.tab_mut(), kind);
            }
            "bookmarks" | "bookmark-set" | "git" | "publish" | "fetch" | "fetch-all" | "sync" => {
                return refs::open(self.tab_mut(), kind);
            }
            "split" | "absorb" | "restore-files" | "restore-from" | "file-history"
            | "file-actions" | "external-split" | "external-squash" | "filter-files" => {
                if kind == "file-actions" && !self.file_focus && !self.tab().files.is_empty() {
                    self.select_file(Some(0));
                }
                return files::open(self, kind);
            }
            "squash" if self.file_focus => return files::open(self, kind),
            "resolve" | "hunk" | "describe-external" => {
                return self.tab_mut().external(
                    if kind == "describe-external" {
                        "describe"
                    } else {
                        kind
                    },
                    Vec::new(),
                    String::new(),
                );
            }
            "return" => return self.tab_mut().go_back(),
            "theme" => return self.popup(Popup::Themes),
            _ => {}
        }
        self.file_focus = false;
        self.tab_mut().begin(kind);
    }

    fn prepare(&mut self) {
        self.tab_mut().prepare()
    }
    fn apply(&mut self) {
        self.tab_mut().apply()
    }
    fn back(&mut self) {
        if self.popup.is_some() {
            self.dismiss()
        } else if !self.tabs.is_empty() {
            self.tab_mut().back()
        }
    }

    fn choose(&mut self) {
        let tab = self.tab_mut();
        if let Some(rev) = tab.revision().cloned() {
            tab.choose(rev)
        }
    }

    fn window_focus(&mut self, focused: bool, _tx: &mut Tx) {
        self.unfocused = !focused;
        if focused && !self.tabs.is_empty() {
            self.tab_mut().refresh_on_focus = true;
        } else if !focused {
            self.bindings.cancel();
        }
    }

    fn poll(&mut self, _now: f64, tx: &mut Tx) -> bool {
        let mut dirty = false;
        let mut filter_finished = false;
        let mut opened = Vec::new();
        for (i, tab) in self.tabs.iter_mut().enumerate() {
            let was_loading = tab.loading;
            let epoch = tab.epoch;
            dirty |= tab.drain();
            if i == self.active && epoch != tab.epoch && tab.file.is_none() {
                self.file_focus = false;
            }
            if i == self.active && was_loading && !tab.loading {
                filter_finished = self.popup == Some(Popup::Filter);
            }
            if i == self.active {
                if tab.focus_file && !tab.diff_loading {
                    self.file_focus = tab.file.is_some();
                    tab.focus_file = false;
                } else if (tab.file.is_none() && !tab.diff_loading) || tab.page == Page::Target {
                    self.file_focus = false;
                }
            }
            if was_loading && !tab.loading && tab.error.is_none() {
                if epoch == 0 && !tab.snapshot.root.is_empty() {
                    opened.push(i);
                }
                self.prefs.remember(&tab.path);
            }
        }
        for i in opened.into_iter().rev() {
            self.reuse_workspace(i);
        }
        if filter_finished {
            if self.tab().error.is_none() {
                revsets::remember(self);
                self.tab_mut().navigation = Default::default();
                self.dismiss()
            } else {
                self.error = self.tab_mut().error.take();
                self.focus_input = true;
            }
        }
        if self.focus_input {
            self.focus_input = false;
            tx.focus_when_shown("query", false);
            dirty = true;
        }
        if !self.tabs.is_empty() {
            // Always drain in-flight replies above, even while backgrounded.
            // A focus event resumes snapshots and the polling timer.
            if !self.unfocused && self.popup.is_none() {
                self.tab_mut().check_changes();
                tx.wake_after(Duration::from_secs(2));
            }
            if self.popup == Some(Popup::Search) {
                dirty |= self.search_hits();
                if self.submit_when_ready && !self.tab().searching && !self.tab().resolving {
                    self.submit_when_ready = false;
                    self.submit();
                    dirty = true;
                }
            }
            let t = self.tab_mut();
            if let Some(key) = t.focus_field.take() {
                tx.focus_when_shown(key, false);
                dirty = true;
            }
            if t.focus_editor {
                tx.focus_when_shown("description", false);
                t.focus_editor = false;
            }
            if t.reveal && !t.loading && !t.snapshot.revisions.is_empty() {
                graph::reveal(tx, t.selected);
                t.reveal = false;
            }
        }
        if dirty {
            tx.instant();
        }
        dirty
    }
}

fn app() -> App<State> {
    App::new(AppSpec {
        fonts: rune_theme_opencode::FONTS,
        families: rune_theme_opencode::FAMILIES,
        min_size: Some((920., 600.)),
        setup: Some(State::setup),
        poll: Some(State::poll),
        ..AppSpec::new("jj-evolved", (1360., 860.), State::default, chrome::view)
    })
    // Match the Linux desktop entry even when the AppImage launches as AppRun.
    .app_id("jj-evolved-desktop")
    .chrome(chrome::WINDOW)
    .on_key_capture(keys::handle)
    .on_close_request(|s, _| {
        if s.can_exit() {
            rune::CloseResponse::Close
        } else {
            rune::CloseResponse::Defer
        }
    })
    .on_quit_request(|s, _| {
        if s.can_exit() {
            rune::QuitResponse::Quit
        } else {
            rune::QuitResponse::Defer
        }
    })
    .on_focus(State::window_focus)
    .settle_ready(Duration::from_secs(15), |s| !s.tabs.iter().any(Tab::busy))
}

fn main() {
    app().run();
}
