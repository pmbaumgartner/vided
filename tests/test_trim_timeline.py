import math

import pytest

from vided.errors import ValidationError
from vided.trim_timeline import TrimSegment, TrimTimeline, timeline_fingerprint


def test_long_fractional_speed_projects_precisely():
    timeline = TrimTimeline((TrimSegment(0, 3600, 1.23456789),))
    assert timeline.output_duration == 3600 / 1.23456789
    output = timeline.project_point(3599)
    assert output is not None
    assert timeline.inverse_point(output) == pytest.approx(3599)


def test_timeline_places_segments_on_the_output():
    timeline = TrimTimeline((TrimSegment(2, 6), TrimSegment(8, 12, 2, True)))
    span = timeline.spans[1]
    assert (span.output_start, span.output_end, span.mute_audio) == (4, 6, True)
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
        TrimTimeline(tuple(TrimSegment(**item) for item in raw))


def test_normalized_fingerprint():
    assert timeline_fingerprint(TrimTimeline((TrimSegment(0, 2),))) == timeline_fingerprint(
        TrimTimeline((TrimSegment(0.0, 2.0),))
    )


def test_empty_timeline_rejected():
    with pytest.raises(ValidationError):
        TrimTimeline(())


def test_output_span_must_advance_at_large_offsets():
    with pytest.raises(ValidationError):
        TrimTimeline((TrimSegment(0, 1e20), TrimSegment(1e20, 1e20 + 1e6, 1e30)))
