"""probe_image / make_thumbnail: validation, bounded size, odd modes, hostile input."""

from __future__ import annotations

import io
from hashlib import sha256

import pytest
from PIL import Image

from freeflow.imaging import (
    THUMBNAIL_CONTENT_TYPE,
    ImageInfo,
    InvalidImageError,
    make_thumbnail,
    probe_image,
    thumbnail_key,
)
from tests.conftest import image_bytes, png_bytes

LIMIT = 100_000_000


def test_probe_reads_dimensions_format_and_hash() -> None:
    data = png_bytes(30, 20)
    info = probe_image(data, LIMIT)
    assert info == ImageInfo(30, 20, "png", sha256(data).hexdigest())
    assert info.content_type == "image/png"


def test_mpo_is_reported_as_jpeg() -> None:
    assert ImageInfo(1, 1, "mpo", "x").content_type == "image/jpeg"
    assert ImageInfo(1, 1, "ico", "x").content_type == "image/ico"


@pytest.mark.parametrize(
    "data",
    [b"", b"not an image", png_bytes()[:-30], png_bytes()[:40]],
    ids=["empty", "text", "truncated-tail", "truncated-header"],
)
def test_probe_rejects_unreadable_bytes(data: bytes) -> None:
    with pytest.raises(InvalidImageError):
        probe_image(data, LIMIT)


def test_probe_rejects_too_many_pixels_from_the_header() -> None:
    with pytest.raises(InvalidImageError, match="exceeds"):
        probe_image(png_bytes(100, 100), 9_999)
    probe_image(png_bytes(100, 100), 10_000)  # exactly at the limit is fine


def test_probe_turns_pillows_bomb_error_into_invalid_image() -> None:
    old = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = 10
    try:
        with pytest.raises(InvalidImageError, match="DecompressionBomb"):
            probe_image(png_bytes(100, 100), LIMIT)
    finally:
        Image.MAX_IMAGE_PIXELS = old


def _decode(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    im.load()
    return im


@pytest.mark.parametrize(
    ("size", "expected"),
    [((1000, 500), (256, 128)), ((500, 1000), (128, 256)), ((40, 30), (40, 30))],
)
def test_thumbnail_is_webp_and_bounded_but_never_enlarged(
    size: tuple[int, int], expected: tuple[int, int]
) -> None:
    thumb = _decode(make_thumbnail(png_bytes(*size), 256, LIMIT))
    assert thumb.format == "WEBP"
    assert thumb.size == expected


def test_thumbnail_content_type_and_key() -> None:
    assert THUMBNAIL_CONTENT_TYPE == "image/webp"
    assert thumbnail_key("projects/1/images/abc") == "projects/1/images/abc.thumb.webp"


@pytest.mark.parametrize(
    ("mode", "color", "fmt"),
    [
        ("L", 128, "PNG"),
        ("LA", (128, 50), "PNG"),
        ("RGBA", (1, 2, 3, 4), "PNG"),
        ("P", 3, "PNG"),
        ("1", 1, "PNG"),
        ("CMYK", (0, 0, 0, 0), "JPEG"),
        ("I;16", 1000, "PNG"),
    ],
)
def test_thumbnail_handles_every_pixel_mode(mode: str, color: object, fmt: str) -> None:
    thumb = _decode(
        make_thumbnail(image_bytes(fmt, (600, 300), mode, color), 256, LIMIT)
    )
    assert max(thumb.size) == 256


def test_thumbnail_keeps_transparency() -> None:
    data = image_bytes("PNG", (50, 50), "RGBA", (255, 0, 0, 0))
    assert _decode(make_thumbnail(data, 256, LIMIT)).mode == "RGBA"


def test_jpeg_is_decoded_at_reduced_scale() -> None:
    thumb = _decode(make_thumbnail(image_bytes("JPEG", (4000, 3000)), 256, LIMIT))
    assert thumb.size == (256, 192)


def test_exif_rotation_is_applied_like_a_browser_would() -> None:
    im = Image.new("RGB", (400, 200), "white")
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees clockwise to display
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif)
    assert _decode(make_thumbnail(buf.getvalue(), 256, LIMIT)).size == (128, 256)


@pytest.mark.parametrize(
    "data", [b"garbage", png_bytes()[:-30]], ids=["garbage", "truncated"]
)
def test_thumbnail_of_a_broken_file_is_an_invalid_image(data: bytes) -> None:
    with pytest.raises(InvalidImageError):
        make_thumbnail(data, 256, LIMIT)


def test_thumbnail_refuses_images_over_the_pixel_limit_before_decoding() -> None:
    with pytest.raises(InvalidImageError, match="exceeds"):
        make_thumbnail(png_bytes(100, 100), 256, 9_999)
