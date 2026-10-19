from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import math
from typing import Any, Literal

from .errors import ValidationError


@dataclass(frozen=True)
class TrimSegment:
    source_start: float
    source_end: float
    speed: float = 1.0
    mute_audio: bool = False

    def __post_init__(self) -> None:
        for name in ("source_start", "source_end", "speed"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValidationError(f"trim segment {name} must be finite")
            object.__setattr__(self, name, float(value) if value != 0 else 0.0)
        if self.source_start < 0 or self.source_end <= self.source_start:
            raise ValidationError("trim segment requires 0 <= source_start < source_end")
        if self.speed <= 0:
            raise ValidationError("trim segment speed must be greater than 0")
        if not isinstance(self.mute_audio, bool):
            raise ValidationError("trim segment mute_audio must be boolean")

    @property
    def source_duration(self) -> float:
        return self.source_end - self.source_start


@dataclass(frozen=True)
class TimelineSpan:
    segment: TrimSegment
    output_start: float
    output_end: float

    @property
    def source_start(self) -> float:
        return self.segment.source_start

    @property
    def source_end(self) -> float:
        return self.segment.source_end

    @property
    def speed(self) -> float:
        return self.segment.speed

    @property
    def mute_audio(self) -> bool:
        return self.segment.mute_audio

    @property
    def output_duration(self) -> float:
        return self.output_end - self.output_start


@dataclass(frozen=True)
class TrimTimeline:
    segments: tuple[TrimSegment, ...]
    spans: tuple[TimelineSpan, ...] = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "segments", tuple(self.segments))
        spans = []
        output = 0.0
        previous_end = 0.0
        for segment in self.segments:
            if segment.source_start < previous_end:
                raise ValidationError("trim segments must be ordered and nonoverlapping")
            end = output + segment.source_duration / segment.speed
            if not math.isfinite(end) or end <= output:
                raise ValidationError("trim output spans must be finite and advancing")
            spans.append(TimelineSpan(segment, output, end))
            output = end
            previous_end = segment.source_end
        object.__setattr__(self, "spans", tuple(spans))

    @property
    def output_duration(self) -> float:
        return self.spans[-1].output_end if self.spans else 0.0

    def containing_source_span(self, t: float) -> TimelineSpan | None:
        _validate_point(t)
        index = bisect_right(self.spans, t, key=lambda s: s.source_start) - 1
        if index >= 0 and t < self.spans[index].source_end:
            return self.spans[index]
        return None

    def project_point(self, t: float) -> float | None:
        span = self.containing_source_span(t)
        if span is None:
            return None
        return span.output_start + (t - span.source_start) / span.speed

    def project_interval(self, start: float, end: float) -> tuple[float, float] | None:
        if not math.isfinite(start) or not math.isfinite(end) or end <= start:
            raise ValidationError("interval must be finite and advancing")
        overlaps = [
            (
                s.output_start + (max(start, s.source_start) - s.source_start) / s.speed,
                s.output_start + (min(end, s.source_end) - s.source_start) / s.speed,
            )
            for s in self.spans
            if start < s.source_end and end > s.source_start
        ]
        return (overlaps[0][0], overlaps[-1][1]) if overlaps else None

    def inverse_point(
        self, t: float, *, boundary: Literal["start", "end"] = "start"
    ) -> float | None:
        _validate_point(t)
        if boundary not in ("start", "end"):
            raise ValidationError("boundary must be start or end")
        for s in self.spans if boundary == "end" else reversed(self.spans):
            if s.output_start <= t <= s.output_end:
                return s.source_start + (t - s.output_start) * s.speed
        return None

    def as_dict(self) -> dict[str, Any]:
        if not self.segments:
            raise ValidationError("empty trim timeline cannot be persisted")
        return {
            "segments": [
                dict(
                    source_start=s.source_start,
                    source_end=s.source_end,
                    speed=s.speed,
                    mute_audio=s.mute_audio,
                )
                for s in self.segments
            ]
        }


def _validate_point(t: float) -> None:
    if not math.isfinite(t):
        raise ValidationError("timeline point must be finite")


def parse_trim_timeline(raw: Any) -> TrimTimeline:
    if not isinstance(raw, list) or not raw:
        raise ValidationError("trim_timeline segments must be a nonempty list")
    segments = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValidationError("trim_timeline segment must be an object")
        try:
            segments.append(TrimSegment(**item))
        except TypeError as exc:
            raise ValidationError(f"invalid trim_timeline segment: {exc}") from exc
    return TrimTimeline(tuple(segments))


def build_trim_timeline(segments: Sequence[TrimSegment]) -> dict[str, Any]:
    return TrimTimeline(tuple(segments)).as_dict()


def timeline_fingerprint(trim_timeline: Mapping[str, Any]) -> str:
    normalized = parse_trim_timeline(trim_timeline.get("segments")).as_dict()["segments"]
    canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]
