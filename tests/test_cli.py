from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
import re
from types import SimpleNamespace
import tomllib
from unittest.mock import Mock

import pytest

from helpers import patch_probe_media, stub_trim_segments
from vided import cli, transcribe, trimmer
from vided.project import load_project, save_project, write_json
from vided.skill_installer import SkillInstallResult
from vided.trim_timeline import project_timeline, build_trim_timeline, timeline_fingerprint


@pytest.fixture
def trim_cli_stubs(monkeypatch):
    plan = object()
    plan_trim = Mock(return_value=plan)
    run_trim_plan = Mock(
        return_value=SimpleNamespace(
            path=Path("project-dir/work/trimmed.mp4"), sample=None, compression=None
        )
    )
    monkeypatch.setattr(cli, "plan_trim", plan_trim)
    monkeypatch.setattr(cli, "run_trim_plan", run_trim_plan)
    return SimpleNamespace(plan=plan, plan_trim=plan_trim, run_trim_plan=run_trim_plan)


def test_default_project_dir_is_derived_from_source_filename() -> None:
    assert cli._default_project_dir(Path("Meeting Recording (Final)_v2.mov")) == Path(
        "meeting-recording-final-v2"
    )


def test_init_uses_derived_project_dir_when_only_source_is_given(monkeypatch) -> None:
    create_project = Mock(return_value={"original_path": "input/original.mp4"})

    monkeypatch.setattr(cli, "create_project", create_project)

    assert cli.main(["init", "Meeting Recording.mov"]) == 0
    assert create_project.call_args.args[0] == Path("Meeting Recording.mov")
    assert create_project.call_args.args[1] == Path("meeting-recording")
    assert create_project.call_args.kwargs["copy_input"] is True


def test_init_accepts_explicit_output_dir_option(monkeypatch, capsys) -> None:
    create_project = Mock(return_value={"original_path": "input/original.mp4"})

    monkeypatch.setattr(cli, "create_project", create_project)

    assert cli.main(["init", "input.mp4", "--output-dir", "custom-project"]) == 0
    assert create_project.call_args.args[0] == Path("input.mp4")
    assert create_project.call_args.args[1] == Path("custom-project")
    output = capsys.readouterr().out
    assert "Next: uvx vided trim <project>" in output


def test_init_accepts_short_output_option_and_symlink(monkeypatch, capsys) -> None:
    create_project = Mock(return_value={"original_path": "input/original.mp4"})
    monkeypatch.setattr(cli, "create_project", create_project)
    assert cli.main(["init", "input.mp4", "-o", "custom-project", "--symlink"]) == 0
    assert create_project.call_args.args[:2] == (Path("input.mp4"), Path("custom-project"))
    assert create_project.call_args.kwargs["copy_input"] is False
    assert "linked" in capsys.readouterr().out


def test_doctor_checks_required_tools(monkeypatch, capsys) -> None:
    checked_tools: list[str] = []

    def fake_ensure_tool(tool: str) -> str:
        checked_tools.append(tool)
        return f"/usr/bin/{tool}"

    monkeypatch.setattr(cli, "ensure_tool", fake_ensure_tool)

    assert cli.doctor() == 0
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


def test_transcribe_command_profiles_and_summary(monkeypatch, capsys) -> None:
    from vided import transcribe

    calls = []

    def run(project, **kwargs):
        calls.append((project, kwargs))
        return Path("transcript.json"), Path("transcript.md"), 100.0, 25.0

    monkeypatch.setattr(transcribe, "transcribe_project", run)
    assert cli.main(["transcribe", "project"]) == 0
    assert calls[-1] == (Path("project"), {"profile": "fast", "overwrite": False})
    assert cli.main(["transcribe", "project", "--profile", "low-memory", "--overwrite"]) == 0
    assert calls[-1] == (Path("project"), {"profile": "low-memory", "overwrite": True})
    output = capsys.readouterr().out
    for text in ["transcript.json", "transcript.md", "100.0s", "25.0s", "4.00× real time"]:
        assert text in output


def test_top_level_help_lists_public_commands_and_version_flags() -> None:
    help_text = cli.help_text()

    for command in (
        "init",
        "trim",
        "render",
        "ui",
        "contact-sheet",
        "install-skill",
        "doctor",
        "transcribe",
    ):
        assert re.search(rf"(?<![\w-]){re.escape(command)}(?![\w-])", help_text)
    assert "--version" in help_text
    assert "-v" in help_text


def test_version_flags_print_current_version(capsys) -> None:
    expected = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"][
        "version"
    ]
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == expected

    assert cli.main(["-v"]) == 0
    assert capsys.readouterr().out.strip() == expected


def test_ui_passes_frame_generation_options(monkeypatch) -> None:
    calls = {}

    def fake_run_ui(project: Path, **kwargs) -> None:
        calls["project"] = project
        calls["kwargs"] = kwargs

    monkeypatch.setattr("vided.ui_server.run_ui", fake_run_ui)

    assert (
        cli.main(
            [
                "ui",
                "project-dir",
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
    assert calls == {
        "project": Path("project-dir"),
        "kwargs": {
            "host": "127.0.0.1",
            "port": 8765,
            "open_browser": False,
            "frame_interval": 0.5,
            "thumbnail_width": 960,
            "regenerate_frames": True,
        },
    }


@pytest.mark.parametrize(
    ("command", "full_output", "sample_prefix"),
    [("trim", "work/trimmed.mp4", "trim"), ("render", "the final video", "final")],
)
def test_output_options_help(command, full_output, sample_prefix) -> None:
    help_output = " ".join(cli.help_text([command]).split())
    for flag in (
        "--compress",
        "--compression-priority",
        "--max-fps",
        "--sample-duration",
        "--sample-output",
        "--allow-larger",
    ):
        assert flag in help_output
    for meaning in ("sample", "instead", "default"):
        assert meaning in help_output.lower()
    assert full_output in help_output
    assert f"output/{sample_prefix}-sample-LABEL.mp4" in help_output


@pytest.mark.parametrize(
    ("command", "sample_label", "output_label"),
    [("trim", "Trim sample", "Trimmed video"), ("render", "Render sample", "Rendered video")],
)
@pytest.mark.parametrize("sample", [False, True])
def test_compressed_result_output(
    command, sample_label, output_label, sample, trim_cli_stubs, monkeypatch, capsys
) -> None:
    result = SimpleNamespace(
        path=Path("project-dir/output/result.mp4"),
        compression=object(),
        sample=object() if sample else None,
    )
    trim_cli_stubs.run_trim_plan.return_value = result
    monkeypatch.setattr(cli, "render_project", Mock(return_value=result))
    monkeypatch.setattr(cli, "format_compression_decision", lambda _: "Compression decision")
    monkeypatch.setattr(cli, "format_sample_estimate", lambda _: "Sample estimate")
    monkeypatch.setattr(cli, "format_compression_result", lambda *_: "Compression result")

    args = [command, "project-dir", "--compress", "smart"]
    if sample:
        args.extend(["--sample-duration", "15"])
    assert cli.main(args) == 0
    label = sample_label if sample else output_label
    summary = "Sample estimate" if sample else "Compression result"
    output = capsys.readouterr().out
    for text in ("Compression decision", f"{label}: {result.path}", summary):
        assert text in output
    other_summary = "Compression result" if sample else "Sample estimate"
    assert other_summary not in output


def test_trim_help_explains_vad_time_units() -> None:
    help_output = cli.help_text(["trim"])
    assert "--vad-merge-gap-seconds" in help_output
    assert "duration in seconds" in help_output
    assert "duration in milliseconds" in help_output
    assert "padding in milliseconds" in help_output


@pytest.mark.parametrize("command", ["trim", "render"])
@pytest.mark.parametrize("existing_output", [False, True])
def test_sample_output_requires_duration_before_work(
    basic_project, monkeypatch, capsys, command, existing_output
) -> None:
    project = basic_project.root
    if existing_output:
        basic_project.paths.trimmed.write_bytes(b"existing trim")
        basic_project.paths.output_dir.mkdir()
        (basic_project.paths.output_dir / "final.mp4").write_bytes(b"existing final")
    before = {p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file()}

    def unexpected_work(*args, **kwargs):
        pytest.fail("sample option validation must precede planning and media work")

    monkeypatch.setattr(cli, "plan_trim", unexpected_work)
    monkeypatch.setattr("vided.render.probe_media", unexpected_work)
    monkeypatch.setattr("vided.render.run_command", unexpected_work)

    assert (
        cli.main([command, str(project), "--sample-output", "output/probe.mp4", "--overwrite"]) == 1
    )
    assert "--sample-output requires --sample-duration" in capsys.readouterr().err
    after = {p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file()}
    assert after == before


def test_trim_passes_detector_and_vad_options(trim_cli_stubs) -> None:
    assert (
        cli.main(
            [
                "trim",
                "project-dir",
                "--detector",
                "vad",
                "--vad-threshold",
                "0.4",
                "--vad-min-speech-ms",
                "200",
                "--vad-min-silence-ms",
                "350",
                "--vad-speech-pad-ms",
                "125",
                "--vad-merge-gap-seconds",
                "0.3",
                "--speed-indicator",
                "--speed-indicator-corner",
                "bottom-right",
                "--speed-indicator-style",
                "light",
                "--speed-indicator-min-seconds",
                "1.25",
            ]
        )
        == 0
    )
    assert trim_cli_stubs.plan_trim.call_args.args[0] == Path("project-dir")
    options = trim_cli_stubs.plan_trim.call_args.kwargs["options"]
    assert options.detector == "vad"
    assert options.vad.threshold == 0.4
    assert options.vad.min_speech_duration_ms == 200
    assert options.vad.min_silence_duration_ms == 350
    assert options.vad.speech_pad_ms == 125
    assert options.vad.merge_speech_gap_seconds == 0.3
    assert options.speed_indicator is True
    assert options.speed_indicator_corner == "bottom-right"
    assert options.speed_indicator_style == "light"
    assert options.speed_indicator_min_display_seconds == 1.25
    assert trim_cli_stubs.plan_trim.call_args.kwargs["allow_vad_detection"] is True
    assert trim_cli_stubs.plan_trim.call_args.kwargs["compress"] == "off"
    assert trim_cli_stubs.plan_trim.call_args.kwargs["compression_priority"] == "compatibility"
    assert trim_cli_stubs.plan_trim.call_args.kwargs["max_fps"] is None
    assert trim_cli_stubs.run_trim_plan.call_args.args[0] is trim_cli_stubs.plan
    assert trim_cli_stubs.run_trim_plan.call_args.kwargs["overwrite"] is False
    assert trim_cli_stubs.run_trim_plan.call_args.kwargs["dry_run"] is False
    assert trim_cli_stubs.run_trim_plan.call_args.kwargs["allow_larger"] is False
    assert trim_cli_stubs.run_trim_plan.call_args.kwargs["sample_duration"] is None
    assert trim_cli_stubs.run_trim_plan.call_args.kwargs["sample_output"] is None


def test_trim_refreshes_transcript_after_full_render(basic_project, monkeypatch) -> None:
    project = basic_project.root
    paths = basic_project.paths
    segments = [
        transcribe.Segment("s0001", "c0001", 5.0, "Hello.", [transcribe.Word("Hello.", 5.0)])
    ]
    old_timeline = build_trim_timeline([trimmer.TrimSegment(source_start=0.0, source_end=10.0)])
    cfg = load_project(project)
    cfg["trim_timeline"] = old_timeline
    save_project(project, cfg)
    write_json(
        paths.transcript_json, {"source_duration": 10.0, "segments": [asdict(s) for s in segments]}
    )
    original_json = paths.transcript_json.read_bytes()
    old_markdown = transcribe.transcript_markdown(
        segments, source_duration=10.0, timeline=project_timeline({"trim_timeline": old_timeline})
    )
    paths.transcript_md.write_text(old_markdown, encoding="utf-8")

    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(source_start=2.0, source_end=10.0))
    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")

    def render(cmd, **kwargs):
        if not kwargs.get("dry_run"):
            Path(cmd[-1]).write_bytes(b"rendered")

    monkeypatch.setattr(trimmer, "run_command", render)
    monkeypatch.setattr(transcribe, "recognize_chunks", lambda *a, **k: pytest.fail("ASR ran"))
    assert cli.main(["trim", str(project)]) == 0

    markdown = paths.transcript_md.read_text(encoding="utf-8")
    assert paths.transcript_json.read_bytes() == original_json
    new_timeline = load_project(project)["trim_timeline"]
    assert f"Trim timeline: {timeline_fingerprint(new_timeline)}" in markdown
    assert timeline_fingerprint(new_timeline) != timeline_fingerprint(old_timeline)
    assert "[00:00:03.0] Hello." in markdown


def test_trim_can_publish_final_video(trim_cli_stubs, monkeypatch, capsys) -> None:
    copy_trimmed_to_final = Mock(return_value=Path("project-dir/output/auto-edited.mp4"))

    monkeypatch.setattr(cli, "copy_trimmed_to_final", copy_trimmed_to_final)

    assert (
        cli.main(
            [
                "trim",
                "project-dir",
                "--final-output",
                "output/auto-edited.mp4",
                "--overwrite",
                "--dry-run",
            ]
        )
        == 0
    )
    assert trim_cli_stubs.plan_trim.call_args.args[0] == Path("project-dir")
    assert trim_cli_stubs.plan_trim.call_args.kwargs["allow_vad_detection"] is False
    assert trim_cli_stubs.run_trim_plan.call_args.args[0] is trim_cli_stubs.plan
    assert trim_cli_stubs.run_trim_plan.call_args.kwargs == {
        "overwrite": True,
        "dry_run": True,
        "allow_larger": False,
        "sample_duration": None,
        "sample_output": None,
    }
    assert copy_trimmed_to_final.call_args.args[0] == Path("project-dir")
    assert copy_trimmed_to_final.call_args.kwargs == {
        "source": Path("project-dir/work/trimmed.mp4"),
        "output": Path("output/auto-edited.mp4"),
        "overwrite": True,
        "dry_run": True,
    }
    assert "Final video: project-dir/output/auto-edited.mp4" in capsys.readouterr().out


def test_trim_passes_sample_options(trim_cli_stubs, capsys) -> None:
    sample = SimpleNamespace(
        sample_size_bytes=1024,
        estimated_full_size_bytes=4096,
    )

    trim_cli_stubs.run_trim_plan.return_value = SimpleNamespace(
        path=Path("project-dir/output/trim-sample.mp4"), sample=sample, compression=None
    )

    assert (
        cli.main(
            [
                "trim",
                "project-dir",
                "--sample-duration",
                "20",
                "--sample-output",
                "output/trim-test.mp4",
                "--allow-larger",
                "--overwrite",
            ]
        )
        == 0
    )
    assert trim_cli_stubs.run_trim_plan.call_args.kwargs == {
        "overwrite": True,
        "dry_run": False,
        "allow_larger": True,
        "sample_duration": 20.0,
        "sample_output": Path("output/trim-test.mp4"),
    }
    assert "Trim sample: project-dir/output/trim-sample.mp4" in capsys.readouterr().out


def test_render_passes_audio_preset(monkeypatch) -> None:
    render_project = Mock(
        return_value=SimpleNamespace(
            path=Path("project-dir/output/final.mp4"), sample=None, compression=None
        )
    )

    monkeypatch.setattr(cli, "render_project", render_project)

    assert cli.main(["render", "project-dir", "--audio-preset", "voice-safe"]) == 0
    assert render_project.call_args.args[0] == Path("project-dir")
    assert render_project.call_args.kwargs == {
        "audio_preset": "voice-safe",
        "render_source": "trimmed",
        "chapters": False,
        "section_titles": False,
        "compress": "off",
        "compression_priority": "compatibility",
        "max_fps": None,
        "sample_duration": None,
        "sample_output": None,
        "allow_larger": False,
        "output": None,
        "overwrite": False,
        "dry_run": False,
    }


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_render_passes_render_source(monkeypatch, source) -> None:
    render_project = Mock(
        return_value=SimpleNamespace(
            path=Path("project-dir/output/final.mp4"), sample=None, compression=None
        )
    )

    monkeypatch.setattr(cli, "render_project", render_project)

    assert (
        cli.main(
            [
                "render",
                "project-dir",
                "--render-source",
                source,
            ]
        )
        == 0
    )
    assert render_project.call_args.kwargs["render_source"] == source
    assert render_project.call_args.kwargs["compress"] == "off"
    assert render_project.call_args.kwargs["allow_larger"] is False


def test_render_passes_smart_compression_options(monkeypatch) -> None:
    render_project = Mock(
        return_value=SimpleNamespace(
            path=Path("project-dir/output/final.mp4"), sample=None, compression=None
        )
    )

    monkeypatch.setattr(cli, "render_project", render_project)

    assert (
        cli.main(
            [
                "render",
                "project-dir",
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
    assert render_project.call_args.kwargs["compress"] == "smart"
    assert render_project.call_args.kwargs["compression_priority"] == "size"
    assert render_project.call_args.kwargs["max_fps"] == 24.0


def test_trim_passes_smart_compression_options(trim_cli_stubs) -> None:
    assert (
        cli.main(
            [
                "trim",
                "project-dir",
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
    assert trim_cli_stubs.plan_trim.call_args.kwargs["compress"] == "smart"
    assert trim_cli_stubs.plan_trim.call_args.kwargs["compression_priority"] == "size"
    assert trim_cli_stubs.plan_trim.call_args.kwargs["max_fps"] == 24.0


def test_render_sample_prints_sample_estimate(monkeypatch, capsys) -> None:
    sample = SimpleNamespace(
        sample_size_bytes=2048,
        estimated_full_size_bytes=8192,
    )

    def fake_render_project(project: Path, **kwargs):
        assert kwargs["sample_duration"] == 15.0
        assert kwargs["sample_output"] == Path("output/probe.mp4")
        return SimpleNamespace(
            path=project / "output" / "probe.mp4", sample=sample, compression=None
        )

    monkeypatch.setattr(cli, "render_project", fake_render_project)

    assert (
        cli.main(
            [
                "render",
                "project-dir",
                "--sample-duration",
                "15",
                "--sample-output",
                "output/probe.mp4",
            ]
        )
        == 0
    )

    output = capsys.readouterr().out
    assert "Render sample: project-dir/output/probe.mp4" in output
    assert "estimated full size" in output


def test_contact_sheet_defaults_to_preview_source(monkeypatch) -> None:
    render_contact_sheet = Mock(return_value=Path("project-dir/output/contact-sheet-preview.jpg"))

    monkeypatch.setattr(cli, "render_contact_sheet", render_contact_sheet)

    assert cli.main(["contact-sheet", "project-dir"]) == 0
    assert render_contact_sheet.call_args.args[0] == Path("project-dir")
    assert render_contact_sheet.call_args.kwargs == {
        "source": "preview",
        "final_video": None,
        "output": None,
        "overwrite": False,
        "dry_run": False,
    }


def test_contact_sheet_passes_final_source_options(monkeypatch) -> None:
    render_contact_sheet = Mock(return_value=Path("project-dir/output/sheet.png"))

    monkeypatch.setattr(cli, "render_contact_sheet", render_contact_sheet)

    assert (
        cli.main(
            [
                "contact-sheet",
                "project-dir",
                "--source",
                "final",
                "--final-video",
                "output/custom-final.mp4",
                "--output",
                "output/sheet.png",
                "--overwrite",
                "--dry-run",
            ]
        )
        == 0
    )
    assert render_contact_sheet.call_args.args[0] == Path("project-dir")
    assert render_contact_sheet.call_args.kwargs == {
        "source": "final",
        "final_video": Path("output/custom-final.mp4"),
        "output": Path("output/sheet.png"),
        "overwrite": True,
        "dry_run": True,
    }


def test_audio_presets_lists_available_presets(capsys) -> None:
    assert cli.main(["audio-presets"]) == 0
    output = capsys.readouterr().out
    assert "none\tLeave audio unchanged." in output
    assert "voice-safe\tApply conservative voice cleanup" in output


def test_audio_preview_passes_options(monkeypatch, capsys) -> None:
    calls = {}

    def fake_render_audio_preview(project: Path, **kwargs) -> SimpleNamespace:
        calls["project"] = project
        calls["kwargs"] = kwargs
        return SimpleNamespace(path=project / "output" / "preview.mp4")

    monkeypatch.setattr(cli, "render_audio_preview", fake_render_audio_preview)

    assert (
        cli.main(
            [
                "audio-preview",
                "project-dir",
                "--audio-preset",
                "level",
                "--start",
                "2.5",
                "--duration",
                "15",
                "--output",
                "output/level.mp4",
                "--overwrite",
                "--dry-run",
            ]
        )
        == 0
    )
    assert calls == {
        "project": Path("project-dir"),
        "kwargs": {
            "audio_preset": "level",
            "start": 2.5,
            "duration": 15.0,
            "output": Path("output/level.mp4"),
            "overwrite": True,
            "dry_run": True,
        },
    }
    assert "Audio preview: project-dir/output/preview.mp4" in capsys.readouterr().out


def test_install_skill_passes_options(monkeypatch, capsys) -> None:
    calls = {}

    def fake_install_skill(agent: str, **kwargs: object) -> SkillInstallResult:
        calls["agent"] = agent
        calls["kwargs"] = kwargs
        return SkillInstallResult(
            path=Path("/tmp/home/.codex/skills/vided/SKILL.md"),
            wrote=False,
            dry_run=True,
        )

    monkeypatch.setattr(cli, "install_skill", fake_install_skill)

    assert cli.main(["install-skill", "--agent", "codex", "--overwrite", "--dry-run"]) == 0
    assert calls == {"agent": "codex", "kwargs": {"overwrite": True, "dry_run": True}}
    assert "Would install codex skill:" in capsys.readouterr().out


def test_install_skill_rejects_invalid_agent() -> None:
    assert cli.main(["install-skill", "--agent", "other"]) == 2


def test_ui_reports_invalid_frame_settings_before_media_work(
    basic_project, monkeypatch, capsys
) -> None:
    from vided import frames

    cfg = load_project(basic_project.root)
    cfg["frames"] = {"interval_seconds": "invalid"}
    save_project(basic_project.root, cfg)
    basic_project.paths.trimmed.write_bytes(b"unchanged video")
    monkeypatch.setattr(frames, "ensure_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(frames, "probe_media", lambda *_: pytest.fail("media work ran"))

    assert cli.main(["ui", str(basic_project.root), "--no-open"]) == 1
    error = capsys.readouterr().err
    assert "invalid" in error
    assert "Traceback" not in error
    assert basic_project.paths.trimmed.read_bytes() == b"unchanged video"
