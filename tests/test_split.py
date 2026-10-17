from __future__ import annotations

from pathlib import Path

import pytest

from vided import cli, split
from vided.project import project_paths, read_json, write_json
from vided.sections import load_sections
from vided.trim_timeline import timeline_fingerprint
from vided.trimmer import TrimSegment, build_trim_timeline


@pytest.mark.parametrize(
    "number,title,expected",
    [
        (1, "Introduction", "01-introduction.mp4"),
        (2, "  Token / setup: API & keys!  ", "02-token-setup-api-keys.mp4"),
        (3, "Café déjà vu", "03-cafe-deja-vu.mp4"),
        (4, "../../", "04-section.mp4"),
        (5, "日本語", "05-section.mp4"),
        (10, "Introduction", "10-introduction.mp4"),
        (100, "More", "100-more.mp4"),
    ],
)
def test_section_filename(number, title, expected):
    assert split.section_filename(number, title) == expected


@pytest.fixture
def split_project(tmp_path):
    timeline = build_trim_timeline([TrimSegment(0, 20)])
    write_json(
        tmp_path / "project.json",
        {
            "trim_timeline": timeline,
            "render": {
                "video_codec": "libx265",
                "crf": 23,
                "preset": "fast",
                "pixel_format": "yuv420p",
                "video_tag": "hvc1",
                "audio_bitrate": "128k",
            },
        },
    )
    write_json(
        tmp_path / "sections.json",
        {
            "schema_version": 1,
            "timeline": "output",
            "trim_timeline": timeline_fingerprint(timeline),
            "sections": [
                {"title": "Intro", "start": 0},
                {"title": "Intro", "start": 10.125},
            ],
        },
    )
    final = tmp_path / "output" / "final.mp4"
    final.parent.mkdir()
    final.touch()
    return tmp_path


@pytest.fixture
def commands(monkeypatch):
    captured = []
    monkeypatch.setattr(split, "ensure_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(split, "run_command", captured.append)
    return captured


@pytest.mark.parametrize("overwrite", [False, True])
def test_split_cli_commands(split_project, commands, capsys, overwrite):
    outputs = [split_project / "output" / "sections" / f"{i:02d}-intro.mp4" for i in (1, 2)]
    args = ["split", str(split_project)] + (["--overwrite"] if overwrite else [])
    assert cli.main(args) == 0
    stdout = capsys.readouterr().out
    for output in outputs:
        assert str(output) in stdout
    assert commands == [
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-nostats",
            "-y" if overwrite else "-n",
            "-ss",
            start,
            "-i",
            str(split_project / "output" / "final.mp4"),
            "-t",
            duration,
            "-c:v",
            "libx265",
            "-crf",
            "23",
            "-preset",
            "fast",
            "-pix_fmt",
            "yuv420p",
            "-tag:v",
            "hvc1",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-sn",
            "-dn",
            "-map_chapters",
            "-1",
            "-movflags",
            "+faststart",
            str(output),
        ]
        for start, duration, output in zip(["0", "10.125"], ["10.125", "9.875"], outputs)
    ]


def test_split_requires_final_video(split_project, commands, capsys):
    (split_project / "output" / "final.mp4").unlink()
    assert cli.main(["split", str(split_project)]) == 1
    assert "Run vided render first" in capsys.readouterr().err
    assert commands == []


def test_split_checks_all_outputs_before_writing(split_project, commands):
    output = split_project / "output" / "sections" / "02-intro.mp4"
    output.parent.mkdir()
    output.write_bytes(b"existing video")
    with pytest.raises(FileExistsError, match="--overwrite"):
        split.split_project(split_project)
    assert commands == []
    assert output.read_bytes() == b"existing video"
    assert not (output.parent / "01-intro.mp4").exists()
    split.split_project(split_project, overwrite=True)
    assert len(commands) == 2


def test_split_rejects_stale_sections_before_writing(split_project, commands, capsys):
    path = split_project / "sections.json"
    document = read_json(path)
    document["trim_timeline"] = "stale"
    write_json(path, document)
    assert cli.main(["split", str(split_project)]) == 1
    assert "Review the sections" in capsys.readouterr().err
    assert commands == []


@pytest.mark.e2e
def test_split_fixture_durations(prepared_e2e_project):
    from vided.ffmpeg import probe_media
    from vided.render import render_project

    project: Path = prepared_e2e_project.root
    render_project(project)
    timeline = read_json(project / "project.json")["trim_timeline"]
    write_json(
        project / "sections.json",
        {
            "schema_version": 1,
            "timeline": "output",
            "trim_timeline": timeline_fingerprint(timeline),
            "sections": [
                {"title": "Introduction", "start": 0},
                {"title": "Middle", "start": 3.17},
                {"title": "Ending", "start": 9.61},
            ],
        },
    )
    assert cli.main(["split", str(project)]) == 0
    outputs = sorted((project_paths(project).output_dir / "sections").glob("*.mp4"))
    sections = load_sections(project)
    assert len(outputs) == len(sections) == 3
    for output, section in zip(outputs, sections, strict=True):
        info = probe_media(output)
        assert info.duration == pytest.approx(section.duration, abs=0.1)
        assert info.has_audio
