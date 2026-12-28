# TypeScript and Blood versions compared

## Batch 1: local changes

**Build `4d1d242` passed and may be used on real repositories for local changes.** In each helper setting it passed 258 input checks, 112 description checks, 22 undo checks, 125 safety checks without the slow cases and 128 with them, and 406 checks of local writes. Of 301 behaviour checks, 295 passed without the helper and 291 with it; the rest are the known differences below. Twelve failures during the runs were explained and passed when repeated. Launch time was not measured again on this build.

Don't confirm an action while another program is writing to the repository.

### The race that held up earlier builds

Build `f1744d6` was withdrawn. A file save between the last check and the jj command can move edited content out of the working directory while the app reports success. No second jj command is needed. The earlier checks below missed this case. Remote operations are also on hold.

We paused each write just before jj ran, saved `x.txt` on the working-copy change X, and resumed. All eight reported success. New and edit selected the older version of X or its child. Describe and rebase created a divergent version while the edited X stayed checked out. Abandon made only a snapshot and left X in place. Both squash paths rewrote the destination but left X as the working copy. Undo of a rebase left two versions of X, with the edited version still on its old parent. In new, edit and both squashes, the exact edit was gone from disk. We found the original edited bytes in operation history in all eight cases.

If this happens, inspect `jj op log` and the working-copy change at the snapshot operation before taking further action. A single undo may leave the other version in place.

### Concurrent writes and later candidates

The same race also affects the original. We paused new, edit, describe, abandon, both squash paths, rebase and undo immediately before execution. An independent file save targeting `@` exposed the issue in both programs with either helper setting. In a separate test, we made jj return 255 after a successful write. Both programs missed the committed result or the necessary checkout advice on all nine paths, including the external editor.

`4bf198e` passed 73 local race and result checks and 10 external-editor checks per helper setting. These included a failed first readback after Describe, a real concurrent checkout during external editing, and recovery of the exact draft path and bytes after the editor failed or jj was killed. The guarded writes refused hidden targets. A checkout error after a commit warned that the files might differ from `@` and recommended `jj status`, then `jj workspace update-stale` only if jj reported a stale workspace.

Two uninterrupted cases still failed on `4bf198e`. Rebase onto a descendant could report the wrong parent even when jj had correctly rewritten that destination (seed `92002`). The undo review displayed internal revision expressions and a write marker. On the combined candidate `4d1d242`, the exact seed matched the original and plain jj in both modes without a warning. The app also passed both regressions with and without the helper. In each mode 24 directed histories and seven three-parent merge cases matched plain jj, including undo, with no warnings or refusals. The wider checks then passed as listed above.

#### Squash, undo, then abandon

We squashed the bottom change into the top of a three-change stack and tried the opposite direction in separate repositories. After undo we requested abandon of the bottom change. Each program ran five trials in each direction at each pace: as fast as the review allowed, and with 1.25-second pauses. Neither app refused any of its 20 trials. Plain jj refused four of five fast bottom-into-top abandon previews and none of the other 15. These small samples describe the test machine only.

With identical rewrite timestamps forced for squash and abandon, jj exited 255 preparing Blood’s abandon preview. The first line was “Internal error: Unexpected error from backend”. Ctrl+E showed “Newly-created commit … already exists” without suggesting a retry. The original previews squash but skips the detached abandon preview. In every observed refusal the live operation, visible commits, user refs and files stayed unchanged. After the clock advanced, requesting a fresh review worked. Detached previews can still create internal jj objects.

### Earlier checks

Since `8ad5749`, `62a9031` changed disk warnings and `f1744d6` changed input and text fields. The historical stalled-paste warning below concerns older builds. All write tests use generated repositories.

| Independent checks on `8ad5749` | Helper | Passed |
|---|---|---:|
| Describe, squash form, held Enter and pastes | On | 112/112 |
| Undo | On | 22/22 |
| Safety, including slow cases | On | 128/128 |
| Five slow timeout cases only | Off | 5/5 |

The five timeout cases also passed on `6611d88` with and without the helper. They cover a command that handles termination, one that ignores it, a completed write, an unknown result and quitting during a timeout.

On `62a9031`, 347 checks passed in each helper setting: 22 undo, 78 abandon, 83 squash, 75 squash form, 61 further squash checks and 28 undo-related safety checks. Killing jj while the app remained open sometimes left a mix of old and new state. The tests checked that jj could recover the prior history and files. They also suspended jj during a write through the timeout and checked the message and recovery. An interrupted write can require manual recovery.

On `f1744d6`, the clean app matched the candidate (SHA-256 `274818f075a4a24cf64a82f2ca376920b98366936220b86abe7fd1c2d248ff2a`). All 514 independent checks passed in each mode: 112 description and squash checks, 144 local form, description and paste checks, and 258 input checks. In another helper run, `link-graph-7-5` stopped on a screen difference. Decoding its terminal packets showed just two selection markers changing from `┃` to `▌` when the background colour arrived. The selection and diff stayed put and nothing was written. Both independent runs completed the remaining steps.

**Review limits:** a description can occupy the whole review, a line feed in a filename can make a diff misleading, and undo can shorten hashes inside a diff. Check suspicious reviews with jj before applying. On terminals without key release reports, repeated bare `n` or `e` can act as separate presses.

### Behaviour and screen comparison

On `f1744d6`, 295 of 301 checks passed without the helper and 291 with it. Both had six known differences: five checks of scroll thumb position near the ends and an extra load message on Ctrl+L in Files. The original also failed the five scroll checks. Four checks that intercept command-line reads don't apply with the helper: two startup errors, refresh failure after applying a change, and the literal tab in a revset argument.

The full comparison on `8ad5749` covered 6,949 screens. The two helper settings matched visually throughout. Against the original, 4,871 screens had intended differences and 3,089 had known differences; the groups overlap. On 47 screens the original exposed too little of a row or its neighbours to verify all text and ordering. We repeated 364 screens across 15 scenes on `f1744d6`. Both modes matched each other and the earlier port on all 364.

The review resize comparison passed 29 of 30 repetitions without the helper and 30 of 30 with it on `f1744d6` (one-minute load at start: 5.2–20.1). In the exception at 1×1, the resized review showed a cyan line. The fresh terminal emitted only a blank before exit. The cause remains unexplained. The earlier 20×5 mismatch did not recur after the comparison waited for the fresh review title.

### What happened to split input

In each helper setting on `f1744d6`, all 432 splits across nine fields passed. We typed and pasted `é`, `漢` and `😀` split at every byte boundary, with gaps from 20 ms to 2.1 seconds. Stray bytes left the next key and Esc usable. In single-line fields, pasting coloured text kept the ordinary letters, a pasted ID with a final newline found its change, CR and LF disappeared, and a tab occupied two columns while remaining one character.

In `4f67052`, one simulated slow connection saved a description on D instead of X. We didn't record the packets of that run. We reproduced the same wrong write by splitting a focus report into three packets: Esc, then `[` after 428 ms, then `I` after another 383 ms. The app treated `[` as navigation to the parent before the editor opened. Replaying the recorded packets reproduced the wrong write with and without the helper. On `4bc55ee` both replays saved to X.

A separate recording showed an editor closing when the first byte of a paste arrived 113 ms before the rest of its opener. In `8ad5749` that recording passed both ways. We also checked the split in Describe and the squash form's Description field. Both kept the text. A separate Esc followed by a complete paste on the graph left the editor closed.

The port now handles pastes before the toolkit decodes keys. A pasted `^C` is omitted and the surrounding text survives, including after a 6.5-second pause. The description tests checked `^C` at the start, middle and end. A 1.2 MB paste no longer disappears silently; that check looks for visible text or a warning, without comparing every byte.

**Limit after stopping a paste or terminal reply with Esc:** until its end marker arrives or ten minutes pass, the app filters bursts of late input. If the terminal hasn't confirmed that every key is reported as a sequence, one stray character arriving alone after more than a second of quiet can still act as a key.

### Descriptions imported from Git

Byte-exact preservation applies to valid UTF-8. jj 0.47.1 replaces bytes that aren't valid UTF-8 when it writes a description. An edited description, or a squash that keeps the destination's, stores the replacement characters already shown on screen. Saving an unchanged description in the port writes nothing and keeps the bytes.

We imported two raw Git messages and read the resulting commits with `git cat-file`. Both apps and `jj log` showed the bytes `E9 20 FF` as `� �` and the incomplete pair `E4 B8` as one `�`. Plain `jj squash --use-destination-message` and the port preserved the absence of a final newline in the second case. The original added one, including on an unchanged save.

### What the review says about files

A review in `8ad5749` could call an overwrite “Brought back” when jj detected a copy or rename. In random case 2065, jj copied `a.txt` to two paths. The conflicted `b.txt` already existed; `run.sh` was absent. The review needed to show one changed file and one restored file. The source remained in place. The fix in `62a9031` checks exact paths in the working-copy commits before and after the operation. The four reproductions passed with and without the helper. In each mode another 144 generated cases, 84 checks of failed or unexpected file lookups and 12 checks for duplicate entries passed. The tests caught a planted copy of the old classification.

The full replay on `62a9031` compared 3,373 disk lists in each mode. In each, 1,296 of 1,300 mixed cases and 977 of 1,000 squash-heavy cases matched without a discrepancy. Fourteen seeds showed the rewrites below and 13 showed jj replacing invalid UTF-8. All 114 separate checks of valid UTF-8 destination descriptions preserved the exact bytes in each mode. The comparison detected all 81 planted faults across the campaigns.

Two additional squash reviews differed on the “Into” line: the port retained a leading U+FEFF or trailing U+2028 that the original trimmed. This is a known display difference. The stored description and the byte comparison before writing must keep those characters.

**A warning can name a file whose contents stay the same.** In 14 conflict cases per helper setting, we recorded 27 rewrites across 19 reviews (21 in squash, four in undo and two in abandon). We matched each file's size and SHA-256 before and after, including the text of any conflict markers. All were regular files with mode `0644`. Their modification times changed and Linux reported deletion, creation and closing after write for every path. The review keeps these warnings.

### Launch time

We interleaved 15 launches per configuration in a shuffled order on each generated repository at 150×40, with separate state directories. The one-minute system load was 1.81 at the start and ranged from 1.55 to 3.74. We checked the saved `3290df9` and clean `f1744d6` binaries by SHA-256 before and after. Times are milliseconds from launch, shown as median (25th–75th percentile). We watched for further visible text changes for one second after the selected diff appeared.

| Repository | Build | Helper | Graph | Selected diff | Last visible change |
|---|---|---|---:|---:|---:|
| large | 3290df9 | Off | 61.4 (59.7–63.2) | 76.2 (75.6–79.1) | 76.2 (75.6–79.1) |
| large | 3290df9 | On | 60.5 (59.7–62.7) | 62.8 (62.0–65.4) | 62.8 (62.0–65.4) |
| large | f1744d6 | Off | 61.0 (59.8–61.9) | 75.9 (75.0–77.1) | 87.7 (86.7–89.2) |
| large | f1744d6 | On | 63.5 (60.7–65.3) | 65.6 (62.9–67.5) | 65.6 (62.9–67.5) |
| large | original | Off | 222.2 (218.6–227.6) | 247.8 (237.7–257.5) | 247.8 (237.7–257.5) |
| large | original | On | 229.6 (224.8–238.9) | 239.4 (235.1–248.5) | 239.4 (235.1–248.5) |
| rich | 3290df9 | Off | 53.1 (51.9–57.0) | 66.5 (64.5–70.0) | 66.5 (64.5–70.0) |
| rich | 3290df9 | On | 55.5 (52.6–72.8) | 57.6 (55.2–75.5) | 57.6 (55.2–75.5) |
| rich | f1744d6 | Off | 53.7 (52.8–55.5) | 66.2 (65.2–67.8) | 79.1 (77.6–79.8) |
| rich | f1744d6 | On | 55.2 (53.5–58.7) | 57.5 (55.7–60.4) | 57.5 (55.7–60.4) |
| rich | original | Off | 191.3 (183.4–194.8) | 207.2 (199.4–212.7) | 207.2 (199.4–212.7) |
| rich | original | On | 197.1 (195.8–204.9) | 208.0 (207.4–215.5) | 208.0 (207.4–215.5) |

The saved helper's rich-repository timings varied widely, so we repeated both Blood builds with the helper 15 more times each (load 1.59–2.22). Graph medians were 53.2 (50.4–57.4) for the saved build and 54.1 (52.8–55.5) for the candidate. Diff and last-change medians were 55.0 (52.7–60.0) and 56.1 (54.9–57.6), respectively. Without the helper, the candidate showed the first diff about as quickly as the saved build, but its last visible update came about 12 ms later.

## Earlier builds: rebase and undo

The Blood port shows the revision graph and the selected revision's diff, follows changes to the repository, opens JJ's description editor, rebases a change (`r`) and undoes the latest operation (`u`). It can use the original's optional Rust helper for reads. This page says whether it is safe with real repositories, how it compares with the original, and what wasn't checked.

**Not safe yet over a connection that can stall, such as SSH: pasted text can act as key presses.** If a paste arrives in pieces with a pause between them, the port can take the rest for keys. In `3290df9`, a paste that stopped for 6.5 s over an open review applied the rebase or undo, because a line break in it counted as Enter. In `6611d88`, a later build with more keys, such pastes created a change, switched the working copy and saved half a description. The original passed those specific stalled-paste checks, but it also failed some later tests over an uneven connection. This was found after the tests below, which didn't cover it. [Details](#open-problem-input-that-arrives-in-pieces).

**Apart from that, rebase and undo are safe enough to use on real repositories, with and without the helper. No test lost or repeated a change.** The limits below are `jj`'s own or shared with the original, apart from a held Enter in some terminals, which the port makes much less likely. [Details below](#is-it-safe).

**Next step:** decided on 2026-12-26: port more of the app, in batches. [What to watch](#what-to-watch-while-porting-more).

The safety, behaviour and screen tests and the memory measurements are of commit `3290df9`. Timings, CPU and 2,000 of the 2,300 random comparisons are of `77ce7e7`; between the two only a message's wording, the review's scroll bar and a test program changed. Rows marked ¹ are of the first slice, `e4551b4`, and weren't measured again. Everything ran on 2026-12-26 on an AMD Ryzen 7 PRO 6850U (16 threads, 28 GB) with Linux 7.0, jj 0.47.1, Bun 1.4.2 and Blood 0.0.22.

## Open problem: input that arrives in pieces

The Blood toolkit decodes the terminal's input and gives up on an unfinished sequence after a fixed time. What arrives later is read as keys. Found on 2026-12-26, tested on `6611d88`. In `3290df9` the first two rows happen as well, with the keys it has: over a review, the rest of a stalled paste applied the rebase or undo; elsewhere it opened the undo review or quit. A paste whose first marker was split by 60 ms opened `jj`'s editor (`D`). The third wasn't tested there.

| What stops halfway | The toolkit gives up after | What the rest did in `6611d88` |
|---|---|---|
| A paste | 5 s from its start | created a change (`n`), switched the working copy (`e`), opened `jj`'s editor (`D`), saved a cut-off description (`^S`), applied an open review (line break), quit (`q`, `^C`) |
| The marker that starts a paste | 25 ms | created a change |
| The terminal's answer to the app's question about colours, asked at every start | 250 ms | switched the working copy (`e`) |

The toolkit also drops a whole paste without a word if it contains `^C` or is larger than 1 MiB. The original keeps the text and leaves out the `^C`.

These findings apply to the older builds. See [batch 1](#batch-1-local-changes) for the later input fixes and the remaining limit.

## Is it safe?

A rebase or undo goes through the same steps as in the original: a preview that changes nothing visible, a check that the repository is still the one previewed, then one `jj` command on full IDs. Four things were tested, on generated repositories only.

**The result is right.** `difftest.py` builds random repositories, does the same rebases and undos through the port, the original and plain `jj`, and compares replies, commits, operations, files on disk and every `jj` command started.

| Port | Cases | Repositories that differ |
|---|---|---|
| `77ce7e7` | 1,000 | 0 |
| `77ce7e7` with helper, same cases | 1,000 | 0 |
| `3290df9`, new cases | 300 | 0 |

The first 1,000 cases applied 882 rebases, over all four targets, and 781 undos; 343 times the first Enter was refused because the repository had changed. One message differed: when the source has changed and the destination is divergent, both apps refuse, but give different reasons. All 30 faults planted in the original were caught.

**Nothing is lost or done twice.** `safety.py` drives the real app through previews, repeated and held Enter, changes made meanwhile, quitting, signals, timeouts, errors and edits during a write. `undo_safety.py` does so for undos that change files on disk.

| `3290df9` | Without helper | With helper |
|---|---|---|
| `safety.py`, 128 checks | 125 pass, 3 need the helper | 128 pass (see below) |
| `undo_safety.py`, 22 checks | 22 pass | 22 pass |

All 24 faults planted in the original for `safety.py` were caught, and all 8 planted in the port for `undo_safety.py`. Many checks were only set off by general faults, such as a wrong command or a second write, not by a fault made for them.

**It survives being killed.** The app was killed about 400 times around a write in each version, alone or with its whole session: the state was always the one before or after, and `jj undo` worked.

Killing `jj` itself in the middle of a write is different, and no app can prevent it. It can leave lock files, and files on disk that don't match the repository. `jj op restore` brought everything back each time. In the first full run with the helper, one such check failed: `jj` had died holding Git's `index.lock`, and the next `jj status` said that the file might need deleting by hand. Plain `jj`, killed the same way without any app, left that file in 3 of 260 runs, and all 260 recovered. The check now deletes the file when `jj` names it, and still requires full recovery. It then passed with four seeds, including the one that had failed.

**It behaves the same.** See [Is it the same?](#is-it-the-same)

### Limits
- **A gap of milliseconds, as in the original.** Another command can change the repository after the port's check and before `jj` starts. The write then still happens. Nothing was lost in the tests, but describing the source or destination at that moment leaves a divergent change.
- **A held Enter** can apply a rebase if the terminal reports neither repeats nor releases and the first repeat comes more than 0.8 s after the press.
- **Undoing a snapshot takes edits off the disk**, as `jj` does. The port lists the files first, in the warning colour. Another `u`, or `jj undo`, brings them back.
- **A write that ignores the 30 s timeout** gets SIGTERM and, after a grace period, SIGKILL. A killed `jj` can leave the traces described above.

### Faults of the original that the port doesn't have
- Closing the terminal right after Enter can silently drop the rebase or undo. The repository stays whole.
- An Enter held since choosing the destination also applies the review.
- Ctrl+C during a write ends in a stack trace and exit status 1. The write completes.
- After a timeout, or a `jj` killed once its work was done, it doesn't say that the result is unknown, and doesn't refresh.
- A `jj` that ignores SIGTERM blocks the app.
- A description that imitates `jj`'s announcement of a preview makes the preview show the wrong operation.

## Speed and size

Median, with the range in brackets. "Large" is a repository with 10,002 revisions, 200 of them loaded.

| | TypeScript | TypeScript with helper | Blood | Blood with helper |
|---|---|---|---|---|
| **Start, large** | | | | |
| First graph | 209 ms (203–284) | 220 ms (208–246) | 58 ms (54–71) | 57 ms (55–62) |
| First diff | 226 ms (221–303) | 229 ms (218–257) | 73 ms (68–84) | 60 ms (58–65) |
| **One `j`, large** | | | | |
| Selection moves | 3.5 ms (3.3–3.7) | 4.3 ms (4.3–4.4) | 0.45 ms (0.44–0.64) | 1.7 ms (1.5–2.1) |
| Diff shown | 22 ms (21–23) | 20 ms (20–20) | 17 ms (17–18) | 1.7 ms (1.7–2.2) |
| **Holding `j`, 200 presses, large** | | | | |
| CPU: app, `jj` and helper | 1.33 s | 1.24 s | 0.13 s | 0.06 s |
| `jj` processes started | 5 | 0 | 5 | 0 |
| Preview complete after the last key | 100 ms (98–100) | 82 ms (81–85) | 93 ms (91–94) | 78 ms (77–78) |
| **Diff of 12 MB in 400 files** | | | | |
| First lines shown | 1110 ms (1099–1129) | 497 ms (487–547) | 709 ms (687–754) | 415 ms (407–424) |
| **Idle, large** | | | | |
| CPU, % of one core: app, `jj` and helper | 1.16 | 0.43 | 0.79 | 0.12 |
| `jj` processes started per minute | 30 | 2 | 30 | 2 |
| **Memory (PSS): app + helper** | | | | |
| Small repository | 106 MiB | 106 + 25 MiB | 2.7 MiB | 2.7 + 25 MiB |
| Large | 85 MiB | 86 + 28 MiB | 3.0 MiB | 2.9 + 28 MiB |
| Large, 1000 revisions loaded | 112 MiB | 113 + 28 MiB | 4.4 MiB | 4.6 + 28 MiB |
| 12 MB diff open | 142 MiB | 141 + 28 MiB | 33 MiB | 32 + 28 MiB |
| 12 MB diff after 300 Page Downs | 165 MiB | 166 + 28 MiB | 33 MiB | 32 + 28 MiB |
| **Program** | | | | |
| One file | 106,464,736 bytes¹ | plus 33,830,472 | 1,825,336 bytes | plus 33,830,472 |
| Clean build | 0.24 s¹ | not measured | 4.7 s¹ | not measured |

CPU rows add the medians of their parts. The program sizes aren't like for like: the TypeScript one is the whole app.

- **The helper is worth having in the port.** `jj` alone takes about 0.55 s to print the 12 MB diff, so without the helper no rewrite can get below that. The helper avoids starting `jj` for diffs and for most idle checks.
- **It costs about 28 MiB of memory**, most of what the port uses with it, and it keeps running while the app is open, since it also answers the regular checks for changes.
- **It also costs one millisecond.** With the helper the port's selection moves 1.7 ms after a key instead of 0.45. The diff arrives at the same moment, so the two are probably drawn together. This wasn't looked into, and is too short to see.
- **The CPU figure of 1.29 s for the original with helper**, in the first version of this page, left out the running helper. It uses about 0.005 s, so the figure was right. The helper is counted now.

## Is it the same?

**Screens.** `parity.py` runs two apps with the same keys on copies of one repository and compares every cell's character, colour and attributes: 2,374 screens, from 220x60 down to 10x3. The port with and without its helper is identical on all of them, and so is the original compared with itself. The port differs from the original on nearly every screen, since its footer is shorter. The other differences are listed below; for rebase and undo they come from a sample that was read, not from all screens.

**Behaviour.** `e2e.py` has 130 checks: every key, refresh, changes made while keys are pressed, the editor, signals, sizes, start-up errors, and all of rebase and undo, whose results are compared with `jj`'s own. The port passes all 130, and with the helper all 127 that apply. The original fails seven:
- "All revisions in this revset are loaded." is replaced by "Ready." before it can be seen.
- After a resize the selected revision can be out of view.
- After `q` during loading, the terminal is back at once but the process waits for its running `jj` commands.
- In terminals with the Kitty keyboard protocol, a key sequence split right after its first byte is read as Escape.
- While choosing a destination, a long title vanishes when the window gets narrower.
- After a resize during a review, the dimmed pane behind it loses its mode colour.
- Quitting during a write ends in a stack trace.

### Known differences

**On purpose, for safety:**
- The review of an undo lists the files it deletes, changes back or brings back, before the diff, and names another workspace whose snapshot it takes back. Afterwards the message says that `u` brings the files back.
- The first `u` after an edit says "Files were just edited. Press u again to review undoing that." Both apps refuse there; the original says that the latest operation changed.
- An undo that `jj` can't do, such as of a merged operation or of the workspace's first one, is refused at `u`. The original opens the review and fails on Enter, or undoes the first operation and leaves no working copy.
- Enter counts in a review only after 0.5 s on screen, and 0.8 s after the last Enter unless the terminal reports its release.
- If the repository changed since a preview, the port goes back to the graph, the original to the destination.
- After SIGTERM and SIGHUP the port waits for a running write, then exits with 143 and 129. The original exits with 0, and at once with 129.

**Left out:**
- Every action except `D`, `r` and `u`, with their help and footer entries, `/` while choosing a destination, "^E full error" and the "Resolve conflicts" hint. Without ^E a message cut off by a narrow window can't be read in full: at 40 columns the first refusal of `u` is one.
- Bookmark sync marks: `[ahead*]` where the original shows `[ahead ↑1]`, and no `*` for a bookmark that is on no remote.
- Themes other than the default, and key configuration.

**Otherwise:**
- Below 60 columns the port puts the two graphs of a review one above the other.
- The panes behind a review are dimmed in slightly different colours.
- A conflicted bookmark in a Git-backed repository is also marked `[NAME@git]`.
- The preview's scroll bar can sit slightly differently on some diffs. The original estimates the height of parts it hasn't drawn.
- At a tiny size the port scrolls the graph to keep the selection in view, and it stays scrolled afterwards.
- Below 26 columns or about 8 rows the port drops the header and footer. The original draws them over the panes.
- Joined emoji, such as families, are drawn as separate ones in terminals without support for grapheme clusters.
- One word in a meaningless generated `.ts` file was coloured in the port and plain in the original.
- A line over 64 KB can have a short row in the middle. This comes from the preview's author and wasn't tested.

## Method

- **Timing.** `perf.py` runs each app in a pseudo-terminal of 150x40 and records when output arrives. Except at start-up, it works out the screen only afterwards, so reading it doesn't slow the app. Start-up times include up to 11 ms (median 7) of terminal emulation.
- **Runs.** Five for each figure, 15 for start-up, 3 for idle CPU and 1 for the number of idle `jj` processes. The versions took turns.
- **Load.** The timings started after three quiet minutes. The load average was 0.6 to 2.9, median 1.4, on 16 threads. Safety tests ran at the same time for part of it.
- **Memory** was measured separately, since PSS splits shared pages between processes and those tests ran the same Bun and helper programs. The load average during the memory runs was 0.7 to 3.2, median 1.4. Up to three unrelated Bun servers ran meanwhile; the figures agree with those of the first slice.
- **Repositories.** `fixtures.py` and `genrepo.py` generate them. Random cases can be replayed by their seed.

To repeat the tests and measurements:

```bash
export BLOOD_BIN=path/to/port BLOOD_PROBE=path/to/probe JJ_EVOLVED_HELPER_BIN=path/to/helper
python3 -B bench/blood/difftest.py --cases 1000
python3 -B bench/blood/safety.py blood-helper --slow
python3 -B bench/blood/undo_safety.py blood-helper
python3 -B bench/blood/e2e.py blood-helper --slow
python3 -B bench/blood/parity.py --a ts --b blood
python3 -B bench/blood/perf.py --quiet --runs 5 --out results.json
```

## What wasn't checked

- Real repositories. All were generated, the largest with 10,002 revisions, and only small ones were rebased in the random and safety tests.
- macOS, Windows, other processors and other terminal programs. Everything ran on one Linux x86-64 machine, in a pseudo-terminal and tmux.
- Power loss, a full disk, network file systems, and rebases of thousands of changes.
- Clicking, the mouse wheel and Ctrl+Z in the editor were only tried by hand, on the first slice.
- `@` when the working copy isn't among the loaded revisions, light terminal colours, and memory over hours of use.
- The binary needs glibc 2.42, so it won't start on many current distributions.

## What to watch while porting more

- **The size of the code.** At `77ce7e7` the port has about 7,200 lines of Blood without its tests, against about 7,700 for the whole original, which does far more. Some of that is work OpenTUI does for the original, such as drawing diffs.
- **Two sets of rules.** The desktop app runs the TypeScript backend: `desktop/bridge.ts` and `desktop/external.ts` import it. Until a Blood bridge replaces that, every rule about safe changes exists twice and has to stay in step.
- **What can be felt.** The original moves the selection in under 4 ms, below one frame at 60 Hz. What a user can notice is the start, 0.15 s faster, and large diffs, where the helper does most of the work in either app.
- **Every new write needs the same proof** as these two: random comparison with `jj`, tests on the real app, and planted faults that show the tests can fail.
- **A young language.** Blood is at 0.0.x, and a new version came out during the first slice.