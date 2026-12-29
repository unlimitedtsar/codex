#!/usr/bin/env bash

set -euo pipefail

installer="$(dirname "$(realpath -e "$0")")/install-scf-shared-package.sh"
legacy="$(dirname "$installer")/install-scf-local-package.sh"
fixture="$(mktemp -d "${SCF_TEST_TMPDIR:-/tmp}/scf-installer-test.XXXXXXXX")"
trap 'rm -rf -- "$fixture"' EXIT
shared="$fixture/shared"
mkdir -p "$shared"

make_package() {
  local dir="$1" version="$2" executable="${3:-/bin/true}" target="${4:-$host_target}" member
  mkdir -p "$dir/bin" "$dir/codex-path" "$dir/codex-resources"
  for member in bin/codex bin/codex-code-mode-host bin/codex-exec-server codex-path/rg codex-resources/bwrap; do
    cp -- /bin/true "$dir/$member"
  done
  cp -- "$executable" "$dir/bin/codex"
  printf '{"version":"%s","target":"%s","entrypoint":"bin/codex"}\n' "$version" "$target" >"$dir/codex-package.json"
}

case "$(uname -m)" in
  x86_64) host_target=x86_64-unknown-linux-gnu; other_target=aarch64-unknown-linux-gnu ;;
  aarch64) host_target=aarch64-unknown-linux-gnu; other_target=x86_64-unknown-linux-gnu ;;
  *) printf 'Unsupported test architecture\n' >&2; exit 1 ;;
esac
make_package "$fixture/first" '0.0.0-scf.test1'
SCF_SHARED_ROOT="$shared" bash "$legacy" "$fixture/first" >/dev/null
test "$(readlink "$shared/bin/codex-scf")" = '../pkg/bin/codex'
test "$(readlink "$shared/pkg")" = 'releases/0.0.0-scf.test1'
cmp "$fixture/first/bin/codex" "$shared/pkg/bin/codex"

make_package "$fixture/other-arch" '0.0.0-scf.otherarch' /bin/true "$other_target"
if SCF_SHARED_ROOT="$shared" bash "$installer" "$fixture/other-arch" >/dev/null 2>&1; then
  printf 'Accepted a package for the wrong WSL architecture\n' >&2
  exit 1
fi

# A coordinated multi-distro upgrade blocks standalone package changes. Only
# the orchestrator holding the matching transaction token may use the installer.
printf 'test-transaction-token\n' >"$shared/.upgrade-in-progress"
if SCF_SHARED_ROOT="$shared" bash "$installer" "$fixture/first" >/dev/null 2>&1; then
  printf 'Standalone package install bypassed an active upgrade gate\n' >&2
  exit 1
fi
SCF_SHARED_ROOT="$shared" SCF_UPGRADE_TOKEN=test-transaction-token bash "$installer" "$fixture/first" >/dev/null
rm -f -- "$shared/.upgrade-in-progress"

# Reinstalling the exact package is safe and does not create extra releases.
SCF_SHARED_ROOT="$shared" bash "$installer" "$fixture/first" >/dev/null
test "$(find "$shared/releases" -mindepth 1 -maxdepth 1 | wc -l)" -eq 1

# Same version, different binary must not silently replace an existing release.
make_package "$fixture/conflicting" '0.0.0-scf.test1' /bin/false
if SCF_SHARED_ROOT="$shared" bash "$installer" "$fixture/conflicting" >/dev/null 2>&1; then
  printf 'Unexpectedly replaced an immutable package version\n' >&2
  exit 1
fi
cmp "$fixture/first/bin/codex" "$shared/pkg/bin/codex"
test "$(readlink "$shared/pkg")" = 'releases/0.0.0-scf.test1'

# The staged command works but fails when invoked through the public symlink.
# This checks rollback after the package was swapped into place.
make_package "$fixture/bad" '0.0.0-scf.test2'
printf '#!/bin/sh\ncase "$0" in */bin/codex-scf) exit 1 ;; *) exit 0 ;; esac\n' >"$fixture/bad/bin/codex"
chmod +x "$fixture/bad/bin/codex"
if SCF_SHARED_ROOT="$shared" bash "$installer" "$fixture/bad" >/dev/null 2>&1; then
  printf 'Unexpectedly accepted an unusable shared command\n' >&2
  exit 1
fi
cmp "$fixture/first/bin/codex" "$shared/pkg/bin/codex"
test "$(readlink "$shared/pkg")" = 'releases/0.0.0-scf.test1'

make_package "$fixture/second" '0.0.0-scf.test3'
SCF_SHARED_ROOT="$shared" bash "$installer" "$fixture/second" >/dev/null
cmp "$fixture/second/bin/codex" "$shared/pkg/bin/codex"
test "$(readlink "$shared/pkg")" = 'releases/0.0.0-scf.test3'
test -d "$shared/releases/0.0.0-scf.test1"
SCF_SHARED_ROOT="$shared" bash "$installer" --select-release '0.0.0-scf.test1' >/dev/null
test "$(readlink "$shared/pkg")" = 'releases/0.0.0-scf.test1'
SCF_SHARED_ROOT="$shared" bash "$installer" --select-release '0.0.0-scf.test3' >/dev/null
test "$(readlink "$shared/pkg")" = 'releases/0.0.0-scf.test3'

# A physical package is migrated only when both distros have been confirmed idle.
migrating="$fixture/migrating"
mkdir -p "$migrating"
cp -a -- "$fixture/first" "$migrating/pkg"
if SCF_SHARED_ROOT="$migrating" bash "$installer" "$fixture/second" >/dev/null 2>&1; then
  printf 'Unexpectedly migrated a physical package without --migrate-idle\n' >&2
  exit 1
fi
test -d "$migrating/pkg"
test ! -L "$migrating/pkg"
SCF_SHARED_ROOT="$migrating" bash "$installer" "$fixture/second" --migrate-idle >/dev/null
test "$(readlink "$migrating/pkg")" = 'releases/0.0.0-scf.test3'
test -d "$migrating/releases/0.0.0-scf.test1"

# The one-time migration of the currently installed package moves its directory
# into releases without creating a second package copy.
current_only="$fixture/current-only"
mkdir -p "$current_only"
cp -a -- "$fixture/first" "$current_only/pkg"
SCF_SHARED_ROOT="$current_only" bash "$installer" --migrate-current-idle >/dev/null
test "$(readlink "$current_only/pkg")" = 'releases/0.0.0-scf.test1'
test -d "$current_only/releases/0.0.0-scf.test1"
test "$(find "$current_only" -maxdepth 1 -name '.pkg.migrated.*' | wc -l)" -eq 0
SCF_SHARED_ROOT="$current_only" bash "$installer" --migrate-current-idle >/dev/null

printf 'Shared SCF installer tests passed\n'
