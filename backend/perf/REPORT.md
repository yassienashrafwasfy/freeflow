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

## 2026-11-29: Rust accelerator, which hot paths are worth porting

Rule: a unit moves to Rust only if the Rust version is at least 2x faster end to end (best of N, the
Python/Rust boundary included, same process, same inputs, outputs compared for equality while timing) **and**
the unit is at least about 5 % of its section. Everything else stays Python. Harness:
`backend/perf/native_bench.py` (database-free, 3000 images x 3 boxes in zips, the dataset of `domain_bench.py`;
`BENCH_REPEAT=9`). The Rust crate is `native/`; the pure-Python code stays as reference and fallback
(`FREEFLOW_NATIVE=0|1|auto`).

### Candidate table (ms, best of 9, one machine, noise about 5-10 %)

| Candidate | Share of its section | Python ms | Rust ms | Speedup | Ported |
|---|---|---|---|---|---|
| VOC annotation read (`_voc_document`, XML bytes to boxes and size) | 49 % of import (voc) | 179.1 | 37.6 | 4.8x | **yes** |
| `parse_voc` whole parser (archive read and pairing stay Python) | 64 % of import (voc) | 232.5 | 80.3 | 2.9x | yes (same code path) |
| VOC write (`to_voc_xml`, 3000 files) | 56 % of export (voc) | 134.2 | 10.3 | 13.0x | **yes** |
| COCO write (`to_coco`, JSON text) | 29 % of export (coco) | 67.9 | 16.9 | 4.0x | **yes** |
| YOLO label read (`_yolo_boxes`, archive read included) | 37 % of import (yolo) | 73.7 | about 48-55 | 1.3-1.5x | no, under 2x |
| `parse_yolo` whole parser | 45 % of import (yolo) | 89.2 | about 64 | about 1.4x | no, under 2x |
| YOLO write (`to_yolo_txt`, 3000 files) | 24 % of export (yolo) | 23.3 | about 11-17 | 1.4-2.1x (four runs: 1.41, 1.79, 2.01, 2.06) | no: the bar is not met reliably, and the unit is small in absolute terms |
| COCO import (`parse_coco`) | 49 % of import (coco) | 121.1 | not built | ceiling 3.2x | no, see below |
| `build_plan` box loop (all formats) | most of `plan_import` | 326.6 | not built | bounded by object construction | no, see below |
| `assign_splits` | under 1 % | - | - | - | no (below the 5 % share) |

The two numbers behind "not built": COCO import spends 30.4 ms in `json.loads` and 6.5 ms in the archive read,
so even a free Rust walk caps the gain at 120/37 = 3.2x. The rest builds `RawBox`/`ParsedImage` objects, which
must exist as Python objects anyway, and a Rust JSON reader would have to match `json.loads` on `NaN`, huge
integers and duplicate keys, which cannot be done cheaply and exactly. `build_plan` is a loop over Python
dataclasses (`RawBox`, `Box`, `Annotation`); constructing them dominates, so the boundary eats the gain
(Amdahl). Neither was prototyped in Rust: the argument is from the profile, not from a measured Rust build. The
YOLO prototypes were built and measured (commit 18ac9a3) and removed (commit 80f324d).

### End to end on the bench (ms, best of 9)

| Section | FREEFLOW_NATIVE=0 | FREEFLOW_NATIVE=1 | Speedup |
|---|---|---|---|
| import voc (`plan_import`) | 362.2 | 204.4 | 1.8x |
| export voc (zip stream of 3000 images) | 240.8 | 100.8 | 2.4x |
| export coco | 231.5 | 180.7 | 1.3x |
| import coco / export yolo / import yolo (no native code path) | 243.8 / 96.1 / 198.6 | 259.8 / 98.0 / 199.8 | 1.0x (noise) |

The section speedups are below the unit speedups because the zip writing, image reads and `Archive` entry
handling around each unit stay Python. The boundary cost is included in every number above.

### Equivalence and safety

`backend/tests/unit/test_native_differential.py`: 241 tests, of which 163 hand-written edge files
(BOM, declarations, DOCTYPE and entity bombs, CDATA, namespaces, character references, bad numbers, invalid
UTF-8 and so on), an exhaustive sweep of every BMP character in class names and around numbers, 200,000 random
double bit patterns through the COCO and VOC number printers, and hypothesis generators (valid, mutated and
random-byte documents; random images and class lists). 5,000 examples per generator ran clean once. The
importer and exporter suites run unchanged in both modes through `tests/unit/conftest.py`. Panics unwind into
Python exceptions (no `panic=abort`); the crate has zero dependencies without the PyO3 layer and `unsafe` is
forbidden in its own code.

Not measured or not done: mutmut on `domain/native.py` (attempted, but mutmut's stats run fails in this
checkout before reaching any mutant because `tests/contract/test_snapshot.py` looks for `mutants/openapi.json`,
which `scripts/mutation.sh` does not copy; the dispatcher is therefore not excluded and not mutation-tested),
a Rust build on arm64 (the wheel is built per architecture by the Dockerfile; only x86_64 was built here).

## 2026-11-29: Python hot paths of import and version builds

Scope: Python only (the parsers in `importers.py`/`export.py` are being ported separately and were not touched). Driver: `perf/domain_bench.py` (database-free; sections `store`, `build`, `pipeline`; env knobs `REPEAT`, `N_POOL`, `PARTNER_CACHE_MB`, `PUT_LATENCY_MS`, `CONCURRENCY`) and `perf/bench.py` for the HTTP part (it now honours `FREEFLOW_TEST_PG_HOST`). Same WSL2 machine for before and after, 3 runs each, noise is about 25 %, so only the large differences below are claims. "Before" numbers were taken from the unchanged code (`perf-baseline`) interleaved with the new code.

### Measured
| # | Change | Workload | Before | After | Verdict |
|---|---|---|---|---|---|
| 1 | Import: bounded concurrent storage puts (`FREEFLOW_IMPORT_STORAGE_CONCURRENCY`, default 8) | 200 images, `MemoryStorage` sleeping 8 ms per put | 1.69 s (8.5 ms/image), 1.69 s, 1.71 s | 0.21 s (1.1 ms/image) x3; scales with the setting: 2 -> 0.85 s, 4 -> 0.42 s, 16 -> 0.11 s | 8x, kept. Real S3 round trips are shorter than 8 ms on a LAN, so expect less there; the loss is bounded by the latency, never worse than sequential |
| 1 | same, real MinIO of the compose stack (127.0.0.1, WSL2), `_store_archive_images` alone, 300 x 10 kB objects | concurrency 1: 2.05 / 3.45 / 4.09 s (7-14 ms per put) | concurrency 4: 0.91-1.15 s; 8: 1.31-1.38 s; 16: 1.29-1.32 s | 2-3x; it flattens at 4-8 because the single local MinIO is the limit. End to end through the API (300 small images, 3 imports each): 1 -> 3.5 s typical (1.7-3.6), 8 -> 2.6 s typical (1.8-3.9); the first import of each series is always faster for a reason not investigated |
| 2 | Albumentations pipelines composed once per spec and reseeded per call | build_outputs, 60 sources -> 172 outputs, 3 x 3 runs | median 2.62 s (2.30-3.03) | median 2.47 s (2.32-2.58) | about 6 %, inside the noise. Kept because it is deterministic work removed: `inspect.signature` calls 5158 -> 2257 (-56 %; the rest are Albumentations asking every transform for its init arguments on each call, library code), total Python calls 1.77 M -> 1.31 M (-26 %) under cProfile. The end-to-end gain is within the noise; the change is kept on the call-count and microbenchmark evidence |
| 2 | same, Albumentations only (no JPEG decode/encode), 300 calls on 640x480 -> 416x416 | `perf/domain_bench.py pipeline` | preprocess 2.11 ms/call, augment 0.92 ms/call | 1.82 ms/call, 0.68 ms/call | -14 % / -26 % per call, 3 runs each (ranges overlap partly: new 1.76-2.40 and 0.63-0.94) |
| 3 | Mosaic partners kept decoded and preprocessed (`FREEFLOW_VERSION_PARTNER_CACHE_BYTES`, 64 MiB) | same build, train set of 60 (31 MB of 416x416 partners, fits) | 2.25 s (2.25-2.76) | 1.12 s x3 | -50 %, kept |
| 3 | same, train set of 300 (156 MB, cache holds ~40 %) | 60 sources built | 2.56 s (2.43-2.63) | 1.99 s (1.97-2.08) | -22 % |
| 3 | same, train set of 3000 (1.5 GB, cache holds ~4 %) | 60 sources built | 2.25 s (2.16-2.30) | 2.43 s (2.35-2.57) | no gain; the +8 % is within noise but there is no benefit either |

What the cache numbers mean in practice: the win is proportional to the share of partner picks that hit, which is about `cache size / train set size` (picks are random per copy and must stay so: they are part of the seeded output). It helps small and medium datasets and also saves a database read and an S3 get per hit in the real worker (the bench has neither); for thousands of train images it is memory held for nothing, so the default of 64 MiB is deliberately small and `0` turns it off.

### What changed (no API or schema change, output bytes unchanged)
1. `api._store_archive_images`: the zip is still read in order by one thread, the puts run on up to N threads, and the reader never gets more than N images ahead of the puts (a test blocks all puts and checks exactly N reads happened). Row order and ids are unchanged (rows are inserted before the puts, keys are fixed per row). Duplicate skipping is untouched (it happens before). `S3Storage` raises the botocore pool to 32 connections (default 10) to match the setting's maximum.
2. All or nothing: any failed put, a corrupt entry or a failed commit now deletes the objects of the whole import. This was not the case before (a put failing at image k left k-1 orphan objects in the bucket); the new tests cover failed put (sequential and concurrent), failed commit and a failing cleanup that must not mask the original error. A client that disconnects mid-import still cancels only the awaiting task, the thread finishes its puts, and those objects would not be removed (unchanged behaviour, not addressed here).
3. `domain/augment.py`: `Compose` objects are cached per (pipeline spec, visibility threshold) in a 256-entry LRU. The spec is the serialized steps for augmentation (plus the image size only when a mosaic is involved), and for preprocessing the EXIF case, the resize config with the scaled size, and grayscale. Seeding stays per call: `set_random_seed(seed)` rebuilds the Compose's and every transform's generators exactly as `Compose(seed=...)` does, so a cached pipeline is bit-identical to a fresh one (`tests/unit/test_pipeline_cache.py` compares against a freshly composed pipeline for plain and mosaic copies over 20 seeds, call order, uncached mode (`PIPELINE_CACHE_SIZE=0`), eviction, and eight threads sharing one pipeline). A per-entry lock makes the reseed-and-run atomic. `needs_pixels` no longer builds Albumentations transforms just to learn whether the list is empty (it was called twice per source).
4. `domain/versions.PartnerCache` (per build, LRU by bytes, pixels set read-only so a stray write fails instead of corrupting the next copy), wired in by the worker. Each train source also seeds the cache with its own preprocessed pixels. Tests: cached vs uncached builds are byte-identical and call `load` less often (unit and worker level).

### Looked at and deliberately not changed
- Per-request fixed cost (item 4). First `perf/bench.py` (3 runs, p50 ms, range): `image_content` 7.2-7.7, `list_images` 9.1-10.9, `get_annotations_200` 8.7-9.6, which already shows a floor of 7 ms for a request that does almost nothing. Then measured in-process with a throwaway script (`ASGITransport`, local Postgres in Docker): `/healthz` 0.17 ms, `/api/auth/me` (JWT + one query) 4.4-4.7 ms, `GET /classes` (JWT + user + ownership + data, three queries) 6.3-7.0 ms. So about 1 ms per extra query and about 4 ms for the first one, which is `BEGIN` + `SELECT` + `ROLLBACK` round trips plus pool checkout; under cProfile half of the wall time is the event loop waiting on Postgres and the interpreter's own work is below 2 ms per request. JWT decode is negligible. The only safe saving is merging the ownership lookup into each endpoint's data query (about 1 ms of 6.5 ms, ~15 %) at the price of touching about 20 endpoints; caching users or tokens across requests is excluded for security. Not worth the risk; skipped.
- Albumentations internals after the cache: the remaining Python time is bbox filtering/clipping inside the library (`filter_bboxes`, `clip_bboxes`, `isclose`, about 0.3 s of 3.3 s under cProfile for 172 outputs) and the pixel work (Pillow decode, cv2 resize, encode), none of which is our code.
- `to_yolo_txt`, `assign_splits`, import planning and export (0.1-0.4 s for 3000 images, `perf/domain_bench.py`): not CPU problems at this size, and the parsers belong to the Rust port.
