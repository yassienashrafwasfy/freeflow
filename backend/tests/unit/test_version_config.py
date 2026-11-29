"""The version config is strict: unknown fields, bad ratios and bounds are errors."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from freeflow.domain.version_config import VersionConfig


def make(**over: Any) -> VersionConfig:
    return VersionConfig.model_validate({"name": "v", **over})


def test_defaults() -> None:
    cfg = make()
    assert (cfg.splits.train, cfg.splits.val, cfg.splits.test) == (0.7, 0.2, 0.1)
    assert cfg.splits.seed is None
    assert cfg.preprocessing.resize is None and cfg.augmentation is None
    assert cfg.min_box_visibility == 0.3


def test_full_config_round_trips_through_json() -> None:
    raw = {
        "name": "full",
        "splits": {"train": 0.6, "val": 0.2, "test": 0.2, "seed": 42},
        "preprocessing": {
            "auto_orient": True,
            "resize": {
                "mode": "fit_pad",
                "width": 64,
                "height": 48,
                "pad_color": "#ff00ff",
            },
            "grayscale": True,
        },
        "augmentation": {
            "copies_per_image": 3,
            "steps": [
                {"type": "horizontal_flip", "probability": 0.5},
                {"type": "vertical_flip", "probability": 0.1},
                {"type": "rotation", "max_degrees": 20, "probability": 0.7},
                {"type": "brightness", "limit": 0.3, "probability": 0.4},
                {"type": "mosaic", "probability": 0.25},
            ],
        },
        "min_box_visibility": 0.5,
    }
    cfg = VersionConfig.model_validate(raw)
    assert VersionConfig.model_validate(cfg.model_dump(mode="json")) == cfg
    assert cfg.model_dump(mode="json")["preprocessing"]["resize"]["mode"] == "fit_pad"


@pytest.mark.parametrize(
    "splits",
    [
        {"train": 0.5, "val": 0.2, "test": 0.2},  # sums to 0.9
        {"train": 1.2, "val": -0.1, "test": -0.1},
        {"train": 0.5, "val": 0.5, "test": 0.5},
        {"train": float("nan"), "val": 0.5, "test": 0.5},
        {"train": 1, "val": 0, "test": 0, "seed": -1},
        {"train": 1, "val": 0, "test": 0, "seed": 2**31},
        {"train": 1, "val": 0, "test": 0, "extra": 1},
    ],
)
def test_bad_split_ratios_are_rejected(splits: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make(splits=splits)


def test_ratios_that_sum_to_one_within_float_error_pass() -> None:
    assert make(splits={"train": 0.1, "val": 0.2, "test": 0.7}).splits.test == 0.7
    assert make(splits={"train": 1, "val": 0, "test": 0}).splits.train == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "a\x00b"},
        {"name": "x" * 201},
        {"unknown": 1},
        {"min_box_visibility": 1.5},
        {"preprocessing": {"resize": {"mode": "stretch", "width": 0, "height": 5}}},
        {"preprocessing": {"resize": {"mode": "stretch", "width": 99999, "height": 5}}},
        {"preprocessing": {"resize": {"mode": "zoom", "width": 5, "height": 5}}},
        {"preprocessing": {"resize": {"mode": "stretch", "width": 5}}},
        {
            "preprocessing": {
                "resize": {
                    "mode": "fit_pad",
                    "width": 5,
                    "height": 5,
                    "pad_color": "red",
                }
            }
        },
        {"preprocessing": {"sharpen": True}},
        {"augmentation": {"copies_per_image": 0, "steps": [{"type": "mosaic"}]}},
        {"augmentation": {"copies_per_image": 11, "steps": [{"type": "mosaic"}]}},
        {"augmentation": {"steps": []}},
        {"augmentation": {"steps": [{"type": "blur"}]}},
        {"augmentation": {"steps": [{"type": "rotation", "max_degrees": 0}]}},
        {"augmentation": {"steps": [{"type": "rotation", "max_degrees": 181}]}},
        {"augmentation": {"steps": [{"type": "brightness", "limit": 0.95}]}},
        {"augmentation": {"steps": [{"type": "horizontal_flip", "probability": 2}]}},
        {"augmentation": {"steps": [{"type": "horizontal_flip", "angle": 2}]}},
        {
            "augmentation": {
                "steps": [{"type": "horizontal_flip"}, {"type": "horizontal_flip"}]
            }
        },
    ],
)
def test_invalid_configs_are_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make(**bad)


def test_name_is_stripped() -> None:
    assert make(name="  hello ").name == "hello"
