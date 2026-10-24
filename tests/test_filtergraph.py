import shutil
import subprocess

import pytest

from vided.filtergraph import build_final_filtergraph
from vided.overlays import Overlay
from vided.redactions import Rect, Redaction


def _render_graph(graph: str, *, output: str = "vout", extra_inputs: tuple[str, ...] = ()) -> bytes:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is required")
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=black:s=160x120:r=4:d=4",
            *extra_inputs,
            "-filter_complex",
            graph,
            "-map",
            f"[{output}]",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ],
        check=True,
        capture_output=True,
        timeout=15,
    ).stdout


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
    # Odd-edge, outside-region and disabled-frame pixels are covered by
    # test_encoded_blur_covers_odd_edges_without_spilling below.
    assert len(_render_graph(graph)) == 160 * 120 * 3 * 16


def test_final_filtergraph_accepts_custom_labels() -> None:
    graph = build_final_filtergraph([], input_label="trimv", output_label="done")

    pixels = _render_graph("[0:v]null[trimv];" + graph, output="done")
    assert len(pixels) == 160 * 120 * 3 * 16
    assert max(pixels) == 0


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
    assert len(_render_graph(graph)) == 160 * 120 * 3 * 16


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
    pixels = _render_graph(graph)
    assert len(pixels) == 160 * 120 * 3 * 16
    for frame in range(16):
        offset = frame * 160 * 120 * 3
        for x, y in [(9, 20), (10, 20), (109, 99), (110, 99), (50, 50)]:
            start = offset + (y * 160 + x) * 3
            rgb = pixels[start : start + 3]
            protected = 4 <= frame <= 8 and 10 <= x < 110 and 20 <= y < 100
            if protected:
                assert 150 <= rgb[0] <= 230
                assert max(rgb[1:]) < 20
            else:
                assert max(rgb) < 20


def test_overlays_follow_redactions_with_input_indices_and_windows(tmp_path) -> None:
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
    assert max(graph.index("drawbox="), graph.index("boxblur=")) < graph.index("[2:v]")
    assert "[2:v]format=rgba,fade=in:st=1.000000:d=0.25:alpha=1" in graph
    assert "fade=out:st=2.750000:d=0.25:alpha=1" in graph
    assert "overlay=0:0:eof_action=pass:shortest=1:" in graph
    assert "enable='between(t\\,1.000000\\,3.000000)'" in graph
    assert "[3:v]format=rgba,fade=in:st=4.000000:d=0.25:alpha=1" in graph
    assert "fade=out:st=7.750000:d=0.25:alpha=1" in graph
    assert "enable='between(t\\,4.000000\\,8.000000)'" in graph

    from PIL import Image

    green = tmp_path / "green.png"
    blue = tmp_path / "blue.png"
    Image.new("RGBA", (160, 120), (0, 255, 0, 255)).save(green)
    Image.new("RGBA", (160, 120), (0, 0, 255, 255)).save(blue)
    pixels = _render_graph(
        "[0:v]null[trimv];" + graph,
        output="done",
        extra_inputs=(
            "-f",
            "lavfi",
            "-i",
            "color=black:s=160x120:r=4:d=4",
            "-loop",
            "1",
            "-framerate",
            "4",
            "-i",
            str(green),
            "-loop",
            "1",
            "-framerate",
            "4",
            "-i",
            str(blue),
        ),
    )
    # Looping overlay assets must neither truncate nor extend the finite main.
    assert len(pixels) == 160 * 120 * 3 * 16
    for frame in [0, 6, 14]:
        offset = (frame * 160 * 120 + 40 * 160 + 40) * 3
        r, g, b = pixels[offset : offset + 3]
        if frame == 6:
            assert g > 230 and r < 20 and b < 20  # overlay survives redactions
        else:
            assert max(r, g, b) < 20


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
