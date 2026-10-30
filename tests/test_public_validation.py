from __future__ import annotations

from pathlib import Path

import pytest

from helpers import video_info
from vided.errors import ValidationError
from vided.redactions import parse_redactions

VIDEO = video_info(Path("input/original.mp4"))
RECT = {"x": 0, "y": 0, "w": 10, "h": 10}


@pytest.mark.parametrize(
    "coords",
    [(-1, 0, 10, 10), (0, -1, 10, 10), (0, 0, 0, 10), (0, 0, 10, -1), (1911, 0, 10, 10)],
)
def test_redaction_document_rejects_invalid_geometry(coords: tuple[int, int, int, int]) -> None:
    rect = dict(zip(("x", "y", "w", "h"), coords, strict=True))
    with pytest.raises(ValidationError):
        _parse({"id": "r", "source_start": 0, "source_end": 1, "rect": rect})


@pytest.mark.parametrize("start,end", [(-1, 1), (2, 1), (1, 1), (0, float("inf"))])
def test_redaction_document_rejects_invalid_times(start: float, end: float) -> None:
    with pytest.raises(ValidationError):
        _parse({"id": "r", "source_start": start, "source_end": end, "rect": RECT})


@pytest.mark.parametrize(
    "override",
    [
        {"source_start": "invalid"},
        {"rect": {"x": "invalid", "y": 0, "w": 10, "h": 10}},
        {"rect": None},
        {"buffer_pre_seconds": -1},
    ],
)
def test_redaction_parser_normalizes_invalid_domain_inputs(override) -> None:
    with pytest.raises(ValidationError):
        _parse({"id": "r", "source_start": 0, "source_end": 1, "rect": RECT, **override})


def test_redaction_document_normalizes_invalid_schema_version() -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        parse_redactions({"timeline": "source", "schema_version": "invalid"}, VIDEO)


def _parse(item: dict) -> None:
    parse_redactions({"timeline": "source", "redactions": [item]}, VIDEO)
