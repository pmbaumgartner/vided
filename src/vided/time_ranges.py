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


class _SecondsPairMarker:
    """Marks a settings field whose value is parsed with parse_seconds_pair."""


SECONDS = _SecondsMarker()
SECONDS_PAIR = _SecondsPairMarker()
Seconds = Annotated[float, SECONDS]
# A (before, after) pair: one time for both sides, "BEFORE,AFTER", or a two-item list.
SecondsPair = Annotated[tuple[float, float], SECONDS_PAIR]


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


def parse_seconds_pair(value: object, *, allow_negative: bool = False) -> tuple[float, float]:
    """One time for both sides, or two: "0.2s,0.1s" or [0.2, 0.1]."""
    parts = value.split(",") if isinstance(value, str) else value
    if not isinstance(parts, (list, tuple)):
        parts = [parts]
    if len(parts) not in (1, 2):
        raise ValidationError("expected one time, or two separated by a comma")
    seconds = [parse_seconds(part, allow_negative=allow_negative) for part in parts]
    return seconds[0], seconds[-1]


@dataclass(frozen=True)
class SourceRange:
    """A span of source-video time."""

    source_start: Seconds
    source_end: Seconds

    def __post_init__(self) -> None:
        if not isfinite(self.source_start) or not isfinite(self.source_end):
            raise ValidationError("source range start and end must be finite")
        if self.source_start < 0 or self.source_end < self.source_start:
            raise ValidationError("source range needs 0 <= source_start <= source_end")

    @property
    def duration(self) -> float:
        return self.source_end - self.source_start

    def as_dict(self) -> dict[str, float]:
        return {
            "source_start": round(self.source_start, 6),
            "source_end": round(self.source_end, 6),
        }


def sort_and_clamp_ranges(
    ranges: list[SourceRange] | tuple[SourceRange, ...], duration: float
) -> list[SourceRange]:
    if duration <= 0:
        return []

    clamped: list[SourceRange] = []
    for item in ranges:
        start = max(0.0, min(float(item.source_start), duration))
        end = max(0.0, min(float(item.source_end), duration))
        if end > start:
            clamped.append(SourceRange(start, end))
    return sorted(clamped, key=lambda item: (item.source_start, item.source_end))


def merge_close_ranges(
    ranges: list[SourceRange] | tuple[SourceRange, ...], max_gap: float
) -> list[SourceRange]:
    if not isfinite(max_gap) or max_gap < 0:
        raise ValidationError("max_gap must be finite and greater than or equal to 0")

    sorted_ranges = sorted(
        (item for item in ranges if item.source_end > item.source_start),
        key=lambda item: (item.source_start, item.source_end),
    )
    if not sorted_ranges:
        return []

    merged: list[SourceRange] = [sorted_ranges[0]]
    for item in sorted_ranges[1:]:
        previous = merged[-1]
        if item.source_start <= previous.source_end + max_gap:
            merged[-1] = SourceRange(
                previous.source_start, max(previous.source_end, item.source_end)
            )
        else:
            merged.append(item)
    return merged


def union_ranges(
    left: list[SourceRange] | tuple[SourceRange, ...],
    right: list[SourceRange] | tuple[SourceRange, ...],
) -> list[SourceRange]:
    return merge_close_ranges([*left, *right], 0.0)
