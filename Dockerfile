# syntax=docker/dockerfile:1.7
# Layer order: least-changing first (base, toolchain, lockfiles) -> most-changing last (app source).

############################ stage 1: frontend build ############################
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

############################ stage 2: rust build ################################
# Builds the optional freeflow_native wheel. The toolchain (version pinned in
# native/rust-toolchain.toml) and the compiler never reach the runtime image: only the
# wheel is carried over, into the virtualenv below.
FROM python:3.12-slim-bookworm AS native
COPY --from=ghcr.io/astral-sh/uv:0.5.14 /uv /usr/local/bin/uv
COPY --from=rust:1.100-slim-bookworm /usr/local/cargo /usr/local/cargo
COPY --from=rust:1.100-slim-bookworm /usr/local/rustup /usr/local/rustup
ENV CARGO_HOME=/usr/local/cargo RUSTUP_HOME=/usr/local/rustup \
    PATH="/usr/local/cargo/bin:/opt/maturin/bin:$PATH" \
    UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# hadolint ignore=DL3008
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc libc6-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /native
COPY native/build-requirements.txt ./
RUN uv venv /opt/maturin && uv pip install --python /opt/maturin/bin/python --require-hashes -r build-requirements.txt
COPY native/rust-toolchain.toml ./
RUN rustup toolchain install --profile minimal
COPY native/Cargo.toml native/Cargo.lock native/pyproject.toml ./
COPY native/src ./src
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    maturin build --release --locked -o /wheels

############################ stage 3: python build ##############################
FROM python:3.12-slim-bookworm AS builder
COPY --from=ghcr.io/astral-sh/uv:0.5.14 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# dependencies only (rebuilt when the lockfile changes)
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
# project source (changes often)
COPY backend/src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable
# the Rust accelerator (optional at runtime: FREEFLOW_NATIVE=0 or a missing module is pure Python)
COPY --from=native /wheels /wheels
RUN uv pip install --python /app/.venv/bin/python --no-deps /wheels/*.whl

############################ stage 4: runtime ###################################
FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" FREEFLOW_STATIC_DIR=/app/static \
    FREEFLOW_CREATE_SCHEMA=false \
    NO_ALBUMENTATIONS_UPDATE=1
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
 && find / -xdev -perm /6000 -type f -exec chmod a-s {} + 2>/dev/null || true
WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv ./.venv
COPY --from=web --chown=app:app /web/dist ./static
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]
# Migrate the schema (Alembic) before the app starts; exec so uvicorn is PID 1 and gets signals.
ENTRYPOINT ["sh", "-c", "python -m freeflow.migrate && exec uvicorn --factory freeflow.main:app_factory --host 0.0.0.0 --port 8000 --no-server-header"]
