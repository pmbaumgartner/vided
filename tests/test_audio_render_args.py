from __future__ import annotations

import vided.render as render
from helpers import filtergraph_from, write_trim_timeline
from vided.documents import write_json
from vided.encoding import OutputOptions
from vided.project import Project
from vided.trim_timeline import TrimSegment


def test_render_audio_preset_filters_audio_and_copies_video_without_redactions(
    trimmed_project, media_commands
) -> None:
    project = trimmed_project.root

    result = render.render_project(Project.load(project), audio_preset="level", dry_run=True)

    cmd = result.command
    assert cmd == media_commands[0]
    assert cmd is not None
    maps = [cmd[i + 1] for i, arg in enumerate(cmd[:-1]) if arg == "-map"]
    assert maps[0] == "0:v:0"
    assert cmd[cmd.index("-c:v") + 1] == "copy"
    graph = filtergraph_from(cmd)
    assert "loudnorm=I=-18" in graph and maps[1] in graph
    assert cmd[cmd.index("-c:a") + 1] == "aac"


def test_render_audio_preset_combines_audio_and_redaction_filtergraphs(
    trimmed_project, media_commands
) -> None:
    project = trimmed_project.root
    write_json(
        project / "redactions.json",
        {
            "schema_version": 1,
            "times": "source",
            "redactions": [
                {
                    "id": "r1",
                    "source_start": 1.0,
                    "source_end": 2.0,
                    "rect": {"x": 10, "y": 20, "w": 100, "h": 80},
                    "style": {"type": "solid", "color": "black"},
                }
            ],
        },
    )

    result = render.render_project(Project.load(project), audio_preset="voice-safe", dry_run=True)

    cmd = result.command
    assert cmd == media_commands[0]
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
    trimmed_project, media_commands, capsys
) -> None:
    project = trimmed_project.root
    media_commands.probe(has_audio=False)

    result = render.render_project(Project.load(project), audio_preset="level", dry_run=True)

    cmd = result.command
    assert cmd == media_commands[0]
    assert cmd is not None
    assert "-c:a" not in cmd
    assert (
        "audio preset requested but the trimmed video has no audio stream"
        in capsys.readouterr().err
    )


def test_render_honors_explicit_audio_settings_and_default_copy(
    trimmed_project, media_commands
) -> None:
    project = trimmed_project.root
    write_trim_timeline(project, [TrimSegment(0, 10)])
    from vided.documents import read_document

    cfg = read_document(project / "project.json")
    cfg["encoding"].update(audio_encoder="aac", audio_bitrate="96k")
    write_json(project / "project.json", cfg)
    cmd = render.render_project(Project.load(project), source="original", dry_run=True).command
    assert cmd is not None
    assert cmd[cmd.index("-c:a") + 1] == "aac"
    assert cmd[cmd.index("-b:a") + 1] == "96k"
    cfg["encoding"].pop("audio_encoder")
    cfg["encoding"].pop("audio_bitrate")
    write_json(project / "project.json", cfg)
    write_json(
        project / "redactions.json",
        {
            "schema_version": 1,
            "times": "source",
            "redactions": [
                {
                    "id": "r1",
                    "source_start": 1,
                    "source_end": 2,
                    "rect": {"x": 0, "y": 0, "w": 10, "h": 10},
                    "style": {"type": "solid", "color": "black"},
                }
            ],
        },
    )
    cmd = render.render_project(Project.load(project), dry_run=True).command
    assert cmd is not None
    assert cmd[cmd.index("-c:a") + 1] == "copy"
    assert "-b:a" not in cmd


def test_render_sample_has_bounded_media_output_options(trimmed_project, media_commands) -> None:
    project = trimmed_project.root
    write_trim_timeline(project, [TrimSegment(0, 10)])
    result = render.render_project(
        Project.load(project),
        source="original",
        dry_run=True,
        options=OutputOptions(sample_duration=2.5),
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
