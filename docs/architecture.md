# Architecture

FreeFlow is a dataset platform for fast manual labeling of images for object detection.

## Components

| Component | Technology | Role |
|---|---|---|
| Frontend | React + TypeScript (Vite) | SPA: login, projects, classes, upload, canvas labeler with hotkeys and autosave. Built to static files and served by the app. |
| App | FastAPI, SQLAlchemy 2 (async), asyncpg | REST API under `/api`, `/healthz`, static SPA at `/`. JWT bearer auth, argon2 password hashes. |
| Database | PostgreSQL 16 | Users, projects, classes, image metadata, annotations. See [db-design.md](db-design.md). |
| Object storage | MinIO (S3 API) | Image bytes, addressed by `images.storage_key`. |

## Data flow

1. The browser calls `POST /api/auth/login` and keeps the bearer token.
2. Uploads go to `POST /api/projects/{id}/images`; the app probes the image with Pillow, stores the
   bytes in S3 and the metadata (size, key) in Postgres.
3. While labeling, every change is sent as the full box list with `PUT /api/images/{id}/annotations`;
   the app validates classes, clamps boxes to the image and replaces the rows in one transaction
   (sequence in [bdd-diagram.md](bdd-diagram.md)).
4. `GET /api/projects/{id}/export?format=coco|yolo|voc` builds a zip (images stored, text deflated)
   in a worker thread.

Every query is scoped to the authenticated owner; other users' resources return 404.

## Security posture

- The container image runs as a non-root user (`10001:10001`) with a read-only root filesystem,
  `tmpfs` for `/tmp`, `no-new-privileges` and all capabilities dropped (`docker-compose.yml`).
  `db` keeps only the capabilities Postgres needs.
- Only the app is published, and only on `127.0.0.1:8000`. `db` and `minio` sit on an `internal`
  network with no host ports and no route out. Put TLS and public access on a reverse proxy.
- Secrets come from `.env` (never committed; `.dockerignore` excludes it from the image).
  `scripts/setup.sh` generates random values. `scripts/scan.sh` runs hadolint, gitleaks, trivy and
  dockle.
- Input is validated strictly (unknown fields, NaN, NUL bytes, oversize ids give 422); tokens are
  signed, expiring and checked against the user table.
- Dev-only `docker-compose.dev.yml` publishes Postgres on `127.0.0.1:5433` for the test suite.

## Operations

Health, metrics and runbooks: [monitoring-matrix.md](monitoring-matrix.md). Automation scripts:
`scripts/README.md`.
