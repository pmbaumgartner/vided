from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageStat

from helpers import write_sections
from vided.audio_presets import AudioPresetName
from vided.documents import write_json
from vided.encoding import OutputOptions
from vided.ffmpeg import probe_media, run_command
from vided.overlays import load_overlays, preview_overlays
from vided.project import Project
from vided.render import RenderSource, render_project
from vided.trim_timeline import TrimSegment, TrimTimeline
from vided.trimmer import plan_trim, run_trim_plan


def _frame(path: Path, seconds: float) -> Image.Image:
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            str(seconds),
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "-",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    with Image.open(BytesIO(result.stdout)) as image:
        return image.convert("RGB")


def _difference(left: Image.Image, right: Image.Image) -> float:
    return sum(ImageStat.Stat(ImageChops.difference(left, right)).mean) / 3


@pytest.mark.e2e
@pytest.mark.parametrize(
    ("source", "kind", "preset", "has_audio", "redact"),
    [
        ("trimmed", "title", "none", True, False),
        ("original", "callout", "level", True, True),
        ("trimmed", "callout", "voice-safe", False, True),
        ("original", "title", "none", False, False),
    ],
)
def test_overlay_pixels_and_duration(
    tmp_path: Path,
    realistic_short_fixture: Path,
    require_tools: Callable[..., None],
    source: RenderSource,
    kind: str,
    preset: AudioPresetName,
    has_audio: bool,
    redact: bool,
) -> None:
    require_tools("ffmpeg", "ffprobe")
    media = realistic_short_fixture
    if not has_audio:
        media = tmp_path / "silent.mp4"
        run_command(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(realistic_short_fixture),
                "-map",
                "0:v:0",
                "-c:v",
                "copy",
                "-an",
                str(media),
            ]
        )
    project = tmp_path / "project"
    created = Project.create(media, project, copy_input=False)
    # Two non-contiguous source ranges ensure overlay times refer to output,
    # not the original media. Keep real rendering fast and deterministic.
    plan = replace(
        plan_trim(created), timeline=TrimTimeline((TrimSegment(2, 4), TrimSegment(6, 8)))
    )
    trimmed = run_trim_plan(plan, overwrite=True).path
    expected_duration = probe_media(trimmed).duration
    assert expected_duration == pytest.approx(4, abs=0.15)
    if redact:
        write_json(
            project / "redactions.json",
            {
                "schema_version": 1,
                "times": "source",
                "redactions": [
                    {
                        "id": "private",
                        "source_start": 2,
                        "source_end": 8,
                        "rect": {"x": 0, "y": 0, "w": 80, "h": 80},
                        "style": {"type": "solid", "color": "black"},
                    }
                ],
            },
        )
    baseline = render_project(
        Project.load(project),
        output=project / "output/baseline.mp4",
        audio_preset=preset,
        source=source,
        overwrite=True,
    ).path
    write_json(
        project / "overlays.json",
        {
            "schema_version": 1,
            "times": "output",
            "trim_id": plan.timeline.id,
            "overlays": [{"type": kind, "text": "NASA", "start": 1, "duration": 2}],
        },
    )
    rendered = render_project(
        Project.load(project),
        output=project / "output/overlay.mp4",
        audio_preset=preset,
        source=source,
        overwrite=True,
    ).path
    info = probe_media(rendered)
    assert info.duration == pytest.approx(expected_duration, abs=0.2)
    assert info.has_audio is has_audio
    # Sample both sides, well away from frame-boundary rounding. Outside
    # windows allow small H.264 generation loss, but not a lingering overlay.
    for seconds in (0.5, 3.5):
        assert _difference(_frame(baseline, seconds), _frame(rendered, seconds)) < 3
    # Measure where the badge actually paints, rather than diluting a small
    # callout across the entire frame.
    with Image.open(project / "work/overlays/01.png") as badge:
        bounds = badge.getchannel("A").getbbox()
    assert bounds is not None
    assert _difference(_frame(baseline, 1.5).crop(bounds), _frame(rendered, 1.5).crop(bounds)) > 5
    loaded = Project.load(project)
    previews = preview_overlays(loaded, load_overlays(loaded))
    assert len(previews) == 1
    with Image.open(previews[0]) as preview:
        assert _difference(preview.crop(bounds), _frame(rendered, 2).crop(bounds)) < 4
    if redact:
        # Redaction remains effective alongside the overlay (outside its window).
        patch = _frame(rendered, 0.5).crop((10, 10, 70, 70))
        assert max(ImageStat.Stat(patch).mean) < 5


@pytest.mark.e2e
@pytest.mark.parametrize(("source", "sample"), [("trimmed", None), ("original", 6)])
def test_section_titles_pixels_and_duration(
    tmp_path: Path,
    realistic_short_fixture: Path,
    require_tools: Callable[..., None],
    source: RenderSource,
    sample: float | None,
) -> None:
    require_tools("ffmpeg", "ffprobe")
    project = tmp_path / "project"
    created = Project.create(realistic_short_fixture, project, copy_input=False)
    plan = replace(plan_trim(created), timeline=TrimTimeline((TrimSegment(2, 8),)))
    run_trim_plan(plan, overwrite=True)
    baseline = render_project(
        Project.load(project), output=project / "output/baseline.mp4", source=source
    ).path
    write_sections(project, [{"title": "NASA", "start": 0}, {"title": "Universe", "start": 5}])
    rendered = render_project(
        Project.load(project),
        output=project / "output/sections.mp4",
        source=source,
        section_titles=True,
        options=OutputOptions(sample_duration=sample),
    ).path
    assert probe_media(rendered).duration == pytest.approx(6, abs=0.2)
    assert _difference(_frame(baseline, 4.5), _frame(rendered, 4.5)) < 3
    for index, seconds in [(1, 0.5), (2, 5.5)]:
        with Image.open(project / f"work/overlays/{index:02d}.png") as badge:
            bounds = badge.getchannel("A").getbbox()
        assert bounds is not None
        assert (
            _difference(
                _frame(baseline, seconds).crop(bounds), _frame(rendered, seconds).crop(bounds)
            )
            > 5
        )
