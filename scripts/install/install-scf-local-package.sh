#!/usr/bin/env bash

set -euo pipefail

if [ "$#" -ne 1 ]; then
  printf 'Usage: %s PACKAGE_DIR\n' "$0" >&2
  exit 2
fi

package_dir="$(realpath -e "$1")"
manifest="$package_dir/codex-package.json"
codex_home="${CODEX_HOME:-$HOME/.codex}"
standalone_root="$codex_home/packages/standalone"
releases_root="$standalone_root/releases"
visible_bin="$HOME/.local/bin/codex-scf"

python3 - "$manifest" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
data = json.loads(path.read_text(encoding="utf-8"))
if not str(data.get("version", "")).startswith("0.0.0-scf."):
    raise SystemExit("refusing package without an SCF-pinned version")
if data.get("target") != "x86_64-unknown-linux-gnu":
    raise SystemExit("refusing package for a different target")
if data.get("entrypoint") != "bin/codex":
    raise SystemExit("refusing package with an unexpected entrypoint")
PY

for relative in \
  bin/codex \
  bin/codex-code-mode-host \
  bin/codex-exec-server \
  codex-path/rg \
  codex-resources/bwrap
do
  if [ ! -x "$package_dir/$relative" ]; then
    printf 'Missing executable package member: %s\n' "$relative" >&2
    exit 1
  fi
done

version="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$manifest")"
release="$releases_root/$version-x86_64-unknown-linux-gnu"
stage="$releases_root/.staging.$version.$$"
current_tmp="$standalone_root/.current.$$"
visible_tmp="$HOME/.local/bin/.codex-scf.$$"
backup=""

cleanup() {
  rm -rf -- "$stage"
  rm -f -- "$current_tmp" "$visible_tmp"
}
trap cleanup EXIT

mkdir -p "$releases_root" "$HOME/.local/bin" "$codex_home/backups"
chmod 0700 "$codex_home/backups"

if [ ! -e "$release" ]; then
  mkdir "$stage"
  cp -a "$package_dir/." "$stage/"
  mv "$stage" "$release"
elif ! cmp -s "$manifest" "$release/codex-package.json"; then
  printf 'Existing release has different metadata: %s\n' "$release" >&2
  exit 1
fi

ln -s "$release" "$current_tmp"
mv -Tf "$current_tmp" "$standalone_root/current"

if [ -f "$visible_bin" ] && [ ! -L "$visible_bin" ]; then
  digest="$(sha256sum "$visible_bin" | awk '{print $1}')"
  backup="$codex_home/backups/codex-scf-bare.$digest"
  if [ ! -e "$backup" ]; then
    mv "$visible_bin" "$backup"
  else
    rm -f -- "$visible_bin"
  fi
fi

ln -s "$standalone_root/current/bin/codex" "$visible_tmp"
mv -Tf "$visible_tmp" "$visible_bin"

"$visible_bin" --version >/dev/null
printf 'Installed pinned SCF package: %s\n' "$release"
printf 'Visible command: %s -> %s\n' "$visible_bin" "$(readlink "$visible_bin")"
if [ -n "$backup" ]; then
  printf 'Previous bare binary retained temporarily at: %s\n' "$backup"
fi
