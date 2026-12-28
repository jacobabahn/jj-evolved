#!/usr/bin/env bash
# Sizes, build times and lines of code. Usage: static.sh BLOOD_CHECKOUT [BUILDS]
# Builds a scratch copy, so neither checkout is touched. Blood's caches go to an empty directory for each clean build.
set -euo pipefail
src=$(realpath "$1"); builds=${2:-5}; here=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d -t blood-static-XXXX); trap 'rm -rf "$work"' EXIT
code() { cat "$@" | grep -vE '^\s*(//.*|/\*.*|\*.*)?$' | wc -l; }

echo "load $(cut -d' ' -f1-3 /proc/loadavg)"
# Everything compiled goes to an empty cache; only the downloaded packages are there already.
build() { (cd "$work/blood" && XDG_CACHE_HOME="$work/cache" BLOOD_CACHE_DIR="$work/cache" BLOOD_OBJ_CACHE="$work/cache/objs" BLOOD_PKG_CACHE="$work/cache/pkgs" blood build -o "$work/app" >"$work/log" 2>&1) || { cat "$work/log"; exit 1; }; }
for i in $(seq "$builds"); do
  rm -rf "$work/blood" "$work/cache"; mkdir "$work/cache"
  cp -a "$src/blood" "$work/blood"; rm -rf "$work/blood/.blood/store-main"; cp -r ~/.cache/blood/pkgs "$work/cache/"
  s=$EPOCHREALTIME; build; echo "blood clean build $(echo "$EPOCHREALTIME - $s" | bc) s"
done
s=$EPOCHREALTIME; build; echo "blood build again $(echo "$EPOCHREALTIME - $s" | bc) s"
ls -l "$work/app"; ldd "$work/app"
# bun build --compile makes the one-file equivalent of the original.
for i in $(seq "$builds"); do
  s=$EPOCHREALTIME; (cd "$here" && bun build --compile --outfile "$work/ts-app" src/index.ts >/dev/null); echo "bun one-file build $(echo "$EPOCHREALTIME - $s" | bc) s"
done
ls -l "$work/ts-app"
echo "TypeScript lines, whole app: $(find "$here/src" -name '*.ts' -print0 | xargs -0 cat | grep -vcE '^\s*(//.*|/\*.*|\*.*)?$')"
echo "Blood lines, with tests:"; find "$src/blood" -name '*.blood' -not -path '*/.blood/*' -print | sort | while read -r f; do echo "  $(code "$f") ${f#"$src"/blood/}"; done