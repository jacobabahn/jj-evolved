//! A tab owns its repository process and all response lifetimes. Never associate
//! a reply with the tab that happens to have focus when the worker wakes us.
use crate::bridge::{Request, Response, Worker};
use crate::inspector::Inspector;
use crate::lanes::Lanes;
use crate::model::{Draft, File, Review, Revision, SearchPage, Snapshot};
use crate::{files, graph, navigation, refs, revsets, timeline};
use rune::{TextEdit, Waker};
use std::collections::HashSet;
use std::time::{Duration, Instant};

#[derive(Default, PartialEq, Clone, Copy)]
pub enum Page {
    #[default]
    Browse,
    Target,
    Describe,
    Squash,
    Review,
    Files,
    Timeline,
    Refs,
}

#[derive(Default)]
struct Pending {
    open: Option<u64>,
    files: Option<u64>,
    source_files: Option<u64>,
    diff: Option<u64>,
    search: Option<u64>,
    poll: Option<u64>,
    mutation: Option<u64>,
    query: Option<u64>,
    resolve: Option<u64>,
    scope: Option<u64>,
}

#[derive(Default)]
pub struct Tab {
    pub path: String,
    worker: Option<Worker>,
    pending: Pending,
    pub snapshot: Snapshot,
    pub browser: files::Browser,
    pub refs: refs::Refs,
    pub drag: graph::Drag,
    pub timeline: timeline::Timeline,
    pub revsets: revsets::Revsets,
    pub scope: HashSet<String>,
    pub navigation: navigation::History,
    pub focus_field: Option<String>,
    pub last_error: String,
    pub query_loading: bool,
    pub stopping: bool,
    pub external_running: bool,
    pub hide_preview: bool,
    pub resolving: bool,
    pub resolution: Option<navigation::Resolution>,
    pub focus_file: bool,
    origin: Page,
    source_browser: Option<(files::Browser, Option<String>)>,
    sync_after_fetch: Option<String>,
    report_after_load: Option<(String, String)>,
    post_fetch: bool,
    pub lanes: Lanes,
    pub selected: usize,
    pub epoch: u64,
    pub loading: bool,
    // Keep the committed search in graph order, separate from a popup that
    // may be cancelled or used to pick a destination in a different revset.
    pub matches: Vec<String>,
    pub more_matches: bool,
    pub query: String,
    pub results: SearchPage,
    pub search_error: Option<String>,
    refreshing_matches: bool,
    pub searching: bool,
    pub limit: usize,
    pub files: Vec<File>,
    pub file: Option<usize>,
    previous_file: Option<String>,
    pub diff_loading: bool,
    pub diff_error: Option<String>,
    pub conflicts: bool,
    pub inspector: Inspector,
    pub draft: Option<Draft>,
    pub page: Page,
    pub description: TextEdit,
    pub source_files: Vec<File>,
    pub loading_source: bool,
    pub destination: Option<Revision>,
    pub review: Option<Review>,
    pub review_details: bool,
    pub applying: bool,
    pub preparing: bool,
    pub error: Option<String>,
    pub notice: String,
    pub reveal: bool,
    pub ratio: f32,
    pub discard: bool,
    pub focus_editor: bool,
    pub refresh_on_focus: bool,
    last_poll: Option<Instant>,
    last_snapshot: Option<Instant>,
    pub(super) wanted: Option<String>,
    after_write: bool,
    focus_working_copy: bool,
}

impl Tab {
    pub fn open(path: String, wake: Waker) -> Self {
        let mut tab = Self {
            worker: Some(Worker::start(wake)),
            path,
            ratio: 0.42,
            focus_working_copy: true,
            ..Default::default()
        };
        tab.load(String::new(), 200);
        tab
    }

    pub fn revision(&self) -> Option<&Revision> {
        self.snapshot.revisions.get(self.selected)
    }

    pub fn busy(&self) -> bool {
        self.loading
            || self.applying
            || self.preparing
            || self.diff_loading
            || self.pending.files.is_some()
            || self.searching
            || self.loading_source
            || self.query_loading
            || self.resolving
            || self.pending.scope.is_some()
    }

    fn send(&mut self, request: Request) -> u64 {
        self.worker.as_mut().expect("open workspace").send(request)
    }

    pub fn ask(&mut self, kind: &str, id: &str, limit: usize, text: &str) {
        self.pending.poll = None;
        let ticket = self.send(Request::Query {
            kind: kind.into(),
            id: id.into(),
            limit,
            text: text.into(),
        });
        match kind {
            "scope" => self.pending.scope = Some(ticket),
            "resolve" => {
                self.resolving = true;
                self.resolution = None;
                self.pending.resolve = Some(ticket);
            }
            _ => {
                self.query_loading = true;
                self.pending.query = Some(ticket);
            }
        }
    }

    pub fn focus_working_copy(&mut self) {
        if self.can_act() && self.page == Page::Browse {
            self.focus_working_copy = true;
            self.context("@ | parents(@) | children(@)");
        }
    }

    pub fn clear_resolution(&mut self) {
        self.resolving = false;
        self.resolution = None;
        self.pending.resolve = None;
    }

    fn clear_query(&mut self) {
        self.pending.query = None;
        self.query_loading = false;
        self.focus_field = None;
        self.pending.poll = None;
        self.clear_resolution();
    }

    pub fn leave_page(&mut self) {
        self.clear_query();
        self.page = Page::Browse;
        self.error = None;
        self.draft = None;
        self.review = None;
        self.reveal = true;
        self.refresh_on_focus = true;
    }

    fn receive(&mut self, kind: &str, value: serde_json::Value) {
        match kind {
            "symbols" => revsets::receive(self, value),
            "scope" => match serde_json::from_value(value) {
                Ok(scope) => self.scope = scope,
                Err(e) => self.error = Some(e.to_string()),
            },
            "resolve" => {
                self.resolution = Some(serde_json::from_value(value).unwrap_or_else(|e| {
                    navigation::Resolution::None {
                        message: e.to_string(),
                    }
                }));
                self.prioritize_resolution();
            }
            "trunk" if self.post_fetch => {
                self.post_fetch = false;
                if let (Some(source), Some(destination)) =
                    (value["source"].as_str(), value["destination"].as_str())
                {
                    self.start_review(Draft {
                        kind: "rebase".into(),
                        id: source.into(),
                        destination: destination.into(),
                        target: "onto".into(),
                        descendants: true,
                        sync: true,
                        ..Default::default()
                    });
                } else {
                    let message = value["reason"].as_str().unwrap_or("No rebase available.");
                    timeline::report(self, "Sync with trunk", message);
                }
            }
            "remotes" | "trunk" if self.page == Page::Refs => refs::receive(self, kind, value),
            _ if self.page == Page::Timeline => timeline::receive(self, kind, value),
            _ => {}
        }
    }

    pub fn load(&mut self, revset: String, limit: usize) {
        if self.preparing
            || self.applying
            || self.page != Page::Browse
            || self.loading
            || self.post_fetch
        {
            return;
        }
        self.error = None;
        self.clear_query();
        self.loading = true;
        self.pending.poll = None;
        self.pending.search = None;
        self.searching = false;
        let pin = self.wanted.clone().or_else(|| {
            if revset == self.snapshot.revset
                && self.selected >= self.limit
                && !self.focus_working_copy
            {
                self.revision().map(|r| r.commit_id.clone())
            } else {
                None
            }
        });
        self.pending.open = Some(self.send(Request::Open {
            path: self.path.clone(),
            limit,
            revset,
            pin,
        }));
    }

    pub fn refresh(&mut self) {
        if self.page == Page::Browse && !self.applying && !self.loading {
            self.refresh_on_focus = false;
            self.load(self.snapshot.revset.clone(), self.limit.max(200));
        }
    }

    pub fn check_changes(&mut self) {
        if self.page != Page::Browse
            || self.loading
            || self.applying
            || self.preparing
            || self.pending.poll.is_some()
            || self.snapshot.root.is_empty()
            || self.query_loading
            || graph::dragging(self)
        {
            return;
        }
        let due = |then: Option<Instant>, secs| {
            then.is_none_or(|t| t.elapsed() >= Duration::from_secs(secs))
        };
        if self.refresh_on_focus || due(self.last_poll, 2) {
            let snapshot = self.refresh_on_focus || due(self.last_snapshot, 30);
            self.refresh_on_focus = false;
            self.last_poll = Some(Instant::now());
            if snapshot {
                self.last_snapshot = self.last_poll;
            }
            self.pending.poll = Some(self.send(Request::Poll { snapshot }));
        }
    }

    pub fn search(&mut self, text: String, refresh: bool) {
        let revset = if self.page == Page::Target {
            "all()".into()
        } else {
            self.snapshot.revset.clone()
        };
        self.pending.poll = None;
        let keep = self
            .draft
            .as_ref()
            .map(|d| d.destination.clone())
            .filter(|id| !id.is_empty());
        self.results = SearchPage::default();
        self.search_error = None;
        self.searching = true;
        self.refreshing_matches = refresh;
        self.pending.search = Some(self.send(Request::Search { revset, text, keep }));
    }

    pub fn dismiss_search(&mut self) {
        self.clear_resolution();
        if self.pending.search.take().is_some() {
            self.searching = false;
            self.send(Request::DismissSearch);
        }
        self.results = SearchPage::default();
        self.search_error = None;
    }

    pub fn accept_search(&mut self, query: String) {
        self.matches.clear();
        if !query.is_empty() {
            self.matches
                .extend(self.results.revisions.iter().map(|r| r.commit_id.clone()));
        }
        self.more_matches = self.results.has_more;
        self.query = query;
    }

    fn prioritize_resolution(&mut self) {
        if self.searching || self.page != Page::Target {
            return;
        }
        if let Some(navigation::Resolution::One { revision }) = &self.resolution {
            self.results
                .revisions
                .retain(|r| r.commit_id != revision.commit_id);
            self.results.revisions.insert(0, (**revision).clone());
        }
        if let Some(draft) = &self.draft {
            self.results.revisions.retain(|r| r.commit_id != draft.id);
        }
    }

    pub fn select(&mut self, index: usize) {
        if self.applying || self.preparing || index >= self.snapshot.revisions.len() {
            return;
        }
        if self.selected != index {
            self.browser = Default::default();
        }
        self.selected = index;
        self.notice.clear();
        self.error = None;
        self.reveal = true;
        self.inspect(None);
    }

    pub(super) fn inspect(&mut self, keep: Option<String>) {
        self.inspector.reset_file_counts();
        self.focus_file = keep.is_some();
        self.files.clear();
        self.file = None;
        self.diff_error = None;
        self.pending.files = None;
        self.pending.diff = None;
        self.diff_loading = false;
        self.conflicts = self.revision().is_some_and(|r| r.conflict) && keep.is_none();
        if let Some(rev) = self.revision() {
            let id = rev.commit_id.clone();
            self.pending.files = Some(self.send(Request::Files { id }));
            self.diff_loading = true;
            self.keep_file(keep);
        }
    }

    fn keep_file(&mut self, path: Option<String>) {
        // Request the whole patch concurrently with the file summary unless
        // the previous selection needs resolving against the new file list.
        self.previous_file = path;
        if self.previous_file.is_none() {
            self.request_diff(None, self.conflicts);
        }
    }

    pub fn select_file(&mut self, index: Option<usize>) {
        self.focus_file = false;
        self.request_diff(index, false);
    }

    pub fn request_diff(&mut self, index: Option<usize>, conflicts: bool) {
        let Some(id) = self.revision().map(|r| r.commit_id.clone()) else {
            return;
        };
        self.file = index.filter(|i| *i < self.files.len());
        let files = self
            .file
            .map(|i| vec![self.files[i].path.clone()])
            .unwrap_or_default();
        self.diff_loading = true;
        self.diff_error = None;
        self.conflicts = conflicts;
        self.pending.diff = Some(self.send(Request::Diff {
            id,
            files,
            conflicts,
        }));
    }

    pub fn jump(&mut self, rev: &Revision) {
        if self.page == Page::Target {
            if let Some(index) = self
                .snapshot
                .revisions
                .iter()
                .position(|r| r.commit_id == rev.commit_id)
            {
                self.select(index);
            } else {
                self.choose(rev.clone());
            }
        } else {
            self.jump_match(&rev.commit_id);
        }
    }

    pub fn jump_match(&mut self, id: &str) {
        if !self.can_act() || self.page != Page::Browse {
            return;
        }
        if !self.revision().is_some_and(|r| r.commit_id == id) {
            self.remember_position();
        }
        if let Some(index) = self
            .snapshot
            .revisions
            .iter()
            .position(|r| r.commit_id == id)
        {
            self.select(index);
        } else {
            self.wanted = Some(id.to_owned());
            self.load(self.snapshot.revset.clone(), self.limit);
        }
    }

    fn replace(&mut self, snapshot: Snapshot, limit: usize) {
        let revset_changed = self.snapshot.revset != snapshot.revset;
        if revset_changed || self.snapshot.operation_id != snapshot.operation_id {
            self.results = SearchPage::default();
            self.matches.clear();
            self.more_matches = false;
        }
        let old = self.revision();
        let revisions = &snapshot.revisions;
        let recovered = old.and_then(|rev| {
            revisions
                .iter()
                .position(|r| r.commit_id == rev.commit_id)
                .or_else(|| {
                    let mut candidates = revisions
                        .iter()
                        .enumerate()
                        .filter(|(_, r)| r.change_id == rev.change_id);
                    let (i, _) = candidates.next()?;
                    candidates.next().is_none().then_some(i)
                })
        });
        let wc = revisions.iter().position(|r| r.working_copy);
        let next = self
            .wanted
            .take()
            .and_then(|id| revisions.iter().position(|r| r.commit_id == id))
            .or(if self.focus_working_copy {
                wc
            } else {
                recovered
            })
            .or(wc)
            .unwrap_or(0);
        let mut keep = if Some(next) == recovered && !self.focus_working_copy && !revset_changed {
            self.file.map(|i| self.files[i].path.clone())
        } else {
            self.browser = Default::default();
            None
        };
        self.focus_working_copy = false;
        self.reveal |= self.selected != next || revset_changed;
        self.selected = next;
        self.epoch += 1;
        self.lanes = Lanes::new(revisions);
        if revset_changed {
            self.query.clear();
        }
        self.path = snapshot.root.clone();
        self.snapshot = snapshot;
        if let Some(position) = self.navigation.returning.take() {
            self.browser = position.browser;
            keep = position.file;
            self.query = position.query;
            self.matches.clear();
            self.more_matches = false;
            self.reveal = true;
        }
        self.limit = limit;
        self.last_poll = Some(Instant::now());
        self.last_snapshot = self.last_poll;
        self.refresh_on_focus = false;
        self.inspect(keep);
        if !self.query.is_empty() {
            self.search(self.query.clone(), true);
        }
        if let Some(id) = self.sync_after_fetch.take() {
            self.post_fetch = true;
            self.notice = "Checking stack against trunk…".into();
            self.ask("trunk", &id, 0, "");
        } else if let Some((title, message)) = self.report_after_load.take() {
            timeline::report(self, &title, &message);
        }
    }

    pub fn can_act(&self) -> bool {
        !self.loading && !self.applying && !self.preparing && !self.after_write && !self.post_fetch
    }

    fn start(&mut self, draft: Draft) {
        self.clear_query();
        self.error = None;
        self.notice.clear();
        self.discard = false;
        self.stopping = false;
        self.review_details = false;
        self.origin = self.page;
        self.draft = Some(draft);
    }

    pub fn start_review(&mut self, draft: Draft) {
        if !self.can_act() || self.page == Page::Review {
            return;
        }
        self.start(draft);
        self.prepare();
    }

    pub fn external(&mut self, kind: &str, files: Vec<String>, destination: String) {
        if !self.can_act() {
            return;
        }
        let id = if self.page == Page::Target {
            self.draft.as_ref().map(|d| d.id.clone())
        } else {
            self.revision().map(|r| r.commit_id.clone())
        };
        let Some(id) = id else { return };
        self.leave_page();
        self.source_browser = None;
        self.wanted = Some(id.clone());
        self.notice.clear();
        self.stopping = false;
        self.applying = true;
        self.external_running = true;
        self.pending.mutation = Some(self.send(Request::External {
            kind: kind.into(),
            id,
            destination,
            files,
        }));
    }

    pub fn explain_pending(&mut self) {
        self.notice = if self.external_running {
            "Close the editor or stop the operation before quitting."
        } else {
            "Finish or cancel this action before closing the tab."
        }
        .into();
    }

    pub fn stop_external(&mut self) {
        if self.external_running && !self.stopping {
            self.stopping = true;
            self.send(Request::Stop);
        }
    }

    pub fn stop_network(&mut self) {
        if !self.stopping
            && (self.preparing || self.applying)
            && self.draft.as_ref().is_some_and(Draft::network)
        {
            self.stopping = true;
            self.send(Request::Stop);
        }
    }

    pub fn begin(&mut self, kind: &str) {
        if self.page != Page::Browse || !self.can_act() {
            return;
        }
        let rev = self.revision().cloned().unwrap_or_default();
        if kind != "undo" && rev.commit_id.is_empty() {
            return;
        }
        if matches!(kind, "rebase" | "squash") {
            self.start_target(kind, Vec::new());
            return;
        }
        self.start(Draft {
            kind: kind.into(),
            id: rev.commit_id.clone(),
            target: "onto".into(),
            ..Default::default()
        });
        if kind == "describe" {
            self.page = Page::Describe;
            self.description = TextEdit::new(rev.description.trim_end_matches('\n'));
            self.focus_editor = true;
        } else {
            self.prepare();
        }
    }

    pub fn start_target(&mut self, kind: &str, files: Vec<String>) {
        if !self.can_act() {
            return;
        }
        let Some(rev) = self.revision().cloned() else {
            return;
        };
        self.start(Draft {
            kind: kind.into(),
            id: rev.commit_id.clone(),
            target: "onto".into(),
            files,
            ..Default::default()
        });
        self.source_browser = Some((
            std::mem::take(&mut self.browser),
            self.file.map(|i| self.files[i].path.clone()),
        ));
        self.scope.clear();
        if kind == "rebase" {
            self.ask("scope", &rev.commit_id, 0, "");
        }
        if kind == "squash" {
            self.source_files = self.files.clone();
            self.pending.source_files = self.pending.files.take().or_else(|| {
                self.source_files.is_empty().then(|| {
                    self.send(Request::Files {
                        id: rev.commit_id.clone(),
                    })
                })
            });
            self.loading_source = self.pending.source_files.is_some();
        }
        self.page = Page::Target;
        if let Some(i) = self
            .snapshot
            .revisions
            .iter()
            .position(|r| rev.parents.contains(&r.commit_id))
        {
            self.select(i);
        }
    }

    pub fn choose(&mut self, rev: Revision) {
        let Some(draft) = self.draft.as_mut() else {
            return;
        };
        if draft.id == rev.commit_id {
            self.error = Some("Choose a destination other than the source.".into());
            return;
        }
        if draft.target == "between" && !draft.destination.is_empty() {
            draft.insert_before = rev.commit_id.clone();
        } else {
            draft.destination = rev.commit_id.clone();
            self.destination = Some(rev.clone());
            if draft.target == "between" {
                return;
            }
        }
        if draft.kind == "external-squash" {
            let files = draft.files.clone();
            self.external("squash", files, rev.commit_id);
        } else if draft.kind == "squash" {
            self.page = Page::Squash;
            self.description = TextEdit::new(rev.description.trim_end_matches('\n'));
            self.focus_editor = true;
        } else {
            self.prepare()
        }
    }

    pub fn prepare(&mut self) {
        if self.applying || self.preparing || self.loading || self.loading_source {
            return;
        }
        let Some(draft) = self.draft.as_mut() else {
            return;
        };
        if matches!(draft.kind.as_str(), "describe" | "squash") {
            draft.description = self.description.text.clone();
            self.discard = false;
        }
        if !matches!(draft.kind.as_str(), "describe" | "new" | "edit") {
            self.page = Page::Review;
        }
        let request = Request::Prepare(Box::new(draft.clone()));
        self.stopping = false;
        self.review = None;
        self.error = None;
        self.preparing = true;
        self.pending.mutation = Some(self.send(request));
    }

    pub fn apply(&mut self) {
        if self.applying
            || self.preparing
            || self.error.is_some()
            || self.draft.is_none()
            || self.review.as_ref().is_some_and(Review::nothing_to_absorb)
        {
            return;
        }
        if let Some(review) = self.review.take() {
            self.applying = true;
            self.pending.mutation = Some(self.send(Request::Apply {
                token: review.token,
            }));
        }
    }

    fn cancel(&mut self) {
        self.pending.mutation = None;
        self.preparing = false;
        self.review = None;
        self.stopping = false;
        self.send(Request::Cancel);
    }

    pub fn unsaved_description(&self) -> bool {
        if files::unsaved(self) {
            return true;
        }
        let original = match self.page {
            Page::Describe => self.revision(),
            Page::Squash | Page::Review
                if self.draft.as_ref().is_some_and(|d| d.kind == "squash") =>
            {
                self.destination.as_ref()
            }
            _ => None,
        };
        original.is_some_and(|r| r.description.trim_end_matches('\n') != self.description.text)
    }

    pub fn confirm_discard(&mut self) {
        self.discard = true;
        self.error = Some("Discard unsaved edits? Press Escape again to discard.".into());
    }

    pub fn back(&mut self) {
        if self.applying || (self.preparing && self.page == Page::Describe) {
            return;
        }
        self.error = None;
        self.notice.clear();
        match self.page {
            Page::Files => return files::back(self),
            Page::Refs => return refs::back(self),
            Page::Timeline => return self.leave_page(),
            _ => {}
        }
        let Some(draft) = self.draft.as_ref() else {
            return;
        };
        let kind = draft.kind.clone();
        let source = draft.id.clone();
        if matches!(self.page, Page::Describe | Page::Squash)
            && !self.discard
            && self.unsaved_description()
        {
            self.confirm_discard();
            return;
        }
        self.discard = false;
        self.cancel();
        self.page = match (self.page, kind.as_str()) {
            (Page::Review, "squash") => Page::Squash,
            (Page::Review, "rebase" | "restore-files") if self.source_browser.is_some() => {
                let d = self.draft.as_mut().unwrap();
                if d.target == "between" {
                    d.insert_before.clear();
                } else {
                    d.destination.clear();
                }
                Page::Target
            }
            (Page::Squash, _) => {
                let d = self.draft.as_mut().unwrap();
                d.destination.clear();
                Page::Target
            }
            (Page::Target, _)
                if self
                    .draft
                    .as_ref()
                    .is_some_and(|d| d.target == "between" && !d.destination.is_empty()) =>
            {
                self.draft.as_mut().unwrap().destination.clear();
                Page::Target
            }
            _ => {
                self.pending.source_files = None;
                self.pending.scope = None;
                self.loading_source = false;
                self.draft = None;
                self.destination = None;
                if let Some((browser, keep)) = self.source_browser.take()
                    && let Some(index) = self
                        .snapshot
                        .revisions
                        .iter()
                        .position(|r| r.commit_id == source)
                {
                    self.selected = index;
                    self.browser = browser;
                    self.inspect(keep);
                    self.reveal = true;
                }
                self.origin
            }
        };
        self.focus_editor = self.page == Page::Squash;
    }

    fn applied(&mut self, report: Option<String>) {
        let action = self.draft.take().unwrap();
        self.source_browser = None;
        self.pending.scope = None;
        self.refs = Default::default();
        self.timeline = Default::default();
        if action.sync && action.kind == "git-fetch" {
            self.sync_after_fetch = Some(if action.id.is_empty() {
                self.revision()
                    .map(|r| r.commit_id.clone())
                    .unwrap_or_default()
            } else {
                action.id.clone()
            });
        } else if let Some(report) = report.filter(|r| !r.is_empty()) {
            self.report_after_load = Some(("Operation complete".into(), report));
        }
        self.notice = match action.kind.as_str() {
            "new" => "Created child",
            "edit" => "Working copy changed",
            "describe" => "Description saved",
            "abandon" => "Change abandoned",
            "rebase" => "Rebase applied",
            "squash" => "Squash applied",
            "undo" => "Operation undone",
            "restore" => "Operation restored",
            "split" => "Revision split",
            "absorb" => "Changes absorbed",
            "restore-files" => "Files restored",
            "bookmark-create" => "Bookmark created",
            "bookmark-move" => "Bookmark moved",
            "bookmark-rename" => "Bookmark renamed",
            "bookmark-delete" => "Bookmark deleted",
            "bookmark-track" => "Bookmark tracked",
            "bookmark-untrack" => "Bookmark untracked",
            "git-fetch" | "git-fetch-all" => "Fetch complete",
            "git-publish" => "Change published",
            "git-push" => "Push complete",
            _ => "Operation complete",
        }
        .into();
        self.after_write = true;
        self.destination = None;
        self.page = Page::Browse;
        self.focus_working_copy = matches!(action.kind.as_str(), "new" | "edit");
        if self.focus_working_copy {
            self.load(String::new(), 200);
        } else {
            if matches!(action.kind.as_str(), "rebase" | "restore-files")
                && let Some(index) = self
                    .snapshot
                    .revisions
                    .iter()
                    .position(|r| r.commit_id == action.id)
            {
                self.selected = index;
            }
            self.refresh();
        }
    }

    pub fn drain(&mut self) -> bool {
        let mut changed = false;
        while let Some((id, req, reply)) = self.worker.as_mut().and_then(Worker::next) {
            if self.pending.source_files == Some(id) {
                self.pending.source_files = None;
                self.loading_source = false;
                match reply {
                    Ok(Response::Files(files)) => self.source_files = files,
                    Err(e) => {
                        // A failed list must not turn a partial squash into an all-file move.
                        self.page = Page::Browse;
                        self.source_browser = None;
                        if let Some(d) = self.draft.take()
                            && let Some(i) = self
                                .snapshot
                                .revisions
                                .iter()
                                .position(|r| r.commit_id == d.id)
                        {
                            self.select(i)
                        }
                        self.destination = None;
                        self.error = Some(e);
                    }
                    _ => unreachable!(),
                }
                changed = true;
                continue;
            }
            let slot = match &req {
                Request::Open { .. } => &mut self.pending.open,
                Request::Search { .. } => &mut self.pending.search,
                Request::Files { .. } => &mut self.pending.files,
                Request::Diff { .. } => &mut self.pending.diff,
                Request::Prepare(_) | Request::Apply { .. } | Request::External { .. } => {
                    &mut self.pending.mutation
                }
                Request::Query { kind, .. } => match kind.as_str() {
                    "resolve" => &mut self.pending.resolve,
                    "scope" => &mut self.pending.scope,
                    _ => &mut self.pending.query,
                },
                Request::Poll { .. } => &mut self.pending.poll,
                Request::Cancel | Request::Stop | Request::DismissSearch => continue,
            };
            if *slot != Some(id) {
                continue;
            }
            *slot = None;
            changed = true;
            match &req {
                Request::Open { .. } => self.loading = false,
                Request::Search { .. } => self.searching = false,
                Request::Diff { .. } => self.diff_loading = false,
                Request::Prepare(_) => self.preparing = false,
                Request::External { .. } => {
                    self.applying = false;
                    self.external_running = false;
                    self.stopping = false;
                }
                Request::Query { kind, .. } => match kind.as_str() {
                    "resolve" => self.resolving = false,
                    "scope" => {}
                    _ => self.query_loading = false,
                },
                Request::Apply { .. } => self.applying = false,
                _ => {}
            }
            if let Err(error) = &reply {
                self.last_error = error.clone();
            }
            match reply {
                Ok(Response::Query(value)) => {
                    if let Request::Query { kind, .. } = req {
                        self.receive(&kind, value)
                    }
                }
                Ok(Response::Open(snapshot)) => {
                    let Request::Open { limit, .. } = req else {
                        unreachable!()
                    };
                    self.after_write = false;
                    self.replace(snapshot, limit);
                }
                Ok(Response::Poll(op)) => {
                    if op != self.snapshot.operation_id && !graph::dragging(self) {
                        self.refresh();
                    }
                }
                Ok(Response::Search(page)) => {
                    self.results = page;
                    if self.refreshing_matches {
                        self.accept_search(self.query.clone());
                    } else {
                        self.prioritize_resolution();
                    }
                }
                Ok(Response::Files(files)) => {
                    self.files = files;
                    files::reconcile(self);
                    if let Some(path) = self.previous_file.take() {
                        self.request_diff(self.files.iter().position(|f| f.path == path), false);
                    }
                }
                Ok(Response::Diff(patch)) => self.inspector.set_patch(patch),
                Ok(Response::Prepare(review)) => {
                    if self.stopping {
                        self.cancel();
                        self.error = Some("Cancelled before applying.".into());
                        continue;
                    }
                    self.review = Some(review);
                    if self.page != Page::Review {
                        self.apply();
                    }
                }
                Ok(Response::Apply(report)) => {
                    self.stopping = false;
                    self.applied(report);
                }
                Ok(Response::External) => {
                    self.notice =
                        if matches!(req, Request::External { ref kind, .. } if kind == "hunk") {
                            "Hunk launched"
                        } else {
                            "External tool finished"
                        }
                        .into();
                    self.after_write = true;
                    self.refresh();
                }
                Ok(Response::Cancel) => (),
                Err(error) => match req {
                    Request::Diff { .. } => self.diff_error = Some(error),
                    Request::Files { .. } => {
                        if self.pending.diff.is_none() && self.previous_file.take().is_some() {
                            self.diff_loading = false;
                            self.diff_error = Some(error.clone());
                        }
                        if matches!(self.page, Page::Browse | Page::Target)
                            && !self.preparing
                            && !self.applying
                        {
                            self.error = Some(error);
                        }
                    }
                    Request::Open { .. } => {
                        self.wanted = None;
                        self.post_fetch = false;
                        self.sync_after_fetch = None;
                        self.navigation.load_failed();
                        self.error = Some(if self.after_write {
                            format!(
                                "{}; refresh failed. Refresh before continuing. {error}",
                                self.notice
                            )
                        } else {
                            error
                        });
                    }
                    Request::Query { kind, .. } if kind == "resolve" => {
                        self.resolution = Some(navigation::Resolution::None { message: error })
                    }
                    Request::Query { kind, .. } if kind == "scope" && self.page != Page::Target => {
                    }
                    Request::Query { .. } => {
                        self.post_fetch = false;
                        self.error = Some(error);
                    }
                    Request::External { .. } => {
                        if error == "Cancelled." {
                            self.notice = "External operation stopped".into();
                        } else {
                            self.notice.clear();
                            self.report_after_load =
                                Some(("External operation interrupted".into(), error));
                        }
                        self.after_write = true;
                        self.refresh();
                    }
                    Request::Apply { .. } if self.draft.as_ref().is_some_and(Draft::network) => {
                        // A fetch-all or publish can have local effects even if the
                        // last network operation failed. Reload before another attempt.
                        self.stopping = false;
                        self.report_after_load =
                            Some(("Remote operation interrupted".into(), error));
                        self.leave_page();
                        self.refresh();
                    }
                    Request::Search { .. } => {
                        if !self.refreshing_matches {
                            self.search_error = Some(error);
                            self.prioritize_resolution();
                        } else if matches!(self.page, Page::Browse | Page::Target)
                            && !self.preparing
                            && !self.applying
                        {
                            self.error = Some(error)
                        }
                    }
                    _ => {
                        self.stopping = false;
                        if self.page == Page::Browse
                            && matches!(req, Request::Prepare(_) | Request::Apply { .. })
                        {
                            self.draft = None;
                        }
                        self.error = Some(error);
                    }
                },
            }
        }
        changed
    }
}
