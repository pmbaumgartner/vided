from __future__ import annotations

from pathlib import Path

from PIL import Image
import pytest

from helpers import basic_project_at, capture_media_commands, patch_probe_media, write_sections
from vided import cli
from vided.errors import ValidationError
from vided.overlays import Overlay, load_overlays, section_overlays
from vided.project import read_json, write_json
import vided.render as render
from vided.sections import Section, load_sections
from vided.trim_timeline import timeline_fingerprint
from vided.trimmer import TrimSegment, build_trim_timeline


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
    font = Path("custom.ttf")
    assert section_overlays([Section("Intro", 0, 18), Section("End", 18, 20)], font=font) == [
        Overlay("lower-third", "Intro", 0, 4, position="bottom-left", font=font),
        Overlay("lower-third", "End", 18, 20, position="bottom-left", font=font),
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
def test_cli_section_titles_without_sidecar(section_project, monkeypatch, sample, source):
    capture_media_commands(monkeypatch, render)
    patch_probe_media(monkeypatch, render, duration=20)
    args = ["render", str(section_project), "--section-titles", "--render-source", source]
    if sample:
        args.extend(["--sample-duration", str(sample)])
    assert cli.main(args) == 0
    for index in (1, 2):
        with Image.open(section_project / f"work/overlays/{index:02d}.png") as image:
            assert image.size == (1280, 720)
            assert image.getchannel("A").getbbox() is not None
    graph = (section_project / "work/filtergraph.txt").read_text()
    assert "[1:v]format=rgba" in graph
    assert "[2:v]format=rgba" in graph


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
    monkeypatch.setattr(render, "render_overlays", unexpected)
    with pytest.raises(ValidationError):
        render.render_project(section_project, section_titles=True, sample_duration=sample)
    assert not (section_project / "output").exists()
    assert not (section_project / "work/overlays").exists()
