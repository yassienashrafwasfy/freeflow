"""Decode/encode: transparency on white, formats, limits, determinism."""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from freeflow.domain.imaging import (
    ImageRejectedError,
    decode,
    encode,
    extension,
    peek,
)

LIMIT = 1_000_000


def png(mode: str, size: tuple[int, int] = (8, 6), color: object = None) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, format="PNG")  # type: ignore[arg-type]
    return buf.getvalue()


def test_rgb_decodes_to_the_same_pixels() -> None:
    pixels, orientation = decode(png("RGB", color=(1, 2, 3)), LIMIT)
    assert pixels.shape == (6, 8, 3) and orientation == 1
    assert tuple(pixels[0, 0]) == (1, 2, 3)


def test_transparent_pixels_become_white() -> None:
    pixels, _ = decode(png("RGBA", color=(255, 0, 0, 0)), LIMIT)
    assert tuple(pixels[0, 0]) == (255, 255, 255)
    pixels, _ = decode(png("RGBA", color=(255, 0, 0, 255)), LIMIT)
    assert tuple(pixels[0, 0]) == (255, 0, 0)


def test_other_modes_convert_to_rgb() -> None:
    assert decode(png("L", color=7), LIMIT)[0].shape == (6, 8, 3)
    assert decode(png("1"), LIMIT)[0].shape == (6, 8, 3)
    palette = io.BytesIO()
    Image.new("RGBA", (4, 4), (255, 0, 0, 0)).quantize().save(palette, format="PNG")
    assert tuple(decode(palette.getvalue(), LIMIT)[0][0, 0]) == (255, 255, 255)


def test_peek_reads_size_and_orientation_without_pixels() -> None:
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    Image.new("RGB", (9, 4)).save(buf, format="PNG", exif=exif)
    assert peek(buf.getvalue(), LIMIT) == (9, 4, 6)
    exif[0x0112] = 42  # out of range counts as "no rotation"
    buf = io.BytesIO()
    Image.new("RGB", (9, 4)).save(buf, format="PNG", exif=exif)
    assert peek(buf.getvalue(), LIMIT)[2] == 1


def test_oversized_and_corrupt_images_are_rejected() -> None:
    big = png("RGB", (100, 100))
    for fn in (decode, peek):
        with pytest.raises(ImageRejectedError, match="pixel limit"):
            fn(big, 9_999)
        with pytest.raises(ImageRejectedError, match="cannot decode"):
            fn(b"not an image", LIMIT)
        with pytest.raises(ImageRejectedError, match="cannot decode"):
            fn(big[:40], LIMIT)


def test_encode_picks_jpeg_or_png_and_is_deterministic() -> None:
    pixels = np.random.default_rng(1).integers(0, 255, (16, 16, 3), np.uint8)
    jpeg, ctype = encode(pixels, "image/jpeg")
    assert ctype == "image/jpeg" and jpeg[:2] == b"\xff\xd8"
    assert encode(pixels, "image/jpeg")[0] == jpeg
    for other in ("image/png", "image/webp", "image/bmp"):
        data, ctype = encode(pixels, other)
        assert ctype == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n"
        assert np.array_equal(decode(data, LIMIT)[0], pixels)  # PNG is lossless
    assert encode(pixels, "image/png")[0] == encode(pixels, "image/png")[0]


def test_extensions() -> None:
    assert extension("image/jpeg") == "jpg"
    assert extension("image/png") == "png"
