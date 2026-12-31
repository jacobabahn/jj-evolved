# JJ Evolved in Blood

A port of the [terminal client](../README.md) to [Blood](https://blood-lang.org). It builds to one native binary and lives beside the TypeScript version, which stays the default until the port covers everything.

## Build and run

Install Blood 0.0.28 and jj 0.47.1, then from this directory:

```sh
mkdir -p ../out
blood build -o ../out/jj-evolved-blood
../out/jj-evolved-blood /path/to/workspace
```

Set `JJ_EVOLVED_HELPER` to the path of the optional Rust helper, or to `off` to use only the jj command line.

## Settings

Themes, key presets and `keybindings.json` work as in the [usage guide](../docs/usage.md), with `--theme`, `--keys` and the same environment variables. Settings are only read: a theme chosen with `t` and the revsets entered with `L` last until you quit.

## Test

```sh
blood test
```

## Layout

| Directory | Contents |
| --- | --- |
| `model/` | Revisions, actions and other shared types |
| `repository/` | Runs jj, prepares actions, applies them once and checks the result in jj's operation log |
| `revisions/` | Graph, files, search and revset completion |
| `preview/` | Diffs and syntax colours |
| `history/` | Description editor, squash and rebase form, and reviews |
| `ui/` | Key bindings, themes, text fields, pickers and layout |
| `app/` | Terminal input, state, drawing and the main loop |
| `probe/` | A line protocol for comparing the repository code with the TypeScript version |

Every action that changes the repository runs once and is never repeated. Its revisions are guarded, so jj refuses if one was rewritten after the review.
