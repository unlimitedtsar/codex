#!/usr/bin/env bash

# Internal WSL companion for upgrade-scf-shared.ps1. Never echo credentials.
set -euo pipefail

mode="${1:-}"
root="${SCF_SHARED_ROOT:-/mnt/d/wsl/codex-scf}"
binary="$root/pkg/bin/codex"
readonly root binary

require_binary() {
  if [ ! -x "$binary" ]; then
    printf 'Shared Codex binary is missing: %s\n' "$binary" >&2
    exit 1
  fi
}

verify_managed_binary() {
  local output="$1" managed
  managed="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read())["managedCodexPath"])' <<<"$output")"
  if [ ! -f "$managed" ] || ! cmp -s -- "$binary" "$managed"; then
    printf 'Distro daemon package does not match shared SCF binary.\n' >&2
    exit 1
  fi
}

validate_local_env() {
  local env_file="$HOME/.config/codex-scf/local.env"
  if [ -e "$env_file" ] || [ -L "$env_file" ]; then
    if [ -L "$env_file" ] || [ ! -f "$env_file" ] || [ ! -r "$env_file" ]; then
      printf 'Distro local environment file is unsafe or unreadable.\n' >&2
      exit 1
    fi
  fi
}

load_local_env() {
  local env_file="$HOME/.config/codex-scf/local.env"
  validate_local_env
  if [ -f "$env_file" ]; then
    # Mirror the launcher without exposing credentials. The launcher itself is
    # gated during the upgrade, so daemon operations must use the binary.
    set +x
    set -a
    if ! . "$env_file" >/dev/null 2>&1; then
      printf 'Could not load the distro local environment file.\n' >&2
      exit 1
    fi
    set +a
  fi
}

case "$mode" in
  wait-install-lock)
    if [ ! -d "$root" ] || [ -L "$root" ] || [ -L "$root/install.lock" ]; then
      printf 'Shared install root or lock is unsafe.\n' >&2
      exit 1
    fi
    exec 9>"$root/install.lock"
    flock -x 9
    printf 'shared package installer idle\n'
    ;;
  preflight)
    if [ ! -d "$root" ] || [ -L "$root" ]; then
      printf 'Shared package root must be a real directory.\n' >&2
      exit 1
    fi
    # The daemon does not expose an active-task count. Require it stopped, as
    # well as all CLI, host and exec-server processes, before any replacement.
    for comm in /proc/[0-9]*/comm; do
      [ -f "$comm" ] || continue
      IFS= read -r name <"$comm" || continue
      case "$name" in
        codex|codex-scf|codex-code-mod*|codex-exec-ser*)
          pid="${comm#/proc/}"
          printf 'Codex process is still running (pid %s, name %s); finish work and stop its daemon before upgrading.\n' "${pid%/comm}" "$name" >&2
          exit 1
          ;;
      esac
    done
    if [ ! -x /usr/local/bin/codex-scf ] || [ ! -L "$HOME/.local/bin/codex-scf" ] ||
       [ "$(realpath -e "$HOME/.local/bin/codex-scf" 2>/dev/null || :)" != /usr/local/bin/codex-scf ]; then
      printf 'Distro launcher is not linked to /usr/local/bin/codex-scf; repair it before upgrading.\n' >&2
      exit 1
    fi
    # The launcher must use the same package root as this transaction. New
    # installations record it in /etc; older installations use the legacy root.
    launcher_root_file=/etc/codex-scf/shared-root
    if [ -e "$launcher_root_file" ] || [ -L "$launcher_root_file" ]; then
      if [ -L "$launcher_root_file" ] || [ ! -f "$launcher_root_file" ] || [ ! -r "$launcher_root_file" ]; then
        printf 'Cannot read launcher shared-root setting.\n' >&2
        exit 1
      fi
      launcher_root_mode="$(stat -c '%a' -- "$launcher_root_file")"
      if [ "$(stat -c '%u' -- "$launcher_root_file")" != 0 ] ||
         (( (8#$launcher_root_mode & 022) != 0 )); then
        printf 'Launcher shared-root setting is not root-owned or is writable by others.\n' >&2
        exit 1
      fi
      launcher_root="$(<"$launcher_root_file")"
    else
      launcher_root=/mnt/d/wsl/codex-scf
    fi
    if [[ "$launcher_root" != /* || "$launcher_root" == *$'\n'* || "$root" != /* ]] ||
       [ ! -d "$launcher_root" ] || [ ! -d "$root" ] ||
       ! launcher_resolved="$(realpath -e -- "$launcher_root" 2>/dev/null)" ||
       ! transaction_resolved="$(realpath -e -- "$root" 2>/dev/null)" ||
       [ -z "$launcher_resolved" ] || [ -z "$transaction_resolved" ] ||
       [ "$launcher_resolved" != "$transaction_resolved" ]; then
      printf 'Distro launcher and upgrade transaction point at different SCF package roots.\n' >&2
      exit 1
    fi
    validate_local_env
    printf 'idle\n'
    ;;
  selected-version)
    require_binary
    python3 - "$root/pkg/codex-package.json" <<'PY'
import json
import pathlib
import sys

print(json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))["version"])
PY
    ;;
  install-daemon)
    require_binary
    load_local_env
    output="$("$binary" app-server daemon update --from-cli --yes)"
    verify_managed_binary "$output"
    printf 'daemon package matches shared SCF\n'
    ;;
  start-verify)
    require_binary
    load_local_env
    "$binary" app-server daemon start >/dev/null
    output="$("$binary" app-server daemon version)"
    python3 -c 'import json,sys; assert json.loads(sys.stdin.read())["status"].lower() == "running"' <<<"$output"
    verify_managed_binary "$output"
    printf 'running daemon matches shared SCF\n'
    ;;
  stop-daemon)
    require_binary
    load_local_env
    "$binary" app-server daemon stop >/dev/null
    printf 'daemon stopped\n'
    ;;
  *)
    printf 'Usage: %s wait-install-lock|preflight|selected-version|install-daemon|start-verify|stop-daemon\n' "$0" >&2
    exit 2
    ;;
esac
