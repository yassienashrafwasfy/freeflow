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
