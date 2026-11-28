"""Seeded, class-stratified assignment of images to train/val/test.

Images that already have a split keep it. The rest are filled by ratio so that the
*whole* project ends up as close to the requested ratios as whole images allow.

Stratification: every unassigned image belongs to the stratum of its rarest class
(the class present in the fewest images, ties broken by class position); images
without boxes form one stratum of their own. Each stratum is shuffled with a
generator seeded from ``seed`` and the stratum, then dealt out to the splits in
proportion to what each split still needs. So every class, and in particular the
rare ones, is spread over the splits as evenly as its size permits, and the same
data with the same seed always gives the same assignment.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256

SPLITS = ("train", "val", "test")


@dataclass(frozen=True, slots=True)
class SplitItem:
    key: int  # image id
    split: str | None  # manual assignment, if any
    stratum: int | None  # rarest class position, None when the image has no boxes


def largest_remainder(total: int, weights: Sequence[float]) -> list[int]:
    """Split ``total`` into integers proportional to ``weights`` (sum is exact).

    Ties go to the earlier weight, so the result is deterministic.
    """
    weight_sum = sum(weights)
    if total <= 0 or weight_sum <= 0:
        return [0] * len(weights)
    # Rounded so float noise (8 * 0.7 = 5.6000000000000005) cannot decide ties.
    exact = [round(total * w / weight_sum, 9) for w in weights]
    parts = [int(e) for e in exact]
    by_remainder = sorted(
        range(len(weights)), key=lambda i: (-round(exact[i] - parts[i], 9), i)
    )
    for i in by_remainder[: total - sum(parts)]:
        parts[i] += 1
    return parts


def _shuffle_rng(seed: int, stratum: int | None) -> random.Random:
    digest = sha256(f"split:{seed}:{stratum}".encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))  # noqa: S311 - not security


def assign_splits(
    items: Sequence[SplitItem], ratios: tuple[float, float, float], seed: int
) -> dict[int, str]:
    """Final split of every item (manual ones unchanged)."""
    result = {i.key: i.split for i in items if i.split is not None}
    manual = [sum(1 for s in result.values() if s == name) for name in SPLITS]
    free = [i for i in items if i.split is None]
    desired = largest_remainder(len(items), ratios)
    need = [max(d - m, 0) for d, m in zip(desired, manual, strict=True)]
    quota = largest_remainder(len(free), need)

    strata: defaultdict[int | None, list[int]] = defaultdict(list)
    for item in sorted(free, key=lambda i: i.key):
        strata[item.stratum].append(item.key)
    # Smallest (rarest) strata first, so rare classes get the first pick of each split.
    order = sorted(strata, key=lambda s: (len(strata[s]), -1 if s is None else s))
    for stratum in order:
        keys = strata[stratum]
        _shuffle_rng(seed, stratum).shuffle(keys)
        take = largest_remainder(len(keys), quota)
        start = 0
        for name, n in zip(SPLITS, take, strict=True):
            for key in keys[start : start + n]:
                result[key] = name
            start += n
        quota = [q - n for q, n in zip(quota, take, strict=True)]
    return result
