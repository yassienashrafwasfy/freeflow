"""Per-unit timings (best of N) of the Rust-candidate paths, Python reference vs native.

Usage: python perf/native_bench.py [unit ...]      (N=5 repeats via BENCH_REPEAT)
Units: voc_document parse_voc to_voc to_coco end_to_end   (ported to Rust)
       yolo_boxes parse_yolo to_yolo parse_coco build_plan (Python only: see REPORT.md)

Database-free. A ported unit is timed with FREEFLOW_NATIVE forced to "0" (pure Python
reference) and "1" (Rust accelerator) in the same process, on the same inputs, so the
ratio includes the Python <-> Rust boundary. Outputs are compared for equality while
timing, so a fast but different answer fails loudly. The Python-only units print the
reference time that the decision table in REPORT.md quotes.
"""

from __future__ import annotations

import io
import os
import sys
import time
from collections.abc import Callable
from typing import Any

from freeflow.domain import dataset, export, importers
from freeflow.domain import native as native_mod
from freeflow.domain.archive import Archive, Limits

sys.path.insert(0, os.path.dirname(__file__))
import domain_bench as db

REPEAT = int(os.environ.get("BENCH_REPEAT", 5))
LIMITS = Limits(max_entries=100_000, max_unpacked_bytes=10**10)


def best(fn: Callable[[], Any]) -> tuple[float, Any]:
    result, times = None, []
    for _ in range(REPEAT):
        t = time.perf_counter()
        result = fn()
        times.append(time.perf_counter() - t)
    return min(times), result


def open_archive(fmt: str) -> Archive:
    return Archive(io.BytesIO(db._zip_cache[fmt]), LIMITS)


def plain(parsed: importers.ParsedDataset) -> object:
    return (
        parsed.classes,
        [
            (i.path, i.split, i.declared_size, i.source, [repr(b) for b in i.boxes])
            for i in parsed.images
        ],
    )


def report(name: str, py: float, rs: float | None, note: str = "") -> None:
    if rs is None:
        print(f"  {name:<14} python {py * 1000:8.1f} ms   (native unavailable)")
        return
    print(
        f"  {name:<14} python {py * 1000:8.1f} ms   rust {rs * 1000:8.1f} ms   "
        f"speedup {py / rs:5.2f}x  {note}"
    )


def both(
    name: str,
    make: Callable[[], Callable[[], Any]],
    key: Callable[[Any], Any],
    ported: bool = True,
) -> None:
    """Time ``make()()`` under FREEFLOW_NATIVE=0 and =1; the answers must match."""
    out: dict[str, tuple[float, Any]] = {}
    for mode in ("0", "1") if ported else ("0",):
        try:
            native_mod.configure(mode)
        except RuntimeError:  # no native module built
            native_mod.configure("0")
            report(name, out["0"][0], None)
            return
        out[mode] = best(make())
    native_mod.configure("auto")
    if not ported:
        print(f"  {name:<14} python {out['0'][0] * 1000:8.1f} ms   (not ported)")
        return
    assert key(out["0"][1]) == key(out["1"][1]), f"{name}: native output differs"
    report(name, out["0"][0], out["1"][0])


def unit_parse(fmt: str, ported: bool = True) -> None:
    def make() -> Callable[[], Any]:
        archive = open_archive(fmt)
        return lambda: importers.parse(fmt, archive, importers.Problems())  # type: ignore[arg-type]

    both(f"parse_{fmt}", make, plain, ported)


def unit_voc_document() -> None:
    """XML bytes -> annotation (boxes, size, filename), archive read excluded."""
    archive = open_archive("voc")
    blobs = [(e.path, archive.read(e.path)) for e in archive.files if e.ext == ".xml"]

    def make() -> Callable[[], Any]:
        def run() -> list[object]:
            problems = importers.Problems()
            out = []
            for path, data in blobs:
                doc = importers._voc_document(path, data, problems)
                assert doc is not None
                out.append((doc.named, doc.size(), doc.boxes(problems)))
            return out

        return run

    both("voc_document", make, lambda x: x)


def unit_yolo_boxes() -> None:
    """One label file -> boxes, archive read included (as the parser calls it)."""
    archive = open_archive("yolo")
    labels = [e for e in archive.files if e.ext == ".txt" and "labels" in e.path]
    names = list(db.CLASSES)

    def make() -> Callable[[], Any]:
        def run() -> list[object]:
            problems = importers.Problems()
            return [importers._yolo_boxes(archive, e, names, problems) for e in labels]

        return run

    both("yolo_boxes", make, lambda x: x, ported=False)


def unit_build_plan() -> None:
    parsed_by_fmt = {}
    for fmt in db.FORMATS:
        archive = open_archive(fmt)
        parsed_by_fmt[fmt] = (archive, importers.parse(fmt, archive, importers.Problems()))  # type: ignore[arg-type]

    def make() -> Callable[[], Any]:
        def run() -> list[object]:
            out = []
            for archive, parsed in parsed_by_fmt.values():
                plan = dataset.build_plan(archive, parsed, importers.Problems(), 10**7)
                out.append([(p.path, p.clamped, p.boxes) for p in plan.images])
            return out

        return run

    both("build_plan", make, lambda x: x, ported=False)


def unit_export() -> None:
    images, _ = db.dataset()
    annotated = [
        export.AnnotatedImage(i.file_name, i.width, i.height, i.annotations)
        for i in images
    ]
    both(
        "to_voc", lambda: lambda: [export.to_voc_xml(a) for a in annotated], lambda x: x
    )
    both(
        "to_yolo",
        lambda: lambda: [export.to_yolo_txt(a, db.CLASSES) for a in annotated],
        lambda x: x,
        ported=False,
    )
    both("to_coco", lambda: lambda: export.to_coco(annotated, db.CLASSES), lambda x: x)


def unit_end_to_end() -> None:
    """The user-visible sections: the zip export and plan_import, every format."""
    images, blobs = db.dataset()
    for fmt in db.FORMATS:

        def export_zip(fmt: str = fmt) -> Callable[[], Any]:
            def run() -> bytes:
                entries = export.version_entries(fmt, images, db.CLASSES)  # type: ignore[arg-type]
                return b"".join(export.stream_zip(entries, blobs.__getitem__))  # type: ignore[arg-type]

            return run

        both(f"export_{fmt}", export_zip, lambda x: x)

        def plan(fmt: str = fmt) -> Callable[[], Any]:
            archive = open_archive(fmt)
            return lambda: [
                (p.path, p.clamped, p.boxes)
                for p in dataset.plan_import(archive, fmt, 10**7).images  # type: ignore[arg-type]
            ]

        both(f"import_{fmt}", plan, lambda x: x)


UNITS: dict[str, Callable[[], None]] = {
    "voc_document": unit_voc_document,
    "yolo_boxes": unit_yolo_boxes,
    "parse_voc": lambda: unit_parse("voc"),
    "parse_yolo": lambda: unit_parse("yolo", ported=False),
    "parse_coco": lambda: unit_parse("coco", ported=False),
    "end_to_end": unit_end_to_end,
    "build_plan": unit_build_plan,
    "export": unit_export,
}

if __name__ == "__main__":
    db.make_zips()
    for unit in sys.argv[1:] or list(UNITS):
        UNITS[unit]()
