use serde::{Deserialize, Serialize};
use std::{
    env, fs,
    io::{self, Write},
    path::{Path, PathBuf},
};

#[derive(Default, Deserialize, Serialize)]
#[serde(default)]
pub struct Prefs {
    pub dark: Option<bool>,
    pub theme: Option<String>,
    pub revsets: std::collections::HashMap<String, Vec<String>>,
    pub recent: Vec<String>,
    pub ratio: Option<f32>,
    #[serde(flatten)]
    extra: serde_json::Map<String, serde_json::Value>,
    #[serde(skip)]
    pub error: Option<String>,
    #[serde(skip)]
    store: Option<Store>,
}

// Only a successful load (including a missing file) grants permission to save.
struct Store {
    file: PathBuf,
    original: Option<Vec<u8>>,
}

pub fn path() -> Option<PathBuf> {
    if cfg!(test) {
        return None;
    }
    if let Some(dir) = env::var_os("JJ_EVOLVED_DESKTOP_CONFIG") {
        return (!dir.is_empty()).then(|| PathBuf::from(dir).join("preferences.json"));
    }
    let base = if cfg!(windows) {
        PathBuf::from(env::var_os("APPDATA")?)
    } else if cfg!(target_os = "macos") {
        env::home_dir()?.join("Library/Application Support")
    } else {
        env::var_os("XDG_CONFIG_HOME")
            .map(PathBuf::from)
            .or_else(|| env::home_dir().map(|p| p.join(".config")))?
    };
    Some(base.join("jj-evolved/desktop.json"))
}

fn read(file: &Path) -> io::Result<Option<Vec<u8>>> {
    match file.symlink_metadata() {
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
        Ok(meta) if !meta.is_file() => Err(io::Error::other("expected a regular file")),
        Ok(_) => fs::read(file).map(Some),
    }
}

impl Store {
    fn load(path: &Path) -> io::Result<Prefs> {
        // Replace a symlink's target, never the link itself.
        let file = if path.is_symlink() {
            path.canonicalize()?
        } else {
            path.to_owned()
        };
        let original = read(&file)?;
        let mut prefs: Prefs = match &original {
            Some(bytes) => serde_json::from_slice(bytes)?,
            None => Prefs::default(),
        };
        prefs.store = Some(Self { file, original });
        Ok(prefs)
    }

    fn replace(&mut self, prefs: &mut Prefs) -> io::Result<()> {
        fs::create_dir_all(self.file.parent().unwrap())?;
        // Lock a stable sibling: the preferences inode changes on every save.
        let lock = fs::File::options()
            .write(true)
            .create(true)
            .truncate(false)
            .open(self.file.with_added_extension("lock"))?;
        lock.try_lock()?;
        let result = self.replace_locked(prefs);
        // A concurrent fork can keep the file description alive until exec.
        // Explicitly release the lock even on errors so a second save can start.
        result.and(lock.unlock())
    }

    fn replace_locked(&mut self, prefs: &mut Prefs) -> io::Result<()> {
        let current = read(&self.file)?;
        let merged = if current == self.original {
            None
        } else {
            // Another instance saved since we loaded. Only apply our local
            // changes to its settings. Never recreate a deleted file, or
            // replace malformed JSON with defaults.
            let disk = current
                .as_deref()
                .ok_or_else(|| io::Error::other("preferences were deleted"))?;
            let mut latest: Prefs = serde_json::from_slice(disk)?;
            let base = self
                .original
                .as_deref()
                .map(serde_json::from_slice)
                .transpose()?
                .unwrap_or_default();
            latest.merge(&base, prefs);
            Some(latest)
        };
        let bytes = serde_json::to_vec_pretty(merged.as_ref().unwrap_or(prefs))?;
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        let tmp = self
            .file
            .with_added_extension(format!("{}.{stamp}.tmp", std::process::id()));
        let mut options = fs::File::options();
        options.write(true).create_new(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
        let mut out = options.open(&tmp)?;
        let result = (|| {
            out.write_all(&bytes)?;
            out.sync_all()?;
            drop(out);
            if read(&self.file)? != current {
                return Err(io::Error::other(
                    "file changed on disk during save; try again",
                ));
            }
            // On Unix, rename can replace even a read-only destination.
            if current.is_some() && self.file.metadata()?.permissions().readonly() {
                return Err(io::Error::other("file is read-only"));
            }
            fs::rename(&tmp, &self.file)
        })();
        if let Err(error) = result {
            let _ = fs::remove_file(tmp);
            return Err(error);
        }
        self.original = Some(bytes);
        if let Some(latest) = merged {
            *prefs = latest;
        }
        #[cfg(unix)]
        fs::File::open(self.file.parent().unwrap())?.sync_all()?;
        Ok(())
    }
}

impl Prefs {
    pub fn load() -> Self {
        path().as_deref().map(Self::load_from).unwrap_or_default()
    }

    fn load_from(file: &Path) -> Self {
        Store::load(file).unwrap_or_else(|error| Self {
            error: Some(format!(
                "Cannot load {}: {error}. Using defaults without saving.",
                file.display()
            )),
            ..Self::default()
        })
    }

    pub fn save(&mut self) {
        let Some(mut store) = self.store.take() else {
            return;
        };
        self.error = store
            .replace(self)
            .err()
            .map(|error| format!("Cannot save {}: {error}", store.file.display()));
        self.store = Some(store);
    }

    fn merge(&mut self, base: &Self, local: &Self) {
        if local.theme != base.theme || local.dark != base.dark {
            self.theme.clone_from(&local.theme);
            self.dark = local.dark;
        }
        if local.ratio != base.ratio {
            self.ratio = local.ratio;
        }
        // Local edits promote entries to the front. Replay just that prefix
        // so old items do not displace another window's recent work.
        fn promote(disk: &mut Vec<String>, base: &[String], local: &[String], cap: usize) {
            let n = (0..local.len())
                .find(|&n| {
                    base.iter()
                        .filter(|s| !local[..n].contains(s))
                        .take(local.len() - n)
                        .eq(&local[n..])
                })
                .unwrap_or(local.len());
            disk.retain(|s| !local[..n].contains(s));
            disk.splice(..0, local[..n].iter().cloned());
            disk.truncate(cap);
        }
        if local.recent != base.recent {
            promote(&mut self.recent, &base.recent, &local.recent, 16);
        }
        for (path, expressions) in &local.revsets {
            let old = base
                .revsets
                .get(path)
                .map(Vec::as_slice)
                .unwrap_or_default();
            if old != expressions {
                promote(
                    self.revsets.entry(path.clone()).or_default(),
                    old,
                    expressions,
                    50,
                );
            }
        }
    }

    pub fn remember(&mut self, path: &str) {
        if self.recent.first().is_some_and(|r| r == path) {
            return;
        }
        self.recent.retain(|p| p != path);
        self.recent.insert(0, path.to_owned());
        self.recent.truncate(16);
        self.save();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct ConfigDir(PathBuf);

    impl ConfigDir {
        fn new(name: &str) -> Self {
            let dir =
                env::temp_dir().join(format!("jj-desktop-prefs-{}-{name}", std::process::id()));
            fs::create_dir(&dir).unwrap();
            Self(dir)
        }
    }

    impl Drop for ConfigDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn invalid_or_unreadable_preferences_never_enable_automatic_writes() {
        let dir = ConfigDir::new("invalid");
        let file = dir.0.join("desktop.json");
        for invalid in ["{", "[]", r#"{"recent":false}"#] {
            fs::write(&file, invalid).unwrap();
            let mut prefs = Prefs::load_from(&file);
            assert!(prefs.error.as_deref().unwrap().contains("desktop.json"));
            prefs.remember("repo");
            assert_eq!(fs::read_to_string(&file).unwrap(), invalid);
            assert_eq!(prefs.recent, ["repo"]);
        }
        fs::remove_file(&file).unwrap();
        fs::create_dir(&file).unwrap();
        let mut prefs = Prefs::load_from(&file);
        assert!(prefs.error.is_some());
        fs::remove_dir(&file).unwrap();
        prefs.remember("repo");
        assert!(!file.exists());
    }

    #[test]
    fn saves_replace_the_file_and_preserve_legacy_and_unknown_settings() {
        let dir = ConfigDir::new("save");
        let file = dir.0.join("nested/preferences.json");
        let mut prefs = Prefs::load_from(&file);
        assert!(prefs.error.is_none());
        prefs.remember("repo");
        assert_eq!(prefs.error, None);
        let before = dir.0.join("before");
        fs::hard_link(&file, &before).unwrap();
        prefs.remember("second");
        assert_eq!(prefs.error, None);
        assert_eq!(Prefs::load_from(&before).recent, ["repo"]);
        assert_eq!(Prefs::load_from(&file).recent, ["second", "repo"]);

        fs::write(&file, r#"{"dark":false,"future":{"option":1}}"#).unwrap();
        let mut prefs = Prefs::load_from(&file);
        prefs.remember("repo");
        assert_eq!(prefs.error, None);
        let json: serde_json::Value = serde_json::from_slice(&fs::read(&file).unwrap()).unwrap();
        assert_eq!(json["dark"], false);
        assert_eq!(json["future"]["option"], 1);
        assert!(json.get("store").is_none() && json.get("error").is_none());
    }

    #[test]
    fn failed_replacement_preserves_read_only_file_and_cleans_up_staging() {
        let dir = ConfigDir::new("readonly");
        let file = dir.0.join("desktop.json");
        fs::write(&file, "{}").unwrap();
        let original = file.metadata().unwrap().permissions();
        let mut readonly = original.clone();
        readonly.set_readonly(true);
        fs::set_permissions(&file, readonly).unwrap();
        let mut prefs = Prefs::load_from(&file);
        prefs.remember("one");
        fs::set_permissions(&file, original).unwrap();
        assert!(prefs.error.is_some());
        assert_eq!(fs::read_to_string(&file).unwrap(), "{}");
        assert!(fs::read_dir(&dir.0).unwrap().all(|entry| {
            !entry
                .unwrap()
                .file_name()
                .to_string_lossy()
                .ends_with(".tmp")
        }));
        prefs.save();
        assert_eq!(prefs.error, None);
        assert_eq!(Prefs::load_from(&file).recent, ["one"]);
    }

    #[test]
    fn concurrent_instances_preserve_recent_work_and_unrelated_settings() {
        let dir = ConfigDir::new("stale");
        let file = dir.0.join("desktop.json");
        let mut first = Prefs::load_from(&file);
        let mut stale = Prefs::load_from(&file);
        first.theme = Some("tokyonight".into());
        first.revsets.insert("one".into(), vec!["mine()".into()]);
        first.remember("one");
        stale.ratio = Some(0.57);
        stale
            .revsets
            .insert("one".into(), vec!["bookmarks()".into()]);
        stale.remember("two");
        assert!(stale.error.is_none());
        assert_eq!(stale.theme.as_deref(), Some("tokyonight"));
        first.remember("three");
        stale.remember("one");
        assert!(stale.error.is_none());
        let saved = Prefs::load_from(&file);
        assert_eq!(saved.recent, ["one", "three", "two"]);
        assert_eq!(saved.ratio, Some(0.57));
        assert_eq!(saved.revsets["one"], ["bookmarks()", "mine()"]);
        fs::write(&file, "{").unwrap();
        stale.remember("four");
        assert!(stale.error.is_some());
        assert_eq!(fs::read_to_string(&file).unwrap(), "{");
    }
}
