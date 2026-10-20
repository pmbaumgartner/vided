from __future__ import annotations

from pathlib import Path
import shutil

from PIL import Image, ImageChops, ImageFont, ImageStat
import pytest

from vided import cli, overlays as overlay_module
from vided.errors import ValidationError
from vided.overlays import Overlay, load_overlays, render_overlays
from vided.project import project_paths, read_json, write_json
from vided.sections import Section
from vided.trim_timeline import timeline_fingerprint
from vided.trim_timeline import TrimSegment, build_trim_timeline


@pytest.fixture
def overlay_project(tmp_path):
    timeline = build_trim_timeline([TrimSegment(0, 20)])
    write_json(
        tmp_path / "project.json",
        {"trim_timeline": timeline, "video": {"width": 1280, "height": 720}},
    )
    write_json(
        tmp_path / "overlays.json",
        {
            "schema_version": 1,
            "timeline": "output",
            "trim_timeline": timeline_fingerprint(timeline),
            "overlays": [
                {"type": "title", "text": "Universe\nNASA", "start": 0},
                {"type": "lower-third", "text": "Light-years", "start": "00:00:05"},
            ],
        },
    )
    return tmp_path


def change_document(project, **changes):
    path = project / "overlays.json"
    document = read_json(path)
    document.update(changes)
    write_json(path, document)


def test_render_overlays_writes_full_frame_pngs(overlay_project):
    paths = render_overlays(overlay_project)
    assert paths == [
        overlay_project / "work/overlays/01.png",
        overlay_project / "work/overlays/02.png",
    ]
    for path in paths:
        with Image.open(path) as image:
            assert image.mode == "RGBA"
            assert image.size == (1280, 720)
            assert image.format == "PNG"


def test_overlays_cli_preview_and_overwrite(overlay_project, monkeypatch, capsys):
    p = project_paths(overlay_project)
    p.work_dir.mkdir()
    p.trimmed.touch()
    calls = []
    background = (30, 90, 160)

    def extract(cmd):
        calls.append(cmd)
        Image.new("RGB", (1280, 720), background).save(cmd[-1])

    monkeypatch.setattr(overlay_module, "ensure_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(overlay_module, "run_command", extract)
    command = ["overlays", str(overlay_project), "--preview"]
    assert cli.main(command) == 0
    output = capsys.readouterr()
    assert "#\tType\tStart\tEnd\tText" in output.out
    assert "1\ttitle\t0.000\t3.000\tUniverse NASA" in output.out
    assert "2\tlower-third\t5.000\t9.000\tLight-years" in output.out
    assert output.err == ""
    assert [cmd[cmd.index("-ss") + 1] for cmd in calls] == ["1.500000", "7.000000"]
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
    assert "Warning: overlay 1 duration is shorter" in result.err
    assert not (overlay_project / "work/overlays").exists()
    change_document(overlay_project, trim_timeline="stale")
    assert cli.main(command) == 1
    assert "Review the overlays against the new work/transcript.md" in capsys.readouterr().err
    assert not (overlay_project / "output/overlay-previews").exists()


def test_load_rejects_unfittable_overlay(overlay_project):
    change_document(
        overlay_project, overlays=[{"type": "title", "text": "Overflow" * 1000, "start": 0}]
    )
    with pytest.raises(ValidationError, match="overlay 1.*does not fit"):
        load_overlays(overlay_project)
    with pytest.raises(ValidationError, match="overlay 1.*does not fit"):
        render_overlays(overlay_project)
    assert not (overlay_project / "work/overlays").exists()


def test_defaults_and_clipping(overlay_project, capsys):
    assert load_overlays(overlay_project) == [
        Overlay("title", "Universe\nNASA", 0, 3, background="solid"),
        Overlay("lower-third", "Light-years", 5, 9, position="bottom-left"),
    ]
    assert capsys.readouterr().err == ""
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
    assert load_overlays(overlay_project) == [
        Overlay("title", "End", 18, 20, subtitle="NASA", theme="light", background="dim")
    ]


@pytest.mark.parametrize("value", ["stale", None])
def test_stale_fingerprint(overlay_project, value):
    change_document(overlay_project, trim_timeline=value)
    with pytest.raises(
        ValidationError, match="Review the overlays against the new work/transcript.md"
    ):
        load_overlays(overlay_project)


@pytest.mark.parametrize(
    "changes,match",
    [
        ({"schema_version": True}, "schema_version"),
        ({"timeline": "source"}, "timeline"),
        ({"unknown": 1}, "unknown keys"),
        ({"overlays": None}, "must be a list"),
    ],
)
def test_document_validation(overlay_project, changes, match):
    change_document(overlay_project, **changes)
    with pytest.raises(ValidationError, match=match):
        load_overlays(overlay_project)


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
        ({"position": "top-left"}, "not valid for title"),
        ({"type": "lower-third", "background": "solid"}, "not valid for lower-third"),
        ({"type": "lower-third", "position": "center"}, "corner"),
        ({"extra": 1}, "not valid"),
    ],
)
def test_overlay_validation(overlay_project, fields, match):
    change_document(
        overlay_project, overlays=[{"type": "title", "text": "NASA", "start": 0, **fields}]
    )
    with pytest.raises(ValidationError, match=match):
        load_overlays(overlay_project)


@pytest.mark.parametrize("filename", ["missing.ttf", "invalid.otf"])
def test_bad_font_rejected(overlay_project, filename):
    if filename == "invalid.otf":
        (overlay_project / filename).write_text("not a font")
    change_document(overlay_project, font=filename)
    with pytest.raises(ValidationError, match="Cannot load overlay font"):
        load_overlays(overlay_project)


@pytest.mark.parametrize("absolute", [False, True])
def test_custom_font_resolved_and_loadable(overlay_project, absolute):
    from vided.image_badge import _FONT_CANDIDATES, fit_overlay

    for candidate in _FONT_CANDIDATES:
        try:
            font = ImageFont.truetype(candidate, size=24)
        except OSError:
            continue
        if not isinstance(font.path, str):
            continue
        path = Path(font.path)
        if path.is_file() and path.suffix.lower() in {".ttf", ".otf"}:
            break
    else:
        pytest.skip("no installed TTF/OTF font")
    target = overlay_project / "fonts" / path.name
    target.parent.mkdir()
    shutil.copyfile(path, target)
    change_document(
        overlay_project, font=str(target if absolute else target.relative_to(overlay_project))
    )
    overlays = load_overlays(
        overlay_project, sections=[Section("Intro", 0, 10), Section("Ending", 10, 20)]
    )
    assert [o.text for o in overlays] == ["Universe\nNASA", "Light-years", "Ending"]
    assert all(o.font == target.resolve() for o in overlays)
    for overlay in overlays:
        layout = fit_overlay(overlay, 1280, 720)
        for block in layout.blocks:
            assert isinstance(block.font, ImageFont.FreeTypeFont)
            assert isinstance(block.font.path, str)
            assert Path(block.font.path) == target.resolve()
    assert len(render_overlays(overlay_project)) == 2


def test_advisories_and_half_open_overlap(overlay_project, capsys):
    cfg = read_json(overlay_project / "project.json")
    cfg["trim"] = {"speed_indicator": {"enabled": True, "corner": "top-left"}}
    write_json(overlay_project / "project.json", cfg)
    change_document(
        overlay_project,
        overlays=[
            {
                "type": "lower-third",
                "text": "Too many words to read here",
                "start": 0,
                "duration": 1,
                "position": "top-left",
            },
            {"type": "lower-third", "text": "NASA", "start": 0.5, "position": "top-left"},
            {"type": "lower-third", "text": "NASA", "start": 4.5, "position": "top-left"},
            {"type": "lower-third", "text": "NASA", "start": 0},
        ],
    )
    assert len(load_overlays(overlay_project)) == 4
    warnings = capsys.readouterr().err
    assert "overlay 1 duration is shorter" in warnings
    assert "overlays 1 and 2 overlap at the same position" in warnings
    assert warnings.count("overlap at the same position") == 1
    assert warnings.count("speed-indicator corner") == 3


def test_speech_warning_projects_audible_word_and_line_starts(overlay_project, capsys):
    timeline = build_trim_timeline(
        [
            TrimSegment(10, 20, speed=2),
            TrimSegment(20, 30, mute_audio=True),
            TrimSegment(40, 50),
        ]
    )
    write_json(
        overlay_project / "project.json",
        {"trim_timeline": timeline, "video": {"width": 1280, "height": 720}},
    )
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
    write_json(
        project_paths(overlay_project).transcript_json,
        {
            "segments": [
                {
                    "id": "s1",
                    "chunk": "c1",
                    "text": "Removed Start Word",
                    "source_start": 8,
                    "words": [
                        {"text": "Removed", "start": 8},
                        {"text": "Start", "start": 10},
                        {"text": "Word", "start": 14},
                    ],
                },
                {
                    "id": "s21",
                    "chunk": "c1",
                    "text": "Word",
                    "source_start": 21,
                    "words": [{"text": "Word", "start": 21}],
                },
                {
                    "id": "s35",
                    "chunk": "c1",
                    "text": "Word",
                    "source_start": 35,
                    "words": [{"text": "Word", "start": 35}],
                },
                {
                    "id": "s43",
                    "chunk": "c1",
                    "text": "Word",
                    "source_start": 43,
                    "words": [{"text": "Word", "start": 43}],
                },
            ]
        },
    )
    load_overlays(overlay_project)
    warnings = capsys.readouterr().err
    assert "title overlay 1 overlaps unmuted transcript speech" in warnings
    assert "title overlay 2 overlaps unmuted transcript speech" in warnings
    assert "title overlay 3" not in warnings
    # Source 43 projects to 18, exactly the excluded title endpoint.
    assert "title overlay 4" not in warnings


@pytest.mark.parametrize("mode", ["full", "dry-run", "sample"])
@pytest.mark.parametrize("contents", ['{"trim_timeline":"stale"}', "not json"])
def test_trim_warns_without_failing(basic_project, monkeypatch, capsys, mode, contents):
    from helpers import capture_media_commands, patch_probe_media, stub_trim_segments
    from vided import trimmer

    root = basic_project.root
    patch_probe_media(monkeypatch, trimmer, duration=20)
    stub_trim_segments(monkeypatch, TrimSegment(0, 20))
    capture_media_commands(monkeypatch, trimmer)
    (root / "overlays.json").write_text(contents)
    trimmer.run_trim_plan(
        trimmer.plan_trim(root),
        dry_run=mode == "dry-run",
        sample_duration=5 if mode == "sample" else None,
    )
    assert ("overlays.json" in capsys.readouterr().err) == (mode == "full")
