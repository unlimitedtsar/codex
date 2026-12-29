#!/usr/bin/env bash

# Install a pinned SCF package into the single shared WSL package store.
# A physical pkg directory needs a one-time migration after BOTH distros are
# idle. All later selections replace a symlink atomically; old releases stay.
set -euo pipefail

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ] || { [ "$#" -eq 2 ] && [ "$2" != '--migrate-idle' ] && [ "$1" != '--select-release' ]; }; then
  printf 'Usage: %s PACKAGE_DIR [--migrate-idle] | --migrate-current-idle | --select-release VERSION\n' "$0" >&2
  exit 2
fi

shared_root="${SCF_SHARED_ROOT:-/mnt/d/wsl/codex-scf}"
case "$(uname -m)" in
  x86_64) expected_target='x86_64-unknown-linux-gnu' ;;
  aarch64) expected_target='aarch64-unknown-linux-gnu' ;;
  *) printf 'Unsupported WSL architecture: %s\n' "$(uname -m)" >&2; exit 1 ;;
esac
if [ ! -d "$shared_root" ] || [ -L "$shared_root" ]; then
  printf 'Shared SCF root must be an existing directory, not a symlink: %s\n' "$shared_root" >&2
  exit 1
fi
shared_root="$(realpath -e -- "$shared_root")"
pkg="$shared_root/pkg"
releases="$shared_root/releases"
visible="$shared_root/bin/codex-scf"

if [ "$1" = '--migrate-current-idle' ]; then
  if [ "$#" -ne 1 ]; then
    printf 'The migration mode takes no package argument.\n' >&2
    exit 2
  fi
  source_dir="$pkg"
elif [ "$1" = '--select-release' ]; then
  if [ "$#" -ne 2 ] || [[ ! "$2" =~ ^0\.0\.0-scf\.[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]]; then
    printf 'Select a safe, existing SCF package version.\n' >&2
    exit 2
  fi
  source_dir="$(realpath -e -- "$releases/$2")"
  if [ "$source_dir" != "$releases/$2" ]; then
    printf 'Refusing a release link outside the shared store.\n' >&2
    exit 1
  fi
else
  source_dir="$(realpath -e -- "$1")"
  case "$source_dir/" in
    "$shared_root/"*) printf 'Stage packages outside the shared SCF root.\n' >&2; exit 1 ;;
  esac
fi
if [ -L "$releases" ] || { [ -e "$releases" ] && [ ! -d "$releases" ]; }; then
  printf 'Refusing unexpected release store: %s\n' "$releases" >&2
  exit 1
fi
if [ -L "$shared_root/bin" ] || { [ -e "$shared_root/bin" ] && [ ! -d "$shared_root/bin" ]; }; then
  printf 'Refusing unexpected shared bin directory: %s\n' "$shared_root/bin" >&2
  exit 1
fi
if [ -L "$visible" ]; then
  if [ "$(readlink -- "$visible")" != '../pkg/bin/codex' ]; then
    printf 'Refusing unexpected shared command target: %s\n' "$visible" >&2
    exit 1
  fi
elif [ -e "$visible" ]; then
  printf 'Refusing to replace an existing shared command: %s\n' "$visible" >&2
  exit 1
fi

manifest_version() {
  python3 - "$1/codex-package.json" "$expected_target" <<'PY'
import json
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
if path.is_symlink() or not path.is_file():
    raise SystemExit("missing regular SCF package manifest")
data = json.loads(path.read_text(encoding="utf-8"))
version = data.get("version", "")
if not isinstance(version, str) or not re.fullmatch(r"0\.0\.0-scf\.[A-Za-z0-9][A-Za-z0-9._-]{0,127}", version):
    raise SystemExit("refusing package without a safe SCF-pinned version")
if data.get("target") != sys.argv[2]:
    raise SystemExit(f"refusing package for a different target: expected {sys.argv[2]}")
if data.get("entrypoint") != "bin/codex":
    raise SystemExit("refusing package with an unexpected entrypoint")
print(version)
PY
}

validate_package() {
  local dir="$1" relative
  manifest_version "$dir" >/dev/null
  if [ -n "$(find "$(realpath -e -- "$dir")" -type l -print -quit)" ]; then
    printf 'Package must not contain symlinks: %s\n' "$dir" >&2
    return 1
  fi
  for relative in bin/codex bin/codex-code-mode-host bin/codex-exec-server codex-path/rg codex-resources/bwrap; do
    if [ ! -f "$dir/$relative" ] || [ ! -x "$dir/$relative" ]; then
      printf 'Missing executable package member: %s\n' "$relative" >&2
      return 1
    fi
  done
}

# The lock is shared between distros on the same WSL kernel. No writes to
# package or release paths occur before taking it.
if [ -L "$shared_root/install.lock" ]; then
  printf 'Refusing symlinked install lock.\n' >&2
  exit 1
fi
exec 9>"$shared_root/install.lock"
flock -x 9

# A Windows-side multi-distro upgrade owns this gate for its whole transaction.
# Check only after acquiring install.lock so a standalone install that was
# waiting for the lock cannot race the daemon synchronization phase.
upgrade_gate="$shared_root/.upgrade-in-progress"
if [ -e "$upgrade_gate" ] || [ -L "$upgrade_gate" ]; then
  if [ -L "$upgrade_gate" ] || [ ! -f "$upgrade_gate" ]; then
    printf 'Refusing unsafe upgrade gate: %s\n' "$upgrade_gate" >&2
    exit 1
  fi
  IFS= read -r gate_token <"$upgrade_gate" || :
  if [ -z "${SCF_UPGRADE_TOKEN:-}" ] || [ "${SCF_UPGRADE_TOKEN}" != "$gate_token" ]; then
    printf 'A coordinated SCF upgrade is in progress; standalone package selection is disabled.\n' >&2
    exit 1
  fi
fi

if [ "$1" = '--migrate-current-idle' ]; then
  if [ -L "$pkg" ]; then
    selected_target="$(readlink -- "$pkg")"
    if [[ ! "$selected_target" =~ ^releases/0\.0\.0-scf\.[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]]; then
      printf 'Refusing package symlink outside shared releases: %s\n' "$selected_target" >&2
      exit 1
    fi
    validate_package "$pkg"
    if [ "$(manifest_version "$pkg")" != "${selected_target#releases/}" ]; then
      printf 'Selected package version does not match its release directory.\n' >&2
      exit 1
    fi
    printf 'Shared package already uses a release selector: %s\n' "$selected_target"
    exit 0
  fi
  if [ ! -d "$pkg" ]; then
    printf 'Expected a physical shared package directory at: %s\n' "$pkg" >&2
    exit 1
  fi
  validate_package "$pkg"
  current_version="$(manifest_version "$pkg")"
  mkdir -p -- "$releases"
  current_release="$releases/$current_version"
  if [ -e "$current_release" ] || [ -L "$current_release" ]; then
    printf 'Refusing to overwrite an existing release: %s\n' "$current_release" >&2
    exit 1
  fi
  migrated=0
  migration_complete=0
  migration_next="$shared_root/.pkg.next.$$"
  if [ -e "$migration_next" ] || [ -L "$migration_next" ]; then
    printf 'Temporary selector already exists: %s\n' "$migration_next" >&2
    exit 1
  fi
  cleanup_migration() {
    local result="$?"
    trap - EXIT
    if [ "$migration_complete" -eq 0 ]; then
      if [ -L "$pkg" ]; then rm -f -- "$pkg"; fi
      if [ "$migrated" -eq 1 ]; then
        mv -- "$current_release" "$pkg" || printf 'Manual recovery needed: restore %s to %s\n' "$current_release" "$pkg" >&2
      fi
    fi
    if [ -L "$migration_next" ]; then rm -f -- "$migration_next"; fi
    exit "$result"
  }
  trap cleanup_migration EXIT
  mv -- "$pkg" "$current_release"
  migrated=1
  ln -s -- "releases/$current_version" "$migration_next"
  mv -Tf -- "$migration_next" "$pkg"
  "$pkg/bin/codex" --version >/dev/null
  if [ ! -L "$visible" ]; then
    mkdir -p -- "$shared_root/bin"
    ln -s -- '../pkg/bin/codex' "$visible"
  fi
  "$visible" --version >/dev/null
  migration_complete=1
  printf 'Migrated physical SCF package without a second copy: %s\n' "$current_release"
  exit 0
fi

validate_package "$source_dir"
incoming="$(manifest_version "$source_dir")"
old_target=''
old_physical=0
old_version=''
old_location=''
moved_old=0
selected=0
created_visible=0
temporary=''
complete=0

if [ -L "$pkg" ]; then
  old_target="$(readlink -- "$pkg")"
  if [[ ! "$old_target" =~ ^releases/0\.0\.0-scf\.[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]]; then
    printf 'Refusing package symlink outside shared releases: %s\n' "$old_target" >&2
    exit 1
  fi
  if [ ! -d "$pkg" ] || [ "$(realpath -e -- "$pkg")" != "$(realpath -e -- "$releases/${old_target#releases/}")" ]; then
    printf 'Broken shared package link: %s\n' "$pkg" >&2
    exit 1
  fi
  validate_package "$pkg"
  if [ "$(manifest_version "$pkg")" != "${old_target#releases/}" ]; then
    printf 'Selected package version does not match its release directory.\n' >&2
    exit 1
  fi
elif [ -d "$pkg" ]; then
  if [ "${2:-}" != '--migrate-idle' ]; then
    printf 'Physical pkg needs one-time migration. After confirming Codex work is idle in BOTH distros, rerun with --migrate-idle.\n' >&2
    exit 1
  fi
  old_physical=1
  validate_package "$pkg"
elif [ -e "$pkg" ]; then
  printf 'Refusing unexpected package path: %s\n' "$pkg" >&2
  exit 1
fi

if [ -e "$pkg" ] || [ -L "$pkg" ]; then
  old_version="$(manifest_version "$pkg")"
  if [ "$incoming" = "$old_version" ] && ! diff -qr -- "$source_dir" "$pkg" >/dev/null; then
    printf 'Version %s is already installed with different contents; use a new version.\n' "$incoming" >&2
    exit 1
  fi
  if [ "$incoming" = "$old_version" ] && [ "$old_physical" -eq 0 ]; then
    printf 'Shared SCF package already selected: %s\n' "$incoming"
    exit 0
  fi
fi

cleanup() {
  local result="$?" next
  trap - EXIT
  if [ "$complete" -eq 0 ]; then
    if [ "$created_visible" -eq 1 ]; then rm -f -- "$visible"; fi
    if [ "$old_physical" -eq 1 ] && [ "$moved_old" -eq 1 ]; then
      if [ -L "$pkg" ]; then rm -f -- "$pkg"; fi
      mv -- "$old_location" "$pkg" || printf 'Manual recovery needed: restore %s to %s\n' "$old_location" "$pkg" >&2
    elif [ "$selected" -eq 1 ]; then
      if [ -n "$old_target" ]; then
        next="$shared_root/.pkg.rollback.$$"
        ln -s -- "$old_target" "$next"
        mv -Tf -- "$next" "$pkg"
      elif [ -L "$pkg" ]; then
        rm -f -- "$pkg"
      fi
    fi
  fi
  if [ -n "$temporary" ] && [ -d "$temporary" ]; then rm -rf -- "$temporary"; fi
  exit "$result"
}
trap cleanup EXIT

mkdir -p -- "$releases"
new_release="$releases/$incoming"
if [ -e "$new_release" ] || [ -L "$new_release" ]; then
  if [ -L "$new_release" ] || [ ! -d "$new_release" ]; then
    printf 'Refusing unexpected existing release: %s\n' "$new_release" >&2
    exit 1
  fi
  validate_package "$new_release"
  if ! diff -qr -- "$source_dir" "$new_release" >/dev/null; then
    printf 'Version %s exists with different contents; use a new version.\n' "$incoming" >&2
    exit 1
  fi
else
  temporary="$(mktemp -d "$releases/.staging.XXXXXXXX")"
  cp -a -- "$source_dir/." "$temporary/"
  validate_package "$temporary"
  "$temporary/bin/codex" --version >/dev/null
  mv -- "$temporary" "$new_release"
  temporary=''
fi

if [ "$old_physical" -eq 1 ]; then
  # Migrating a directory cannot be atomic via portable mv. This one-time
  # operation is explicitly gated by --migrate-idle; later updates are atomic.
  old_release="$releases/$old_version"
  if [ -e "$old_release" ]; then
    if [ -L "$old_release" ] || ! diff -qr -- "$pkg" "$old_release" >/dev/null; then
      printf 'Previous physical package conflicts with existing release: %s\n' "$old_release" >&2
      exit 1
    fi
    old_location="$(mktemp -d "$shared_root/.pkg.migrated.XXXXXXXX")"
    rmdir -- "$old_location"
  else
    old_location="$old_release"
  fi
  mv -- "$pkg" "$old_location"
  moved_old=1
fi

next="$shared_root/.pkg.next.$$"
if [ -e "$next" ] || [ -L "$next" ]; then
  printf 'Temporary package selector already exists: %s\n' "$next" >&2
  exit 1
fi
ln -s -- "releases/$incoming" "$next"
mv -Tf -- "$next" "$pkg"
selected=1
if [ ! -L "$visible" ]; then
  mkdir -p -- "$shared_root/bin"
  ln -s -- '../pkg/bin/codex' "$visible"
  created_visible=1
fi
"$visible" --version >/dev/null
complete=1

printf 'Selected shared SCF package: %s\n' "$new_release"
if [ -n "$old_location" ]; then
  printf 'Previous physical package retained: %s\n' "$old_location"
fi
printf 'Package selection only: daemon copies in the selected distro(s) are not updated here.\n'
printf 'Use upgrade-scf-shared.ps1 for a coordinated update, or after all work is idle run in each distro:\n'
printf '  %s/pkg/bin/codex app-server daemon update --from-cli --yes\n' "$shared_root"
