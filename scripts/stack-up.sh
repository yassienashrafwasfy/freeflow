#!/usr/bin/env bash
# Build and start the production-like stack (app + worker + Postgres + MinIO) and wait until all are healthy.
# Usage: scripts/stack-up.sh [-h|--help]
# Compose project: $FREEFLOW_STACK_PROJECT (default "freeflow"). Needs .env (run scripts/setup.sh).
# The app is published on 127.0.0.1:8000 only. Idempotent: re-running rebuilds and keeps data volumes.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
need docker
[[ -f "$ROOT/.env" ]] || die ".env is missing: run scripts/setup.sh first"
project="${FREEFLOW_STACK_PROJECT:-freeflow}"
step "docker compose up --build ($project)"
docker compose -p "$project" -f "$ROOT/docker-compose.yml" up -d --build --wait --wait-timeout 180
docker compose -p "$project" -f "$ROOT/docker-compose.yml" ps
