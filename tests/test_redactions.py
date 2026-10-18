from __future__ import annotations

import pytest

from vided.errors import ValidationError
from vided.filtergraph import build_final_filtergraph
from vided.redactions import Rect, Redaction, resolve_redactions, validate_redaction_document


def test_validate_redaction_document_preserves_selected_times_and_buffers() -> None:
    payload = {
        "schema_version": 1,
        "video": {"width": 1920, "height": 1080, "duration": 10.0},
        "defaults": {"buffer_pre_seconds": 0.25, "buffer_post_seconds": 0.5},
        "redactions": [
            {
                "id": "face",
                "selected_start_seconds": 2.0,
                "selected_end_seconds": 3.0,
                "buffer_pre_seconds": 0.75,
                "rect": {"x": 10, "y": 20, "w": 100, "h": 80},
            }
        ],
    }

    document = validate_redaction_document(payload)
    rendered = resolve_redactions(payload)

    assert document.data is payload
    assert document.redactions[0]["selected_start_seconds"] == 2.0
    assert document.redactions[0]["buffer_pre_seconds"] == 0.75
    assert rendered[0].start == 1.25
    assert rendered[0].end == 3.5
    assert "between(t\\,1.250000\\,3.500000)" in build_final_filtergraph(rendered)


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


def test_direct_redaction_rejects_invalid_blur_parameter() -> None:
    with pytest.raises(ValidationError, match=r"face: style.luma_radius"):
        Redaction("face", 0, 1, Rect(0, 0, 10, 10), {"luma_radius": "3"})


@pytest.mark.parametrize(("style", "field"), INVALID_STYLES)
def test_document_rejects_invalid_style(style, field) -> None:
    with pytest.raises(ValidationError) as exc:
        validate_redaction_document(
            {
                "redactions": [
                    {
                        "id": "face",
                        "start": 0,
                        "end": 1,
                        "rect": {"w": 10, "h": 10},
                        "style": style,
                    }
                ]
            }
        )
    assert "face" in str(exc.value)
    assert field in str(exc.value)


@pytest.mark.parametrize(
    ("style", "field"), [("blur", "style"), ({"luma_radius": "3"}, "style.luma_radius")]
)
def test_empty_document_rejects_invalid_default_style(style, field) -> None:
    with pytest.raises(ValidationError) as exc:
        validate_redaction_document({"defaults": {"style": style}, "redactions": []})
    assert f"defaults.{field}" in str(exc.value)


def test_style_defaults_and_explicit_empty_style() -> None:
    item = {"start": 0, "end": 1, "rect": {"w": 10, "h": 10}}
    payload = {
        "defaults": {"style": {"type": "solid", "color": "red"}},
        "redactions": [item, {**item, "style": {}}, {**item, "style": {"type": "blur"}}],
    }
    resolved = resolve_redactions(payload)
    assert resolved[0].style == {"type": "solid", "color": "red"}
    assert resolved[1].style == {"type": "solid", "color": "red"}
    assert resolved[2].style == {"type": "blur"}
    validate_redaction_document({"defaults": {"style": {}}})
