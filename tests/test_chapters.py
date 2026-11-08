from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import vided.render as render
from helpers import basic_project_at, write_sections
from vided import chapters, cli
from vided.documents import write_json
from vided.encoding import OutputOptions
from vided.errors import MissingFileError
from vided.project import Project
from vided.sections import Section, load_sections
from vided.trim_timeline import TrimSegment, TrimTimeline


def _write_sections(project: Path) -> None:
    write_sections(
        project,
        [
            {"title": "Intro = setup; #1 \\ path", "start": 0},
            {"title": "Ending", "start": 3.17},
        ],
    )


@pytest.fixture
def chapter_project(tmp_path):
    project = basic_project_at(
        tmp_path / "project", trim_timeline=TrimTimeline((TrimSegment(0, 10),))
    ).root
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


def test_missing_sections_fail_before_any_rendering(chapter_project, media_commands):
    (chapter_project / "sections.json").unlink()
    with pytest.raises(MissingFileError, match="sections.json not found"):
        render.render_project(Project.load(chapter_project), chapters=True)
    assert not media_commands
    assert not (chapter_project / "output").exists()


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_chapters_dry_run_prints_command_without_writes(
    chapter_project, capsys, media_commands, source
):
    media_commands.probe(duration=10)
    before = {
        p.relative_to(chapter_project): p.read_bytes()
        for p in chapter_project.rglob("*")
        if p.is_file()
    }
    assert (
        cli.main(["render", str(chapter_project), "--source", source, "--chapters", "--dry-run"])
        == 0
    )
    stdout = capsys.readouterr().out
    assert stdout.count("[dry-run] ffmpeg") == 1
    assert f"-f ffmetadata -i {chapter_project / 'work' / 'chapters.ffmeta'}" in stdout
    assert "-map_chapters 1" in stdout
    after = {
        p.relative_to(chapter_project): p.read_bytes()
        for p in chapter_project.rglob("*")
        if p.is_file()
    }
    assert after == before


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_sample_skips_chapters_even_when_sections_are_invalid(
    chapter_project, media_commands, source
):
    (chapter_project / "sections.json").write_text("not JSON", encoding="utf-8")
    media_commands.probe(duration=10)
    result = render.render_project(
        Project.load(chapter_project),
        source=source,
        chapters=True,
        dry_run=True,
        options=OutputOptions(sample_duration=1),
    )
    assert result.command is not None
    assert "ffmetadata" not in result.command
    assert result.sample is not None
    assert result.path != chapter_project / "output" / "final.mp4"
    assert not result.path.exists()


def test_copy_path_chapters_protect_existing_output(chapter_project, media_commands):
    output = chapter_project / "output" / "final.mp4"
    output.parent.mkdir()
    output.write_bytes(b"existing final")

    with pytest.raises(FileExistsError, match="--overwrite"):
        render.render_project(Project.load(chapter_project), chapters=True)
    assert not media_commands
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
                "schema_version": 1,
                "times": "source",
                "redactions": [
                    {
                        "id": "r1",
                        "source_start": 0,
                        "source_end": 1,
                        "rect": {"x": 10, "y": 10, "w": 40, "h": 40},
                    }
                ],
            },
        )
        args += ["--source", "trimmed"]
    elif mode == "original":
        output = project / "output" / "custom-chapters.mp4"
        args += ["--source", "original", "--output", str(output)]
    assert cli.main(args) == 0
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(output)],
        check=True,
        capture_output=True,
        text=True,
    )
    actual = json.loads(result.stdout)["chapters"]
    expected = load_sections(Project.load(project))
    assert len(actual) == len(expected)
    for chapter, section in zip(actual, expected, strict=True):
        assert chapter["tags"]["title"] == section.title
        assert float(chapter["start_time"]) == pytest.approx(section.start, abs=0.1)
        assert float(chapter["end_time"]) == pytest.approx(section.end, abs=0.1)
