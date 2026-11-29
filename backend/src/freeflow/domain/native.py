"""Optional Rust accelerator (``freeflow_native``) behind a thin dispatcher.

The pure-Python code in ``importers.py`` and ``export.py`` is the reference
implementation and the fallback. Every function here returns ``None`` when the native
module is unavailable, switched off, or declines the input, and the caller then runs
the Python original, which produces the exact same result and the exact same error
text. The native side only ever handles input it can prove valid.

``FREEFLOW_NATIVE`` selects the mode: ``auto`` (default) uses the module when it can be
imported, ``0`` never uses it, ``1`` requires it (the process fails to start without).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from types import ModuleType
from typing import Any

try:
    import freeflow_native as _module

    _impl: ModuleType | None = _module
except ImportError:  # no wheel built: pure Python
    _impl = None

_MODES = ("0", "1", "auto")
_active = False

# (is_annotation, filename, (width, height) | None, [(class, x, y, w, h), ...])
VocRead = tuple[
    bool, str, tuple[int, int] | None, list[tuple[str, float, float, float, float]]
]

# (line number, class index, x, y, w, h): top-left box in [0, 1] units
YoloBox = tuple[int, int, float, float, float, float]


def configure(mode: str | None = None) -> None:
    """Pick the mode: ``0`` Python only, ``1`` native required, ``auto`` if present."""
    global _active
    chosen = os.environ.get("FREEFLOW_NATIVE", "auto") if mode is None else mode
    chosen = chosen.strip().lower()
    if chosen not in _MODES:
        raise ValueError(
            f"FREEFLOW_NATIVE must be one of {', '.join(_MODES)}, not {chosen!r}"
        )
    if chosen == "1" and _impl is None:
        raise RuntimeError(
            "FREEFLOW_NATIVE=1 but the freeflow_native module is not installed"
        )
    _active = chosen != "0" and _impl is not None


def enabled() -> bool:
    return _active


def voc_read(data: bytes) -> VocRead | None:
    """One Pascal VOC annotation file, or ``None`` when Python must read it."""
    if not _active or _impl is None:
        return None
    result: VocRead | None = _impl.voc_read(data)
    return result


def yolo_read(data: bytes, class_count: int) -> list[YoloBox] | None:
    """The boxes of one YOLO label file, or ``None`` when Python must read it."""
    if not _active or _impl is None:
        return None
    result: list[YoloBox] | None = _impl.yolo_read(data, class_count)
    return result


def voc_write(image: Any) -> str | None:
    """The VOC XML of an ``AnnotatedImage``, or ``None`` when Python must write it."""
    if not _active or _impl is None:
        return None
    result: str | None = _impl.voc_write(image)
    return result


def yolo_text(image: Any, classes: Sequence[str]) -> str | None:
    """The YOLO label text of an ``AnnotatedImage``, or ``None`` for Python."""
    if not _active or _impl is None:
        return None
    result: str | None = _impl.yolo_text(image, classes)
    return result


def coco_json(images: Sequence[Any], classes: Sequence[str]) -> str | None:
    """The COCO JSON of ``AnnotatedImage`` objects, or ``None`` for Python."""
    if not _active or _impl is None:
        return None
    result: str | None = _impl.coco_json(images, classes)
    return result


configure()
