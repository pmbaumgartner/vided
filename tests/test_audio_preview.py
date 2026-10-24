from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import vided.audio_preview as audio_preview
from helpers import capture_media_commands, patch_probe_media, write_trim_timeline
from vided.errors import ProjectError
from vided.project import read_json, write_json
from vided.trim_timeline import TrimSegment


def _write_raw_trim_timeline(project: Path, segments: list[dict[str, Any]]) -> None:
    cfg = read_json(project / "project.json")
    cfg["trim_timeline"] = {"schema_version": 1, "segments": segments}
    write_json(project / "project.json", cfg)


@pytest.fixture(autouse=True)
def unavailable_source(trimmed_project) -> None:
    trimmed_project.paths.original.unlink()


def test_audio_preview_defaults_to_longest_normal_unmuted_segment_start(
    trimmed_project, monkeypatch
) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, audio_preview, duration=30.0)
    write_trim_timeline(
        project,
        [
            TrimSegment(source_start=0.0, source_end=5.0),
            TrimSegment(source_start=5.0, source_end=13.0, speed=8.0, mute_audio=True),
            TrimSegment(source_start=13.0, source_end=33.0),
        ],
    )
    calls = capture_media_commands(monkeypatch, audio_preview)

    result = audio_preview.render_audio_preview(
        project,
        audio_preset="voice-safe",
        overwrite=True,
        dry_run=True,
    )

    cmd = result.command
    assert cmd == calls[0].command
    assert calls[0].dry_run is True
    assert result.path == project / "output" / "audio-preview-voice-safe-6s.mp4"
    assert result.dry_run is True
    assert result.wrote_files is False
    assert cmd[cmd.index("-ss") + 1] == "6"
    assert cmd[cmd.index("-t") + 1] == "15"
    assert cmd[cmd.index("-af") + 1] == audio_preview.audio_filter_for_preset("voice-safe")


def test_audio_preview_caps_auto_duration_to_selected_segment(trimmed_project, monkeypatch) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, audio_preview, duration=30.0)
    write_trim_timeline(project, [TrimSegment(source_start=0.0, source_end=6.0)])
    calls = capture_media_commands(monkeypatch, audio_preview)

    result = audio_preview.render_audio_preview(
        project,
        audio_preset="level",
        duration=20.0,
        dry_run=True,
    )

    cmd = result.command
    assert cmd == calls[0].command
    assert calls[0].dry_run is True
    assert cmd[cmd.index("-ss") + 1] == "0"
    assert cmd[cmd.index("-t") + 1] == "6"


@pytest.mark.parametrize("invalid_metadata", [False, True])
def test_audio_preview_manual_start_bypasses_timeline_without_source(
    trimmed_project, monkeypatch, invalid_metadata
) -> None:
    project = trimmed_project.root
    if invalid_metadata:
        _write_raw_trim_timeline(project, [{"source_start": 0.0, "source_end": -1.0}])

    def unexpected_parse(*args, **kwargs):
        pytest.fail("explicit --start must bypass timeline parsing")

    monkeypatch.setattr(audio_preview, "require_project_timeline", unexpected_parse)
    patch_probe_media(monkeypatch, audio_preview, duration=10.0)
    calls = capture_media_commands(monkeypatch, audio_preview)

    result = audio_preview.render_audio_preview(
        project,
        audio_preset="level",
        start=2.5,
        dry_run=True,
    )

    cmd = result.command
    assert cmd == calls[0].command
    assert calls[0].dry_run is True
    assert cmd[cmd.index("-ss") + 1] == "2.5"
    assert cmd[cmd.index("-t") + 1] == "7.5"
    assert cmd[cmd.index("-i") + 1] == str(trimmed_project.paths.trimmed)
    assert cmd[cmd.index("-af") + 1] == audio_preview.audio_filter_for_preset("level")


def test_audio_preview_falls_back_when_no_normal_unmuted_segment(
    trimmed_project, monkeypatch, capsys
) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, audio_preview, duration=30.0)
    write_trim_timeline(
        project, [TrimSegment(source_start=0.0, source_end=8.0, speed=8.0, mute_audio=True)]
    )
    calls = capture_media_commands(monkeypatch, audio_preview)

    result = audio_preview.render_audio_preview(project, audio_preset="level", dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert calls[0].dry_run is True
    assert cmd[cmd.index("-ss") + 1] == "0"
    assert cmd[cmd.index("-t") + 1] == "15"
    assert "no normal-speed audio segment found" in capsys.readouterr().err


@pytest.mark.parametrize("invalid_metadata", [False, True])
@pytest.mark.parametrize("dry_run", [False, True])
def test_audio_preview_requires_saved_metadata_without_source_analysis(
    trimmed_project, monkeypatch, invalid_metadata, dry_run
) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, audio_preview, duration=20.0)
    if invalid_metadata:
        _write_raw_trim_timeline(
            project,
            [
                {
                    "source_start": 0.0,
                    "source_end": 10.0,
                    "output_start": 0.0,
                    "output_end": 99.0,
                    "speed": 1.0,
                    "mute_audio": False,
                }
            ],
        )
    calls = capture_media_commands(monkeypatch, audio_preview)

    with pytest.raises(ProjectError, match="valid saved trim timeline metadata") as exc:
        audio_preview.render_audio_preview(project, audio_preset="level", dry_run=dry_run)

    assert "--start in trimmed-video seconds" in str(exc.value)
    assert f"vided trim {project} --overwrite" in str(exc.value)
    assert not calls


def test_audio_preview_rejects_invalid_manual_start(trimmed_project, monkeypatch) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, audio_preview, duration=10.0)

    with pytest.raises(ValueError, match="start must be before"):
        audio_preview.render_audio_preview(
            project,
            audio_preset="level",
            start=10.0,
            dry_run=True,
        )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("option", ["start", "duration"])
def test_preview_rejects_nonfinite_window(trimmed_project, monkeypatch, value, option):
    patch_probe_media(monkeypatch, audio_preview, duration=10.0)
    calls = capture_media_commands(monkeypatch, audio_preview)
    with pytest.raises(ValueError, match="finite"):
        audio_preview.render_audio_preview(
            trimmed_project.root, audio_preset="level", dry_run=True, **{option: value}
        )
    assert not calls
