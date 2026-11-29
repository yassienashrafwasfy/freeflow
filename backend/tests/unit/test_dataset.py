"""Box planning: pixel conversion, clamping, and what counts as 'clamped'."""

from __future__ import annotations

import pytest

from freeflow.domain.dataset import CLAMP_TOLERANCE, _plan_box
from freeflow.domain.importers import RawBox


def raw(x: float, y: float, w: float, h: float, normalized: bool = False) -> RawBox:
    return RawBox("cat", x, y, w, h, normalized, "f", "line 1")


def planned(box: RawBox) -> tuple[tuple[float, float, float, float], bool]:
    result = _plan_box(box, 200, 100)
    assert result is not None
    b, clamped = result
    return (b.x, b.y, b.w, b.h), clamped


def test_box_inside_is_untouched_and_not_clamped() -> None:
    assert planned(raw(10.5, 20.25, 30, 40)) == ((10.5, 20.25, 30, 40), False)


def test_normalised_boxes_scale_by_image_size() -> None:
    box, clamped = planned(raw(0.25, 0.5, 0.5, 0.25, normalized=True))
    assert box == pytest.approx((50, 50, 100, 25)) and not clamped


def test_box_touching_the_edges_is_not_clamped() -> None:
    assert planned(raw(0, 0, 200, 100)) == ((0, 0, 200, 100), False)


def test_partly_outside_is_clamped_and_counted() -> None:
    assert planned(raw(-10, -5, 50, 25)) == ((0, 0, 40, 20), True)
    assert planned(raw(190, 90, 50, 50)) == ((190, 90, 10, 10), True)


def test_float_noise_beyond_the_edge_is_snapped_without_counting() -> None:
    box, clamped = planned(raw(150, 50, 50 + CLAMP_TOLERANCE / 10, 50))
    assert box[0] + box[2] == 200 and not clamped


def test_fully_outside_or_empty_is_none() -> None:
    assert _plan_box(raw(300, 10, 20, 20), 200, 100) is None
    assert _plan_box(raw(-50, 10, 20, 20), 200, 100) is None
    assert _plan_box(raw(10, 10, 0, 20), 200, 100) is None
