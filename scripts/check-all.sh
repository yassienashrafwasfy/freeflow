#!/usr/bin/env bash
# Run every quality gate and print a summary; exits non-zero if any gate failed.
# Usage: scripts/check-all.sh [--fast] [--backend] [--frontend] [-h|--help]
#   --backend    only backend gates (black --check, ruff, mypy, Rust accelerator, pytest -n 4)
#   --frontend   only frontend gates (npm run check: lint, prettier, tsc, api types, vitest, audit)
#   --fast       static checks only: skips pytest, vitest and npm audit
# The Rust accelerator (native/) is one more gate: cargo fmt, clippy, tests, no unsafe
# (scripts/native-check.sh). With cargo present the module is built into the backend venv and
# pytest runs with FREEFLOW_NATIVE=1 (so a missing build fails instead of silently testing only
# Python); without cargo the gate is skipped and pytest runs the pure-Python fallback.
# Always included: OpenAPI contract check and generated-docs freshness (scripts/gen-docs.sh --check).
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
run_backend=1 run_frontend=1 fast=0
while (($#)); do
  case "$1" in
    --backend) run_frontend=0 ;;
    --frontend) run_backend=0 ;;
    --fast) fast=1 ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
  shift
done

results=()
failed=0
gate() { # gate <name> <command...>
  local name="$1"; shift
  step "$name"
  if "$@"; then results+=("PASS  $name"); else results+=("FAIL  $name"); failed=1; fi
}
# shellcheck disable=SC2329  # invoked indirectly through gate()
backend() { (cd "$ROOT/backend" && "$@"); }
# shellcheck disable=SC2329
frontend() { (cd "$ROOT/frontend" && "$@"); }

if ((run_backend)); then
  need uv
  gate "backend: black --check" backend uv run black --check . ../tools
  gate "backend: ruff" backend uv run ruff check . ../tools --config pyproject.toml
  gate "backend: mypy" backend uv run mypy src tests ../tools
  gate "native: cargo fmt, clippy, test, no unsafe" "$ROOT/scripts/native-check.sh"
  if ((!fast)); then
    "$ROOT/scripts/dev-up.sh"
    pytest_env=(env)
    if have_cargo; then
      # a setup step, not a gate of its own: a failed build fails the pytest gate below
      step "native: build into backend venv"
      if "$ROOT/scripts/build-native.sh"; then
        [[ -n "${FREEFLOW_NATIVE:-}" ]] || pytest_env=(env FREEFLOW_NATIVE=1)
      else
        pytest_env=(false)
      fi
    fi
    gate "backend: pytest -n 4" backend "${pytest_env[@]}" uv run pytest -n 4 -q
  fi
fi
if ((run_frontend)); then
  need npm
  if ((fast)); then
    gate "frontend: lint" frontend npm run --silent lint
    gate "frontend: prettier" frontend npm run --silent format:check
    gate "frontend: tsc" frontend npm run --silent typecheck
    gate "frontend: api types" frontend npm run --silent check:api
  else
    gate "frontend: npm run check" frontend npm run --silent check
  fi
fi
need uv
gate "openapi contract" backend uv run python scripts/check_openapi.py
gate "docs freshness" "$ROOT/scripts/gen-docs.sh" --check

step "summary"
printf '    %s\n' "${results[@]}"
exit "$failed"
