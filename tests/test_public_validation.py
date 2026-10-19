from __future__ import annotations

import pytest

from vided.errors import ValidationError, VidedError
from vided.frames import FrameExtractionOptions, resolve_frame_extraction_options
from vided.redactions import Rect, Redaction, resolve_redactions, validate_redaction_document


@pytest.mark.parametrize("interval,width", [(0, 640), (1, 0), (float("nan"), 640)])
def test_frame_options_validate_at_construction(interval: float, width: int) -> None:
    with pytest.raises(ValidationError):
        FrameExtractionOptions(interval, width)


def test_frame_settings_normalize_numeric_parse_failures() -> None:
    with pytest.raises(ValidationError) as caught:
        resolve_frame_extraction_options({"frames": {"interval_seconds": "invalid"}})
    assert isinstance(caught.value, VidedError)


@pytest.mark.parametrize(
    "coords", [(-1, 0, 10, 10), (0, -1, 10, 10), (0, 0, 0, 10), (0, 0, 10, -1)]
)
def test_rect_validates_at_construction(coords: tuple[int, int, int, int]) -> None:
    with pytest.raises(ValidationError):
        Rect(*coords)


@pytest.mark.parametrize("start,end", [(-1, 1), (2, 1), (1, 1), (0, float("inf"))])
def test_redaction_validates_at_construction(start: float, end: float) -> None:
    with pytest.raises(ValidationError):
        Redaction("face", start, end, Rect(0, 0, 10, 10), {"type": "blur"})


@pytest.mark.parametrize("parser", [resolve_redactions, validate_redaction_document])
@pytest.mark.parametrize(
    "override",
    [
        {"source_start": "invalid"},
        {"rect": {"x": "invalid", "y": 0, "w": 10, "h": 10}},
        {"rect": None},
        {"source_start": 2, "source_end": 1},
        {"source_start": -1},
        {"effective_start_seconds": -1},
        {"buffer_pre_seconds": -1},
    ],
)
def test_redaction_parsers_normalize_invalid_domain_inputs(parser, override) -> None:
    item = {"source_start": 0, "source_end": 1, "rect": {"x": 0, "y": 0, "w": 10, "h": 10}}
    item.update(override)
    with pytest.raises(ValidationError):
        parser({"timeline": "source", "redactions": [item]})


def test_redaction_document_normalizes_invalid_schema_version() -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        validate_redaction_document({"timeline": "source", "schema_version": "invalid"})
