# FreeFlow backend performance report

## Method
- Driver: `perf/bench.py` (httpx.ASGITransport -> `create_app`, `MemoryStorage`, dedicated Postgres DB `freeflow_perf` on localhost:5433, reset per run). Workload: 5 register + 5 login, a 4x concurrent login with an event-loop lag ticker, 3x upload of 100 images (~1 MP JPEG/PNG), 10x list_images, 100x PUT annotations (200 boxes x 50 images x 2 rounds), 50x GET annotations, 100x image_content, 3x export each of coco/yolo/voc (100 images, ~10k annotations).
- Run: `../scripts/profile.sh uv run python -m perf.bench --out perf/results/after.json`. `baseline.json` / `after.json` are per-operation medians over 3 runs each (WSL timings are noisy, ~25%).
- Caps (`scripts/profile.sh`): `systemd-run --user --scope -p MemoryMax=3G -p MemorySwapMax=0 -p CPUQuota=400%`, wrapped in `nice -n 10`, `timeout 300`, `ulimit -v 8G` (fallback: `prlimit --as=4G --cpu=300`). Peak RSS of the benchmark: 556 MiB before, ~750 MiB after (max of runs), far below the 3 GiB cap.
- Scalene 2.4.0: `scalene run --cpu-only --profile-all` and a `--memory --profile-all` run. Its output on this asyncio/threadpool workload is dominated by idle worker threads (`concurrent/futures/thread.py:90` ~78%) and the main-thread selector poll, so only a few lines are attributable; the top real line is `zipfile/__init__.py:1271 self._compressor.compress(data)` (largest attributed C time). Line-level confirmation therefore also uses cProfile (same driver). Summaries: `results/scalene-baseline-summary.json`. The raw 24 MB Scalene JSON is git-ignored.

## Findings (before)
| # | Bottleneck | Evidence |
|---|---|---|
| 1 | Export deflated already-compressed images, on the event loop (`api.py` export, `zipfile.ZIP_DEFLATED`, `z.writestr(images/...)`) | cProfile: `zlib.Compress.compress` 12.4 s of 29 s total (43%); Scalene `zipfile:1271`; export p50 ~1.5-1.6 s |
| 2 | ORM entity loading of ~10k annotations for export (`selectinload`) and for GET annotations | cProfile: 122k `InstanceState.__init__`, `loading._instance` ~1 s cumulative |
| 3 | argon2 hash/verify run synchronously on the event loop (`register`, `login`) | ticker lag up to 106-264 ms during concurrent logins; `argon2_verify` 60 ms/call, `argon2_hash` 68 ms/call |
| 4 | replace_annotations built one ORM object per box (unit-of-work flush) | ~36 ms for 200 boxes |
| - | Pillow probe: already lazy (`Image.open` size only) and in a thread; storage put/get already threaded; pool sizing (10+10) was not a limiter in-process. No change needed. |

## Changes (no API behavior change)
1. `export_project`: images written with `ZIP_STORED`, text with DEFLATE; the whole zip build moved to `asyncio.to_thread` (`_build_zip`).
2. Export reads annotations with one column-only query (no ORM entities); grouped per image in Python.
3. `register`/`login`: `hash_password` / `verify_password` via `asyncio.to_thread`.
4. `replace_annotations`: single `INSERT ... RETURNING` (`sort_by_parameter_order=True`) via Core instead of ORM `add_all`; `get_annotations` selects columns instead of entities. Removed the now-unused `annotations=` option of `_owned_image`.
Also: module-private helpers prefixed with `_` in `api.py`, ruff `ANN` enabled (ANN401 ignored).
New tests: stored/deflated zip entries, annotation id/order stability, event loop not blocked by argon2.

## Before / after (ms, median of 3 runs)
| operation | before p50 | after p50 | before p95 | after p95 | speedup |
|---|---|---|---|---|---|
| register | 89.9 | 84.8 | 126.7 | 128.0 | 1.1x |
| login | 70.1 | 81.2 | 80.3 | 142.5 | ~1x (noise) |
| login x4 concurrent | 259 | 292 | - | - | ~1x |
| max event-loop lag during logins | 105.9 | 23.9 | - | - | 4.4x |
| upload 100 images | 158.7 | 108.3 | 229.4 | 161.8 | 1.5x |
| list_images | 16.4 | 12.2 | 20.6 | 17.0 | 1.3x |
| replace_annotations (200 boxes) | 36.1 | 33.1 | 72.3 | 95.0 | 1.1x (noise) |
| get_annotations (200) | 13.3 | 12.4 | 23.0 | 17.6 | 1.1x |
| image_content | 9.2 | 8.5 | 12.9 | 9.8 | 1.1x |
| export coco | 1624 | 308 | 1945 | 420 | 5.3x |
| export yolo | 1496 | 186 | 1540 | 195 | 8.0x |
| export voc | 1533 | 299 | 1669 | 348 | 5.1x |
Total benchmark wall: 22.9 s -> 11.4 s.

## Remaining bottlenecks / recommendations
- argon2 itself is ~70-90 ms/request by design; it no longer blocks the loop but still occupies the default thread pool (size it or use a dedicated executor under heavy login load).
- Export still buffers the whole zip and all blobs in memory; stream with a spooled/temporary file or `StreamingResponse` for large projects.
- Per-request fixed cost (~10 ms) is dominated by JWT decode + user/project lookups (3 queries per call); caching the user lookup or merging ownership checks would help.
- replace_annotations remains ~30 ms per 200 boxes: pydantic body validation and the per-box `clamp` loop; could validate in bulk.
- `to_yolo_txt` uses `classes.index` (O(classes) per box); precompute a dict if class counts grow.
- Upload/export hold full image bytes in memory; add size limits.
