"""The Albumentations pipeline cache: faster, never different.

A cached ``Compose`` is reseeded on every call, so its output must equal what a
freshly composed pipeline gives for the same seed, in any call order and from any
thread. The cache is bounded and builds each distinct pipeline once.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import albumentations as A  # noqa: N812
import numpy as np
import pytest

from freeflow.domain import augment as aug
from freeflow.domain.augment import Sample, augment, preprocess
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

STEPS = [
    HorizontalFlip(type="horizontal_flip", probability=0.7),
    VerticalFlip(type="vertical_flip", probability=0.3),
    Rotation(type="rotation", max_degrees=40, probability=0.8),
    Brightness(type="brightness", limit=0.4, probability=0.8),
]


@pytest.fixture(autouse=True)
def fresh_cache() -> Iterator[None]:
    aug.clear_pipeline_cache()
    yield
    aug.clear_pipeline_cache()


def sample(seed: int, width: int = 64, height: int = 48) -> Sample:
    pixels = np.random.default_rng(seed).integers(0, 255, (height, width, 3), np.uint8)
    return Sample(pixels, [(0, 5.0, 6.0, 20.0, 15.0), (1, 30.0, 20.0, 25.0, 20.0)])


def same_result(a: Sample, b: Sample) -> bool:
    return bool(np.array_equal(a.pixels, b.pixels)) and list(a.boxes) == list(b.boxes)


def run_all(partners: bool) -> list[Sample]:
    src = sample(1)
    mates = [sample(i, 64, 48) for i in (2, 3, 4)] if partners else []
    return [augment(src, STEPS, 0.3, seed, mates) for seed in range(25)]


@pytest.mark.parametrize("partners", [False, True], ids=["plain", "mosaic"])
def test_cached_and_uncached_augmentation_are_identical(
    partners: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    cached = run_all(partners)
    assert len(aug._pipelines) == 1
    monkeypatch.setattr(aug, "PIPELINE_CACHE_SIZE", 0)
    aug.clear_pipeline_cache()
    uncached = run_all(partners)
    assert not aug._pipelines  # size 0: every call builds a fresh pipeline
    assert all(same_result(a, b) for a, b in zip(cached, uncached, strict=True))
    assert len({a.pixels.tobytes() for a in cached}) > 5  # seeds really differ


@pytest.mark.parametrize("partners", [False, True], ids=["plain", "mosaic"])
def test_cache_matches_a_pipeline_composed_with_the_seed_like_before(
    partners: bool,
) -> None:
    """Reference: the pre-cache code path, a new ``Compose(seed=seed)`` per call."""
    src = sample(1)
    mates = [sample(i) for i in (2, 3, 4)] if partners else []
    for seed in range(20):
        ops = aug.augmentation_ops(STEPS, bool(mates), 48, 64)
        boxes, labels = aug._split(src.boxes)
        extra = {
            "mosaic_metadata": [
                {
                    "image": m.pixels,
                    "bboxes": aug._split(m.boxes)[0],
                    "labels": aug._split(m.boxes)[1],
                }
                for m in mates
            ]
        }
        ref = A.Compose(ops, bbox_params=aug._bbox_params(0.3), seed=seed)(
            image=src.pixels, bboxes=boxes, labels=labels, **(extra if mates else {})
        )
        got = augment(src, STEPS, 0.3, seed, mates)
        h, w = ref["image"].shape[:2]
        assert np.array_equal(got.pixels, ref["image"])
        assert got.boxes == aug._join(ref["bboxes"], ref["labels"], w, h)


def test_call_order_does_not_leak_state_between_calls() -> None:
    src = sample(1)
    forward = [augment(src, STEPS, 0.3, seed) for seed in range(12)]
    backward = [augment(src, STEPS, 0.3, seed) for seed in reversed(range(12))]
    assert all(same_result(a, b) for a, b in zip(forward, backward[::-1], strict=True))
    again = augment(src, STEPS, 0.3, 5)  # after unrelated seeds, same as the first time
    assert same_result(again, forward[5])


@pytest.mark.parametrize(
    "pre",
    [
        Preprocessing(resize=StretchResize(mode="stretch", width=40, height=30)),
        Preprocessing(resize=FitPadResize(mode="fit_pad", width=50, height=50)),
        Preprocessing(resize=FitCropResize(mode="fit_crop", width=30, height=50)),
        Preprocessing(auto_orient=True, grayscale=True),
    ],
)
@pytest.mark.parametrize("orientation", [1, 6])
def test_cached_and_uncached_preprocessing_are_identical(
    pre: Preprocessing, orientation: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    images = [sample(i, 64 + 6 * (i % 3), 48) for i in range(6)]
    cached = [preprocess(s, pre, orientation, 0.3) for s in images]
    monkeypatch.setattr(aug, "PIPELINE_CACHE_SIZE", 0)
    uncached = [preprocess(s, pre, orientation, 0.3) for s in images]
    assert all(same_result(a, b) for a, b in zip(cached, uncached, strict=True))


def test_each_distinct_pipeline_is_built_once(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[Any] = []
    real = aug.augmentation_ops

    def counting(*args: Any) -> list[Any]:
        built.append(args)
        return real(*args)

    monkeypatch.setattr(aug, "augmentation_ops", counting)
    src = sample(1)
    for seed in range(10):
        augment(src, STEPS, 0.3, seed)
    assert len(built) == 1
    # Without a mosaic the image size is not part of the pipeline...
    augment(sample(2, 80, 60), STEPS, 0.3, 1)
    assert len(built) == 1
    # ...other probabilities or a different visibility threshold are.
    augment(src, STEPS[:2], 0.3, 1)
    augment(src, STEPS, 0.5, 1)
    assert len(built) == 3
    # A mosaic needs the size (cell and target shape).
    mates = [sample(i) for i in (2, 3, 4)]
    augment(src, STEPS, 0.3, 1, mates)
    augment(src, STEPS, 0.3, 2, mates)
    assert len(built) == 4
    augment(sample(1, 80, 60), STEPS, 0.3, 1, [sample(i, 80, 60) for i in (2, 3, 4)])
    assert len(built) == 5


def test_stretch_preprocessing_shares_one_pipeline_across_source_sizes() -> None:
    pre = Preprocessing(resize=StretchResize(mode="stretch", width=40, height=30))
    for w, h in [(64, 48), (80, 60), (50, 70)]:
        out = preprocess(sample(w, w, h), pre, 1, 0.3)
        assert out.pixels.shape[:2] == (30, 40)
    assert len(aug._pipelines) == 1


def probabilities() -> list[str]:
    """Flip probability of each cached single-step pipeline, oldest first."""
    return [k[0][1][0].rsplit(":", 1)[1].rstrip("}") for k in aug._pipelines]


def test_cache_is_bounded_and_evicts_least_recently_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(aug, "PIPELINE_CACHE_SIZE", 2)
    src = sample(1)
    for p in (0.1, 0.2, 0.3, 0.4):
        augment(src, [HorizontalFlip(type="horizontal_flip", probability=p)], 0.3, 1)
        assert len(aug._pipelines) <= 2
    assert probabilities() == ["0.3", "0.4"]  # the two newest
    # Touching the older one keeps it alive over the newer one.
    augment(src, [HorizontalFlip(type="horizontal_flip", probability=0.3)], 0.3, 1)
    augment(src, [HorizontalFlip(type="horizontal_flip", probability=0.9)], 0.3, 1)
    assert probabilities() == ["0.3", "0.9"]


def test_threads_sharing_a_pipeline_get_the_same_results_as_one_thread() -> None:
    src = sample(1)
    expected = [augment(src, STEPS, 0.3, seed) for seed in range(40)]
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda s: augment(src, STEPS, 0.3, s), range(40)))
    assert all(same_result(a, b) for a, b in zip(expected, got, strict=True))


def test_resize_changes_matches_resize_ops() -> None:
    for resize in (
        StretchResize(mode="stretch", width=64, height=48),
        StretchResize(mode="stretch", width=65, height=48),
        FitPadResize(mode="fit_pad", width=64, height=48),
        FitPadResize(mode="fit_pad", width=128, height=48),
        FitCropResize(mode="fit_crop", width=64, height=48),
        FitCropResize(mode="fit_crop", width=32, height=48),
    ):
        for h, w in [(48, 64), (30, 64), (48, 90)]:
            assert aug._resize_changes(resize, h, w) == bool(
                aug.resize_ops(resize, h, w)
            )
