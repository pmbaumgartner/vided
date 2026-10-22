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
    timeline: TrimTimeline = field(repr=False)
    index: int

    def __post_init__(self) -> None:
        if not 0 <= self.index < len(self.timeline.segments):
            raise ValidationError("trim span index is out of range")

    @property
    def segment(self) -> TrimSegment:
        return self.timeline.segments[self.index]

    @property
    def output_start(self) -> float:
        return self.timeline._output_ends[self.index - 1] if self.index else 0.0

    @property
    def output_end(self) -> float:
        return self.timeline._output_ends[self.index]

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
    spans: tuple[TimelineSpan, ...] = field(init=False, compare=False, repr=False)
    _output_ends: tuple[float, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "segments", tuple(self.segments))
        output_ends = []
        output = 0.0
        previous_end = 0.0
        for segment in self.segments:
            if segment.source_start < previous_end:
                raise ValidationError("trim segments must be ordered and nonoverlapping")
            end = output + segment.source_duration / segment.speed
            if not math.isfinite(end) or end <= output:
                raise ValidationError("trim output spans must be finite and advancing")
            output_ends.append(end)
            output = end
            previous_end = segment.source_end
        object.__setattr__(self, "_output_ends", tuple(output_ends))
        object.__setattr__(
            self, "spans", tuple(TimelineSpan(self, index) for index in range(len(self.segments)))
        )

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
        if boundary == "end":
            # Interval ends select the preceding span, including the final endpoint.
            for span in self.spans:
                if span.output_start < t <= span.output_end:
                    if t == span.output_end:
                        return span.source_end
                    return span.source_start + (t - span.output_start) * span.speed
            return None
        index = bisect_right(self._output_ends, t)
        if index < len(self.spans) and t >= 0:
            span = self.spans[index]
            return span.source_start + (t - span.output_start) * span.speed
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


def project_timeline(project: Mapping[str, Any]) -> TrimTimeline | None:
    """Missing metadata is identity; malformed metadata is an error."""
    if "trim_timeline" not in project:
        return None
    raw = project["trim_timeline"]
    if not isinstance(raw, Mapping):
        raise ValidationError("trim_timeline must be an object")
    return parse_trim_timeline(raw.get("segments"))


def require_project_timeline(
    project: Mapping[str, Any], *, missing_message: str = "Run vided trim first"
) -> TrimTimeline:
    """Load a saved timeline for features that require a prior trim."""
    timeline = project_timeline(project)
    if timeline is None:
        raise ValidationError(missing_message)
    return timeline


def build_trim_timeline(segments: Sequence[TrimSegment]) -> dict[str, Any]:
    return TrimTimeline(tuple(segments)).as_dict()


def timeline_fingerprint(trim_timeline: TrimTimeline | Mapping[str, Any]) -> str:
    timeline = (
        trim_timeline
        if isinstance(trim_timeline, TrimTimeline)
        else parse_trim_timeline(trim_timeline.get("segments"))
    )
    normalized = timeline.as_dict()["segments"]
    canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]
