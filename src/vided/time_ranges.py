from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
import re
from typing import Annotated

from .errors import ValidationError

SECONDS_FORMS = "seconds (12.5), a duration with a unit (250ms, 1.5s), or HH:MM:SS(.sss)"
_CLOCK = re.compile(r"\d{2,}:\d{2}:\d{2}(?:\.\d+)?")
_DURATION = re.compile(
    r"(?P<number>[+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(?P<unit>ms|s|secs?|seconds?)?", re.IGNORECASE
)


class _SecondsMarker:
    """Marks a settings field whose value is parsed with parse_seconds."""


SECONDS = _SecondsMarker()
Seconds = Annotated[float, SECONDS]


def parse_seconds(value: object, *, allow_negative: bool = False) -> float:
    """The one time grammar for every file and flag: see SECONDS_FORMS."""
    seconds: float | None = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            seconds = float(value)
        except OverflowError as exc:
            raise ValidationError("time must be finite") from exc
    elif isinstance(value, str):
        text = value.strip()
        if _CLOCK.fullmatch(text):
            hours, minutes, rest = text.split(":")
            if int(minutes) >= 60 or float(rest) >= 60:
                raise ValidationError("timestamp minutes and seconds must be less than 60")
            seconds = int(hours) * 3600 + int(minutes) * 60 + float(rest)
        elif match := _DURATION.fullmatch(text):
            scale = 1000.0 if (match["unit"] or "").lower() == "ms" else 1.0
            seconds = float(match["number"]) / scale
    if seconds is None:
        raise ValidationError(f"time must be {SECONDS_FORMS}")
    if not isfinite(seconds):
        raise ValidationError("time must be finite")
    if seconds < 0 and not allow_negative:
        raise ValidationError("time must be non-negative")
    return seconds


@dataclass(frozen=True)
class TimeRange:
    start: Seconds
    end: Seconds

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
