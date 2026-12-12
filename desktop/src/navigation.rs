//! Per-tab navigation, including the file browser state to restore on Back.
use crate::{Page, State, Tab, files, model::Revision};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Resolution {
    One { revision: Box<Revision> },
    Several { count: usize, more: bool },
    None { message: String },
}

pub struct Position {
    revset: String,
    limit: usize,
    id: String,
    pub browser: files::Browser,
    pub file: Option<String>,
    pub query: String,
}

#[derive(Default)]
pub struct History {
    entries: Vec<Position>,
    pub returning: Option<Position>,
}

impl History {
    pub fn available(&self) -> bool {
        !self.entries.is_empty()
    }

    pub fn load_failed(&mut self) {
        if let Some(entry) = self.returning.take() {
            self.entries.push(entry);
        }
    }
}

impl Tab {
    pub fn remember_position(&mut self) {
        if self.page != Page::Browse || self.loading {
            return;
        }
        let Some(r) = self.revision() else { return };
        let id = r.commit_id.clone();
        let revset = self.snapshot.revset.clone();
        let entries = &mut self.navigation.entries;
        if entries
            .last()
            .is_some_and(|entry| entry.id == id && entry.revset == revset)
        {
            return;
        }
        if entries.len() >= 50 {
            entries.remove(0);
        }
        entries.push(Position {
            revset,
            limit: self.limit,
            id,
            browser: self.browser.clone(),
            file: self.file.map(|i| self.files[i].path.clone()),
            query: self.query.clone(),
        });
    }

    pub fn file_history(&mut self) {
        let Some(path) = self
            .file
            .and_then(|i| self.files.get(i))
            .map(|f| f.path.clone())
        else {
            return;
        };
        if self.page == Page::Files {
            self.leave_page()
        }
        if self.page != Page::Browse || !self.can_act() {
            return;
        }
        self.remember_position();
        // Match JJ's literal fileset syntax, including glob metacharacters.
        let revset = format!("files(root-file:{})", serde_json::to_string(&path).unwrap());
        self.load(revset, 200);
    }

    pub fn go_back(&mut self) {
        if self.page != Page::Browse || !self.can_act() {
            return;
        }
        let Some(entry) = self.navigation.entries.pop() else {
            self.notice = "No earlier location".into();
            return;
        };
        self.wanted = Some(entry.id.clone());
        self.load(entry.revset.clone(), entry.limit);
        self.navigation.returning = Some(entry);
    }

    pub fn context(&mut self, revset: &str) {
        if self.page != Page::Browse || !self.can_act() {
            return;
        }
        self.remember_position();
        self.load(revset.into(), 40);
    }
}

impl State {
    pub fn search_hits(&mut self) -> bool {
        let query = self.input.text.trim().to_owned();
        if self.resolved_text.as_ref() == Some(&query) {
            return false;
        }
        self.resolved_text = Some(query.clone());
        self.submit_when_ready = false;
        self.cursor = 0;
        let t = self.tab_mut();
        t.clear_resolution();
        if t.page == Page::Target && !query.is_empty() {
            t.ask("resolve", "", 0, &query);
        }
        t.search(query, false);
        true
    }
}
