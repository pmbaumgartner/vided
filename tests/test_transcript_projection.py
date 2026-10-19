import hashlib

import pytest

from vided.trim_timeline import (
    TrimTimeline,
    parse_trim_timeline,
    timeline_fingerprint,
)
from vided.trim_timeline import TrimSegment, build_trim_timeline


@pytest.fixture
def segments() -> TrimTimeline:
    timeline = build_trim_timeline(
        [
            TrimSegment(source_start=2.0, source_end=6.0),
            TrimSegment(source_start=8.0, source_end=24.0, speed=8.0, mute_audio=True),
            TrimSegment(source_start=24.0, source_end=28.0),
        ]
    )
    return parse_trim_timeline(timeline["segments"])


@pytest.mark.parametrize(
    ("source", "output"),
    [(2.0, 0.0), (5.0, 3.0), (8.0, 4.0), (16.0, 5.0), (24.0, 6.0), (27.0, 9.0)],
)
def test_projects_retained_times(segments, source, output) -> None:
    assert segments.project_point(source) == pytest.approx(output)


@pytest.mark.parametrize("t", [0.0, 6.0, 7.0, 28.0, 30.0])
def test_removed_times_have_no_projection(segments, t) -> None:
    assert segments.project_point(t) is None
    assert segments.containing_source_span(t) is None


def test_empty_timeline_keeps_nothing() -> None:
    assert TrimTimeline(()).project_point(3.0) is None


def test_muted_times_are_projected_but_identifiable(segments) -> None:
    muted = segments.containing_source_span(16.0)
    assert muted is not None and muted.mute_audio
    assert segments.project_point(16.0) == 5.0
    # At a shared boundary, the following segment owns the time.
    audible = segments.containing_source_span(24.0)
    assert audible is not None and not audible.mute_audio


def test_fingerprint_uses_canonical_segment_json() -> None:
    timeline = build_trim_timeline([TrimSegment(source_start=2.0, source_end=6.0)])
    reordered = {
        "segments": [dict(reversed(list(timeline["segments"][0].items())))],
        "schema_version": 99,
    }
    canonical = b'[{"mute_audio":false,"source_end":6.0,"source_start":2.0,"speed":1.0}]'
    fingerprint = timeline_fingerprint(timeline)
    assert fingerprint == hashlib.sha256(canonical).hexdigest()[:12]
    assert timeline_fingerprint(reordered) == fingerprint


@pytest.mark.parametrize(
    "changed",
    [
        TrimSegment(source_start=3.0, source_end=7.0),
        TrimSegment(source_start=2.0, source_end=7.0),
        TrimSegment(source_start=2.0, source_end=6.0, speed=8.0),
        TrimSegment(source_start=2.0, source_end=6.0, mute_audio=True),
    ],
)
def test_fingerprint_changes_with_timeline(changed) -> None:
    original = build_trim_timeline([TrimSegment(source_start=2.0, source_end=6.0)])
    assert timeline_fingerprint(build_trim_timeline([changed])) != timeline_fingerprint(original)
