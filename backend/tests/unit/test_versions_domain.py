"""Building the outputs of one source image: copies, rules, determinism."""

from __future__ import annotations

import io
from typing import Any

import numpy as np
import pytest
from PIL import Image

from freeflow.domain.augment import Box5, Sample
from freeflow.domain.imaging import decode
from freeflow.domain.version_config import VersionConfig
from freeflow.domain.versions import (
    OutputImage,
    PartnerCache,
    SourceImage,
    build_outputs,
    derive_seed,
    output_filename,
    pick_partners,
)

LIMIT = 4_000_000


def textured_png(
    seed: int, size: tuple[int, int] = (64, 48), fmt: str = "PNG"
) -> bytes:
    pixels = np.random.default_rng(seed).integers(
        0, 255, (size[1], size[0], 3), np.uint8
    )
    buf = io.BytesIO()
    Image.fromarray(pixels).save(buf, format=fmt)
    return buf.getvalue()


def source(
    n: int,
    split: str = "train",
    boxes: tuple[Box5, ...] = ((0, 8.0, 6.0, 20.0, 16.0),),
    name: str = "img.png",
    fmt: str = "PNG",
) -> SourceImage:
    ctype = "image/jpeg" if fmt == "JPEG" else "image/png"
    return SourceImage(n, 100 + n, split, name, ctype, boxes, textured_png(n, fmt=fmt))


def cfg(**over: Any) -> VersionConfig:
    return VersionConfig.model_validate({"name": "v", **over})


AUG: dict[str, Any] = {
    "copies_per_image": 3,
    "steps": [
        {"type": "horizontal_flip", "probability": 0.8},
        {"type": "rotation", "max_degrees": 25, "probability": 0.8},
        {"type": "brightness", "limit": 0.3, "probability": 0.8},
    ],
}


def run(
    src: SourceImage,
    config: VersionConfig,
    seed: int = 1,
    pool: list[int] | None = None,
) -> list[OutputImage]:
    sources = {s.id: s for s in (source(i) for i in range(1, 9))}
    return list(
        build_outputs(
            src,
            config,
            seed,
            pool if pool is not None else sorted(sources),
            sources.__getitem__,
            LIMIT,
        )
    )


def test_untouched_original_keeps_its_exact_bytes() -> None:
    src = source(1, split="val")
    (out,) = run(src, cfg(augmentation=AUG))
    assert out.data == src.data and out.filename == "img.png"
    assert (out.width, out.height, out.origin, out.copy) == (64, 48, "original", 0)
    assert out.boxes == list(src.boxes) and out.augmentation is None


def test_unneeded_preprocessing_still_copies_the_bytes() -> None:
    src = source(1)
    (out,) = run(src, cfg(preprocessing={"auto_orient": True}))
    assert out.data == src.data


def test_preprocessing_reencodes_and_renames_the_original() -> None:
    src = source(1, name="photo.jpeg", fmt="JPEG")
    pre = {"resize": {"mode": "stretch", "width": 32, "height": 24}, "grayscale": True}
    (out,) = run(src, cfg(preprocessing=pre))
    assert (out.width, out.height) == (32, 24)
    assert out.filename == "photo.jpg" and out.content_type == "image/jpeg"
    assert out.boxes == [(0, 4.0, 3.0, 10.0, 8.0)]
    pixels, _ = decode(out.data, LIMIT)
    assert np.array_equal(pixels[..., 0], pixels[..., 1])


def test_non_train_images_are_never_augmented() -> None:
    for split in ("val", "test"):
        assert len(run(source(1, split=split), cfg(augmentation=AUG))) == 1


def test_train_images_get_copies_after_the_original() -> None:
    outs = run(source(1), cfg(augmentation=AUG))
    assert [o.copy for o in outs] == [0, 1, 2, 3]
    assert [o.origin for o in outs] == ["original", *["augmented"] * 3]
    assert [o.filename for o in outs] == [
        "img.png", "img-aug1.png", "img-aug2.png", "img-aug3.png"
    ]  # fmt: skip
    assert len({o.sha256 for o in outs}) == 4  # every copy differs from the rest
    for o in outs[1:]:
        assert o.augmentation is not None
        assert o.augmentation["steps"] == ["horizontal_flip", "rotation", "brightness"]
        assert o.augmentation["mosaic_with"] == []
        assert o.boxes  # the source had a box, so surviving copies have boxes


def test_same_seed_gives_identical_bytes_across_runs() -> None:
    config = cfg(
        augmentation={
            **AUG,
            "steps": [*AUG["steps"], {"type": "mosaic", "probability": 0.5}],
        },
        preprocessing={"resize": {"mode": "fit_pad", "width": 40, "height": 40}},
    )
    first = [(o.sha256, o.boxes, o.filename) for o in run(source(2), config, seed=9)]
    second = [(o.sha256, o.boxes, o.filename) for o in run(source(2), config, seed=9)]
    assert first == second and len(first) > 1
    other = [o.sha256 for o in run(source(2), config, seed=10)]
    assert other != [h for h, _, _ in first]


def test_mosaic_copies_name_their_partners_and_never_include_the_source() -> None:
    config = cfg(
        augmentation={
            "copies_per_image": 4,
            "steps": [{"type": "mosaic", "probability": 1}],
        }
    )
    outs = run(source(1), config)
    mosaics = [o for o in outs if o.origin == "mosaic"]
    assert len(mosaics) == 4
    for o in mosaics:
        assert o.augmentation is not None
        partners = o.augmentation["mosaic_with"]
        assert (
            len(partners) == 3
            and 1 not in partners
            and set(partners) <= set(range(1, 9))
        )
        assert (o.width, o.height) == (64, 48)


def test_mosaic_needs_another_train_image() -> None:
    config = cfg(
        augmentation={
            "copies_per_image": 2,
            "steps": [
                {"type": "mosaic", "probability": 1},
                {"type": "horizontal_flip", "probability": 1},
            ],
        }
    )
    outs = run(source(1), config, pool=[1])
    assert [o.origin for o in outs] == ["original", "augmented", "augmented"]


def test_a_copy_no_step_changes_is_skipped() -> None:
    flat = SourceImage(1, 101, "train", "flat.png", "image/png", (), _flat_png())
    config = cfg(
        augmentation={"steps": [{"type": "horizontal_flip", "probability": 1}]}
    )
    outs = list(build_outputs(flat, config, 1, [1], lambda i: flat, LIMIT))
    assert [o.origin for o in outs] == ["original"]  # a mirrored flat image is the same


def _flat_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), (9, 9, 9)).save(buf, format="PNG")
    return buf.getvalue()


def test_copies_that_lose_every_box_are_dropped_unless_the_source_had_none() -> None:
    # a tiny box in a corner: a 90-degree-ish rotation pushes it out of the frame
    tiny: tuple[Box5, ...] = ((0, 0.0, 0.0, 4.0, 4.0),)
    steps = {
        "copies_per_image": 10,
        "steps": [{"type": "rotation", "max_degrees": 180, "probability": 1}],
    }
    with_box = run(
        source(1, boxes=tiny), cfg(augmentation=steps, min_box_visibility=0.9)
    )
    assert all(o.boxes for o in with_box)
    assert len(with_box) < 11  # some copies were dropped
    without = run(source(1, boxes=()), cfg(augmentation=steps))
    assert len(without) == 11 and all(not o.boxes for o in without)


def test_derive_seed_is_stable_and_31_bit() -> None:
    assert derive_seed(1, 2, 3) == derive_seed(1, 2, 3)
    assert derive_seed(1, 2, 3) != derive_seed(1, 2, 4)
    assert 0 <= derive_seed(2**31 - 1, "x") < 2**31
    # pinned: a change here silently changes every existing version's augmentation
    assert derive_seed(42, 7, 1, 0) == 126751389


def test_pick_partners() -> None:
    assert pick_partners([1], 1, 5, 101, 1) == []
    assert pick_partners([], 1, 5, 101, 1) == []
    many = pick_partners(list(range(1, 20)), 3, 5, 103, 1)
    assert len(set(many)) == 3 and 3 not in many
    assert many == pick_partners(list(range(1, 20)), 3, 5, 103, 1)
    few = pick_partners([1, 2], 1, 5, 101, 1)  # only one other: repeated
    assert few == [2, 2, 2]


@pytest.mark.parametrize(
    ("name", "ctype", "suffix", "want"),
    [
        ("a.png", "image/png", "", "a.png"),
        ("a.jpeg", "image/jpeg", "-aug2", "a-aug2.jpg"),
        ("noext", "image/png", "-aug1", "noext-aug1.png"),
        ("a.b.c.gif", "image/png", "", "a.b.c.png"),
    ],
)
def test_output_filename(name: str, ctype: str, suffix: str, want: str) -> None:
    assert output_filename(name, ctype, suffix) == want


def test_output_filename_is_capped() -> None:
    assert len(output_filename("x" * 255 + ".png", "image/png", "-aug10")) == 255


# --- the mosaic partner cache ------------------------------------------------------

MOSAIC: dict[str, Any] = {
    "preprocessing": {"resize": {"mode": "stretch", "width": 32, "height": 24}},
    "augmentation": {
        "copies_per_image": 3,
        "steps": [
            {"type": "rotation", "max_degrees": 20, "probability": 0.7},
            {"type": "mosaic", "probability": 0.8},
        ],
    },
}


def build_all(
    cache: PartnerCache | None, config: VersionConfig
) -> tuple[list[tuple[int, int, bytes, list[Box5]]], list[int]]:
    sources = {s.id: s for s in (source(i) for i in range(1, 13))}
    loaded: list[int] = []

    def load(pid: int) -> SourceImage:
        loaded.append(pid)
        return sources[pid]

    outs = [
        (src.id, o.copy, o.data, o.boxes)
        for src in sources.values()
        for o in build_outputs(src, config, 5, sorted(sources), load, LIMIT, cache)
    ]
    return outs, loaded


def test_the_partner_cache_changes_loads_but_never_the_output() -> None:
    config = cfg(**MOSAIC)
    plain, plain_loads = build_all(None, config)
    cached, cached_loads = build_all(PartnerCache(64 * 1024**2), config)
    assert cached == plain
    assert any(o[1] > 0 for o in plain) and plain_loads
    assert len(cached_loads) < len(plain_loads)
    # a cache too small for even one partner is a no-op, and a tiny one still exact
    zero_outs, zero_loads = build_all(PartnerCache(0), config)
    assert zero_outs == plain and zero_loads == plain_loads
    tiny_outs, tiny_loads = build_all(PartnerCache(2 * 32 * 24 * 3), config)
    assert tiny_outs == plain and len(tiny_loads) <= len(plain_loads)


def pixels_of(n: int, edge: int = 4) -> Sample:
    return Sample(np.full((edge, edge, 3), n, np.uint8), [])


def test_partner_cache_evicts_least_recently_used_within_its_byte_budget() -> None:
    each = 4 * 4 * 3
    cache = PartnerCache(2 * each)
    cache.put(1, pixels_of(1))
    cache.put(2, pixels_of(2))
    assert cache.get(1) is not None  # 1 is now the most recent
    cache.put(3, pixels_of(3))  # over budget: 2 goes, not 1
    assert cache.get(2) is None and cache.get(1) is not None and cache.get(3)
    assert cache.size_bytes == 2 * each
    cache.put(3, pixels_of(9))  # a second put of a known id changes nothing
    assert cache.size_bytes == 2 * each
    assert int((cache.get(3) or pixels_of(0)).pixels[0, 0, 0]) == 3


def test_partner_cache_skips_what_cannot_fit_and_shares_read_only_pixels() -> None:
    cache = PartnerCache(10)
    big = pixels_of(1)
    cache.put(1, big)
    assert cache.get(1) is None and cache.size_bytes == 0
    assert big.pixels.flags.writeable  # untouched: it was never shared
    roomy = PartnerCache(1000)
    shared = pixels_of(2)
    roomy.put(2, shared)
    assert not shared.pixels.flags.writeable  # a stray write would raise, not corrupt
    with pytest.raises(ValueError, match="read-only"):
        shared.pixels[0, 0, 0] = 7
