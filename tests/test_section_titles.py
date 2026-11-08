from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

import vided.render as render
from helpers import (
    basic_project_at,
    video_info,
    write_project_config,
    write_sections,
)
from vided import cli
from vided.documents import read_document, write_json
from vided.encoding import OutputOptions
from vided.errors import ValidationError
from vided.overlays import Overlay, load_overlays, overlay_warnings, section_overlays
from vided.project import Project
from vided.sections import Section, load_sections
from vided.trim_timeline import TrimSegment, TrimTimeline

TIMELINE = TrimTimeline((TrimSegment(0, 20),))


@pytest.fixture
def section_project(tmp_path):
    project = basic_project_at(
        tmp_path / "project", media_info=video_info(width=1280, height=720), trim_timeline=TIMELINE
    ).root
    (project / "work/trimmed.mp4").write_bytes(b"trimmed")
    write_sections(project, [{"title": "Intro", "start": 0}, {"title": "End", "start": 18}])
    return project


def test_section_overlay_defaults_and_output_clipping():
    assert section_overlays([Section("Intro", 0, 18), Section("End", 18, 20)]) == [
        Overlay("callout", "Intro", 0, 4, corner="bottom-left"),
        Overlay("callout", "End", 18, 20, corner="bottom-left"),
    ]


@pytest.mark.parametrize(
    "kind,start,skip", [("title", 0, True), ("title", 1, False), ("callout", 0, False)]
)
def test_skip_first_section_only_for_opening_title(section_project, kind, start, skip):
    write_json(
        section_project / "overlays.json",
        {
            "schema_version": 1,
            "times": "output",
            "trim_id": TIMELINE.id,
            "overlays": [{"type": kind, "text": "Existing", "start": start}],
        },
    )
    project = Project.load(section_project)
    overlays = load_overlays(project, sections=load_sections(project))
    assert [o.text for o in overlays] == (
        ["Existing", "End"] if skip else ["Existing", "Intro", "End"]
    )
    if kind == "callout":
        assert "overlays 1 and 2 overlap in the same corner" in overlay_warnings(project, overlays)


@pytest.mark.parametrize("sample", [None, 5])
@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_cli_section_titles_without_sidecar(section_project, sample, source):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe required")
    original = section_project / "input/original.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=black:s=1280x720:r=2:d=20",
            "-c:v",
            "libx264",
            str(original),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    shutil.copyfile(original, section_project / "work/trimmed.mp4")
    args = ["render", str(section_project), "--section-titles", "--source", source]
    if sample:
        args.extend(["--sample-duration", str(sample)])
    assert cli.main(args) == 0
    for index in (1, 2):
        with Image.open(section_project / f"work/overlays/{index:02d}.png") as image:
            assert image.size == (1280, 720)
            assert image.getchannel("A").getbbox() is not None
    output = section_project / "output" / ("final-sample-current.mp4" if sample else "final.mp4")
    # A black synthetic source makes merged banner pixels distinguishable without
    # snapshotting fonts or generated filter labels. Samples need only Intro.
    for seconds in [2] if sample else [2, 19]:
        pixels = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                str(seconds),
                "-i",
                str(output),
                "-frames:v",
                "1",
                "-pix_fmt",
                "gray",
                "-f",
                "rawvideo",
                "-",
            ],
            check=True,
            capture_output=True,
            timeout=30,
        ).stdout
        assert len(pixels) == 1280 * 720
        assert sum(value > 80 for value in pixels) > 100
        assert max(pixels[: 1280 * 200]) < 20


def test_render_keeps_resolved_state_when_project_metadata_changes(
    section_project, monkeypatch, media_commands
):
    load = render.require_sections

    def edit_after_resolution(project):
        sections = load(project)
        replaced = Path("input/replaced.mp4")
        write_project_config(
            project.root,
            original_path=replaced,
            media_info=video_info(width=640, height=360),
            trim_timeline=TrimTimeline((TrimSegment(0, 1),)),
        )
        return sections

    monkeypatch.setattr(render, "require_sections", edit_after_resolution)
    result = render.render_project(
        Project.load(section_project), section_titles=True, source="original"
    )

    assert result.path.exists()
    assert result.command is not None
    assert str(section_project / "input/original.mp4") in result.command
    graph = (section_project / "work/filtergraph.txt").read_text()
    assert "trim=start=0:end=20," in graph
    for index in (1, 2):
        with Image.open(section_project / f"work/overlays/{index:02d}.png") as image:
            assert image.size == (1280, 720)


@pytest.mark.parametrize("opening_title", [False, True])
def test_section_title_preview_matches_render(
    section_project, media_commands, capsys, opening_title
):
    if opening_title:
        write_json(
            section_project / "overlays.json",
            {
                "schema_version": 1,
                "times": "output",
                "trim_id": TIMELINE.id,
                "overlays": [{"type": "title", "text": "Opening", "start": 0}],
            },
        )
    media_commands.probe(width=1280, height=720)
    assert cli.main(["overlays", str(section_project), "--section-titles", "--preview"]) == 0
    table = capsys.readouterr().out
    first = (
        "1\ttitle\t0.000\t3.000\tOpening" if opening_title else ("1\tcallout\t0.000\t4.000\tIntro")
    )
    assert first in table
    assert "2\tcallout\t18.000\t20.000\tEnd" in table
    timestamps = [float(cmd[cmd.index("-ss") + 1]) for cmd in media_commands]
    assert timestamps == [1.5 if opening_title else 2, 19]
    previews = sorted((section_project / "output/overlay-previews").glob("*.jpg"))
    assert len(previews) == 2
    for path in previews:
        with Image.open(path) as image:
            assert image.size == (1280, 720)
    pngs = sorted((section_project / "work/overlays").glob("*.png"))
    preview_assets = [path.read_bytes() for path in pngs]
    assert cli.main(["render", str(section_project), "--section-titles"]) == 0
    assert [path.read_bytes() for path in pngs] == preview_assets


@pytest.mark.parametrize("sample", [None, 5])
def test_stale_sections_fail_before_render(section_project, media_commands, sample):
    path = section_project / "sections.json"
    document = read_document(path)
    document["trim_id"] = "stale"
    write_json(path, document)
    with pytest.raises(ValidationError):
        render.render_project(
            Project.load(section_project),
            section_titles=True,
            options=OutputOptions(sample_duration=sample),
        )
    assert not media_commands
    assert not (section_project / "output").exists()
    assert not (section_project / "work/overlays").exists()
