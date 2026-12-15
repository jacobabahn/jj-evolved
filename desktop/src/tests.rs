//! Drive Rune's real input, view and worker loop without a window or GPU.
use crate::{Page, State, Tab, chrome, keys};
use rune::{App, AppSpec, Env, Key, KeyEvent, Mods, Runtime};
use std::{
    env, fs,
    path::PathBuf,
    process::{self, Command},
    sync::atomic::{AtomicUsize, Ordering},
    thread,
    time::{Duration, Instant},
};

pub(crate) fn have_jj() -> bool {
    let output = match Command::new("jj").arg("--version").output() {
        Ok(output) => output,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            eprintln!("Skipping desktop test: jj 0.47+ is required (jj not found)");
            return false;
        }
        Err(e) => panic!("Failed to run jj --version: {e}"),
    };
    assert!(output.status.success(), "jj --version failed: {output:?}");
    let version = String::from_utf8(output.stdout).unwrap();
    let version = version.trim();
    let mut parts = version.trim_start_matches("jj ").split('.');
    let mut number = || parts.next().unwrap().parse::<u32>().unwrap();
    if (number(), number()) < (0, 47) {
        eprintln!("Skipping desktop test: jj 0.47+ is required (found {version})");
        return false;
    }
    true
}

pub(crate) struct Repo(PathBuf);

impl Repo {
    pub(crate) fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let id = NEXT.fetch_add(1, Ordering::Relaxed);
        let path = env::temp_dir().join(format!("jj-desktop-test-{}-{id}", process::id()));
        fs::create_dir(&path).unwrap();
        let repo = Self(path);
        repo.jj(&["git", "init", "--no-colocate"]);
        fs::write(repo.0.join("base.txt"), "base\n").unwrap();
        repo.jj(&["describe", "-m", "Base"]);
        repo.jj(&["new", "-m", "Feature"]);
        fs::write(repo.0.join("feature.txt"), "feature\n").unwrap();
        repo.jj(&["new", "-m", "Tip"]);
        repo
    }

    pub(crate) fn jj(&self, args: &[&str]) -> String {
        let output = Command::new("jj")
            .current_dir(&self.0)
            .env("JJ_CONFIG", "")
            .env("JJ_USER", "Desktop Test")
            .env("JJ_EMAIL", "test@example.com")
            .args(["--no-pager", "--color=never"])
            .args(args)
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "jj {args:?}: {}",
            String::from_utf8_lossy(&output.stderr)
        );
        String::from_utf8(output.stdout).unwrap().trim().to_owned()
    }

    pub(crate) fn commit(&self, rev: &str) -> String {
        self.jj(&[
            "--ignore-working-copy",
            "log",
            "--no-graph",
            "-r",
            rev,
            "-T",
            "commit_id",
        ])
    }

    pub(crate) fn open(&self, rt: &mut Runtime<State>) {
        rt.update(|s, _| s.open(self.0.to_str().unwrap().to_owned()));
        settle(rt);
        assert!(rt.state.tab().revision().unwrap().working_copy);
    }
}

impl Drop for Repo {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

pub(crate) fn desktop() -> Runtime<State> {
    // State::setup also interprets positional arguments (including test filters) as repos.
    let size = (1360., 860.);
    App::new(AppSpec {
        fonts: rune_theme_opencode::FONTS,
        families: rune_theme_opencode::FAMILIES,
        setup: Some(|s: &mut State, wake| s.wake = Some(wake)),
        poll: Some(State::poll),
        ..AppSpec::new("jj-evolved", size, State::default, chrome::view)
    })
    .chrome(chrome::WINDOW)
    .on_key_capture(keys::handle)
    .on_focus(State::window_focus)
    .headless_runtime(size, Env::new(false, 1.0))
}

#[test]
fn tab_bar_clears_window_controls_and_reclaims_space_in_full_screen() {
    let mut rt = desktop();
    rt.set_viewport((920., 600.), 2.);
    let bounds = |rt: &Runtime<State>, key: &str| {
        rt.elements()
            .into_iter()
            .find(|e| e.key.as_deref() == Some(key))
            .unwrap()
            .rect
    };
    let lights = chrome::WINDOW.titlebar_inset();
    settle(&mut rt);
    assert!(bounds(&rt, "switch")[0] >= lights + 4.);

    rt.set_titlebar_inset(0.);
    rt.set_chrome_insets(rune::ChromeInsets::default().with_top(36.));
    settle(&mut rt);
    let [left, top, ..] = bounds(&rt, "switch");
    assert!(left < lights && top >= 36.);

    let mut mirrored = rune::ChromeInsets::default();
    mirrored.trailing = lights;
    rt.set_titlebar_inset(lights);
    rt.set_chrome_insets(mirrored);
    settle(&mut rt);
    let [x, _, width, _] = bounds(&rt, "help");
    assert!(x + width <= 920. - lights - 4.);
    assert_eq!(bounds(&rt, "switch")[0], left);
    rt.click("switch");
    settle(&mut rt);
    assert!(rt.state.popup == Some(crate::Popup::Switch));
}

#[track_caller]
fn drain(rt: &mut Runtime<State>) {
    let start = Instant::now();
    loop {
        rt.frame(1. / 60.);
        if !rt.state.tabs.iter().any(Tab::busy) {
            break;
        }
        assert!(
            start.elapsed() < Duration::from_secs(15),
            "Repository worker timed out"
        );
        thread::sleep(Duration::from_millis(5));
    }
}

#[track_caller]
pub(crate) fn settle(rt: &mut Runtime<State>) {
    drain(rt);
    for tab in &rt.state.tabs {
        assert_eq!(tab.error, None);
        assert_eq!(tab.diff_error, None);
    }
}

fn apply_shortcut(rt: &mut Runtime<State>) {
    rt.key(KeyEvent {
        key: Key::Enter,
        mods: Mods {
            cmd: true,
            ctrl: !cfg!(target_os = "macos"),
            logo: cfg!(target_os = "macos"),
            ..Mods::default()
        },
    });
}

fn type_key(rt: &mut Runtime<State>, c: &str) {
    rt.key(Key::Text(c.into()).into());
}

#[test]
fn split_saves_both_edited_descriptions_in_one_undoable_operation() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    fs::write(repo.0.join("a.txt"), "first").unwrap();
    fs::write(repo.0.join("b.txt"), "second").unwrap();
    repo.jj(&["status"]);
    let original = repo.commit("@");
    let mut rt = desktop();
    repo.open(&mut rt);
    rt.click("file-0");
    settle(&mut rt);
    type_key(&mut rt, "s");
    settle(&mut rt);
    // Replacing the second message makes jj invoke the bundled service as
    // its editor, including when packaging tests run without Bun on PATH.
    for message in ["First\n\nBody", "Second"] {
        rt.key(Key::Tab.into());
        settle(&mut rt);
        rt.key(Key::Command('a').into());
        rt.paste(message);
        settle(&mut rt);
    }
    rt.click("preview-split");
    settle(&mut rt);
    assert_eq!(repo.commit("@"), original);
    rt.click("review-apply");
    settle(&mut rt);
    for (rev, message) in [("@-", "First\n\nBody"), ("@", "Second")] {
        let actual = repo.jj(&["log", "--no-graph", "-r", rev, "-T", "description"]);
        assert_eq!(actual.replace("\r\n", "\n"), message);
    }
    repo.jj(&["undo"]);
    assert_eq!(repo.commit("@"), original);
}

#[test]
fn file_history_restores_filter_selection_and_scoped_action() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    for name in ["a[1].txt", "a1.txt", "other.txt"] {
        fs::write(repo.0.join(name), name).unwrap();
    }
    repo.jj(&["status"]);
    let tip = repo.commit("@");
    let mut rt = desktop();
    repo.open(&mut rt);
    let original = rt.state.tab().snapshot.revset.clone();
    rt.key(Key::Right.into());
    type_key(&mut rt, " ");
    type_key(&mut rt, "/");
    settle(&mut rt);
    rt.paste("[1]");
    rt.key(Key::Enter.into());
    settle(&mut rt);
    type_key(&mut rt, " ");
    type_key(&mut rt, "H");
    settle(&mut rt);
    assert_eq!(
        rt.state.tab().snapshot.revset,
        r#"files(root-file:"a[1].txt")"#
    );
    rt.click("go-back");
    settle(&mut rt);
    let t = rt.state.tab();
    assert_eq!(t.snapshot.revset, original);
    assert_eq!(t.browser.filter, "[1]");
    assert_eq!(t.files[t.file.unwrap()].path, "a[1].txt");
    assert_eq!(t.browser.selected.len(), 2);
    assert!(rt.state.file_focus);
    type_key(&mut rt, "r");
    settle(&mut rt);
    assert_eq!(
        rt.state.tab().draft.as_ref().unwrap().files,
        ["a1.txt", "a[1].txt"]
    );
    rt.key(Key::Escape.into());
    settle(&mut rt);
    assert_eq!(repo.commit("@"), tip);
    assert_eq!(rt.state.tab().browser.selected.len(), 2);
}

#[test]
fn distant_matches_are_pinned_and_dismissing_a_new_search_preserves_navigation() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    let mut rt = desktop();
    repo.open(&mut rt);
    rt.update(|s, _| s.tab_mut().load("all()".into(), 1));
    settle(&mut rt);
    assert_eq!(rt.state.tab().snapshot.revisions.len(), 1);
    type_key(&mut rt, "/");
    settle(&mut rt);
    rt.paste("base");
    rt.key(Key::Enter.into());
    settle(&mut rt);
    let base = repo.commit("@--");
    assert_selection(&rt, &base, "base.txt");
    assert_eq!(rt.state.tab().limit, 1);
    assert_eq!(rt.state.tab().snapshot.revset, "all()");
    type_key(&mut rt, "/");
    settle(&mut rt);
    rt.paste("Feature");
    settle(&mut rt);
    rt.key(Key::Escape.into());
    rt.key(Key::Home.into());
    settle(&mut rt);
    assert_eq!(
        rt.state.tab().revision().unwrap().commit_id,
        repo.commit("@")
    );
    type_key(&mut rt, "'");
    settle(&mut rt);
    assert_selection(&rt, &base, "base.txt");
    rt.click("go-back");
    settle(&mut rt);
    assert_eq!(
        rt.state.tab().revision().unwrap().commit_id,
        repo.commit("@")
    );
}

#[test]
fn typed_destination_outside_filter_can_be_reviewed_and_cancelled() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    let tip = repo.commit("@");
    let base = repo.commit("@--");
    let mut rt = desktop();
    repo.open(&mut rt);
    rt.update(|s, _| s.tab_mut().load("@".into(), 200));
    settle(&mut rt);
    type_key(&mut rt, "r");
    type_key(&mut rt, "/");
    settle(&mut rt);
    rt.paste("parents(@-)");
    rt.key(Key::Enter.into());
    settle(&mut rt);
    let t = rt.state.tab();
    assert!(t.page == Page::Review);
    assert_eq!(t.draft.as_ref().unwrap().destination, base);
    assert_eq!(
        t.review
            .as_ref()
            .unwrap()
            .after
            .iter()
            .find(|r| r.working_copy)
            .unwrap()
            .parents,
        [base]
    );
    rt.key(Key::Escape.into());
    rt.key(Key::Escape.into());
    settle(&mut rt);
    assert_eq!(rt.state.tab().snapshot.revset, "@");
    assert_eq!(repo.commit("@"), tip);
}

#[test]
fn sync_fetches_then_reviews_the_stack_before_rebasing() {
    if !have_jj() {
        return;
    }
    // The packaging smoke run deliberately removes all system tools from PATH.
    if Command::new("git")
        .arg("--version")
        .output()
        .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
    {
        eprintln!("Skipping Git sync: git not found");
        return;
    }
    let repo = Repo::new();
    let remote = Repo::new();
    let bare = remote.0.join("upstream.git");
    assert!(
        Command::new("git")
            .args(["init", "--bare", "--quiet"])
            .arg(&bare)
            .status()
            .unwrap()
            .success()
    );
    repo.jj(&["git", "remote", "add", "origin", bare.to_str().unwrap()]);
    let tip = repo.commit("@");
    repo.jj(&["new", "@--", "-m", "Trunk"]);
    fs::write(repo.0.join("trunk.txt"), "trunk\n").unwrap();
    repo.jj(&["bookmark", "create", "main"]);
    let trunk = repo.commit("@");
    repo.jj(&["edit", &tip]);
    repo.jj(&[
        "config",
        "set",
        "--repo",
        r#"revset-aliases."trunk()""#,
        "main",
    ]);
    let mut rt = desktop();
    repo.open(&mut rt);
    type_key(&mut rt, "g");
    type_key(&mut rt, "s");
    settle(&mut rt);
    let d = rt.state.tab().draft.as_ref().unwrap();
    assert_eq!(d.kind, "git-fetch");
    assert!(d.sync);
    apply_shortcut(&mut rt);
    settle(&mut rt);
    let t = rt.state.tab();
    assert!(t.page == Page::Review);
    let d = t.draft.as_ref().unwrap();
    assert_eq!(d.kind, "rebase");
    assert_eq!(d.destination, trunk);
    assert!(d.descendants);
    assert_eq!(repo.commit("@"), tip);
    assert!(!repo.0.join("trunk.txt").exists());
    apply_shortcut(&mut rt);
    settle(&mut rt);
    assert_eq!(repo.commit("@--"), trunk);
    assert!(repo.0.join("trunk.txt").exists());
}

#[track_caller]
fn assert_selection(rt: &Runtime<State>, commit: &str, file: &str) {
    assert_eq!(rt.state.tab().revision().unwrap().commit_id, commit);
    let row = rt
        .elements()
        .into_iter()
        .find(|e| !e.exiting && e.key.as_deref() == Some("file-0"))
        .expect("missing file in the revision inspector");
    assert_eq!(row.label.unwrap(), format!("added {file}"));
}

#[test]
fn abandon_and_undo_restore_the_original_commits() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    let mut rt = desktop();
    repo.open(&mut rt);
    let tip = repo.commit("@");
    let feature = repo.commit("@-");
    let base = repo.commit("@--");
    rt.click("revision-1");
    settle(&mut rt);
    assert_selection(&rt, &feature, "feature.txt");

    rt.key(Key::Text("a".into()).into());
    settle(&mut rt);
    assert_eq!(repo.commit("@"), tip);
    rt.click("review-apply");
    settle(&mut rt);
    assert!(rt.state.tab().page == Page::Browse);
    assert_eq!(repo.commit("@-"), base);
    assert!(!repo.0.join("feature.txt").exists());
    assert!(
        !rt.state
            .tab()
            .snapshot
            .revisions
            .iter()
            .any(|r| r.commit_id == feature)
    );

    rt.click("undo");
    settle(&mut rt);
    assert!(rt.find("review-apply").is_some());
    apply_shortcut(&mut rt);
    settle(&mut rt);
    assert_eq!(repo.commit("@"), tip);
    assert_eq!(repo.commit("@-"), feature);
    assert_eq!(rt.state.tab().revision().unwrap().commit_id, tip);
    assert_eq!(
        fs::read_to_string(repo.0.join("feature.txt")).unwrap(),
        "feature\n"
    );
}

#[test]
fn rebase_back_restores_source_and_external_edit_invalidates_review() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    let mut rt = desktop();
    repo.open(&mut rt);
    let tip = repo.commit("@");
    let feature = repo.commit("@-");
    let base = repo.commit("@--");
    let preview = |rt: &mut Runtime<State>| {
        rt.click("rebase");
        rt.click("revision-2");
        rt.click("preview");
        settle(rt);
        assert!(rt.find("review-apply").is_some());
        let review = rt.state.tab().review.as_ref().unwrap();
        for (rows, parent) in [(&review.before, &feature), (&review.after, &base)] {
            let wc = rows.iter().find(|r| r.working_copy).unwrap();
            assert_eq!(wc.parents, [parent.as_str()]);
        }
    };
    preview(&mut rt);
    rt.click("review-back");
    assert!(rt.state.tab().page == Page::Target);
    assert!(rt.state.tab().review.is_none());
    rt.key(Key::Escape.into());
    settle(&mut rt);
    assert!(rt.state.tab().page == Page::Browse);
    assert!(rt.state.tab().draft.is_none());
    assert_eq!(rt.state.tab().revision().unwrap().commit_id, tip);
    assert_eq!(repo.commit("@"), tip);

    preview(&mut rt);
    // Do not run jj here: applying the preview must itself notice unsnapshotted edits.
    let file = repo.0.join("base.txt");
    fs::write(&file, "external edit\n").unwrap();
    apply_shortcut(&mut rt);
    drain(&mut rt);
    let tab = rt.state.tab();
    assert!(tab.page == Page::Review);
    let error = tab.error.clone().expect("stale rebase should be rejected");
    assert!(error.contains("Repository changed"), "{error}");
    assert!(tab.review.is_none());
    assert!(rt.find("review-apply").is_none());
    assert!(rt.find("review-retry").is_some());
    let edited_tip = repo.commit("@");
    assert_ne!(edited_tip, tip);
    apply_shortcut(&mut rt);
    drain(&mut rt);
    assert!(rt.find("review-error").is_some());
    assert_eq!(rt.state.tab().error, Some(error));
    assert_eq!(repo.commit("@"), edited_tip);
    assert_eq!(repo.commit("@-"), feature);
    assert_eq!(fs::read_to_string(file).unwrap(), "external edit\n");
}

#[test]
fn native_close_preserves_a_description_until_saved_or_discarded() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    let mut rt = desktop();
    repo.open(&mut rt);
    let tip = repo.commit("@");
    rt.key(Key::Enter.into());
    settle(&mut rt);
    rt.paste("Unsaved text");
    drain(&mut rt);
    rt.update(|s, _| assert!(!s.can_exit()));
    drain(&mut rt);
    assert!(rt.state.tab().description.text.contains("Unsaved text"));
    assert!(rt.state.tab().discard);
    rt.key(Key::Escape.into());
    settle(&mut rt);
    assert!(rt.state.can_exit());
    assert_eq!(repo.commit("@"), tip);
}

#[test]
fn reopening_a_subdirectory_reuses_the_existing_editor() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    let nested = repo.0.join("nested");
    fs::create_dir(&nested).unwrap();
    let mut rt = desktop();
    repo.open(&mut rt);
    rt.key(Key::Enter.into());
    settle(&mut rt);
    rt.paste("Draft in the original tab");
    settle(&mut rt);
    assert!(rt.state.tab().unsaved_description());
    rt.update(|s, _| s.open(nested.to_string_lossy().into_owned()));
    settle(&mut rt);
    assert_eq!(rt.state.tabs.len(), 1);
    assert_eq!(rt.state.active, 0);
    assert!(rt.state.tab().page == Page::Describe);
    assert!(
        rt.state
            .tab()
            .description
            .text
            .contains("Draft in the original tab")
    );
    assert!(!rt.state.can_exit());
}

#[test]
fn background_tabs_defer_snapshots_until_the_window_regains_focus() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    let mut rt = desktop();
    repo.open(&mut rt);
    rt.window_focus(false);
    settle(&mut rt);
    let before = repo.commit("@");
    fs::write(repo.0.join("fresh.txt"), "new\n").unwrap();
    rt.update(|s, _| {
        let t = s.tab_mut();
        t.refresh_on_focus = true;
        t.error = Some("Repository changed while loading. Refresh and try again.".into());
    });
    drain(&mut rt);
    assert!(
        rt.state.tab().refresh_on_focus,
        "background snapshot started"
    );
    assert_eq!(repo.commit("@"), before);
    rt.window_focus(true);
    let start = Instant::now();
    while rt.state.tab().revision().unwrap().commit_id == before {
        rt.frame(1. / 60.);
        assert!(
            start.elapsed() < Duration::from_secs(10),
            "focus did not refresh the workspace"
        );
        thread::sleep(Duration::from_millis(5));
    }
    settle(&mut rt);
    assert_selection(&rt, &repo.commit("@"), "fresh.txt");
}

#[test]
fn switching_tabs_restores_revision_and_file_selection() {
    if !have_jj() {
        return;
    }
    let first = Repo::new();
    let second = Repo::new();
    let mut rt = desktop();
    first.open(&mut rt);
    rt.click("revision-1");
    settle(&mut rt);
    rt.click("file-0");
    second.open(&mut rt);
    rt.click("revision-2");
    rt.click("tab-0");
    settle(&mut rt);
    assert_selection(&rt, &first.commit("@-"), "feature.txt");
    assert_eq!(rt.state.tab().file, Some(0));
    rt.click("tab-1");
    settle(&mut rt);
    assert_selection(&rt, &second.commit("@--"), "base.txt");
    assert_eq!(rt.state.tab().file, None);
}

#[test]
fn preview_keys_scroll_relative_to_the_current_patch_position() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    fs::write(repo.0.join("long.txt"), "line\n".repeat(200)).unwrap();
    let mut rt = desktop();
    repo.open(&mut rt);
    let (x, y) = rt.find("diff").unwrap();
    let position = |rt: &Runtime<State>| {
        rt.elements_at_in("diff", x, y)
            .into_iter()
            .find(|e| e.key() == Some("rows"))
            .unwrap()
            .rect()[1]
    };
    let start = position(&rt);
    let mut scroll = |key| {
        let mut event = KeyEvent::from(Key::Command(key));
        event.mods.ctrl = true;
        rt.key(event);
        settle(&mut rt);
        start - position(&rt)
    };
    assert_eq!(scroll('n'), 20.);
    let half = scroll('d');
    assert!(half > 100. && half < 360., "{half}");
    assert_eq!(scroll('u'), 20.);
}

#[test]
fn search_resize_and_diff_navigation_preserve_the_inspected_change() {
    if !have_jj() {
        return;
    }
    let repo = Repo::new();
    let mut rt = desktop();
    repo.open(&mut rt);
    rt.key(Key::Text("/".into()).into());
    settle(&mut rt);
    rt.paste("featURE");
    settle(&mut rt);
    assert_eq!(rt.state.choices(), 1);
    rt.key(Key::Enter.into());
    settle(&mut rt);
    let feature = repo.commit("@-");
    assert_selection(&rt, &feature, "feature.txt");
    let (x, y) = rt.find("splitter").unwrap();
    rt.pointer_down(x, y);
    rt.pointer_move(x - 110., y);
    rt.pointer_up(x - 110., y);
    settle(&mut rt);
    assert!((rt.find("splitter").unwrap().0 - (x - 110.)).abs() < 2.);

    rt.update(|_, tx| tx.focus("diff", true));
    settle(&mut rt);
    for key in [
        Key::End,
        Key::Home,
        Key::Text("j".into()),
        Key::Text("[".into()),
    ] {
        rt.key(key.into());
        settle(&mut rt);
        assert_selection(&rt, &feature, "feature.txt");
    }
    rt.key(Key::Escape.into());
    rt.key(Key::Home.into());
    settle(&mut rt);
    assert_eq!(
        rt.state.tab().revision().unwrap().commit_id,
        repo.commit("@")
    );
}
