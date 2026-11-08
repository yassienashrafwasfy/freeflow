#!/usr/bin/env bash
# Read-only health report: container states (docker compose ps) and the /healthz endpoint.
# Usage: scripts/health.sh [-h|--help]
# Compose project: $FREEFLOW_STACK_PROJECT (default "freeflow"); URL: $FREEFLOW_URL (default
# http://127.0.0.1:8000). Exit 0 when every service is running+healthy and /healthz answers ok.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
need docker curl
project="${FREEFLOW_STACK_PROJECT:-freeflow}"
url="${FREEFLOW_URL:-http://127.0.0.1:8000}"
rc=0
step "containers ($project)"
env_file=()
[[ -f "$ROOT/.env" ]] || env_file=(--env-file /dev/null)
rows="$(docker compose "${env_file[@]}" -p "$project" -f "$ROOT/docker-compose.yml" ps --all --format '{{.Service}} {{.State}} {{.Health}}')"
if [[ -z "$rows" ]]; then
  info "no containers found"; rc=1
else
  while read -r service state health; do
    printf '    %-8s %-10s %s\n' "$service" "$state" "${health:--}"
    [[ "$state" == running && "$health" == healthy ]] || rc=1
  done <<<"$rows"
fi
step "GET $url/healthz"
if body="$(curl -fsS --max-time 3 "$url/healthz" 2>&1)"; then
  info "$body"
  [[ "$body" == *'"ok"'* ]] || rc=1
else
  info "unreachable"; rc=1
fi
exit "$rc"
