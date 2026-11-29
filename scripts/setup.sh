#!/usr/bin/env bash
# First-time setup: install dependencies, git hooks and a .env with random secrets.
# Usage: scripts/setup.sh [-h|--help]
# Steps: uv sync (backend), Rust accelerator build (only when cargo is installed), npm ci (frontend), pre-commit install, create .env from .env.example
# when it does not exist (random JWT secret and database/MinIO passwords; values are never printed).
# An existing .env is left untouched, so the script can be re-run safely.
# Last step: when docker is available it starts the dev database and runs `alembic upgrade head`
# on it (python -m freeflow.migrate); without docker that step is skipped, never an error.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
need uv npm openssl

step "backend dependencies (uv sync)"
(cd "$ROOT/backend" && uv sync --quiet)

step "Rust accelerator (optional)"
"$ROOT/scripts/build-native.sh" || info "warning: the Rust build failed; the backend runs on pure Python"

step "frontend dependencies (npm ci)"
(cd "$ROOT/frontend" && npm ci --silent --no-audit --no-fund)

step "pre-commit hooks"
if [[ -d "$ROOT/.git" ]]; then
  (cd "$ROOT" && uv run --project backend pre-commit install >/dev/null)
  info "hooks installed"
else
  info "not a git checkout, skipped"
fi

step ".env"
if [[ -e "$ROOT/.env" ]]; then
  info ".env already exists, left unchanged"
else
  umask 077
  db_pw="$(openssl rand -hex 16)"
  minio_pw="$(openssl rand -hex 16)"
  jwt="$(openssl rand -hex 32)"
  sed -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$db_pw|" \
      -e "s|^MINIO_ROOT_PASSWORD=.*|MINIO_ROOT_PASSWORD=$minio_pw|" \
      -e "s|^FREEFLOW_JWT_SECRET=.*|FREEFLOW_JWT_SECRET=$jwt|" \
      "$ROOT/.env.example" >"$ROOT/.env"
  info "created .env (mode 600) with generated secrets"
fi
step "database schema (alembic upgrade head on the dev database)"
if command -v docker >/dev/null 2>&1; then
  if "$ROOT/scripts/dev-up.sh" >/dev/null && (cd "$ROOT/backend" && uv run python -m freeflow.migrate); then
    info "schema is at head"
  else
    info "warning: could not migrate the dev database; run scripts/dev-up.sh and 'uv run python -m freeflow.migrate' in backend/"
  fi
else
  info "docker not found, skipped (run scripts/dev-up.sh, then 'uv run python -m freeflow.migrate' in backend/)"
fi
step "done: next run scripts/dev-up.sh and scripts/check-all.sh"
