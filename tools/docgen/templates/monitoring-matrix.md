# Monitoring matrix

What to watch on a FreeFlow deployment (`docker-compose.yml`: `app`, `worker`, `db`, `minio`). The app
exposes **no metrics endpoint and no exporter**, and only loopback ports are published, the app
and object storage (@@published_ports@@); every signal below comes from `/healthz`, Docker, the database
itself, or structured logs. Status **derived** means the value is read from this repository;
**recommended** means a suggestion that needs tooling or configuration outside the repo.

Severity: **P1** page now (users blocked or data at risk), **P2** act the same day,
**P3** look at it during working hours.

## Application (`app`, FastAPI/uvicorn)

| Signal | Source | How to collect | Threshold / alert | Sev | Runbook | Status |
|---|---|---|---|---|---|---|
| Liveness | `GET /healthz` -> `{"status":"ok"}` | `scripts/health.sh`, or `curl -fsS http://127.0.0.1:8000/healthz` from the host | Any non-200 or timeout > 2 s for 3 consecutive probes | P1 | R1 | derived |
| Container health | Docker healthcheck on `app` (@@app_hc@@) | `docker compose ps --format json` (field `Health`) | `unhealthy`, or restart count increasing | P1 | R1 | derived |
| Container restarts / OOM kills | Docker engine | `docker inspect -f '{{.RestartCount}} {{.State.OOMKilled}}' <id>` | `OOMKilled=true`, or >2 restarts per hour | P1 | R2 | recommended |
| Request latency (p95) by route | Access log of uvicorn (structured logs, one line per request) | Ship `docker compose logs app` to a log store and aggregate | p95 > 500 ms for 5 min on any route except `export_project`; `login`/`register` baseline is 70-90 ms (argon2) | P2 | R3 | recommended |
| 5xx rate | Access log status field | Same as above | > 1 % of requests over 5 min | P1 | R1 | recommended |
| 401 / 409 spikes on auth routes | Access log, routes `login` and `register_user` | Count per source IP per minute | > 20 failed logins/min from one IP (credential stuffing); JWT lifetime is @@jwt_minutes@@ min | P2 | R5 | recommended |
| Event-loop lag | Not exported by the app | Optional: run `scripts/profile.sh` bench; in production rely on p95 latency of cheap routes (`healthz`) | `healthz` p95 > 100 ms while CPU is idle suggests blocked loop (argon2 and export ZIP run in threads since the perf pass) | P3 | R3 | recommended |
| Export memory | Container RSS (`docker stats --no-stream app`) | Sample while exports run | RSS growth proportional to project size: the ZIP is built in memory (`_build_zip`); alert at 80 % of the container memory limit | P2 | R4 | derived from `backend/perf/REPORT.md` |
| Upload errors | 422 on `upload_images` in access log | Count by status | Sustained 422 means clients send non-images; 5xx means S3 problems (see MinIO) | P3 | R6 | recommended |

## Version worker (`worker`, same image, `python -m freeflow.worker`)

| Signal | Source | How to collect | Threshold / alert | Sev | Runbook | Status |
|---|---|---|---|---|---|---|
| Worker alive | Docker healthcheck on `worker`: `/tmp/worker.alive` touched every 5 s (@@worker_hc@@) | `docker compose ps --format json` (field `Health`) | `unhealthy`, or restart count increasing | P1 | R14 | derived |
| Queue depth and age | Table `jobs` | `SELECT status, count(*), min(created_at) FROM jobs WHERE status IN ('queued','running') GROUP BY status;` | Oldest `queued` job older than 10 min while the worker is healthy | P2 | R14 | recommended |
| Stuck or crashed builds | `jobs.heartbeat_at` of running jobs (visibility timeout @@job_visibility@@ s) | `SELECT id, version_id, attempts, now()-heartbeat_at FROM jobs WHERE status='running';` | Heartbeat older than the visibility timeout means the worker died; the job is retried automatically | P2 | R14 | derived |
| Failed versions | `dataset_versions.status = 'failed'`, `error` column, `jobs.last_error` | `SELECT id, project_id, error FROM dataset_versions WHERE status='failed';` | Any new failure | P2 | R14 | recommended |
| Worker memory | Container limit (`mem_limit` in `docker-compose.yml`) | `docker stats --no-stream` | `OOMKilled=true`: lower `FREEFLOW_VERSION_MAX_SOURCE_PIXELS` or `FREEFLOW_WORKER_BATCH_SIZE` | P1 | R14 | derived |

## Connection pool (SQLAlchemy, inside `app`)

| Signal | Source | How to collect | Threshold / alert | Sev | Runbook | Status |
|---|---|---|---|---|---|---|
| Pool size / overflow | `FREEFLOW_DB_POOL_SIZE`=@@pool_size@@, `FREEFLOW_DB_MAX_OVERFLOW`=@@max_overflow@@, recycle @@pool_recycle@@ s | Config; at runtime `engine.pool.status()` (`Pool size: N Connections in pool: N Current Overflow: N Current Checked out connections: N`) from a debug shell | Checked-out connections at `pool_size + max_overflow` for more than 30 s | P2 | R7 | derived |
| Connections per worker budget | `workers * (pool_size + max_overflow)` against Postgres `max_connections` (default 100) | Compare with `SHOW max_connections;` | Budget above 60 % of `max_connections`: add PgBouncer (transaction mode) | P3 | R7 | derived from `backend/perf/QUERIES.md` |
| Pool wait timeouts | `sqlalchemy.exc.TimeoutError: QueuePool limit ...` in app logs | Grep structured logs | Any occurrence | P2 | R7 | recommended |

## PostgreSQL (`db`)

| Signal | Source | How to collect | Threshold / alert | Sev | Runbook | Status |
|---|---|---|---|---|---|---|
| Readiness | Docker healthcheck `pg_isready` (@@db_hc@@) | `docker compose ps` | Not `healthy` after start period, or flapping | P1 | R8 | derived |
| Connections in use | `pg_stat_activity` | `SELECT state, count(*) FROM pg_stat_activity GROUP BY 1;` | `active+idle` > 80 % of `max_connections`; `idle in transaction` older than 1 min | P2 | R7 | recommended |
| Slow statements | `pg_stat_statements` (needs `shared_preload_libraries`, not enabled by this repo) | `SELECT query, mean_exec_time, calls FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 10;` | `list_images` mean > 50 ms on a project with 8000 images, any statement mean > 200 ms | P3 | R9 | recommended |
| Sequential scans on big tables | `pg_stat_user_tables` | `SELECT relname, seq_scan, idx_scan FROM pg_stat_user_tables WHERE relname IN ('images','annotations');` | `seq_scan` growing on `images` or `annotations` (all hot paths have indexes, see `db-design.md`) | P3 | R9 | derived |
| Dead tuples / autovacuum | `pg_stat_user_tables.n_dead_tup`, `last_autovacuum` | `SELECT relname, n_dead_tup, last_autovacuum FROM pg_stat_user_tables;` | `annotations` dead tuples > 20 % of live: every save is DELETE + INSERT; tune per-table autovacuum scale factor 0.02 | P3 | R9 | derived from `backend/perf/QUERIES.md` |
| Disk usage | Volume `pgdata` | `docker system df -v`, `SELECT pg_size_pretty(pg_database_size(current_database()));` | Volume > 80 % of host disk | P2 | R10 | recommended |
| Locks / long transactions | `pg_stat_activity`, `pg_locks` | `SELECT pid, now()-xact_start, query FROM pg_stat_activity WHERE xact_start IS NOT NULL ORDER BY 2 DESC;` | Transaction older than 30 s (cascading deletes of >100k rows can hold locks) | P2 | R9 | recommended |

## Object storage (`minio`, S3 API)

| Signal | Source | How to collect | Threshold / alert | Sev | Runbook | Status |
|---|---|---|---|---|---|---|
| Readiness | Docker healthcheck `mc ready local` (@@minio_hc@@) | `docker compose ps` | Not `healthy` | P1 | R6 | derived |
| Server info / drives | `mc admin info local` | `docker compose exec minio /usr/bin/mc admin info local` (the container sets `MC_HOST_local`) | Any drive offline | P1 | R6 | recommended |
| Bucket usage | `mc du local/<bucket>` | `docker compose exec minio /usr/bin/mc du local/$FREEFLOW_S3_BUCKET` | Volume `miniodata` > 80 % of host disk | P2 | R10 | recommended |
| S3 errors seen by the app | App logs (botocore exceptions), 5xx on `upload_images`, `get_image_content`, `export_project` | Same log pipeline as the app | Any sustained 5xx on those routes | P1 | R6 | recommended |
| Thumbnail backlog | `images.thumbnail_status` | `SELECT count(*) FROM images WHERE thumbnail_status = 'pending';` | Not falling towards 0 within a few minutes of an upload (the in-process worker is stuck or off; `scripts/backfill-thumbnails.sh` drains it by hand) | P3 | R13 | recommended |
| Failed thumbnails | `images.thumbnail_status` | `SELECT id, filename FROM images WHERE thumbnail_status = 'failed';` | Count > 0 (original missing or undecodable) | P3 | R13 | recommended |
| Abandoned uploads | `image_uploads` | `SELECT count(*) FROM image_uploads WHERE state <> 'ready' AND created_at < now() - interval '1 day';` | Count > 0 for more than an hour (the cleanup in the worker is not running; `scripts/cleanup-uploads.sh`) | P3 | R13 | recommended |
| Orphans | Objects in the bucket without an `images.storage_key` or `version_images.storage_key` row (left by a failed request or a killed worker) | Periodic compare of `mc ls --recursive` with `SELECT storage_key FROM images UNION SELECT storage_key FROM version_images` | Count > 0 and growing | P3 | R6 | recommended |

## Frontend (static SPA served by the app)

| Signal | Source | How to collect | Threshold / alert | Sev | Runbook | Status |
|---|---|---|---|---|---|---|
| SPA reachable | `GET /` returns the HTML shell (same process as the API) | `curl -fsS -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/` | non-200 | P1 | R1 | derived |
| Client errors | Browser `window.onerror` | Not implemented; add a reporting endpoint or a third-party SDK if needed | n/a | P3 | - | recommended |
| Dependency advisories | `npm audit --audit-level=high` (part of `npm run check`) | `scripts/check-all.sh --frontend` | Any high/critical | P2 | R11 | derived |

## Container host

| Signal | Source | How to collect | Threshold / alert | Sev | Runbook | Status |
|---|---|---|---|---|---|---|
| Container states | `docker compose ps` | `scripts/health.sh` (read-only) | Any service not `healthy` | P1 | R1 | derived |
| CPU / memory per container | Docker stats | `docker stats --no-stream` | Memory > 80 % of limit for 5 min; CPU saturated while latency rises | P2 | R4 | recommended |
| Host disk and inodes | OS | `df -h`, `df -i` on the Docker data root | > 80 % | P2 | R10 | recommended |
| Image CVEs and secrets | `scripts/scan.sh` (hadolint, gitleaks, trivy, dockle) | Run in CI and before release (`scripts/release-check.sh`) | Any HIGH/CRITICAL fixable CVE | P2 | R11 | derived |
| Network exposure | `docker compose ps` / `ss -ltnp` | Only `127.0.0.1:8000` (app) and `127.0.0.1:9000` (object storage, presigned URLs) may listen; `db` has no host port | Any other published port, or either bound to something other than 127.0.0.1 | P1 | R12 | derived |

## Runbooks

- **R1 App down or unhealthy.** `scripts/health.sh`; `docker compose logs --tail=200 app`; check that `db` and `minio` are healthy (the app waits on both); `docker compose restart app`. A failing start usually means a bad `FREEFLOW_DATABASE_URL`/secret in `.env`.
- **R2 OOM kill.** Confirm with `docker inspect`; the usual cause is an export of a very large project (R4). Raise the memory limit or export in smaller projects.
- **R3 High latency.** Compare `healthz` latency with `login`/`list_images` latency. `login`/`register` cost 70-90 ms of argon2 per call by design and use the default thread pool; many parallel logins queue there. For slow `list_images`, see `backend/perf/QUERIES.md`.
- **R4 Memory growth on export.** `export_project` builds the whole ZIP in memory (images are stored, text is deflated). Large exports need headroom of roughly the dataset size; see `backend/perf/REPORT.md`.
- **R5 Login abuse.** Block the source at the reverse proxy; there is no built-in rate limit. Tokens are valid for @@jwt_minutes@@ minutes and cannot be revoked other than by rotating `FREEFLOW_JWT_SECRET`.
- **R6 Object storage trouble.** `docker compose logs minio`; `mc admin info local`; make sure the bucket exists (the app creates it on first use) and credentials in `.env` match.
- **R7 Pool exhaustion.** Look for long requests (export, huge `list_images`) holding connections; check `pg_stat_activity`; reduce workers or add PgBouncer, keeping `workers * (pool_size + max_overflow)` below `max_connections`.
- **R8 Postgres not ready.** `docker compose logs db`; after a crash Postgres replays WAL before accepting connections. Do not delete the `pgdata` volume.
- **R9 Database performance.** Enable `pg_stat_statements`, run `EXPLAIN (ANALYZE, BUFFERS)` as in `backend/perf/QUERIES.md`, check autovacuum on `annotations`, batch big deletes.
- **R10 Disk filling.** Prune unused images/volumes carefully (`docker system df`), grow the volume, delete unused projects (cascades remove rows but S3 objects remain until cleaned).
- **R11 Vulnerability findings.** Rebuild the image on a patched base (`docker compose build --pull app`), re-run `scripts/scan.sh`, update lockfiles (`scripts/export-requirements.sh`, `npm audit fix`).
- **R12 Unexpected exposure.** Compare `docker compose ps` with `docker-compose.yml`; the stack must publish only `127.0.0.1:8000` and `127.0.0.1:9000`. Put TLS and any public access on a reverse proxy in front of both (see `docs/architecture.md`, "Object storage and the network").
- **R13 Thumbnails or upload cleanup behind.** `docker compose logs app | grep -i thumbnail`; the worker runs inside the app (`FREEFLOW_BACKGROUND_JOBS`). Run `scripts/backfill-thumbnails.sh` to drain the queue now, add `--retry-failed` after fixing files, and `scripts/cleanup-uploads.sh` to collect abandoned uploads. A `failed` thumbnail never affects the image itself.
- **R14 Worker down, stuck or failing.** `docker compose logs --tail=200 worker`; the worker needs the app healthy first (the app runs the migrations). A killed worker leaves its job `running` until the visibility timeout, then another claim resumes from the last committed batch; after @@job_attempts@@ failed attempts the version becomes `failed` with its error and the partial outputs are deleted. To retry a failed version, create a new version. The worker handles SIGTERM by handing its job back, so `docker compose stop worker` is safe (it has a 60 s grace period).
