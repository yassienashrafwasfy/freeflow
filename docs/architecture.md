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
   in a worker thread. Images that share a file name get `-2`, `-3` suffixes (by image id) so none
   overwrites another, and the label files, COCO `file_name` and VOC `filename` follow.
5. `POST /api/projects/{id}/import?format=coco|yolo|voc` takes a zip (multipart `file`) and is
   all-or-nothing. A worker thread reads the archive without extracting it, parses the labels,
   decodes every image, hashes it (SHA-256) and converts boxes to pixels; partly-outside boxes are
   clamped and counted. Any other problem (corrupt image, unknown class index, label without an
   image, fully-outside or zero-size box, ...) is collected with its file and line and returned
   as one `422`. If everything is valid, one transaction adds the missing classes, the images and
   their annotations (a constant number of statements), then the bytes go to S3, then it commits.
   Images whose hash is already in the project are skipped and reported as duplicates. Accepted
   layouts: the exporters' own, YOLO with `classes.txt`/`data.yaml` and optional `train|val|test`
   folders on either side of `images`/`labels`, COCO with one or more `.json` files anywhere,
   VOC with `JPEGImages/` + `Annotations/`, and one wrapper folder around any of them. Limits
   (`FREEFLOW_IMPORT_MAX_*`) answer `413`; a bad or unsafe zip answers `400`.

Every query is scoped to the authenticated owner; other users' resources return 404.

## Schema migrations and upgrades

The schema is managed by Alembic (`backend/src/freeflow/migrations`): `0001` is the baseline,
`0002` adds `images.content_hash` and its index. The container runs `python -m freeflow.migrate`
before starting uvicorn (and sets `FREEFLOW_CREATE_SCHEMA=false`); `scripts/setup.sh` migrates the
dev database. A database created by the old `create_all` (tables, no `alembic_version`) is stamped
as `0001` and then upgraded, so existing data is kept. The test suite builds its schema with
`create_all`; `tests/api/test_migrations.py` proves that `upgrade head` on an empty database matches
the models.

**Upgrading an existing deployment:** deploy as usual (the migration runs on start). Images
uploaded before this version have a NULL `content_hash` and are never treated as duplicates, so run
`scripts/backfill-hashes.sh` once afterwards. It is safe to re-run or interrupt, skips (and lists)
missing or unreadable files, and prints progress.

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
- Imported zips are never extracted to disk: entry count and unpacked size are capped, encrypted,
  duplicate and path-traversal entries are refused, XML is parsed with `defusedxml` and YAML with
  `safe_load`, and every text file is read with a size cap.
- Dev-only `docker-compose.dev.yml` publishes Postgres on `127.0.0.1:5433` for the test suite.

## Operations

Health, metrics and runbooks: [monitoring-matrix.md](monitoring-matrix.md). Automation scripts:
`scripts/README.md`.
