from vided.filtergraph import build_final_filtergraph
from vided.overlays import Overlay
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
    assert (
        "overlay=x=10:y=20:format=yuv444:eof_action=pass:enable='between(t\\,1.000000\\,2.000000)'"
        in graph
    )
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
    assert "boxblur=luma_radius=3:luma_power=3:chroma_radius=3:chroma_power=3" in graph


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


def test_overlays_follow_redactions_with_input_indices_and_windows() -> None:
    graph = build_final_filtergraph(
        [
            Redaction("solid", 1, 2, Rect(0, 0, 100, 80), {"type": "solid"}),
            Redaction("blur", 1, 2, Rect(0, 0, 100, 80), {}),
        ],
        overlays=[Overlay("title", "Title", 1, 3), Overlay("lower-third", "Name", 4, 8)],
        overlay_input_start=2,
        input_label="trimv",
        output_label="done",
    )
    assert graph.index("drawbox=") < graph.index("boxblur=") < graph.index("[2:v]")
    assert "[2:v]format=rgba,fade=in:st=1.000000:d=0.25:alpha=1" in graph
    assert "fade=out:st=2.750000:d=0.25:alpha=1[ov0]" in graph
    assert "[redacted][ov0]overlay=0:0:eof_action=pass:shortest=1:" in graph
    assert "enable='between(t\\,1.000000\\,3.000000)'[composite0]" in graph
    assert "[3:v]format=rgba,fade=in:st=4.000000:d=0.25:alpha=1" in graph
    assert "fade=out:st=7.750000:d=0.25:alpha=1[ov1]" in graph
    assert "[composite0][ov1]overlay=" in graph
    assert "enable='between(t\\,4.000000\\,8.000000)'[done]" in graph


def test_encoded_blur_covers_odd_edges_without_spilling(tmp_path) -> None:
    import shutil
    import subprocess

    import pytest

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is required")

    def run(*args: str) -> bytes:
        return subprocess.run(
            ["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True
        ).stdout

    # Lossless 4:2:0 source: asymmetric high-frequency luma and neutral chroma.
    # Compare decoded encoded pixels, including disabled frames and every outside pixel.
    plane = bytes(30 + (x * 73 + y * 37 + x * y * 11) % 190 for y in range(64) for x in range(64))
    frame = plane + bytes([128]) * 2048
    raw = tmp_path / "source.yuv"
    raw.write_bytes(frame * 4)
    source = tmp_path / "source.mkv"
    run(
        "-f",
        "rawvideo",
        "-pixel_format",
        "yuv420p",
        "-video_size",
        "64x64",
        "-framerate",
        "1",
        "-i",
        str(raw),
        "-c:v",
        "ffv1",
        str(source),
    )

    for width, height in [(21, 21), (3, 5)]:
        rect = Rect(11, 11, width, height)
        graph = build_final_filtergraph([Redaction("r", 1, 2, rect, {})])
        output = tmp_path / f"blur-{width}-{height}.mkv"
        run(
            "-i",
            str(source),
            "-filter_complex",
            graph,
            "-map",
            "[vout]",
            "-c:v",
            "ffv1",
            "-pix_fmt",
            "yuv420p",
            str(output),
        )
        decoded = run("-i", str(output), "-f", "rawvideo", "-pix_fmt", "yuv420p", "-")
        assert len(decoded) == len(frame) * 4
        for t in range(4):
            actual = decoded[t * len(frame) : (t + 1) * len(frame)]
            if t not in (1, 2):
                assert actual == frame
                continue
            changed = {
                (index % 64, index // 64)
                for index, (before, after) in enumerate(zip(plane, actual[:4096], strict=True))
                if before != after
            }
            region = {(x, y) for y in range(11, 11 + height) for x in range(11, 11 + width)}
            assert changed <= region
            for edge in (
                {(11, y) for y in range(11, 11 + height)},
                {(10 + width, y) for y in range(11, 11 + height)},
                {(x, 11) for x in range(11, 11 + width)},
                {(x, 10 + height) for x in range(11, 11 + width)},
            ):
                assert changed & edge
            assert actual[4096:] == frame[4096:]
