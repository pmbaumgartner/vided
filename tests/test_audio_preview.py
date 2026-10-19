from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import vided.audio_preview as audio_preview
from helpers import capture_media_commands, patch_probe_media, write_trim_timeline
from vided.project import read_json, write_json
from vided.trim_timeline import TrimSegment, TrimTimeline


def _write_raw_trim_timeline(project: Path, segments: list[dict[str, Any]]) -> None:
    cfg = read_json(project / "project.json")
    cfg["trim_timeline"] = {"schema_version": 1, "segments": segments}
    write_json(project / "project.json", cfg)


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


def test_audio_preview_manual_start_defaults_to_fifteen_seconds(
    trimmed_project, monkeypatch
) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, audio_preview, duration=30.0)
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
    assert cmd[cmd.index("-t") + 1] == "15"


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


def test_audio_preview_reconstructs_missing_timeline_from_trim_plan(
    trimmed_project, monkeypatch
) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, audio_preview, duration=20.0)
    calls = capture_media_commands(monkeypatch, audio_preview)
    monkeypatch.setattr(
        audio_preview,
        "plan_trim",
        lambda *args, **kwargs: type(
            "Plan",
            (),
            {
                "timeline": TrimTimeline(
                    (
                        TrimSegment(source_start=0.0, source_end=3.0),
                        TrimSegment(source_start=10.0, source_end=18.0),
                    )
                )
            },
        )(),
    )

    result = audio_preview.render_audio_preview(project, audio_preset="level", dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert calls[0].dry_run is True
    assert cmd[cmd.index("-ss") + 1] == "3"
    assert cmd[cmd.index("-t") + 1] == "8"


def test_audio_preview_reconstructs_invalid_timeline_from_trim_plan(
    trimmed_project, monkeypatch
) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, audio_preview, duration=20.0)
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
    monkeypatch.setattr(
        audio_preview,
        "plan_trim",
        lambda *args, **kwargs: type(
            "Plan",
            (),
            {
                "timeline": TrimTimeline(
                    (
                        TrimSegment(source_start=0.0, source_end=3.0),
                        TrimSegment(source_start=10.0, source_end=18.0),
                    )
                )
            },
        )(),
    )

    result = audio_preview.render_audio_preview(project, audio_preset="level", dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert calls[0].dry_run is True
    assert cmd[cmd.index("-ss") + 1] == "3"
    assert cmd[cmd.index("-t") + 1] == "8"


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
