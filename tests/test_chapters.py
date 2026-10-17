from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from helpers import basic_project_at, patch_probe_media
from vided import chapters, cli
from vided.errors import ValidationError
from vided.project import read_json, write_json
import vided.render as render
from vided.sections import Section, load_sections
from vided.trim_timeline import timeline_fingerprint
from vided.trimmer import TrimSegment, build_trim_timeline


def _write_sections(project: Path) -> None:
    timeline = read_json(project / "project.json")["trim_timeline"]
    write_json(
        project / "sections.json",
        {
            "schema_version": 1,
            "timeline": "output",
            "trim_timeline": timeline_fingerprint(timeline),
            "sections": [
                {"title": "Intro = setup; #1 \\ path", "start": 0},
                {"title": "Ending", "start": 3.17},
            ],
        },
    )


@pytest.fixture
def chapter_project(tmp_path):
    project = basic_project_at(tmp_path / "project").root
    cfg = read_json(project / "project.json")
    cfg["trim_timeline"] = build_trim_timeline([TrimSegment(0, 10)])
    write_json(project / "project.json", cfg)
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed video")
    _write_sections(project)
    return project


def test_format_chapters_uses_milliseconds_and_section_ends():
    assert chapters.format_chapters(
        [Section("Intro", 0, 3.17), Section("Ending", 3.17, 10.125)]
    ) == (
        ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=3170\ntitle=Intro\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=3170\nEND=10125\ntitle=Ending\n"
    )


@pytest.mark.parametrize("character", ["\\", "=", ";", "#", "\r", "\n"])
def test_format_chapters_escapes_metadata_characters(character):
    metadata = chapters.format_chapters([Section(f"before{character}after", 0, 1)])
    assert metadata.endswith(f"title=before\\{character}after\n")


@pytest.mark.parametrize("invalid", ["stale", "nonzero-start", "missing"])
def test_invalid_sections_fail_before_any_rendering(chapter_project, monkeypatch, invalid):
    path = chapter_project / "sections.json"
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
        pytest.fail("invalid sections must be rejected before rendering")

    monkeypatch.setattr(render, "copy_trimmed_to_final", unexpected)
    monkeypatch.setattr(render, "run_command", unexpected)
    monkeypatch.setattr(chapters, "run_command", unexpected)
    with pytest.raises(ValidationError):
        render.render_project(chapter_project, chapters=True)
    assert not (chapter_project / "output").exists()


@pytest.mark.parametrize("source", ["auto", "original"])
def test_chapters_dry_run_prints_remux_without_writes(chapter_project, capsys, monkeypatch, source):
    patch_probe_media(monkeypatch, render)
    before = {
        p.relative_to(chapter_project): p.read_bytes()
        for p in chapter_project.rglob("*")
        if p.is_file()
    }
    assert (
        cli.main(
            ["render", str(chapter_project), "--render-source", source, "--chapters", "--dry-run"]
        )
        == 0
    )
    stdout = capsys.readouterr().out
    assert "-map_chapters 1" in stdout
    assert "-c copy" in stdout
    after = {
        p.relative_to(chapter_project): p.read_bytes()
        for p in chapter_project.rglob("*")
        if p.is_file()
    }
    assert after == before


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_sample_skips_chapters_even_when_sections_are_invalid(chapter_project, monkeypatch, source):
    (chapter_project / "sections.json").write_text("not JSON", encoding="utf-8")
    patch_probe_media(monkeypatch, render)
    monkeypatch.setattr(render, "ensure_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(render, "run_command", lambda *args, **kwargs: None)

    def unexpected(*args, **kwargs):
        pytest.fail("sample render must not remux chapters")

    monkeypatch.setattr(render, "remux_chapters", unexpected)
    result = render.render_project(
        chapter_project, render_source=source, chapters=True, sample_duration=1, dry_run=True
    )
    assert result.sample is not None
    assert result.path != chapter_project / "output" / "final.mp4"
    assert not result.path.exists()


def test_copy_path_chapters_protect_existing_output(chapter_project, monkeypatch):
    output = chapter_project / "output" / "final.mp4"
    output.parent.mkdir()
    output.write_bytes(b"existing final")

    def unexpected(*args, **kwargs):
        pytest.fail("existing output must be checked before ffmpeg runs")

    monkeypatch.setattr(chapters, "run_command", unexpected)
    with pytest.raises(FileExistsError, match="--overwrite"):
        render.render_project(chapter_project, chapters=True)
    assert output.read_bytes() == b"existing final"


@pytest.mark.e2e
@pytest.mark.parametrize("mode", ["copy", "trimmed", "original"])
def test_cli_chapters_fixture_titles_and_times(prepared_e2e_project, mode):
    project = prepared_e2e_project.root
    _write_sections(project)
    args = ["render", str(project), "--chapters"]
    output = project / "output" / "final.mp4"
    if mode == "trimmed":
        write_json(
            project / "redactions.json",
            {
                "video": {
                    "duration": prepared_e2e_project.trimmed_info.duration,
                    "width": prepared_e2e_project.trimmed_info.width,
                    "height": prepared_e2e_project.trimmed_info.height,
                },
                "redactions": [
                    {"start": 0, "end": 1, "rect": {"x": 10, "y": 10, "w": 40, "h": 40}}
                ],
            },
        )
        args += ["--render-source", "trimmed"]
    elif mode == "original":
        output = project / "output" / "custom-chapters.mp4"
        args += ["--render-source", "original", "--output", str(output)]
    assert cli.main(args) == 0
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(output)],
        check=True,
        capture_output=True,
        text=True,
    )
    actual = json.loads(result.stdout)["chapters"]
    expected = load_sections(project)
    assert len(actual) == len(expected)
    for chapter, section in zip(actual, expected, strict=True):
        assert chapter["tags"]["title"] == section.title
        assert float(chapter["start_time"]) == pytest.approx(section.start, abs=0.1)
        assert float(chapter["end_time"]) == pytest.approx(section.end, abs=0.1)
