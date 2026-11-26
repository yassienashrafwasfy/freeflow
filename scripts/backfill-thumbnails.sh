#!/usr/bin/env bash
# Generate thumbnails for images that do not have one yet (e.g. after upgrading to 0003).
# Usage: scripts/backfill-thumbnails.sh [--batch N] [--retry-failed] [--local] [-h|--help]
#   --batch N        images per batch (default FREEFLOW_THUMBNAIL_BATCH, 16)
#   --retry-failed   also retry images whose earlier attempt failed
#   --local          run on this machine with the FREEFLOW_* environment (uv run) instead of
#                    inside the running app container of the stack
# Why: the migration marks every existing image thumbnail_status='pending'. The in-process worker
# already drains that queue after the upgrade; this script does it on demand and prints progress.
# Safe to re-run or interrupt: only 'pending' rows are processed (claimed with SKIP LOCKED, so it
# can run next to the worker). Missing or unreadable originals become status 'failed', are listed
# at the end and never abort the run.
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
    --retry-failed) args+=(--retry-failed) ;;
    --batch)
      [[ $# -ge 2 && "$2" =~ ^[0-9]+$ && "$2" -gt 0 ]] || die "--batch needs a positive number"
      args+=(--batch "$2"); shift ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
  shift
done

if ((local_run)); then
  need uv
  step "backfilling thumbnails (local)"
  (cd "$ROOT/backend" && uv run python -m freeflow.thumbnails ${args[@]+"${args[@]}"})
else
  need docker
  project="${FREEFLOW_STACK_PROJECT:-freeflow}"
  step "backfilling thumbnails (container app, project $project)"
  docker compose -p "$project" -f "$ROOT/docker-compose.yml" exec -T app \
    python -m freeflow.thumbnails ${args[@]+"${args[@]}"}
fi
