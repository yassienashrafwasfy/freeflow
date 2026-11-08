#!/usr/bin/env bash
# Stop and remove the production-like stack.
# Usage: scripts/stack-down.sh [--volumes] [-h|--help]
#   --volumes   also delete the data volumes (database and uploaded images) of the project
# Compose project: $FREEFLOW_STACK_PROJECT (default "freeflow"). Idempotent.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
need docker
flags=(--remove-orphans)
for a in "$@"; do
  case "$a" in
    --volumes) flags+=(--volumes) ;;
    *) die "unknown option: $a (see --help)" ;;
  esac
done
project="${FREEFLOW_STACK_PROJECT:-freeflow}"
step "docker compose down ($project)"
# .env may be absent when only cleaning up; compose still needs the variables to parse the file.
env_file=()
[[ -f "$ROOT/.env" ]] || env_file=(--env-file /dev/null)
docker compose "${env_file[@]}" -p "$project" -f "$ROOT/docker-compose.yml" down "${flags[@]}"
