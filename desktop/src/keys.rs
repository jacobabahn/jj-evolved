use crate::{Page, Popup, State, files, graph, inspector, refs, revsets, timeline};
use rune::{Key, KeyEvent, Tx};

impl State {
    pub fn toggle_scope(&mut self) {
        if let Some(d) = self.tab_mut().draft.as_mut().filter(|d| d.kind == "rebase") {
            d.descendants = !d.descendants;
        }
    }
    pub fn toggle_preview(&mut self) {
        self.expanded = false;
        let t = self.tab_mut();
        t.hide_preview = !t.hide_preview;
        t.reveal = true;
    }
    pub fn shortcut(&self, id: &str, fallback: &str) -> String {
        if id == "return" {
            return "Alt ←".into();
        }
        if matches!(id, "fetch" | "fetch-all" | "sync" | "publish") {
            let direct = self.bindings.hint("revisions", id);
            if !direct.is_empty() {
                return direct;
            }
            let git = self.bindings.hint("revisions", "git");
            return if git.is_empty() {
                git
            } else {
                format!("{git} {}", fallback.trim_start_matches("g "))
            };
        }
        let (scope, key) = match id {
            "bookmark-set" => ("revisions", "set-bookmark"),
            "file-actions" | "file-history" | "restore-files" => ("files", id),
            _ => ("revisions", id),
        };
        let label = self.bindings.hint(scope, key);
        if label.is_empty() && matches!(id, "switch" | "describe" | "last-error") {
            fallback.into()
        } else {
            label
        }
    }
    pub fn cycle_target(&mut self) {
        let t = self.tab_mut();
        let Some(d) = t.draft.as_mut().filter(|d| d.kind == "rebase") else {
            return;
        };
        d.target = match d.target.as_str() {
            "onto" => "before",
            "before" => "after",
            "after" => "between",
            _ => "onto",
        }
        .into();
        d.destination.clear();
        d.insert_before.clear();
        t.destination = None;
        t.error = None;
    }

    pub fn clear_search(&mut self) {
        self.tab_mut().matches.clear();
        self.tab_mut().query.clear();
    }

    pub fn working_copy(&mut self) {
        if let Some(i) = self
            .tab()
            .snapshot
            .revisions
            .iter()
            .position(|r| r.working_copy)
        {
            self.tab_mut().remember_position();
            self.select(i);
        } else {
            self.tab_mut().focus_working_copy();
        }
    }

    fn relative(&mut self, parent: bool) {
        let Some(rev) = self.tab().revision() else {
            return;
        };
        if let Some(i) = self.tab().snapshot.revisions.iter().position(|r| {
            if parent {
                rev.parents.contains(&r.commit_id)
            } else {
                r.parents.contains(&rev.commit_id)
            }
        }) {
            self.tab_mut().remember_position();
            self.select(i)
        } else {
            let expr = format!(
                "{}({})",
                if parent { "parents" } else { "children" },
                rev.commit_id
            );
            self.tab_mut().context(&expr);
        }
    }

    fn navigate(&mut self, step: isize) {
        let t = self.tab();
        if self.file_focus {
            files::navigate(self, step)
        } else {
            let i = t
                .selected
                .saturating_add_signed(step)
                .min(t.snapshot.revisions.len().saturating_sub(1));
            if i != t.selected {
                self.select(i)
            }
        }
    }

    fn next_match(&mut self, forward: bool) {
        let t = self.tab();
        let n = t.matches.len();
        if t.query.is_empty() || n == 0 {
            return;
        }
        let current = t
            .revision()
            .and_then(|rev| t.matches.iter().position(|id| *id == rev.commit_id));
        let next = match (current, forward) {
            (Some(i), true) => (i + 1) % n,
            (Some(i), false) => (i + n - 1) % n,
            (None, true) => 0,
            (None, false) => n - 1,
        };
        let id = t.matches[next].clone();
        self.tab_mut().jump_match(&id);
    }
}

pub fn handle(s: &mut State, e: &KeyEvent, tx: &mut Tx) -> bool {
    let key = &e.key;
    if let Some(mode) = s.popup {
        if mode == Popup::Filter && revsets::key(s, e, tx) {
            return true;
        }
        if mode == Popup::Help && matches!(key, Key::PageDown | Key::PageUp | Key::Down | Key::Up) {
            tx.scroll_page(
                "help-list",
                if matches!(key, Key::PageUp | Key::Up) {
                    -1
                } else {
                    1
                },
            );
            return true;
        }
        match key {
            Key::Escape => s.dismiss(),
            Key::Enter if !tx.key_repeat() => s.submit(),
            Key::Down | Key::Up if mode != Popup::Filter => {
                let n = s.choices();
                if n > 0 {
                    s.cursor = (s.cursor + if *key == Key::Down { 1 } else { n - 1 }) % n;
                }
            }
            _ => return false,
        }
        return true;
    }
    let page = s.tabs.get(s.active).map(|t| t.page).unwrap_or_default();
    match page {
        Page::Files => return files::key(s, e, tx),
        Page::Refs => return refs::key(s, e, tx),
        Page::Timeline => return timeline::key(s, e, tx),
        _ => {}
    }
    if matches!(page, Page::Describe | Page::Squash) {
        match s.bindings.action("prompt", e).as_deref() {
            Some("save-description") => {
                s.prepare();
                return true;
            }
            Some("pending" | "ignore") => return true,
            _ => {}
        }
        match key {
            Key::Escape if !tx.key_repeat() => s.back(),
            Key::Command('s' | 'd') => s.prepare(),
            Key::Enter if e.mods.primary() => s.prepare(),
            _ => return false,
        }
        return true;
    }
    if !s.tabs.is_empty() && s.tab().applying && !s.tab().external_running {
        if *key == Key::Escape {
            s.stop_network();
        }
        return true;
    }
    if page == Page::Review {
        return match key {
            Key::Escape => {
                if !tx.key_repeat() {
                    if s.tab().preparing
                        && s.tab()
                            .draft
                            .as_ref()
                            .is_some_and(crate::model::Draft::network)
                    {
                        s.stop_network();
                    } else {
                        s.back()
                    }
                }
                true
            }
            Key::Enter if e.mods.primary() => {
                if !tx.key_repeat() {
                    s.apply()
                }
                true
            }
            _ => false,
        };
    }
    if page == Page::Browse {
        match key {
            Key::Command('o') => {
                s.folder(tx);
                return true;
            }
            Key::Left if e.mods.alt && !s.tabs.is_empty() => {
                s.tab_mut().go_back();
                return true;
            }
            Key::Command('k' | 't') => {
                s.popup(Popup::Switch);
                return true;
            }
            Key::Command('w') if !s.tabs.is_empty() => {
                s.close(s.active);
                return true;
            }
            Key::Tab if e.mods.ctrl && !s.tabs.is_empty() => {
                let n = s.tabs.len();
                s.switch((s.active + if e.mods.shift { n - 1 } else { 1 }) % n);
                return true;
            }
            _ => {}
        }
    }
    if s.tabs.is_empty() {
        return false;
    }
    if s.tab().external_running {
        if *key == Key::Escape && !tx.key_repeat() {
            s.stop_external();
        }
        return true;
    }
    if s.tab().snapshot.root.is_empty() {
        if *key == Key::Command('r') {
            s.tab_mut().refresh();
            return true;
        }
        return false;
    }
    if *key == Key::Escape && graph::cancel_drag(s.tab_mut()) {
        return true;
    }
    if tx.focus_within("files-resize") && matches!(key, Key::Up | Key::Down) {
        return false;
    }
    if tx.focus_within("diff") {
        if inspector::key(s, e, tx) {
            return true;
        }
        if *key == Key::Escape {
            tx.blur();
            return true;
        }
    }
    let scope = if page == Page::Target {
        "destination"
    } else if s.file_focus {
        "files"
    } else {
        "revisions"
    };
    if let Some(action) = s.bindings.action(scope, e) {
        let action = action.as_str();
        if tx.key_repeat()
            && !matches!(
                action,
                "down"
                    | "up"
                    | "page-up"
                    | "page-down"
                    | "preview-up"
                    | "preview-down"
                    | "preview-half-up"
                    | "preview-half-down"
                    | "next-match"
                    | "previous-match"
            )
        {
            return true;
        }
        if s.file_focus && page == Page::Browse && files::action(s, action) {
            return true;
        }
        match action {
            "pending" | "ignore" => {}
            "down" => s.navigate(1),
            "up" => s.navigate(-1),
            "search" => s.popup(Popup::Search),
            "load-more" => s.load_more(),
            "toggle-preview" => s.toggle_preview(),
            "rebase-scope" => s.toggle_scope(),
            "rebase-target" => s.cycle_target(),
            "page-up" => tx.scroll_page(inspector::DIFF_SCROLL, -1),
            "page-down" => tx.scroll_page(inspector::DIFF_SCROLL, 1),
            "preview-up" | "preview-down" | "preview-half-up" | "preview-half-down" => {
                let direction = if action.ends_with("-up") { -1. } else { 1. };
                s.tab()
                    .inspector
                    .scroll_preview(tx, direction, action.contains("-half-"));
            }
            _ if page == Page::Target => return false,
            "filter" => s.popup(Popup::Filter),
            "help" => s.popup(Popup::Help),
            "actions" => s.actions(),
            "working-copy" => s.working_copy(),
            "parent" | "child" => s.relative(action == "parent"),
            "previous-match" | "next-match" => s.next_match(action == "next-match"),
            "clear-search" => s.clear_search(),
            "diff" => {
                s.tab_mut().hide_preview = false;
                s.expanded = !s.expanded
            }
            "files" | "focus" if !s.tab().files.is_empty() => {
                s.select_file(if s.file_focus { None } else { Some(0) })
            }
            "back" if s.file_focus => s.select_file(None),
            "refresh" => s.tab_mut().refresh(),
            "set-bookmark" => s.begin("bookmark-set"),
            "quit" => {
                if s.can_exit() {
                    tx.quit()
                }
            }
            "new" | "edit" | "describe" | "describe-external" | "rebase" | "squash" | "abandon"
            | "absorb" | "split" | "evolution" | "bookmarks" | "git" | "publish" | "operations"
            | "undo" | "status" | "theme" | "last-error" | "return" => s.begin(action),
            _ => return false,
        }
        return true;
    }
    match key {
        Key::Down => s.navigate(1),
        Key::Up => s.navigate(-1),
        Key::Home => s.navigate(isize::MIN),
        Key::End => s.navigate(isize::MAX),
        Key::Command('f') => s.popup(Popup::Search),
        Key::Escape if page == Page::Target => {
            if !tx.key_repeat() {
                s.back()
            }
        }
        Key::Enter if page == Page::Target => {
            if !tx.key_repeat() {
                s.choose()
            }
        }
        Key::Tab if page == Page::Target => s.toggle_scope(),
        _ if page == Page::Target => return inspector::key(s, e, tx),
        Key::Command('r') => s.tab_mut().refresh(),
        Key::Command('l') => s.load_more(),
        Key::Command('p') => s.actions(),
        Key::Command('e') => s.begin("last-error"),
        Key::Command('z') => s.begin("undo"),
        Key::Escape if s.expanded => s.expanded = false,
        Key::Escape | Key::Left if s.file_focus => {
            if !files::action(s, "back") {
                s.select_file(None)
            }
        }
        Key::Escape => {
            s.clear_search();
            s.tab_mut().error = None;
        }
        Key::Right | Key::Tab if !s.file_focus && !s.tab().files.is_empty() => {
            s.select_file(Some(0))
        }
        Key::Tab if s.file_focus => files::close(s),
        Key::Enter if !tx.key_repeat() && s.bindings.enter_expands() => {
            s.tab_mut().hide_preview = false;
            s.expanded = !s.expanded
        }
        Key::Enter if s.file_focus => s.expanded = !s.expanded,
        Key::Enter if !tx.key_repeat() => s.begin("describe"),
        _ => return inspector::key(s, e, tx),
    }
    true
}
