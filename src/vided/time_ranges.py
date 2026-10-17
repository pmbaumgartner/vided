from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
import re

from .errors import ValidationError


def parse_timestamp(value: object) -> float:
    """Parse non-negative seconds or an HH:MM:SS(.sss) timestamp."""
    if isinstance(value, bool):
        raise ValidationError("time must be seconds or HH:MM:SS(.sss)")
    if isinstance(value, (int, float)):
        try:
            seconds = float(value)
        except OverflowError as exc:
            raise ValidationError("time must be finite") from exc
    elif isinstance(value, str) and re.fullmatch(r"\d{2,}:\d{2}:\d{2}(?:\.\d+)?", value):
        hours, minutes, rest = value.split(":")
        if int(minutes) >= 60 or float(rest) >= 60:
            raise ValidationError("timestamp minutes and seconds must be less than 60")
        seconds = int(hours) * 3600 + int(minutes) * 60 + float(rest)
    else:
        raise ValidationError("time must be seconds or HH:MM:SS(.sss)")
    if not isfinite(seconds) or seconds < 0:
        raise ValidationError("time must be finite and non-negative")
    return seconds


@dataclass(frozen=True)
class TimeRange:
    start: float
    end: float

    def __post_init__(self) -> None:
        if not isfinite(self.start) or not isfinite(self.end):
            raise ValidationError("time range start and end must be finite")
        if self.start < 0 or self.end < self.start:
            raise ValidationError("time range must have non-negative start and end >= start")

    @property
    def duration(self) -> float:
        return self.end - self.start

    def as_dict(self) -> dict[str, float]:
        return {"start": round(self.start, 6), "end": round(self.end, 6)}


def sort_and_clamp_ranges(
    ranges: list[TimeRange] | tuple[TimeRange, ...], duration: float
) -> list[TimeRange]:
    if duration <= 0:
        return []

    clamped: list[TimeRange] = []
    for item in ranges:
        start = max(0.0, min(float(item.start), duration))
        end = max(0.0, min(float(item.end), duration))
        if end > start:
            clamped.append(TimeRange(start=start, end=end))
    return sorted(clamped, key=lambda item: (item.start, item.end))


def merge_close_ranges(
    ranges: list[TimeRange] | tuple[TimeRange, ...], max_gap: float
) -> list[TimeRange]:
    if not isfinite(max_gap) or max_gap < 0:
        raise ValidationError("max_gap must be finite and greater than or equal to 0")

    sorted_ranges = sorted(
        (item for item in ranges if item.end > item.start),
        key=lambda item: (item.start, item.end),
    )
    if not sorted_ranges:
        return []

    merged: list[TimeRange] = [sorted_ranges[0]]
    for item in sorted_ranges[1:]:
        previous = merged[-1]
        if item.start <= previous.end + max_gap:
            merged[-1] = TimeRange(start=previous.start, end=max(previous.end, item.end))
        else:
            merged.append(item)
    return merged


def union_ranges(
    left: list[TimeRange] | tuple[TimeRange, ...],
    right: list[TimeRange] | tuple[TimeRange, ...],
) -> list[TimeRange]:
    return merge_close_ranges([*left, *right], 0.0)


def complement_ranges(
    ranges: list[TimeRange] | tuple[TimeRange, ...], duration: float
) -> list[TimeRange]:
    if duration <= 0:
        return []

    output: list[TimeRange] = []
    cursor = 0.0
    for item in sort_and_clamp_ranges(merge_close_ranges(ranges, 0.0), duration):
        if item.start > cursor:
            output.append(TimeRange(start=cursor, end=item.start))
        cursor = max(cursor, item.end)
    if cursor < duration:
        output.append(TimeRange(start=cursor, end=duration))
    return output


def drop_short_ranges(
    ranges: list[TimeRange] | tuple[TimeRange, ...],
    min_duration: float,
) -> list[TimeRange]:
    if min_duration <= 0:
        return list(ranges)
    return [item for item in ranges if item.duration >= min_duration]
