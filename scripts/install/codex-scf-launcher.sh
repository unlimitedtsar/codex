#!/usr/bin/env bash
# Install this launcher on each distro's default PATH (for example /usr/local/bin).
# The package stays on the shared drive; credentials stay in this distro's home.
set +x
set -euo pipefail

scf_root_file="/etc/codex-scf/shared-root"
if [[ -e "$scf_root_file" || -L "$scf_root_file" ]]; then
    if [[ ! -f "$scf_root_file" || -L "$scf_root_file" || ! -r "$scf_root_file" ]]; then
      printf 'codex-scf: invalid shared-root configuration: %s\n' "$scf_root_file" >&2
      exit 1
    fi
    scf_root_mode="$(stat -c '%a' -- "$scf_root_file")"
    if [[ "$(stat -c '%u' -- "$scf_root_file")" != 0 ]] || (( (8#$scf_root_mode & 022) != 0 )); then
      printf 'codex-scf: shared-root configuration must be root-owned and not writable by other users\n' >&2
      exit 1
    fi
    scf_root="$(< "$scf_root_file")"
    if [[ "$scf_root" != /* || "$scf_root" == *$'\n'* ]]; then
      printf 'codex-scf: shared root must be an absolute WSL path\n' >&2
      exit 1
    fi
else
  scf_root="${CODEX_SCF_SHARED_ROOT:-/mnt/d/wsl/codex-scf}"
fi
scf_binary="$scf_root/pkg/bin/codex"
scf_env="$HOME/.config/codex-scf/local.env"

if [[ -e "$scf_root/.upgrade-in-progress" || -L "$scf_root/.upgrade-in-progress" ]]; then
  printf 'codex-scf: shared package upgrade is in progress; retry after it completes\n' >&2
  exit 1
fi

if [[ ! -x "$scf_binary" ]]; then
  printf 'codex-scf: shared Codex binary is missing or not executable: %s\n' "$scf_binary" >&2
  exit 1
fi

if [[ -e "$scf_env" || -L "$scf_env" ]]; then
  if [[ ! -f "$scf_env" || ! -r "$scf_env" ]]; then
    printf 'codex-scf: cannot read the local environment file: %s\n' "$scf_env" >&2
    exit 1
  fi
  # local.env is maintained by the user; expose its variables to Codex only in
  # this process. Do not depend on bash startup files or echo credential values.
  set -a
  # shellcheck disable=SC1090
  . "$scf_env"
  set +x
  set +a
fi

exec "$scf_binary" "$@"
