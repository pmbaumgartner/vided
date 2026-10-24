from __future__ import annotations

from helpers import capture_media_commands, filtergraph_from, patch_probe_media, write_trim_timeline
from vided.audio_presets import audio_filter_for_preset
from vided.trim_timeline import TrimSegment
from vided.project import write_json
import vided.render as render


def test_render_audio_preset_none_uses_copy_fast_path(trimmed_project, monkeypatch) -> None:
    project = trimmed_project.root
    calls = capture_media_commands(monkeypatch, render)
    patch_probe_media(monkeypatch, render)

    result = render.render_project(project, audio_preset="none", dry_run=True)

    assert result.command is None
    assert calls == []


def test_render_audio_preset_filters_audio_and_copies_video_without_redactions(
    trimmed_project, monkeypatch
) -> None:
    project = trimmed_project.root
    calls = capture_media_commands(monkeypatch, render)
    patch_probe_media(monkeypatch, render)

    result = render.render_project(project, audio_preset="level", dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert calls[0].dry_run is True
    assert cmd is not None
    assert "-filter_complex" not in cmd
    assert cmd[cmd.index("-map") + 1] == "0:v:0"
    assert cmd[cmd.index("-c:v") + 1] == "copy"
    assert cmd[cmd.index("-af") + 1] == audio_filter_for_preset("level")
    assert cmd[cmd.index("-c:a") + 1] == "aac"


def test_render_audio_preset_combines_audio_and_redaction_filtergraphs(
    trimmed_project, monkeypatch
) -> None:
    project = trimmed_project.root
    write_json(
        project / "redactions.json",
        {
            "timeline": "source",
            "video": {"duration": 10.0, "width": 1920, "height": 1080},
            "redactions": [
                {
                    "source_start": 1.0,
                    "source_end": 2.0,
                    "rect": {"x": 10, "y": 20, "w": 100, "h": 80},
                    "style": {"type": "solid", "color": "black"},
                }
            ],
        },
    )
    calls = capture_media_commands(monkeypatch, render)
    patch_probe_media(monkeypatch, render)

    result = render.render_project(project, audio_preset="voice-safe", dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert calls[0].dry_run is True
    assert cmd is not None
    graph = filtergraph_from(cmd)
    assert "drawbox" in graph
    audio_chain = next(chain for chain in graph.split(";") if "loudnorm=" in chain)
    assert "[0:a]" in audio_chain
    label = "[" + audio_chain.rsplit("[", 1)[1]
    assert any(cmd[i + 1] == label for i, arg in enumerate(cmd[:-1]) if arg == "-map")
    assert "acompressor=" in audio_chain
    assert cmd[cmd.index("-c:a") + 1] == "aac"


def test_render_audio_preset_warns_and_renders_video_only_without_audio(
    trimmed_project, monkeypatch, capsys
) -> None:
    project = trimmed_project.root
    calls = capture_media_commands(monkeypatch, render)
    patch_probe_media(monkeypatch, render, has_audio=False)

    result = render.render_project(project, audio_preset="level", dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert calls[0].dry_run is True
    assert cmd is not None
    assert "-c:a" not in cmd
    assert "audio preset requested but trimmed video has no audio stream" in capsys.readouterr().err


def test_render_honors_explicit_audio_settings_and_default_copy(
    trimmed_project, monkeypatch
) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, render)
    capture_media_commands(monkeypatch, render)
    write_trim_timeline(project, [TrimSegment(0, 10)])
    from vided.project import read_json

    cfg = read_json(project / "project.json")
    cfg["render"].update(audio_codec="aac", audio_bitrate="96k")
    write_json(project / "project.json", cfg)
    cmd = render.render_project(project, render_source="original", dry_run=True).command
    assert cmd is not None
    assert cmd[cmd.index("-c:a") + 1] == "aac"
    assert cmd[cmd.index("-b:a") + 1] == "96k"
    cfg["render"].pop("audio_codec")
    cfg["render"].pop("audio_bitrate")
    write_json(project / "project.json", cfg)
    write_json(
        project / "redactions.json",
        {
            "timeline": "source",
            "redactions": [
                {
                    "source_start": 1,
                    "source_end": 2,
                    "rect": {"x": 0, "y": 0, "w": 10, "h": 10},
                    "style": {"type": "solid", "color": "black"},
                }
            ],
        },
    )
    cmd = render.render_project(project, dry_run=True).command
    assert cmd is not None
    assert cmd[cmd.index("-c:a") + 1] == "copy"
    assert "-b:a" not in cmd


def test_render_sample_has_bounded_media_output_options(trimmed_project, monkeypatch) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, render)
    capture_media_commands(monkeypatch, render)
    write_trim_timeline(project, [TrimSegment(0, 10)])
    result = render.render_project(
        project, render_source="original", sample_duration=2.5, dry_run=True
    )
    cmd = result.command
    assert cmd is not None
    assert cmd.index("-t") > cmd.index("-i")
    assert cmd[cmd.index("-t") + 1] == "2.5"
    assert "-sn" in cmd and "-dn" in cmd and "-shortest" in cmd
    assert cmd[cmd.index("-map_chapters") + 1] == "-1"
    assert "+faststart" in cmd[cmd.index("-movflags") + 1]
    assert cmd[-1] == str(result.path)
    assert not result.path.exists()
