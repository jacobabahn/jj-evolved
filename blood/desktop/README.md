# JJ Evolved desktop, in Blood

A native window for the [Blood port](../README.md): the graph on the left, the files and the diff of the selected change on the right. It draws with Blood's official `ui` package and calls the port's own packages (`model`, `repository`, `revisions`, `preview`) in the same process. There is no service in between.

## Build and run

Install Blood 0.0.30, Git and jj 0.47.1, and put them on `PATH`. In the `blood` folder:

```sh
blood build jjdesktop.main -o jj-evolved-desktop
./jj-evolved-desktop /path/to/workspace /path/to/another
```

Without a path the window asks for one.

### macOS

Blood 0.0.30 needs macOS 15 or newer on Apple Silicon and the Xcode Command Line Tools 16.3 or newer (`xcode-select --install`). Nothing else has to be installed. The app hasn't been built or run on a Mac yet.

### Linux

On Ubuntu, install Clang 19 or newer, the libraries `ui` draws with, and a Vulkan driver:

```sh
sudo apt install clang libwayland-dev libxkbcommon-dev libxcb1-dev libxcb-randr0-dev libharfbuzz-dev libfontconfig-dev libfreetype-dev libdbus-1-dev libvulkan1 mesa-vulkan-drivers
```

Unpack [wgpu-native](https://github.com/gfx-rs/wgpu-native/releases) v29 for Linux x64 too. If its `include` and `lib` folders go into `/usr/local`, nothing else is needed. Otherwise save this as `wgpu-clang`, make it executable, and set `wgpu` to the unpacked folder:

```sh
#!/bin/sh
wgpu=/path/to/wgpu
exec clang -DUI_LINUX_HAS_WGPU=1 -I"$wgpu/include" -L"$wgpu/lib" -Wl,-rpath,"$wgpu/lib" "$@"
```

Then build with `BLOOD_CC=/path/to/wgpu-clang`. Without the libraries' headers the build still succeeds, but the app can't open a window.

Here the headers and libraries came from unpacked packages and a similar wrapper, so the `apt` line and `/usr/local` haven't been tried on a clean system.

## Check

```sh
blood check jjdesktop
blood test jjdesktop
```

The tests drive the state and the drawing without a window.

## Shortcuts

They are those of the [other desktop client](../../desktop/README.md#controls). Press `?` for the list and Space or Mod+P to search actions. **Mod** is Command on macOS and Control on Linux.

New, Edit and saving a description run at once. Everything else that rewrites history shows a review first, applied with Mod+Enter. A review is good for one use. A warning, or a result that isn't known, stays under the toolbar until it is dismissed.

## Files, history and dragging

In the list of files, Space or the box beside a name marks a file, and `c` takes every mark away. While that list has the keys, `s`, Shift+S, Shift+A and `r` split, squash, absorb and restore the marked files, or the highlighted one. `m` lists these actions, and can also restore from another revision. In the graph `s` and Shift+A are about the whole change.

A split asks which files go into the first change, then for its description, then whether the second change keeps its description or gets another.

`v` lists the earlier versions of a change and `o` the operations, each with what it did below the list. An operation can be restored from there.

Drag a change onto another to rebase only that change, or a local bookmark's label to move the bookmark. Letting go shows the review. Escape, or letting go anywhere else, changes nothing.

## Preferences

The theme, the divider, the window size, wrapping and the folders opened last are kept in `desktop-blood.json`, in the folder where the other client has its `desktop.json`. Set `JJ_EVOLVED_DESKTOP_CONFIG` to another folder, or to nothing to keep none.

## Not here yet

External editors, Hunk, resolving conflicts, filtering files, jumping between hunks, scrolling the graph while dragging, the split diff layout, custom key bindings and a theme that follows the system. Recent revsets are remembered only while the window is open.

The app uses the left mouse button for clicks and drags. The divider has no resize cursor. On Linux, there’s no folder dialog, screen reader support, input method under Wayland or horizontal scrolling.

## Layout

| File | What it has |
| --- | --- |
| `types.blood` | The state, what can happen to it, and what it asks for |
| `app.blood` | Tabs, keys and layout |
| `tab.blood` | One workspace: loading, selecting, scrolling |
| `flow.blood` | Changing the repository: choosing, reviewing, applying, describing |
| `files.blood` | Marked files and what is done with them, and lists with previews |
| `drag.blood` | Dragging changes and bookmarks |
| `lists.blood` | Menus, search, revsets, bookmarks, themes, actions |
| `draw.blood`, `rows.blood`, `theme.blood` | Drawing, and only the rows on screen |
| `work.blood`, `run.blood` | The background tasks and the run loop |

It is a package of its own in the workspace, so that the terminal binary doesn't link `ui`.
