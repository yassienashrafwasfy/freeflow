"""FreeFlow domain workload: the pure-Python paths that run on every import, export, split and version build.

Usage: python workload.py [section ...]   sections: export import splits build (default: all)
Set PROFILE=1 for a cProfile table per section.
"""

from __future__ import annotations

import cProfile
import io
import os
import pstats
import random
import sys
import time

import numpy as np
from PIL import Image

from freeflow.domain.archive import Archive, Limits
from freeflow.domain.dataset import plan_import
from freeflow.domain.export import (
    AnnotatedImage,
    Annotation,
    VersionImage,
    stream_zip,
    to_coco,
    to_voc_xml,
    to_yolo_txt,
    version_entries,
)
from freeflow.domain.geometry import Box
from freeflow.domain.splits import SplitItem, assign_splits
from freeflow.domain.version_config import VersionConfig
from freeflow.domain.versions import PartnerCache, SourceImage, build_outputs
from freeflow.storage import MemoryStorage

N_IMAGES = int(os.environ.get("N_IMAGES", 3000))
CLASSES = [f"class{i}" for i in range(20)]
FORMATS = ("coco", "yolo", "voc")


def png(w: int, h: int) -> bytes:
    rng = np.random.default_rng(1)
    arr = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, "PNG")
    return buf.getvalue()


def jpeg(w: int, h: int, seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    base = (
        np.linspace(0, 255, w, dtype=np.uint8)[None, :, None].repeat(h, 0).repeat(3, 2)
    )
    arr = (base // 2 + rng.integers(0, 120, (h, w, 3), dtype=np.uint8)).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, "JPEG", quality=85)
    return buf.getvalue()


def dataset() -> tuple[list[VersionImage], dict[str, bytes]]:
    rng = random.Random(7)
    data = png(64, 48)
    images, blobs = [], {}
    for i in range(N_IMAGES):
        boxes = []
        for _ in range(rng.randint(3, 15)):
            w, h = rng.uniform(4, 30), rng.uniform(4, 30)
            boxes.append(
                Annotation(
                    rng.choice(CLASSES),
                    Box(rng.uniform(0, 64 - w), rng.uniform(0, 48 - h), w, h),
                )
            )
        key = f"k{i}"
        blobs[key] = data
        split = ("train", "val", "test")[0 if i % 10 < 7 else 1 if i % 10 < 9 else 2]
        images.append(VersionImage(split, f"img_{i:05d}.png", key, 64, 48, boxes))
    return images, blobs


_zip_cache: dict[str, bytes] = {}


def make_zips() -> None:
    if _zip_cache:
        return
    images, blobs = dataset()
    for fmt in FORMATS:
        _zip_cache[fmt] = b"".join(stream_zip(version_entries(fmt, images, CLASSES), blobs.__getitem__))  # type: ignore[arg-type]


def section_export() -> None:
    images, blobs = dataset()
    for fmt in FORMATS:
        t = time.perf_counter()
        out = b"".join(stream_zip(version_entries(fmt, images, CLASSES), blobs.__getitem__))  # type: ignore[arg-type]
        print(
            f"  export {fmt}: {time.perf_counter() - t:6.2f}s  {len(out) / 1e6:.1f} MB zip, {len(images)} images"
        )
    annotated = [
        AnnotatedImage(i.file_name, i.width, i.height, i.annotations) for i in images
    ]
    t = time.perf_counter()
    to_coco(annotated, CLASSES)
    print(f"  to_coco only: {time.perf_counter() - t:6.2f}s")
    t = time.perf_counter()
    [to_yolo_txt(a, CLASSES) for a in annotated]
    print(f"  to_yolo_txt x{len(annotated)}: {time.perf_counter() - t:6.2f}s")
    t = time.perf_counter()
    [to_voc_xml(a) for a in annotated]
    print(f"  to_voc_xml x{len(annotated)}: {time.perf_counter() - t:6.2f}s")


def section_import() -> None:
    make_zips()
    for fmt in FORMATS:
        raw = _zip_cache[fmt]
        t = time.perf_counter()
        archive = Archive(
            io.BytesIO(raw), Limits(max_entries=100_000, max_unpacked_bytes=10**10)
        )
        t_open = time.perf_counter() - t
        t = time.perf_counter()
        plan = plan_import(archive, fmt, max_boxes=10**7)  # type: ignore[arg-type]
        t_plan = time.perf_counter() - t
        print(
            f"  import {fmt}: open {t_open:5.2f}s  plan {t_plan:6.2f}s  -> {len(plan.images)} images"
        )


def section_splits() -> None:
    rng = random.Random(3)
    for n in (20_000, 200_000):
        items = [SplitItem(i, None, rng.choice([None, *range(20)])) for i in range(n)]
        t = time.perf_counter()
        assign_splits(items, (0.7, 0.2, 0.1), seed=1)
        print(f"  assign_splits n={n}: {time.perf_counter() - t:6.2f}s")


def section_build() -> None:
    cfg = VersionConfig.model_validate(
        {
            "name": "bench",
            "preprocessing": {
                "resize": {"mode": "stretch", "width": 416, "height": 416}
            },
            "augmentation": {
                "copies_per_image": 2,
                "steps": [
                    {"type": "horizontal_flip", "probability": 0.5},
                    {"type": "rotation", "max_degrees": 15, "probability": 0.5},
                    {"type": "brightness", "limit": 0.2, "probability": 0.5},
                    {"type": "mosaic", "probability": 0.5},
                ],
            },
        }
    )
    rng = random.Random(5)
    n = int(os.environ.get("N_BUILD", 60))
    shared = [jpeg(640, 480, s) for s in range(8)]
    sources = {}
    for i in range(n):
        boxes = [
            (
                rng.randrange(20),
                rng.uniform(0, 500),
                rng.uniform(0, 380),
                rng.uniform(20, 120),
                rng.uniform(20, 100),
            )
            for _ in range(rng.randint(2, 10))
        ]
        sources[i] = SourceImage(
            i, i, "train", f"p{i}.jpg", "image/jpeg", boxes, shared[i % 8]
        )
    pool = list(sources)
    # N_POOL > N_BUILD: the mosaic partners come from a bigger train set than the
    # sources built here (the common case: a cache of a few MB cannot hold it all).
    n_pool = int(os.environ.get("N_POOL", n))
    for i in range(n, n_pool):
        sources[i] = SourceImage(
            i, i, "train", f"p{i}.jpg", "image/jpeg", [(0, 5, 5, 50, 50)], shared[i % 8]
        )
    pool = list(sources)
    cache_mb = int(os.environ.get("PARTNER_CACHE_MB", 0))
    cache = PartnerCache(cache_mb * 1024**2) if cache_mb else None
    t = time.perf_counter()
    outs = 0
    for s in list(sources.values())[:n]:
        for _ in build_outputs(
            s, cfg, 42, pool, sources.__getitem__, 25_000_000, cache
        ):
            outs += 1
    dt = time.perf_counter() - t
    print(
        f"  build_outputs: {n} sources (pool {len(pool)}, partner cache {cache_mb} MB)"
        f" -> {outs} outputs in {dt:6.2f}s ({dt / outs * 1000:.0f} ms/output)"
    )


def section_pipeline() -> None:
    """Albumentations calls alone (no JPEG decode/encode): preprocess + augment, 1 MP."""
    from freeflow.domain.augment import Sample, augment, preprocess
    from freeflow.domain.version_config import Preprocessing

    pre = Preprocessing.model_validate(
        {"resize": {"mode": "stretch", "width": 416, "height": 416}}
    )
    cfg = VersionConfig.model_validate(
        {
            "name": "bench",
            "augmentation": {
                "copies_per_image": 1,
                "steps": [
                    {"type": "horizontal_flip", "probability": 0.5},
                    {"type": "rotation", "max_degrees": 15, "probability": 0.5},
                    {"type": "brightness", "limit": 0.2, "probability": 0.5},
                ],
            },
        }
    )
    assert cfg.augmentation is not None
    rng = np.random.default_rng(3)
    pixels = rng.integers(0, 255, (480, 640, 3), dtype=np.uint8)
    boxes = [(i % 5, 10.0 + i, 20.0 + i, 80.0, 60.0) for i in range(8)]
    n = int(os.environ.get("N_CALLS", 300))
    t = time.perf_counter()
    for _ in range(n):
        small = preprocess(Sample(pixels, boxes), pre, 1, 0.3)
    dt = time.perf_counter() - t
    print(f"  preprocess x{n}: {dt:6.2f}s ({dt / n * 1000:.2f} ms/call)")
    t = time.perf_counter()
    for seed in range(n):
        augment(small, cfg.augmentation.steps, 0.3, seed)
    dt = time.perf_counter() - t
    print(f"  augment x{n}:    {dt:6.2f}s ({dt / n * 1000:.2f} ms/call)")


class LatencyStorage(MemoryStorage):
    """In-memory storage that sleeps per put, like a network round trip to S3."""

    def put(self, key: str, data: bytes, content_type: str) -> None:
        time.sleep(float(os.environ.get("PUT_LATENCY_MS", 8)) / 1000)
        super().put(key, data, content_type)


def section_store() -> None:
    """Copy the images of an import zip to storage (the write phase of an import)."""
    import inspect
    import zipfile

    from freeflow import api

    n = int(os.environ.get("N_STORE", 200))
    data = png(64, 48)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for i in range(n):
            z.writestr(f"images/{i}.png", data)
    archive = Archive(io.BytesIO(buf.getvalue()), Limits(10**6, 10**10))
    items = [(f"images/{i}.png", f"k/{i}", "image/png") for i in range(n)]
    concurrency = [int(c) for c in os.environ.get("CONCURRENCY", "1,8").split(",")]
    for c in concurrency:
        storage = LatencyStorage()
        args = (archive, storage, items)
        if "concurrency" in inspect.signature(api._store_archive_images).parameters:
            args = (*args, c)
        t = time.perf_counter()
        api._store_archive_images(*args)  # type: ignore[arg-type]
        dt = time.perf_counter() - t
        print(
            f"  store {n} images, concurrency {c}: {dt:6.2f}s ({dt / n * 1000:.1f} ms/image)"
        )
        assert len(storage.keys()) == n


SECTIONS = {
    "store": section_store,
    "export": section_export,
    "import": section_import,
    "splits": section_splits,
    "build": section_build,
    "pipeline": section_pipeline,
}

if __name__ == "__main__":
    wanted = sys.argv[1:] or list(SECTIONS)
    for name in wanted:
        print(f"[{name}]")
        if os.environ.get("PROFILE"):
            prof = cProfile.Profile()
            prof.runcall(SECTIONS[name])
            pstats.Stats(prof).sort_stats("tottime").print_stats(14)
        else:
            for _ in range(int(os.environ.get("REPEAT", 1))):
                SECTIONS[name]()
