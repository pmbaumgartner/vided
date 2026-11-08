from __future__ import annotations

import re
from pathlib import Path

import pytest

import vided.encoding as encoding
import vided.render as render
from helpers import basic_project_at, filtergraph_from, write_sections, write_trim_timeline
from vided.compression import CompressionCandidate, CompressionDecision
from vided.config import EncodeSettings
from vided.documents import read_document, write_json
from vided.encoding import OutputOptions
from vided.errors import AlreadyExistsError, ExternalToolError, ValidationError
from vided.project import Project
from vided.render import render_project
from vided.trim_timeline import TrimSegment


@pytest.fixture
def media(media_commands):
    """Probe the trimmed video as 10 s and the original as 13 s, where its timeline ends."""
    media_commands.probe(duration=10)
    media_commands.probe("original.mp4", duration=13)
    return media_commands


def test_render_refuses_existing_output_without_overwrite(trimmed_project) -> None:
    project = trimmed_project.root
    output = project / "output" / "final.mp4"
    output.parent.mkdir()
    output.write_bytes(b"existing")

    with pytest.raises(AlreadyExistsError, match="Use --overwrite"):
        render_project(Project.load(project))
    assert output.read_bytes() == b"existing"


@pytest.mark.parametrize("failure", ["copy", "probe"])
def test_copy_final_failure_preserves_accepted_output(
    trimmed_project, media_commands, monkeypatch, failure
):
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
    # The copied candidate shares the final's name and probes as empty media.
    media_commands.probe("final.mp4", duration=0)
    with pytest.raises((OSError, ValidationError)):
        render_project(Project.load(project), overwrite=True)
    assert output.read_bytes() == b"accepted"
    assert trimmed_project.paths.project_json.read_bytes() == metadata
    assert candidates and all(not path.exists() for path in candidates)


def test_unprocessed_render_dry_run_does_not_require_trimmed_video(tmp_path) -> None:
    project = basic_project_at(tmp_path / "project").root

    output = render_project(Project.load(project), dry_run=True).path

    assert output == project / "output" / "final.mp4"
    assert not output.exists()


def test_render_without_redactions_copies_trimmed_without_ffmpeg(
    trimmed_project, media_commands
) -> None:
    project = trimmed_project.root

    result = render_project(Project.load(project))

    assert result.path == project / "output" / "final.mp4"
    assert result.command is None
    assert result.path.read_bytes() == b"trimmed video"
    assert media_commands == []


@pytest.mark.parametrize(
    "failure, error",
    [("chapters", "chapters failed"), ("validation", "completed media"), (None, None)],
)
def test_no_effects_render_accepts_chapters_before_publication(
    trimmed_project, media_commands, monkeypatch, failure, error
):
    project = trimmed_project.root
    write_trim_timeline(project, [TrimSegment(0, 10)])
    write_sections(project, [{"title": "Intro", "start": 0}])
    output = trimmed_project.paths.output_dir / "final.mp4"
    output.parent.mkdir()
    output.write_bytes(b"accepted")
    metadata = trimmed_project.paths.project_json.read_bytes()
    if failure == "chapters":

        def fail_remux(command, **kwargs):
            media_commands.run(command, **kwargs)
            raise ExternalToolError("chapters failed")

        monkeypatch.setattr(render, "run_command", fail_remux)
    if failure == "validation":
        # The remuxed candidate shares the final's name and probes as empty media.
        media_commands.probe("final.mp4", duration=0)
    if failure:
        with pytest.raises((ExternalToolError, ValidationError), match=error):
            render_project(Project.load(project), chapters=True, overwrite=True)
        assert output.read_bytes() == b"accepted"
    else:
        result = render_project(Project.load(project), chapters=True, overwrite=True)
        assert result.path == output
        assert result.command == media_commands[0]
        assert output.read_bytes() == b"e" * 128
    (command,) = media_commands
    assert str(trimmed_project.paths.trimmed) in command
    assert "title=Intro" in Path(command[command.index("ffmetadata") + 2]).read_text()
    assert trimmed_project.paths.project_json.read_bytes() == metadata
    assert trimmed_project.paths.trimmed.read_bytes() == b"trimmed video"
    assert list(output.parent.iterdir()) == [output]


def test_render_default_uses_trimmed_path_when_redactions_exist(tmp_path, media) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")

    result = render_project(Project.load(project), dry_run=True)

    cmd = result.command
    assert cmd == media[0]
    assert cmd is not None
    graph = filtergraph_from(cmd)
    assert str(project / "work" / "trimmed.mp4") in cmd
    assert str(project / "input" / "original.mp4") not in cmd
    assert "concat=n=2" not in graph


def test_render_original_source_uses_original_when_trim_timeline_is_available(
    tmp_path, media
) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)

    result = render_project(Project.load(project), source="original", dry_run=True)

    cmd = result.command
    assert cmd == media[0]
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


def test_render_original_source_includes_speed_indicator(tmp_path, media) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    cfg = read_document(project / "project.json")
    cfg["trim"]["speed_indicator"]["enabled"] = True
    write_json(project / "project.json", cfg)

    result = render_project(Project.load(project), source="original")

    cmd = media[0]
    graph = filtergraph_from(cmd)
    badge = next(Path(arg) for arg in cmd if Path(arg).name.startswith("speed-indicator-"))
    assert badge.exists()
    badge_input = sum(arg == "-i" for arg in cmd[: cmd.index(str(badge))]) - 1
    # Only the 8x segment carries the badge, and redaction follows on the badged output.
    assert graph.count("overlay=x=main_w-overlay_w-") == 1
    assert re.search(
        rf"trim=start=5:end=13,setpts=\(PTS-STARTPTS\)/8\[(\w+)\];\[\1\]\[{badge_input}:v\]overlay=",
        graph,
    )
    assert graph.index("concat=") < graph.index("boxblur=")
    assert result.path.exists()


def test_render_original_source_works_without_redactions(tmp_path, media) -> None:
    project = basic_project_at(tmp_path / "project").root
    write_trim_timeline(project, [TrimSegment(0.0, 10.0)])

    result = render_project(Project.load(project), source="original", dry_run=True)

    cmd = result.command
    assert cmd == media[0]
    assert cmd is not None
    graph = filtergraph_from(cmd)
    assert str(project / "input" / "original.mp4") in cmd
    assert str(project / "work" / "trimmed.mp4") not in cmd
    assert "trim=start=0:end=10" in graph
    assert "atrim=start=0:end=10" in graph


def test_render_original_source_fails_without_trim_timeline(tmp_path) -> None:
    project = basic_project_at(tmp_path / "project").root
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
                }
            ],
        },
    )

    with pytest.raises(ValidationError, match="replays the saved trim"):
        render_project(Project.load(project), source="original", dry_run=True)


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_render_smart_compression_caps_high_fps(tmp_path, media, source) -> None:
    project = (
        _project_with_redaction_and_timeline(tmp_path)
        if source == "original"
        else basic_project_at(tmp_path / "project").root
    )
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")
    media.probe(fps=60.0, audio_bitrate=128_000)

    result = render_project(
        Project.load(project), source=source, dry_run=True, options=OutputOptions(compress="smart")
    )

    cmd = result.command
    assert cmd == media[0]
    assert cmd is not None
    graph = filtergraph_from(cmd)
    assert result.compression is not None
    assert result.compression.output_fps == 30
    assert "fps=fps=30" in graph
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert 0 < int(cmd[cmd.index("-b:a") + 1].removesuffix("k")) <= 128


def test_render_smart_compression_leaves_30fps_source_alone(tmp_path, media) -> None:
    project = basic_project_at(tmp_path / "project").root
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")
    media.probe(fps=30.0)

    result = render_project(
        Project.load(project), dry_run=True, options=OutputOptions(compress="smart")
    )

    assert result.command == media[0]
    assert result.command is not None
    assert not any("fps=" in arg for arg in result.command)


@pytest.mark.parametrize("source, full_duration", [("trimmed", 10.0), ("original", 5.0)])
@pytest.mark.parametrize("compress", ["off", "smart"])
def test_render_sample_writes_sample_path_and_estimate(
    tmp_path, media, source, full_duration, compress
) -> None:
    project = (
        _project_with_redaction_and_timeline(tmp_path)
        if source == "original"
        else basic_project_at(tmp_path / "project").root
    )
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")

    result = render_project(
        Project.load(project),
        source=source,
        dry_run=True,
        options=OutputOptions(compress=compress, sample_duration=12.5),
    )

    cmd = result.command
    assert cmd == media[0]
    assert cmd is not None
    suffix = "smart" if compress == "smart" else "current"
    assert result.path == project / "output" / f"final-sample-{suffix}.mp4"
    input_path = project / ("input/original.mp4" if source == "original" else "work/trimmed.mp4")
    assert str(input_path) in cmd
    assert result.sample is not None
    # A sample longer than the output covers the whole output.
    assert result.sample.sample_duration == full_duration
    assert result.sample.full_duration == full_duration
    if result.compression is not None:
        assert result.compression.reference_size_bytes == input_path.stat().st_size
    assert not result.path.exists()
    assert not (project / "work" / "filtergraph.txt").exists()
    assert not (project / "work" / "compression-samples").exists()
    assert result.sample.sample_size_bytes is None
    assert cmd[cmd.index("-t") + 1] == f"{full_duration:g}"
    assert str(result.path) in cmd


def test_render_sample_start_seeks_output_and_ends_with_it(trimmed_project, media) -> None:
    write_trim_timeline(trimmed_project.root, [TrimSegment(0, 10)])
    write_json(
        trimmed_project.paths.redactions_json,
        {
            "schema_version": 1,
            "times": "source",
            "redactions": [
                {
                    "id": "r1",
                    "source_start": 1,
                    "source_end": 2,
                    "rect": {"x": 0, "y": 0, "w": 9, "h": 9},
                }
            ],
        },
    )
    project = Project.load(trimmed_project.root)
    options = OutputOptions(sample_start=8, sample_duration=5)

    result = render_project(project, dry_run=True, options=options)

    cmd = result.command
    assert cmd is not None
    assert (cmd[cmd.index("-ss") + 1], cmd[cmd.index("-t") + 1]) == ("8", "2")
    assert result.sample is not None and result.sample.sample_duration == 2
    with pytest.raises(ValidationError, match="sample start must be before the end"):
        render_project(
            project, dry_run=True, options=OutputOptions(sample_start=10, sample_duration=1)
        )


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_render_smart_compression_refuses_larger_output(
    tmp_path, media, monkeypatch, source
) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    reference = project / ("input/original.mp4" if source == "original" else "work/trimmed.mp4")
    # The 128-byte encode is larger than this source.
    reference.write_bytes(b"x" * 10)
    output = project / "output" / "final.mp4"
    # Consistent samples would reject this source already, so only the final guard is left.
    monkeypatch.setattr(
        encoding,
        "choose_smart_compression",
        lambda *args, **kwargs: CompressionDecision(
            priority="compatibility",
            candidate=CompressionCandidate(
                "smart-h264-balanced",
                EncodeSettings(crf=23, preset="slow", audio_encoder="aac", audio_bitrate="96k"),
            ),
            reference_size_bytes=10,
            source_fps=60.0,
            output_fps=30.0,
            source_audio_bitrate=128_000,
        ),
    )

    try:
        render_project(
            Project.load(project), source=source, options=OutputOptions(compress="smart")
        )
    except ValidationError as exc:
        assert "would be larger" in str(exc)
    else:
        raise AssertionError("larger compressed render should fail by default")

    assert not output.exists()


def test_render_sample_output_requires_duration_without_modifying_project(trimmed_project) -> None:
    project = trimmed_project.root
    final = project / "output/final.mp4"
    final.parent.mkdir()
    final.write_bytes(b"accepted final")
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    with pytest.raises(ValidationError, match="--sample-output requires --sample-duration"):
        render_project(
            Project.load(project),
            overwrite=True,
            options=OutputOptions(sample_output=project / "output/probe.mp4"),
        )
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("source", ["trimmed", "original"])
def test_render_custom_sample_preserves_full_artifacts(tmp_path, media, source) -> None:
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
    result = render_project(
        Project.load(project),
        source=source,
        overwrite=True,
        options=OutputOptions(sample_duration=2.0, sample_output=project / "output/probe.mp4"),
    )

    assert result.path == project / "output" / "probe.mp4"
    assert result.path.read_bytes() == b"e" * 128
    assert result.sample is not None
    assert result.sample.sample_size_bytes == 128
    assert {p: p.read_bytes() for p in preserved} == before


def _project_with_redaction_and_timeline(tmp_path: Path) -> Path:
    project = basic_project_at(tmp_path / "project").root
    write_trim_timeline(
        project,
        [TrimSegment(0.0, 4.0), TrimSegment(5.0, 13.0, speed=8.0, mute_audio=True)],
    )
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
                }
            ],
        },
    )
    return project


@pytest.mark.parametrize("source", ["trimmed", "original"])
@pytest.mark.parametrize("audio_preset", [None, "voice-safe"])
@pytest.mark.parametrize("has_audio", [True, False])
def test_render_overlays_map_video_and_audio(
    tmp_path, media, source, audio_preset, has_audio
) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    (project / "work" / "trimmed.mp4").write_bytes(b"trimmed")
    _write_render_overlays(project)
    media.probe(has_audio=has_audio)

    result = render_project(
        Project.load(project), source=source, audio_preset=audio_preset, dry_run=True
    )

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
    tmp_path, media, source
) -> None:
    project = _project_with_redaction_and_timeline(tmp_path)
    (project / "work/trimmed.mp4").write_bytes(b"trimmed")
    _write_render_overlays(project)

    result = render_project(
        Project.load(project),
        source=source,
        dry_run=True,
        options=OutputOptions(sample_duration=2, compress="smart"),
    )
    assert result.command is not None
    graph = filtergraph_from(result.command)
    assert graph.index("[2:v]format=rgba") < graph.index("fps=fps=30")
    fps_chain = next(chain for chain in graph.split(";") if "fps=fps=30" in chain)
    output_label = fps_chain[fps_chain.rindex("[") :].strip()
    assert result.command[result.command.index("-map") + 1] == output_label
    assert result.command[result.command.index("-t") + 1] == "2"


def _write_render_overlays(project: Path) -> None:
    write_json(
        project / "overlays.json",
        {
            "schema_version": 1,
            "times": "output",
            "trim_id": Project.load(project).require_timeline().id,
            "overlays": [
                {"type": "title", "text": "Title", "start": 0, "duration": 2},
                {"type": "callout", "text": "Name", "start": 2, "duration": 2},
            ],
        },
    )


def test_render_original_rejects_timeline_beyond_source(tmp_path, media):
    project = _project_with_redaction_and_timeline(tmp_path)
    media.probe("original.mp4", duration=12)
    with pytest.raises(ValidationError, match="exceeds source duration"):
        render_project(Project.load(project), source="original", dry_run=True)


@pytest.mark.parametrize(
    "failure, error",
    [
        ("encode", "encoder failed"),
        ("size", "would be larger"),
        ("probe", "completed media"),
        (None, None),
    ],
)
def test_completed_render_publishes_only_after_validation(
    trimmed_project, media, monkeypatch, failure, error
):
    project = trimmed_project.root
    write_trim_timeline(project, [TrimSegment(0, 10)])
    write_sections(project, [{"title": "One", "start": 0}])
    # The encode is 128 bytes: larger than a 10-byte source, smaller than a 1000-byte one.
    trimmed_project.paths.trimmed.write_bytes(b"t" * (10 if failure == "size" else 1000))
    output = project / "output" / "final.mp4"
    output.parent.mkdir(exist_ok=True)
    output.write_bytes(b"accepted")
    before = trimmed_project.paths.project_json.read_bytes()
    # Consistent samples would reject the small source already, so only the final guard is left.
    candidate = CompressionCandidate(
        "test", EncodeSettings(crf=26, preset="fast", audio_encoder="aac", audio_bitrate="64k")
    )
    monkeypatch.setattr(
        encoding,
        "choose_smart_compression",
        lambda *a, **k: CompressionDecision("compatibility", candidate, 1000, 30, None, None),
    )
    if failure == "encode":

        def fail_encode(command, **kwargs):
            media.run(command, **kwargs)
            raise ExternalToolError("encoder failed")

        monkeypatch.setattr(encoding, "run_command", fail_encode)
    if failure == "probe":
        # The encoded candidate shares the final's name and probes as empty media.
        media.probe("final.mp4", duration=0)
    if failure:
        with pytest.raises((ExternalToolError, ValidationError), match=error):
            render_project(
                Project.load(project),
                chapters=True,
                overwrite=True,
                options=OutputOptions(compress="smart"),
            )
        assert output.read_bytes() == b"accepted"
    else:
        render_project(
            Project.load(project),
            chapters=True,
            overwrite=True,
            options=OutputOptions(compress="smart"),
        )
        assert output.read_bytes() == b"e" * 128
    command = media[-1]
    assert "title=One" in Path(command[command.index("ffmetadata") + 2]).read_text()
    assert trimmed_project.paths.project_json.read_bytes() == before
    assert list(output.parent.iterdir()) == [output]


@pytest.mark.parametrize("source, full_duration", [("original", 101), ("trimmed", 102)])
def test_smart_samples_share_resolved_effects_and_candidate_config(
    tmp_path, media, source, full_duration
):
    project = _project_with_redaction_and_timeline(tmp_path)
    # Over 90 retained seconds, so samples seek into the output.
    write_trim_timeline(
        project, [TrimSegment(0, 100), TrimSegment(105, 113, speed=8, mute_audio=True)]
    )
    media.probe(duration=102, fps=60.0)
    media.probe("original.mp4", duration=113)
    # Large sources, so the 128-byte samples and encode save space.
    (project / "input/original.mp4").write_bytes(b"o" * 100_000)
    (project / "work/trimmed.mp4").write_bytes(b"t" * 100_000)
    _write_render_overlays(project)
    cfg = read_document(project / "project.json")
    cfg["encoding"].update(video_tag="hvc1")
    write_json(project / "project.json", cfg)

    # Sampling fails like ffmpeg if overlay images were not prepared first.
    result = render_project(
        Project.load(project),
        source=source,
        audio_preset="voice-safe",
        options=OutputOptions(compress="smart"),
    )

    assert result.command is not None and result.command == media[-1]
    assert result.compression is not None and result.compression.estimate is not None
    # Original samples measure the retained timeline, trimmed ones the trimmed video.
    assert result.compression.estimate.full_duration == full_duration
    samples = media[:-1]
    assert samples
    for command in (*samples, result.command):
        graph = filtergraph_from(command)
        assert "overlay=" in graph and "boxblur=" in graph
        assert "loudnorm=I=-18" in graph and "acompressor=" in graph
        assert "fps=fps=30" in graph
        maps = [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == "-map"]
        assert len(maps) == 2 and all(label in graph for label in maps)
        assert "-tag:v" not in command
        if source == "original":
            assert "trim=start=105:end=113" in graph
            assert "volume=0" in graph
    for sample in samples:
        # Seeking after the filtergraph samples the processed output timeline.
        assert sample.index("-ss") > sample.index("-filter_complex")

    def config(command: list[str]) -> list[str]:
        return [
            command[command.index(option) + 1] for option in ("-c:v", "-crf", "-preset", "-b:a")
        ]

    # The full encode uses a configuration that a sample measured.
    assert config(result.command) in [config(sample) for sample in samples]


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

    monkeypatch.setattr(render, "load_redactions", unexpected)
    with pytest.raises(ValidationError):
        render_project(
            Project.load(project),
            output=project / "selected.mp4",
            overwrite=True,
            options=OutputOptions(sample_duration=1, sample_output=destination),
        )
    assert {p: p.read_bytes() for p in before} == before


def test_original_render_retains_colored_intervals_and_mutes_acceleration(tmp_path):
    import array
    import shutil
    import subprocess

    from vided.ffmpeg import probe_media
    from vided.project import Project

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
    Project.create(source, project, copy_input=False)
    # The saved trimmed file is deliberately unusable: original-source rendering
    # must derive retained media from the original, not silently consume this.
    (project / "work").mkdir(exist_ok=True)
    (project / "work/trimmed.mp4").write_bytes(b"not original media")
    write_trim_timeline(project, [TrimSegment(0, 0.5), TrimSegment(1, 3, speed=2, mute_audio=True)])
    write_json(
        project / "redactions.json",
        {
            "schema_version": 1,
            "times": "source",
            "redactions": [
                {
                    "id": "r1",
                    "source_start": 1.6,
                    "source_end": 2.2,
                    "rect": {"x": 0, "y": 0, "w": 16, "h": 32},
                    "style": {"type": "solid", "color": "black"},
                }
            ],
        },
    )
    result = render_project(Project.load(project), source="original", audio_preset="level")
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
    command = [*result.command[:-1], "-ss", "0.9", "-t", "0.2", str(sample)]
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
