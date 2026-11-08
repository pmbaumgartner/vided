from __future__ import annotations

import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from helpers import filtergraph_from
from vided import cli, transcribe
from vided.documents import read_document, write_json
from vided.project import Project
from vided.skill_installer import load_packaged_skill


def test_init_uses_derived_project_dir_when_only_source_is_given(
    tmp_path, monkeypatch, media_commands
) -> None:
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "Meeting Recording (Final)_v2.mov"
    source.write_bytes(b"recording")
    assert cli.main(["init", source.name]) == 0
    project = tmp_path / "meeting-recording-final-v2"
    assert Project.load(project).config.original_path == Path("input/original.mov")
    original = project / "input/original.mov"
    assert original.read_bytes() == source.read_bytes()
    assert not original.is_symlink()


def test_init_accepts_project_folder_argument(tmp_path, monkeypatch, media_commands, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "input.mp4").write_bytes(b"recording")
    assert cli.main(["init", "input.mp4", "custom-project"]) == 0
    project = tmp_path / "custom-project"
    assert Project.load(project).config.original_path == Path("input/original.mp4")
    assert (project / "input/original.mp4").read_bytes() == b"recording"
    assert f"Next: `vided trim {project.resolve()}`" in capsys.readouterr().out


def test_init_symlinks_source(tmp_path, monkeypatch, media_commands, capsys):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "input.mp4"
    source.write_bytes(b"recording")
    assert cli.main(["init", source.name, "custom-project", "--symlink"]) == 0
    project = tmp_path / "custom-project"
    assert Project.load(project).config.original_path == Path("input/original.mp4")
    original = project / "input/original.mp4"
    assert original.is_symlink()
    assert original.resolve() == source
    assert "linked" in capsys.readouterr().out


def test_doctor_checks_required_tools(monkeypatch, capsys) -> None:
    checked_tools: list[str] = []

    def fake_ensure_tool(tool: str) -> str:
        checked_tools.append(tool)
        return f"/usr/bin/{tool}"

    monkeypatch.setattr(cli, "ensure_tool", fake_ensure_tool)

    assert cli.main(["doctor"]) == 0
    assert {"ffmpeg", "ffprobe"} <= set(checked_tools)
    output = capsys.readouterr().out
    for tool in ("ffmpeg", "ffprobe"):
        assert f"/usr/bin/{tool}" in output


def test_doctor_reports_optional_asr_without_affecting_status(monkeypatch, capsys) -> None:
    import sys

    monkeypatch.setattr(cli, "ensure_tool", lambda tool: f"/usr/bin/{tool}")
    monkeypatch.setitem(sys.modules, "onnx_asr", SimpleNamespace())
    monkeypatch.setattr(cli, "version", lambda name: "0.12.0")
    assert cli.doctor() == 0
    assert "onnx_asr 0.12.0" in capsys.readouterr().out
    monkeypatch.setitem(sys.modules, "onnx_asr", None)
    assert cli.doctor() == 0
    assert "not installed (optional)" in capsys.readouterr().out


def test_transcribe_command_profiles_and_summary(
    media_project, media_commands, monkeypatch, capsys
) -> None:
    import sys

    import numpy as np

    media_commands.probe("original.mp4", duration=65)
    asr_seconds_per_chunk = 6.5
    now = [0.0]

    class VadModel:
        _np = np

        def reset_states(self):
            pass

        def __call__(self, chunk):
            return 0.9

    class AsrModel:
        def with_timestamps(self):
            return self

        def recognize(self, waveform, *, sample_rate):
            now[0] += asr_seconds_per_chunk
            return SimpleNamespace(tokens=[" Hello", "."], timestamps=[0.08, 0.16])

    monkeypatch.setattr(transcribe, "SileroOnnxVadModel", lambda **kwargs: VadModel())
    monkeypatch.setitem(
        sys.modules, "onnx_asr", SimpleNamespace(load_model=lambda *a, **k: AsrModel())
    )
    monkeypatch.setattr(transcribe, "version", lambda name: "0.12.0")
    monkeypatch.setattr(transcribe.time, "monotonic", lambda: now[0])
    project = media_project.root
    for profile, cap, chunks in [("fast", 60, 2), ("low-memory", 20, 4)]:
        args = ["transcribe", str(project)]
        if profile != "fast":
            args += ["--profile", profile, "--overwrite"]
        assert cli.main(args) == 0
        document = read_document(media_project.paths.transcript_json)
        assert document["quantization"] == "int8"
        assert document["chunking"] == {"profile": profile, "max_chunk_seconds": cap}
        assert len(document["chunks"]) == chunks
        assert document["lines"][0]["words"][0]["text"] == "Hello."
        assert media_project.paths.transcript_md.is_file()
        output = capsys.readouterr().out
        elapsed = chunks * asr_seconds_per_chunk
        for text in [
            "transcript.json",
            "transcript.md",
            "65.0s",
            f"{elapsed:.1f}s",
            f"{65 / elapsed:.2f}× real time",
        ]:
            assert text in output


def test_version_flags_print_current_version(capsys) -> None:
    expected = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"][
        "version"
    ]
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == expected

    assert cli.main(["-v"]) == 0
    assert capsys.readouterr().out.strip() == expected


def test_ui_passes_frame_generation_options(media_project, monkeypatch, capsys) -> None:
    from vided import frames, ui_server

    class Server:
        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(ui_server, "ThreadingHTTPServer", lambda *args: Server())
    monkeypatch.setattr(ui_server.webbrowser, "open", lambda url: pytest.fail("browser opened"))
    frames.generate_frames(Project.load(media_project.root))
    frame = media_project.paths.frames_dir / "frame_000001.jpg"
    Image.new("RGB", (640, 360), "red").save(frame)
    assert (
        cli.main(
            [
                "ui",
                str(media_project.root),
                "--no-open",
                "--frame-interval",
                "0.5",
                "--thumbnail-width",
                "960",
                "--regenerate-frames",
            ]
        )
        == 0
    )
    document = read_document(media_project.paths.frames_json)
    assert document["interval"] == 0.5
    assert document["thumbnail_width"] == 960
    assert [f["time"] for f in document["frames"]] == [i * 0.5 for i in range(40)]
    with Image.open(frame) as image:
        assert image.size == (960, 540)
    assert "http://127.0.0.1:8765/" in capsys.readouterr().out

    # With no sampling overrides, only --regenerate-frames invalidates this cache.
    Image.new("RGB", (960, 540), "red").save(frame)
    cached = frame.read_bytes()
    assert cli.main(["ui", str(media_project.root), "--no-open", "--regenerate-frames"]) == 0
    assert frame.read_bytes() != cached
    with Image.open(frame) as image:
        assert image.size == (960, 540)


@pytest.mark.parametrize(
    ("command", "sample_label", "output_label"),
    [("trim", "Trim sample", "Trimmed video"), ("render", "Render sample", "Rendered video")],
)
@pytest.mark.parametrize("sample", [False, True])
def test_compressed_result_output(
    command, sample_label, output_label, sample, media_project, capsys
) -> None:
    args = [command, str(media_project.root), "--compress", "smart", "--overwrite"]
    if sample:
        args.extend(["--sample-duration", "5"])
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    label = sample_label if sample else output_label
    if sample:
        prefix = "trim" if command == "trim" else "final"
        path = media_project.root / f"output/{prefix}-sample-smart.mp4"
    else:
        path = (
            media_project.paths.trimmed
            if command == "trim"
            else media_project.root / "output/final.mp4"
        )
    assert path.is_file()
    assert "Compression: smart" in output and "libx264" in output
    assert f"{label}: {path}" in output
    if sample:
        assert "Sample size: 128 B" in output
        assert "estimated full size: 512 B" in output
        assert "Final size:" not in output
    else:
        assert "Final size: 128 B" in output
        assert "saved 99%" in output
        assert "estimated full size:" not in output


@pytest.mark.parametrize("command", ["trim", "render"])
@pytest.mark.parametrize("existing_output", [False, True])
@pytest.mark.parametrize(
    "option,error",
    [
        (["--sample-output", "output/probe.mp4"], "--sample-output requires --sample-duration"),
        (["--max-fps", "24"], "--max-fps requires --compress smart"),
    ],
)
def test_invalid_output_options_fail_before_work(
    basic_project, media_commands, capsys, command, existing_output, option, error
) -> None:
    project = basic_project.root
    if existing_output:
        basic_project.paths.trimmed.write_bytes(b"existing trim")
        basic_project.paths.output_dir.mkdir()
        (basic_project.paths.output_dir / "final.mp4").write_bytes(b"existing final")
    before = {p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file()}

    assert cli.main([command, str(project), *option, "--overwrite"]) == 1
    assert error in capsys.readouterr().err
    assert not media_commands
    after = {p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file()}
    assert after == before


@pytest.mark.parametrize("minimum_display", [1.25, 3])
def test_trim_passes_detector_and_vad_options(
    media_project, monkeypatch, media_commands, minimum_display
) -> None:
    import numpy as np

    from vided import vad

    class Model:
        _np = np

        def reset_states(self):
            self.index = 0

        def __call__(self, chunk):
            self.index += 1
            return 0.9 if self.index <= 64 else 0.0

    monkeypatch.setattr(vad, "SileroOnnxVadModel", lambda **kwargs: Model())
    assert (
        cli.main(
            [
                "trim",
                str(media_project.root),
                "--overwrite",
                "--detector",
                "vad",
                "--vad-threshold",
                "0.4",
                "--vad-min-speech",
                "200ms",
                "--vad-min-silence",
                "350ms",
                "--vad-speech-pad",
                "125ms",
                "--vad-merge-gap",
                "0.3",
                "--speed-indicator",
                "--speed-indicator-corner",
                "bottom-right",
                "--speed-indicator-theme",
                "light",
                "--speed-indicator-min-duration",
                str(minimum_display),
            ]
        )
        == 0
    )
    report = read_document(media_project.root / "work/vad_ranges.json")
    assert report["settings"] == {
        "threshold": 0.4,
        "min_speech": 0.2,
        "min_silence": 0.35,
        "speech_pad": 0.125,
        "merge_gap": 0.3,
        "manual_keep_ranges": [],
    }
    timeline = Project.load(media_project.root).require_timeline()
    assert timeline.segments[0].speed == 1
    assert timeline.segments[-1].speed == 8 and timeline.segments[-1].mute_audio
    assert 0 < timeline.output_duration < 20
    command = next(c for c in reversed(media_commands) if "-filter_complex" in c)
    graph = filtergraph_from(command)
    badges = [Path(arg) for arg in command if arg.endswith(".png")]
    if minimum_display == 3:
        assert not badges
        assert "overlay=" not in graph
    else:
        assert "main_w-overlay_w-" in graph and "main_h-overlay_h-" in graph
        assert len(badges) == 1
        with Image.open(badges[0]) as image:
            assert image.mode == "RGBA"
            pixel = image.getpixel((image.width // 2, 2))
            assert isinstance(pixel, tuple)
            assert pixel[0] > 200


@pytest.mark.parametrize("dry_run", [False, True])
def test_trim_renders_final_video_and_saves_its_settings(media_project, capsys, dry_run) -> None:
    project = media_project.root
    final = media_project.paths.final
    final.parent.mkdir()
    final.write_bytes(b"accepted final")
    trimmed_before = media_project.paths.trimmed.read_bytes()
    metadata_before = media_project.paths.project_json.read_bytes()
    args = ["trim", str(project), "--loudness-margin", "0.1s", "--final", "--overwrite"]
    if dry_run:
        args.append("--dry-run")
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    if dry_run:
        assert final.read_bytes() == b"accepted final"
        assert media_project.paths.trimmed.read_bytes() == trimmed_before
        assert media_project.paths.project_json.read_bytes() == metadata_before
        assert f"Would write rendered video: {final}" in output
    else:
        assert final.read_bytes() == media_project.paths.trimmed.read_bytes() == b"e" * 128
        assert Project.load(project).config.trim.loudness.margin == (0.1, 0.1)
        assert f"Rendered video: {final}" in output


def test_trim_final_applies_redactions(media_project, media_commands) -> None:
    write_json(
        media_project.paths.redactions_json,
        {
            "schema_version": 1,
            "times": "source",
            "redactions": [
                {
                    "id": "r1",
                    "source_start": 0,
                    "source_end": 1,
                    "rect": {"x": 0, "y": 0, "w": 9, "h": 9},
                }
            ],
        },
    )

    assert cli.main(["trim", str(media_project.root), "--final", "--overwrite"]) == 0

    render = media_commands[-1]
    assert render[render.index("-i") + 1] == str(media_project.paths.trimmed)
    assert "boxblur" in filtergraph_from(render)
    assert media_project.paths.final.read_bytes() == b"e" * 128


def test_trim_passes_sample_options(media_project, media_commands, capsys, monkeypatch) -> None:
    project = media_project.root
    # Relative paths are from the current directory.
    monkeypatch.chdir(project)
    destination = project / "output/trim-test.mp4"
    destination.parent.mkdir()
    destination.write_bytes(b"old sample")
    protected = [
        media_project.paths.original,
        media_project.paths.trimmed,
        media_project.paths.project_json,
    ]
    before = {p: p.read_bytes() for p in protected}
    assert (
        cli.main(
            [
                "trim",
                str(project),
                "--sample-duration",
                "5",
                "--sample-output",
                "output/trim-test.mp4",
                "--allow-larger",
                "--overwrite",
            ]
        )
        == 0
    )
    assert destination.read_bytes() == b"e" * 128
    command = next(c for c in reversed(media_commands) if "-filter_complex" in c)
    assert float(command[command.index("-t") + 1]) == 5
    assert {p: p.read_bytes() for p in protected} == before
    assert f"Trim sample: {destination}" in capsys.readouterr().out


def test_render_passes_audio_preset(media_project, media_commands) -> None:
    assert cli.main(["render", str(media_project.root), "--audio-preset", "voice-safe"]) == 0
    command = media_commands[-1]
    assert command[command.index("-i") + 1] == str(media_project.paths.trimmed)
    graph = filtergraph_from(command)
    assert "loudnorm=I=-18" in graph and "acompressor=" in graph
    assert command[command.index("-c:a") + 1] == "aac"
    assert (media_project.root / "output/final.mp4").read_bytes() == b"e" * 128


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_render_passes_render_source(media_project, media_commands, source) -> None:
    assert (
        cli.main(
            [
                "render",
                str(media_project.root),
                "--source",
                source,
                "--audio-preset",
                "level",
            ]
        )
        == 0
    )
    command = media_commands[-1]
    selected = media_project.paths.original if source == "original" else media_project.paths.trimmed
    assert command[command.index("-i") + 1] == str(selected)
    if source == "original":
        assert "trim=start=0:end=20" in filtergraph_from(command)
    assert (media_project.root / "output/final.mp4").is_file()


def test_render_passes_smart_compression_options(media_project, media_commands) -> None:
    assert (
        cli.main(
            [
                "render",
                str(media_project.root),
                "--compress",
                "smart",
                "--compression-priority",
                "size",
                "--max-fps",
                "24",
            ]
        )
        == 0
    )
    command = media_commands[-1]
    assert command[command.index("-c:v") + 1] == "libx265"
    assert command[command.index("-tag:v") + 1] == "hvc1"
    assert "fps=fps=24" in filtergraph_from(command)
    assert (media_project.root / "output/final.mp4").read_bytes() == b"e" * 64


def test_trim_passes_smart_compression_options(media_project, media_commands) -> None:
    assert (
        cli.main(
            [
                "trim",
                str(media_project.root),
                "--overwrite",
                "--compress",
                "smart",
                "--compression-priority",
                "size",
                "--max-fps",
                "24",
            ]
        )
        == 0
    )
    command = media_commands[-1]
    assert command[command.index("-c:v") + 1] == "libx265"
    assert "fps=fps=24" in filtergraph_from(command)
    assert media_project.paths.trimmed.read_bytes() == b"e" * 64
    assert Project.load(media_project.root).require_timeline().output_duration == 20


def test_render_sample_prints_sample_estimate(
    media_project, media_commands, capsys, monkeypatch
) -> None:
    monkeypatch.chdir(media_project.root)
    protected = [
        media_project.paths.original,
        media_project.paths.trimmed,
        media_project.paths.project_json,
    ]
    before = {p: p.read_bytes() for p in protected}
    assert (
        cli.main(
            [
                "render",
                str(media_project.root),
                "--sample-duration",
                "5",
                "--sample-output",
                "output/probe.mp4",
            ]
        )
        == 0
    )
    path = media_project.root / "output/probe.mp4"
    assert path.read_bytes() == b"e" * 128
    command = media_commands[-1]
    assert float(command[command.index("-t") + 1]) == 5
    assert {p: p.read_bytes() for p in protected} == before
    output = capsys.readouterr().out
    assert f"Render sample: {path}" in output
    assert "Sample size: 128 B" in output
    assert "estimated full size: 512 B" in output


def test_contact_sheet_defaults_to_trimmed_source(media_project, media_commands) -> None:
    assert cli.main(["contact-sheet", str(media_project.root)]) == 0
    assert all(c[c.index("-i") + 1] == str(media_project.paths.trimmed) for c in media_commands)
    with Image.open(media_project.root / "output/contact-sheet-trimmed.jpg") as image:
        assert image.width > 0 and image.height > 0


@pytest.mark.parametrize("dry_run", [False, True])
def test_contact_sheet_passes_final_source_options(
    media_project, media_commands, monkeypatch, dry_run
) -> None:
    project = media_project.root
    monkeypatch.chdir(project)
    final = project / "output/custom-final.mp4"
    final.parent.mkdir()
    final.write_bytes(b"custom final")
    destination = project / "output/sheet.png"
    destination.write_bytes(b"accepted sheet")
    args = [
        "contact-sheet",
        str(project),
        "--source",
        "final",
        "--final-video",
        "output/custom-final.mp4",
        "--output",
        "output/sheet.png",
        "--overwrite",
    ]
    if dry_run:
        args.append("--dry-run")
    assert cli.main(args) == 0
    assert media_commands
    assert all(c[c.index("-i") + 1] == str(final) for c in media_commands)
    if dry_run:
        assert destination.read_bytes() == b"accepted sheet"
    else:
        with Image.open(destination) as image:
            assert image.format == "PNG"


def test_audio_presets_lists_available_presets(capsys) -> None:
    assert cli.main(["audio-presets"]) == 0
    rows = [line.split("\t", 1) for line in capsys.readouterr().out.splitlines()]
    assert {name for name, _ in rows} == {"none", "level", "voice-safe"}
    assert all(description.strip() for _, description in rows)


@pytest.mark.parametrize("dry_run", [False, True])
def test_audio_preview_passes_options(
    media_project, media_commands, capsys, monkeypatch, dry_run
) -> None:
    project = media_project.root
    monkeypatch.chdir(project)
    destination = project / "output/level.mp4"
    destination.parent.mkdir()
    destination.write_bytes(b"accepted preview")
    args = [
        "audio-preview",
        str(project),
        "--audio-preset",
        "level",
        "--sample-start",
        "2.5",
        "--sample-duration",
        "15",
        "--output",
        "output/level.mp4",
        "--overwrite",
    ]
    if dry_run:
        args.append("--dry-run")
    assert cli.main(args) == 0
    command = media_commands[-1]
    assert float(command[command.index("-ss") + 1]) == 2.5
    assert float(command[command.index("-t") + 1]) == 15
    assert command[command.index("-i") + 1] == str(media_project.paths.trimmed)
    assert "loudnorm=I=-18" in command[command.index("-af") + 1]
    assert destination.read_bytes() == (b"accepted preview" if dry_run else b"e" * 128)
    label = "Would write audio preview" if dry_run else "Audio preview"
    assert f"{label}: {destination}" in capsys.readouterr().out


def test_install_skill_passes_options(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    destination = tmp_path / "codex/skills/vided/SKILL.md"
    destination.parent.mkdir(parents=True)
    destination.write_text("existing skill")
    args = ["install-skill", "--agent", "codex", "--overwrite"]
    assert cli.main([*args, "--dry-run"]) == 0
    assert destination.read_text() == "existing skill"
    assert "Would install codex skill:" in capsys.readouterr().out
    assert cli.main(args) == 0
    assert destination.read_text() == load_packaged_skill()
    assert str(destination) in capsys.readouterr().out


def test_install_skill_rejects_invalid_agent() -> None:
    assert cli.main(["install-skill", "--agent", "other"]) == 2


def test_ui_reports_invalid_frame_settings_before_media_work(
    basic_project, media_commands, capsys
) -> None:
    cfg = read_document(basic_project.paths.project_json)
    cfg["frames"] = {"interval": "invalid"}
    write_json(basic_project.paths.project_json, cfg)
    basic_project.paths.trimmed.write_bytes(b"unchanged video")

    assert cli.main(["ui", str(basic_project.root), "--no-open"]) == 1
    error = capsys.readouterr().err
    assert "project.json frames.interval" in error
    assert "Traceback" not in error
    assert not media_commands
    assert basic_project.paths.trimmed.read_bytes() == b"unchanged video"
