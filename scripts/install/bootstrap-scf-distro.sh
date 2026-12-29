#!/usr/bin/env bash
# Called by bootstrap-scf-shared.ps1, first as root and then as the distro user.
set -euo pipefail

if [ "$#" -lt 3 ]; then
  printf 'Usage: %s preflight|system|user SHARED_ROOT REPO_INSTALL_DIR [MODEL PROVIDER]\n' "$0" >&2
  exit 2
fi
action="$1"
shared_root="$2"
repo_install="$3"
launcher_source="$repo_install/codex-scf-launcher.sh"
runtime_source="$repo_install/configure-scf-runtime.py"
if [[ "$shared_root" != /* || "$repo_install" != /* || "$shared_root" == *$'\n'* || "$repo_install" == *$'\n'* ]]; then
  printf 'Shared root and repository paths must be absolute WSL paths.\n' >&2
  exit 2
fi
if [ ! -d "$shared_root" ] || [ -L "$shared_root" ] || [ ! -r "$launcher_source" ] || [ ! -r "$runtime_source" ]; then
  printf 'Missing or unsafe shared root or bootstrap sources.\n' >&2
  exit 1
fi

case "$action" in
  preflight)
    [ "$#" -eq 3 ] || exit 2
    command -v python3 >/dev/null || { printf 'python3 is required.\n' >&2; exit 1; }
    python3 - <<'PY' || { printf 'Python 3.11+ or python3-tomli is required.\n' >&2; exit 1; }
try:
    import tomllib
except ModuleNotFoundError:
    import tomli
PY
    if [ "$(id -u)" -eq 0 ]; then
      printf 'Select a non-root default WSL user for this distro.\n' >&2
      exit 1
    fi
    if [ -L /usr/local/bin/codex-scf ] || { [ -e /usr/local/bin/codex-scf ] && [ ! -f /usr/local/bin/codex-scf ]; }; then
      printf 'Refusing unexpected /usr/local/bin/codex-scf.\n' >&2
      exit 1
    fi
    if [ -L /etc/codex-scf ] || { [ -e /etc/codex-scf ] && [ ! -d /etc/codex-scf ]; }; then
      printf 'Refusing unexpected /etc/codex-scf.\n' >&2
      exit 1
    fi
    if [ -L /etc/codex-scf/shared-root ]; then
      printf 'Refusing symlinked shared-root configuration.\n' >&2
      exit 1
    fi
    if [ -f /etc/codex-scf/shared-root ]; then
      root_mode="$(stat -c '%a' -- /etc/codex-scf/shared-root)"
      if [ "$(stat -c '%u' -- /etc/codex-scf/shared-root)" != 0 ] || (( (8#$root_mode & 022) != 0 )); then
        printf 'Existing shared-root setting is not safely root-owned.\n' >&2
        exit 1
      fi
    fi
    if [ -f /etc/codex-scf/shared-root ] && [ "$(< /etc/codex-scf/shared-root)" != "$shared_root" ]; then
      printf 'This distro already points at a different SCF root; migrate it separately.\n' >&2
      exit 1
    fi
    if [ -e "$HOME/.local/bin/codex-scf" ] || [ -L "$HOME/.local/bin/codex-scf" ]; then
      if [ ! -L "$HOME/.local/bin/codex-scf" ] || [ "$(readlink -- "$HOME/.local/bin/codex-scf")" != '/usr/local/bin/codex-scf' ]; then
        printf 'Refusing to replace an existing user codex-scf command.\n' >&2
        exit 1
      fi
    fi
    printf 'Preflight OK: %s\n' "$(id -un)"
    ;;
  system)
    [ "$#" -eq 3 ] || exit 2
    [ "$(id -u)" -eq 0 ] || { printf 'System setup requires root.\n' >&2; exit 1; }
    if [ -L /etc/codex-scf ] || [ -L /etc/codex-scf/shared-root ] || [ -L /usr/local/bin/codex-scf ]; then
      printf 'Refusing symlinked system target.\n' >&2
      exit 1
    fi
    if [ -f /etc/codex-scf/shared-root ] && [ "$(< /etc/codex-scf/shared-root)" != "$shared_root" ]; then
      printf 'Existing shared-root differs; refusing to switch it.\n' >&2
      exit 1
    fi
    install -d -m 0755 /etc/codex-scf
    if [ ! -f /etc/codex-scf/shared-root ]; then
      root_temp="$(mktemp /etc/codex-scf/.shared-root.XXXXXXXX)"
      trap 'rm -f -- "$root_temp"' EXIT
      printf '%s\n' "$shared_root" > "$root_temp"
      chmod 0644 "$root_temp"
      mv -T -- "$root_temp" /etc/codex-scf/shared-root
      trap - EXIT
    fi
    if [ -e /usr/local/bin/codex-scf ] && ! cmp -s -- "$launcher_source" /usr/local/bin/codex-scf; then
      backup="/etc/codex-scf/launcher.$(date -u +%Y%m%dT%H%M%SZ).$$.bak"
      cp -a -- /usr/local/bin/codex-scf "$backup"
      printf 'Previous launcher saved: %s\n' "$backup"
    fi
    install -m 0755 -- "$launcher_source" /usr/local/bin/codex-scf
    printf 'System launcher configured for %s\n' "$shared_root"
    ;;
  daemon)
    [ "$#" -eq 3 ] || exit 2
    [ "$(id -u)" -ne 0 ] || exit 1
    binary="$shared_root/pkg/bin/codex"
    launcher=/usr/local/bin/codex-scf
    [ -x "$binary" ] || { printf 'Shared binary is missing.\n' >&2; exit 1; }
    daemon_json="$("$launcher" app-server daemon version 2>/dev/null || :)"
    daemon_state="$(python3 -c 'import json,sys; data=json.loads(sys.stdin.read()); print(str(data.get("status", "")).lower())' <<<"$daemon_json" 2>/dev/null || :)"
    if [ "$daemon_state" = running ]; then
      managed="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("managedCodexPath", ""))' <<<"$daemon_json" 2>/dev/null || :)"
      backend="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("backend", ""))' <<<"$daemon_json" 2>/dev/null || :)"
      if [ "$backend" = pid ] && [ -f "$managed" ] && cmp -s -- "$binary" "$managed"; then
        printf 'Existing running daemon already matches the shared package; left untouched.\n'
        exit 0
      fi
      printf 'Running daemon differs from the shared package; finish work and use the upgrade pipeline.\n' >&2
      exit 1
    fi
    for comm in /proc/[0-9]*/comm; do
      [ -f "$comm" ] || continue
      IFS= read -r name < "$comm" || continue
      case "$name" in
        codex|codex-scf|codex-code-mod*|codex-exec-ser*)
          printf 'Codex work is active; refusing daemon provisioning.\n' >&2
          exit 1
          ;;
      esac
    done
    bootstrap_json="$("$launcher" app-server daemon bootstrap)"
    managed="$(python3 -c 'import json,sys; data=json.loads(sys.stdin.read()); assert data.get("status") == "bootstrapped" and data.get("backend") == "pid"; print(data.get("managedCodexPath", ""))' <<<"$bootstrap_json" 2>/dev/null || :)"
    if [ ! -f "$managed" ] || ! cmp -s -- "$binary" "$managed"; then
      update_json="$("$launcher" app-server daemon update --from-cli --yes)"
      managed="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("managedCodexPath", ""))' <<<"$update_json" 2>/dev/null || :)"
    fi
    if [ ! -f "$managed" ] || ! cmp -s -- "$binary" "$managed"; then
      printf 'Installed daemon package does not match shared SCF.\n' >&2
      exit 1
    fi
    "$launcher" app-server daemon start >/dev/null
    daemon_json="$("$launcher" app-server daemon version)"
    daemon_state="$(python3 -c 'import json,sys; data=json.loads(sys.stdin.read()); print(str(data.get("status", "")).lower())' <<<"$daemon_json")"
    backend="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("backend", ""))' <<<"$daemon_json")"
    managed="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("managedCodexPath", ""))' <<<"$daemon_json")"
    if [ "$daemon_state" != running ] || [ "$backend" != pid ] || [ ! -f "$managed" ] || ! cmp -s -- "$binary" "$managed"; then
      printf 'Daemon did not start from the shared package.\n' >&2
      exit 1
    fi
    printf 'Persistent daemon running with shared SCF package.\n'
    ;;
  verify)
    [ "$#" -eq 3 ] || exit 2
    [ -f /etc/codex-scf/shared-root ] && [ ! -L /etc/codex-scf/shared-root ] || exit 1
    recorded="$(< /etc/codex-scf/shared-root)"
    if [ "$(realpath -e -- "$recorded")" != "$(realpath -e -- "$shared_root")" ]; then
      printf 'Enrolled distro points to a different shared package root.\n' >&2
      exit 1
    fi
    [ -L "$HOME/.local/bin/codex-scf" ] &&
      [ "$(readlink -- "$HOME/.local/bin/codex-scf")" = /usr/local/bin/codex-scf ] || {
      printf 'Enrolled distro launcher link is missing.\n' >&2
      exit 1
    }
    [ -x /usr/local/bin/codex-scf ] && [ -x "$shared_root/pkg/bin/codex" ] || exit 1
    if ! cmp -s -- "$launcher_source" /usr/local/bin/codex-scf; then
      printf 'Enrolled distro launcher differs from this fork; run bootstrap for that distro.\n' >&2
      exit 1
    fi
    daemon_json="$(/usr/local/bin/codex-scf app-server daemon version)"
    daemon_state="$(python3 -c 'import json,sys; data=json.loads(sys.stdin.read()); print(str(data.get("status", "")).lower())' <<<"$daemon_json")"
    backend="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("backend", ""))' <<<"$daemon_json")"
    managed="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("managedCodexPath", ""))' <<<"$daemon_json")"
    if [ "$daemon_state" != running ] || [ "$backend" != pid ] || [ ! -f "$managed" ] ||
       ! cmp -s -- "$shared_root/pkg/bin/codex" "$managed"; then
      printf 'Enrolled distro daemon does not match the selected shared package.\n' >&2
      exit 1
    fi
    printf 'Enrolled distro verified against shared package.\n'
    ;;
  user)
    [ "$#" -eq 5 ] || exit 2
    [ "$(id -u)" -ne 0 ] || { printf 'User setup must not run as root.\n' >&2; exit 1; }
    model="$4"
    provider="$5"
    if [ ! -x "$shared_root/pkg/bin/codex" ] || [ ! -x /usr/local/bin/codex-scf ]; then
      printf 'Shared package or system launcher is not ready.\n' >&2
      exit 1
    fi
    if [ "$(< /etc/codex-scf/shared-root)" != "$shared_root" ]; then
      printf 'System launcher points at another shared root.\n' >&2
      exit 1
    fi
    mkdir -p -- "$HOME/.local/bin"
    if [ ! -e "$HOME/.local/bin/codex-scf" ] && [ ! -L "$HOME/.local/bin/codex-scf" ]; then
      ln -s -- /usr/local/bin/codex-scf "$HOME/.local/bin/codex-scf"
    fi
    python3 "$runtime_source" --shared-root "$shared_root" --model "$model" --model-provider "$provider"
    /usr/local/bin/codex-scf --version
    printf 'User setup complete. Credentials remain per-distro in ~/.config/codex-scf/local.env.\n'
    ;;
  *)
    printf 'Unknown action: %s\n' "$action" >&2
    exit 2
    ;;
esac
