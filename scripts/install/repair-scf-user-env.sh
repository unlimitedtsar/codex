#!/usr/bin/env bash

set -euo pipefail

readonly begin_marker="# >>> codex-scf managed environment >>>"
readonly end_marker="# <<< codex-scf managed environment <<<"
readonly env_file="$HOME/.config/codex-scf/local.env"

rewrite_startup_file() {
  local profile="$1"
  local mode="$2"
  local tmp

  touch "$profile"
  if [ ! -e "$profile.codex-scf.bak" ]; then
    cp -p "$profile" "$profile.codex-scf.bak"
  fi
  tmp="$(mktemp "${profile}.codex-scf.XXXXXX")"
  trap 'rm -f "${tmp:-}"' RETURN

  awk \
    -v begin="$begin_marker" \
    -v end="$end_marker" \
    -v user_home="$HOME" '
      $0 == begin { managed = 1; next }
      managed && $0 == end { managed = 0; next }
      managed { next }

      # Remove legacy one-off setup lines superseded by the managed block.
      $0 == "export PATH=\"$HOME/.local/bin:$PATH\"" { next }
      $0 == ". \"$HOME/.cargo/env\"" { next }
      $0 == ". " user_home "/.config/codex-scf/local.env" { next }
      $0 == ". \"$HOME/.config/codex-scf/local.env\"" { next }
      $0 == "# Re-source local env to restore correct values after any overrides above" { next }
      index($0, "export PATH=\"" user_home "/.local/bin:") == 1 { next }

      { print }
    ' "$profile" >"$tmp"

  {
    printf '\n%s\n' "$begin_marker"
    printf '%s\n' 'case ":$PATH:" in'
    printf '%s\n' '  *":$HOME/.local/bin:"*) ;;'
    printf '%s\n' '  *) export PATH="$HOME/.local/bin:$PATH" ;;'
    printf '%s\n' 'esac'
    printf '%s\n' '[ -r "$HOME/.cargo/env" ] && . "$HOME/.cargo/env"'
    printf '%s\n' 'if [ -z "${CODEX_SCF_ENV_LOADED:-}" ] && [ -r "$HOME/.config/codex-scf/local.env" ]; then'
    printf '%s\n' '  . "$HOME/.config/codex-scf/local.env"'
    printf '%s\n' '  export CODEX_SCF_ENV_LOADED=1'
    printf '%s\n' 'fi'
    printf '%s\n' "$end_marker"
  } >>"$tmp"

  chmod "$mode" "$tmp"
  mv "$tmp" "$profile"
  trap - RETURN
}

rewrite_startup_file "$HOME/.bashrc" 0644
rewrite_startup_file "$HOME/.profile" 0644

if [ -e "$env_file" ]; then
  chmod 0600 "$env_file"
fi

printf 'Repaired %s and %s\n' "$HOME/.bashrc" "$HOME/.profile"
if [ -e "$env_file" ]; then
  stat -c 'Secured %n (%a %U:%G)' "$env_file"
else
  printf 'Warning: %s does not exist; no secret file permissions changed.\n' "$env_file" >&2
fi
