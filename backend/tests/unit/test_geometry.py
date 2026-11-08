import pytest

from freeflow.domain.geometry import Box


def test_box_from_corners_normalises_order() -> None:
    box = Box.from_corners(50, 60, 10, 20)
    assert (box.x, box.y, box.w, box.h) == (10, 20, 40, 40)


def test_box_rejects_non_positive_size() -> None:
    with pytest.raises(ValueError):
        Box(x=0, y=0, w=0, h=5)
    with pytest.raises(ValueError):
        Box(x=0, y=0, w=5, h=-1)


def test_clamp_to_image_bounds() -> None:
    box = Box(x=-10, y=90, w=50, h=50).clamp(width=100, height=100)
    assert (box.x, box.y, box.w, box.h) == (0, 90, 40, 10)


def test_clamp_fully_outside_raises() -> None:
    with pytest.raises(ValueError, match=r"^box lies outside the image$"):
        Box(x=200, y=200, w=10, h=10).clamp(width=100, height=100)


def test_corners_and_center() -> None:
    box = Box(x=10, y=20, w=40, h=60)
    assert (box.x2, box.y2) == (50, 80)
    assert (box.cx, box.cy) == (30, 50)


@pytest.mark.parametrize(("w", "h"), [(0, 5), (5, 0), (-1, 5), (5, -1), (0, 0)])
def test_box_rejects_each_degenerate_dimension(w: float, h: float) -> None:
    with pytest.raises(ValueError, match=r"^box width and height must be positive$"):
        Box(x=0, y=0, w=w, h=h)


def test_box_accepts_smallest_positive_size() -> None:
    assert Box(x=0, y=0, w=0.001, h=0.001).w == 0.001


def test_clamp_inside_box_is_unchanged() -> None:
    box = Box(x=10, y=10, w=20, h=20)
    assert box.clamp(width=100, height=100) == box


def test_clamp_each_edge() -> None:
    assert Box(x=-5, y=10, w=20, h=20).clamp(100, 100) == Box(0, 10, 15, 20)
    assert Box(x=10, y=-5, w=20, h=20).clamp(100, 100) == Box(10, 0, 20, 15)
    assert Box(x=90, y=10, w=20, h=20).clamp(100, 100) == Box(90, 10, 10, 20)
    assert Box(x=10, y=90, w=20, h=20).clamp(100, 100) == Box(10, 90, 20, 10)


@pytest.mark.parametrize(
    "box",
    [
        Box(x=-10, y=0, w=10, h=10),  # touches left edge only
        Box(x=0, y=-10, w=10, h=10),  # touches top edge only
        Box(x=100, y=0, w=10, h=10),  # touches right edge only
        Box(x=0, y=100, w=10, h=10),  # touches bottom edge only
    ],
)
def test_clamp_zero_area_overlap_raises(box: Box) -> None:
    with pytest.raises(ValueError, match=r"^box lies outside the image$"):
        box.clamp(width=100, height=100)


def test_from_corners_any_corner_order() -> None:
    expected = Box(10, 20, 40, 40)
    assert Box.from_corners(10, 20, 50, 60) == expected
    assert Box.from_corners(50, 20, 10, 60) == expected
    assert Box.from_corners(10, 60, 50, 20) == expected
