# Architecture

FreeFlow is a dataset platform for fast manual labeling of images for object detection.

## Components

| Component | Technology | Role |
|---|---|---|
| Frontend | React + TypeScript (Vite) | SPA: login, projects, classes, bulk upload, canvas labeler with hotkeys and autosave. Built to static files and served by the app. |
| App | FastAPI, SQLAlchemy 2 (async), asyncpg | REST API under `/api`, `/healthz`, static SPA at `/`. JWT bearer auth, argon2 password hashes. |
| Database | PostgreSQL 16 | Users, projects, classes, image metadata, annotations. See [db-design.md](db-design.md). |
| Object storage | MinIO (S3 API) | Image bytes (`images.storage_key`) and their thumbnails (`<key>.thumb.webp`). Browsers talk to it directly on presigned URLs. |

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
   (`FREEFLOW_IMPORT_MAX_*`) answer `413`; a bad or unsafe zip answers `400`.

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

Not chosen: a separate worker container with a queue (Celery, RQ, SQS). It would add a service, a
broker and a deployment unit for a job that is idempotent and that the database can already queue.
The seam is clean if that changes: `generate_batch` is a plain function and the claim query is the
only coupling. Set `FREEFLOW_BACKGROUND_JOBS=false` on replicas that should not run the worker.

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

## Schema migrations and upgrades

The schema is managed by Alembic (`backend/src/freeflow/migrations`): `0001` is the baseline,
`0002` adds `images.content_hash` and its index, `0003` adds `images.thumbnail_status` (existing
rows become `pending`), the `image_uploads` table and their indexes. The container runs `python -m freeflow.migrate`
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
5. Rolling back: `alembic downgrade 0002` drops the new column and table; objects named
   `*.thumb.webp` stay in the bucket and can be deleted by hand.

## Security posture

- The container image runs as a non-root user (`10001:10001`) with a read-only root filesystem,
  `tmpfs` for `/tmp`, `no-new-privileges` and all capabilities dropped (`docker-compose.yml`).
  `db` keeps only the capabilities Postgres needs.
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
  `safe_load`, and every text file is read with a size cap.
- Dev-only `docker-compose.dev.yml` publishes Postgres on `127.0.0.1:5433` for the test suite.

## Operations

Health, metrics and runbooks: [monitoring-matrix.md](monitoring-matrix.md). Automation scripts:
`scripts/README.md`.
