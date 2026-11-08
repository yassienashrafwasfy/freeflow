# FreeFlow SQL profile

## Method
- Data: `perf/seed.py` builds `freeflow_perf` (Postgres 16 @ localhost:5433): 20 users, 50 projects, 20k images, 500k annotations, Pareto-skewed (projects 1-3 hold 8000/4000/2000 images, ~40% of annotations in project 1). Bulk `COPY`, idempotent, ~40 s, then `VACUUM ANALYZE`. `--force` reseeds.
- Capture: `perf/profile_sql.py` drives the real app through `httpx.ASGITransport`, records every statement with the SQLAlchemy `before_cursor_execute` hook (no `pg_stat_statements`: it needs a restart of the dev container, which was off limits), times each endpoint (p50/p95), then runs `EXPLAIN (ANALYZE, BUFFERS)` on each distinct statement in a rolled-back transaction. FK cascades are explained directly (they are invisible to the API's own statements).
- Caps: everything ran through `../scripts/profile.sh` (systemd-run MemoryMax=3G, CPUQuota=400%, nice, 300 s timeout). Peak RSS: seed 215 MiB, profile 170-250 MiB.
- Raw plans: `perf/results/sql-before.json`, `perf/results/sql-after.json`.
- Caveat: the WSL host was loaded by a second agent, so HTTP timings vary by 2x between runs; the server-side `Execution Time` from EXPLAIN is the reliable column.

## Findings and changes
| Statement | Before (EXPLAIN exec) | After | Plan change |
|---|---|---|---|
| list_images, project 41 (127 images) | 96.6 ms | 0.9 ms | global `GROUP BY image_id` over all 500k annotations (Merge Left Join + Sort + full index-only scan) -> Index Scan on `(project_id, id)` + correlated `count(*)` via Index Only Scan on `(image_id, id)`, no sort |
| list_images, project 1 (8000 images) | 26.7 ms | 40.7 ms | Merge join over the whole annotations index -> 8000 index-only probes. Slightly slower in SQL for the biggest project, but cost now scales with the project, not the database; the HTTP p50 still fell (281 -> ~90 ms) because only 5 columns are selected instead of ORM entities |
| FK cascade: delete class (33k annotations) | 41.5 ms (Seq Scan on annotations, trigger 41 ms) | 34 ms (Index Scan `ix_annotations_class_id`; remaining cost is deleting the rows) | `annotations.class_id` had no index; on a class with few rows the cascade was a full scan of 500k rows |
| FK cascade: delete project 2 | 491 ms | 149 ms | class-cascade trigger 394 ms -> ~40 ms |
| FK cascade: delete user 2 | 996 ms | 164 ms | class-cascade trigger 774 ms -> ~90 ms; `projects.owner_id` now indexed |
| get_annotations / DELETE+INSERT annotations | 0.10 / 0.22 / 2.4 ms | same | already index scans; `(image_id, id)` now supplies id order |
| export annotations (project 41) | 1.56 ms | 1.57 ms | unchanged (Nested Loop of index scans + sort by id) |
| export / list images by project | Sort over `ix_images_project_id` | Index Scan `ix_images_project_id_id`, no Sort | |
| user by id / email, project ownership, classes | 0.03-0.15 ms | same | `users` and `projects` are tiny; Seq Scan is correct there. `ix_projects_owner_id` only matters at scale (list_projects, cascade) |

Endpoint HTTP p50/p95 (ms, single noisy runs; before = first run on fresh data):
| endpoint | before | after |
|---|---|---|
| list_images project 1 | 281 / 750 | 80-110 / 140-290 |
| list_images project 41 | 46 / 206 | 12-18 / 15-24 |
| delete_class | 48 / 194 | 11-28 / 15-54 |
| get_annotations, put_annotations, list_classes, me, export (small) | within noise | within noise |

### Index set (declared in `db.py`, created by `create_all`)
- added: `ix_projects_owner_id`, `ix_label_classes_project_id_position`, `ix_annotations_class_id`
- replaced: `ix_images_project_id` -> `ix_images_project_id_id (project_id, id)`; `ix_annotations_image_id` -> `ix_annotations_image_id_id (image_id, id)`
- kept: `label_classes (project_id, name)` unique, `users.email` unique, PKs.
- `create_all` does not alter existing tables. On an existing database run: `CREATE INDEX CONCURRENTLY` for the five new indexes, then `DROP INDEX ix_images_project_id, ix_annotations_image_id`. There is no Alembic.

### Decided against
- `annotation_count` denormalization: list_images is 0.9 ms (typical) to 41 ms (8000 images with ~200k annotations); not a bottleneck, and a counter would add write amplification to PUT annotations.
- Keyset pagination for list_images/export: would change the OpenAPI surface; the unbounded 8000-row response is the dominant remaining cost (serialization, not SQL). Recommended as a follow-up with an opt-in `limit`/`after_id`.

### Tests
`tests/api/test_db_indexes.py`: asserts the five indexes (table + columns) in `pg_indexes`, and EXPLAIN (FORMAT JSON) on list_images / get_annotations / export / classes over a seeded 1000-image, 20k-annotation dataset (with `enable_seqscan=off`, which proves a usable index exists for every access path on `images`/`annotations`; verified to fail when the composite index is broken).

## Recommendations
- Pool: 10+10 per process is plenty; the SQL is sub-millisecond except list_images. With N uvicorn workers keep `N*(pool+overflow)` below `max_connections` (100) minus headroom; put PgBouncer (transaction mode) in front once N*20 > ~60. asyncpg with SQLAlchemy needs `prepared_statement_cache_size=0` (and `statement_cache_size=0`) behind transaction-mode PgBouncer.
- `pool_pre_ping` costs one round trip per checkout; keep it only if connections cross a proxy/firewall that drops idle sockets, otherwise rely on `pool_recycle`.
- Autovacuum: `annotations` is rewritten wholesale on every PUT (DELETE + INSERT), so dead tuples accumulate fast and index-only scans (the count in list_images) need a fresh visibility map. Set per-table `autovacuum_vacuum_scale_factor = 0.02` and `autovacuum_analyze_scale_factor = 0.02` on `annotations`.
- Deleting a class/image/project cascades row-by-row through triggers; large deletions (>100k rows) are better done in batches.
- Enable `pg_stat_statements` (`shared_preload_libraries`) in the real deployment to track list_images and the cascade deletes over time.
