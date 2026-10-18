from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers import patch_probe_media, stub_trim_segments
from vided import cli, transcribe, trimmer
from vided.project import load_project, save_project, write_json
from vided.trim_timeline import timeline_fingerprint
from vided._version import get_version
from vided.skill_installer import SkillInstallResult


def test_default_project_dir_is_derived_from_source_filename() -> None:
    assert cli._default_project_dir(Path("Meeting Recording (Final)_v2.mov")) == Path(
        "meeting-recording-final-v2"
    )


def test_init_uses_derived_project_dir_when_only_source_is_given(monkeypatch) -> None:
    calls = {}

    def fake_create_project(source: Path, root: Path, **kwargs) -> dict[str, str]:
        calls["source"] = source
        calls["root"] = root
        calls["kwargs"] = kwargs
        return {"original_path": "input/original.mp4"}

    monkeypatch.setattr(cli, "create_project", fake_create_project)

    assert cli.main(["init", "Meeting Recording.mov"]) == 0
    assert calls["source"] == Path("Meeting Recording.mov")
    assert calls["root"] == Path("meeting-recording")
    assert calls["kwargs"]["copy_input"] is True


def test_init_accepts_explicit_output_dir_option(monkeypatch, capsys) -> None:
    calls = {}

    def fake_create_project(source: Path, root: Path, **kwargs) -> dict[str, str]:
        calls["source"] = source
        calls["root"] = root
        calls["kwargs"] = kwargs
        return {"original_path": "input/original.mp4"}

    monkeypatch.setattr(cli, "create_project", fake_create_project)

    assert cli.main(["init", "input.mp4", "--output-dir", "custom-project"]) == 0
    assert calls["source"] == Path("input.mp4")
    assert calls["root"] == Path("custom-project")
    output = capsys.readouterr().out
    assert "Next: uvx vided trim <project>" in output
    assert "uv run vided" not in output


def test_init_rejects_positional_project(monkeypatch, capsys) -> None:
    def fake_create_project(*args, **kwargs) -> dict[str, str]:
        raise AssertionError("create_project should not be called")

    monkeypatch.setattr(cli, "create_project", fake_create_project)

    assert cli.main(["init", "input.mp4", "project-dir"]) == 2
    assert "Unused Tokens" in capsys.readouterr().err


def test_doctor_checks_only_ffmpeg_and_ffprobe(monkeypatch, capsys) -> None:
    checked_tools: list[str] = []

    def fake_ensure_tool(tool: str) -> str:
        checked_tools.append(tool)
        return f"/usr/bin/{tool}"

    monkeypatch.setattr(cli, "ensure_tool", fake_ensure_tool)

    assert cli.doctor() == 0
    assert checked_tools == ["ffmpeg", "ffprobe"]
    assert "auto-editor" not in capsys.readouterr().out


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

    assert "Local CLI" in help_text
    assert "frames:" not in help_text
    assert "ui:" in help_text
    assert "contact-sheet:" in help_text
    assert "install-skill:" in help_text
    assert "validate:" not in help_text
    assert "--version" in help_text
    assert "-v" in help_text


def test_version_flags_print_current_version(capsys) -> None:
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == get_version()

    assert cli.main(["-v"]) == 0
    assert capsys.readouterr().out.strip() == get_version()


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


def test_trim_passes_detector_and_vad_options(monkeypatch) -> None:
    calls = {}
    plan = object()

    def fake_plan_trim(project: Path, **kwargs):
        calls["project"] = project
        calls["kwargs"] = kwargs
        return plan

    def fake_run_trim_plan(trim_plan, **kwargs):
        calls["plan"] = trim_plan
        calls["run_kwargs"] = kwargs
        return SimpleNamespace(path=Path("project-dir/work/trimmed.mp4"), sample=None)

    monkeypatch.setattr(cli, "plan_trim", fake_plan_trim)
    monkeypatch.setattr(cli, "run_trim_plan", fake_run_trim_plan)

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
    assert calls["project"] == Path("project-dir")
    options = calls["kwargs"]["options"]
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
    assert calls["kwargs"]["allow_vad_detection"] is True
    assert calls["kwargs"]["compress"] == "off"
    assert calls["kwargs"]["compression_priority"] == "compatibility"
    assert calls["kwargs"]["max_fps"] is None
    assert calls["plan"] is plan
    assert calls["run_kwargs"]["overwrite"] is False
    assert calls["run_kwargs"]["dry_run"] is False
    assert calls["run_kwargs"]["allow_larger"] is False
    assert calls["run_kwargs"]["sample_duration"] is None
    assert calls["run_kwargs"]["sample_output"] is None


def test_trim_refreshes_transcript_after_full_render(basic_project, monkeypatch) -> None:
    project = basic_project.root
    paths = basic_project.paths
    segments = [
        transcribe.Segment("s0001", "c0001", 5.0, "Hello.", [transcribe.Word("Hello.", 5.0)])
    ]
    old_timeline = trimmer.build_trim_timeline([trimmer.TrimSegment(start=0.0, end=10.0)])
    cfg = load_project(project)
    cfg["trim_timeline"] = old_timeline
    save_project(project, cfg)
    write_json(
        paths.transcript_json, {"source_duration": 10.0, "segments": [asdict(s) for s in segments]}
    )
    original_json = paths.transcript_json.read_bytes()
    old_markdown = transcribe.transcript_markdown(
        segments, source_duration=10.0, trim_timeline=old_timeline
    )
    paths.transcript_md.write_text(old_markdown, encoding="utf-8")

    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(start=2.0, end=10.0))
    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")

    def render(cmd, **kwargs):
        if not kwargs.get("dry_run"):
            Path(cmd[-1]).write_bytes(b"rendered")

    monkeypatch.setattr(trimmer, "run_command", render)
    monkeypatch.setattr(transcribe, "recognize_chunks", lambda *a, **k: pytest.fail("ASR ran"))
    writes = []
    write_text = Path.write_text

    def record_write(path, *args, **kwargs):
        if path == paths.transcript_md:
            writes.append(path)
        return write_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", record_write)
    assert cli.main(["trim", str(project)]) == 0

    markdown = paths.transcript_md.read_text(encoding="utf-8")
    assert writes == [paths.transcript_md]
    assert paths.transcript_json.read_bytes() == original_json
    new_timeline = load_project(project)["trim_timeline"]
    assert f"Trim timeline: {timeline_fingerprint(new_timeline)}" in markdown
    assert timeline_fingerprint(new_timeline) != timeline_fingerprint(old_timeline)
    assert "[00:00:03.0] Hello." in markdown


def test_trim_can_publish_final_video(monkeypatch, capsys) -> None:
    calls = {}
    plan = object()

    def fake_plan_trim(project: Path, **kwargs):
        calls["project"] = project
        calls["kwargs"] = kwargs
        return plan

    def fake_run_trim_plan(trim_plan, **kwargs):
        calls["plan"] = trim_plan
        calls["run_kwargs"] = kwargs
        return SimpleNamespace(path=Path("project-dir/work/trimmed.mp4"), sample=None)

    def fake_copy_trimmed_to_final(project: Path, **kwargs) -> Path:
        calls["final_project"] = project
        calls["final_kwargs"] = kwargs
        return Path("project-dir/output/auto-edited.mp4")

    monkeypatch.setattr(cli, "plan_trim", fake_plan_trim)
    monkeypatch.setattr(cli, "run_trim_plan", fake_run_trim_plan)
    monkeypatch.setattr(cli, "copy_trimmed_to_final", fake_copy_trimmed_to_final)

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
    assert calls["project"] == Path("project-dir")
    assert calls["kwargs"]["allow_vad_detection"] is False
    assert calls["plan"] is plan
    assert calls["run_kwargs"] == {
        "overwrite": True,
        "dry_run": True,
        "allow_larger": False,
        "sample_duration": None,
        "sample_output": None,
    }
    assert calls["final_project"] == Path("project-dir")
    assert calls["final_kwargs"] == {
        "source": Path("project-dir/work/trimmed.mp4"),
        "output": Path("output/auto-edited.mp4"),
        "overwrite": True,
        "dry_run": True,
    }
    assert "Final video: project-dir/output/auto-edited.mp4" in capsys.readouterr().out


def test_trim_passes_sample_options(monkeypatch, capsys) -> None:
    calls = {}
    plan = object()
    sample = SimpleNamespace(
        sample_size_bytes=1024,
        estimated_full_size_bytes=4096,
    )

    def fake_plan_trim(project: Path, **kwargs):
        calls["project"] = project
        calls["kwargs"] = kwargs
        return plan

    def fake_run_trim_plan(trim_plan, **kwargs):
        calls["plan"] = trim_plan
        calls["run_kwargs"] = kwargs
        return SimpleNamespace(path=Path("project-dir/output/trim-sample.mp4"), sample=sample)

    monkeypatch.setattr(cli, "plan_trim", fake_plan_trim)
    monkeypatch.setattr(cli, "run_trim_plan", fake_run_trim_plan)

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
    assert calls["run_kwargs"] == {
        "overwrite": True,
        "dry_run": False,
        "allow_larger": True,
        "sample_duration": 20.0,
        "sample_output": Path("output/trim-test.mp4"),
    }
    assert "Trim sample: project-dir/output/trim-sample.mp4" in capsys.readouterr().out


def test_render_passes_audio_preset(monkeypatch) -> None:
    calls = {}

    def fake_render_project(project: Path, **kwargs):
        calls["project"] = project
        calls["kwargs"] = kwargs
        return SimpleNamespace(path=project / "output" / "final.mp4", sample=None)

    monkeypatch.setattr(cli, "render_project", fake_render_project)

    assert cli.main(["render", "project-dir", "--audio-preset", "voice-safe"]) == 0
    assert calls["project"] == Path("project-dir")
    assert calls["kwargs"] == {
        "audio_preset": "voice-safe",
        "render_source": "auto",
        "chapters": False,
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


def test_render_passes_render_source(monkeypatch) -> None:
    calls = {}

    def fake_render_project(project: Path, **kwargs):
        calls["project"] = project
        calls["kwargs"] = kwargs
        return SimpleNamespace(path=project / "output" / "final.mp4", sample=None)

    monkeypatch.setattr(cli, "render_project", fake_render_project)

    assert (
        cli.main(
            [
                "render",
                "project-dir",
                "--render-source",
                "original",
            ]
        )
        == 0
    )
    assert calls["kwargs"]["render_source"] == "original"
    assert calls["kwargs"]["compress"] == "off"
    assert calls["kwargs"]["allow_larger"] is False


def test_render_passes_smart_compression_options(monkeypatch) -> None:
    calls = {}

    def fake_render_project(project: Path, **kwargs):
        calls["project"] = project
        calls["kwargs"] = kwargs
        return SimpleNamespace(path=project / "output" / "final.mp4", sample=None)

    monkeypatch.setattr(cli, "render_project", fake_render_project)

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
    assert calls["kwargs"]["compress"] == "smart"
    assert calls["kwargs"]["compression_priority"] == "size"
    assert calls["kwargs"]["max_fps"] == 24.0


def test_trim_passes_smart_compression_options(monkeypatch) -> None:
    calls = {}

    def fake_plan_trim(project: Path, **kwargs):
        calls["project"] = project
        calls["kwargs"] = kwargs
        return object()

    def fake_run_trim_plan(trim_plan, **kwargs):
        return SimpleNamespace(path=Path("project-dir/work/trimmed.mp4"), sample=None)

    monkeypatch.setattr(cli, "plan_trim", fake_plan_trim)
    monkeypatch.setattr(cli, "run_trim_plan", fake_run_trim_plan)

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
    assert calls["kwargs"]["compress"] == "smart"
    assert calls["kwargs"]["compression_priority"] == "size"
    assert calls["kwargs"]["max_fps"] == 24.0


def test_render_sample_prints_sample_estimate(monkeypatch, capsys) -> None:
    sample = SimpleNamespace(
        sample_size_bytes=2048,
        estimated_full_size_bytes=8192,
    )

    def fake_render_project(project: Path, **kwargs):
        assert kwargs["sample_duration"] == 15.0
        assert kwargs["sample_output"] == Path("output/probe.mp4")
        return SimpleNamespace(path=project / "output" / "probe.mp4", sample=sample)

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
    calls = {}

    def fake_render_contact_sheet(project: Path, **kwargs) -> Path:
        calls["project"] = project
        calls["kwargs"] = kwargs
        return project / "output" / "contact-sheet-preview.jpg"

    monkeypatch.setattr(cli, "render_contact_sheet", fake_render_contact_sheet)

    assert cli.main(["contact-sheet", "project-dir"]) == 0
    assert calls["project"] == Path("project-dir")
    assert calls["kwargs"] == {
        "source": "preview",
        "final_video": None,
        "output": None,
        "overwrite": False,
        "dry_run": False,
    }


def test_contact_sheet_passes_final_source_options(monkeypatch) -> None:
    calls = {}

    def fake_render_contact_sheet(project: Path, **kwargs) -> Path:
        calls["project"] = project
        calls["kwargs"] = kwargs
        return project / "output" / "sheet.png"

    monkeypatch.setattr(cli, "render_contact_sheet", fake_render_contact_sheet)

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
    assert calls["project"] == Path("project-dir")
    assert calls["kwargs"] == {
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
