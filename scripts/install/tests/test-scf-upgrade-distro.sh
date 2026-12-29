#!/usr/bin/env bash
# Isolated helper checks; never touches a live WSL daemon or package.
set -euo pipefail

helper="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/scf-upgrade-distro.sh"
test_root="$(mktemp -d)"
case "$test_root" in
  /tmp/*|/var/tmp/*) ;;
  *) printf 'Unexpected temporary directory: %s\n' "$test_root" >&2; exit 1 ;;
esac
trap 'rm -r -- "$test_root"' EXIT
mkdir -p "$test_root/shared/pkg/bin" "$test_root/home/.config/codex-scf"
printf 'SCF_TEST_MARKER=loaded\n' >"$test_root/home/.config/codex-scf/local.env"
cat >"$test_root/shared/pkg/bin/codex" <<'SH'
#!/usr/bin/env bash
[ "${SCF_TEST_MARKER:-}" = loaded ] || exit 42
[ "$*" = 'app-server daemon stop' ] || exit 43
SH
chmod 700 "$test_root/shared/pkg/bin/codex"
HOME="$test_root/home" SCF_SHARED_ROOT="$test_root/shared" bash "$helper" stop-daemon >/dev/null
printf 'SCF distro helper loads local env for daemon operations\n'
