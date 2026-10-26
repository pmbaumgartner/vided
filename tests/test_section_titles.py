from __future__ import annotations

import shutil
import subprocess


from PIL import Image
import pytest

from helpers import basic_project_at, capture_media_commands, patch_probe_media, write_sections
from vided import cli, overlays as overlay_module
from vided.errors import ValidationError
from vided.overlays import Overlay, load_overlays, section_overlays
from vided.project import read_json, write_json
import vided.render as render
from vided.sections import Section, load_sections
from vided.trim_timeline import timeline_fingerprint
from vided.trim_timeline import TrimSegment, build_trim_timeline


@pytest.fixture
def section_project(tmp_path):
    project = basic_project_at(tmp_path / "project").root
    cfg = read_json(project / "project.json")
    cfg["trim_timeline"] = build_trim_timeline([TrimSegment(0, 20)])
    cfg["video"] = {"width": 1280, "height": 720}
    write_json(project / "project.json", cfg)
    (project / "work/trimmed.mp4").write_bytes(b"trimmed")
    write_sections(project, [{"title": "Intro", "start": 0}, {"title": "End", "start": 18}])
    return project


def test_section_overlay_defaults_and_output_clipping():
    assert section_overlays([Section("Intro", 0, 18), Section("End", 18, 20)]) == [
        Overlay("lower-third", "Intro", 0, 4, position="bottom-left"),
        Overlay("lower-third", "End", 18, 20, position="bottom-left"),
    ]


@pytest.mark.parametrize(
    "kind,start,skip", [("title", 0, True), ("title", 1, False), ("lower-third", 0, False)]
)
def test_skip_first_section_only_for_opening_title(section_project, kind, start, skip, capsys):
    cfg = read_json(section_project / "project.json")
    write_json(
        section_project / "overlays.json",
        {
            "schema_version": 1,
            "timeline": "output",
            "trim_timeline": timeline_fingerprint(cfg["trim_timeline"]),
            "overlays": [{"type": kind, "text": "Existing", "start": start}],
        },
    )
    overlays = load_overlays(section_project, sections=load_sections(section_project))
    assert [o.text for o in overlays] == (
        ["Existing", "End"] if skip else ["Existing", "Intro", "End"]
    )
    if kind == "lower-third":
        assert "overlays 1 and 2 overlap at the same position" in capsys.readouterr().err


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
    args = ["render", str(section_project), "--section-titles", "--render-source", source]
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


def test_render_keeps_resolved_state_when_project_metadata_changes(section_project, monkeypatch):
    capture_media_commands(monkeypatch, render)
    patch_probe_media(monkeypatch, render, duration=20)
    load = render._load_sections

    def edit_after_resolution(paths, timeline):
        sections = load(paths, timeline)
        changed = read_json(paths.project_json)
        changed.update(
            original_path="input/replaced.mp4",
            trimmed_path="work/replaced.mp4",
            video={"width": 640, "height": 360},
            trim_timeline=build_trim_timeline([TrimSegment(0, 1)]),
        )
        write_json(paths.project_json, changed)
        return sections

    monkeypatch.setattr(render, "_load_sections", edit_after_resolution)
    result = render.render_project(section_project, section_titles=True, render_source="original")

    assert result.path.exists()
    assert result.command is not None
    assert str(section_project / "input/original.mp4") in result.command
    graph = (section_project / "work/filtergraph.txt").read_text()
    assert "trim=start=0:end=20," in graph
    for index in (1, 2):
        with Image.open(section_project / f"work/overlays/{index:02d}.png") as image:
            assert image.size == (1280, 720)


@pytest.mark.parametrize("opening_title", [False, True])
def test_section_title_preview_matches_render(section_project, monkeypatch, capsys, opening_title):
    if opening_title:
        cfg = read_json(section_project / "project.json")
        write_json(
            section_project / "overlays.json",
            {
                "schema_version": 1,
                "timeline": "output",
                "trim_timeline": timeline_fingerprint(cfg["trim_timeline"]),
                "overlays": [{"type": "title", "text": "Opening", "start": 0}],
            },
        )
    timestamps = []

    def extract(cmd):
        timestamps.append(cmd[cmd.index("-ss") + 1])
        Image.new("RGB", (1280, 720), "navy").save(cmd[-1])

    monkeypatch.setattr(overlay_module, "ensure_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(overlay_module, "run_command", extract)
    assert cli.main(["overlays", str(section_project), "--section-titles", "--preview"]) == 0
    table = capsys.readouterr().out
    first = (
        "1\ttitle\t0.000\t3.000\tOpening"
        if opening_title
        else ("1\tlower-third\t0.000\t4.000\tIntro")
    )
    assert first in table
    assert "2\tlower-third\t18.000\t20.000\tEnd" in table
    assert [float(timestamp) for timestamp in timestamps] == [1.5 if opening_title else 2, 19]
    previews = sorted((section_project / "output/overlay-previews").glob("*.jpg"))
    assert len(previews) == 2
    for path in previews:
        with Image.open(path) as image:
            assert image.size == (1280, 720)
    pngs = sorted((section_project / "work/overlays").glob("*.png"))
    preview_assets = [path.read_bytes() for path in pngs]
    capture_media_commands(monkeypatch, render)
    patch_probe_media(monkeypatch, render, duration=20)
    assert cli.main(["render", str(section_project), "--section-titles"]) == 0
    assert [path.read_bytes() for path in pngs] == preview_assets


@pytest.mark.parametrize("invalid", ["stale", "nonzero-start", "missing"])
@pytest.mark.parametrize("sample", [None, 5])
def test_invalid_sections_fail_before_render(section_project, monkeypatch, invalid, sample):
    path = section_project / "sections.json"
    document = read_json(path)
    if invalid == "missing":
        path.unlink()
    else:
        if invalid == "stale":
            document["trim_timeline"] = "stale"
        else:
            document["sections"][0]["start"] = 1
        write_json(path, document)

    def unexpected(*args, **kwargs):
        pytest.fail("invalid sections must fail before rendering")

    monkeypatch.setattr(render, "run_command", unexpected)
    monkeypatch.setattr(render, "_render_overlays", unexpected)
    with pytest.raises(ValidationError):
        render.render_project(section_project, section_titles=True, sample_duration=sample)
    assert not (section_project / "output").exists()
    assert not (section_project / "work/overlays").exists()
