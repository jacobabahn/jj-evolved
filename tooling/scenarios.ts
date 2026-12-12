import { loadKeybindings, parseKeybindings, type Keybindings, type Keymap } from "../src/ui/keybindings";
import { ScrollBoxRenderable, SelectRenderable, type TextareaRenderable } from "@opentui/core";
import { strict as assert } from "node:assert";
import { TextRenderable } from "@opentui/core";
import { descriptionEditor } from "../tests/description-editor";
import { pressEscape, type UiFixture } from "./ui";

type Scenario = { bindings?: Keybindings | Keymap; name: string; title: string; run: (ui: UiFixture) => Promise<void> };

export const scenarios: Scenario[] = [
  {
    name: "help-overlay", title: "Structured help, scrolling and return to the graph",
    async run(ui) {
      await ui.until("Empty change.");
      ui.key("?");
      await ui.until("Help · jjui keys");
      await ui.capture("Help sections and active preset");
      ui.key("\x1b[6~");
      await ui.capture("One page through keyboard help");
      await ui.resize(80, 24);
      await ui.capture("Descriptions wrap independently at 80 columns");
      ui.key("ESCAPE");
      await ui.until("Empty change.");
      assert.equal(ui.screen.renderer.root.findDescendantById("action-overlay")?.visible, false);
      await ui.capture("Escape restores the selected change");
    },
  },
  {
    name: "mode-signals", title: "Destination mode, focused preview and retained errors",
    async run(ui) {
      ui.key("r");
      await ui.until("Rebase: choose destination");
      await ui.capture("Rebase mode labels and colors the destination pane");
      ui.key("j"); ui.key("j"); ui.key("RETURN");
      await ui.until("Rebase preview");
      assert.equal(ui.screen.renderer.root.findDescendantById("prompt-field")?.visible, false);
      await ui.capture("Operation review keeps source context with less chrome");
      // The pane title stays visible above the review, so wait for the inline hint the review covered.
      ui.key("ESCAPE"); await ui.until("Rebase from");
      ui.key("ESCAPE"); await ui.until("Cancelled.");
      ui.key("TAB"); await ui.until("(focused)");
      await ui.until("Empty change.");
      await ui.capture("Focused preview shows scrolling controls");
      ui.key("TAB"); ui.key("L");
      ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true }); await ui.type("foo("); ui.key("RETURN");
      await ui.until("Failed to parse revset");
      await ui.capture("Invalid revset retains the draft and error");
      ui.key("ESCAPE");
      for (let i = 0; i < 100 && ui.screen.renderer.root.findDescendantById("action-overlay")?.visible; i++) { await Bun.sleep(10); await ui.screen.renderOnce(); }
      assert.equal(ui.screen.renderer.root.findDescendantById("action-overlay")?.visible, false);
      ui.key("e", { ctrl: true }); await ui.until("Last error");
      await ui.capture("Full error stays available after closing the prompt");
      ui.key("d"); await ui.until("Change preview");
    },
  },
  {
    name: "key-sequences", title: "Key sequences wait for the rest, and scopes rebind one place",
    bindings: loadKeybindings({ bindings: { git: ["g g"], theme: ["g t"] }, scopes: { files: { down: ["J"], up: ["K"] } } }),
    async run(ui) {
      await ui.f.jj("git", "remote", "add", "origin", "https://example.com/repo.git");
      await ui.until("Ready.");
      ui.key("g");
      await ui.until("g … then");
      await ui.capture("g waits and lists what can follow");
      ui.key("j");
      await ui.until("g j is not bound.");
      await ui.capture("A key that finishes no sequence runs nothing");
      ui.key("g"); ui.key("g");
      await ui.until("Fetch");
      await ui.capture("g g opens the Git menu");
      ui.key("ESCAPE");
      for (let i = 0; i < 100 && ui.screen.renderer.root.findDescendantById("action-overlay")?.visible; i++) { await Bun.sleep(10); await ui.screen.renderOnce(); }
      ui.key("?");
      await ui.until("Help · custom keys");
      await ui.capture("Help shows the custom bindings");
      ui.key("ESCAPE");
    },
  },
  {
    name: "keybindings", title: "Custom browse keys and unchanged text input",
    bindings: parseKeybindings({ bindings: { down: ["x", "down"], help: ["h"], describe: ["D"], describeExternal: [], togglePreview: ["P"] } }),
    async run(ui) {
      ui.key("P");
      assert.equal(ui.screen.renderer.root.findDescendantById("preview")?.visible, false);
      ui.key("p");
      assert.equal(ui.screen.renderer.root.findDescendantById("preview")?.visible, false);
      ui.key("h");
      await ui.until("Help · ");
      assert.equal(ui.screen.renderer.root.findDescendantById("preview")?.visible, false);
      assert(ui.screen.captureCharFrame().includes("x/k, down/up"));
      await ui.capture("Custom movement and describe shortcuts in help");
      ui.key("j");
      await ui.until("Help · ");
      ui.key("h");
      ui.key("P");
      ui.key("x");
      await ui.until("+ hello from jj-evolved");
      await ui.capture("Remapped x selects the parent change");
      ui.key("D");
      await ui.until("Describe");
      ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
      await ui.type("xhD stay text in prompts");
      await ui.capture("Browse shortcuts remain text in the description prompt");
      ui.key("s", { ctrl: true });
      await ui.until("Saved the description");
      assert.equal((await ui.repo.snapshot("@-")).revisions[0]?.description.trim(), "xhD stay text in prompts");
    },
  },
  {
    name: "automatic-refresh", title: "External changes refresh when terminal focus returns",
    async run(ui) {
      ui.key("L");
      await ui.prompt("@ | feature");
      ui.key("j");
      await ui.until("+ hello from jj-evolved");
      await ui.capture("Before returning from external CLI work");
      await ui.f.jj("describe", "-r", "feature", "-m", "Description edited in another terminal");
      await ui.f.jj("bookmark", "create", "external-review", "-r", "feature");
      ui.screen.renderer.emit("focus");
      await ui.until("Description edited in another terminal");
      await ui.settled();
      assert(ui.screen.captureCharFrame().includes("revset: @ | feature"));
      await ui.capture("Focus return updates history and preserves selection and filter");
      ui.key("RETURN");
      await ui.type(" draft");
      ui.screen.renderer.emit("focus");
      await ui.until("refresh pending");
      await ui.capture("Open description draft is preserved while refresh waits");
      ui.key("ESCAPE");
      await ui.until("Unsaved changes");
      ui.key("ESCAPE");
      await ui.until("external-review");
      await ui.settled();
    },
  },
  {
    name: "refresh-other-change", title: "A focus refresh that moves to another change shows its diff from the top, at 80x24",
    async run(ui) {
      const long = (name: string) => Array.from({ length: 60 }, (_, i) => `${name} ${i}`).join("\n");
      await Bun.write(`${ui.f.path}/mid.txt`, long("mid"));
      await ui.f.jj("new", "-m", "Doomed change");
      await Bun.write(`${ui.f.path}/long.txt`, long("line"));
      await ui.f.jj("new", "-m", "Third change");
      await Bun.write(`${ui.f.path}/other.txt`, long("other"));
      await ui.resize(80, 24);
      ui.key("r", { ctrl: true });
      await ui.until("Third change");
      await ui.settled();
      // Select the working copy (Third change), then the change below it.
      ui.key("@");
      await ui.until("+ other 0");
      await ui.settled();
      ui.key("j");
      await ui.until("+ line 0");
      await ui.settled();
      ui.key("\x1b[6~"); ui.key("\x1b[6~");
      await ui.screen.waitForVisualIdle();
      await ui.capture("The preview scrolled into Doomed change's diff");
      await ui.f.jj("abandon", "@-");
      ui.screen.renderer.emit("focus");
      // The focus refresh selects Third change; an automatic refresh that gets there first keeps the place, on Next change.
      for (let attempt = 0; attempt < 300 && !/\+ (other|mid) /.test(ui.screen.captureCharFrame()); attempt++) {
        await Bun.sleep(10);
        await ui.screen.renderOnce();
      }
      await ui.settled();
      const preview = ui.screen.renderer.root.findDescendantById("preview");
      assert(preview instanceof ScrollBoxRenderable);
      assert.equal(preview.scrollTop, 0);
      assert.match(ui.screen.captureCharFrame(), /\+ (other|mid) 0\b/);
      await ui.capture("Doomed change was abandoned elsewhere: the newly selected change's diff shows from the top");
    },
  },
  {
    name: "large-history", title: "Search destinations and load history beyond 200 revisions",
    bindings: parseKeybindings({ bindings: { loadMore: ["x"] } }),
    async run(ui) {
      for (let i = 0; i < 202; i++) await ui.f.jj("new", "-m", `History change ${i + 1}`);
      ui.key("r", { ctrl: true });
      await ui.until("x load 200 more");
      await ui.settled();
      await ui.capture("First 200 revisions with load more available");
      const first = await ui.repo.snapshot("all()", true);
      assert.equal(first.revisions.length, 200);
      assert(first.hasMore);
      assert(!first.revisions.some(revision => revision.description.includes("Initial feature")));
      const before = await ui.repo.operationId();
      ui.key(" "); ui.choose("Rebase");
      await ui.until("Destination: Choose a revision");
      ui.key("RETURN");
      await ui.until("/ search all destinations");
      ui.key("/"); await ui.type("Initial feature");
      await ui.until("1 destination");
      await ui.capture("Destination search reaches beyond the graph page");
      ui.key("RETURN");
      await ui.until("Preview ready");
      await ui.capture("Older destination selected and previewed");
      ui.key("ESCAPE");
      await ui.until("Working copy");
      ui.key("l", { ctrl: true });
      await ui.screen.renderOnce();
      assert(ui.screen.captureCharFrame().includes("200 revisions"));
      ui.key("x");
      await ui.until("205 revisions");
      await ui.until("Ready.");
      await ui.capture("Expanded graph retains the selected revision");
      assert.equal(await ui.repo.operationId(), before);
      const expanded = await ui.repo.snapshot("all()", true, 400);
      assert.equal(expanded.revisions.length, 205);
      assert.equal(expanded.hasMore, false);
      await ui.f.jj("bookmark", "create", "expanded-refresh");
      await ui.app.checkForUpdates();
      await ui.until("205 revisions");
      assert(expanded.revisions.some(revision => revision.description.includes("Initial feature")));
    },
  },
  {
    name: "destination-revsets", title: "Name a destination with a tag or revset",
    async run(ui) {
      await ui.f.jj("tag", "set", "v1.0", "-r", "feature");
      ui.key(" "); ui.choose("Rebase");
      await ui.until("Destination: Choose a revision");
      ui.key("RETURN");
      await ui.until("/ search all destinations");
      ui.key("/"); await ui.type("all()");
      await ui.until("but a destination must be one");
      await ui.capture("A revset naming several revisions is not offered, and the message says how to narrow it");
      ui.key("ESCAPE"); await ui.until("/ search all destinations");
      ui.key("/"); await ui.type("nosuch");
      await ui.until("doesn't exist");
      await ui.capture("An unknown name shows jj's own error");
      ui.key("ESCAPE"); await ui.until("/ search all destinations");
      ui.key("/"); await ui.type("heads(::v1.0)");
      await ui.until("listed first");
      await ui.capture("A revset naming one revision lists it first with its change ID and description");
      ui.key("RETURN");
      await ui.until("Preview ready");
      await ui.capture("The resolved destination is previewed like any other");
    },
  },
  {
    name: "remotes", title: "Push a bookmark and manage remote bookmark tracking",
    async run(ui) {
      const remote = `${ui.f.path}/.jj/demo-remote.git`;
      const git = Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "pipe" });
      assert.equal(await git.exited, 0);
      await ui.f.jj("git", "remote", "add", "origin", remote);
      ui.key("b");
      await ui.until("Git remotes");
      await ui.capture("Bookmark picker");
      ui.choose("Git remotes");
      await ui.until("origin");
      ui.choose("origin");
      await ui.until("Push bookmark");
      await ui.capture("Choose fetch or push for a named remote");
      ui.choose("Push bookmark");
      await ui.until("Publish this bookmark");
      await ui.capture("Choose the bookmark to publish");
      ui.key("ESCAPE");
      await ui.until("Choose one bookmark to publish");
      await ui.capture("Escape returns to the remote's actions");
      ui.choose("Push bookmark");
      await ui.until("Publish this bookmark");
      ui.choose("feature");
      await ui.until("Pushed feature to origin");
      await ui.capture("The chosen bookmark is pushed without a further prompt");
      assert((await ui.repo.bookmarks()).some(bookmark => bookmark.remote === "origin" && bookmark.name === "feature"));
      ui.key("b");
      await ui.until("in sync with origin");
      await ui.capture("One row per bookmark with its sync state");
      ui.choose("feature");
      await ui.until("Untrack feature@origin");
      await ui.capture("Actions for a tracked bookmark");
      ui.choose("Untrack feature@origin");
      await ui.until("Targets:");
      await ui.capture("Review remote bookmark tracking change");
      ui.key("RETURN");
      await ui.until("Stopped tracking ");
      assert.equal((await ui.repo.bookmarks()).find(bookmark => bookmark.remote === "origin")?.tracked, false);
    },
  },
  {
    name: "fetch-all", title: "Fetch from every configured remote",
    async run(ui) {
      // Each bare remote gets a bookmark of its own, pushed from the fixture before its local copy is deleted.
      for (const [name, bookmark] of [["origin", "release"], ["upstream", "main"]] as const) {
        const remote = `${ui.f.path}/.jj/demo-${name}.git`;
        const git = Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "pipe" });
        assert.equal(await git.exited, 0);
        await ui.f.jj("git", "remote", "add", name, remote);
        await ui.f.jj("bookmark", "create", bookmark, "-r", "feature");
        await ui.f.jj("git", "push", "--remote", name, "--bookmark", `exact:${bookmark}`);
        await ui.f.jj("bookmark", "forget", "--include-remotes", bookmark);
      }
      ui.key("g");
      await ui.until("Fetch all remotes");
      await ui.capture("With two or more remotes, the Git menu offers F to fetch from all of them");
      ui.key("F");
      await ui.until("release@origin new, main@upstream new");
      await ui.capture("The fetch reports each changed bookmark with its remote");
      const bookmarks = await ui.repo.bookmarks();
      assert(bookmarks.some(item => item.name === "release" && item.remote === "origin"));
      assert(bookmarks.some(item => item.name === "main" && item.remote === "upstream"));
      ui.key("b");
      await ui.until("Git remotes");
      ui.choose("Git remotes");
      await ui.until("Fetch all remotes");
      await ui.capture("The remote browser lists Fetch all remotes first");
    },
  },
  {
    name: "bookmark-conflict", title: "A fetch that conflicts a bookmark, and resolving it to the remote's target",
    async run(ui) {
      const remote = `${ui.f.path}/.jj/demo-remote.git`;
      const git = (...args: string[]) => Bun.spawn(["git", ...args], { stdout: "ignore", stderr: "pipe" }).exited;
      assert.equal(await git("init", "--bare", remote), 0);
      await ui.f.jj("git", "remote", "add", "origin", remote);
      await ui.f.jj("git", "push", "--remote", "origin", "--bookmark", "exact:feature");
      // The remote's feature moves to "Upstream work", reaching it through a temporary bookmark, and the local one to
      // "Local work", so the next fetch leaves feature conflicted.
      await ui.f.jj("new", "feature", "-m", "Upstream work");
      await ui.f.jj("bookmark", "create", "upstream", "-r", "@");
      await ui.f.jj("git", "push", "--remote", "origin", "--bookmark", "exact:upstream");
      const upstream = (await ui.f.jj("log", "--no-graph", "-r", "upstream", "-T", "commit_id")).trim();
      assert.equal(await git("--git-dir", remote, "update-ref", "refs/heads/feature", upstream), 0);
      assert.equal(await git("--git-dir", remote, "update-ref", "-d", "refs/heads/upstream"), 0);
      await ui.f.jj("bookmark", "forget", "--include-remotes", "upstream");
      await ui.f.jj("new", "feature", "-m", "Local work");
      await ui.f.jj("bookmark", "set", "feature", "-r", "@");
      ui.key("r", { ctrl: true });
      await ui.until("[feature ↑1]");
      await ui.settled();
      ui.key("g");
      await ui.until("Fetch origin");
      ui.key("f");
      await ui.until("now conflicted: feature");
      await ui.until("[feature!]");
      assert(!ui.screen.captureCharFrame().includes("feature@git"));
      await ui.capture("The fetch report names the bookmark it left conflicted");
      ui.key("b");
      await ui.until("conflicted with origin");
      assert(!ui.screen.captureCharFrame().includes("behind origin"));
      await ui.capture("The bookmark browser shows the conflict without ahead or behind counts");
      ui.choose("feature !");
      await ui.until("Set to feature@origin");
      await ui.capture("Resolve by keeping the local target or taking origin's");
      ui.choose("Set to feature@origin");
      await ui.until("New target:");
      await ui.capture("Review moving the bookmark to origin's target");
      ui.key("RETURN");
      await ui.until("Moved bookmark feature to ");
      const feature = (await ui.repo.bookmarks()).find(item => item.name === "feature" && !item.remote);
      assert.deepEqual([feature?.conflict, feature?.targets], [false, [upstream]]);
      await ui.until("[feature]");
      await ui.capture("feature is in sync with origin again");
    },
  },
  {
    name: "completion", title: "Revset completion, signatures and recent revsets",
    async run(ui) {
      await ui.resize(80, 24);
      ui.key("L");
      ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
      await ui.type("ancestors(fea");
      await ui.until("feature@git");
      await ui.capture("Revset suggestions at 80x24");
      ui.key("TAB");
      await ui.type(")");
      ui.key("RETURN");
      await ui.until("revset: ancestors(feature)");
      await ui.until("Ready.");
      await ui.capture("Completed expression applied");
      ui.key("L");
      ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
      await ui.type("desc");
      await ui.until("descendants(x, [depth])");
      await ui.capture("Function signatures");
      ui.key("ARROW_DOWN");
      await ui.type("@");
      ui.key("RETURN");
      await ui.until("revset: descendants(@)");
      await ui.until("Ready.");
      ui.key("L");
      await ui.until("1 recent revset");
      await ui.capture("Recent revsets on reopening");
      ui.key("ESCAPE");
      await ui.until("revset: descendants(@)");
    },
  },
  {
    name: "wide-completions", title: "Completion rows line up their details after wide and combining labels, at 80x24",
    async run(ui) {
      await ui.resize(80, 24);
      for (const name of ["y日本", '"ye\u0301"', "yab"]) await ui.f.jj("bookmark", "create", name, "-r", "feature");
      ui.screen.renderer.emit("focus");
      await ui.until("[yab]");
      await ui.settled();
      ui.key("L");
      ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
      await ui.type("y");
      await ui.until("6 suggestions");
      // Tab steps down the list, so the four rows shown hold an ASCII, a combining and a wide name.
      for (let i = 0; i < 5; i++) ui.key("TAB");
      await ui.until("> y日本");
      await ui.capture("Revset suggestions for wide and combining bookmark names at 80x24");
      await pressEscape(ui.screen);
      await ui.until("j/k move");
      ui.key("B");
      await ui.until("Set bookmark ─");
      await ui.type("y");
      await ui.until("yab");
      await ui.capture("Bookmark name suggestions for wide and combining names at 80x24");
    },
  },
  {
    name: "multiline-description", title: "Edit a multiline description in the configured editor",
    async run(ui) {
      const description = "Explain the feature\n\nKeep context and implementation details together.\nPreserve Unicode: café 日本語.\n";
      const editor = await descriptionEditor(ui.f, description);
      try {
        ui.key(" ");
        await ui.until("Describe in editor");
        await ui.capture("Edit the full description from the action menu");
        ui.choose("Describe in editor");
        await ui.until("Ready.");
        assert.equal((await ui.repo.snapshot("@")).revisions[0]?.description, description);
        await ui.until("Keep context and implementation details together.");
        await ui.capture("Saved multiline description after returning from the editor");
      } finally { await editor.cleanup(); }
    },
  },
  {
    name: "browse", title: "Browse, diff, and narrow help",
    async run(ui) {
      await ui.until("Empty change.");
      await ui.capture("Working-copy selection");
      ui.key("j");
      await ui.until("+ hello from jj-evolved");
      await ui.capture("Selected change and diff");
      ui.key("?");
      await ui.until("Help · ");
      await ui.capture("Keyboard help");
      await ui.resize(80, 24);
      await ui.until("Help · ");
      await ui.capture("Help at 80x24");
      await ui.scroll("overlay-preview", "down");
      await ui.capture("Scroll the narrow help overlay");
    },
  },
  {
    name: "search", title: "Search the graph, keep the search and step between matches",
    async run(ui) {
      for (const message of ["Add request log", "Tidy README", "Rotate log files"]) await ui.f.jj("new", "-m", message);
      ui.key("r", { ctrl: true });
      await ui.until("Rotate log files");
      ui.key("@");
      await ui.settled();
      await ui.capture("Graph before searching");
      // Search status shares the message row, so opening or keeping a search leaves the panes where they are.
      const paneTop = () => ui.node("revision-pane").y;
      const top = paneTop();
      ui.key("/");
      await ui.until("Type to search");
      await ui.type("log");
      await ui.until("1 of 2");
      await ui.capture("Typing a search marks the matches");
      assert.equal(paneTop(), top);
      ui.key("RETURN");
      await ui.until("clear search");
      assert.equal(paneTop(), top);
      await ui.capture("A kept search stays marked while browsing");
      ui.key("'");
      await ui.until("2 of 2");
      await ui.capture("Next match moves the selection");
      await ui.resize(80, 24);
      await ui.until("2 of 2");
      await ui.capture("Kept search at 80x24");
      ui.key("ESCAPE");
      await ui.until("Rotate log files");
      await ui.capture("Clearing the search restores the graph");
    },
  },
  {
    name: "files", title: "Changed files expanded beneath the revision",
    async run(ui) {
      await ui.f.jj("describe", "-m", "Rework greeting and add notes");
      await Bun.write(`${ui.f.path}/hello.txt`, "hello from the files pane\n");
      await Bun.write(`${ui.f.path}/notes.md`, "# Notes\n\nFiles mode lists each changed file.\n");
      ui.key("r", { ctrl: true });
      await ui.until("+ hello from the files pane");
      await ui.settled();
      ui.key("l");
      await ui.until("M hello.txt");
      await ui.until("── hello.txt ──");
      await ui.until("+ hello from the files pane");
      const frame = ui.screen.captureCharFrame();
      assert(frame.includes("Revisions · files of"));
      assert(frame.includes("▾  @  "));
      assert(frame.includes("Rework greeting and add notes"));
      assert(frame.includes("A notes.md"));
      assert(frame.includes("Initial feature"));
      assert(!frame.includes("# Notes"));
      await ui.capture("Files expand beneath the revision with the graph in view");
      ui.key("j");
      await ui.until("── notes.md ──");
      await ui.until("+ # Notes");
      assert(!ui.screen.captureCharFrame().includes("+ hello from the files pane"));
      await ui.capture("j selects the second file and the preview follows");
      await ui.resize(80, 24);
      await ui.until("A notes.md");
      await ui.capture("Expanded files at 80x24");
      await ui.resize(100, 30);
      ui.key("h");
      await ui.until("Change preview");
      await ui.until("+ # Notes");
      assert(ui.screen.captureCharFrame().includes("+ hello from the files pane"));
      assert(!ui.screen.captureCharFrame().includes("A notes.md"));
      assert.equal(ui.screen.renderer.root.findDescendantById("changed-files"), undefined);
      assert(ui.screen.captureCharFrame().includes("▌  @  "));
      await ui.capture("h collapses the files and restores the full diff");
    },
  },
  {
    name: "file-selection", title: "Select changed files, filter them, and keep the selection, at 80x24",
    async run(ui) {
      await ui.f.jj("describe", "-m", "Tidy docs and scripts");
      await Bun.write(`${ui.f.path}/hello.txt`, "hello, selected\n");
      for (const name of ["docs/guide.md", "docs/release notes.md", "scripts/build*.sh", "src/main.ts"]) await Bun.write(`${ui.f.path}/${name}`, `${name}\n`);
      await ui.resize(80, 24);
      ui.key("r", { ctrl: true });
      await ui.until("Tidy docs and scripts");
      await ui.settled();
      ui.key("l");
      await ui.until("A src/main.ts");
      // Select the release notes and the build script.
      ui.key("j"); ui.key(" "); ui.key("j"); ui.key("j"); ui.key(" ");
      await ui.until("2 selected");
      assert(ui.screen.captureCharFrame().includes("✓ A docs/release notes.md"));
      await ui.capture("Space selects files and the footer counts them");
      ui.key("/");
      await ui.until("Enter keep filter");
      await ui.type("DOCS");
      await ui.until("2 of 5 files");
      ui.key("RETURN");
      await ui.until("/DOCS  2 of 5 files");
      assert(!ui.screen.captureCharFrame().includes("build*.sh"));
      await ui.capture("A filter hides rows; the hidden selection still counts");
      ui.key("h");
      await ui.until("A scripts/build*.sh");
      assert(ui.screen.captureCharFrame().includes("✓ A scripts/build*.sh"));
      await ui.capture("h clears the filter first, and both files are still selected");
    },
  },
  {
    name: "file-actions", title: "Split and squash the selected files from the changed-files browser, at 80x24",
    async run(ui) {
      await ui.f.jj("describe", "-m", "Tidy docs and scripts");
      await Bun.write(`${ui.f.path}/hello.txt`, "hello, selected\n");
      for (const name of ["docs/guide.md", "docs/release notes.md", "scripts/build*.sh", "src/main.ts"]) await Bun.write(`${ui.f.path}/${name}`, `${name}\n`);
      await ui.resize(80, 24);
      ui.key("r", { ctrl: true });
      await ui.until("Tidy docs and scripts");
      await ui.settled();
      ui.key("l");
      await ui.until("A src/main.ts");
      await ui.until("m actions · highlighted file");
      await ui.capture("With nothing selected, file actions act on the highlighted file");
      ui.key("j"); ui.key(" "); ui.key("j"); ui.key("j"); ui.key(" ");
      await ui.until("m actions · 2 selected");
      ui.key("m");
      await ui.until("File actions · 2 selected");
      await ui.capture("m lists the file actions, naming what they act on");
      ui.choose("Split · 2 selected");
      await ui.until("Split files · 2 selected");
      assert(ui.screen.captureCharFrame().includes("[x] A docs/release notes.md"));
      await ui.capture("Split opens the file chooser with the selected files ticked");
      await ui.escape();
      await ui.until("File actions · 2 selected");
      await ui.escape();
      await ui.until("m actions · 2 selected");
      ui.key("S");
      await ui.until("Files: 2 selected");
      await ui.capture("S opens the squash form with the selected files as its files");
      await ui.escape();
      await ui.until("m actions · 2 selected");
      assert(ui.screen.captureCharFrame().includes("✓ A scripts/build*.sh"));
      await ui.capture("Escape returns to the files with the selection kept");
    },
  },
  {
    name: "split-refusal", title: "A replaced split description with a line starting JJ: is refused at review, at 80x24",
    async run(ui) {
      await ui.f.jj("describe", "-m", "Tidy docs and scripts");
      for (const name of ["docs/guide.md", "scripts/build.sh"]) await Bun.write(`${ui.f.path}/${name}`, `${name}\n`);
      await ui.resize(80, 24);
      ui.key("r", { ctrl: true });
      await ui.until("Tidy docs and scripts");
      await ui.settled();
      ui.key("l");
      await ui.until("A scripts/build.sh");
      ui.key(" ");
      ui.key("s");
      await ui.until("Split files · 1 selected");
      ui.key("c");
      await ui.until("First change description");
      await ui.type("Write the guide");
      ui.key("RETURN");
      await ui.until("Edit second description");
      ui.choose("Edit second description");
      await ui.until("Second change description");
      ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
      await ui.type("JJ: describe 0123456789ab -------");
      ui.key("RETURN");
      await ui.until("keep the original second description.");
      assert(!ui.screen.captureCharFrame().includes("Review before applying"));
      await ui.capture("jj would drop the JJ: line from its editor, so the split stops at review");
    },
  },
  {
    name: "hunk-gutters", title: "Hunks either side of line 100 start their code in the same column, and scrolling across a hunk that wraps into many rows keeps the view and the gutter, at 80x24",
    async run(ui) {
      const lines = Array.from({ length: 120 }, (_, index) => `line ${index + 1}`);
      await Bun.write(`${ui.f.path}/numbers.txt`, lines.join("\n") + "\n");
      await ui.f.jj("describe", "-m", "Add numbers");
      await ui.f.jj("new", "-m", "Edit lines 96 and 106");
      lines[95] = "line 96 edited"; lines[105] = "line 106 edited";
      await Bun.write(`${ui.f.path}/numbers.txt`, lines.join("\n") + "\n");
      await ui.resize(80, 24);
      ui.key("r", { ctrl: true });
      await ui.until("Edit lines 96 and 106");
      await ui.settled();
      // The refresh keeps the change that was selected, so go to the working copy, which holds the edits.
      ui.key("@");
      await ui.settled();
      await ui.until("@@ -93,7 +93,7 @@");
      // Scroll the preview until the end of the first hunk and the whole second hunk are on screen.
      for (let tick = 0; tick < 30 && !ui.screen.captureCharFrame().includes("line 109"); tick++) await ui.scroll("preview", "down");
      await ui.until("line 109");
      const rows = ui.screen.captureCharFrame().split("\n");
      // jj repeats a hunk's first line after its @@ range, so the code row is the last one with the text.
      const column = (text: string) => rows.findLast(row => row.includes(text))?.lastIndexOf(text);
      assert.notEqual(column("line 99"), undefined);
      assert.equal(column("line 99"), column("line 103"));
      assert.equal(column("line 106 edited"), column("line 103"));
      await ui.capture("Lines 99 and 103 start in the same column, though their hunks end either side of line 100");

      // A file whose short hunks' lines fill 3 rows of the code column beside a 2-digit gutter, then a hunk of 34 removed
      // lines that word wrapping breaks into 3 rows each, more than estimated. Its rows would need a third digit if opentui
      // counted them as line numbers. Scrolling down into it must neither move the view back nor widen the gutter.
      const code = ui.node("preview-text").width - 2 - 4;
      const narrower = code - 1;
      const words = (at: number) => `W${at} `.padEnd(Math.round(narrower * 0.55), "x") + " " + "y".repeat(Math.round(narrower * 0.7)) + " " + "z".repeat(Math.round(narrower * 0.45));
      const wide = (label: string) => label.padEnd(3 * code, ".");
      const original = Array.from({ length: 99 }, (_, index) => index < 62 ? wide(`L${index + 1}`) : index < 96 ? words(index + 1) : `line ${index + 1}`);
      await ui.f.jj("new", "-m", "Add wide");
      await Bun.write(`${ui.f.path}/wide.txt`, original.join("\n") + "\n");
      await ui.f.jj("new", "-m", "Edit wide lines");
      const edited = original.flatMap((line, index) => index >= 62 && index < 96 ? [] : [[3, 13, 23, 33, 43, 53].includes(index) ? wide(`E${index + 1}`) : line]);
      await Bun.write(`${ui.f.path}/wide.txt`, edited.join("\n") + "\n");
      ui.key("r", { ctrl: true });
      await ui.until("Edit wide lines");
      await ui.settled();
      ui.key("@");
      await ui.settled();
      await ui.until("@@ -1,7 +1,7 @@");
      // The preview's rows that start a line: its number, and the column its code starts in.
      const preview = ui.node("preview");
      const numbered = () => ui.screen.captureCharFrame().split("\n").slice(preview.screenY + 1, preview.screenY + preview.height - 1)
        .map(row => /^(\s*(\d+) [-+ ] )/.exec(row.slice(preview.screenX + 1))).filter(match => match !== null)
        .map(match => ({ line: Number(match[2]), column: match[1]!.length }));
      // Most of the way to where the long hunk is laid out, then a wheel step at a time.
      (preview as ScrollBoxRenderable).scrollTo(115);
      await ui.settled();
      let before = numbered()[0]!;
      const narrow = before.column;
      for (let tick = 0; tick < 200 && before.line < 90; tick++) {
        await ui.scroll("preview", "down");
        const now = numbered()[0]!;
        assert.ok(now.line >= before.line, `Scrolling down moved the view back from line ${before.line} to line ${now.line}:\n${ui.screen.captureCharFrame()}`);
        assert.equal(now.column, narrow, `The gutter widened at line ${now.line}:\n${ui.screen.captureCharFrame()}`);
        before = now;
      }
      assert.ok(before.line >= 90);
      await ui.capture("Scrolled down into the hunk of many wrapped rows, without moving back or widening the gutter");
    },
  },
  {
    name: "file-absorb", title: "Absorb only the selected files from the changed-files browser, at 80x24",
    async run(ui) {
      const names = ["docs/guide.md", "docs/release notes.md", "scripts/build*.sh"];
      for (const name of names) await Bun.write(`${ui.f.path}/${name}`, `${name}\nfirst draft\n`);
      await ui.f.jj("describe", "-m", "Add docs and scripts");
      await ui.f.jj("new", "-m", "Review fixes");
      for (const name of names) await Bun.write(`${ui.f.path}/${name}`, `${name}\nreviewed\n`);
      await ui.resize(80, 24);
      ui.key("r", { ctrl: true });
      await ui.until("Review fixes");
      await ui.settled();
      // The refresh keeps the change that was selected, so go to the working copy, which holds the fixes.
      ui.key("@");
      await ui.settled();
      ui.key("l");
      await ui.until("M scripts/build*.sh");
      // Select the release notes and the build script.
      ui.key("j"); ui.key(" "); ui.key("j"); ui.key(" ");
      await ui.until("m actions · 2 selected");
      ui.key("m");
      await ui.until("File actions · 2 selected");
      // Absorb is the last entry; at 80x24 the list scrolls to it.
      for (let step = 0; step < 4; step++) ui.key("j");
      await ui.until("Absorb · 2 selected");
      await ui.capture("m lists Absorb, naming the files it acts on");
      ui.key("RETURN");
      await ui.until("Absorb preview · 2 files");
      await ui.until("Absorbed changes into 1 revisions");
      assert(ui.screen.captureCharFrame().includes("Only these 2 files' edits can move"));
      await ui.capture("The preview absorbs only the two selected files");
      await ui.escape();
      await ui.until("File actions · 2 selected");
      await ui.escape();
      await ui.until("m actions · 2 selected");
      assert(ui.screen.captureCharFrame().includes("✓ M scripts/build*.sh"));
      await ui.capture("Escape returns to the files with the selection kept");
    },
  },
  {
    name: "file-restore", title: "Restore the selected files from the parent in the changed-files browser, at 80x24",
    async run(ui) {
      const names = ["docs/guide.md", "docs/release notes.md", "scripts/build*.sh"];
      for (const name of names) await Bun.write(`${ui.f.path}/${name}`, `${name}\nfirst draft\n`);
      await ui.f.jj("describe", "-m", "Add docs and scripts");
      await ui.f.jj("new", "-m", "Review fixes");
      for (const name of names) await Bun.write(`${ui.f.path}/${name}`, `${name}\nreviewed\n`);
      await ui.resize(80, 24);
      ui.key("r", { ctrl: true });
      await ui.until("Review fixes");
      await ui.settled();
      ui.key("@");
      await ui.settled();
      ui.key("l");
      await ui.until("M scripts/build*.sh");
      // Select the release notes and the build script.
      ui.key("j"); ui.key(" "); ui.key("j"); ui.key(" ");
      await ui.until("m actions · 2 selected");
      ui.key("m");
      await ui.until("File actions · 2 selected");
      // The restore entries come last; at 80x24 the list scrolls to them.
      for (let step = 0; step < 5; step++) ui.key("j");
      await ui.until("Restore from parent · 2 selected");
      await ui.capture("m lists Restore from parent and from another revision, naming the files they act on");
      ui.key("RETURN");
      await ui.until("Restore files preview · 2 files from parent");
      await ui.until("Changes to");
      assert(ui.screen.captureCharFrame().includes("Overwrites these 2 paths in"));
      await ui.capture("The preview names the source, the destination and the paths it overwrites");
      await ui.escape();
      await ui.until("File actions · 2 selected");
      await ui.escape();
      await ui.until("m actions · 2 selected");
      assert(ui.screen.captureCharFrame().includes("✓ M scripts/build*.sh"));
      await ui.capture("Escape returns to the files with the selection kept");
    },
  },
  {
    name: "file-history", title: "Show a changed file's history from the changed-files browser, and return, at 80x24",
    async run(ui) {
      // The release notes change in three revisions; the build script, whose * would match build.sh as a glob, in one.
      const steps: [string, Record<string, string>][] = [
        ["Draft release notes", { "docs/release notes.md": "draft", "scripts/build.sh": "build" }],
        ["Add the build script", { "scripts/build*.sh": "build all" }],
        ["Reword release notes", { "docs/release notes.md": "reworded", "scripts/build.sh": "build quietly" }],
        ["Final release notes", { "docs/release notes.md": "final", "scripts/build*.sh": "build all quietly" }],
      ];
      for (const [description, contents] of steps) {
        await ui.f.jj("new", "-m", description);
        for (const [name, text] of Object.entries(contents)) await Bun.write(`${ui.f.path}/${name}`, `${text}\n`);
      }
      await ui.resize(80, 24);
      ui.key("r", { ctrl: true });
      await ui.until("Final release notes");
      await ui.settled();
      ui.key("@");
      await ui.settled();
      ui.key("l");
      await ui.until("M scripts/build*.sh");
      await ui.until("H history");
      await ui.capture("The changed-files browser offers the highlighted file's history");
      ui.key("H");
      await ui.until('revset: files(root-file:"docs/release notes.md")  ·  3 revisions');
      await ui.capture("The graph lists the revisions that change that path");
      ui.key("o", { ctrl: true });
      await ui.until("M scripts/build*.sh");
      await ui.capture("Return restores the revset and the files browser");
    },
  },
  {
    name: "rebase", title: "Rebase preview and cancellation",
    async run(ui) {
      const before = await ui.repo.operationId();
      ui.key("r");
      await ui.until("Rebase from ●");
      ui.key("j"); ui.key("j");
      ui.key("RETURN");
      await ui.until("Review before applying");
      await ui.until("Current tree");
      await ui.until("After rebase");
      await ui.capture("Review current and proposed trees");
      assert.equal(await ui.repo.operationId(), before);
      await ui.resize(80, 24);
      await ui.capture("Preview at 80x24");
      const left = ui.node("confirmation-trees-before"), right = ui.node("confirmation-trees-after");
      assert(left.screenX < right.screenX);
      assert.equal(left.screenY, right.screenY);
      ui.key("ESCAPE");
      await ui.until("Enter preview");
      ui.key("ESCAPE");
      await ui.until("Cancelled.");
      await ui.capture("Cancelled without changing the repository");
      assert.equal(await ui.repo.operationId(), before);
    },
  },
  {
    name: "rebase-targets", title: "Rebase insert after and between, inline and in the form, at 80x24",
    async run(ui) {
      // Initial feature has children B and X; B is a branch point with children C and D. X, the working copy, moves.
      await ui.f.jj("describe", "-m", "B");
      await ui.f.jj("new", "-m", "C");
      await ui.f.jj("new", "-m", "D", "description(exact:'B\n')");
      await ui.f.jj("new", "-m", "X", "feature");
      ui.key("r", { ctrl: true });
      await ui.until("6 revisions");
      await ui.resize(80, 24);
      await ui.settled();
      const before = await ui.repo.operationId();
      const revision = async (name: string) => (await ui.repo.snapshot(`description(exact:${JSON.stringify(name + "\n")})`)).revisions[0]!;
      const [b, c, x] = [await revision("B"), await revision("C"), await revision("X")];
      const cursorTo = async (target: { commitId: string }) => {
        const log = ui.node("revisions") as unknown as { revisions: { commitId: string }[]; getSelectedIndex(): number };
        const index = log.revisions.findIndex(item => item.commitId === target.commitId);
        for (let at = log.getSelectedIndex(); at !== index; at += at < index ? 1 : -1) ui.key(at < index ? "j" : "k");
        await ui.settled();
      };
      await cursorTo(x);
      ui.key("r");
      await ui.until("Rebase: choose destination");
      ui.key("m"); ui.key("m");
      await ui.until("Rebase: insert after");
      await cursorTo(b);
      await ui.capture("Inline rebase with the insert after target on a branch point");
      ui.key("RETURN");
      await ui.until("Rebase preview · insert after");
      await ui.until("After rebase");
      await ui.capture("Insert after review marks the destination's children that move along");
      ui.key("ESCAPE");
      await ui.until("Rebase: insert after");
      ui.key("m");
      await ui.until("Rebase between: after");
      ui.key("RETURN");
      await ui.until("Rebase between: before");
      await cursorTo(c);
      await ui.capture("Between: the first boundary is kept while the second is chosen");
      ui.key("RETURN");
      await ui.until("Rebase preview · between two revisions");
      await ui.until("After rebase");
      await ui.capture("Between review names both boundaries");
      ui.key("ESCAPE"); await ui.until("Rebase between: before");
      ui.key("ESCAPE"); await ui.until("Rebase between: after");
      ui.key("ESCAPE"); await ui.until("Cancelled.");
      assert.equal(await ui.repo.operationId(), before);
      await cursorTo(x);
      ui.key(" ");
      ui.choose("Rebase");
      await ui.until("Destination: Choose a revision");
      ui.key("m"); ui.key("m"); ui.key("m");
      await ui.until("Target: Between two revisions");
      await ui.until("Choose the revision to insert after first.");
      await ui.capture("The form's target row; between asks for both boundaries");
      assert.equal(await ui.repo.operationId(), before);
    },
  },
  {
    name: "readme", title: "README: review a login change and rebase its stack onto main",
    async run(ui) {
      ui.key("t");
      await ui.until("Previewing");
      ui.choose("Catppuccin Mocha");
      await ui.until("Theme: Catppuccin Mocha");

      const commit = async (message: string, file: string, content: string, parent = "@") => {
        await ui.f.jj("new", parent, "-m", message);
        await Bun.write(`${ui.f.path}/${file}`, `${content}\n`);
      };
      await commit("Set up the web app", "README.md", "# Dashboard", "root()");
      await ui.f.jj("abandon", "feature::");
      await commit("Add page routing", "routes.js", 'export const routes = ["/", "/account"];');
      await commit("Add a dark theme", "dark.css", "body { background: #101820; color: #d6e2eb; }");
      await commit("Follow system colors", "style.css", '@import "dark.css" (prefers-color-scheme: dark);');
      await ui.f.jj("bookmark", "create", "theme");
      await commit("Build the navigation bar", "nav.js", `export function navigation(user) {
  return [
    link("/", "Home"),
    link("/account", "Account"),
  ];
}`, "theme--");
      await commit("Add session support", "session.js", "export const session = { user: null };");
      await commit("Show login link to guests", "nav.js", `export function navigation(user) {
  return [
    link("/", "Home"),
    user
      ? link("/account", "Account")
      : link("/login", "Log in"),
  ];
}`);
      await ui.f.jj("metaedit", "--author", "Sam Lee <sam@example.com>");
      await ui.f.jj("bookmark", "create", "login");
      await commit("Test guest navigation", "nav.test.js", 'expect(navigation(null)).toContainEqual(link("/login", "Log in"));');
      await commit("Add a settings page", "settings.html", "<h1>Settings</h1>", "login-");
      await commit("Update the dashboard", "index.html", "<h1>Dashboard</h1>");
      await ui.f.jj("bookmark", "create", "main");
      ui.key("r", { ctrl: true });
      await ui.until("11 revisions");
      await ui.settled();
      ui.key("j"); ui.key("j"); ui.key("j");
      await ui.until("diff --git a/nav.js");
      await ui.capture("Login diff");
      ui.key("r");
      await ui.until("include descendants");
      ui.key("TAB");
      await ui.until("[x] include descendants");
      ui.key("k"); ui.key("k"); ui.key("k");
      ui.key("RETURN");
      await ui.until("After rebase");
      await ui.until("Current tree");
      await ui.resize(70, 28);
      await ui.capture("Rebase preview");
    },
  },
  {
    name: "scope-toggle", title: "Tab toggles inline rebase scope and n creates a child immediately",
    async run(ui) {
      await ui.f.jj("new", "-m", "Follow-up on next change");
      ui.key("r", { ctrl: true });
      await ui.until("4 revisions");
      await ui.settled();
      const snapshot = await ui.repo.snapshot("all()");
      const marked = (description: string) => {
        const index = snapshot.graph.findIndex(row => row.kind === "revision" && row.revision.description.startsWith(description));
        const label = ui.node(`revision-label-${index}`);
        assert(label instanceof TextRenderable);
        return label.content.chunks.map(chunk => chunk.text).join("").startsWith("● ");
      };
      const before = await ui.repo.operationId();
      ui.key("j");
      await ui.until("+ hello from jj-evolved");
      ui.key("r");
      await ui.until("[ ] include descendants (3 changes)");
      assert(ui.screen.captureCharFrame().includes("Tab descendants"));
      assert(marked("Initial feature") && !marked("Next change") && !marked("Follow-up"));
      await ui.capture("Inline rebase starts with the change alone");
      ui.key("s");
      await ui.screen.renderOnce();
      assert(ui.screen.captureCharFrame().includes("[ ] include descendants"));
      ui.key("TAB");
      await ui.until("[x] include descendants (3 changes)");
      assert(marked("Initial feature") && marked("Next change") && marked("Follow-up"));
      await ui.capture("Tab checks the scope box and marks every moving descendant");
      ui.key("TAB");
      await ui.until("[ ] include descendants (3 changes)");
      assert(!marked("Next change"));
      ui.key("ESCAPE");
      await ui.until("Cancelled.");
      assert.equal(await ui.repo.operationId(), before);
      await ui.capture("Escape cancels without touching the repository");
      ui.key("n");
      await ui.until("Created a new change");
      await ui.until("5 revisions");
      await ui.settled();
      const child = (await ui.repo.snapshot("@")).revisions[0];
      assert(child);
      const parent = (await ui.repo.snapshot("feature")).revisions[0];
      assert.deepEqual(child.parents, [parent?.commitId]);
      assert.notEqual(await ui.repo.operationId(), before);
      const frame = ui.screen.captureCharFrame();
      assert(frame.includes(child.changeId.slice(0, 8)) && !frame.includes("Create child"));
      await ui.capture("n creates and selects an empty child immediately with the result toast");
    },
  },
  {
    name: "states", title: "Empty history and an editable error",
    async run(ui) {
      ui.key("L");
      await ui.prompt("none()");
      await ui.until("No revisions match");
      await ui.capture("Empty revset");
      ui.key("L");
      await ui.prompt("all()");
      await ui.until("3 revisions");
      ui.key(" ");
      ui.choose("Set bookmark");
      await ui.until("Set bookmark ─");
      await ui.type("bad name");
      ui.key("RETURN");
      await ui.until('Git cannot use the bookmark name "bad name"');
      await ui.capture("Invalid bookmark name error retains the input in the row");
      assert(ui.node("bookmark-input").focused);
      ui.key("ESCAPE");
    },
  },
  {
    name: "narrow", title: "Long names at 80 columns: two header rows and one rule for cutting text",
    async run(ui) {
      const description = "Validate retry behaviour on intermittent network failures in the dashboard widgets loader";
      await ui.f.jj("describe", "-m", description);
      await ui.f.jj("bookmark", "create", "login-flow-redesign", "deps-upgrade-candidate", "-r", "@");
      await ui.resize(80, 24);
      ui.key("r", { ctrl: true });
      await ui.until("[deps-upgrade-");
      await ui.settled();
      const screen = ui.screen.captureCharFrame();
      const rows = screen.split("\n");
      assert.match(rows[0] ?? "", /^jj-evolved {2}· {2}/);
      assert.match(rows[1] ?? "", /^revset: .*Ready\.\s*$/);
      assert.match(screen, /Validate retry .*…/);
      assert.match(screen, /\[deps-upgrade-\S*…│/);
      assert.doesNotMatch(screen, /\.\.\./);
      await ui.capture("Graph and preview at 80x24");
      ui.key("r");
      await ui.until("Rebase: choose destination");
      ui.key("j");
      ui.key("RETURN");
      await ui.until("Current tree");
      assert.doesNotMatch(ui.screen.captureCharFrame(), /\.\.\./);
      await ui.capture("Rebase review at 80x24");
      // The pane title stays visible above the review, so wait for the inline hint the review covered.
      ui.key("ESCAPE"); await ui.until("Rebase from");
      ui.key("ESCAPE"); await ui.until("Cancelled.");
      await ui.resize(120, 40);
      ui.key("k");
      await ui.until("Commit    ");
      await ui.capture("Graph and preview at 120x40");
    },
  },
  {
    name: "bookmarks", title: "Drag a bookmark and cancel the preview",
    async run(ui) {
      const snapshot = await ui.repo.snapshot("all()");
      const bookmarks = await ui.repo.bookmarks();
      const source = bookmarks.find(bookmark => bookmark.name === "feature" && !bookmark.remote);
      assert(source);
      const row = snapshot.graph.findIndex(row => row.kind === "revision" && source.targets.includes(row.revision.commitId));
      const sourceRow = snapshot.graph[row];
      assert(sourceRow?.kind === "revision");
      const badge = bookmarks.filter(bookmark => bookmark.targets.includes(sourceRow.revision.commitId))
        .findIndex(bookmark => bookmark.name === "feature" && !bookmark.remote);
      const target = snapshot.graph.findIndex(row => row.kind === "revision" && row.revision.workingCopy);
      const before = await ui.repo.operationId();
      await ui.drag(`bookmark-${row}-${badge}`, `revision-row-${target}`);
      await ui.until("Review before applying");
      await ui.capture("Bookmark move preview");
      assert.equal(await ui.repo.operationId(), before);
      await ui.escape();
      await ui.capture("Cancelled bookmark move");
      assert.deepEqual(await ui.repo.bookmarks(), bookmarks);
    },
  },
  {
    name: "themes", title: "Live theme preview",
    async run(ui) {
      ui.key("t");
      await ui.until("Previewing Dark");
      await ui.capture("Dark theme dialog");
      ui.key("j");
      await ui.until("Previewing Light");
      await ui.capture("Light theme dialog");
      ui.key("j");
      await ui.until("Previewing Gruvbox Dark");
      await ui.capture("Gruvbox theme dialog");
      await ui.escape();
      await ui.capture("Restored the original theme");
    },
  },
  {
    name: "mouse-selection", title: "Text dragged over in a diff takes the theme's selected colours, at 80x24",
    async run(ui) {
      const lines = (greeting: string) => ["export function greet(name: string) {", `  const message = "${greeting}, " + name;`, "  console.log(message);", "  return message;", "}", ""].join("\n");
      await Bun.write(`${ui.f.path}/greet.ts`, lines("Hello"));
      await ui.f.jj("new", "-m", "Friendlier greeting");
      await Bun.write(`${ui.f.path}/greet.ts`, lines("Welcome back"));
      await ui.resize(80, 24);
      // Scenarios start in Dark; each theme here is picked by name.
      async function useTheme(label: string) {
        ui.key("t");
        await ui.until("Previewing");
        ui.choose(label);
        await ui.until(`Theme: ${label}`);
      }
      async function selectHunk() {
        await ui.selectText("const message = \"Hello", "console.log");
        assert.match(ui.screen.renderer.getSelection()?.getSelectedText() ?? "", /^const message = "Hello[^]*console\.log$/);
      }
      await useTheme("Terminal");
      ui.key("r", { ctrl: true });
      await ui.until("Friendlier greeting");
      await ui.settled();
      ui.key("@");
      await ui.until("Welcome back");
      await ui.settled();
      // Scroll the change's details away so the whole hunk shows.
      for (let row = 0; row < 4; row++) ui.key("n", { ctrl: true });
      await ui.screen.waitForVisualIdle();
      await selectHunk();
      await ui.capture("Terminal theme: lines of the diff selected with the mouse");
      await useTheme("Light");
      await selectHunk();
      await ui.capture("Light theme: the same selection");
      await useTheme("Tokyo Night");
      await selectHunk();
      await ui.capture("Tokyo Night: the same selection, over the removed and added lines' tints");
    },
  },
  {
    name: "unicode", title: "Unicode description via bracketed paste",
    async run(ui) {
      const description = "日本語 café 👩‍💻";
      ui.key("RETURN");
      await ui.until("Describe");
      ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
      await ui.paste(description);
      await ui.capture("Pasted Unicode description");
      ui.key("s", { ctrl: true });
      await ui.until("Saved the description");
      assert.equal((await ui.repo.snapshot("@")).revisions[0]?.description.trim(), description);
      await ui.capture("Saved Unicode description");
    },
  },
  {
    name: "describe-keys", title: "Enter adds description lines; Ctrl+S saves; Escape guards edits",
    async run(ui) {
      const editor = () => ui.node("description-input") as TextareaRenderable;
      ui.key("RETURN");
      await ui.until("^S save  Enter newline");
      assert(ui.screen.captureCharFrame().includes("Esc cancel"));
      await ui.capture("Description editor opens with save and newline hints");
      ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
      await ui.type("Add login form");
      ui.key("RETURN");
      await ui.type("Validates the email field before submitting.");
      await ui.until("Validates the email field");
      assert.equal(editor().plainText, "Add login form\nValidates the email field before submitting.");
      assert.equal((await ui.repo.snapshot("@")).revisions[0]?.description.trim(), "Next change");
      await ui.capture("Enter starts a second line without saving");
      ui.key("s", { ctrl: true });
      await ui.until("Saved the description");
      assert.equal((await ui.repo.snapshot("@")).revisions[0]?.description, "Add login form\nValidates the email field before submitting.\n");
      await ui.until("Add login form");
      await ui.capture("Ctrl+S saved both lines; the graph shows the new subject");
      ui.key("RETURN");
      await ui.until("Enter newline");
      await ui.type(" (draft)");
      ui.key("ESCAPE");
      await ui.until("Unsaved changes. Esc again discards, ^S saves.");
      assert.equal(editor().visible, true);
      await ui.capture("First Escape warns about unsaved edits instead of discarding");
      ui.key("ESCAPE");
      for (let attempt = 0; attempt < 50 && ui.screen.renderer.root.findDescendantById("description-input")?.visible; attempt++) await Bun.sleep(10);
      await ui.capture("Second Escape discarded the draft; the saved description is unchanged");
      assert.equal(ui.screen.renderer.root.findDescendantById("description-input")?.visible, false);
      assert.equal((await ui.repo.snapshot("@")).revisions[0]?.description, "Add login form\nValidates the email field before submitting.\n");
    },
  },
  {
    name: "review-retry", title: "Stale rebase review, refresh, and apply",
    async run(ui) {
      const source = (await ui.repo.snapshot("@")).revisions[0];
      assert(source);
      ui.key(" ");
      ui.choose("Rebase");
      await ui.until("Destination: Choose a revision");
      ui.key("RETURN");
      await ui.until("j/k choose");
      ui.key("j");
      ui.key("RETURN");
      await ui.until("Preview ready");
      await ui.capture("Form has a reviewed rebase onto root");
      await ui.f.jj("bookmark", "create", "external-operation");
      const external = await ui.repo.operationId();
      ui.key("j"); ui.key("j");
      ui.key("RETURN");
      await ui.until("Repository changed");
      await ui.capture("Stale review rejected; destination and draft retained");
      assert.equal(await ui.repo.operationId(), external);
      assert.deepEqual((await ui.repo.snapshot(source.changeId)).revisions[0]?.parents, source.parents);
      assert(ui.screen.captureCharFrame().includes("Destination: zzzzzzzz"));
      ui.key("p");
      await ui.until("Preview ready");
      await ui.capture("Refreshed review is ready to apply");
      ui.key("RETURN");
      await ui.until("Rebased ");
      assert.deepEqual((await ui.repo.snapshot(source.changeId)).revisions[0]?.parents, ["0".repeat(40)]);
      assert.equal(ui.screen.renderer.root.findDescendantById("history-form"), undefined);
      await ui.capture("Rebase applied once and form closed");
    },
  },
  {
    name: "action-menu", title: "Grouped action menu with a key column and filtering",
    async run(ui) {
      const operation = await ui.repo.operationId();
      ui.key(" ");
      await ui.until("── Edit ──");
      const chooser = ui.node("action-choices");
      assert(chooser instanceof SelectRenderable);
      const selected = () => chooser.getSelectedOption()?.value;
      assert.equal(chooser.options[0]?.description, "── Edit ──");
      // The gap between groups is above a header, so each header sits directly on its first item.
      const box = ui.node("action-overlay");
      const lines = ui.screen.captureCharFrame().split("\n").map(line => Array.from(line).slice(box.screenX + 1, box.screenX + box.width - 1).join(""));
      const history = lines.findIndex(line => line.includes("── History ──"));
      assert.equal(lines[history - 1]?.trim(), "");
      assert.match(lines[history + 1] ?? "", /\bRebase\b/);
      assert.equal(chooser.getSelectedOption()?.name, "Enter  Describe");
      assert.equal(selected(), "Describe");
      await ui.capture("Grouped actions with a shortcut column");
      ui.key("j"); ui.key("j"); ui.key("j"); ui.key("j");
      await ui.until("▶ r      Rebase");
      assert.equal(selected(), "Rebase");
      assert(chooser.options.slice(1, chooser.getSelectedIndex()).some(option => option.description === "── History ──"));
      await ui.capture("Moving down skips the History header");
      ui.key("/"); await ui.type("spl");
      await ui.until("Split in diff editor");
      assert.deepEqual(chooser.options.map(option => option.value), ["History", "Split (choose files)", "Split in diff editor"]);
      assert.equal(selected(), "Split (choose files)");
      await ui.capture("Filtering with spl keeps only the split actions");
      ui.key("ESCAPE");
      await ui.until("▶ Enter  Describe");
      assert.equal(chooser.options.length > 20, true);
      assert.equal(ui.node("action-choices").focused, true);
      await ui.resize(80, 24);
      await ui.until("── Edit ──");
      await ui.capture("Grouped menu with key column at 80x24");
      ui.key("ESCAPE");
      await ui.until("Change preview");
      assert.equal(ui.screen.renderer.root.findDescendantById("action-overlay")?.visible, false);
      assert.equal(await ui.repo.operationId(), operation);
    },
  },
  {
    name: "preview-race", title: "Late diff success and failure cannot replace the selection",
    async run(ui) {
      const originalDiff = ui.repo.diff.bind(ui.repo);
      for (const outcome of ["success", "failure"] as const) {
        const started = Promise.withResolvers<void>();
        const release = Promise.withResolvers<void>();
        const finished = Promise.withResolvers<void>();
        let delay = true;
        ui.repo.diff = async (revision, files) => {
          if (!delay) return originalDiff(revision, files);
          delay = false;
          started.resolve();
          try {
            await release.promise;
            if (outcome === "failure") throw new Error("Obsolete diff failure");
            // A real diff would be cached and served next round without calling this mock.
            return "Obsolete diff success";
          } finally { finished.resolve(); }
        };
        try {
          ui.key("j");
          await started.promise;
          await ui.until("Loading diff…");
          await ui.capture(`Older diff pending before ${outcome}`);
          ui.key("k");
          await ui.until("Empty change.");
          await ui.capture("New selection displayed before older request settles");
          release.resolve();
          await finished.promise;
          await ui.capture(`Late ${outcome} leaves the new selection intact`);
          const frame = ui.screen.captureCharFrame();
          assert(frame.includes("Empty change."));
          assert(!frame.includes("+ hello from jj-evolved"));
          assert(!frame.includes(`Obsolete diff ${outcome}`));
        } finally {
          release.resolve();
          ui.repo.diff = originalDiff;
        }
      }
    },
  },
  {
    name: "publish", title: "Publish a change: g then p advances the nearest bookmark and pushes; n pushes under another name",
    async run(ui) {
      const remote = `${ui.f.path}/.jj/demo-remote.git`;
      const git = Bun.spawn(["git", "init", "--bare", remote], { stdout: "ignore", stderr: "pipe" });
      assert.equal(await git.exited, 0);
      await ui.f.jj("git", "remote", "add", "origin", remote);
      await Bun.write(`${ui.f.path}/login.txt`, "login form\n");
      await ui.f.jj("describe", "-m", "Add login form");
      ui.key("r", { ctrl: true });
      await ui.until("Add login form");
      await ui.settled();
      await ui.capture("A described change on top of the feature bookmark");
      ui.key("g");
      await ui.until("Advance feature here and push");
      await ui.capture("g opens the Git menu, which names the bookmark p will use");
      ui.key("p");
      await ui.until("Published feature to origin");
      await ui.settled();
      await ui.capture("p advances feature to the change and pushes it without a further prompt");
      const commit = (await ui.repo.snapshot("@")).revisions[0]!.commitId;
      const pushed = (name: string) => Bun.spawn(["git", "--git-dir", remote, "rev-parse", `refs/heads/${name}`], { stdout: "pipe" });
      assert.equal((await new Response(pushed("feature").stdout).text()).trim(), commit);
      ui.key("g");
      await ui.until("Push under another name");
      await ui.capture("With one bookmark inferred, n pushes the change under another name");
      ui.key("n");
      await ui.until("Bookmark to push to origin");
      await ui.capture("n asks for another name, starting from the one jj would generate");
      ui.key("a", { ctrl: true }); ui.key("k", { ctrl: true });
      await ui.type("login");
      ui.key("RETURN");
      await ui.until("Published login to origin");
      await ui.settled();
      await ui.capture("The bookmark is created, tracked and pushed");
      assert.equal((await new Response(pushed("login").stdout).text()).trim(), commit);
    },
  },
  {
    name: "picker-back", title: "Escape steps back one picker level at a time",
    async run(ui) {
      const selected = () => (ui.node("action-choices") as SelectRenderable).getSelectedOption()?.name;
      ui.key("b");
      await ui.until("Git remotes");
      await ui.until("Esc close");
      await ui.capture("Bookmark list");
      ui.choose("feature");
      await ui.until("Move bookmark");
      assert(ui.screen.captureCharFrame().includes("Esc back"));
      ui.key("j");
      await ui.capture("Actions for the feature bookmark");
      ui.key("ESCAPE");
      await ui.until("Esc close");
      assert.equal(selected(), "feature");
      assert(!ui.screen.captureCharFrame().includes("Move bookmark"));
      await ui.capture("Escape returns to the bookmark list with feature still selected");
      ui.key("ESCAPE");
      await ui.until("Empty change.");
      assert.equal(ui.screen.renderer.root.findDescendantById("action-overlay")?.visible, false);
      await ui.capture("Second Escape closes the overlay");
    },
  },
];
