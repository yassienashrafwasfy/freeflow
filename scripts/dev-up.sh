#!/usr/bin/env bash
# Start the dev/test Postgres (docker-compose.dev.yml, project "freeflow-dev") and wait until it is ready.
# It listens on 127.0.0.1:5433, which is what the backend test-suite expects.
# Usage: scripts/dev-up.sh [-h|--help]
# Safe to run repeatedly: an already running container is left alone.
# With FREEFLOW_TEST_PG_HOST=host:port (the test-suite override) nothing is started.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
if [[ -n "${FREEFLOW_TEST_PG_HOST:-}" ]]; then
  info "FREEFLOW_TEST_PG_HOST=$FREEFLOW_TEST_PG_HOST is set: using that Postgres, not starting the dev one"
  exit 0
fi
need docker
step "starting dev database ($DEV_PROJECT)"
"${DEV_COMPOSE[@]}" up -d
wait_dev_db || die "Postgres did not become ready within 60 s (docker compose -p $DEV_PROJECT logs db)"
info "Postgres is ready on 127.0.0.1:5433"
