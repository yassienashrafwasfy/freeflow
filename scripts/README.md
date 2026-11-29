# Scripts

All scripts are `bash` with `set -euo pipefail`, run from any directory, accept `-h|--help`, are
idempotent and never print secrets. They are shellcheck-clean:
`docker run --rm -v "$PWD:/mnt" koalaman/shellcheck:stable scripts/*.sh`.

| Script | What it does |
|---|---|
| `setup.sh` | First-time setup: `uv sync`, `npm ci`, `pre-commit install`, build the Rust accelerator when cargo is installed (`build-native.sh`), create `.env` from `.env.example` with random JWT secret and passwords (existing `.env` is kept). With docker available it also starts the dev database and runs `alembic upgrade head` (`python -m freeflow.migrate`). |
| `dev-up.sh` / `dev-down.sh` | Start/stop the dev Postgres (`docker-compose.dev.yml`, compose project `freeflow-dev`, `127.0.0.1:5433`); `dev-up.sh` waits until it accepts connections. |
| `test.sh` | Backend `pytest -n 4` (starts the dev DB) and frontend vitest. Flags: `--backend`, `--frontend`, `-- <runner args>`. |
| `check-all.sh` | Every gate: black, ruff, mypy, the Rust gate (`native-check.sh`), pytest, `npm run check`, OpenAPI contract, docs freshness. With cargo it builds the module first and runs pytest with `FREEFLOW_NATIVE=1`; without cargo the Rust gate is skipped and pytest runs the pure-Python fallback. Flags: `--fast` (static checks only), `--backend`, `--frontend`. Prints a PASS/FAIL summary. |
| `build-native.sh` | Build the optional Rust accelerator (`native/`, PyO3 + maturin, toolchain pinned in `native/rust-toolchain.toml`) into `backend/.venv` (`maturin develop --release`), or a wheel with `--wheel DIR`. Exits 0 with a notice when cargo is missing. `uv sync` removes the module again, so run it afterwards. |
| `native-check.sh` | Rust gate: `cargo fmt --check`, `clippy -D warnings` (with and without the PyO3 layer), `cargo test`, no `unsafe`. Skips with a notice when cargo is missing. |
| `mutation.sh` | mutmut (single process) and Stryker under memory/CPU caps, without `ulimit -v` (breaks Node). Flags: `--backend`, `--frontend`. Slow. |
| `gen-docs.sh` | Regenerate `docs/` (`tools/docgen`); `--check` fails when the docs are stale or traceability is broken. |
| `gen-openapi.sh` | Rewrite `backend/openapi.json` from the live app. |
| `backfill-hashes.sh` | Fill `images.content_hash` (SHA-256) for images uploaded before the column existed, inside the running app container (`--local` to run from this checkout). Batched (`--batch N`), only touches rows still NULL so it is safe to re-run or resume, skips and lists missing/unreadable files, prints progress. |
| `backfill-thumbnails.sh` | Generate WebP thumbnails for images that have none (all images after the 0003 upgrade), inside the running app container (`--local` for this checkout). Batched (`--batch N`), only touches `pending` rows (claimed with `SKIP LOCKED`, so it can run next to the in-process worker), `--retry-failed` requeues failures, skips and lists unreadable originals, prints progress. Safe to re-run or interrupt. |
| `cleanup-uploads.sh` | Delete abandoned presigned-upload sessions and their stray objects (`--older-than SECONDS`, default `FREEFLOW_UPLOAD_TTL`; `0` takes in-flight ones too). The worker already does this every 10 minutes; `--local` for this checkout. |
| `export-requirements.sh` | Rewrite `backend/requirements*.txt` from `uv.lock`. |
| `stack-up.sh` / `stack-down.sh` | Build and start / stop the production-like compose stack (app, worker, db, minio; project `freeflow`, app on `127.0.0.1:8000`). `stack-down.sh --volumes` also drops data. |
| `stack-smoke.sh` | Starts an isolated stack (project `freeflow-smoke`, fresh volumes), runs a curl flow (healthz, register, login, project, class, PNG upload, presigned upload + complete + download + thumbnail through MinIO, CORS preflight, annotate, export x3, a YOLO zip import with re-import dedup, then splits and a dataset version built by the worker service and exported x3) and tears it down. `--keep` leaves it running. |
| `health.sh` | Read-only: container health from `docker compose ps` plus `GET /healthz`. |
| `scan.sh` | hadolint, gitleaks, trivy, dockle. |
| `release-check.sh` | `check-all.sh`, then `scan.sh`, then `stack-smoke.sh`. |
| `profile.sh` | Run any command under memory/CPU/time caps (not for Node). |
| `lib.sh` | Helpers sourced by the other scripts. |

Typical flow: `scripts/setup.sh && scripts/dev-up.sh && scripts/check-all.sh`.
Documentation index: `docs/README.md`.
