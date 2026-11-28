# Architecture

FreeFlow is a dataset platform for fast manual labeling of images for object detection.

## Components

| Component | Technology | Role |
|---|---|---|
| Frontend | React + TypeScript (Vite) | SPA: login, projects, classes, upload, canvas labeler with hotkeys and autosave. Built to static files and served by the app. |
| App | FastAPI, SQLAlchemy 2 (async), asyncpg | REST API under `/api`, `/healthz`, static SPA at `/`. JWT bearer auth, argon2 password hashes. |
| Worker | Same image, `python -m freeflow.worker` | Builds dataset versions in the background from the Postgres job table (see [Dataset versions](#dataset-versions)). No ports, no HTTP. |
| Database | PostgreSQL 16 | Users, projects, classes, image metadata, annotations, splits, versions and the job queue. See [db-design.md](db-design.md). |
| Object storage | MinIO (S3 API) | Image bytes, addressed by `images.storage_key`; version outputs under `versions/<id>/`. |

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

`GET /api/projects/{id}/export` is a quick export of the live project. The project keeps changing,
so two calls can differ; use a dataset version when the result has to be cited or repeated.

## Dataset versions

A version is an immutable snapshot of a project: its images, boxes, classes and the final
train/val/test assignment, plus the preprocessing and augmentation applied. It answers "which
exact data did this model train on".

**Splits.** `images.split` is nullable (`train|val|test`), set per image (`PUT /api/images/{id}/split`),
in bulk (`PUT /api/projects/{id}/splits`) or seeded from the folders of an import; counts are at
`GET /api/projects/{id}/splits`. When a version is created, manual assignments are kept and the
unassigned images are filled by a seeded shuffle, stratified by each image's rarest class (images
without boxes form their own stratum), so every class is spread across the splits as far as the
counts allow. The ratios (default 70/20/10) count all images, manual ones included, are validated
to add up to 1, and are rounded with the largest-remainder rule. The seed is stored (random when
omitted), so the same project state, config and seed always give the same split.

**Creating.** `POST /api/projects/{id}/versions` returns `202`. In one `REPEATABLE READ`
transaction it freezes the classes, the split and a JSON copy of every box into `version_sources`,
stores the validated config (returned by the API) and enqueues a job. Cheap checks run first and
answer `409` (too many unfinished versions, limit `FREEFLOW_VERSION_MAX_ACTIVE_PER_PROJECT`) or
`422` (no images, config out of bounds, too many output images or source pixels). Editing or
deleting the live images afterwards does not change the version. Version numbers come from a
per-project counter, so a rejected request can leave a gap.

**Building.** The `worker` service claims a job with `FOR UPDATE SKIP LOCKED`, sets the version to
`running` and processes the frozen sources one image at a time (decode with a pixel cap,
preprocess, optionally augment, encode, upload to `versions/<id>/`). Every batch
(`FREEFLOW_WORKER_BATCH_SIZE` images) is written with a constant number of statements and the
progress counters move with it. Preprocessing (resize `stretch|fit_pad|fit_crop`, EXIF
auto-orient, grayscale) applies to every split. Augmentation (flip, rotation, brightness, mosaic)
applies to the train split only and adds `copies_per_image` (1-10) copies next to the originals;
boxes follow through Albumentations `BboxParams`. Everything random is seeded per image from the
version seed with SHA-256, so two runs, on any worker, produce byte-identical files.

**Surviving failures.** A running job refreshes a heartbeat. If the worker dies, the lease times
out (`FREEFLOW_JOB_VISIBILITY_SECONDS`), another claim takes over and resumes after the last
committed batch. A stale worker that comes back cannot write: writes check the lease inside the
batch transaction. Errors are retried with backoff up to `FREEFLOW_JOB_MAX_ATTEMPTS`; bad data
fails the version immediately. A failed version keeps its error text; its partial output rows and
S3 objects are removed. On `SIGTERM` the worker finishes its batch and hands the job back.

**Reading.** `GET /api/projects/{id}/versions`, `GET /api/versions/{id}` (status
`pending|running|ready|failed`, progress, stats, frozen config), `GET /api/versions/{id}/images`
(paged, filter by split; `409` unless ready) and `GET /api/versions/{id}/export?format=coco|yolo|voc`
(`409` unless ready). The export streams a zip, one image in memory at a time, with `train/`,
`valid/` and `test/` folders (COCO: `<split>/_annotations.coco.json`; YOLO: `data.yaml` and
`<split>/images|labels`; VOC: `<split>/<name>` next to `<name>.xml`). File names are made unique
across the whole version (`-2`, `-3`), and the archive is byte-identical on every call. The
importer reads these archives back (round-trip tests).
`DELETE /api/versions/{id}` removes the rows and every object under `versions/<id>/`; it answers
`409` only while a worker is actively building that version.

**Resource limits.** `FREEFLOW_VERSION_MAX_OUTPUT_IMAGES`, `..._MAX_SOURCE_PIXELS` and
`..._MAX_TARGET_SIDE` bound a request; the worker re-checks the pixel cap per image and its
container has `mem_limit`, `cpus` and `pids_limit` in `docker-compose.yml`.

**Known limits.** Boxes live in the stored (raw) pixel frame, while browsers draw EXIF-rotated
images, so an image with an EXIF orientation shows its boxes rotated in a viewer that applies it;
`auto_orient` (default off) makes the version images upright and the boxes follow. A running
version cannot be cancelled, only deleted once its lease is gone. There is no endpoint that
returns a version image's bytes yet; use the export.

## Schema migrations and upgrades

The schema is managed by Alembic (`backend/src/freeflow/migrations`): `0001` is the baseline,
`0002` adds `images.content_hash` and its index, `0003` adds `images.split` and the dataset-version,
job and output tables. The container runs `python -m freeflow.migrate`
before starting uvicorn (and sets `FREEFLOW_CREATE_SCHEMA=false`); `scripts/setup.sh` migrates the
dev database. A database created by the old `create_all` (tables, no `alembic_version`) is stamped
as `0001` and then upgraded, so existing data is kept. The test suite builds its schema with
`create_all`; `tests/api/test_migrations.py` proves that `upgrade head` on an empty database matches
the models.

**Upgrading an existing deployment:** deploy as usual (the migration runs on start). Images
uploaded before this version have a NULL `content_hash` and are never treated as duplicates, so run
`scripts/backfill-hashes.sh` once afterwards. It is safe to re-run or interrupt, skips (and lists)
missing or unreadable files, and prints progress.

**Upgrading to dataset versions:** the same deploy applies `0003` (additive: one nullable column,
new tables; existing data is untouched and every image starts with no split). Start the stack with
`scripts/stack-up.sh` so the new `worker` service runs; without it versions stay `pending`. The
image is about 550 MB larger than before (Albumentations pulls in OpenCV headless, SciPy and
NumPy), and both `app` and `worker` use it. Optional settings: `FREEFLOW_VERSION_*`,
`FREEFLOW_WORKER_*`, `FREEFLOW_JOB_*` (see `config.py`).

## Security posture

- The container image runs as a non-root user (`10001:10001`) with a read-only root filesystem,
  `tmpfs` for `/tmp`, `no-new-privileges` and all capabilities dropped (`docker-compose.yml`).
  `db` keeps only the capabilities Postgres needs. The `worker` is the same image with the same
  restrictions, plus memory, CPU and process limits; it publishes nothing and is only on the
  `internal` network (`backend/tests/unit/test_compose.py` pins this).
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
