#!/usr/bin/env bash
# Run the test suites (backend pytest -n 4 with coverage gate, frontend vitest with coverage).
# Usage: scripts/test.sh [--backend|--frontend] [-h|--help] [-- extra pytest/vitest args]
#   --backend    only the backend suite (starts the dev database if needed)
#   --frontend   only the frontend suite
# Extra arguments after "--" are passed to the selected runner (use with one of the flags).
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
run_backend=1 run_frontend=1
extra=()
while (($#)); do
  case "$1" in
    --backend) run_frontend=0 ;;
    --frontend) run_backend=0 ;;
    --) shift; extra=("$@"); break ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
  shift
done
if ((run_backend)); then
  need uv
  "$ROOT/scripts/dev-up.sh"
  step "backend: pytest -n 4"
  (cd "$ROOT/backend" && uv run pytest -n 4 -q ${extra[@]+"${extra[@]}"})
fi
if ((run_frontend)); then
  need npm
  step "frontend: vitest"
  (cd "$ROOT/frontend" && npm test --silent -- ${extra[@]+"${extra[@]}"})
fi
