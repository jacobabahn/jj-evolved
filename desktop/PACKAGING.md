# JJ Evolved desktop packages

The [Desktop workflow](../.github/workflows/desktop.yml) builds on Linux x64, Apple Silicon and Windows x64. Run it from **Actions → Desktop → Run workflow**, or download and unzip the artifacts from a passing run.

| Artifact | Contents | Install |
| --- | --- | --- |
| `jj-evolved-linux-x64` | AppImage, `.deb` and `-portable.tar.gz` | [Choose one Linux format](#linux-installation). |
| `jj-evolved-macos-arm64` | DMG and zipped `.app` | Open the DMG and drag **JJ Evolved** to **Applications**, or unzip the app. |
| `jj-evolved-windows-x64` | `-setup.exe` and `-portable.zip` | Run the per-user installer, or extract the entire portable folder and launch `jj-evolved-desktop.exe`. |

All packages include Bun's runtime and jj. For remote operations, install Git and configure authentication. To use graphical editors or Hunk, see [External tools](README.md#external-tools).

These are test builds. Linux packages are unsigned. The macOS app has an ad-hoc signature, without Developer ID signing or notarization. The Windows installer and executables have no publisher signature and may trigger SmartScreen.

**macOS 15 (Sequoia) and later:** Gatekeeper may block the first launch. If you trust the workflow run, copy the app to **Applications**, try opening it, then go to **System Settings → Privacy & Security → Security**. Find **JJ Evolved**, choose **Open Anyway**, authenticate and confirm **Open**. This option is available for about an hour after the attempt; the old Control-click shortcut no longer overrides Gatekeeper. See [Apple's instructions](https://support.apple.com/guide/mac-help/open-a-mac-app-from-an-unknown-developer-mh40616/mac).

## Linux installation

CI builds for x86-64 on Ubuntu 24.04. Use a glibc-based desktop with Wayland or X11, Vulkan and a working driver. The folder picker uses your desktop's XDG FileChooser portal. You can also enter a path or pass `--repo /path/to/workspace`.

Choose **one** of these options in the unzipped artifact directory:

- **Debian/Ubuntu:** `sudo apt install ./jj-evolved-desktop_*_amd64.deb`, then choose **JJ Evolved** in the app menu or run `jj-evolved-desktop`. Only the desktop launcher goes on `PATH`. To uninstall, run `sudo apt remove jj-evolved-desktop`.
- **AppImage:** run `chmod +x ./*.AppImage` after unzipping, then `./jj-evolved-*-linux-x64.AppImage`. If FUSE mounts are unavailable, append `--appimage-extract-and-run`.
- **Portable:** `tar -xzf jj-evolved-*-linux-x64-portable.tar.gz`, then `./jj-evolved-desktop/jj-evolved-desktop`. Keep the extracted directory together.

The AppImage and portable archive use system graphics and window libraries. On Ubuntu, install `libvulkan1 libwayland-client0 libxkbcommon-x11-0 libx11-xcb1 libxcursor1 libxi6 libxrandr2` if missing. `mesa-vulkan-drivers` provides a software Vulkan driver as well as drivers for many GPUs.

## Linux desktop tests

In parallel with packaging, **Desktop tests (Linux)** runs on Ubuntu 24.04 with the Rust toolchain from [rust-toolchain.toml](../rust-toolchain.toml) and Bun 1.4.2. The shared [setup-jj action](../.github/actions/setup-jj/action.yml) verifies the SHA-256 of the official jj 0.47.1 x86_64 Linux archive and checks the installed version against [the helper's pin](../native/Cargo.toml).

The job checks the package pins, runs `bun test desktop`, checks Rust formatting, runs the locked Rust tests and Clippy with warnings as errors, then builds the debug binary. `bun desktop/e2e.ts` drives that binary headlessly with Mesa's lavapipe software Vulkan driver and checks the rendered UI and the resulting changes in a temporary jj repository and a local bare Git remote.

If an end-to-end check fails, download **`desktop-e2e-failure`** from the workflow run. It contains the input scripts, UI trees, screenshots and before/after jj snapshots written to `artifacts/desktop/` up to the failure.

## Build locally

Build on the target OS with Git, curl, rustup, Bun 1.4.2 and Python 3.13. Use an activated Python virtual environment. Platform prerequisites:

- **macOS arm64:** Xcode command line tools, `codesign`, `ditto` and `hdiutil`.
- **Windows x64:** MSVC Desktop development with C++, Windows 10/11 SDK (`rc.exe`) and Inno Setup 6.3+ (`ISCC.exe`). Use the default install locations or put the tools on `PATH`.
- **Linux x64:** Ubuntu 24.04 with the runtime dependencies above plus `build-essential pkg-config libwayland-dev libxkbcommon-dev desktop-file-utils dpkg-dev squashfs-tools xz-utils xvfb xauth xdotool`. The build runs a window test using Xvfb, so a physical display is optional.

From the repository root:

```sh
rustup toolchain install
bun install --frozen-lockfile
python -m pip install --require-hashes --only-binary=:all: -r desktop/packaging/requirements.txt
python desktop/packaging/package.py
```

Packages land in `desktop/dist/`. Set the numeric `X.Y.Z` app version in [Cargo.toml](Cargo.toml). CI appends `-ci.<run number>.<attempt>` to package filenames and the installer display version. Debian uses `~ci.` so the final version sorts after its test packages. The macOS build number distinguishes runs and attempts; Windows file versions use the run number as the fourth component. Each build replaces `desktop/target/package/`. The macOS ZIP preserves the app's executable permissions through artifact upload.

## What the build checks

Three executables ship side by side in the Linux payload (`usr/lib/jj-evolved-desktop/` or the portable directory), `Contents/MacOS/` or the Windows app directory (with `.exe` suffixes):

- `jj-evolved-desktop` — the locked Rust release build. Rune's scripting and screenshot CLI is available in debug builds. The package build checks that the release dependency graph omits `rune/tooling`; the windowless test API works without it.
- `jj-evolved-repository` — `desktop/bridge.ts` bundled to JavaScript and compiled with its Bun runtime.
- `jj` — the [official jj 0.47.1 release](https://github.com/jj-vcs/jj/releases/tag/v0.47.1). The build checks the archive's pinned SHA-256 **before** extraction and includes its license.

Run `python desktop/packaging/package.py --check-pins` on any platform with Python 3.11+ and Bun. For a jj upgrade, update the exact `jj-cli` and `jj-lib` pins, the helper's `JJ_VERSION`, the Linux setup action digest, and `JJ_VERSION` and all three release asset digests in [package.py](packaging/package.py) together.

Before creating the installers, the smoke test restricts `PATH` to that directory, checks `jj --version`, creates a temporary repo with the bundled `jj`, and sends the compiled service a JSON-lines `open` request. The response must match the request ID and contain a nonempty `result.revisions` array. It then runs the locked release-mode Rust tests beside copies of those same executables. Rune's windowless runtime exercises input, layout, and edits against real repositories, including splitting a revision with two edited descriptions and undoing it. The Git sync test requires system Git and runs in Linux CI. These checks don't exercise a native window, GPU, folder picker, or installation.

Linux additionally validates the desktop entry, computes shared library dependencies with `dpkg-shlibdeps`, and verifies the [type-2 AppImage runtime](https://github.com/AppImage/type2-runtime/releases/tag/20251108) and its license by SHA-256. [The launch test](packaging/linux_smoke.py) extracts the Debian and portable packages and runs the AppImage in extract-and-run mode. On an isolated X11 display it opens a temporary workspace through each launcher with Bun and system jj off `PATH`, checks the remembered path, and presses `q` to quit.

The package CI jobs also test cancellation and service shutdown with a waiting editor and a stalled local Git server. They require both child processes to disconnect before server teardown. Linux and macOS also test editing a workspace whose name ends in a space.

Windows builds statically link the Rust binary's MSVC runtime. Before packaging, `dumpbin /dependents` checks all three executables for imports requiring a separate Visual C++ Redistributable. The build finds `dumpbin.exe` on `PATH` or through Visual Studio's `vswhere.exe`.

Edit [icon.svg](packaging/icon.svg) to change the artwork. The build renders multi-resolution ICNS and ICO files. On Windows it links the icon resource only into the final Rust executable and uses the same artwork for the service and installer.

## Third-party notices

On macOS, choose **Show Package Contents** and open `Contents/Resources/`. On Linux and Windows, open the directory containing the three executables. The AppImage also includes `AppImage-LICENSE.txt` at its root. The build writes these files before signing or archiving:

- `THIRD-PARTY-NOTICES.txt` indexes the target's locked Rust dependencies and license texts, Rune notices, Inter and IBM Plex Mono font licenses, Bun's linked-library notices and the WebKit/JavaScriptCore licenses and rebuild instructions.
- `Rust-COPYRIGHT-library.html` comes from the pinned Rust toolchain. `jj-LICENSE.txt` comes directly from the verified jj archive.
- `jj-evolved-repository.mjs` is the exact JavaScript input to `bun build --compile`. Use it with a rebuilt Bun as described in the notices to replace the bundled runtime.

[notices.py](packaging/notices.py) reads `cargo metadata --locked --filter-platform` and the corresponding crate sources. It sorts the index and shares identical license texts. Missing workspace licenses and runtime notices are fetched from fixed upstream revisions with SHA-256 verification. Review missing-license exceptions on dependency upgrades. For Bun upgrades, update the workflow version, `BUN_REVISION` from `bun --revision`, the full Bun commit, its `WEBKIT_VERSION` in `scripts/build/deps/webkit.ts`, and the notice digests. For Python upgrades, refresh the platform wheel hashes in [requirements.txt](packaging/requirements.txt).
