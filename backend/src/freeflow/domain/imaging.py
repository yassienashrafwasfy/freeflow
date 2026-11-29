"""Decode and encode images for the version pipeline (Pillow <-> RGB uint8 arrays).

Pixels are never auto-rotated here: boxes are stored in the frame of the stored
pixels (``images.width/height``), and auto-orientation is a preprocessing step
that moves pixels and boxes together (see ``augment.exif_ops``).
"""

from __future__ import annotations

import io
import warnings

import numpy as np
from numpy.typing import NDArray
from PIL import Image

Pixels = NDArray[np.uint8]
_EXIF_ORIENTATION = 0x0112
_WHITE = (255, 255, 255)
JPEG_QUALITY = 95


class ImageRejectedError(ValueError):
    """The image cannot be processed (undecodable or over the pixel limit)."""


def _open(data: bytes) -> Image.Image:
    """Open lazily. Our own size check follows; Pillow's global bomb guard stays as is.

    (Setting ``Image.MAX_IMAGE_PIXELS`` here would leak into every other user of
    Pillow in the process, so the limit is enforced by the callers instead.)
    """
    with warnings.catch_warnings():  # Pillow's 1x-2x warning: we check the size next
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        return Image.open(io.BytesIO(data))


def decode(data: bytes, max_pixels: int) -> tuple[Pixels, int]:
    """RGB pixels and EXIF orientation (1 when absent); transparency goes on white."""
    try:
        with _open(data) as im:
            if im.size[0] * im.size[1] > max_pixels:
                raise ImageRejectedError(_too_big(im.size, max_pixels))
            return _rgb(im), _orientation(im)
    except ImageRejectedError:
        raise
    except Exception as e:  # Pillow raises many types for corrupt files
        raise ImageRejectedError(f"cannot decode image: {type(e).__name__}") from e


def peek(data: bytes, max_pixels: int) -> tuple[int, int, int]:
    """Width, height and EXIF orientation without decoding the pixels."""
    try:
        with _open(data) as im:
            if im.size[0] * im.size[1] > max_pixels:
                raise ImageRejectedError(_too_big(im.size, max_pixels))
            return im.size[0], im.size[1], _orientation(im)
    except ImageRejectedError:
        raise
    except Exception as e:
        raise ImageRejectedError(f"cannot decode image: {type(e).__name__}") from e


def _too_big(size: tuple[int, int], max_pixels: int) -> str:
    return f"image is {size[0]}x{size[1]}, over the {max_pixels} pixel limit"


def _orientation(im: Image.Image) -> int:
    value = int(im.getexif().get(_EXIF_ORIENTATION, 1) or 1)
    return value if 1 <= value <= 8 else 1


def _rgb(im: Image.Image) -> Pixels:
    has_alpha = im.mode in ("RGBA", "LA", "PA") or (
        im.mode == "P" and "transparency" in im.info
    )
    if has_alpha:
        rgba = im.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, _WHITE)
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return np.asarray(canvas, dtype=np.uint8).copy()
    return np.asarray(im.convert("RGB"), dtype=np.uint8).copy()


def encode(pixels: Pixels, content_type: str) -> tuple[bytes, str]:
    """JPEG stays JPEG (quality 95), everything else becomes PNG; both deterministic."""
    buf = io.BytesIO()
    image = Image.fromarray(pixels, "RGB")
    if content_type == "image/jpeg":
        image.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=False)
        return buf.getvalue(), "image/jpeg"
    image.save(buf, format="PNG", compress_level=6)
    return buf.getvalue(), "image/png"


def extension(content_type: str) -> str:
    return "jpg" if content_type == "image/jpeg" else "png"
