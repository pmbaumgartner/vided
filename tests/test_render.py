from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import vided.encoding as encoding
import vided.compression as compression

import vided.render as render
from helpers import (
    CommandCall,
    basic_project_at,
    capture_media_commands,
    filtergraph_from,
    patch_probe_media,
    video_info,
    write_trim_timeline,
)
from vided.compression import CompressionCandidate, CompressionDecision
from vided.errors import ValidationError
from vided.project import read_json, write_json
from vided.render import copy_trimmed_to_final, render_project
from vided.trim_timeline import TrimSegment, timeline_fingerprint


def test_copy_trimmed_to_final_writes_default_final_output(trimmed_project, monkeypatch) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, render)

    output = copy_trimmed_to_final(project)

    assert output == project / "output" / "final.mp4"
    assert output.read_bytes() == b"trimmed video"


def test_copy_trimmed_to_final_respects_custom_output(trimmed_project, monkeypatch) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, render)

    output = copy_trimmed_to_final(project, output=Path("output/auto-edited.mp4"))

    assert output == project / "output" / "auto-edited.mp4"
    assert output.read_bytes() == b"trimmed video"


def test_copy_trimmed_to_final_refuses_existing_output_without_overwrite(trimmed_project) -> None:
    project = trimmed_project.root
    output = project / "output" / "final.mp4"
    output.parent.mkdir()
    output.write_bytes(b"existing")

    try:
        copy_trimmed_to_final(project)
    except FileExistsError as exc:
        assert "Use --overwrite" in str(exc)
    else:
        raise AssertionError("existing final output should fail without overwrite")


@pytest.mark.parametrize("failure", ["copy", "probe"])
def test_copy_final_failure_preserves_accepted_output(trimmed_project, monkeypatch, failure):
    project = trimmed_project.root
    output = project / "output" / "final.mp4"
    output.parent.mkdir()
    output.write_bytes(b"accepted")
    metadata = trimmed_project.paths.project_json.read_bytes()
    candidates = []

    def copy(source, destination):
        candidates.append(destination)
        destination.write_bytes(b"partial")
        if failure == "copy":
            raise OSError("copy failed")

    monkeypatch.setattr(render.shutil, "copy2", copy)
    monkeypatch.setattr(encoding, "probe_media", lambda path: video_info(path, duration=0))
    with pytest.raises((OSError, ValidationError)):
        copy_trimmed_to_final(project, overwrite=True)
    assert output.read_bytes() == b"accepted"
    assert trimmed_project.paths.project_json.read_bytes() == metadata
    assert candidates and all(not path.exists() for path in candidates)


def test_copy_trimmed_to_final_dry_run_does_not_require_trimmed_video(tmp_path) -> None:
    project = basic_project_at(tmp_path / "project").root

    output = copy_trimmed_to_final(project, dry_run=True)

    assert output == project / "output" / "final.mp4"
    assert not output.exists()


@pytest.mark.parametrize("options", [{}, {"render_source": "trimmed"}])
def test_render_without_redactions_copies_trimmed_without_ffmpeg(
    trimmed_project, monkeypatch, options
) -> None:
    project = trimmed_project.root
    patch_probe_media(monkeypatch, render)

    monkeypatch.setattr(render, "ensure_tool", lambda _: (_ for _ in ()).throw(AssertionError))
    monkeypatch.setattr(
        render, "run_command", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError)
    )

    result = render_project(project, **options)

    assert result.path == project / "output" / "final.mp4"
    assert result.command is None
    assert result.wrote_files is True
    assert result.path.read_bytes() == b"trimmed video"


@pytest.mark.parametrize("failure", ["copy", "chapters", "validation", None])
def test_no_effects_render_accepts_chapters_before_publication(
    trimmed_project, monkeypatch, failure
):
    from vided.sections import Section

    project = trimmed_project.root
    output = trimmed_project.paths.output_dir / "final.mp4"
    output.parent.mkdir()
    output.write_bytes(b"accepted")
    metadata = trimmed_project.paths.project_json.read_bytes()
    copy2 = render.shutil.copy2
    monkeypatch.setattr(render, "_load_sections", lambda *args: [Section("Intro", 0, 1)])

    def copy(source, destination):
        copy2(source, destination)
        if source == trimmed_project.paths.trimmed and failure == "copy":
            destination.write_bytes(b"partial copy")
            raise OSError("copy failed")

    def chapters(source, destination, chapter_metadata, **kwargs):
        assert output.read_bytes() == b"accepted"
        assert source.read_bytes() == b"trimmed video"
        assert "title=Intro" in chapter_metadata.read_text()
        destination.write_bytes(b"chapter media")
        if failure == "chapters":
            raise OSError("chapters failed")
        return []

    def probe(path):
        assert output.read_bytes() == b"accepted"
        assert path.read_bytes() == b"chapter media"
        return video_info(path, duration=0 if failure == "validation" else 1)

    monkeypatch.setattr(render.shutil, "copy2", copy)
    monkeypatch.setattr(render, "remux_chapters", chapters)
    monkeypatch.setattr(render, "probe_media", probe)
    monkeypatch.setattr(encoding, "probe_media", probe)
    if failure:
        with pytest.raises((OSError, ValidationError)):
            render_project(project, chapters=True, overwrite=True)
        assert output.read_bytes() == b"accepted"
    else:
        result = render_project(project, chapters=True, overwrite=True)
        assert result.path == output
        assert result.wrote_files
        assert output.read_bytes() == b"chapter media"
    assert trimmed_project.paths.project_json.read_bytes() == metadata
    assert trimmed_project.paths.trimmed.read_bytes() == b"trimmed video"
    assert list(output.parent.iterdir()) == [output]


def test_render_default_uses_trimmed_path_when_redactions_exist(tmp_path, monkeypatch) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")
    calls = _capture_command(monkeypatch)

    result = render_project(project, dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert cmd is not None
    graph = filtergraph_from(cmd)
    assert str(project / "work" / "trimmed.mp4") in cmd
    assert str(project / "input" / "original.mp4") not in cmd
    assert "concat=n=2" not in graph


def test_render_original_source_uses_original_when_trim_timeline_is_available(
    tmp_path, monkeypatch
) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    calls = _capture_command(monkeypatch)

    result = render_project(project, render_source="original", dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert cmd is not None
    graph = filtergraph_from(cmd)
    assert str(project / "input" / "original.mp4") in cmd
    assert str(project / "work" / "trimmed.mp4") not in cmd
    assert "trim=start=0:end=4" in graph
    assert "trim=start=5:end=13" in graph
    assert "setpts=(PTS-STARTPTS)/8" in graph
    assert "volume=0" in graph
    assert "atempo=" in graph
    maps = [cmd[i + 1] for i, arg in enumerate(cmd[:-1]) if arg == "-map"]
    assert len(maps) == 2
    assert all(label in graph for label in maps)
    assert cmd[cmd.index("-c:a") + 1] == "aac"


def test_render_original_source_works_without_redactions(tmp_path, monkeypatch) -> None:
    project = basic_project_at(tmp_path / "project").root
    write_trim_timeline(project, [TrimSegment(0.0, 10.0)])
    calls = _capture_command(monkeypatch)

    result = render_project(project, render_source="original", dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert cmd is not None
    graph = filtergraph_from(cmd)
    assert str(project / "input" / "original.mp4") in cmd
    assert str(project / "work" / "trimmed.mp4") not in cmd
    assert "trim=start=0:end=10" in graph
    assert "atrim=start=0:end=10" in graph


def test_render_trimmed_source_bypasses_original_source(tmp_path, monkeypatch) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")
    calls = _capture_command(monkeypatch)

    result = render_project(project, render_source="trimmed", dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert cmd is not None
    graph = filtergraph_from(cmd)
    assert str(project / "work" / "trimmed.mp4") in cmd
    assert str(project / "input" / "original.mp4") not in cmd
    assert "concat=n=2" not in graph


def test_render_original_source_fails_without_trim_timeline(tmp_path) -> None:
    project = basic_project_at(tmp_path / "project").root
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
                }
            ],
        },
    )

    try:
        render_project(project, render_source="original", dry_run=True)
    except ValidationError as exc:
        assert "trim_timeline" in str(exc)
    else:
        raise AssertionError("original-source render should require trim_timeline")


def test_render_original_source_rejects_invalid_trim_timeline(tmp_path) -> None:
    project = basic_project_at(tmp_path / "project").root
    cfg = read_json(project / "project.json")
    cfg["trim_timeline"] = {
        "schema_version": 1,
        "segments": [
            {
                "source_start": 0.0,
                "source_end": 10.0,
                "output_start": 0.0,
                "output_end": 99.0,
                "speed": 1.0,
                "mute_audio": False,
            }
        ],
    }
    write_json(project / "project.json", cfg)

    try:
        render_project(project, render_source="original", dry_run=True)
    except ValidationError as exc:
        assert "trim_timeline" in str(exc)
    else:
        raise AssertionError("original-source render should reject invalid trim_timeline")


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_render_smart_compression_caps_high_fps(tmp_path, monkeypatch, source) -> None:
    project = (
        _project_with_redaction_and_timeline(tmp_path)
        if source == "original"
        else basic_project_at(tmp_path / "project").root
    )
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")
    calls = _capture_command(monkeypatch, fps=60.0, audio_bit_rate=128_000)

    result = render_project(project, render_source=source, compress="smart", dry_run=True)

    cmd = result.command
    assert cmd == calls[0].command
    assert cmd is not None
    graph = filtergraph_from(cmd)
    assert result.compression is not None
    assert result.compression.candidate.max_fps == 30
    assert "fps=fps=30" in graph
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert 0 < int(cmd[cmd.index("-b:a") + 1].removesuffix("k")) <= 128


def test_render_smart_compression_leaves_30fps_source_alone(tmp_path, monkeypatch) -> None:
    project = basic_project_at(tmp_path / "project").root
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")
    calls = _capture_command(monkeypatch, fps=30.0)

    result = render_project(project, compress="smart", dry_run=True)

    assert result.command == calls[0].command
    assert result.command is not None
    graph = filtergraph_from(result.command)
    assert "fps=fps" not in graph


@pytest.mark.parametrize("source, full_duration", [("trimmed", 10.0), ("original", 5.0)])
@pytest.mark.parametrize("compress", ["off", "smart"])
def test_render_sample_writes_sample_path_and_estimate(
    tmp_path, monkeypatch, source, full_duration, compress
) -> None:
    project = (
        _project_with_redaction_and_timeline(tmp_path)
        if source == "original"
        else basic_project_at(tmp_path / "project").root
    )
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")
    calls = _capture_command(monkeypatch)

    result = render_project(
        project,
        render_source=source,
        compress=compress,
        sample_duration=12.5,
        dry_run=True,
    )

    cmd = result.command
    assert cmd == calls[0].command
    assert cmd is not None
    suffix = "smart" if compress == "smart" else "current"
    assert result.path == project / "output" / f"final-sample-{suffix}.mp4"
    input_path = project / ("input/original.mp4" if source == "original" else "work/trimmed.mp4")
    assert str(input_path) in cmd
    assert result.sample is not None
    assert result.sample.sample_duration == 12.5
    assert result.sample.full_duration == full_duration
    if result.compression is not None:
        assert result.compression.reference_size_bytes == input_path.stat().st_size
    assert not result.path.exists()
    assert not (project / "work" / "filtergraph.txt").exists()
    assert not (project / "work" / "compression-samples").exists()
    assert result.sample.sample_size_bytes is None
    assert cmd[cmd.index("-t") + 1] == "12.5"
    assert str(result.path) in cmd


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_render_smart_compression_refuses_larger_output(tmp_path, monkeypatch, source) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    reference = project / ("input/original.mp4" if source == "original" else "work/trimmed.mp4")
    reference.write_bytes(b"x" * 10)
    output = project / "output" / "final.mp4"
    monkeypatch.setattr(render, "ensure_tool", lambda _: "ffmpeg")
    patch_probe_media(monkeypatch, render, duration=13)
    monkeypatch.setattr(
        compression,
        "choose_smart_compression",
        lambda *args, **kwargs: CompressionDecision(
            mode="smart",
            priority="compatibility",
            candidate=CompressionCandidate(
                name="smart-h264-balanced",
                description="H.264 screen recording compression.",
                video_codec="libx264",
                crf=23,
                preset="slow",
                audio_bitrate="96k",
            ),
            reference_size_bytes=10,
            source_fps=60.0,
            output_fps=30.0,
            source_audio_bit_rate=128_000,
        ),
    )

    def fake_run_command(cmd, dry_run=False):
        Path(cmd[-1]).write_bytes(b"x" * 20)

    monkeypatch.setattr(render, "run_command", fake_run_command)

    try:
        render_project(project, render_source=source, compress="smart")
    except ValidationError as exc:
        assert "would be larger" in str(exc)
    else:
        raise AssertionError("larger compressed render should fail by default")

    assert not output.exists()


def test_render_sample_output_requires_duration_before_loading_project(
    tmp_path, monkeypatch
) -> None:
    def unexpected_load(*args, **kwargs):
        pytest.fail("invalid sample options must fail before loading or rendering")

    monkeypatch.setattr(render, "load_project", unexpected_load)
    with pytest.raises(ValidationError, match="--sample-output requires --sample-duration"):
        render_project(tmp_path, sample_output=Path("output/probe.mp4"), overwrite=True)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_render_custom_sample_preserves_full_artifacts(tmp_path, monkeypatch, source) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    trimmed = project / "work" / "trimmed.mp4"
    trimmed.write_bytes(b"existing trim")
    final = project / "output" / "final.mp4"
    final.parent.mkdir()
    final.write_bytes(b"existing final")
    preserved = [
        project / "input" / "original.mp4",
        trimmed,
        final,
        project / "project.json",
        project / "redactions.json",
    ]
    before = {p: p.read_bytes() for p in preserved}
    _capture_command(monkeypatch)

    def write_output(cmd, *, dry_run=False):
        assert not dry_run
        Path(cmd[-1]).write_bytes(b"sample")

    monkeypatch.setattr(render, "run_command", write_output)
    result = render_project(
        project,
        render_source=source,
        sample_duration=2.0,
        sample_output=Path("output/probe.mp4"),
        overwrite=True,
    )

    assert result.path == project / "output" / "probe.mp4"
    assert result.path.read_bytes() == b"sample"
    assert result.sample is not None
    assert result.sample.sample_size_bytes == len(b"sample")
    assert {p: p.read_bytes() for p in preserved} == before


def _capture_command(monkeypatch, **video_info_kwargs: Any) -> list[CommandCall]:
    calls = capture_media_commands(monkeypatch, render)

    def probe(path: Path):
        settings: dict[str, Any] = dict(video_info_kwargs)
        settings.setdefault("duration", 13.0 if path.name == "original.mp4" else 10.0)
        return video_info(path, **settings)

    monkeypatch.setattr(render, "probe_media", probe)
    monkeypatch.setattr(encoding, "probe_media", probe)
    return calls


def _project_with_redaction_and_timeline(tmp_path: Path) -> Path:
    project = basic_project_at(tmp_path / "project").root
    write_trim_timeline(
        project,
        [TrimSegment(0.0, 4.0), TrimSegment(5.0, 13.0, speed=8.0, mute_audio=True)],
    )
    write_json(
        project / "redactions.json",
        {
            "timeline": "source",
            "video": {"duration": 5.0, "width": 1920, "height": 1080},
            "redactions": [
                {
                    "source_start": 1.0,
                    "source_end": 2.0,
                    "rect": {"x": 10, "y": 20, "w": 100, "h": 80},
                }
            ],
        },
    )
    return project


def test_render_rejects_invalid_source_before_loading_project(tmp_path) -> None:
    with pytest.raises(ValidationError, match="render source"):
        render_project(tmp_path, render_source="invalid")  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("source", ["trimmed", "original"])
@pytest.mark.parametrize("audio_preset", [None, "voice-safe"])
@pytest.mark.parametrize("has_audio", [True, False])
@pytest.mark.parametrize("with_redaction", [True, False])
def test_render_overlays_map_video_and_audio(
    tmp_path, monkeypatch, source, audio_preset, has_audio, with_redaction
) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    if not with_redaction:
        (project / "redactions.json").unlink()
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")
    _write_render_overlays(project)
    _capture_command(monkeypatch, has_audio=has_audio)

    result = render_project(project, render_source=source, audio_preset=audio_preset, dry_run=True)

    cmd = result.command
    assert cmd is not None
    assert str(project / "work/overlays/01.png") in cmd
    assert str(project / "work/overlays/02.png") in cmd
    selected = "input/original.mp4" if source == "original" else "work/trimmed.mp4"
    assert str(project / selected) in cmd
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    graph = filtergraph_from(cmd)
    assert "overlay=" in graph
    maps = [cmd[i + 1] for i, arg in enumerate(cmd[:-1]) if arg == "-map"]
    assert maps[0] in graph
    if has_audio:
        assert len(maps) == 2
        assert maps[1] in graph or maps[1].startswith("0:a")
        if audio_preset:
            assert "loudnorm=I=-18" in graph
            assert cmd[cmd.index("-c:a") + 1] == "aac"
    elif audio_preset or source == "original":
        assert len(maps) == 1
    assert not (project / "work/overlays").exists()
    assert not (project / "work/filtergraph.txt").exists()


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_render_overlay_samples_keep_compositing_before_compression(
    tmp_path, monkeypatch, source
) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    (project / "work/trimmed.mp4").write_bytes(b"trimmed")
    _write_render_overlays(project)
    _capture_command(monkeypatch)

    result = render_project(
        project, render_source=source, sample_duration=2, compress="smart", dry_run=True
    )
    assert result.command is not None
    graph = filtergraph_from(result.command)
    assert graph.index("[2:v]format=rgba") < graph.index("fps=fps=30")
    assert "[voutfps]" in result.command
    assert result.command[result.command.index("-t") + 1] == "2"


def _write_render_overlays(project: Path) -> None:
    cfg = read_json(project / "project.json")
    cfg["video"] = {"width": 1920, "height": 1080}
    write_json(project / "project.json", cfg)
    write_json(
        project / "overlays.json",
        {
            "schema_version": 1,
            "timeline": "output",
            "trim_timeline": timeline_fingerprint(cfg["trim_timeline"]),
            "overlays": [
                {"type": "title", "text": "Title", "start": 0, "duration": 2},
                {"type": "lower-third", "text": "Name", "start": 2, "duration": 2},
            ],
        },
    )


def test_render_original_rejects_timeline_beyond_source(tmp_path, monkeypatch):
    project = _project_with_redaction_and_timeline(tmp_path)
    _capture_command(monkeypatch, duration=12)
    with pytest.raises(ValidationError, match="exceeds source duration"):
        render_project(project, render_source="original", dry_run=True)


@pytest.mark.parametrize("failure", ["encode", "chapters", "size", "probe", None])
def test_completed_render_publishes_only_after_chapters_and_validation(
    trimmed_project, monkeypatch, failure
):
    from vided.sections import Section

    project = trimmed_project.root
    output = project / "output" / "final.mp4"
    output.parent.mkdir(exist_ok=True)
    output.write_bytes(b"accepted")
    before = trimmed_project.paths.project_json.read_bytes()
    events = []
    monkeypatch.setattr(render, "load_redactions", lambda _: {})
    monkeypatch.setattr(render, "resolve_redactions", lambda *a, **k: [])
    monkeypatch.setattr(render, "_load_sections", lambda *args: [Section("One", 0, 1)])
    monkeypatch.setattr(render, "ensure_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(compression, "choose_smart_compression", lambda *a, **k: object())
    monkeypatch.setattr(compression, "render_config_with_compression", lambda cfg, _: cfg)

    def encode(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"encoded")
        if failure == "encode":
            raise OSError("encoder failed")

    monkeypatch.setattr(render, "run_command", encode)

    def chapters(source, destination, *a, **k):
        events.append("chapters")
        destination.write_bytes(b"chapter media")
        if failure == "chapters":
            raise OSError("chapters failed")
        return []

    monkeypatch.setattr(render, "remux_chapters", chapters)

    def probe(path):
        if "candidate" in str(path):
            events.append("probe")
            if "chapters" in events:
                assert path.read_bytes() == b"chapter media"
            if failure == "probe":
                return video_info(path, duration=0)
        return video_info(path)

    monkeypatch.setattr(render, "probe_media", probe)
    monkeypatch.setattr(encoding, "probe_media", probe)

    def size(path, *a, **k):
        events.append("size")
        assert path.read_bytes() == b"chapter media"
        if failure == "size":
            raise ValidationError("size failed")

    monkeypatch.setattr(encoding, "ensure_output_not_larger", size)
    if failure:
        with pytest.raises((OSError, ValidationError)):
            render_project(project, chapters=True, compress="smart", overwrite=True)
        assert output.read_bytes() == b"accepted"
    else:
        render_project(project, chapters=True, compress="smart", overwrite=True)
        assert output.read_bytes() == b"chapter media"
        assert "probe" in events and "size" in events
        assert "probe" in events[events.index("chapters") + 1 :]
        assert events.index("chapters") < events.index("size")
    assert trimmed_project.paths.project_json.read_bytes() == before


@pytest.mark.parametrize("source", ["original", "trimmed"])
def test_smart_samples_share_resolved_effects_and_candidate_config(tmp_path, monkeypatch, source):
    from vided.compression import SampleWindow

    project = _project_with_redaction_and_timeline(tmp_path)
    (project / "work/trimmed.mp4").write_bytes(b"trimmed")
    _write_render_overlays(project)
    cfg = read_json(project / "project.json")
    cfg["render"].update(video_tag="hvc1", max_fps=12)
    write_json(project / "project.json", cfg)
    _capture_command(monkeypatch)
    assets = [project / "work/overlays/01.png", project / "work/overlays/02.png"]

    def prepare(*args, **kwargs):
        for path in assets:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"image")
        return assets

    monkeypatch.setattr(render, "_render_overlays", prepare)
    samples = []

    def choose(reference, info, config, *, sample_command, **kwargs):
        assert all(path.exists() for path in assets)
        candidate = CompressionCandidate("test", "test", "libx264", 26, "fast", "64k")
        samples.append(
            sample_command(
                candidate.as_render_config(), project / "sample.mp4", SampleWindow(2, 0.5)
            )
        )
        assert kwargs["full_duration"] == (5 if source == "original" else 10)
        return CompressionDecision("smart", "compatibility", candidate, 1000, 30, None, None)

    monkeypatch.setattr(compression, "choose_smart_compression", choose)
    result = render_project(
        project,
        render_source=source,
        compress="smart",
        audio_preset="voice-safe",
        allow_larger=True,
    )
    assert result.command is not None
    for command in (samples[0], result.command):
        graph = filtergraph_from(command)
        assert "overlay=" in graph and "boxblur=" in graph
        assert "loudnorm=I=-18" in graph and "acompressor=" in graph
        maps = [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == "-map"]
        assert len(maps) == 2 and all(label in graph for label in maps)
        for option, value in {
            "-c:v": "libx264",
            "-crf": "26",
            "-preset": "fast",
            "-b:a": "64k",
        }.items():
            assert command[command.index(option) + 1] == value
    assert samples[0][samples[0].index("-ss") + 1] == "2"
    assert samples[0][samples[0].index("-t") + 1] == "0.5"
    graph = filtergraph_from(samples[0])
    assert "-tag:v" not in samples[0]
    assert "fps=fps=12" not in graph
    assert samples[0].index("-ss") > samples[0].index("-filter_complex")
    if source == "original":
        assert "trim=start=5:end=13" in graph
        assert "volume=0" in graph


@pytest.mark.parametrize(
    "target,alias",
    [
        ("input/original.mp4", False),
        ("work/trimmed.mp4", True),
        ("output/final.mp4", False),
        ("project.json", False),
        ("work/transcript.md", False),
        ("overlays.json", False),
        ("selected.mp4", False),
    ],
)
def test_render_rejects_reserved_sample_before_preparation(tmp_path, monkeypatch, target, alias):
    project = _project_with_redaction_and_timeline(tmp_path)
    reserved = project / target
    reserved.parent.mkdir(parents=True, exist_ok=True)
    if target != "project.json":
        reserved.write_bytes(b"protected")
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    destination = project / "alias.mp4" if alias else reserved
    if alias:
        destination.symlink_to(reserved)

    def unexpected(*args, **kwargs):
        pytest.fail("reserved sample must fail before preparation")

    monkeypatch.setattr(render, "_prepare_render", unexpected)
    with pytest.raises(ValidationError):
        render_project(
            project,
            output=Path("selected.mp4"),
            sample_duration=1,
            sample_output=destination,
            overwrite=True,
        )
    assert {p: p.read_bytes() for p in before} == before


def test_original_render_retains_colored_intervals_and_mutes_acceleration(tmp_path):
    import array
    import shutil
    import subprocess

    from vided.compression import SampleWindow, output_sample_command
    from vided.ffmpeg import probe_media
    from vided.project import create_project

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe required")
    source = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=32x32:r=20:d=1",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=32x32:r=20:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    project = tmp_path / "project"
    create_project(source, project, copy_input=False)
    # The saved trimmed file is deliberately unusable: original-source rendering
    # must derive retained media from the original, not silently consume this.
    (project / "work").mkdir(exist_ok=True)
    (project / "work/trimmed.mp4").write_bytes(b"not original media")
    write_trim_timeline(project, [TrimSegment(0, 0.5), TrimSegment(1, 3, speed=2, mute_audio=True)])
    write_json(
        project / "redactions.json",
        {
            "timeline": "source",
            "redactions": [
                {
                    "source_start": 1.6,
                    "source_end": 2.2,
                    "rect": {"x": 0, "y": 0, "w": 16, "h": 32},
                    "style": {"type": "solid", "color": "black"},
                }
            ],
        },
    )
    result = render_project(project, render_source="original", audio_preset="level")
    output = result.path
    assert probe_media(output).duration == pytest.approx(1.5, abs=0.12)
    for seconds, channel in [(0.2, 0), (0.9, 2)]:
        pixels = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                str(seconds),
                "-i",
                str(output),
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ],
            check=True,
            capture_output=True,
        ).stdout
        assert pixels[24 * 3 + channel] > 200
        assert pixels[24 * 3 + 2 - channel] < 20
        if seconds == 0.2:
            assert pixels[0] > 200  # no redaction outside its retained interval
    for start, audible in [(0.1, True), (0.8, False)]:
        raw = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(output),
                "-ss",
                str(start),
                "-t",
                "0.2",
                "-vn",
                "-f",
                "f32le",
                "-ac",
                "1",
                "-",
            ],
            check=True,
            capture_output=True,
        ).stdout
        samples = array.array("f", raw)
        assert samples
        rms = (sum(value * value for value in samples) / len(samples)) ** 0.5
        assert rms > 0.02 if audible else rms < 0.001

    # Sampling the fully processed timeline must retain accelerated/muted blue,
    # not seek into the discarded red part of the input before filtering.
    assert result.command is not None
    sample = tmp_path / "sample.mp4"
    # Stay away from the 0.8s enable boundary and frame rounding.
    command = output_sample_command([*result.command[:-1], str(sample)], SampleWindow(0.9, 0.2))
    subprocess.run(command, check=True, capture_output=True)
    assert probe_media(sample).duration == pytest.approx(0.2, abs=0.06)
    pixels = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(sample),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        check=True,
        capture_output=True,
    ).stdout
    assert max(pixels[:3]) < 20  # redaction uses global retained-output time
    assert pixels[24 * 3 + 2] > 200 and pixels[24 * 3] < 20
