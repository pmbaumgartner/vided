import json
import math

import pytest

from vided.errors import ValidationError
from vided.trim_timeline import (
    TrimSegment,
    TrimTimeline,
    parse_trim_timeline,
    timeline_fingerprint,
    project_timeline,
    require_project_timeline,
)


def test_project_timeline_missing_and_required():
    assert project_timeline({}) is None
    with pytest.raises(ValidationError, match="Run vided trim first"):
        require_project_timeline({})
    with pytest.raises(ValidationError, match="Run vided trim before defining output sections"):
        require_project_timeline(
            {}, missing_message="Run vided trim before defining output sections"
        )


def test_project_loaders_parse_saved_timeline():
    timeline = TrimTimeline((TrimSegment(1, 5, 2, True),))
    cfg = {"trim_timeline": timeline.as_dict()}
    assert project_timeline(cfg) == timeline
    assert require_project_timeline(cfg) == timeline


@pytest.mark.parametrize("raw", [None, "invalid", [], {"segments": []}])
def test_project_loaders_reject_malformed_metadata(raw):
    for loader in (project_timeline, require_project_timeline):
        with pytest.raises(ValidationError, match="trim_timeline"):
            loader({"trim_timeline": raw})


def test_precise_roundtrip():
    timeline = TrimTimeline((TrimSegment(0, 3600, 1.23456789),))
    restored = parse_trim_timeline(json.loads(json.dumps(timeline.as_dict()))["segments"])
    assert restored == timeline
    assert restored.output_duration == 3600 / 1.23456789
    output = restored.project_point(3599)
    assert output is not None
    assert restored.inverse_point(output) == pytest.approx(3599)
    assert timeline_fingerprint(restored) == timeline_fingerprint(timeline.as_dict())


def test_timeline_owns_immutable_decisions_and_derived_placements():
    from dataclasses import FrozenInstanceError

    segments = [TrimSegment(2, 6), TrimSegment(8, 12, 2, True)]
    timeline = TrimTimeline(tuple(segments))
    segments.clear()
    span = timeline.spans[1]
    assert span.segment is timeline.segments[1]
    assert (span.output_start, span.output_end, span.mute_audio) == (4, 6, True)
    with pytest.raises(FrozenInstanceError):
        setattr(span, "output_start", 99)
    with pytest.raises(FrozenInstanceError):
        setattr(span.segment, "speed", 99)
    assert timeline.project_interval(0, 20) == (0, 6)
    assert timeline.project_interval(10, 20) == (5, 6)
    assert timeline.project_interval(12, 20) is None


def test_interval_and_inverse_boundaries():
    timeline = TrimTimeline((TrimSegment(2, 6), TrimSegment(8, 12, 2)))
    assert timeline.project_interval(3, 10) == (1, 5)
    assert timeline.project_interval(6, 8) is None
    assert timeline.inverse_point(0) == 2
    assert timeline.inverse_point(-1) is None
    assert timeline.inverse_point(4) == 8
    assert timeline.inverse_point(6) is None
    assert timeline.inverse_point(4, boundary="start") == 8
    assert timeline.inverse_point(4, boundary="end") == 6
    assert timeline.inverse_point(6, boundary="end") == 12
    assert timeline.inverse_point(7) is None


@pytest.mark.parametrize(
    "raw",
    [
        [],
        [{"source_start": math.nan, "source_end": 2}],
        [{"source_start": 0, "source_end": math.inf}],
        [{"source_start": -1, "source_end": 2}],
        [{"source_start": 0, "source_end": 0}],
        [{"source_start": 0, "source_end": 1, "speed": 0}],
        [{"source_start": 0, "source_end": 1, "speed": math.nan}],
        [{"source_start": 0, "source_end": 1, "speed": math.inf}],
        [{"source_start": 4, "source_end": 6}, {"source_start": 0, "source_end": 2}],
        [{"source_start": 0, "source_end": 2}, {"source_start": 1, "source_end": 3}],
        [{"source_start": 0, "source_end": 1e308, "speed": 1e-308}],
    ],
)
def test_invalid_mapping(raw):
    with pytest.raises(ValidationError):
        parse_trim_timeline(raw)


def test_normalized_fingerprint():
    assert timeline_fingerprint(
        {"segments": [{"source_start": 0, "source_end": 2}]}
    ) == timeline_fingerprint(TrimTimeline((TrimSegment(0.0, 2.0),)).as_dict())


def test_empty_timeline_cannot_be_persisted_or_rendered():
    from vided.trimmer import build_trim_filtergraph

    with pytest.raises(ValidationError):
        TrimTimeline(()).as_dict()
    with pytest.raises(ValidationError):
        build_trim_filtergraph([], has_audio=False)


def test_output_span_must_advance_at_large_offsets():
    with pytest.raises(ValidationError):
        TrimTimeline((TrimSegment(0, 1e20), TrimSegment(1e20, 1e20 + 1e6, 1e30)))
