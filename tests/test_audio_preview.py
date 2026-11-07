from __future__ import annotations

import pytest

import vided.audio_preview as audio_preview
from vided.audio_presets import get_audio_preset
from helpers import write_trim_timeline
from vided.errors import ValidationError
from vided.project import Project
from vided.trim_timeline import TrimSegment


@pytest.fixture(autouse=True)
def unavailable_source(trimmed_project) -> None:
    trimmed_project.paths.original.unlink()


def test_audio_preview_defaults_to_longest_normal_unmuted_segment_start(
    trimmed_project, media_commands
) -> None:
    project = trimmed_project.root
    media_commands.probe(duration=30.0)
    write_trim_timeline(
        project,
        [
            TrimSegment(source_start=0.0, source_end=5.0),
            TrimSegment(source_start=5.0, source_end=13.0, speed=8.0, mute_audio=True),
            TrimSegment(source_start=13.0, source_end=33.0),
        ],
    )

    result = audio_preview.render_audio_preview(
        Project.load(project),
        audio_preset="voice-safe",
        overwrite=True,
        dry_run=True,
    )

    cmd = result.command
    assert cmd is not None and cmd == media_commands[0]
    assert result.path == project / "output" / "audio-preview-voice-safe-6s.mp4"
    assert cmd[cmd.index("-ss") + 1] == "6"
    assert cmd[cmd.index("-t") + 1] == "15"
    assert cmd[cmd.index("-af") + 1] == get_audio_preset("voice-safe").filter_chain


def test_audio_preview_caps_auto_duration_to_selected_segment(
    trimmed_project, media_commands
) -> None:
    project = trimmed_project.root
    media_commands.probe(duration=30.0)
    write_trim_timeline(project, [TrimSegment(source_start=0.0, source_end=6.0)])

    result = audio_preview.render_audio_preview(
        Project.load(project),
        audio_preset="level",
        duration=20.0,
        dry_run=True,
    )

    cmd = result.command
    assert cmd is not None and cmd == media_commands[0]
    assert cmd[cmd.index("-ss") + 1] == "0"
    assert cmd[cmd.index("-t") + 1] == "6"


def test_audio_preview_manual_start_bypasses_timeline_without_source(
    trimmed_project, media_commands
) -> None:
    project = trimmed_project.root
    media_commands.probe(duration=10.0)

    result = audio_preview.render_audio_preview(
        Project.load(project),
        audio_preset="level",
        start=2.5,
        dry_run=True,
    )

    cmd = result.command
    assert cmd is not None and cmd == media_commands[0]
    assert cmd[cmd.index("-ss") + 1] == "2.5"
    assert cmd[cmd.index("-t") + 1] == "7.5"
    assert cmd[cmd.index("-i") + 1] == str(trimmed_project.paths.trimmed)
    assert cmd[cmd.index("-af") + 1] == get_audio_preset("level").filter_chain


def test_audio_preview_falls_back_when_no_normal_unmuted_segment(
    trimmed_project, media_commands, capsys
) -> None:
    project = trimmed_project.root
    media_commands.probe(duration=30.0)
    write_trim_timeline(
        project, [TrimSegment(source_start=0.0, source_end=8.0, speed=8.0, mute_audio=True)]
    )

    result = audio_preview.render_audio_preview(
        Project.load(project), audio_preset="level", dry_run=True
    )

    cmd = result.command
    assert cmd is not None and cmd == media_commands[0]
    assert cmd[cmd.index("-ss") + 1] == "0"
    assert cmd[cmd.index("-t") + 1] == "15"
    assert "no normal-speed audio segment found" in capsys.readouterr().err


@pytest.mark.parametrize("dry_run", [False, True])
def test_audio_preview_requires_saved_metadata_without_source_analysis(
    trimmed_project, media_commands, dry_run
) -> None:
    project = trimmed_project.root

    with pytest.raises(ValidationError, match="needs the project's trim_timeline") as exc:
        audio_preview.render_audio_preview(
            Project.load(project), audio_preset="level", dry_run=dry_run
        )

    assert "--start in trimmed-video seconds" in str(exc.value)
    assert not media_commands


def test_audio_preview_refuses_existing_output_before_encoding(
    trimmed_project, media_commands
) -> None:
    project = trimmed_project.root
    media_commands.probe(duration=10.0)
    output = project / "output" / "preview.mp4"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"previous")
    loaded = Project.load(project)

    with pytest.raises(FileExistsError, match="Use --overwrite"):
        audio_preview.render_audio_preview(loaded, audio_preset="level", start=0.0, output=output)
    assert not media_commands

    audio_preview.render_audio_preview(
        loaded, audio_preset="level", start=0.0, output=output, overwrite=True
    )
    assert output.read_bytes() != b"previous"


def test_audio_preview_rejects_invalid_manual_start(trimmed_project, media_commands) -> None:
    project = trimmed_project.root
    media_commands.probe(duration=10.0)

    with pytest.raises(ValueError, match="start must be before"):
        audio_preview.render_audio_preview(
            Project.load(project),
            audio_preset="level",
            start=10.0,
            dry_run=True,
        )


@pytest.mark.parametrize("window", [{"start": float("nan")}, {"duration": float("nan")}])
def test_preview_rejects_nonfinite_window(trimmed_project, media_commands, window):
    media_commands.probe(duration=10.0)
    with pytest.raises(ValueError, match="finite"):
        audio_preview.render_audio_preview(
            Project.load(trimmed_project.root), audio_preset="level", dry_run=True, **window
        )
    assert not media_commands
