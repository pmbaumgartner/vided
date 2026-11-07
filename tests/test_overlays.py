from __future__ import annotations


from PIL import Image, ImageChops, ImageStat
import pytest

from helpers import (
    plan_with_timeline,
    video_info,
    word_lines,
    write_project_config,
    write_transcript,
)
from vided import cli, trimmer
from vided.config import SpeedIndicatorSettings, TrimSettings
from vided.errors import ValidationError
from vided.overlays import Overlay, load_overlays, overlay_warnings, render_overlays
from vided.project import Project
from vided.documents import read_document, write_json
from vided.transcribe import TranscriptLine, Word
from vided.trim_timeline import TrimSegment, TrimTimeline, timeline_fingerprint

VIDEO = video_info(width=1280, height=720)


@pytest.fixture
def overlay_project(tmp_path):
    timeline = TrimTimeline((TrimSegment(0, 20),))
    write_project_config(tmp_path, video=VIDEO, trim_timeline=timeline)
    write_json(
        tmp_path / "overlays.json",
        {
            "schema_version": 1,
            "timeline": "output",
            "trim_timeline": timeline_fingerprint(timeline),
            "overlays": [
                {"type": "title", "text": "Universe\nNASA", "start": 0},
                {"type": "callout", "text": "Light-years", "start": "00:00:05"},
            ],
        },
    )
    return tmp_path


def change_document(project, **changes):
    path = project / "overlays.json"
    document = read_document(path)
    document.update(changes)
    write_json(path, document)


def test_render_overlays_writes_full_frame_pngs(overlay_project):
    project = Project.load(overlay_project)
    paths = [path for _, path in render_overlays(project, load_overlays(project))]
    assert paths == [
        overlay_project / "work/overlays/01.png",
        overlay_project / "work/overlays/02.png",
    ]
    for path in paths:
        with Image.open(path) as image:
            assert image.mode == "RGBA"
            assert image.size == (1280, 720)
            assert image.format == "PNG"


def test_overlays_cli_preview_and_overwrite(overlay_project, media_commands, capsys):
    p = Project.load(overlay_project).paths
    p.work_dir.mkdir()
    p.trimmed.touch()
    calls = media_commands
    background = (30, 90, 160)
    media_commands.probe(width=1280, height=720)
    media_commands.frame_color = background
    command = ["overlays", str(overlay_project), "--preview"]
    assert cli.main(command) == 0
    output = capsys.readouterr()
    assert "#\tType\tStart\tEnd\tText" in output.out
    assert "1\ttitle\t0.000\t3.000\tUniverse NASA" in output.out
    assert "2\tcallout\t5.000\t9.000\tLight-years" in output.out
    assert output.err == ""
    assert [float(cmd[cmd.index("-ss") + 1]) for cmd in calls] == [1.5, 7]
    assert all(cmd[cmd.index("-i") + 1] == str(p.trimmed) for cmd in calls)
    previews = sorted((p.output_dir / "overlay-previews").glob("*.jpg"))
    assert [path.name for path in previews] == ["01.jpg", "02.jpg"]
    for index, path in enumerate(previews, 1):
        with Image.open(p.work_dir / f"overlays/{index:02d}.png") as png:
            expected = Image.new("RGBA", png.size, background)
            expected.alpha_composite(png)
        with Image.open(path) as image:
            assert image.size == expected.size
            # JPEG encoding should be the only material difference from render's PNG.
            difference = ImageChops.difference(image, expected.convert("RGB"))
            assert sum(ImageStat.Stat(difference).mean) < 10
    saved = [path.read_bytes() for path in previews]
    assert cli.main(command) == 1
    assert "Use --overwrite" in capsys.readouterr().err
    assert len(calls) == 2
    assert [path.read_bytes() for path in previews] == saved
    assert cli.main([*command, "--overwrite"]) == 0
    assert len(calls) == 4


def test_overlays_cli_warnings_and_validation(overlay_project, capsys):
    change_document(
        overlay_project,
        overlays=[{"type": "title", "text": "NASA", "start": 0, "duration": 0.5}],
    )
    command = ["overlays", str(overlay_project)]
    assert cli.main(command) == 0
    result = capsys.readouterr()
    assert "NASA" in result.out
    assert "warning: overlay 1 duration is shorter" in result.err
    assert not (overlay_project / "work/overlays").exists()
    change_document(overlay_project, trim_timeline="stale")
    assert cli.main(command) == 1
    assert "Review the overlays against work/transcript.md" in capsys.readouterr().err
    assert not (overlay_project / "output/overlay-previews").exists()


def test_load_rejects_unfittable_overlay(overlay_project):
    change_document(
        overlay_project, overlays=[{"type": "title", "text": "Overflow" * 1000, "start": 0}]
    )
    with pytest.raises(ValidationError, match="overlay 1.*does not fit"):
        load_overlays(Project.load(overlay_project))
    assert not (overlay_project / "work/overlays").exists()


def test_defaults_and_clipping(overlay_project):
    assert load_overlays(Project.load(overlay_project)) == [
        Overlay("title", "Universe\nNASA", 0, 3, background="solid"),
        Overlay("callout", "Light-years", 5, 9, corner="bottom-left"),
    ]
    change_document(
        overlay_project,
        overlays=[
            {
                "type": "title",
                "text": "End",
                "subtitle": "NASA",
                "start": 18,
                "duration": 8,
                "theme": "light",
                "background": "dim",
            }
        ],
    )
    assert load_overlays(Project.load(overlay_project)) == [
        Overlay("title", "End", 18, 20, subtitle="NASA", theme="light", background="dim")
    ]


@pytest.mark.parametrize("value", ["stale", None])
def test_stale_fingerprint(overlay_project, value):
    current = timeline_fingerprint(TrimTimeline((TrimSegment(0, 20),)))
    change_document(overlay_project, trim_timeline=value)
    with pytest.raises(ValidationError, match=f'set trim_timeline to "{current}"'):
        load_overlays(Project.load(overlay_project))


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"schema_version": True}, "schema_version"),
        ({"timeline": "source"}, "timeline"),
        ({"unknown": 1}, "unknown fields: unknown"),
        ({"overlays": None}, "must be a list"),
    ],
)
def test_document_validation(overlay_project, changes, match):
    change_document(overlay_project, **changes)
    with pytest.raises(ValidationError, match=match):
        load_overlays(Project.load(overlay_project))


@pytest.mark.parametrize(
    "fields,match",
    [
        ({"type": "unknown"}, "type"),
        ({"text": " \n"}, "non-empty"),
        ({"subtitle": 3}, "subtitle"),
        ({"start": 20}, "less than"),
        ({"duration": 0}, "positive"),
        ({"duration": -1}, "non-negative"),
        ({"duration": float("nan")}, "finite"),
        ({"duration": True}, "time"),
        ({"theme": "blue"}, "theme"),
        ({"background": "blur"}, "background"),
        ({"corner": "top-left"}, r"overlay 1 \(title\) has unknown fields: corner"),
        ({"type": "callout", "background": "solid"}, r"\(callout\) has unknown fields: background"),
        ({"type": "callout", "corner": "center"}, "corner must be one of"),
    ],
)
def test_overlay_validation(overlay_project, fields, match):
    change_document(
        overlay_project, overlays=[{"type": "title", "text": "NASA", "start": 0, **fields}]
    )
    with pytest.raises(ValidationError, match=match):
        load_overlays(Project.load(overlay_project))


def test_advisories_and_half_open_overlap(overlay_project):
    write_project_config(
        overlay_project,
        video=VIDEO,
        trim=TrimSettings(speed_indicator=SpeedIndicatorSettings(enabled=True, corner="top-left")),
        trim_timeline=TrimTimeline((TrimSegment(0, 20),)),
    )
    change_document(
        overlay_project,
        overlays=[
            {
                "type": "callout",
                "text": "Too many words to read here",
                "start": 0,
                "duration": 1,
                "corner": "top-left",
            },
            {"type": "callout", "text": "NASA", "start": 0.5, "corner": "top-left"},
            {"type": "callout", "text": "NASA", "start": 4.5, "corner": "top-left"},
            {"type": "callout", "text": "NASA", "start": 0},
        ],
    )
    project = Project.load(overlay_project)
    overlays = load_overlays(project)
    assert len(overlays) == 4
    warnings = overlay_warnings(project, overlays)
    assert "overlay 1 duration is shorter than 1 s + words/3" in warnings
    assert "overlays 1 and 2 overlap in the same corner" in warnings
    assert sum("same corner" in warning for warning in warnings) == 1
    assert sum("speed-indicator corner" in warning for warning in warnings) == 3


def test_speech_warning_projects_audible_word_and_line_starts(overlay_project):
    timeline = TrimTimeline(
        (
            TrimSegment(10, 20, speed=2),
            TrimSegment(20, 30, mute_audio=True),
            TrimSegment(40, 50),
        )
    )
    write_project_config(overlay_project, video=VIDEO, trim_timeline=timeline)
    change_document(
        overlay_project,
        trim_timeline=timeline_fingerprint(timeline),
        overlays=[
            {"type": "title", "text": "Start", "start": 0, "duration": 2},
            {"type": "title", "text": "Word", "start": 2, "duration": 2},
            {"type": "title", "text": "Muted", "start": 5, "duration": 3},
            {"type": "title", "text": "End", "start": 15, "duration": 3},
        ],
    )
    write_transcript(
        overlay_project,
        [
            TranscriptLine(
                "s1",
                "c1",
                8,
                "Removed Start Word",
                [Word("Removed", 8), Word("Start", 10), Word("Word", 14)],
            ),
            *word_lines(21, 35, 43),
        ],
    )
    project = Project.load(overlay_project)
    warnings = "\n".join(overlay_warnings(project, load_overlays(project)))
    assert "title overlay 1 overlaps unmuted transcript speech" in warnings
    assert "title overlay 2 overlaps unmuted transcript speech" in warnings
    assert "title overlay 3" not in warnings
    # Source 43 projects to 18, exactly the excluded title endpoint.
    assert "title overlay 4" not in warnings


@pytest.mark.parametrize("contents", ['{"trim_timeline":"stale"}', "not json"])
def test_trim_warns_without_failing(basic_project, media_commands, capsys, contents):
    root = basic_project.root
    (root / "overlays.json").write_text(contents)
    trimmer.run_trim_plan(plan_with_timeline(root, TrimSegment(0, 20)))
    assert "overlays.json" in capsys.readouterr().err
