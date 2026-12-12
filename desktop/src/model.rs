use serde::{Deserialize, Serialize};
use std::collections::HashSet;

#[derive(Clone, Debug, Deserialize)]
pub struct AuthorTimestamp {
    pub short: String,
    pub full: String,
}

#[derive(Clone, Debug, Deserialize, Default)]
#[serde(rename_all = "camelCase")]
pub struct Revision {
    pub commit_id: String,
    pub change_id: String,
    pub change_prefix: String,
    pub description: String,
    pub author: String,
    pub author_timestamp: Option<AuthorTimestamp>,
    pub bookmarks: String,
    pub tags: String,
    pub parents: Vec<String>,
    pub working_copy: bool,
    pub conflict: bool,
}

impl Revision {
    pub fn short(&self) -> &str {
        &self.change_id[..self.change_id.len().min(self.change_prefix.len().max(8))]
    }

    pub fn title(&self) -> &str {
        self.description
            .trim()
            .lines()
            .next()
            .unwrap_or("(no description)")
    }
}

#[derive(Debug, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SearchPage {
    pub revisions: Vec<Revision>,
    pub has_more: bool,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Bookmark {
    pub name: String,
    pub remote: String,
    pub targets: Vec<String>,
    pub conflict: bool,
    #[serde(default)]
    pub tracked: bool,
    #[serde(default)]
    pub local_only: bool,
    pub ahead: Option<u64>,
    pub behind: Option<u64>,
}

#[derive(Clone, Debug, Default, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Snapshot {
    pub root: String,
    pub revset: String,
    pub operation_id: String,
    pub revisions: Vec<Revision>,
    pub has_more: bool,
    pub bookmarks: Vec<Bookmark>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct File {
    pub status: String,
    pub path: String,
    pub source: Option<String>,
}

#[derive(Clone, Default, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Draft {
    pub kind: String,
    pub id: String,
    pub destination: String,
    pub description: String,
    pub descendants: bool,
    pub target: String,
    pub insert_before: String,
    pub files: Vec<String>,
    pub name: String,
    pub new_name: String,
    pub remote: String,
    pub push: bool,
    pub second_description: String,
    pub operation_id: String,
    #[serde(skip)]
    pub sync: bool,
}

impl Draft {
    pub fn network(&self) -> bool {
        self.kind.starts_with("git-") || (self.kind == "bookmark-delete" && self.push)
    }
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Recipient {
    pub change_id: String,
    pub title: String,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AbsorbPreview {
    pub recipients: Vec<Recipient>,
    pub rebased: usize,
    pub selected_remaining: usize,
    pub partial: HashSet<String>,
    pub remaining: Option<Vec<File>>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Review {
    pub token: u64,
    pub absorb: Option<Box<AbsorbPreview>>,
    pub summary: String,
    pub caution: Option<String>,
    pub before: Vec<Revision>,
    pub after: Vec<Revision>,
    pub moving: HashSet<String>,
    pub following: HashSet<String>,
    pub new_conflicts: usize,
}

impl Review {
    pub fn nothing_to_absorb(&self) -> bool {
        self.absorb
            .as_ref()
            .is_some_and(|a| a.recipients.is_empty())
    }
}
