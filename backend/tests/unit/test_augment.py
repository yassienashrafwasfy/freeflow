"""Geometry of preprocessing and augmentation, checked on tiny synthetic images.

Each test paints a marker rectangle in a known colour, boxes it, runs the
transform and then asserts that the transformed box still covers the marker in
the transformed pixels: the strongest evidence that boxes follow their pixels.
"""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image, ImageOps

from freeflow.domain.augment import (
    Sample,
    augment,
    exif_ops,
    needs_pixels,
    preprocess,
    resize_ops,
)
from freeflow.domain.imaging import Pixels, decode
from freeflow.domain.version_config import (
    Brightness,
    FitCropResize,
    FitPadResize,
    HorizontalFlip,
    Preprocessing,
    Rotation,
    StretchResize,
    VerticalFlip,
)

RED = (255, 0, 0)


def marker_sample(
    width: int = 60,
    height: int = 40,
    box: tuple[float, float, float, float] = (10, 5, 20, 10),
    color: tuple[int, int, int] = RED,
    label: int = 0,
    noise: int | None = None,
) -> Sample:
    pixels = np.zeros((height, width, 3), dtype=np.uint8)
    if noise is not None:
        pixels = np.random.default_rng(noise).integers(0, 90, pixels.shape, np.uint8)
    x, y, w, h = (int(v) for v in box)
    pixels[y : y + h, x : x + w] = color
    return Sample(pixels, [(label, *box)])


def mean_inside(sample: Sample, shrink: int = 1) -> np.ndarray:
    """Mean colour inside the first box, trimmed by ``shrink`` px to dodge the edges."""
    _, x, y, w, h = sample.boxes[0]
    x1, y1 = round(x) + shrink, round(y) + shrink
    x2, y2 = round(x + w) - shrink, round(y + h) - shrink
    return sample.pixels[y1:y2, x1:x2].reshape(-1, 3).mean(axis=0)


def covers_marker(sample: Sample, color: tuple[int, int, int] = RED) -> bool:
    inside = mean_inside(sample)
    return bool(np.allclose(inside, color, atol=2))


def red_bounds(pixels: Pixels) -> tuple[int, int, int, int]:
    mask = (pixels[..., 0] > 200) & (pixels[..., 1] < 60)
    ys, xs = np.nonzero(mask)
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


# --- auto-orient ------------------------------------------------------------------


def _png_with_orientation(pixels: Pixels, orientation: int) -> bytes:
    exif = Image.Exif()
    exif[0x0112] = orientation
    buf = io.BytesIO()
    Image.fromarray(pixels).save(buf, format="PNG", exif=exif)
    return buf.getvalue()


@pytest.mark.parametrize("orientation", range(1, 9))
def test_auto_orient_matches_pillow_and_moves_the_box(orientation: int) -> None:
    sample = marker_sample(noise=3)
    data = _png_with_orientation(sample.pixels, orientation)
    pixels, found = decode(data, 10_000)
    assert found == orientation
    assert np.array_equal(pixels, sample.pixels)  # decoding never rotates

    out = preprocess(
        Sample(pixels, sample.boxes),
        Preprocessing(auto_orient=True),
        orientation,
        0.3,
    )
    with Image.open(io.BytesIO(data)) as im:
        expected = np.asarray(ImageOps.exif_transpose(im).convert("RGB"))
    assert np.array_equal(out.pixels, expected)
    assert covers_marker(out)
    x, y, w, h = out.boxes[0][1:]
    assert (round(w * h)) == 200  # 20 x 10 either way round
    assert red_bounds(out.pixels) == (round(x), round(y), round(x + w), round(y + h))


def test_without_auto_orient_the_pixels_and_boxes_stay_as_stored() -> None:
    sample = marker_sample()
    out = preprocess(sample, Preprocessing(), 6, 0.3)
    assert out is sample


def test_unknown_orientation_is_a_no_op() -> None:
    assert exif_ops(1) == [] and exif_ops(0) == [] and exif_ops(9) == []


# --- resize -----------------------------------------------------------------------


def test_stretch_scales_boxes_with_each_axis() -> None:
    sample = marker_sample(60, 40, (12, 8, 24, 16))
    out = preprocess(
        sample,
        Preprocessing(resize=StretchResize(mode="stretch", width=120, height=40)),
        1,
        0.3,
    )
    assert out.pixels.shape == (40, 120, 3)
    assert out.boxes == [(0, 24.0, 8.0, 48.0, 16.0)]
    assert covers_marker(out)


def test_fit_pad_keeps_aspect_and_pads_the_rest() -> None:
    sample = marker_sample(60, 40, (12, 8, 24, 16))  # scale 2/3 -> 40x26.67, 3:2
    resize = FitPadResize(mode="fit_pad", width=60, height=60, pad_color="#0000ff")
    out = preprocess(sample, Preprocessing(resize=resize), 1, 0.3)
    assert out.pixels.shape == (60, 60, 3)
    assert tuple(out.pixels[0, 0]) == (0, 0, 255)  # padded corner
    assert tuple(out.pixels[59, 59]) == (0, 0, 255)
    assert covers_marker(out)
    # image is centred vertically: pad = (60 - 40) / 2 = 10 above and below
    _, x, y, w, h = out.boxes[0]
    assert (x, w) == (12.0, 24.0)
    assert (y, h) == (18.0, 16.0)


def test_fit_crop_covers_the_target_and_drops_boxes_cut_away() -> None:
    sample = Sample(
        np.zeros((40, 80, 3), np.uint8),
        [(0, 38.0, 10.0, 6.0, 10.0), (1, 0.0, 0.0, 6.0, 6.0)],
    )
    sample.pixels[10:20, 38:44] = RED
    resize = FitCropResize(mode="fit_crop", width=40, height=40)
    out = preprocess(sample, Preprocessing(resize=resize), 1, 0.3)
    assert out.pixels.shape == (40, 40, 3)  # scale 1, crop x in [20, 60)
    assert out.boxes == [(0, 18.0, 10.0, 6.0, 10.0)]  # the corner box is cropped out
    assert covers_marker(out)


def test_resize_to_the_same_size_is_a_no_op() -> None:
    sample = marker_sample(60, 40)
    pre = Preprocessing(resize=StretchResize(mode="stretch", width=60, height=40))
    assert resize_ops(pre.resize, 40, 60) == []  # type: ignore[arg-type]
    assert not needs_pixels(pre, 1, 40, 60)
    assert preprocess(sample, pre, 1, 0.3) is sample


def test_needs_pixels_for_each_preprocessing_step() -> None:
    assert not needs_pixels(Preprocessing(), 1, 40, 60)
    assert not needs_pixels(Preprocessing(auto_orient=True), 1, 40, 60)
    assert needs_pixels(Preprocessing(auto_orient=True), 6, 40, 60)
    assert not needs_pixels(Preprocessing(auto_orient=False), 6, 40, 60)
    assert needs_pixels(Preprocessing(grayscale=True), 1, 40, 60)
    big = StretchResize(mode="stretch", width=61, height=40)
    assert needs_pixels(Preprocessing(resize=big), 1, 40, 60)


def test_grayscale_keeps_three_equal_channels_and_the_boxes() -> None:
    sample = marker_sample()
    out = preprocess(sample, Preprocessing(grayscale=True), 1, 0.3)
    assert out.pixels.shape == sample.pixels.shape
    assert np.array_equal(out.pixels[..., 0], out.pixels[..., 1])
    assert np.array_equal(out.pixels[..., 1], out.pixels[..., 2])
    assert out.boxes == sample.boxes
    assert out.pixels[10, 15, 0] > 0  # red became a non-black gray


# --- augmentation -----------------------------------------------------------------


def test_horizontal_flip_mirrors_the_box() -> None:
    sample = marker_sample(60, 40, (10, 5, 20, 10))
    out = augment(
        sample, [HorizontalFlip(type="horizontal_flip", probability=1)], 0.3, 1
    )
    assert out.boxes == [(0, 30.0, 5.0, 20.0, 10.0)]  # 60 - 10 - 20 = 30
    assert np.array_equal(out.pixels, sample.pixels[:, ::-1])
    assert covers_marker(out)


def test_vertical_flip_mirrors_the_box() -> None:
    sample = marker_sample(60, 40, (10, 5, 20, 10))
    out = augment(sample, [VerticalFlip(type="vertical_flip", probability=1)], 0.3, 1)
    assert out.boxes == [(0, 10.0, 25.0, 20.0, 10.0)]  # 40 - 5 - 10 = 25
    assert np.array_equal(out.pixels, sample.pixels[::-1])


def test_flip_with_probability_zero_changes_nothing() -> None:
    sample = marker_sample()
    out = augment(
        sample, [HorizontalFlip(type="horizontal_flip", probability=0)], 0.3, 1
    )
    assert np.array_equal(out.pixels, sample.pixels) and out.boxes == sample.boxes


@pytest.mark.parametrize("seed", range(6))
def test_rotation_refits_the_box_around_the_rotated_marker(seed: int) -> None:
    sample = marker_sample(100, 100, (30, 40, 40, 20))
    step = Rotation(type="rotation", max_degrees=40, probability=1)
    out = augment(sample, [step], 0.3, seed)
    assert out.pixels.shape == sample.pixels.shape
    x, y, w, h = out.boxes[0][1:]
    bx1, by1, bx2, by2 = red_bounds(out.pixels)
    # the box is the bounding box of the rotated marker (to interpolation tolerance)
    for got, want in zip((x, y, x + w, y + h), (bx1, by1, bx2, by2), strict=True):
        assert abs(got - want) <= 2.0, (seed, out.boxes, (bx1, by1, bx2, by2))
    assert w * h >= 40 * 20 - 1  # never smaller than the original box


def test_brightness_changes_pixels_not_boxes() -> None:
    sample = marker_sample(noise=1)
    step = Brightness(type="brightness", limit=0.5, probability=1)
    out = augment(sample, [step], 0.3, 4)
    assert out.boxes == sample.boxes
    assert not np.array_equal(out.pixels, sample.pixels)
    assert out.pixels.shape == sample.pixels.shape


def test_same_seed_same_result_different_seed_differs() -> None:
    sample = marker_sample(100, 100, (30, 40, 40, 20), noise=5)
    steps = [
        Rotation(type="rotation", max_degrees=30, probability=1),
        Brightness(type="brightness", limit=0.4, probability=1),
    ]
    a, b = augment(sample, steps, 0.3, 11), augment(sample, steps, 0.3, 11)
    assert np.array_equal(a.pixels, b.pixels) and a.boxes == b.boxes
    c = augment(sample, steps, 0.3, 12)
    assert not np.array_equal(a.pixels, c.pixels)


def test_boxes_that_leave_the_image_are_dropped() -> None:
    # a box in a corner, rotated by ~90 degrees around the centre of a wide image
    pixels = np.zeros((20, 100, 3), np.uint8)
    pixels[0:10, 0:10] = RED
    sample = Sample(pixels, [(2, 0.0, 0.0, 10.0, 10.0)])
    kept = 0
    for seed in range(8):
        out = augment(
            sample,
            [Rotation(type="rotation", max_degrees=180, probability=1)],
            0.5,
            seed,
        )
        kept += len(out.boxes)
        assert all(b[0] == 2 for b in out.boxes)  # labels survive as ints
    assert kept < 8


# --- mosaic -----------------------------------------------------------------------

COLORS = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]


def _mosaic_inputs() -> list[Sample]:
    samples = []
    for i, color in enumerate(COLORS):
        pixels = np.full((40, 60, 3), 30, np.uint8)
        pixels[5:35, 8:52] = color  # one big marker per source, class = source index
        samples.append(Sample(pixels, [(i, 8.0, 5.0, 44.0, 30.0)]))
    return samples


@pytest.mark.parametrize("seed", range(5))
def test_mosaic_remaps_boxes_of_all_four_images(seed: int) -> None:
    primary, *partners = _mosaic_inputs()
    out = augment(primary, [], 0.1, seed, partners)
    assert out.pixels.shape == primary.pixels.shape
    assert len(out.boxes) >= 3  # every cell shows part of its marker
    for label, x, y, w, h in out.boxes:
        cx, cy = round(x + w / 2), round(y + h / 2)
        assert tuple(out.pixels[cy, cx]) == COLORS[label], (seed, label, out.boxes)
        inner = out.pixels[
            round(y) + 1 : round(y + h) - 1, round(x) + 1 : round(x + w) - 1
        ]
        assert (inner == np.array(COLORS[label])).all(axis=-1).mean() > 0.95


def test_mosaic_is_deterministic() -> None:
    primary, *partners = _mosaic_inputs()
    a = augment(primary, [], 0.1, 3, partners)
    b = augment(primary, [], 0.1, 3, partners)
    assert np.array_equal(a.pixels, b.pixels) and a.boxes == b.boxes
    assert not np.array_equal(a.pixels, augment(primary, [], 0.1, 4, partners).pixels)
