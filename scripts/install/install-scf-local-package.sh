#!/usr/bin/env bash

# Retained for existing build commands. SCF now has one package shared by both
# WSL distros; a per-user standalone installation would split their versions.
set -euo pipefail
exec bash "$(dirname "$(realpath -e "$0")")/install-scf-shared-package.sh" "$@"
