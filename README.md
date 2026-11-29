<div align="center">

<img src="docs/assets/logo.png" alt="freeflow" width="520">

**Label images, version your datasets, export to COCO / YOLO / VOC. Self-hosted, in Docker, with receipts.**

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)](backend/pyproject.toml)
[![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)](backend/openapi.json)
[![PostgreSQL](https://img.shields.io/badge/state-PostgreSQL_16-4169E1?logo=postgresql&logoColor=white)](docs/db-design.md)
[![MinIO](https://img.shields.io/badge/images-MinIO_(S3)-C72E49?logo=minio&logoColor=white)](docs/architecture.md)
[![React](https://img.shields.io/badge/UI-React_+_TypeScript-61DAFB?logo=react&logoColor=black)](frontend)
[![Rust](https://img.shields.io/badge/accelerator-Rust_(PyO3)-DEA584?logo=rust&logoColor=black)](#rust-accelerator)
[![Docker](https://img.shields.io/badge/runs_in-Docker-2496ED?logo=docker&logoColor=white)](docker-compose.yml)

</div>

---

## Table of contents

[Why FreeFlow](#why-freeflow) · [What it does](#what-it-does) · [Status](#status) · [How it works](#how-it-works) · [Quick start](#quick-start) · [API](#api) · [Rust accelerator](#rust-accelerator) · [Quality gates](#quality-gates) · [Roadmap: cloud training](#roadmap-cloud-training-on-kaggle-2xt4-and-colab) · [Docs](#docs) · [Contributing](#contributing) · [License](#license)

## Why FreeFlow

Building a detection dataset usually means a hosted labeling tool you do not control, a folder of exports nobody can
reproduce, or both. FreeFlow keeps the whole loop on your machine.

| Problem | What FreeFlow does about it |
|---|---|
| Your images live in someone else's cloud | Images sit in **MinIO** (S3-compatible) behind presigned URLs, with thumbnails; the API never streams image bytes |
| You already have a labeled dataset elsewhere | **Import** COCO, YOLO or Pascal VOC zips. All-or-nothing, with a full problem list (file and line) when something is wrong |
| An export can not be reproduced a month later | A **dataset version** is a frozen snapshot of images, boxes, split and transforms. Exporting a version gives byte-identical zips |
| Train/val/test leakage and class imbalance | Splits are stored per image, filled by ratio with a seeded, class-stratified shuffle, and frozen into the version |
| Long image jobs freeze the API | Version builds run in a separate, hardened **worker** service fed by a Postgres job queue |

## What it does

* **Labeling:** project, classes, bounding boxes on a canvas editor.
* **Import:** COCO / YOLO / VOC zips; skips duplicates by SHA-256, creates missing classes, clamps boxes that stick out of the image by a hair and rejects the rest.
* **Storage:** MinIO with presigned upload and download URLs, duplicate detection and background thumbnails.
* **Splits:** `train` / `val` / `test` per image: one at a time, in bulk, or seeded from the folders of an imported dataset.
* **Versions:** preprocessing (resize *stretch / fit-pad / fit-crop*, EXIF auto-orient, grayscale) and augmentation on the train split only (flip, rotation, brightness, mosaic), with boxes transformed by Albumentations. Seeds are recorded, so a version always rebuilds to the same bytes.
* **Export:** `GET /api/versions/{id}/export?format=coco|yolo|voc` streams a zip with `train/`, `valid/` and `test/` folders. The project-level export stays as a quick, non-reproducible export.
* **Operations:** Alembic migrations on start, health checks, a monitoring matrix with runbooks, hardened containers (non-root, read-only filesystem, dropped capabilities, resource limits).

## Status

Early and moving. Be honest about what is and is not there:

| Area | State |
|---|---|
| Backend: auth, projects, classes, boxes, import, object storage, splits, versions, worker, export | Built and tested |
| Rust accelerator (optional): VOC read and write, COCO export | Built and tested. Used when the module is installed, switch off with `FREEFLOW_NATIVE=0`. YOLO read and write measured under 2x and stay Python; COCO import and the `build_plan` box loop were judged not worth it from the profile and were not prototyped |
| UI: login, projects, classes, bulk upload, canvas labeler | Built and tested (275 frontend tests, 100% coverage) |
| UI: import dialog, versions page, split badges / bulk assign / filter in an image grid | **Not built yet.** The API is ready; today you use it over HTTP |
| Cloud training backend (Kaggle 2xT4, Colab) | **Planned**, see [the roadmap](#roadmap-cloud-training-on-kaggle-2xt4-and-colab) |
| MinIO behind an edge proxy with TLS | Planned. Today MinIO is published on `127.0.0.1:9000` for presigned URLs |
| CI workflow | Not set up yet. Every gate runs locally through `scripts/check-all.sh` |

## How it works

```
 browser ──▶ app (FastAPI) ──▶ Postgres   users · projects · images · boxes · versions · job queue
    │            │  ▲
    │            │  └── in-process worker   thumbnails, upload cleanup
    │            ▼
    └─presigned─▶ MinIO (S3)   originals · thumbnails · version images
                   ▲
          worker (separate container, same image)   builds versions: preprocess, augment, write to S3
```

1. Upload images (multipart, or presigned PUT straight to MinIO) or import a dataset zip.
2. Draw boxes, or let the import bring them in. Assign splits manually or leave them to the ratio fill.
3. `POST /api/projects/{id}/versions` freezes classes, boxes and splits in one snapshot and returns `202`.
4. The worker claims the job (`FOR UPDATE SKIP LOCKED`), renders the images one at a time, and reports progress. It survives a restart and resumes from the last committed batch.
5. When the version is `ready`, export it as COCO, YOLO or VOC.

Details: [`docs/architecture.md`](docs/architecture.md).

## Quick start

Needs Docker, [uv](https://docs.astral.sh/uv/) and Node 20+.

```bash
git clone https://github.com/yassienashrafwasfy/freeflow && cd freeflow
scripts/setup.sh          # uv sync, npm ci, pre-commit, .env with random secrets, dev DB + migrations
scripts/stack-up.sh       # build and start app + worker + Postgres + MinIO   (app on 127.0.0.1:8000)
scripts/health.sh         # container health + GET /healthz
```

Run the real end-to-end smoke test (upload, import, version build by the worker, export, teardown):

```bash
scripts/stack-smoke.sh
```

Develop against a local database instead of the full stack:

```bash
scripts/dev-up.sh && scripts/check-all.sh
```

All scripts are documented in [`scripts/README.md`](scripts/README.md).

## API

Interactive contract: [`backend/openapi.json`](backend/openapi.json). Core routes:

| Group | Routes |
|---|---|
| Auth | `POST /api/auth/register` · `POST /api/auth/login` · `GET /api/auth/me` |
| Projects | `GET/POST /api/projects` · `GET/POST /api/projects/{id}/classes` · `DELETE /api/projects/{id}/classes/{class_id}` |
| Images | `GET/POST /api/projects/{id}/images` · `POST /api/projects/{id}/uploads` + `/uploads/complete` (presigned) · `GET /api/images/{id}/url` |
| Annotations | `GET/PUT /api/images/{id}/annotations` |
| Import / quick export | `POST /api/projects/{id}/import?format=coco\|yolo\|voc` · `GET /api/projects/{id}/export` |
| Splits | `GET/PUT /api/projects/{id}/splits` · `PUT /api/images/{id}/split` |
| Versions | `POST/GET /api/projects/{id}/versions` · `GET/DELETE /api/versions/{id}` · `GET /api/versions/{id}/images` · `GET /api/versions/{id}/export?format=…` |

## Rust accelerator

Three hot, CPU-bound loops have an optional Rust implementation in [`native/`](native/) (PyO3, built with
maturin): reading a Pascal VOC annotation file, writing one, and writing the COCO JSON of an export. Each was
ported only after it measured at least 2x faster end to end, with the Python/Rust boundary included, and made up
at least about 5 % of its section. The units that did not stay in Python: YOLO read and write measured under 2x,
while COCO import and the box loop in `build_plan` were ruled out by their profile (estimated, not prototyped). The measurements, including those that were rejected, are in
[`backend/perf/REPORT.md`](backend/perf/REPORT.md).

### What moved to Rust, and how much faster it is

Measured with `backend/perf/domain_bench.py` and `backend/perf/native_bench.py`: 3,000 images of about 9 boxes each,
best of 9 runs, Python/Rust boundary included, outputs compared for equality while timing.

| Function | Python | Rust | Saved | Speedup |
|---|---:|---:|---:|---:|
| VOC read (XML document to boxes) | 179.1 ms | 37.6 ms | 141.5 ms | **4.8x** |
| VOC write (`to_voc_xml`, 3,000 files) | 134.2 ms | 10.3 ms | 123.9 ms | **13.0x** |
| COCO write (`to_coco`) | 67.9 ms | 16.9 ms | 51.0 ms | **4.0x** |

What a user sees, per request, around those functions (zip reading and writing, image reads and Pillow stay Python):

| Operation (3,000 images) | Pure Python | With Rust | Saved | Speedup |
|---|---:|---:|---:|---:|
| Import a VOC zip (parse + plan) | 362.2 ms | 204.4 ms | 157.8 ms | **1.8x** |
| Export VOC (zip stream) | 240.8 ms | 100.8 ms | 140.0 ms | **2.4x** |
| Export COCO | 231.5 ms | 180.7 ms | 50.8 ms | **1.3x** |
| Import COCO / import YOLO / export YOLO | unchanged | unchanged | - | 1.0x |

Measured and left in Python because they missed the 2x bar: YOLO label read (73.7 ms vs about 50 ms, 1.3-1.5x) and YOLO
write (23.3 ms vs about 11-17 ms, 1.4-2.1x). The Rust figures for those two come from a prototype that was removed.

### Faster without Rust

The measured bottlenecks that were I/O or repeated setup, not CPU-bound Python, were fixed in Python:

| Change | Before | After | Speedup |
|---|---:|---:|---:|
| Import writes to object storage 8 at a time, 200 images against a store with 8 ms per put (`FREEFLOW_IMPORT_STORAGE_CONCURRENCY`) | 1,690 ms | 210 ms | **8x** |
| Same, real MinIO, 300 objects of 10 kB | 2,050-4,090 ms | 910-1,150 ms | **2-3x** |
| Mosaic partner cache, version build with a 60-image train set (`FREEFLOW_VERSION_PARTNER_CACHE_BYTES`) | 2,250 ms | 1,120 ms | **2.0x** |
| Albumentations pipeline reuse, per call (preprocess / augment) | 2.11 / 0.92 ms | 1.82 / 0.68 ms | 1.2x / 1.4x |

Timings are from one WSL2 machine with about 25 % noise, so read them as orders of magnitude. The pipeline reuse is
about 6 % of a whole version build, which is inside the noise. Version builds are dominated by Pillow decode and
OpenCV resize, which already run in C, so Rust would not help there.

### How it is built

* **Python is the reference.** The pure-Python code is still there and still what runs when the module is missing or
  declines an input. Rust only answers for input it can prove valid, so error messages and the order of reported
  problems always come from the Python path. The output is identical, and a differential and property test suite
  (hand-written, exhaustive over characters, hypothesis-generated, hostile files included) checks that.
* **`FREEFLOW_NATIVE=auto|0|1`.** `auto` (default) uses the module if it is installed, `0` never does, `1` refuses to
  start without it. The importer and exporter suites run in both modes.
* **Hostile input.** The XML reader accepts a strict subset only: no DOCTYPE or entities, no CDATA or processing
  instructions, no namespaces, depth and element count are capped. `unsafe` is not allowed in the crate.
* **Without Rust.** `scripts/setup.sh` builds the module only when `cargo` is installed. Without it everything runs
  on pure Python and the tests that need the module are skipped.
* **In the image.** The Dockerfile builds one `abi3` wheel in a separate stage and installs only that wheel into the
  runtime virtualenv: no compiler in the runtime image, and the same hardening (non-root, read-only filesystem, no new
  privileges). It adds about 0.25 MB to the image.

Build it yourself with `scripts/build-native.sh`; `scripts/native-check.sh` runs the Rust gate (fmt, clippy, tests,
no `unsafe`).

## Quality gates

`scripts/check-all.sh` runs eight gates: black, ruff, mypy, the Rust gate (cargo fmt, clippy, tests, no `unsafe`; skipped
when cargo is not installed), pytest, the frontend check (eslint with zero warnings, strict TypeScript, vitest), the
OpenAPI contract, and generated-docs freshness.

* **1,246 backend tests** (the importer and exporter suites run once per implementation), 99.95% coverage (98% required), including Gherkin scenarios traced to numbered requirements.
* **275 frontend tests** at 100% coverage.
* Round-trip tests: export, re-import and compare, for all three formats.
* Schemathesis fuzzing of the API contract; mutation testing with mutmut and Stryker (`scripts/mutation.sh`, slow).
* `scripts/scan.sh`: hadolint, gitleaks, trivy, dockle.

## Roadmap: cloud training on Kaggle 2xT4 and Colab

**Planned, not built yet.** The goal is that a ready dataset version can train a detector without a local GPU.
The backend would hand a version to a training runner and bring the weights back, driving the two free GPU
platforms through their official command-line tools:

| Runner | Hardware | Driven by | Flow |
|---|---|---|---|
| **Kaggle** | 2 x NVIDIA T4 | [`kaggle` CLI](https://github.com/Kaggle/kaggle-cli) | `kaggle kernels push` a notebook whose `kernel-metadata.json` enables the GPU accelerator, poll `kaggle kernels status`, collect weights and metrics with `kaggle kernels output` |
| **Colab** | GPU runtime | [`colab` CLI](https://github.com/googlecolab/google-colab-cli) | `colab new --gpu …`, `colab install`, `colab exec -f train.py`, `colab download` the weights, `colab stop` |

Intended shape:

1. `POST /api/versions/{id}/train` with a runner (`kaggle` or `colab`) and training options.
2. A training job goes into the same Postgres queue; the worker prepares the version export and drives the CLI.
3. Progress and logs are stored on the job; weights and metrics land in MinIO next to the version.

Open points to settle while building it: how credentials for each platform are stored (they must never be written
to logs or images), the exact accelerator string that selects two T4s in Kaggle's metadata, and the platforms' own
session limits and terms of use for automated runs.

## Docs

[`docs/architecture.md`](docs/architecture.md) · [`docs/db-design.md`](docs/db-design.md) ·
[`docs/requirements.yml`](docs/requirements.yml) and [`docs/traceability-matrix.md`](docs/traceability-matrix.md) ·
[`docs/monitoring-matrix.md`](docs/monitoring-matrix.md) (runbooks) · [`docs/bdd-diagram.md`](docs/bdd-diagram.md) ·
[`scripts/README.md`](scripts/README.md). Generated files are rebuilt with `scripts/gen-docs.sh`; do not edit them by hand.

## Contributing

Issues and PRs are welcome. Run `scripts/setup.sh` once, then `scripts/check-all.sh` before you push (the pre-commit
hook runs the fast checks). A new behavior needs a numbered requirement in `docs/requirements.yml` and a Gherkin
scenario; `scripts/gen-docs.sh --check` fails otherwise.

## License

[Apache License 2.0](LICENSE).
