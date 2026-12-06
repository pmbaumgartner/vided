from __future__ import annotations

import hashlib
import json
import math
from bisect import bisect_right
from dataclasses import asdict, dataclass, field
from typing import Literal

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
    """A retained segment placed on the output timeline."""

    index: int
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

    def to_output(self, source_time: float) -> float:
        return self.output_start + (source_time - self.source_start) / self.speed


@dataclass(frozen=True)
class TrimTimeline:
    segments: tuple[TrimSegment, ...]
    spans: tuple[TimelineSpan, ...] = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "segments", tuple(self.segments))
        if not self.segments:
            raise ValidationError("trim timeline needs at least one segment")
        spans = []
        output = 0.0
        previous_end = 0.0
        for index, segment in enumerate(self.segments):
            if segment.source_start < previous_end:
                raise ValidationError("trim segments must be ordered and nonoverlapping")
            end = output + segment.source_duration / segment.speed
            if not math.isfinite(end) or end <= output:
                raise ValidationError("trim output spans must be finite and advancing")
            spans.append(TimelineSpan(index, segment, output, end))
            output = end
            previous_end = segment.source_end
        object.__setattr__(self, "spans", tuple(spans))

    @property
    def id(self) -> str:
        """Identifies this trim, so the redaction editor and frame cache can detect a re-trim."""
        normalized = [asdict(segment) for segment in self.segments]
        canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()[:12]

    @property
    def output_duration(self) -> float:
        return self.spans[-1].output_end

    def point_to_output(self, source_time: float) -> float:
        """The output time showing `source_time`, or the next kept moment if the trim removed it.

        Source times after the last kept moment map to the output duration.
        """
        _validate_point(source_time)
        for span in self.spans:
            if source_time < span.source_end:
                return span.to_output(max(source_time, span.source_start))
        return self.output_duration

    def containing_source_span(self, source_time: float) -> TimelineSpan | None:
        _validate_point(source_time)
        index = bisect_right(self.spans, source_time, key=lambda s: s.source_start) - 1
        if index >= 0 and source_time < self.spans[index].source_end:
            return self.spans[index]
        return None

    def interval_to_output(
        self, source_start: float, source_end: float
    ) -> tuple[float, float] | None:
        """The output interval covering what the trim keeps of a source interval."""
        if not math.isfinite(source_start) or not math.isfinite(source_end):
            raise ValidationError("interval must be finite and advancing")
        if source_end <= source_start:
            raise ValidationError("interval must be finite and advancing")
        overlaps = [
            (
                s.to_output(max(source_start, s.source_start)),
                s.to_output(min(source_end, s.source_end)),
            )
            for s in self.spans
            if source_start < s.source_end and source_end > s.source_start
        ]
        return (overlaps[0][0], overlaps[-1][1]) if overlaps else None

    def to_source(
        self, output_time: float, *, boundary: Literal["start", "end"] = "start"
    ) -> float | None:
        """The source time shown at an output time; interval ends select the preceding span."""
        _validate_point(output_time)
        if boundary not in ("start", "end"):
            raise ValidationError("boundary must be start or end")
        if boundary == "end":
            for span in self.spans:
                if span.output_start < output_time <= span.output_end:
                    if output_time == span.output_end:
                        return span.source_end
                    return span.source_start + (output_time - span.output_start) * span.speed
            return None
        index = bisect_right(self.spans, output_time, key=lambda s: s.output_end)
        if index < len(self.spans) and output_time >= 0:
            span = self.spans[index]
            return span.source_start + (output_time - span.output_start) * span.speed
        return None


def _validate_point(t: float) -> None:
    if not math.isfinite(t):
        raise ValidationError("timeline point must be finite")
