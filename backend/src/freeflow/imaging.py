"""Image probing and thumbnails (Pillow), shared by uploads, imports and workers.

Both functions are CPU-bound and blocking: call them from a worker thread. Every
failure to decode is an ``InvalidImageError`` so callers have one thing to catch, and
the pixel count is checked from the header *before* any pixel data is decoded
(decompression-bomb guard on top of Pillow's own limit).
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from hashlib import sha256

from PIL import Image, ImageOps, UnidentifiedImageError

# Formats the presigned-upload flow accepts (what browsers can draw), by the name
# Pillow reports. MPO is the multi-picture JPEG many phones write.
CANONICAL_FORMATS = {
    "png": "png",
    "jpeg": "jpeg",
    "mpo": "jpeg",
    "webp": "webp",
    "gif": "gif",
    "bmp": "bmp",
    "tiff": "tiff",
}
THUMBNAIL_CONTENT_TYPE = "image/webp"
_DECODE_ERRORS = (
    UnidentifiedImageError,
    Image.DecompressionBombError,
    OSError,
    SyntaxError,
    ValueError,
)


class InvalidImageError(Exception):
    """The bytes are not a decodable image within the configured limits."""


@dataclass(frozen=True, slots=True)
class ImageInfo:
    width: int
    height: int
    format: str  # lowercase Pillow name, e.g. "png", "mpo"
    sha256: str

    @property
    def content_type(self) -> str:
        return f"image/{CANONICAL_FORMATS.get(self.format, self.format)}"


def probe_image(data: bytes, max_pixels: int) -> ImageInfo:
    """Dimensions, format and SHA-256; ``verify()`` catches truncated/corrupt files."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            width, height = im.size
            if width * height > max_pixels:
                raise InvalidImageError(f"{width}x{height} exceeds {max_pixels} pixels")
            im.verify()
            fmt = (im.format or "").lower()
    except _DECODE_ERRORS as e:
        raise InvalidImageError(f"{type(e).__name__}: {e}") from None
    return ImageInfo(width, height, fmt, sha256(data).hexdigest())


def thumbnail_key(storage_key: str) -> str:
    """Deterministic object key of an image's thumbnail."""
    return f"{storage_key}.thumb.webp"


def make_thumbnail(data: bytes, edge: int, max_pixels: int) -> bytes:
    """WebP thumbnail whose longest side is at most ``edge`` pixels.

    JPEGs are decoded at a reduced scale (``draft``), so a 50 MP photo never
    materialises at full size; the EXIF rotation is applied like a browser would.
    """
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > max_pixels:
                raise InvalidImageError(
                    f"{im.width}x{im.height} exceeds {max_pixels} pixels"
                )
            im.draft("RGB", (edge * 2, edge * 2))  # no-op except for JPEG
            thumb = ImageOps.exif_transpose(im)
            thumb.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            alpha = "A" in thumb.mode or "transparency" in thumb.info
            if thumb.mode not in ("RGB", "RGBA"):
                thumb = thumb.convert("RGBA" if alpha else "RGB")
            out = io.BytesIO()
            thumb.save(out, "WEBP", quality=80)
    except _DECODE_ERRORS as e:
        raise InvalidImageError(f"{type(e).__name__}: {e}") from None
    return out.getvalue()
