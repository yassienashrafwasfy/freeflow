"""Turn one frozen source image into the output images of a dataset version.

Pure and storage-free: bytes in, bytes out. The caller (the worker) supplies the
source bytes, and a loader for mosaic partners, and stores each yielded output
before asking for the next, so only one image's outputs are in memory at a time.

Rules (documented in docs/architecture.md):

* The original is always an output: byte-for-byte when preprocessing would not
  change it, otherwise preprocessed and re-encoded (JPEG stays JPEG, the rest PNG).
* Augmentation is for the train split only and yields ``copies_per_image`` extra
  images per train image. A copy that no step changed is retried with another
  seed a few times and skipped if it still equals the original.
* An augmented copy that ends up with no boxes is dropped when its source had
  boxes (it would teach "nothing here"); it is kept when the source had none.
* Everything random is seeded from ``(version seed, live image id, copy, attempt)``
  with SHA-256, never ``hash()``, so it is identical across processes and runs.
"""

from __future__ import annotations

import random
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from freeflow.domain.augment import (
    MOSAIC_PARTNERS,
    Box5,
    Sample,
    augment,
    needs_pixels,
    preprocess,
    same,
)
from freeflow.domain.imaging import decode, encode, extension, peek
from freeflow.domain.version_config import Mosaic, VersionConfig

MAX_ATTEMPTS = 4  # seeds tried for a copy that no step changed
MAX_FILENAME = 255


@dataclass(frozen=True, slots=True)
class SourceImage:
    """A frozen version source with its bytes."""

    id: int  # version_sources.id
    image_id: int  # id of the live image it was taken from (seeds derive from it)
    split: str
    filename: str
    content_type: str
    boxes: Sequence[Box5]
    data: bytes


@dataclass(frozen=True, slots=True)
class OutputImage:
    copy: int  # 0 = the original, 1.. = augmented copies
    origin: str  # original | augmented | mosaic
    filename: str
    content_type: str
    data: bytes
    width: int
    height: int
    boxes: list[Box5]
    augmentation: dict[str, Any] | None

    @property
    def sha256(self) -> str:
        return sha256(self.data).hexdigest()


def derive_seed(version_seed: int, *parts: object) -> int:
    """A 31-bit seed from the version seed and ``parts``, stable across processes."""
    text = ":".join(str(p) for p in (version_seed, *parts))
    return int.from_bytes(sha256(text.encode()).digest()[:4], "big") & 0x7FFFFFFF


def output_filename(filename: str, content_type: str, suffix: str = "") -> str:
    stem = filename.rpartition(".")[0] if "." in filename else filename
    ext = extension(content_type)
    room = MAX_FILENAME - len(suffix) - len(ext) - 1
    return f"{stem[: max(room, 1)]}{suffix}.{ext}"


def _rng(seed: int) -> random.Random:
    return random.Random(seed)  # noqa: S311 - reproducible sampling, not security


def pick_partners(
    pool: Sequence[int], own: int, version_seed: int, image_id: int, copy: int
) -> list[int]:
    """Three train sources to mosaic with (``[]`` if there is no other train image)."""
    others = [i for i in pool if i != own]
    if not others:
        return []
    rng = _rng(derive_seed(version_seed, image_id, copy, "partners"))
    if len(others) >= MOSAIC_PARTNERS:
        return rng.sample(others, MOSAIC_PARTNERS)
    return rng.choices(others, k=MOSAIC_PARTNERS)


def _prepared(
    image: SourceImage, config: VersionConfig, max_pixels: int
) -> tuple[Sample, bool]:
    """Preprocessed sample and whether its pixels changed (False: copy the bytes)."""
    pixels, orientation = decode(image.data, max_pixels)
    height, width = pixels.shape[:2]
    sample = Sample(pixels, image.boxes)
    pre = config.preprocessing
    changed = needs_pixels(pre, orientation, height, width)
    if changed:
        sample = preprocess(sample, pre, orientation, config.min_box_visibility)
    return sample, changed


class PartnerCache:
    """Decoded, preprocessed mosaic partners of ONE version build, bounded in bytes.

    Valid only within a build (one config): the key is the version source id. Least
    recently used entries are dropped to stay under ``max_bytes`` of pixels; ``0``
    disables it. Samples are shared between calls, so their pixels are made
    read-only: anything that tried to write into a partner would fail loudly instead
    of corrupting the next copy.
    """

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self._items: OrderedDict[int, Sample] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, source_id: int) -> Sample | None:
        with self._lock:
            sample = self._items.get(source_id)
            if sample is not None:
                self._items.move_to_end(source_id)
            return sample

    def put(self, source_id: int, sample: Sample) -> None:
        size = int(sample.pixels.nbytes)
        if size > self.max_bytes:
            return
        sample.pixels.flags.writeable = False
        with self._lock:
            if source_id in self._items:
                return
            self._items[source_id] = sample
            self._bytes += size
            while self._bytes > self.max_bytes:
                _, dropped = self._items.popitem(last=False)
                self._bytes -= int(dropped.pixels.nbytes)

    @property
    def size_bytes(self) -> int:
        return self._bytes


def build_outputs(
    source: SourceImage,
    config: VersionConfig,
    version_seed: int,
    train_pool: Sequence[int],
    load: Callable[[int], SourceImage],
    max_pixels: int,
    partner_cache: PartnerCache | None = None,
) -> Iterator[OutputImage]:
    """Yield the original, then each augmented copy, one at a time.

    ``partner_cache`` (one per build) keeps recently used mosaic partners decoded;
    it changes only how often ``load`` is called, never the bytes produced.
    """
    augmentation = config.augmentation if source.split == "train" else None
    pre = config.preprocessing
    if augmentation is None:
        width, height, orientation = peek(source.data, max_pixels)
        if not needs_pixels(pre, orientation, height, width):
            yield OutputImage(
                0, "original", source.filename, source.content_type, source.data,
                width, height, list(source.boxes), None,
            )  # fmt: skip
            return
    base, changed = _prepared(source, config, max_pixels)
    if changed:
        data, content_type = encode(base.pixels, source.content_type)
        name = output_filename(source.filename, content_type)
    else:
        data, content_type, name = source.data, source.content_type, source.filename
    height, width = base.pixels.shape[:2]
    yield OutputImage(
        0, "original", name, content_type, data, width, height, list(base.boxes), None
    )
    if augmentation is None:
        return

    mosaic = next((s for s in augmentation.steps if isinstance(s, Mosaic)), None)
    steps = [s for s in augmentation.steps if not isinstance(s, Mosaic)]
    kinds = [s.type for s in augmentation.steps]

    def partner(pid: int) -> Sample:
        cached = partner_cache.get(pid) if partner_cache is not None else None
        if cached is not None:
            return cached
        sample = _prepared(load(pid), config, max_pixels)[0]
        if partner_cache is not None:
            partner_cache.put(pid, sample)
        return sample

    if mosaic is not None and partner_cache is not None:
        # This image's own preprocessed pixels are what it will be as a partner later.
        partner_cache.put(source.id, base)
    for copy in range(1, augmentation.copies_per_image + 1):
        for attempt in range(MAX_ATTEMPTS):
            seed = derive_seed(version_seed, source.image_id, copy, attempt)
            partner_ids: list[int] = []
            if mosaic is not None and _rng(seed).random() < mosaic.probability:
                partner_ids = pick_partners(
                    train_pool, source.id, version_seed, source.image_id, copy
                )
            partners = [partner(pid) for pid in partner_ids]
            result = augment(base, steps, config.min_box_visibility, seed, partners)
            if not same(result, base):
                break
        else:
            continue  # no step ever changed the image: nothing new to add
        if source.boxes and not result.boxes:
            continue  # all boxes were lost: do not teach "nothing here"
        data, ctype = encode(result.pixels, source.content_type)
        out_h, out_w = result.pixels.shape[:2]
        yield OutputImage(
            copy,
            "mosaic" if partner_ids else "augmented",
            output_filename(source.filename, ctype, f"-aug{copy}"),
            ctype,
            data,
            out_w,
            out_h,
            list(result.boxes),
            {
                "copy": copy,
                "steps": kinds,
                "mosaic_with": partner_ids,  # version source ids
                "seed": seed,
            },
        )
