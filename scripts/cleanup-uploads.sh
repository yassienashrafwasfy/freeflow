#!/usr/bin/env bash
# Delete abandoned upload sessions and the stray objects they left in object storage.
# Usage: scripts/cleanup-uploads.sh [--older-than SECONDS] [--local] [-h|--help]
#   --older-than S   age threshold in seconds (default FREEFLOW_UPLOAD_TTL, 86400);
#                    0 also removes uploads that are still in flight
#   --local          run on this machine with the FREEFLOW_* environment (uv run) instead of
#                    inside the running app container of the stack
# Why: a presigned upload that is never completed leaves a row in image_uploads and possibly an
# object in the bucket. The in-process worker already does this every 10 minutes; the script is
# for on-demand runs. Finished uploads (ready/duplicate) lose only their bookkeeping row; the
# image and its object stay.
# Safe to re-run or interrupt; rows are claimed with SKIP LOCKED.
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
    --older-than)
      [[ $# -ge 2 && "$2" =~ ^[0-9]+$ ]] || die "--older-than needs a number of seconds"
      args+=(--older-than "$2"); shift ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
  shift
done

if ((local_run)); then
  need uv
  step "cleaning abandoned uploads (local)"
  (cd "$ROOT/backend" && uv run python -m freeflow.maintenance ${args[@]+"${args[@]}"})
else
  need docker
  project="${FREEFLOW_STACK_PROJECT:-freeflow}"
  step "cleaning abandoned uploads (container app, project $project)"
  docker compose -p "$project" -f "$ROOT/docker-compose.yml" exec -T app \
    python -m freeflow.maintenance ${args[@]+"${args[@]}"}
fi
