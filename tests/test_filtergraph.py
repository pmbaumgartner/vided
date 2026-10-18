from vided.filtergraph import build_final_filtergraph
from vided.redactions import Rect, Redaction


def test_final_filtergraph_contains_crop_blur_and_overlay() -> None:
    graph = build_final_filtergraph(
        [
            Redaction(
                id="r1",
                start=1.0,
                end=2.0,
                rect=Rect(x=10, y=20, w=100, h=80),
                style={"type": "blur", "luma_radius": 18, "luma_power": 3},
            )
        ]
    )
    assert "crop=w=100:h=80:x=10:y=20" in graph
    assert (
        "boxblur=luma_radius=18:luma_power=3:chroma_radius=18:chroma_power=3:"
        "enable='between(t\\,1.000000\\,2.000000)'"
    ) in graph
    assert "overlay=x=10:y=20:eof_action=pass:enable='between(t\\,1.000000\\,2.000000)'" in graph
    assert "[vout]" in graph


def test_final_filtergraph_accepts_custom_labels() -> None:
    graph = build_final_filtergraph([], input_label="trimv", output_label="done")

    assert graph == "[trimv]setpts=PTS-STARTPTS[done]"


def test_chroma_radius_is_clamped_for_small_rectangles() -> None:
    graph = build_final_filtergraph(
        [
            Redaction(
                id="r1",
                start=1.0,
                end=2.0,
                rect=Rect(x=10, y=20, w=10, h=6),
                style={"type": "blur", "luma_radius": 99, "luma_power": 3},
            )
        ]
    )
    assert "boxblur=luma_radius=3:luma_power=3:chroma_radius=1:chroma_power=3" in graph


def test_empty_blur_style_uses_defaults() -> None:
    graph = build_final_filtergraph([Redaction("blur", 0, 1, Rect(0, 0, 100, 100), {})])
    assert "boxblur=luma_radius=18:luma_power=3:chroma_radius=18:chroma_power=3" in graph


def test_blur_accepts_zero_power() -> None:
    graph = build_final_filtergraph(
        [
            Redaction(
                "blur",
                0,
                1,
                Rect(0, 0, 100, 100),
                {"filter": "boxblur", "luma_radius": 1, "luma_power": 0},
            )
        ]
    )
    assert "boxblur=luma_radius=1:luma_power=0:chroma_radius=1:chroma_power=0" in graph


def test_solid_style_uses_safe_color_and_timing() -> None:
    graph = build_final_filtergraph(
        [Redaction("solid", 1, 2, Rect(10, 20, 100, 80), {"type": "solid", "color": "#ff0000@0.5"})]
    )
    assert "drawbox=x=10:y=20:w=100:h=80:color=#ff0000@0.5:t=fill" in graph
    assert "enable='between(t\\,1.000000\\,2.000000)'" in graph
    assert "boxblur" not in graph
    assert "null[vout]" in graph
