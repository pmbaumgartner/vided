from __future__ import annotations

from pathlib import Path

import pytest

from PIL import Image

from helpers import BasicProject, video_info, write_trim_timeline
from vided import contact_sheet
from vided.contact_sheet import (
    NORMAL_BORDER,
    REDACTION_BORDER,
    compose_contact_sheet,
    frame_overlaps_redaction,
    redactions_at_timestamp,
    render_contact_sheet,
)
from vided.project import read_json, write_json
from vided.trim_timeline import TrimSegment, timeline_fingerprint
from vided.redactions import Rect, Redaction


def test_frame_overlap_uses_half_open_redaction_ranges() -> None:
    redactions = [
        Redaction(
            id="r1",
            start=1.0,
            end=2.0,
            rect=Rect(x=0, y=0, w=10, h=10),
            style={"type": "blur"},
        )
    ]

    assert not frame_overlaps_redaction(0.99, redactions)
    assert frame_overlaps_redaction(1.0, redactions)
    assert not frame_overlaps_redaction(2.0, redactions)
    assert not frame_overlaps_redaction(2.01, redactions)
    assert redactions_at_timestamp(1.0, redactions) == redactions
    assert redactions_at_timestamp(2.0, redactions) == []


def test_compose_contact_sheet_highlights_redacted_frames(tmp_path) -> None:
    first = tmp_path / "frame_000001.jpg"
    second = tmp_path / "frame_000002.jpg"
    Image.new("RGB", (100, 80), (10, 20, 30)).save(first)
    Image.new("RGB", (100, 80), (40, 50, 60)).save(second)
    output = tmp_path / "sheet.png"

    compose_contact_sheet(
        [first, second],
        timestamps=[1.0, 4.0],
        redactions=[
            Redaction(
                id="r1",
                start=0.5,
                end=1.5,
                rect=Rect(x=0, y=0, w=10, h=10),
                style={"type": "blur"},
            )
        ],
        output=output,
    )

    with Image.open(output) as sheet:
        rgb = sheet.convert("RGB")
        red = _hex_to_rgb(REDACTION_BORDER)
        normal = _hex_to_rgb(NORMAL_BORDER)
        assert rgb.getpixel((16, 16)) == red
        assert rgb.getpixel((140, 16)) == normal
        assert rgb.getpixel((90, 30)) == (10, 20, 30)
        assert any(
            rgb.getpixel((x, y)) != (10, 20, 30) for x in range(30, 96) for y in range(66, 98)
        )


def test_compose_contact_sheet_draws_preview_rectangles(tmp_path) -> None:
    frame = tmp_path / "frame_000001.jpg"
    Image.new("RGB", (100, 80), (10, 20, 30)).save(frame)
    output = tmp_path / "sheet.png"

    compose_contact_sheet(
        [frame],
        timestamps=[1.0],
        redactions=[
            Redaction(
                id="r1",
                start=0.5,
                end=1.5,
                rect=Rect(x=20, y=20, w=40, h=40),
                style={"type": "blur"},
            )
        ],
        output=output,
        draw_redaction_rectangles=True,
        video_size=(200, 160),
    )

    with Image.open(output) as sheet:
        rgb = sheet.convert("RGB")
        interior = rgb.getpixel((40, 40))
        assert rgb.getpixel((32, 32)) == _hex_to_rgb(REDACTION_BORDER)
        assert interior != (10, 20, 30)
        assert interior != _hex_to_rgb(REDACTION_BORDER)


def test_preview_blur_only_changes_redaction_region() -> None:
    image = Image.new("RGB", (20, 10), (0, 0, 0))
    for x in range(10, 20):
        for y in range(10):
            image.putpixel((x, y), (255, 255, 255))

    blurred = contact_sheet._blur_redaction_regions(
        image,
        [
            Redaction(
                id="r1",
                start=0.0,
                end=1.0,
                rect=Rect(x=8, y=0, w=4, h=10),
                style={"type": "blur"},
            )
        ],
        video_size=(20, 10),
    )

    assert blurred.getpixel((9, 5)) != image.getpixel((9, 5))
    assert blurred.getpixel((1, 5)) == image.getpixel((1, 5))


def test_render_contact_sheet_requires_trimmed_video_by_default(
    basic_project: BasicProject,
) -> None:
    project = basic_project.root

    try:
        render_contact_sheet(project)
    except FileNotFoundError as exc:
        assert "Run `vided trim` first" in str(exc)
    else:
        raise AssertionError("missing trimmed video should fail")


def test_render_contact_sheet_final_source_requires_final_video(
    basic_project: BasicProject,
) -> None:
    project = basic_project.root

    try:
        render_contact_sheet(project, source="final")
    except FileNotFoundError as exc:
        assert "Run `vided render" in str(exc)
    else:
        raise AssertionError("missing final video should fail")


def test_render_contact_sheet_refuses_existing_output(basic_project: BasicProject) -> None:
    project = basic_project.root
    p = basic_project.paths
    p.trimmed.write_bytes(b"trimmed")
    p.output_dir.mkdir()
    output = p.output_dir / "contact-sheet-preview.jpg"
    output.write_bytes(b"existing")

    try:
        render_contact_sheet(project)
    except FileExistsError as exc:
        assert "Use --overwrite" in str(exc)
    else:
        raise AssertionError("existing contact sheet should fail without overwrite")


@pytest.mark.parametrize("source", [None, "final"], ids=["preview-default", "final"])
def test_render_contact_sheet_extracts_from_selected_video(
    basic_project: BasicProject, monkeypatch, source
) -> None:
    project = basic_project.root
    p = basic_project.paths
    video = p.trimmed if source is None else p.output_dir / "final.mp4"
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"trimmed" if source is None else b"final")
    write_json(
        p.redactions_json,
        {
            "timeline": "source",
            "video": {"duration": 2.0, "width": 20, "height": 10},
            "redactions": [
                {
                    "id": "r1",
                    "source_start": 0.0,
                    "source_end": 0.5,
                    "rect": {"x": 1, "y": 1, "w": 4, "h": 4},
                }
            ],
        },
    )
    calls: list[tuple[list[str], dict[str, object]]] = []

    monkeypatch.setattr(contact_sheet, "ensure_tool", lambda tool: f"/usr/bin/{tool}")
    monkeypatch.setattr(contact_sheet, "probe_media", lambda path: video_info(path, duration=2.0))

    def fake_run_command(cmd: list[str], **kwargs: object) -> object:
        calls.append((cmd, kwargs))
        frame_path = Path(cmd[-1])
        frame_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (20, 10), (10, 20, 30)).save(frame_path)
        return object()

    monkeypatch.setattr(contact_sheet, "run_command", fake_run_command)

    kwargs = {} if source is None else {"source": source}
    output = render_contact_sheet(project, overwrite=True, **kwargs)

    expected_name = "contact-sheet-preview.jpg" if source is None else "contact-sheet.jpg"
    assert output == p.output_dir / expected_name
    assert output.exists()
    assert [float(cmd[cmd.index("-ss") + 1]) for cmd, _ in calls] == [0, 1]
    assert all(str(video) in cmd for cmd, _ in calls)
    assert all(kwargs == {"dry_run": False} for _, kwargs in calls)


@pytest.mark.parametrize("source", ["preview", "final"])
def test_contact_sheet_composites_active_overlays_only_in_preview(
    basic_project, monkeypatch, source
):
    p = basic_project.paths
    p.output_dir.mkdir(exist_ok=True)
    p.trimmed.touch()
    (p.output_dir / "final.mp4").touch()
    write_trim_timeline(p.root, [TrimSegment(0, 3)])
    config = read_json(p.project_json)
    config["video"] = {"width": 640, "height": 360}
    write_json(p.project_json, config)
    write_json(
        p.root / "overlays.json",
        {
            "schema_version": 1,
            "timeline": "output",
            "trim_timeline": timeline_fingerprint(config["trim_timeline"]),
            "overlays": [
                {
                    "type": "title",
                    "text": "NASA",
                    "start": 0.5,
                    "duration": 1,
                    "background": "solid",
                    "theme": "light",
                }
            ],
        },
    )
    monkeypatch.setattr(contact_sheet, "ensure_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(contact_sheet, "probe_media", lambda p: video_info(p, duration=3))

    def extract(cmd, **kwargs):
        Image.new("RGB", (100, 50), (10, 20, 30)).save(cmd[-1])

    monkeypatch.setattr(contact_sheet, "run_command", extract)
    output = render_contact_sheet(p.root, source=source, output=Path("sheet.png"))
    with Image.open(output) as sheet:
        rgb = sheet.convert("RGB")
        # Sample the top-right of each tile, away from timestamp chips/borders.
        assert rgb.getpixel((110, 25)) == (10, 20, 30)
        active_pixel = rgb.getpixel((234, 25))
        assert isinstance(active_pixel, tuple)
        if source == "preview":
            assert min(active_pixel) > 200
        else:
            assert active_pixel == (10, 20, 30)
        assert rgb.getpixel((358, 25)) == (10, 20, 30)


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def test_compose_contact_sheet_rejects_empty_frames(tmp_path) -> None:
    import pytest
    from vided.errors import ValidationError

    with pytest.raises(ValidationError, match="at least one frame"):
        compose_contact_sheet([], timestamps=[], redactions=[], output=tmp_path / "sheet.png")


def test_contact_sheet_rejects_invalid_source(basic_project: BasicProject) -> None:
    import pytest
    from vided.errors import ValidationError

    with pytest.raises(ValidationError, match="source"):
        render_contact_sheet(basic_project.root, source="invalid")  # ty: ignore[invalid-argument-type]
