#!/usr/bin/env bash
# Stop and remove the dev/test Postgres container (project "freeflow-dev").
# Usage: scripts/dev-down.sh [-h|--help]
# Nothing is persisted by the dev compose file, so the data goes with the container.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
need docker
step "stopping dev database ($DEV_PROJECT)"
"${DEV_COMPOSE[@]}" down --remove-orphans
