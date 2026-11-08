from __future__ import annotations

import pytest

from vided.errors import ValidationError
from vided.time_ranges import (
    SourceRange,
    merge_close_ranges,
    parse_seconds,
    sort_and_clamp_ranges,
    union_ranges,
)


@pytest.mark.parametrize(
    "value,expected",
    [
        (0, 0),
        (102.25, 102.25),
        ("12.5", 12.5),
        ("250ms", 0.25),
        ("1.5s", 1.5),
        ("00:01:42", 102),
        ("01:02:03.125", 3723.125),
    ],
)
def test_parse_seconds(value, expected) -> None:
    assert parse_seconds(value) == expected


@pytest.mark.parametrize(
    "value",
    [-1, float("inf"), True, "soon", "01:60:00", "1:02"],
)
def test_parse_seconds_rejects_invalid_times(value) -> None:
    with pytest.raises(ValidationError):
        parse_seconds(value)


def test_sort_and_clamp_ranges_drops_empty_and_out_of_bounds_ranges() -> None:
    ranges = [
        SourceRange(4.0, 7.0),
        SourceRange(0.0, 1.0),
        SourceRange(3.0, 3.0),
        SourceRange(9.0, 12.0),
    ]

    assert sort_and_clamp_ranges(ranges, duration=10.0) == [
        SourceRange(0.0, 1.0),
        SourceRange(4.0, 7.0),
        SourceRange(9.0, 10.0),
    ]


def test_merge_close_ranges_merges_overlaps_and_tiny_gaps() -> None:
    ranges = [
        SourceRange(0.0, 1.0),
        SourceRange(1.1, 2.0),
        SourceRange(3.0, 4.0),
        SourceRange(3.5, 5.0),
    ]

    assert merge_close_ranges(ranges, max_gap=0.25) == [
        SourceRange(0.0, 2.0),
        SourceRange(3.0, 5.0),
    ]


def test_union_ranges_merges_overlaps() -> None:
    normal = union_ranges(
        [SourceRange(1.0, 2.0), SourceRange(4.0, 5.0)],
        [SourceRange(1.5, 3.0)],
    )

    assert normal == [
        SourceRange(1.0, 3.0),
        SourceRange(4.0, 5.0),
    ]


@pytest.mark.parametrize("start,end", [(-1, 1), (2, 1), (float("nan"), 2), (0, float("inf"))])
def test_time_range_rejects_invalid_bounds(start: float, end: float) -> None:
    with pytest.raises(ValidationError):
        SourceRange(start, end)


def test_merge_close_ranges_rejects_negative_gap() -> None:
    with pytest.raises(ValidationError, match="max_gap"):
        merge_close_ranges([], -1)
