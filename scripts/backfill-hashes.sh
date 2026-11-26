#!/usr/bin/env bash
# Fill images.content_hash (SHA-256) for images uploaded before the column existed.
# Usage: scripts/backfill-hashes.sh [--batch N] [--local] [-h|--help]
#   --batch N   rows per batch (default 200)
#   --local     run on this machine with the FREEFLOW_* environment (uv run) instead of
#               inside the running app container of the stack
# Why: imports skip an image only when its hash matches one stored in the project. Rows from
# before the migration have a NULL hash and are never treated as duplicates until this runs.
# Safe to re-run or interrupt: only rows whose hash is still NULL are processed, in id order.
# Missing or unreadable files are skipped and listed at the end; they never abort the run.
# Needs the stack running (scripts/stack-up.sh); compose project: $FREEFLOW_STACK_PROJECT
# (default "freeflow").
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
local_run=0
args=()
while (($#)); do
  case "$1" in
    --local) local_run=1 ;;
    --batch)
      [[ $# -ge 2 && "$2" =~ ^[0-9]+$ && "$2" -gt 0 ]] || die "--batch needs a positive number"
      args+=(--batch "$2"); shift ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
  shift
done

if ((local_run)); then
  need uv
  step "backfilling content hashes (local)"
  (cd "$ROOT/backend" && uv run python -m freeflow.backfill ${args[@]+"${args[@]}"})
else
  need docker
  project="${FREEFLOW_STACK_PROJECT:-freeflow}"
  step "backfilling content hashes (container app, project $project)"
  docker compose -p "$project" -f "$ROOT/docker-compose.yml" exec -T app \
    python -m freeflow.backfill ${args[@]+"${args[@]}"}
fi
