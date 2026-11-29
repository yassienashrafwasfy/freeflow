# Architecture

FreeFlow is a dataset platform for fast manual labeling of images for object detection.

## Components

| Component | Technology | Role |
|---|---|---|
| Frontend | React + TypeScript (Vite) | SPA: login, projects, classes, bulk upload, canvas labeler with hotkeys and autosave. Built to static files and served by the app. |
| App | FastAPI, SQLAlchemy 2 (async), asyncpg | REST API under `/api`, `/healthz`, static SPA at `/`. JWT bearer auth, argon2 password hashes. |
| Worker | Same image, `python -m freeflow.worker` | Builds dataset versions in the background from the Postgres job table (see [Dataset versions](#dataset-versions)). No ports, no HTTP. Separate from the app's in-process thumbnail worker (see [Background work](#background-work)). |
| Database | PostgreSQL 16 | Users, projects, classes, image metadata, annotations, upload sessions, splits, versions and the job queue. See [db-design.md](db-design.md). |
| Object storage | MinIO (S3 API) | Image bytes (`images.storage_key`) and their thumbnails (`<key>.thumb.webp`); version outputs under `versions/<id>/`. Browsers talk to it directly on presigned URLs. |

## Data flow

1. The browser calls `POST /api/auth/login` and keeps the bearer token.
2. Uploads normally go straight to object storage (steps 6 and 7). `POST /api/projects/{id}/images`
   (multipart) stays for scripts and a few small files: the app probes the image with Pillow,
   stores the bytes in S3 and the metadata (size, key) in Postgres.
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
   (`FREEFLOW_IMPORT_MAX_*`) answer `413`; a bad or unsafe zip answers `400`. New images are
   written to storage with up to `FREEFLOW_IMPORT_STORAGE_CONCURRENCY` (default 8, max 32)
   overlapping puts, reading the zip no further ahead than that; if any put or the commit fails,
   the objects already written are deleted and nothing is imported.

6. **Presigned upload.** `POST /api/projects/{id}/uploads` takes up to 100 `{filename,
   content_type, size}` entries, validates them (types: png, jpeg, webp, gif, bmp, tiff; size up
   to `FREEFLOW_UPLOAD_MAX_BYTES`, 25 MiB; names without control characters or slashes), writes one
   `image_uploads` row per file and returns a presigned `PUT` URL for each. The URL signs the
   method, the key, `Content-Length` and `Content-Type`, so the storage service itself refuses a
   body of another size or type. It expires after `FREEFLOW_PRESIGN_PUT_TTL` (900 s). At most
   `FREEFLOW_UPLOAD_MAX_PENDING` (1000) unfinished uploads per project.
7. **Complete.** After the PUTs the browser calls `POST /api/projects/{id}/uploads/complete` with
   the upload ids. For each one the app locks the row (`FOR UPDATE`), then reads the object and
   checks that it exists, has the declared size, decodes as an allowed format and is below
   `FREEFLOW_IMAGE_MAX_PIXELS`, and computes its SHA-256 (up to four objects are checked at a time,
   in worker threads). Then one transaction creates the images; a hash that already exists in the
   project, or twice in the batch, is reported as `duplicate` and the object is deleted, like in
   import. The answer is one result per file: `ready` (with the image), `duplicate`, `failed`
   (rejected for good, object deleted) or `pending` (no object yet, or a storage error; PUT and
   complete again). Calling `complete` again returns the recorded result, so a retry after a lost
   response creates nothing twice. The uploaded object's key becomes the image's `storage_key`;
   nothing is copied.
8. **Downloads.** `GET /api/images/{id}/url` returns presigned URLs for the original and, if it
   exists, the thumbnail. `GET /api/projects/{id}/images` carries `thumbnail_url` for every image
   whose thumbnail is ready (signing is offline, about 0.1 ms per URL, so the list stays one
   query plus one signing pass); the labeler fetches the original URL per image it opens.
   `GET /api/images/{id}/content` is deprecated: it proxies the bytes through the app for clients
   that cannot follow a presigned URL.
9. **Thumbnails.** Every new image has `thumbnail_status = 'pending'`. A background worker inside
   the app process (below) renders a WebP of at most 256 px on the long edge (EXIF orientation
   applied, quality 80) and stores it at `<storage_key>.thumb.webp`; the status becomes `ready`.
   If the original is missing, corrupt or too large to decode safely the status becomes `failed`;
   the image itself keeps working and the list simply has no thumbnail for it. Failed images are
   only retried with `scripts/backfill-thumbnails.sh --retry-failed`.

Every query is scoped to the authenticated owner; other users' resources return 404. This includes
presigning: ownership is checked before anything is signed, and upload ids of other projects are
reported as unknown, not as errors.

### Thumbnails: why a worker in the app process

Thumbnails are not made during the request. Decoding and resizing a large JPEG takes tens to
hundreds of milliseconds, a bulk upload completes up to 100 images per call, and a failed or slow
render must not fail an upload that is otherwise fine. Doing it inline would also make the
`complete` latency depend on image size rather than on the number of files.

The queue is the database: the `images.thumbnail_status` column, served by the partial index
`ix_images_thumbnail_pending` (it holds only pending rows, so it stays small). A single asyncio task
(`freeflow.jobs.BackgroundJobs`, started in the app lifespan) claims a batch with `FOR UPDATE SKIP
LOCKED`, renders it in worker threads (`FREEFLOW_THUMBNAIL_CONCURRENCY`, 2) and commits. API calls
that create images wake it right after their commit, so a thumbnail normally exists a moment after
the upload; it also polls every `FREEFLOW_JOBS_POLL_SECONDS` (30) so rows left behind by a crash or
by `scripts/backfill-thumbnails.sh` are found. The same task deletes abandoned upload sessions every
`FREEFLOW_CLEANUP_INTERVAL_SECONDS` (600). Because claims use `SKIP LOCKED`, several app replicas,
the backfill script and the worker never render the same image twice. The UI polls the image list
every 2 s (at most 30 times) while any visible image is pending.

Why thumbnails stay in the app process while dataset versions get a separate worker: a thumbnail
is a few milliseconds to a few hundred of CPU on one row, idempotent and cheap to redo, so a
database-queued asyncio task is enough and adds no deployment unit. A version build runs for
minutes, needs retries, leases and progress, and must not compete with request handling for the
app's memory (see [Dataset versions](#dataset-versions)). Both are plain database queues; neither
needs a broker. Set `FREEFLOW_BACKGROUND_JOBS=false` on replicas that should not run the in-process
worker.

### Background work

Two mechanisms run next to the API. They do not share a queue and never see each other's rows.

| | In-process worker (app) | `worker` service |
|---|---|---|
| Code | `freeflow.jobs.BackgroundJobs`, `thumbnails.py`, `maintenance.py` | `freeflow.worker`, queue in `freeflow.version_jobs` |
| Started by | the app lifespan (off with `FREEFLOW_BACKGROUND_JOBS=false`) | its own compose service (`python -m freeflow.worker`) |
| Queue | `images.thumbnail_status = 'pending'` (partial index `ix_images_thumbnail_pending`) | table `jobs` (kind `build_version`), `dataset_versions.status` |
| Work | WebP thumbnails, sweep of abandoned upload sessions | resize, augmentation and export objects of dataset versions |
| Concurrency | `FOR UPDATE SKIP LOCKED` on image rows | `FOR UPDATE SKIP LOCKED` on job rows, claim token, heartbeat lease |
| Settings | `FREEFLOW_THUMBNAIL_*`, `FREEFLOW_JOBS_POLL_SECONDS`, `FREEFLOW_CLEANUP_INTERVAL_SECONDS` | `FREEFLOW_WORKER_*`, `FREEFLOW_JOB_*`, `FREEFLOW_VERSION_*` |

The in-process worker only reads and updates `images` and `image_uploads`. The `worker` service
never touches `images`: it reads the frozen `version_sources` and writes the `version_*` tables,
`jobs` and objects under `versions/<id>/`. Thumbnail objects are `<storage_key>.thumb.webp` next to the original, so the two never write the same key.

### Caching of presigned URLs

Every call that returns URLs signs fresh ones (`X-Amz-Date` and the signature change per call), so
a URL is never reused by a later response and browsers do not cache one response for another. Within
one page load the browser holds on to what it already fetched: the labeler keeps each decoded image
element for the session, and a `<img>` that is already loaded does not re-request its URL.
Downloads are signed with `response-cache-control: private, max-age=<ttl>` and the real content type,
so the browser may keep the bytes for the length of the URL's validity but shared caches may not.
Download URLs live `FREEFLOW_PRESIGN_GET_TTL` seconds (3600); a labeling session longer than that
only needs to reload the list. Upload URLs live 900 s, enough for a slow upload of a 25 MiB file,
and are single purpose (one key, one size, one type). A leaked URL grants exactly that one action
until it expires; there is no revocation, so keep the TTLs short.

### Object storage and the network

Presigned URLs are requests the *browser* sends to storage. The app reaches MinIO as
`http://minio:9000` on the internal network, a name a browser cannot resolve, and SigV4 signs the
`Host` header, so a URL signed for `minio:9000` is invalid at any other address. The app therefore
holds two S3 clients: one for its own traffic (`FREEFLOW_S3_ENDPOINT`) and one that only signs, for
`FREEFLOW_S3_PUBLIC_ENDPOINT` (default `http://127.0.0.1:9000`). Signing is offline, the second
client never connects.

To make that address reachable, `docker-compose.yml` publishes MinIO on `127.0.0.1:9000` (loopback
only) and sets `MINIO_API_CORS_ALLOW_ORIGIN` to the app's origins (`FREEFLOW_APP_ORIGINS`, default
`http://127.0.0.1:8000,http://localhost:8000`), so a browser on another origin cannot read or
write through the preflight. Trade-offs of this choice:

- MinIO is now on the `edge` network as well as `internal`, because Docker cannot publish a port of a
  container that is only on an internal network. MinIO therefore has a route out that the previous
  layout lacked; nothing in it needs one. Disabling masquerading on a dedicated bridge to cut the
  route was tried and did not block egress on the test host, so it is not relied on.
- Port 9000 on the host is a second entry point, protected by signatures instead of the app's bearer
  token. Anyone on the host (not the network) can reach it, which equals the access they already
  have to `127.0.0.1:8000`. The root credentials never leave the app; the browser only holds
  expiring, single-object URLs.
- Another process on the host that owns port 9000 stops the stack from starting; change the mapping
  and the public endpoint together.

For anything beyond localhost put TLS in front of both the app and storage (a reverse proxy with
two hostnames, or path routing on one host), set `FREEFLOW_S3_PUBLIC_ENDPOINT` to the public
storage URL and `FREEFLOW_APP_ORIGINS` to the app's origin, and stop publishing 9000 on the host.
The alternative that keeps MinIO off every host port is proxying object traffic through the app
(`GET /images/{id}/content` does that for downloads); it costs the app the bandwidth and CPU of
every image, which is what presigned URLs avoid.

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
Albumentations pipelines are composed once per distinct configuration and reseeded on every
call, and a build keeps up to `FREEFLOW_VERSION_PARTNER_CACHE_BYTES` (default 64 MiB, `0` = off)
of decoded mosaic partners in memory; both only save work and never change a byte of output.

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
`0002` adds `images.content_hash` and its index, `0003` adds `images.thumbnail_status` (existing
rows become `pending`), the `image_uploads` table and their indexes, and `0004` adds `images.split` and
the dataset-version, job and output tables. The chain is linear (`0001` -> `0002` -> `0003` ->
`0004`; `alembic heads` shows `0004`). The container runs `python -m freeflow.migrate`
before starting uvicorn (and sets `FREEFLOW_CREATE_SCHEMA=false`); `scripts/setup.sh` migrates the
dev database. A database created by the old `create_all` (tables, no `alembic_version`) is stamped
as `0001` and then upgraded, so existing data is kept. The test suite builds its schema with
`create_all`; `tests/api/test_migrations.py` proves that `upgrade head` on an empty database matches
the models.

**Upgrading an existing deployment:** deploy as usual (the migration runs on start). Images
uploaded before this version have a NULL `content_hash` and are never treated as duplicates, so run
`scripts/backfill-hashes.sh` once afterwards. It is safe to re-run or interrupt, skips (and lists)
missing or unreadable files, and prints progress.

**Upgrading to object storage and thumbnails (0003):**

1. Deploy as usual; the migration runs on start. It is idempotent (re-running or a half-applied
   state is fine) and only adds a column with a default, a table and indexes.
2. Existing images are `pending`: the in-process worker thumbnails them in batches of 16 right after
   start-up, which is enough for small installs. For a large library run
   `scripts/backfill-thumbnails.sh` once; it prints progress per batch, skips unreadable or missing
   files (they become `failed` and are listed at the end), and can be interrupted and re-run.
   `--retry-failed` requeues failures after you fixed the files.
3. Compose users: pull the new `docker-compose.yml` (MinIO now publishes `127.0.0.1:9000` and the
   app gets `FREEFLOW_S3_PUBLIC_ENDPOINT`). Behind a proxy set the public storage URL (see above).
   With a bucket in AWS S3 or another service, set `FREEFLOW_S3_PUBLIC_ENDPOINT` to the same
   endpoint as `FREEFLOW_S3_ENDPOINT` and allow your app origin in the bucket's CORS rules
   (methods `PUT`, `GET`; header `Content-Type`).
4. Nothing to change in clients: multipart upload and `/content` still work. New clients should use
   the presigned flow.
5. Rolling back: `alembic downgrade 0002` drops the new column and table (and, because `0004`
   sits on top of it, the version schema too; downgrade to `0003` to keep thumbnails and uploads
   and drop only the version schema); objects named `*.thumb.webp` stay in the bucket and can be
   deleted by hand.

**Upgrading to dataset versions (0004):** the same deploy applies `0004` (additive: one nullable
column, new tables; existing data is untouched and every image starts with no split). Start the
stack with `scripts/stack-up.sh` so the new `worker` service runs; without it versions stay
`pending`. The image is about 550 MB larger than before (Albumentations pulls in OpenCV headless,
SciPy and NumPy), and both `app` and `worker` use it. Optional settings: `FREEFLOW_VERSION_*`,
`FREEFLOW_WORKER_*`, `FREEFLOW_JOB_*` (see `config.py`).

## Rust accelerator

Three CPU-bound loops run in an optional Rust extension (`native/`, module `freeflow_native`, built
with PyO3 and maturin): reading a Pascal VOC annotation file (`importers._voc_document`), writing
one (`export.to_voc_xml`) and writing a COCO JSON file (`export.to_coco`). Everything else stays
Python, including FastAPI, SQLAlchemy, the archive reader, YOLO and COCO import, and YOLO export.
Each unit was ported only because it was at least 2x faster end to end (boundary included) and at
least about 5 % of its section; the measured candidates, ported or not, are in
`backend/perf/REPORT.md`.

- **The Python code is the reference and the fallback.** `freeflow/domain/native.py` is a thin
  dispatcher: each function returns `None` when the module is missing, switched off or *declines*
  the input, and the caller then runs the original Python, which produces the same result and the
  same error text and problem order. Rust only answers when it can prove the input valid; any
  problem at all means "decline", never a Rust-side error message.
- **`FREEFLOW_NATIVE`** selects the mode: `auto` (default) uses the module when it imports, `0`
  never uses it, `1` requires it and the process refuses to start without it. The importer and
  exporter test suites run in both modes, and `tests/unit/test_native_differential.py` compares
  the two implementations on hand-written, exhaustive (every BMP character) and
  hypothesis-generated input, including malformed and hostile files.
- **Hostile input.** The XML reader is a strict hand-written subset, not a general parser: it
  declines DOCTYPE and entities (so no expansion attack is possible), CDATA, processing
  instructions, namespaces, duplicate or odd attributes, invalid XML characters, nesting deeper
  than 64 levels and more than 500,000 elements, so its memory is bounded by those caps on top of
  the text size cap the archive reader already enforces. `unsafe` is forbidden in the crate's own code (`scripts/native-check.sh`
  greps for it) and panics unwind into a Python exception instead of aborting the process.
- **Packaging.** The Dockerfile has a `native` build stage (Rust toolchain, maturin, hash-pinned)
  that produces one `abi3` wheel (CPython 3.12 and later); the wheel is installed into the
  virtualenv that the runtime stage copies, so the runtime image gets only a 450 KB shared
  library, no compiler, and the same hardening as before (non-root, read-only root filesystem,
  no new privileges). Without cargo, `scripts/setup.sh` and `scripts/build-native.sh` skip the
  build and everything runs on pure Python.

## Security posture

- The container image runs as a non-root user (`10001:10001`) with a read-only root filesystem,
  `tmpfs` for `/tmp`, `no-new-privileges` and all capabilities dropped (`docker-compose.yml`).
  `db` keeps only the capabilities Postgres needs. The `worker` is the same image with the same
  restrictions, plus memory, CPU and process limits; it publishes nothing and is only on the
  `internal` network (`backend/tests/unit/test_compose.py` pins this).
- Published ports are bound to loopback only: the app on `127.0.0.1:8000` and MinIO on
  `127.0.0.1:9000` (for presigned URLs, see "Object storage and the network"). `db` sits on an
  `internal` network with no host port and no route out. Put TLS and public access on a reverse
  proxy.
- Presigned URLs are scoped to one object, one method, a short expiry and (for uploads) the
  declared size and type. Ownership is checked before signing. Uploaded bytes are never trusted:
  the app decodes each object, enforces a pixel limit against decompression bombs and takes the
  content type from the decoded format.
- Secrets come from `.env` (never committed; `.dockerignore` excludes it from the image).
  `scripts/setup.sh` generates random values. `scripts/scan.sh` runs hadolint, gitleaks, trivy and
  dockle.
- Input is validated strictly (unknown fields, NaN, NUL bytes, oversize ids give 422); tokens are
  signed, expiring and checked against the user table.
- Imported zips are never extracted to disk: entry count and unpacked size are capped, encrypted,
  duplicate and path-traversal entries are refused, XML is parsed with `defusedxml` and YAML with
  `safe_load`, and every text file is read with a size cap. The optional Rust XML reader refuses
  DOCTYPE and entities outright and leaves the error reporting to the Python path.
- Dev-only `docker-compose.dev.yml` publishes Postgres on `127.0.0.1:5433` for the test suite.

## Operations

Health, metrics and runbooks: [monitoring-matrix.md](monitoring-matrix.md). Automation scripts:
`scripts/README.md`.
