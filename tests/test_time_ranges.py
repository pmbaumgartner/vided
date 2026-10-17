from __future__ import annotations

import pytest

from vided.errors import ValidationError
from vided.time_ranges import (
    TimeRange,
    complement_ranges,
    drop_short_ranges,
    merge_close_ranges,
    parse_timestamp,
    sort_and_clamp_ranges,
    union_ranges,
)


@pytest.mark.parametrize(
    "value,expected",
    [(0, 0), (102.25, 102.25), ("00:01:42", 102), ("01:02:03.125", 3723.125)],
)
def test_parse_timestamp(value, expected) -> None:
    assert parse_timestamp(value) == expected


@pytest.mark.parametrize(
    "value",
    [-1, float("inf"), float("nan"), True, None, "12.5", "01:60:00", "00:00:60", "1:02", "bad"],
)
def test_parse_timestamp_rejects_invalid_times(value) -> None:
    with pytest.raises(ValidationError):
        parse_timestamp(value)


def test_sort_and_clamp_ranges_drops_empty_and_out_of_bounds_ranges() -> None:
    ranges = [
        TimeRange(start=4.0, end=7.0),
        TimeRange(start=0.0, end=1.0),
        TimeRange(start=3.0, end=3.0),
        TimeRange(start=9.0, end=12.0),
    ]

    assert sort_and_clamp_ranges(ranges, duration=10.0) == [
        TimeRange(start=0.0, end=1.0),
        TimeRange(start=4.0, end=7.0),
        TimeRange(start=9.0, end=10.0),
    ]


def test_merge_close_ranges_merges_overlaps_and_tiny_gaps() -> None:
    ranges = [
        TimeRange(start=0.0, end=1.0),
        TimeRange(start=1.1, end=2.0),
        TimeRange(start=3.0, end=4.0),
        TimeRange(start=3.5, end=5.0),
    ]

    assert merge_close_ranges(ranges, max_gap=0.25) == [
        TimeRange(start=0.0, end=2.0),
        TimeRange(start=3.0, end=5.0),
    ]


def test_union_and_complement_ranges() -> None:
    normal = union_ranges(
        [TimeRange(start=1.0, end=2.0), TimeRange(start=4.0, end=5.0)],
        [TimeRange(start=1.5, end=3.0)],
    )

    assert normal == [
        TimeRange(start=1.0, end=3.0),
        TimeRange(start=4.0, end=5.0),
    ]
    assert complement_ranges(normal, duration=6.0) == [
        TimeRange(start=0.0, end=1.0),
        TimeRange(start=3.0, end=4.0),
        TimeRange(start=5.0, end=6.0),
    ]


@pytest.mark.parametrize("start,end", [(-1, 1), (2, 1), (float("nan"), 2), (0, float("inf"))])
def test_time_range_rejects_invalid_bounds(start: float, end: float) -> None:
    with pytest.raises(ValidationError):
        TimeRange(start, end)


def test_merge_close_ranges_rejects_negative_gap() -> None:
    with pytest.raises(ValidationError, match="max_gap"):
        merge_close_ranges([], -1)


def test_drop_short_ranges() -> None:
    assert drop_short_ranges(
        [
            TimeRange(start=0.0, end=0.5),
            TimeRange(start=1.0, end=2.0),
        ],
        min_duration=0.75,
    ) == [TimeRange(start=1.0, end=2.0)]
