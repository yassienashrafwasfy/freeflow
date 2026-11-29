"""Type stub of the optional Rust extension in ``native/`` (see ``domain/native.py``).

Every function returns ``None`` to say "not handled: run the Python reference".
"""

from collections.abc import Sequence
from typing import Any

def voc_read(
    data: bytes,
) -> (
    tuple[
        bool, str, tuple[int, int] | None, list[tuple[str, float, float, float, float]]
    ]
    | None
): ...
def voc_write(image: Any) -> str | None: ...
def yolo_read(
    data: bytes, class_count: int
) -> list[tuple[int, int, float, float, float, float]] | None: ...
def yolo_text(image: Any, classes: Sequence[str]) -> str | None: ...
def coco_json(images: Sequence[Any], classes: Sequence[str]) -> str | None: ...
