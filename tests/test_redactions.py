from __future__ import annotations


import pytest

from helpers import video_info

from vided.errors import ValidationError
from vided.redactions import (
    BlurStyle,
    SolidStyle,
    apply_editor_view,
    editor_view,
    parse_redactions,
    resolve_redactions,
)
from vided.trim_timeline import TrimSegment, TrimTimeline

VIDEO = video_info(duration=30.0)
RECT = {"x": 0, "y": 0, "w": 10, "h": 10}


def test_document_keeps_selected_times_and_applies_buffers() -> None:
    payload = {
        "timeline": "source",
        "schema_version": 1,
        "defaults": {"buffer_pre": 0.25, "buffer_post": 0.5},
        "redactions": [
            {
                "id": "face",
                "source_start": 2.0,
                "source_end": 3.0,
                "buffer_pre": 0.75,
                "rect": {"x": 10, "y": 20, "w": 100, "h": 80},
            }
        ],
    }

    document = parse_redactions(payload, VIDEO)
    rendered = resolve_redactions(document, None)

    assert document.as_dict()["redactions"] == payload["redactions"]
    assert (rendered[0].start, rendered[0].end) == (1.25, 3.5)


INVALID_STYLES = [
    (None, "style"),
    ("blur", "style"),
    ([], "style"),
    ({"type": "pixelate"}, "style.type"),
    ({"type": None}, "style.type"),
    ({"filter": "gblur"}, "style.filter"),
    ({"filter": None}, "style.filter"),
    ({"luma_radius": "3"}, "style.luma_radius"),
    ({"luma_radius": 1.5}, "style.luma_radius"),
    ({"luma_power": True}, "style.luma_power"),
    ({"luma_power": -1}, "style.luma_power"),
    ({"luma_power": float("nan")}, "style.luma_power"),
    ({"luma_radius": 0}, "style.luma_radius"),
    *[
        ({"type": "solid", "color": value}, "style.color")
        for value in (None, 3, "", "red;null", "red\n")
    ],
]


@pytest.mark.parametrize(("style", "field"), INVALID_STYLES)
def test_document_rejects_invalid_style(style, field) -> None:
    item = {"id": "face", "source_start": 0, "source_end": 1, "rect": RECT, "style": style}
    with pytest.raises(ValidationError) as exc:
        parse_redactions({"schema_version": 1, "timeline": "source", "redactions": [item]}, VIDEO)
    assert "face" in str(exc.value)
    assert field in str(exc.value)


@pytest.mark.parametrize(
    ("style", "field"), [("blur", "style"), ({"luma_radius": "3"}, "style.luma_radius")]
)
def test_empty_document_rejects_invalid_default_style(style, field) -> None:
    with pytest.raises(ValidationError) as exc:
        parse_redactions(
            {
                "schema_version": 1,
                "timeline": "source",
                "defaults": {"style": style},
                "redactions": [],
            },
            VIDEO,
        )
    assert f"defaults.{field}" in str(exc.value)


def test_items_without_style_follow_default_style() -> None:
    item = {"source_start": 0, "source_end": 1, "rect": RECT}
    document = parse_redactions(
        {
            "schema_version": 1,
            "timeline": "source",
            "defaults": {"style": {"type": "solid", "color": "red"}},
            "redactions": [{**item, "id": "a"}, {**item, "id": "b", "style": {"type": "blur"}}],
        },
        VIDEO,
    )
    resolved = resolve_redactions(document, None)
    assert [r.style for r in resolved] == [SolidStyle("red"), BlurStyle()]
    assert "style" not in document.as_dict()["redactions"][0]


def test_source_projection_buffers_and_retrim() -> None:
    document = parse_redactions(
        {
            "schema_version": 1,
            "timeline": "source",
            "defaults": {"buffer_pre": 0.5, "buffer_post": 0.5},
            "redactions": [{"id": "r", "source_start": 9, "source_end": 15, "rect": RECT}],
        },
        VIDEO,
    )
    timeline = TrimTimeline((TrimSegment(5, 10), TrimSegment(14, 22, 2, True)))
    resolved = resolve_redactions(document, timeline)
    assert (resolved[0].start, resolved[0].end) == (3.5, 6)
    # Equal output duration is not equivalent source footage.
    retrim = TrimTimeline((TrimSegment(8, 17),))
    resolved = resolve_redactions(document, retrim)
    assert (resolved[0].start, resolved[0].end) == (0.5, 7.5)
    assert resolve_redactions(document, TrimTimeline((TrimSegment(20, 29),))) == []


@pytest.mark.parametrize(
    "data",
    [
        {"redactions": []},
        {"timeline": "output"},
        {
            "schema_version": 1,
            "timeline": "source",
            "redactions": [{"id": "r", "start": 0, "end": 1, "rect": RECT}],
        },
        {"schema_version": 1, "timeline": "source", "redaction": []},
    ],
)
def test_rejects_documents_that_are_not_source_time_redactions(data) -> None:
    with pytest.raises(ValidationError):
        parse_redactions(data, VIDEO)


@pytest.mark.parametrize("ids", [(None, "b"), ("", "b"), ("same", "same")])
def test_redaction_ids_are_required_and_unique(ids) -> None:
    items = [
        {"source_start": 1, "source_end": 2, "rect": RECT} | ({} if rid is None else {"id": rid})
        for rid in ids
    ]
    with pytest.raises(ValidationError, match="id"):
        parse_redactions({"schema_version": 1, "timeline": "source", "redactions": items}, VIDEO)


def test_editor_roundtrip_keeps_redactions_hidden_by_the_trim() -> None:
    timeline = TrimTimeline((TrimSegment(0, 10), TrimSegment(20, 30)))
    document = parse_redactions(
        {
            "schema_version": 1,
            "timeline": "source",
            "redactions": [
                {"id": "shown", "source_start": 1.0, "source_end": 2.0, "rect": RECT},
                {"id": "cut", "source_start": 12.0, "source_end": 15.0, "rect": RECT},
            ],
        },
        VIDEO,
    )
    view = editor_view(document, timeline)
    assert [item["id"] for item in view["redactions"]] == ["shown"]

    saved = apply_editor_view(view, document, timeline)
    assert {(r.id, r.source_start, r.source_end) for r in saved.redactions} == {
        ("shown", 1.0, 2.0),
        ("cut", 12.0, 15.0),
    }
    # An edited item cannot replace a hidden one by reusing its id.
    view["redactions"][0]["id"] = "cut"
    with pytest.raises(ValidationError, match="unique"):
        apply_editor_view(view, document, timeline)


def test_editor_inverse_boundaries_and_geometry_roundtrip() -> None:
    timeline = TrimTimeline((TrimSegment(2, 4), TrimSegment(8, 12, speed=2, mute_audio=True)))
    source = parse_redactions(
        {
            "schema_version": 1,
            "timeline": "source",
            "redactions": [
                {"id": "r", "source_start": 1, "source_end": 10, "rect": {"w": 2, "h": 2}}
            ],
        },
        VIDEO,
    )
    view = editor_view(source, timeline)
    item = view["redactions"][0]
    assert (item["output_start"], item["output_end"]) == (0, 3)
    item["rect"] = {"w": 3, "h": 3}
    saved = apply_editor_view(view, source, timeline).redactions[0]
    assert (saved.source_start, saved.source_end) == (1, 10)
    item["output_start"] = 2
    assert apply_editor_view(view, source, timeline).redactions[0].source_start == 8
    item["output_start"] = 0
    item["output_end"] = 2
    assert apply_editor_view(view, source, timeline).redactions[0].source_end == 4

    # A newly drawn selection uses the later side of the cut and traverses
    # the sped-up segment. Reloading must show the exact authored interval.
    view["redactions"] = [
        {
            "id": "new",
            "output_start": 2,
            "output_end": 4,
            "rect": {"w": 3, "h": 3},
        }
    ]
    saved_document = apply_editor_view(view, source, timeline)
    saved = saved_document.redactions[0]
    assert (saved.source_start, saved.source_end) == (8, 12)
    reloaded = editor_view(saved_document, timeline)["redactions"][0]
    assert (reloaded["output_start"], reloaded["output_end"]) == (2, 4)
