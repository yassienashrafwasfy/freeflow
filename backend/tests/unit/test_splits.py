"""Seeded, class-stratified split assignment."""

from __future__ import annotations

from collections import Counter

import pytest

from freeflow.domain.splits import SplitItem, assign_splits, largest_remainder

RATIOS = (0.7, 0.2, 0.1)


def items(n: int, stratum: int | None = 0, split: str | None = None) -> list[SplitItem]:
    return [SplitItem(i, split, stratum) for i in range(1, n + 1)]


def counts(result: dict[int, str]) -> tuple[int, int, int]:
    c = Counter(result.values())
    return c["train"], c["val"], c["test"]


def test_largest_remainder_sums_exactly_and_is_proportional() -> None:
    assert largest_remainder(10, [0.7, 0.2, 0.1]) == [7, 2, 1]
    assert largest_remainder(7, [1, 1, 1]) == [3, 2, 2]  # ties go to the earlier slot
    assert largest_remainder(0, [1, 2]) == [0, 0]
    assert largest_remainder(5, [0, 0]) == [0, 0]
    assert largest_remainder(3, [0, 1, 0]) == [0, 3, 0]
    # float noise must not break ties: 5.6 / 1.6 / 0.8 -> the .6 tie goes to train
    assert largest_remainder(8, [0.7, 0.2, 0.1]) == [6, 1, 1]


@pytest.mark.parametrize("n", [1, 2, 3, 10, 11, 99, 100, 101])
def test_totals_follow_the_ratios_to_the_nearest_image(n: int) -> None:
    result = assign_splits(items(n), RATIOS, seed=1)
    assert sum(counts(result)) == n
    assert counts(result) == tuple(largest_remainder(n, RATIOS))


def test_zero_ratio_split_stays_empty() -> None:
    result = assign_splits(items(20), (0.8, 0.0, 0.2), seed=1)
    assert counts(result) == (16, 0, 4)


def test_same_seed_same_data_same_split_and_other_seed_differs() -> None:
    data = items(50)
    assert assign_splits(data, RATIOS, 7) == assign_splits(data, RATIOS, 7)
    assert assign_splits(data, RATIOS, 7) != assign_splits(data, RATIOS, 8)


def test_input_order_does_not_matter() -> None:
    data = items(30)
    assert assign_splits(data, RATIOS, 3) == assign_splits(data[::-1], RATIOS, 3)


def test_manual_assignments_are_kept_and_count_towards_the_ratios() -> None:
    manual = [SplitItem(i, "test", 0) for i in range(1, 6)]  # 5 of 20 already test
    free = [SplitItem(i, None, 0) for i in range(6, 21)]
    result = assign_splits(manual + free, (0.5, 0.25, 0.25), seed=2)
    assert all(result[i] == "test" for i in range(1, 6))
    assert counts(result) == (10, 5, 5)  # test is full, so no free image goes there


def test_manual_overshoot_is_tolerated() -> None:
    manual = [SplitItem(i, "train", 0) for i in range(1, 9)]  # 8 train already, wants 5
    free = [SplitItem(i, None, 0) for i in range(9, 11)]
    result = assign_splits(manual + free, (0.5, 0.25, 0.25), seed=2)
    assert sum(counts(result)) == 10
    assert all(result[i] == "train" for i in range(1, 9))
    assert {result[9], result[10]} <= {"val", "test"}


def test_everything_manual_is_returned_untouched() -> None:
    data = [SplitItem(1, "val", 0), SplitItem(2, "train", None)]
    assert assign_splits(data, RATIOS, 1) == {1: "val", 2: "train"}


def test_empty_input() -> None:
    assert assign_splits([], RATIOS, 1) == {}


def test_every_class_is_spread_over_the_splits() -> None:
    # 3 strata: rare (10 images), medium (30), common (60)
    data = (
        [SplitItem(i, None, 2) for i in range(1, 11)]
        + [SplitItem(i, None, 1) for i in range(11, 41)]
        + [SplitItem(i, None, 0) for i in range(41, 101)]
    )
    result = assign_splits(data, RATIOS, seed=5)
    assert counts(result) == (70, 20, 10)
    for stratum, size in ((2, 10), (1, 30), (0, 60)):
        got = Counter(result[i.key] for i in data if i.stratum == stratum)
        for split, ratio in zip(("train", "val", "test"), RATIOS, strict=True):
            assert abs(got[split] - size * ratio) <= 1.0, (stratum, got)


def test_images_without_boxes_are_their_own_stratum() -> None:
    data = items(10, stratum=None) + [SplitItem(i, None, 0) for i in range(11, 21)]
    result = assign_splits(data, (0.5, 0.5, 0.0), seed=1)
    bare = Counter(result[i] for i in range(1, 11))
    assert bare["train"] == 5 and bare["val"] == 5
