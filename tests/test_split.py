from __future__ import annotations

from pathlib import Path

import pytest

from helpers import write_project_config, write_sections
from vided import cli, split
from vided.config import EncodeSettings
from vided.documents import read_document, write_json
from vided.errors import ValidationError
from vided.project import Project
from vided.sections import load_sections
from vided.trim_timeline import TrimSegment, TrimTimeline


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
    write_project_config(
        tmp_path,
        trim_timeline=TrimTimeline((TrimSegment(0, 20),)),
        encoding=EncodeSettings(
            video_encoder="libx265", crf=23, preset="fast", video_tag="hvc1", audio_bitrate="128k"
        ),
    )
    write_sections(
        tmp_path,
        [
            {"title": "Intro", "start": 0},
            {"title": "Intro", "start": 10.125},
        ],
    )
    final = tmp_path / "output" / "final.mp4"
    final.parent.mkdir()
    final.touch()
    return tmp_path


@pytest.fixture
def commands(monkeypatch):
    captured = []

    def run(command, dry_run=False):
        captured.append(command)
        if not dry_run:
            Path(command[-1]).write_bytes(b"new video")

    monkeypatch.setattr(split, "run_command", run)
    return captured


@pytest.mark.parametrize(
    "source_kind,overwrite",
    [("default", False), ("relative", False), ("absolute", False), ("default", True)],
)
def test_split_cli_commands(split_project, commands, capsys, monkeypatch, overwrite, source_kind):
    outputs = [split_project / "output" / "sections" / f"{i:02d}-intro.mp4" for i in (1, 2)]
    source = split_project / "output" / "final.mp4"
    args = ["split", str(split_project)] + (["--overwrite"] if overwrite else [])
    if source_kind != "default":
        source = split_project / "output" / "custom-final.mp4"
        source.touch()
        # Relative paths are from the current directory, not the project.
        monkeypatch.chdir(source.parent)
        selected = source.name if source_kind == "relative" else source
        args.extend(["--final-video", str(selected)])
    assert cli.main(args) == 0
    stdout = capsys.readouterr().out
    assert [Path(command[-1]).name for command in commands] == [p.name for p in outputs]
    assert all(output.read_bytes() == b"new video" for output in outputs)
    for output in outputs:
        assert str(output) in stdout
    for command, start, duration in zip(
        commands, ["0", "10.125"], ["10.125", "9.875"], strict=True
    ):
        assert command[0] == "ffmpeg"
        # Sections encode into a fresh staging directory, then publish together.
        assert "-y" in command
        assert command.index("-ss") < command.index("-i") < command.index("-t")
        for option, value in {
            "-ss": start,
            "-i": str(source),
            "-t": duration,
            "-c:v": "libx265",
            "-crf": "23",
            "-preset": "fast",
            "-pix_fmt": "yuv420p",
            "-tag:v": "hvc1",
            "-c:a": "aac",
            "-b:a": "128k",
            "-map_chapters": "-1",
            "-movflags": "+faststart",
        }.items():
            assert command[command.index(option) + 1] == value
        assert "-sn" in command and "-dn" in command


@pytest.mark.parametrize("source_kind", ["default", "relative", "absolute"])
def test_split_requires_final_video(split_project, commands, capsys, monkeypatch, source_kind):
    args = ["split", str(split_project)]
    source = split_project / "output" / "final.mp4"
    if source_kind == "default":
        source.unlink()
    else:
        source = split_project / "output" / "missing-final.mp4"
        monkeypatch.chdir(source.parent)
        selected = source.name if source_kind == "relative" else source
        args.extend(["--final-video", str(selected)])
    assert cli.main(args) == 1
    stderr = capsys.readouterr().err
    assert str(source) in stderr
    assert f"Run `vided render {split_project}` first" in stderr
    assert commands == []


def test_split_checks_all_outputs_before_writing(split_project, commands):
    output = split_project / "output" / "sections" / "02-intro.mp4"
    output.parent.mkdir()
    output.write_bytes(b"existing video")
    with pytest.raises(FileExistsError, match="--overwrite"):
        split.split_project(Project.load(split_project))
    assert commands == []
    assert output.read_bytes() == b"existing video"
    assert not (output.parent / "01-intro.mp4").exists()
    split.split_project(Project.load(split_project), overwrite=True)
    assert len(commands) == 2
    assert output.read_bytes() == b"new video"


def test_split_rejects_stale_sections_before_writing(split_project, commands, capsys):
    path = split_project / "sections.json"
    document = read_document(path)
    document["trim_id"] = "stale"
    write_json(path, document)
    assert cli.main(["split", str(split_project)]) == 1
    assert "Review the sections" in capsys.readouterr().err
    assert commands == []


@pytest.mark.e2e
@pytest.mark.parametrize("custom_final", [False, True])
def test_split_fixture_durations(prepared_e2e_project, custom_final):
    from vided.ffmpeg import probe_media

    project: Path = prepared_e2e_project.root
    render_args = ["render", str(project)]
    split_args = ["split", str(project)]
    if custom_final:
        render_args.extend(["--output", "output/custom-final.mp4"])
        split_args.extend(["--final-video", "output/custom-final.mp4"])
        # A stale default must never be consumed when a custom render is selected.
        default = project / "output/final.mp4"
        default.parent.mkdir(parents=True, exist_ok=True)
        default.write_bytes(b"older unusable final video")
    assert cli.main(render_args) == 0
    write_sections(
        project,
        [
            {"title": "Introduction", "start": 0},
            {"title": "Middle", "start": 3.17},
            {"title": "Ending", "start": 9.61},
        ],
    )
    assert cli.main(split_args) == 0
    outputs = sorted((project / "output/sections").glob("*.mp4"))
    sections = load_sections(Project.load(project))
    assert len(outputs) == len(sections) == 3
    for output, section in zip(outputs, sections, strict=True):
        info = probe_media(output)
        assert info.duration == pytest.approx(section.duration, abs=0.1)
        assert info.has_audio


@pytest.mark.parametrize("overwrite", [False, True])
def test_split_replaces_owned_set_preserving_unrelated(split_project, commands, overwrite):
    outputs = split.split_project(Project.load(split_project))
    directory = outputs[0].parent
    (directory / "notes.txt").write_text("keep")
    (directory / "manual.mp4").write_bytes(b"manual video")
    (directory / "extras").mkdir()
    (directory / "extras" / "notes.txt").write_text("nested notes")
    (directory / "link").symlink_to("extras", target_is_directory=True)
    write_sections(split_project, [{"title": "Replacement", "start": 0}])
    new_outputs = split.split_project(Project.load(split_project), overwrite=overwrite)
    assert sorted(p.name for p in directory.glob("*.mp4")) == ["01-replacement.mp4", "manual.mp4"]
    assert (directory / "manual.mp4").read_bytes() == b"manual video"
    assert (directory / "extras" / "notes.txt").read_text() == "nested notes"
    assert (directory / "link").is_symlink()
    assert (directory / "link").readlink() == Path("extras")
    assert not list(directory.parent.glob(".sections-*"))
    assert new_outputs[0].read_bytes() == b"new video"
    assert (directory / "notes.txt").read_text() == "keep"
    assert read_document(directory / ".vided-sections.json") == ["01-replacement.mp4"]


def test_split_encode_failure_preserves_prior_set(split_project, commands, monkeypatch):
    outputs = split.split_project(Project.load(split_project))
    before = {p.name: p.read_bytes() for p in outputs[0].parent.iterdir()}

    def fail(command):
        Path(command[-1]).write_bytes(b"partial")
        if Path(command[-1]).name.startswith("02"):
            raise RuntimeError("encode failed")

    monkeypatch.setattr(split, "run_command", fail)
    with pytest.raises(RuntimeError, match="encode failed"):
        split.split_project(Project.load(split_project), overwrite=True)
    assert {p.name: p.read_bytes() for p in outputs[0].parent.iterdir()} == before
    assert not list(outputs[0].parent.parent.glob(".sections-*"))


@pytest.mark.parametrize("rollback_fails", [False, True])
def test_split_publication_failure(split_project, commands, monkeypatch, rollback_fails):
    outputs = split.split_project(Project.load(split_project))
    directory = outputs[0].parent
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    rename = Path.rename

    def fail(source, target):
        if source.name.startswith(".sections-stage-"):
            raise OSError("publish failed")
        if rollback_fails and source.name.startswith(".sections-backup-"):
            raise OSError("rollback failed")
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises((RuntimeError if rollback_fails else OSError), match="failed") as error:
        split.split_project(Project.load(split_project), overwrite=True)
    if rollback_fails:
        (backup,) = directory.parent.glob(".sections-backup-*")
        assert str(backup) in str(error.value)
        directory = backup
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before
    assert not list(directory.parent.glob(".sections-stage-*"))
    if not rollback_fails:
        assert not list(directory.parent.glob(".sections-backup-*"))


@pytest.mark.parametrize(
    "entries", [["../escape"], ["/absolute"], ["a/b"], ["a\\b"], [".."], [""], [1], {}]
)
def test_split_invalid_manifest_before_encode(split_project, commands, entries):
    directory = split_project / "output" / "sections"
    directory.mkdir()
    write_json(directory / ".vided-sections.json", entries)
    with pytest.raises(ValidationError, match="manifest"):
        split.split_project(Project.load(split_project))
    assert commands == []


@pytest.mark.parametrize("owned", [False, True])
def test_split_never_removes_directory_contents(split_project, commands, owned):
    directory = split_project / "output" / "sections"
    name = "01-old.mp4" if owned else "01-intro.mp4"
    manual = directory / name
    manual.mkdir(parents=True)
    (manual / "notes.txt").write_text("keep")
    if owned:
        write_json(directory / split.OWNERSHIP_MANIFEST, [name])
    with pytest.raises(ValidationError, match="cannot replace a directory"):
        split.split_project(Project.load(split_project), overwrite=True)
    assert commands == []
    assert (manual / "notes.txt").read_text() == "keep"
    assert not list(directory.parent.glob(".sections-*"))


def test_split_rejects_symlink_output_directory(split_project, commands):
    external = split_project / "manual"
    external.mkdir()
    (external / "notes.txt").write_text("keep")
    directory = split_project / "output" / "sections"
    directory.symlink_to(external, target_is_directory=True)
    with pytest.raises(ValidationError, match="must not be a symlink"):
        split.split_project(Project.load(split_project), overwrite=True)
    assert commands == []
    assert directory.is_symlink()
    assert (external / "notes.txt").read_text() == "keep"
