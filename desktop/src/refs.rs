//! Bookmark and Git pickers. A tab keeps its picker stack while a mutation is
//! under review, including the selected row and any partially edited name.
use crate::{
    Page, State, Tab,
    model::{Bookmark, Draft},
    style::{Palette, button, control, label, mono, primary, rule, spacer},
};
use rune::{
    Cursor, Cx, El, GrowthSpec, Icon, Key, KeyEvent, ScrollSpec, TextEdit, Tx, col, icon, row,
};
use rune_kit::{ScrollBar, ScrollBarStyle, TextInput, glyphs};
use rune_theme_opencode::icons;
use serde::Deserialize;
use std::collections::{BTreeMap, HashMap};

#[derive(Default)]
pub struct Refs {
    stack: Vec<Menu>,
    config: Option<Config>,
    pending: Option<Git>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Config {
    remotes: Vec<Remote>,
    default_remote: String,
    names: Vec<String>,
    advance: bool,
    suggested: String,
}

#[derive(Deserialize)]
struct Remote {
    name: String,
    url: String,
}

#[derive(Clone)]
enum Git {
    Menu,
    Remotes,
    Fetch,
    FetchAll,
    Sync,
    Publish,
    Other,
    Push(String),
}

#[derive(Clone)]
enum Action {
    Git(Git),
    At(Git, String),
    PushList(String),
    Bookmark(String),
    Delete(String),
    Edit(Field),
    Review(Box<Draft>),
}

#[derive(Clone)]
enum Field {
    Set,
    Rename(String),
    Publish(String),
}

struct Menu {
    title: String,
    detail: String,
    bookmarks: bool,
    items: Vec<Item>,
    visible: Vec<usize>,
    cursor: Option<usize>,
    field: Option<Field>,
    input: TextEdit,
}

struct Item {
    title: String,
    detail: String,
    glyph: &'static Icon,
    action: Action,
    key: &'static str,
    status: String,
    tone: Tone,
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Tone {
    Normal,
    Good,
    Warning,
    Danger,
}

impl Item {
    fn new(
        glyph: &'static Icon,
        title: impl Into<String>,
        detail: impl Into<String>,
        action: Action,
    ) -> Self {
        Self {
            title: title.into(),
            detail: detail.into(),
            glyph,
            action,
            key: "",
            status: String::new(),
            tone: Tone::Normal,
        }
    }

    fn key(mut self, key: &'static str) -> Self {
        self.key = key;
        self
    }

    fn status(mut self, status: impl Into<String>, tone: Tone) -> Self {
        self.status = status.into();
        self.tone = tone;
        self
    }
}

impl Menu {
    fn new(title: impl Into<String>, detail: impl Into<String>) -> Self {
        Self {
            title: title.into(),
            detail: detail.into(),
            bookmarks: false,
            items: Vec::new(),
            visible: Vec::new(),
            cursor: None,
            field: None,
            input: TextEdit::default(),
        }
    }

    fn searchable(&self) -> bool {
        self.field.is_none() && (self.bookmarks || self.items.len() > 8)
    }

    // The Set picker contains every local bookmark in name order, even when
    // the text field has narrowed the visible rows to a few suggestions.
    fn moving(&self) -> bool {
        let name = self.input.text.trim();
        self.items
            .binary_search_by(|item| item.title.as_str().cmp(name))
            .is_ok()
    }

    fn filter(&mut self) {
        let query = self.input.text.trim().to_lowercase();
        self.visible = self
            .items
            .iter()
            .enumerate()
            .filter(|(_, item)| {
                query.is_empty()
                    || item.title.to_lowercase().contains(&query)
                    || (self.field.is_none()
                        && (item.status.to_lowercase().contains(&query)
                            || item.detail.to_lowercase().contains(&query)))
            })
            .map(|(i, _)| i)
            .collect();
        self.cursor = (self.field.is_none() && !self.visible.is_empty()).then_some(0);
    }

    fn select(&mut self, index: usize) {
        if let Some(&i) = self.visible.get(index) {
            self.cursor = Some(index);
            // Complete from the original match set until the user edits again.
            if matches!(self.field, Some(Field::Set)) {
                self.input = TextEdit::new(&self.items[i].title);
            }
        }
    }

    fn show(mut self, t: &mut Tab) {
        self.filter();
        t.error = None;
        t.focus_field = self.field.as_ref().map(|_| NAME.into());
        t.refs.stack.push(self);
    }
}

fn selected(t: &Tab) -> String {
    t.revision()
        .map(|r| r.commit_id.clone())
        .unwrap_or_default()
}

fn context(t: &Tab) -> String {
    t.revision().map_or_else(
        || "No revision selected".into(),
        |r| format!("{}   {}", r.short(), r.title()),
    )
}

fn draft(kind: &str, name: &str, remote: &str) -> Draft {
    Draft {
        kind: kind.into(),
        name: name.into(),
        remote: remote.into(),
        ..Default::default()
    }
}

fn review(d: Draft) -> Action {
    Action::Review(Box::new(d))
}

pub fn open(t: &mut Tab, action: &str) {
    t.page = Page::Refs;
    t.refs = Refs::default();
    t.error = None;
    t.focus_field = None;
    match action {
        "bookmarks" => bookmarks(t, false),
        "bookmark-set" => bookmarks(t, true),
        "publish" => git(t, Git::Publish),
        "fetch" => git(t, Git::Fetch),
        "fetch-all" => git(t, Git::FetchAll),
        "sync" => git(t, Git::Sync),
        _ => git(t, Git::Menu),
    }
}

pub fn back(t: &mut Tab) {
    let pending = t.refs.pending.take().is_some();
    if !pending {
        t.refs.stack.pop();
    } else if !t.refs.stack.is_empty() {
        // Discard the outstanding query ticket before going back one level.
        t.leave_page();
    }
    t.error = None;
    if let Some(menu) = t.refs.stack.last() {
        t.page = Page::Refs;
        t.focus_field = menu.field.as_ref().map(|_| NAME.into());
    } else {
        t.refs = Refs::default();
        t.leave_page();
    }
}

fn run(t: &mut Tab, action: Action) {
    t.error = None;
    match action {
        Action::Git(op) => git(t, op),
        Action::At(op, remote) => at(t, op, &remote),
        Action::PushList(remote) => push_list(t, &remote),
        Action::Bookmark(name) => bookmark(t, &name),
        Action::Delete(name) => delete(t, &name),
        Action::Edit(field) => {
            let (mut menu, text) = match &field {
                Field::Rename(name) => (
                    Menu::new("Rename bookmark", format!("Current name: {name}")),
                    name.clone(),
                ),
                Field::Publish(remote) => (
                    Menu::new(format!("Publish to {remote}"), context(t)),
                    t.refs.config.as_ref().unwrap().suggested.clone(),
                ),
                Field::Set => return bookmarks(t, true),
            };
            menu.field = Some(field);
            menu.input = TextEdit::new(text);
            menu.input.anchor = 0;
            menu.show(t);
        }
        Action::Review(d) => t.start_review(*d),
    }
}

fn submit(t: &mut Tab) {
    let Some(menu) = t.refs.stack.last() else {
        return;
    };
    let Some(field) = &menu.field else {
        if let Some(i) = menu.cursor {
            run(t, menu.items[menu.visible[i]].action.clone());
        }
        return;
    };
    let name = menu.input.text.trim();
    if name.is_empty() {
        t.error = Some("Enter a bookmark name.".into());
        return;
    }
    let d = match field {
        Field::Rename(old) => {
            if name == old {
                t.error = Some("Choose a different name.".into());
                return;
            }
            Draft {
                new_name: name.into(),
                ..draft("bookmark-rename", old, "")
            }
        }
        Field::Set => {
            let kind = if menu.moving() {
                "bookmark-move"
            } else {
                "bookmark-create"
            };
            Draft {
                id: selected(t),
                ..draft(kind, name, "")
            }
        }
        Field::Publish(remote) => Draft {
            id: selected(t),
            ..draft("git-publish", name, remote)
        },
    };
    t.start_review(d);
}

// Only real remotes participate in tracking and deletion. A colocated @git
// ref can still be the only visible target for a name.
#[derive(Default)]
struct Group<'a> {
    local: Option<&'a Bookmark>,
    git: Option<&'a Bookmark>,
    remotes: Vec<&'a Bookmark>,
}

impl<'a> Group<'a> {
    fn add(&mut self, b: &'a Bookmark) {
        match b.remote.as_str() {
            "" => self.local = Some(b),
            "git" => self.git = Some(b),
            _ => self.remotes.push(b),
        }
    }
}

fn groups(t: &Tab) -> BTreeMap<&str, Group<'_>> {
    let mut groups = BTreeMap::<_, Group>::new();
    for b in t
        .snapshot
        .bookmarks
        .iter()
        .filter(|b| !b.targets.is_empty())
    {
        groups.entry(b.name.as_str()).or_default().add(b);
    }
    groups
}

fn short(id: &str) -> &str {
    id.get(..12).unwrap_or(id)
}

fn sync_state(local: Option<&Bookmark>, b: &Bookmark) -> (String, Tone) {
    let remote = &b.remote;
    if b.conflict || (b.tracked && local.is_some_and(|l| l.conflict)) {
        return (format!("Conflicted with {remote}"), Tone::Danger);
    }
    let Some(local) = local else {
        return if b.tracked {
            (
                format!("Remote only · {remote} · tracked, deleted locally"),
                Tone::Warning,
            )
        } else {
            (format!("Remote only · {remote} · untracked"), Tone::Normal)
        };
    };
    if !b.tracked {
        return (format!("Untracked on {remote}"), Tone::Normal);
    }
    if local.targets.len() == 1 && local.targets == b.targets {
        return (format!("In sync with {remote}"), Tone::Good);
    }
    let status = match (b.ahead.unwrap_or(0), b.behind.unwrap_or(0)) {
        (0, 0) => format!("Differs from {remote}"),
        (n, 0) => format!("Ahead of {remote} by {n}"),
        (0, n) => format!("Behind {remote} by {n}"),
        (a, b) => format!("Diverged from {remote} · {a} ahead, {b} behind"),
    };
    (status, Tone::Warning)
}

fn bookmarks(t: &mut Tab, set: bool) {
    if set && t.revision().is_none() {
        Menu::new(
            "Set bookmark",
            "Select a revision before setting a bookmark.",
        )
        .show(t);
        return;
    }
    let mut menu = Menu::new(if set { "Set bookmark" } else { "Bookmarks" }, context(t));
    menu.bookmarks = !set;
    menu.field = set.then_some(Field::Set);
    let known: HashMap<_, _> = t
        .snapshot
        .revisions
        .iter()
        .map(|r| (r.commit_id.as_str(), r))
        .collect();
    for (name, group) in groups(t) {
        if set && group.local.is_none() {
            continue;
        }
        let b = group
            .local
            .or_else(|| group.remotes.first().copied())
            .or(group.git)
            .unwrap();
        let detail = b
            .targets
            .iter()
            .map(|id| {
                known.get(id.as_str()).map_or_else(
                    || format!("Commit {}", short(id)),
                    |r| {
                        if b.targets.len() == 1 {
                            format!("{}   {}", r.short(), r.title())
                        } else {
                            r.short().to_owned()
                        }
                    },
                )
            })
            .collect::<Vec<_>>()
            .join(", ");
        let mut states = Vec::new();
        let mut tone = Tone::Normal;
        if group.local.is_some_and(|l| l.conflict) && !group.remotes.iter().any(|r| r.tracked) {
            states.push("Conflicted".into());
            tone = Tone::Danger;
        }
        for remote in group.remotes {
            let (status, ink) = sync_state(group.local, remote);
            states.push(status);
            tone = tone.max(ink);
        }
        if states.is_empty() {
            states.push(
                if group.local.is_none() {
                    "Local Git"
                } else if b.local_only {
                    "Local only"
                } else {
                    "Local"
                }
                .into(),
            );
        }
        let glyph = if tone == Tone::Danger {
            &glyphs::WARNING
        } else if group.local.is_some() {
            &icons::BRANCH
        } else {
            &icons::GLOBE
        };
        menu.items.push(
            Item::new(glyph, name, detail, Action::Bookmark(name.into()))
                .status(states.join("   ·   "), tone),
        );
    }
    menu.show(t);
}

fn bookmark(t: &mut Tab, name: &str) {
    let mut group = Group::default();
    for b in t
        .snapshot
        .bookmarks
        .iter()
        .filter(|b| b.name == name && !b.targets.is_empty())
    {
        group.add(b);
    }
    let mut menu = Menu::new(name, context(t));
    if let Some(local) = group.local {
        if local.conflict {
            let mut targets = HashMap::<_, Vec<_>>::new();
            for b in group
                .remotes
                .iter()
                .filter(|r| r.tracked && r.targets.len() == 1)
            {
                targets
                    .entry(&b.targets[0])
                    .or_default()
                    .push(format!("{name}@{}", b.remote));
            }
            let unnamed = local
                .targets
                .iter()
                .filter(|id| !targets.contains_key(*id))
                .count();
            for id in &local.targets {
                let title = match targets.get(id) {
                    Some(remotes) => format!("Set to {}", remotes.join(", ")),
                    None if unnamed == 1 => "Keep local".into(),
                    None => format!("Set to {}", short(id)),
                };
                let d = Draft {
                    id: id.clone(),
                    ..draft("bookmark-move", name, "")
                };
                menu.items.push(Item::new(
                    &icons::BRANCH,
                    title,
                    format!("Resolve conflict at commit {}", short(id)),
                    review(d),
                ));
            }
        }
        if let Some(r) = t.revision() {
            let d = Draft {
                id: r.commit_id.clone(),
                ..draft("bookmark-move", name, "")
            };
            menu.items.push(
                Item::new(
                    &icons::ARROW_RIGHT,
                    "Move to selected revision",
                    context(t),
                    review(d),
                )
                .key("m"),
            );
        }
        menu.items.push(
            Item::new(
                &icons::PENCIL_LINE,
                "Rename bookmark",
                "Keep the current target",
                Action::Edit(Field::Rename(name.into())),
            )
            .key("r"),
        );
        if !local.conflict && local.local_only {
            menu.items.push(
                Item::new(
                    &icons::CLOUD_UPLOAD,
                    "Push bookmark",
                    "Create and track it on a remote",
                    Action::Git(Git::Push(name.into())),
                )
                .key("p"),
            );
        }
    } else if group.remotes.is_empty() {
        menu.detail =
            "This bookmark belongs to the colocated Git repository. Manage it with Git.".into();
    }
    for b in &group.remotes {
        let remote = &b.remote;
        let (status, tone) = sync_state(group.local, b);
        let deleted = group.local.is_none() && b.tracked;
        if b.tracked
            && !b.conflict
            && group.local.is_none_or(|l| !l.conflict)
            && (deleted || b.ahead.unwrap_or(0) > 0)
        {
            let title = if deleted {
                format!("Push deletion to {remote}")
            } else {
                format!("Push to {remote}")
            };
            let mut item = Item::new(
                &icons::CLOUD_UPLOAD,
                title,
                &status,
                review(draft("git-push", name, remote)),
            );
            if deleted {
                item = item.status("Deletes on remote", Tone::Danger);
            }
            if group.remotes.len() == 1 {
                item = item.key("p");
            }
            menu.items.push(item);
        }
        let (verb, kind, detail) = if deleted {
            (
                "Untrack",
                "bookmark-untrack",
                "Cancel the pending deletion and keep the remote bookmark",
            )
        } else if b.tracked {
            (
                "Untrack",
                "bookmark-untrack",
                "Keep the local bookmark and stop following remote updates",
            )
        } else {
            (
                "Track",
                "bookmark-track",
                "Create or merge the local bookmark and follow remote updates",
            )
        };
        let item = Item::new(
            &icons::LINK,
            format!("{verb} {name}@{remote}"),
            detail,
            review(draft(kind, name, remote)),
        )
        .status(format!("{status} · {}", short(&b.targets[0])), tone);
        menu.items.push(if group.remotes.len() == 1 {
            item.key("t")
        } else {
            item
        });
    }
    if group.local.is_some() {
        menu.items.push(
            Item::new(
                &icons::TRASH,
                "Delete bookmark",
                "Review deletion options",
                Action::Delete(name.into()),
            )
            .key("d")
            .status("", Tone::Danger),
        );
    }
    menu.show(t);
}

fn delete(t: &mut Tab, name: &str) {
    let remotes = t
        .snapshot
        .bookmarks
        .iter()
        .filter(|b| {
            b.name == name
                && b.tracked
                && !b.remote.is_empty()
                && b.remote != "git"
                && !b.targets.is_empty()
        })
        .map(|b| b.remote.as_str())
        .collect::<Vec<_>>()
        .join(", ");
    let d = draft("bookmark-delete", name, "");
    if remotes.is_empty() {
        t.start_review(d);
        return;
    }
    let mut menu = Menu::new(format!("Delete {name}"), format!("Tracked on {remotes}"));
    menu.items.push(
        Item::new(
            &icons::TRASH,
            "Delete locally",
            "Keep the remote bookmarks until a future push",
            review(d.clone()),
        )
        .key("l"),
    );
    menu.items.push(
        Item::new(
            &glyphs::WARNING,
            format!("Also delete on {remotes}"),
            "Push the deletion to every tracking remote. Local undo cannot reverse a push.",
            review(Draft { push: true, ..d }),
        )
        .key("r")
        .status("", Tone::Danger),
    );
    menu.show(t);
}

fn git(t: &mut Tab, op: Git) {
    if matches!(op, Git::Sync | Git::Publish | Git::Other) && t.revision().is_none() {
        t.error = Some("Select a revision first.".into());
        return;
    }
    let Some(config) = t.refs.config.as_ref() else {
        let id = if t.refs.stack.is_empty() {
            selected(t)
        } else {
            String::new()
        };
        t.refs.pending = Some(op);
        t.ask("remotes", &id, 0, "");
        return;
    };
    match op {
        Git::Menu => git_menu(t),
        Git::Sync => {
            t.refs.pending = Some(op);
            t.ask("trunk", &selected(t), 0, "");
        }
        Git::FetchAll => t.start_review(draft("git-fetch-all", "", "")),
        Git::Remotes => choose_remote(t, op),
        _ if config.default_remote.is_empty() => choose_remote(t, op),
        _ => at(t, op, &config.default_remote.clone()),
    }
}

pub fn receive(t: &mut Tab, kind: &str, value: serde_json::Value) {
    let Some(op) = t.refs.pending.take() else {
        return;
    };
    match kind {
        "remotes" => {
            let config: Config = match serde_json::from_value(value) {
                Ok(c) => c,
                Err(e) => {
                    t.error = Some(format!("Could not read Git remotes: {e}"));
                    return;
                }
            };
            if config.remotes.is_empty() {
                Menu::new(
                    "Git remotes",
                    "No Git remotes configured. Add a remote with jj git remote add.",
                )
                .show(t);
                return;
            }
            t.refs.config = Some(config);
            if t.refs.stack.is_empty() && !matches!(op, Git::Menu) {
                git_menu(t);
            }
            git(t, op);
        }
        "trunk" if matches!(op, Git::Sync) => {
            // A missing or already-current trunk can change after the fetch.
            // Only the post-fetch query may supply the actual rebase targets.
            if value["blocked"] == true {
                t.error = Some(
                    value["reason"]
                        .as_str()
                        .unwrap_or("Cannot rebase this stack.")
                        .into(),
                );
            } else if value["blocked"] == false
                || (value["source"].is_string() && value["destination"].is_string())
            {
                let remote = t.refs.config.as_ref().unwrap().default_remote.clone();
                if remote.is_empty() {
                    choose_remote(t, op);
                } else {
                    at(t, op, &remote);
                }
            } else {
                t.error = Some("Could not determine whether this stack can be rebased.".into());
            }
        }
        _ => {}
    }
}

fn fetch_all(config: &Config) -> Item {
    let names = config
        .remotes
        .iter()
        .map(|r| r.name.as_str())
        .collect::<Vec<_>>()
        .join(", ");
    Item::new(
        &icons::DOWNLOAD,
        "Fetch all remotes",
        names,
        Action::Git(Git::FetchAll),
    )
    .key("F")
}

fn git_menu(t: &mut Tab) {
    let config = t.refs.config.as_ref().unwrap();
    let mut menu = Menu::new("Git", context(t));
    let remote = if config.default_remote.is_empty() {
        "a remote"
    } else {
        &config.default_remote
    };
    if t.revision().is_some() {
        let title = match config.names.as_slice() {
            [name] if config.advance => format!("Advance {name} and push"),
            [name] => format!("Push {name}"),
            _ => "Publish change".into(),
        };
        let detail = match config.names.len() {
            0 => format!("Name a bookmark and push it to {remote}"),
            1 => format!("Publish the selected revision to {remote}"),
            _ => format!(
                "Choose from {} or use another name",
                config.names.join(", ")
            ),
        };
        menu.items.push(
            Item::new(
                &icons::CLOUD_UPLOAD,
                title,
                detail,
                Action::Git(Git::Publish),
            )
            .key("p"),
        );
        if !config.names.is_empty() {
            menu.items.push(
                Item::new(
                    &icons::PENCIL_LINE,
                    "Push under another name",
                    "Create or move a named bookmark here",
                    Action::Git(Git::Other),
                )
                .key("n"),
            );
        }
    }
    menu.items.push(
        Item::new(
            &icons::DOWNLOAD,
            format!("Fetch from {remote}"),
            "Update bookmarks and commits",
            Action::Git(Git::Fetch),
        )
        .key("f"),
    );
    if config.remotes.len() > 1 {
        menu.items.push(fetch_all(config));
    }
    if t.revision().is_some() {
        menu.items.push(
            Item::new(
                &icons::REFRESH,
                "Sync with trunk",
                format!("Fetch from {remote}, then preview rebasing this stack onto trunk()"),
                Action::Git(Git::Sync),
            )
            .key("s"),
        );
    }
    menu.items.push(
        Item::new(
            &icons::SERVER,
            "Git remotes",
            "Fetch or push a specific bookmark",
            Action::Git(Git::Remotes),
        )
        .key("r"),
    );
    menu.show(t);
}

fn choose_remote(t: &mut Tab, op: Git) {
    let config = t.refs.config.as_ref().unwrap();
    let title = match op {
        Git::Remotes => "Git remotes",
        Git::Sync => "Sync with trunk · Fetch from",
        Git::Fetch => "Fetch from",
        _ => "Push to",
    };
    let mut menu = Menu::new(title, "Choose a remote");
    if matches!(op, Git::Remotes) && config.remotes.len() > 1 {
        menu.items.push(fetch_all(config));
    }
    for r in &config.remotes {
        let mut item = Item::new(
            &icons::SERVER,
            &r.name,
            &r.url,
            Action::At(op.clone(), r.name.clone()),
        );
        if r.name == config.default_remote {
            item = item.status("Default", Tone::Good);
        }
        menu.items.push(item);
    }
    menu.show(t);
}

fn at(t: &mut Tab, op: Git, remote: &str) {
    let config = t.refs.config.as_ref().unwrap();
    match op {
        Git::Fetch | Git::Sync => t.start_review(Draft {
            id: selected(t),
            sync: matches!(op, Git::Sync),
            ..draft("git-fetch", "", remote)
        }),
        Git::Remotes => {
            let url = config
                .remotes
                .iter()
                .find(|r| r.name == remote)
                .map_or("", |r| r.url.as_str());
            let mut menu = Menu::new(remote, url);
            menu.items.push(
                Item::new(
                    &icons::DOWNLOAD,
                    "Fetch",
                    "Update bookmarks and commits from this remote",
                    Action::At(Git::Fetch, remote.into()),
                )
                .key("f"),
            );
            menu.items.push(
                Item::new(
                    &icons::CLOUD_UPLOAD,
                    "Push bookmark",
                    "Choose a local bookmark or a pending deletion",
                    Action::PushList(remote.into()),
                )
                .key("p"),
            );
            menu.show(t);
        }
        Git::Push(name) => t.start_review(draft("git-push", &name, remote)),
        Git::Publish | Git::Other => {
            let other = Action::Edit(Field::Publish(remote.into()));
            let publish = |name: &str| Draft {
                id: selected(t),
                ..draft("git-publish", name, remote)
            };
            if matches!(op, Git::Other) || config.names.is_empty() {
                run(t, other);
            } else if let [name] = config.names.as_slice() {
                t.start_review(publish(name));
            } else {
                let mut menu = Menu::new(format!("Publish to {remote}"), context(t));
                let detail = if config.advance {
                    "Advance to the selected revision and push"
                } else {
                    "Already on the selected revision"
                };
                for name in &config.names {
                    menu.items.push(Item::new(
                        &icons::BRANCH,
                        name,
                        detail,
                        review(publish(name)),
                    ));
                }
                menu.items.push(
                    Item::new(
                        &icons::PENCIL_LINE,
                        "Other name…",
                        "Create or move a bookmark by name",
                        other,
                    )
                    .key("n"),
                );
                menu.show(t);
            }
        }
        _ => unreachable!(),
    }
}

fn push_list(t: &mut Tab, remote: &str) {
    let mut menu = Menu::new(format!("Push to {remote}"), "Choose a bookmark");
    for (name, group) in groups(t) {
        let there = group.remotes.iter().find(|b| b.remote == remote);
        if group.local.is_none() && !there.is_some_and(|b| b.tracked) {
            continue;
        }
        let push = Action::At(Git::Push(name.into()), remote.into());
        // The bridge rechecks the route against current refs before preparing
        // git-push, including resolving targets outside the loaded graph.
        let item = if group.local.is_some_and(|l| l.conflict) || there.is_some_and(|b| b.conflict) {
            Item::new(
                &glyphs::WARNING,
                name,
                "Review the conflict before pushing",
                Action::Bookmark(name.into()),
            )
            .status("Conflicted", Tone::Danger)
        } else if group.local.is_none() {
            Item::new(&icons::TRASH, name, "Deleted locally", push)
                .status("Push deletion", Tone::Danger)
        } else if there.is_some_and(|b| !b.tracked) {
            Item::new(
                &icons::LINK,
                name,
                format!("Track {name}@{remote} first, then push"),
                review(draft("bookmark-track", name, remote)),
            )
            .status("Untracked", Tone::Warning)
        } else if there.is_none() && group.remotes.iter().any(|b| b.tracked) {
            Item::new(
                &icons::CLOUD_UPLOAD,
                name,
                format!("Track {name}@{remote}, then publish this bookmark"),
                push,
            )
        } else {
            let (status, tone) = there.map_or(("New on remote".into(), Tone::Good), |b| {
                sync_state(group.local, b)
            });
            Item::new(&icons::BRANCH, name, "Push this bookmark", push).status(status, tone)
        };
        menu.items.push(item);
    }
    if menu.items.is_empty() {
        menu.detail = "No local bookmarks or pending deletions to push.".into();
    }
    menu.show(t);
}

const NAME: &str = "refs-name";
const FILTER: &str = "refs-filter";
const ROW: f32 = 56.;

pub fn key(s: &mut State, e: &KeyEvent, tx: &mut Tx) -> bool {
    let typing = s
        .tab()
        .refs
        .stack
        .last()
        .is_some_and(|menu| menu.field.is_some())
        || tx.focus_within(FILTER);
    let action = s.bindings.action(if typing { "prompt" } else { "menu" }, e);
    let action = action.as_deref();
    match action {
        Some("pending" | "ignore") => return true,
        Some("help") => {
            if !tx.key_repeat() {
                s.popup(crate::Popup::Help);
            }
            return true;
        }
        _ => {}
    }
    let t = s.tab_mut();
    let repeat = tx.key_repeat();
    let text = match &e.key {
        Key::Text(c) => c.as_str(),
        _ => "",
    };
    if e.key == Key::Escape {
        if !repeat {
            if t.refs.pending.is_none()
                && let Some(menu) = t.refs.stack.last_mut()
                && menu.searchable()
                && (tx.focus_within(FILTER) || !menu.input.text.is_empty())
            {
                tx.blur();
                menu.input = TextEdit::default();
                menu.filter();
            } else {
                back(t);
            }
        }
        return true;
    }
    if t.refs.pending.is_some() || t.refs.stack.is_empty() {
        // A quick "g p" may arrive before the remote discovery reply.
        if !repeat && t.query_loading && matches!(t.refs.pending, Some(Git::Menu)) {
            t.refs.pending = Some(match text {
                "p" => Git::Publish,
                "n" => Git::Other,
                "f" => Git::Fetch,
                "F" => Git::FetchAll,
                "s" => Git::Sync,
                "r" => Git::Remotes,
                _ => Git::Menu,
            });
        }
        return true;
    }
    let menu = t.refs.stack.last_mut().unwrap();
    let n = menu.visible.len();
    let last = n.saturating_sub(1);
    let index = menu.cursor.unwrap_or(0);
    let step = |down| match (menu.cursor, down) {
        (Some(i), true) if i < last => i + 1,
        (Some(i), false) if i > 0 => i - 1,
        (_, true) => 0,
        (_, false) => last,
    };
    let to = match e.key {
        Key::Down => Some(step(true)),
        Key::Up => Some(step(false)),
        Key::PageDown => Some((index + 8).min(last)),
        Key::PageUp => Some(index.saturating_sub(8)),
        Key::Home if !typing => Some(0),
        Key::End if !typing => Some(last),
        Key::Tab if matches!(menu.field, Some(Field::Set)) => Some(step(!e.mods.shift)),
        _ if matches!(action, Some("up" | "down")) => Some(step(action == Some("down"))),
        _ if matches!(menu.field, Some(Field::Set))
            && matches!(action, Some("next-completion" | "previous-completion")) =>
        {
            Some(step(action == Some("next-completion")))
        }
        _ => None,
    };
    if let Some(i) = to {
        menu.select(i);
    } else if e.key == Key::Enter || (!typing && e.key == Key::Right) {
        if !repeat {
            submit(t);
        }
    } else if typing {
        return false;
    } else if repeat {
        return true;
    } else if e.key == Key::Left || action == Some("back") {
        back(t);
    } else if menu.searchable() && (text == "/" || e.key == Key::Command('f')) {
        tx.focus_when_shown(FILTER, false);
    } else if menu.bookmarks && text == "B" {
        bookmarks(t, true);
    } else if menu.bookmarks && text == "r" {
        git(t, Git::Remotes);
    } else if text.len() == 1
        && let Some(i) = menu.visible.iter().position(|&i| menu.items[i].key == text)
    {
        menu.select(i);
        submit(t);
    } else {
        return false;
    }
    true
}

fn input(menu: &Menu, dark: bool) -> El {
    let editing = menu.field.is_some();
    let title = match menu.field {
        Some(Field::Set) => "New or existing bookmark name",
        Some(Field::Rename(_)) => "New bookmark name",
        Some(Field::Publish(_)) => "Bookmark to publish",
        None if menu.bookmarks => "Filter by name, revision or sync state…",
        None => "Filter choices…",
    };
    let field = TextInput::new(&menu.input)
        .width(None)
        .height(36.)
        .label(title)
        .placeholder(title)
        .leading_icon(if editing {
            &icons::BRANCH
        } else {
            &icons::MAGNIFYING_GLASS
        })
        .on_edit(|s: &mut State| &mut s.tab_mut().refs.stack.last_mut().unwrap().input)
        .on_change(|s: &mut State, _| {
            let t = s.tab_mut();
            t.error = None;
            t.refs.stack.last_mut().unwrap().filter();
        })
        .on_submit(|s: &mut State, _| submit(s.tab_mut()))
        .build(rune_theme_opencode::kit(dark));
    let field = if editing {
        // Also restore focus on remount after leaving a review or another tab.
        field
            .key(NAME)
            .on_mount(|_: &mut State, tx| tx.focus_when_shown(NAME, false))
    } else {
        field.key(FILTER)
    };
    col()
        .key("refs-input")
        .w_full()
        .px(18.)
        .pb(14.)
        .child(field)
}

fn option(menu: &Menu, index: usize, p: Palette) -> El {
    let item = &menu.items[menu.visible[index]];
    let active = menu.cursor == Some(index);
    let ink = match item.tone {
        Tone::Good => p.accent,
        Tone::Warning => p.warning,
        Tone::Danger => p.danger,
        Tone::Normal => p.muted,
    };
    let color = if item.tone == Tone::Danger && item.status.is_empty() {
        p.danger
    } else {
        p.text
    };
    let mut entry = row()
        .role("option")
        .label(format!("{}  {}  {}", item.title, item.detail, item.status))
        .a11y_selected(active)
        .w_full()
        .h(ROW)
        .items_center()
        .pl(18.)
        .pr(20.)
        .gap(12.)
        .cursor(Cursor::Pointer)
        .fill(if active { p.selected } else { p.panel })
        .hover_fill(if active {
            p.selected.mix(p.accent, 0.07)
        } else {
            p.hover
        })
        .press_fill(p.selected.mix(p.accent, 0.14))
        .on_press(move |s: &mut State| {
            let t = s.tab_mut();
            let menu = t.refs.stack.last_mut().unwrap();
            menu.select(index);
            submit(t);
        })
        .child(
            icon(item.glyph, 18.).color(if active && item.tone == Tone::Normal {
                p.accent
            } else {
                ink
            }),
        )
        .child(
            col()
                .grow(1.)
                .min_w(0.)
                .gap(3.)
                .child(
                    label(&item.title, 13.5, 600., color)
                        .truncate_middle()
                        .help_when_truncated(&item.title),
                )
                .child(
                    label(&item.detail, 12., 450., p.muted)
                        .truncate()
                        .help_when_truncated(&item.detail),
                ),
        );
    if active {
        entry = entry.border_sides([0., 0., 0., 3.], p.accent);
    }
    if !item.status.is_empty() {
        entry = entry.child(
            label(&item.status, 12., 550., ink)
                .key("status")
                .max_w(310.)
                .truncate()
                .help_when_truncated(&item.status),
        );
    }
    if !item.key.is_empty() {
        let key = if item.key == "F" { "Shift F" } else { item.key };
        entry = entry.shortcut_hint(key).child(
            row()
                .key("shortcut")
                .h(22.)
                .min_w(24.)
                .px(6.)
                .radius(5.)
                .center()
                .fill(p.raised)
                .child(mono(key, 12., p.muted)),
        );
    }
    entry.child(icon(&glyphs::CHEVRON_RIGHT, 14.).color(if active { p.accent } else { p.dim }))
}

fn choices(menu: &Menu, height: f32, p: Palette) -> El {
    let count = menu.visible.len();
    let viewport = col().key("refs-scroll").w_full().h(height);
    if count == 0 {
        let message = if matches!(menu.field, Some(Field::Set)) {
            "Enter a new name to create a bookmark here."
        } else if menu.items.is_empty() {
            "No bookmarks yet. Set a bookmark on the selected revision."
        } else {
            "No matches"
        };
        return viewport.center().child(label(message, 13., 500., p.muted));
    }
    let selected = menu.cursor.map(|i| format!("ref-{i}"));
    viewport
        .scroll(ScrollSpec::default())
        .child(
            col()
                .key("refs-rows")
                .w_full()
                .role("listbox")
                .label(&menu.title)
                .growth(GrowthSpec::default())
                .virtual_rows(
                    count,
                    ROW,
                    |_: &State, i| format!("ref-{i}").into(),
                    move |s: &State, i| option(s.tab().refs.stack.last().unwrap(), i, p),
                )
                .virtual_rows_version(count)
                .virtual_row_set_pos(move |i| Some((i + 1, Some(count))))
                .reveal_selected(true)
                .virtual_selected_row(selected.as_deref()),
        )
        .scroll_bar_styled(ScrollBarStyle::native(p.dim.alpha(0.55), p.muted).inside())
}

fn footer(menu: &Menu, p: Palette) -> El {
    let mut bar = row()
        .key("refs-footer")
        .h(52.)
        .items_center()
        .gap(10.)
        .px(18.);
    if let Some(field) = &menu.field {
        let (hint, action) = match field {
            Field::Set => (
                "Tab or ↑ ↓  Complete name",
                if menu.moving() {
                    "Review move"
                } else {
                    "Review creation"
                },
            ),
            Field::Rename(_) => ("Enter  Review", "Review rename"),
            Field::Publish(_) => ("Enter  Review", "Review publish"),
        };
        let next = primary("refs-submit", action, p, |s| submit(s.tab_mut()));
        bar = bar
            .child(label(hint, 12., 500., p.muted))
            .child(spacer())
            .child(if menu.input.text.trim().is_empty() {
                next.inert().disabled(true).opacity(0.5)
            } else {
                next
            });
    } else {
        if !menu.items.is_empty() {
            let hint = if menu.searchable() {
                "↑ ↓  Select      Enter  Open      /  Filter"
            } else {
                "↑ ↓  Select      Enter  Open"
            };
            bar = bar.child(label(hint, 12., 500., p.muted));
        }
        bar = bar.child(spacer());
        if let Some(i) = menu.cursor {
            bar = bar.child(mono(
                &format!("{} / {}", i + 1, menu.visible.len()),
                12.,
                p.muted,
            ));
        }
    }
    bar
}

pub fn view(s: &State, cx: &mut Cx<State>, dark: bool) -> El {
    let t = s.tab();
    let p = Palette::new(dark);
    let page = col()
        .key("refs-page")
        .instant_changes()
        .w_full()
        .h_full()
        .shrink()
        .min_h(0.)
        .fill(p.bg)
        .center()
        .padding(20.);
    let back = control("refs-back", "Back", p)
        .fill(p.raised)
        .shortcut_hint("Esc")
        .help("Back · Esc")
        .child(icon(&glyphs::CHEVRON_LEFT, 14.).color(p.muted))
        .child(label("Esc", 12., 500., p.muted))
        .on_press(|s: &mut State| back(s.tab_mut()));
    let waiting = t.refs.pending.is_some();
    let menu = t.refs.stack.last().filter(|_| !waiting);
    let (width, height) = cx.window_size();
    let max_width = if menu.is_some_and(|m| m.searchable() || matches!(m.field, Some(Field::Set))) {
        840.
    } else {
        660.
    };
    let mut card = col()
        .key(format!("refs-panel-{}-{}", s.active, t.refs.stack.len()))
        .w((width - 52.).min(max_width))
        .min_h(0.)
        .fill(p.panel)
        .radius(12.)
        .clip_rounded(12.)
        .border(1., p.line)
        .shadow(12., 32., p.bg.alpha(0.4));
    if let Some(menu) = menu {
        let mut heading = row()
            .key("refs-heading")
            .h(76.)
            .px(18.)
            .items_center()
            .gap(12.)
            .child(back)
            .child(
                col()
                    .grow(1.)
                    .min_w(0.)
                    .gap(4.)
                    .child(
                        label(&menu.title, 17., 650., p.text)
                            .truncate_middle()
                            .help_when_truncated(&menu.title),
                    )
                    .child(
                        label(&menu.detail, 12.5, 470., p.muted)
                            .truncate()
                            .help_when_truncated(&menu.detail),
                    ),
            );
        if menu.bookmarks {
            heading = heading.child(
                button("refs-remotes", "Git remotes", p, |s| {
                    git(s.tab_mut(), Git::Remotes)
                })
                .shortcut_hint("r")
                .child(mono("r", 11., p.muted)),
            );
            if t.revision().is_some() {
                heading = heading.child(
                    primary("refs-set", "Set bookmark", p, |s| {
                        bookmarks(s.tab_mut(), true)
                    })
                    .shortcut_hint("Shift B")
                    .child(mono("B", 11., p.on_accent)),
                );
            }
        }
        card = card.child(heading);
        let field = menu.field.is_some() || menu.searchable();
        if field {
            card = card.child(input(menu, dark));
        }
        if !menu.items.is_empty() || menu.bookmarks || matches!(menu.field, Some(Field::Set)) {
            let available = height
                - 250.
                - if field { 50. } else { 0. }
                - if t.error.is_some() { 90. } else { 0. };
            let rows = (menu.items.len().max(1) as f32 * ROW).min(available.max(ROW));
            card = card
                .child(rule(p).key("refs-list-rule"))
                .child(choices(menu, rows, p));
        }
        if !menu.items.is_empty() || menu.field.is_some() {
            card = card
                .child(rule(p).key("refs-footer-rule"))
                .child(footer(menu, p));
        }
    } else {
        let message = if t.error.is_some() {
            "Git request failed"
        } else if t.refs.config.is_some() {
            "Checking stack against trunk…"
        } else {
            "Loading Git remotes…"
        };
        card = card.child(
            row()
                .h(70.)
                .px(18.)
                .items_center()
                .gap(14.)
                .child(back)
                .child(label(message, 15., 600., p.text)),
        );
    }
    if let Some(error) = &t.error {
        card = card.child(
            col()
                .key("refs-error")
                .max_h(90.)
                .scroll(ScrollSpec::default())
                .child(
                    col().px(18.).py(14.).child(
                        label(error, 13., 500., p.danger)
                            .w_full()
                            .wrap_anywhere()
                            .selectable(true),
                    ),
                )
                .scroll_bar_styled(ScrollBarStyle::native(p.dim.alpha(0.55), p.muted).inside()),
        );
    }
    page.child(card)
}

#[cfg(test)]
mod tests {
    use super::*;
    use rune::{App, AppSpec, Env};
    use serde_json::json;

    #[test]
    fn virtual_bookmarks_reveal_filter_and_restore_the_selection() {
        let size = (920., 600.);
        let mut rt = App::new(AppSpec::new(
            "refs",
            size,
            || {
                let mut s = State::default();
                let mut t = Tab::default();
                t.snapshot.revisions.push(Default::default());
                t.snapshot.bookmarks = (0..1000).map(|i| serde_json::from_value(json!({
                    "name": format!("topic-{i:03}"), "remote": "", "targets": ["abcd"], "conflict": false
                })).unwrap()).collect();
                open(&mut t, "bookmarks");
                s.tabs.push(t);
                s
            },
            |s, cx| view(s, cx, false),
        )).on_key_capture(key).headless_runtime(size, Env::default());
        rt.frame(0.016);
        assert!(rt.find("ref-999").is_none());
        rt.key(Key::End.into());
        rt.frame(0.016);
        assert!(rt.find("ref-999").is_some());
        rt.click("ref-999");
        assert_eq!(rt.state.tab().refs.stack.last().unwrap().title, "topic-999");
        rt.key(Key::Escape.into());
        rt.frame(0.016);
        assert!(rt.find("ref-999").is_some());
        rt.key(Key::Text("/".into()).into());
        rt.frame(0.016);
        rt.paste("TOPIC-42");
        rt.frame(0.016);
        assert_eq!(rt.state.tab().refs.stack.last().unwrap().visible.len(), 10);
        rt.key(Key::Down.into());
        rt.frame(0.016);
        assert_eq!(rt.state.tab().refs.stack.last().unwrap().cursor, Some(1));
        rt.key(Key::Enter.into());
        rt.frame(0.016);
        assert_eq!(rt.state.tab().refs.stack.last().unwrap().title, "topic-421");
        rt.key(Key::Escape.into());
        rt.frame(0.016);
        rt.click("refs-set");
        rt.frame(0.016);
        rt.paste("topic-76");
        rt.frame(0.016);
        assert_eq!(rt.state.tab().refs.stack.last().unwrap().visible.len(), 10);
        rt.key(Key::Tab.into());
        rt.frame(0.016);
        rt.key(Key::Tab.into());
        rt.frame(0.016);
        assert_eq!(
            rt.state.tab().refs.stack.last().unwrap().input.text,
            "topic-761"
        );
    }

    #[test]
    fn conflicted_bookmark_uses_real_remote_targets_and_hides_counts() {
        let mut t = Tab::default();
        t.snapshot.bookmarks = serde_json::from_value(json!([
            {"name":"topic","remote":"","targets":["left","right"],"conflict":true},
            {"name":"topic","remote":"git","targets":["left"],"conflict":false,"tracked":true},
            {"name":"topic","remote":"origin","targets":["right"],"conflict":false,"tracked":true,"ahead":7},
            {"name":"topic","remote":"fork","targets":["left"],"conflict":false,"tracked":false}
        ])).unwrap();
        open(&mut t, "bookmarks");
        let list = t.refs.stack.last().unwrap();
        assert_eq!(list.items.len(), 1);
        assert_eq!(
            list.items[0].status,
            "Conflicted with origin   ·   Untracked on fork"
        );
        submit(&mut t);
        let choices = &t.refs.stack.last().unwrap().items;
        for (title, id) in [("Keep local", "left"), ("Set to topic@origin", "right")] {
            let choice = choices.iter().find(|item| item.title == title).unwrap();
            assert!(
                matches!(&choice.action, Action::Review(d) if d.kind == "bookmark-move" && d.id == id)
            );
        }
        assert!(!choices.iter().any(|item| item.title.starts_with("Push")));
        delete(&mut t, "topic");
        let options = t.refs.stack.last().unwrap();
        assert_eq!(options.detail, "Tracked on origin");
        assert!(matches!(&options.items[0].action, Action::Review(d) if !d.push));
        assert!(matches!(&options.items[1].action, Action::Review(d) if d.push));
    }

    #[test]
    fn sync_only_offers_a_fetch_after_a_nonblocking_preflight() {
        let mut t = Tab::default();
        t.refs.config = Some(
            serde_json::from_value(json!({
                "remotes": [{"name":"one","url":"."},{"name":"two","url":".."}],
                "defaultRemote":"", "names":[], "advance":false, "suggested":""
            }))
            .unwrap(),
        );
        t.refs.pending = Some(Git::Sync);
        receive(
            &mut t,
            "trunk",
            json!({"blocked":true,"reason":"Immutable"}),
        );
        assert_eq!(t.error.as_deref(), Some("Immutable"));
        assert!(t.refs.stack.is_empty() && t.draft.is_none());
        t.refs.pending = Some(Git::Sync);
        receive(
            &mut t,
            "trunk",
            json!({"blocked":false,"reason":"Already current"}),
        );
        assert_eq!(t.refs.stack.last().unwrap().items.len(), 2);
        assert!(t.error.is_none() && t.draft.is_none());
    }
}
