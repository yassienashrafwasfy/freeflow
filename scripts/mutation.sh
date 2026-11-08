#!/usr/bin/env bash
# Mutation testing under resource caps: backend (mutmut, one process) and frontend (Stryker).
# Usage: scripts/mutation.sh [--backend|--frontend] [-h|--help]
# Slow: backend ~8 min, frontend ~5 min cold (incremental afterwards). Caps: memory 3G (cgroup),
# 400% CPU, nice 10. No `ulimit -v`: it breaks Node/Stryker (see frontend/MUTATION.md), and the
# 300 s timeout of scripts/profile.sh is shorter than a cold run, so neither is used here.
# mutmut shares the dev database with plain pytest: do not run other backend tests meanwhile.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
run_backend=1 run_frontend=1
while (($#)); do
  case "$1" in
    --backend) run_frontend=0 ;;
    --frontend) run_backend=0 ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
  shift
done
if ((run_backend)); then
  need uv
  "$ROOT/scripts/dev-up.sh"
  step "backend: mutmut run --max-children 1"
  (cd "$ROOT/backend" && capped uv run mutmut run --max-children 1)
  (cd "$ROOT/backend" && uv run mutmut results)
fi
if ((run_frontend)); then
  need npm
  step "frontend: stryker"
  (cd "$ROOT/frontend" && capped npm run test:mutation)
fi
