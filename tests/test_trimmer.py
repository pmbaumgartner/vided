from __future__ import annotations

import builtins
import json
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

import vided.encoding as encoding
from helpers import (
    BasicProject,
    build_trim_command_for_test,
    filtergraph_from,
    plan_with_timeline,
    project_config,
    video_info,
    write_basic_project,
    write_transcript,
    write_trim_timeline,
)
from vided import audio_activity, cli, retrim, transcribe, trimmer
from vided.config import (
    EncodeSettings,
    LoudnessSettings,
    ProjectConfig,
    SpeedIndicatorSettings,
    TrimSettings,
)
from vided.documents import read_document, write_json
from vided.encoding import OutputOptions
from vided.errors import ExternalToolError, ValidationError
from vided.media_command import build_media_graph
from vided.project import Project
from vided.time_ranges import SourceRange
from vided.trim_timeline import TrimTimeline


@pytest.mark.parametrize("mode", ["full", "dry-run", "sample", "failed", "no-transcript"])
def test_run_trim_plan_refreshes_transcript_only_after_full_render(
    basic_project, monkeypatch, media_commands, mode
) -> None:
    project = basic_project.root
    paths = basic_project.paths
    segments = [
        transcribe.TranscriptLine(
            "s0001",
            "c0001",
            1.0,
            "Removed Hello world.",
            [
                transcribe.Word("Removed", 1.0),
                transcribe.Word("Hello", 5.0),
                transcribe.Word("world.", 6.0),
            ],
        )
    ]
    write_trim_timeline(project, [trimmer.TrimSegment(source_start=0.0, source_end=10.0)])
    old_timeline = Project.load(project).require_timeline()
    write_transcript(project, segments, source_duration=10.0)
    original_json = paths.transcript_json.read_bytes()
    old_markdown = transcribe.transcript_markdown(
        transcribe.Transcript(segments, 10.0), timeline=old_timeline
    )
    paths.transcript_md.write_text(old_markdown, encoding="utf-8")

    if mode == "no-transcript":
        paths.transcript_json.unlink()
        paths.transcript_md.unlink()

    media_commands.probe(duration=10)
    monkeypatch.setattr(transcribe, "recognize_chunks", lambda *a, **k: pytest.fail("ASR ran"))
    real_import = builtins.__import__

    def without_asr(name, *args, **kwargs):
        if name in {"onnx_asr", "onnxruntime", "numpy"}:
            pytest.fail(f"Refresh imported {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_asr)
    plan = plan_with_timeline(project, trimmer.TrimSegment(source_start=2.0, source_end=10.0))
    if mode == "failed":
        paths.original.unlink()
        with pytest.raises(ExternalToolError, match="No such file"):
            trimmer.run_trim_plan(plan)
    else:
        trimmer.run_trim_plan(
            plan,
            dry_run=mode == "dry-run",
            options=OutputOptions(sample_duration=2.0 if mode == "sample" else None),
        )

    if mode == "no-transcript":
        assert not paths.transcript_json.exists()
        assert not paths.transcript_md.exists()
        return

    markdown = paths.transcript_md.read_text(encoding="utf-8")
    assert paths.transcript_json.read_bytes() == original_json
    if mode == "full":
        new_timeline = Project.load(project).require_timeline()
        assert f"Trim ID: {new_timeline.id}" in markdown
        assert new_timeline.id != old_timeline.id
        assert "[00:00:03.0] Hello world." in markdown
        assert "Left-out words: 1" in markdown
        assert "Removed" not in markdown
    else:
        assert markdown == old_markdown


def test_default_project_config_uses_hybrid_trim_mode() -> None:
    cfg = ProjectConfig(
        original_path=Path("input/original.mp4"), media_info=video_info(duration=12.0)
    ).as_dict()

    assert cfg["trim"]["detector"] == "loudness"
    assert cfg["trim"]["mode"] == "hybrid"
    assert cfg["trim"]["loudness"]["smooth"] == [0.2, 0.1]
    assert cfg["trim"]["long_gap"] == 1.5


def test_trim_timeline_persists_source_segments() -> None:
    timeline = trimmer.TrimTimeline(
        (
            trimmer.TrimSegment(source_start=0.0, source_end=4.0),
            trimmer.TrimSegment(source_start=5.0, source_end=13.0, speed=8.0, mute_audio=True),
            trimmer.TrimSegment(source_start=14.0, source_end=18.0),
        )
    )

    assert project_config(trim_timeline=timeline).as_dict()["trim_timeline"] == {
        "segments": [
            {
                "source_start": 0.0,
                "source_end": 4.0,
                "speed": 1.0,
                "mute_audio": False,
            },
            {
                "source_start": 5.0,
                "source_end": 13.0,
                "speed": 8.0,
                "mute_audio": True,
            },
            {
                "source_start": 14.0,
                "source_end": 18.0,
                "speed": 1.0,
                "mute_audio": False,
            },
        ],
    }


def test_pcm_audio_levels_chunks_peak_amplitude_across_channels() -> None:
    pcm = struct.pack("<hhhhhhhh", 0, 1000, -32768, 0, 100, 200, 3000, -4000)

    levels = audio_activity.pcm_audio_levels(
        pcm,
        sample_rate=4,
        channels=2,
        timebase_fps=2.0,
    )

    assert len(levels) == 2
    assert levels == pytest.approx([1.0, 0.122], abs=0.001)
    # A threshold far from PCM normalization rounding detects the negative peak
    # in either channel, but not the quiet second time chunk.
    assert [level > 0.5 for level in levels] == [True, False]


def test_ffmpeg_trim_command_uses_concat_segments(tmp_path) -> None:

    from vided.ffmpeg import probe_media

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe required")
    project = write_basic_project(tmp_path / "project")
    source = project / "input/original.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=32x32:r=60:d=3",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=32x32:r=60:d=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=7",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    plan = plan_with_timeline(
        project,
        trimmer.TrimSegment(0, 2),
        trimmer.TrimSegment(3, 7, speed=8, mute_audio=True),
    )
    graph = build_media_graph(plan.media_spec, plan.encoding, fps_cap=30)
    cmd = graph.command(plan.project.paths.trimmed)
    subprocess.run(cmd, check=True, capture_output=True)
    output_info = probe_media(plan.project.paths.trimmed)
    assert output_info.duration == pytest.approx(2.5, abs=0.12)
    assert output_info.fps == pytest.approx(30)
    for time, channel in [(0.5, 0), (2.2, 2)]:
        pixels = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                str(time),
                "-i",
                str(plan.project.paths.trimmed),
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
        assert pixels[channel] > 200 and pixels[2 - channel] < 20
    for time, audible in [(0.5, True), (2.2, False)]:
        audio = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                str(time),
                "-i",
                str(plan.project.paths.trimmed),
                "-t",
                "0.1",
                "-f",
                "s16le",
                "-ac",
                "1",
                "-",
            ],
            check=True,
            capture_output=True,
        ).stdout
        samples = struct.unpack(f"<{len(audio) // 2}h", audio)
        assert samples
        assert (max(abs(value) for value in samples) > 100) is audible
    inventory = json.loads(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_streams",
                "-show_chapters",
                "-of",
                "json",
                str(plan.project.paths.trimmed),
            ],
            check=True,
            capture_output=True,
        ).stdout
    )
    assert sorted(stream["codec_type"] for stream in inventory["streams"]) == ["audio", "video"]
    assert inventory["chapters"] == []


def test_ffmpeg_trim_command_outputs_only_filtered_media_streams(
    basic_project: BasicProject, media_commands
) -> None:
    cmd = build_trim_command_for_test(basic_project.root)
    mapped_streams = [cmd[index + 1] for index, arg in enumerate(cmd[:-1]) if arg == "-map"]

    assert len(mapped_streams) == 2
    assert all(stream.startswith("[") and stream.endswith("]") for stream in mapped_streams)
    assert "0:v" not in mapped_streams
    assert "0:a" not in mapped_streams
    assert cmd[cmd.index("-map_chapters") + 1] == "-1"


def test_run_trim_plan_requires_sample_duration_before_writes(
    basic_project: BasicProject, media_commands
) -> None:
    project = basic_project.root
    plan = plan_with_timeline(project, trimmer.TrimSegment(source_start=0.0, source_end=10.0))
    plan.project.paths.trimmed.write_bytes(b"existing trim")
    before = {p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file()}

    with pytest.raises(ValidationError, match="--sample-output requires --sample-duration"):
        trimmer.run_trim_plan(
            plan, overwrite=True, options=OutputOptions(sample_output=project / "output/probe.mp4")
        )
    assert {
        p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file()
    } == before
    assert not media_commands


@pytest.mark.parametrize("dry_run", [False, True])
def test_trim_sample_uses_sample_output_and_skips_project_metadata(
    basic_project: BasicProject, media_commands, dry_run
) -> None:
    project = basic_project.root
    plan = plan_with_timeline(project, trimmer.TrimSegment(source_start=0.0, source_end=10.0))
    plan.project.paths.trimmed.write_bytes(b"existing trim")
    metadata = project / "project.json"
    metadata_before = metadata.read_bytes()
    original_before = plan.project.paths.original.read_bytes()
    result = trimmer.run_trim_plan(
        plan,
        dry_run=dry_run,
        options=OutputOptions(sample_duration=5.0, sample_output=project / "output/sample.mp4"),
    )

    assert result.path == project / "output" / "sample.mp4"
    assert result.sample is not None
    assert result.sample.sample_duration == 5.0
    assert result.sample.full_duration == 10.0
    assert result.sample.sample_size_bytes == (None if dry_run else result.path.stat().st_size)
    assert result.command is not None
    assert float(result.command[result.command.index("-t") + 1]) == 5.0
    assert result.path.exists() is not dry_run
    assert plan.project.paths.trimmed.read_bytes() == b"existing trim"
    assert metadata.read_bytes() == metadata_before
    assert plan.project.paths.original.read_bytes() == original_before


def test_ffmpeg_trim_command_overlays_speed_indicator_on_sped_segments(
    tmp_path, media_commands
) -> None:
    project = write_basic_project(
        tmp_path / "project",
        trim=TrimSettings(
            mode="speed",
            loudness=LoudnessSettings(margin=(0, 0), smooth=(0, 0)),
            speed_indicator=SpeedIndicatorSettings(
                enabled=True, corner="bottom-left", theme="light"
            ),
        ),
    )
    # Speech for the first two seconds; the silent remainder is sped up 8x.
    media_commands.audio((0, 2))

    plan = trimmer.plan_trim(Project.load(project))
    assert plan.speed_badge is not None
    cmd = build_media_graph(plan.media_spec, plan.encoding).command(plan.project.paths.trimmed)
    graph = filtergraph_from(cmd)
    badge = plan.speed_badge.path
    assert str(badge) in cmd
    assert not badge.exists()
    assert graph.count("overlay=") == 1
    sped_video = re.search(r"trim=start=2:end=20,setpts=\(PTS-STARTPTS\)/8\[([^]]+)\]", graph)
    assert sped_video is not None
    assert f"[{sped_video[1]}][1:v]overlay=" in graph
    # Bottom placement is relative to the frame and badge heights, not a fixed pixel inset.
    assert re.search(r"overlay=x=\d+:y=main_h-overlay_h-\d+", graph)

    trimmer.run_trim_plan(plan, overwrite=True, dry_run=True)
    assert not badge.exists()

    trimmer.run_trim_plan(plan, overwrite=True)
    assert badge.exists()


def test_ffmpeg_trim_command_skips_speed_indicator_without_sped_segments(
    tmp_path, media_commands
) -> None:
    project = write_basic_project(
        tmp_path / "project",
        trim=TrimSettings(mode="keep", speed_indicator=SpeedIndicatorSettings(enabled=True)),
    )

    cmd = build_trim_command_for_test(project)
    graph = filtergraph_from(cmd)

    assert "-loop" not in cmd
    assert "overlay=" not in graph
    assert not list((project / "work").glob("speed-indicator-*.png"))


@pytest.mark.parametrize(
    ("active", "mincut", "minclip", "expected"),
    [
        ([], 6, 3, []),
        ([True] * 30, 6, 3, [True] * 30),
        ([False] * 30, 6, 3, [False] * 30),
        # Short speech at both boundaries is removed; exact-length speech stays.
        ([True, False, False, True], 0, 2, [False] * 4),
        ([True, True, False, True, True], 0, 2, [True, True, False, True, True]),
        # Boundary and interior silence use the same strict threshold.
        ([False, True, True, False, True, True, False], 2, 2, [True] * 7),
        ([False, False, True, True, False, False], 2, 2, [False, False, True, True, False, False]),
        # Filling has final precedence, even for clips shorter than minclip.
        ([True, False], 3, 3, [True, True]),
        ([True, False, True], 0, 0, [True, False, True]),
    ],
)
def test_smooth_activity_stable_and_boundary_runs(active, mincut, minclip, expected) -> None:
    assert audio_activity.smooth_activity(active, mincut, minclip) == expected


def test_plan_trim_smooths_alternating_audio_levels(tmp_path, media_commands) -> None:
    project = write_basic_project(
        tmp_path / "project",
        trim=TrimSettings(mode="speed", loudness=LoudnessSettings(margin=(0, 0))),
    )
    # 100 audio samples per 30 fps frame; every other frame is loud.
    media_commands.probe(duration=1.0, fps=30.0, audio_sample_rate=3000)
    media_commands.audio(*[(i / 15, i / 15 + 1 / 30) for i in range(15)])

    plan = trimmer.plan_trim(Project.load(project))

    assert list(plan.timeline.segments) == [
        trimmer.TrimSegment(source_start=0.0, source_end=1.0, speed=8.0, mute_audio=True)
    ]


def test_activity_ranges_apply_margin_and_smoothing(tmp_path, media_commands) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"")
    # One audio sample per 10 fps frame: loud frames 0-1, 3-4 and 7.
    media_commands.probe(duration=1.0, fps=10.0, audio_sample_rate=10, audio_channels=1)
    media_commands.audio((0, 0.2), (0.3, 0.5), (0.7, 0.8))

    ranges = audio_activity.audio_activity_ranges(
        source,
        media_commands.info(source),
        LoudnessSettings(threshold=0.04, margin=(0, 0), smooth=(0.2, 0.2)),
    )

    assert ranges == [SourceRange(0.0, 0.5)]


def test_no_audio_trim_keeps_whole_video(basic_project, media_commands) -> None:
    media_commands.probe(duration=10.0, has_audio=False)

    plan = trimmer.plan_trim(Project.load(basic_project.root))

    assert list(plan.timeline.segments) == [trimmer.TrimSegment(source_start=0.0, source_end=10.0)]


def test_plan_trim_diagnoses_zero_duration_source(basic_project, media_commands):
    media_commands.probe(duration=0)
    with pytest.raises(
        ValidationError, match="source duration must be finite and greater than zero"
    ):
        trimmer.plan_trim(Project.load(basic_project.root))


@pytest.mark.parametrize("failure", ["encode", "metadata", "size"])
def test_trim_failed_candidate_preserves_accepted_media_and_timeline(
    basic_project, monkeypatch, media_commands, failure
):
    project = basic_project.root
    paths = basic_project.paths
    paths.original.write_bytes(b"o" * 10000)
    paths.trimmed.write_bytes(b"accepted")
    before = paths.project_json.read_bytes()
    plan = plan_with_timeline(project, trimmer.TrimSegment(2, 8))
    options = OutputOptions(compress="smart" if failure == "size" else "off")
    if failure == "encode":

        def encode(cmd, **kwargs):
            media_commands.run(cmd, **kwargs)  # ffmpeg leaves a partial candidate
            raise ExternalToolError("encode failed")

        monkeypatch.setattr(encoding, "run_command", encode)
    if failure == "metadata":

        def save(self):
            paths.project_json.write_bytes(b"partial metadata")
            raise OSError("metadata failed")

        monkeypatch.setattr(Project, "save", save)
    if failure == "size":
        # The full encode exceeds its source although the samples did not.
        def reject(*a, **k):
            raise ValidationError("size failed")

        monkeypatch.setattr(encoding, "ensure_output_not_larger", reject)
    with pytest.raises((OSError, ExternalToolError, ValidationError), match="failed"):
        trimmer.run_trim_plan(plan, overwrite=True, options=options)
    assert paths.trimmed.read_bytes() == b"accepted"
    assert paths.project_json.read_bytes() == before


@pytest.mark.parametrize(
    "old_segments,new_segments,expected",
    [
        ([(0, 5, 1)], [(0, 8, 1)], True),
        ([(0, 5, 1)], [(0, 5, 2)], False),
        ([(0, 5, 1)], [(1, 4, 1)], False),
        # Equal output duration can still restore previously unseen source.
        ([(0, 5, 1)], [(3, 8, 1)], True),
        ([(0, 2, 1), (4, 6, 1)], [(0, 6, 1)], True),
    ],
)
def test_restored_footage_compares_source_coverage(old_segments, new_segments, expected):
    def timeline(segments):
        return TrimTimeline(tuple(trimmer.TrimSegment(*segment) for segment in segments))

    restored = retrim.restored_seconds(timeline(old_segments), timeline(new_segments))
    assert (restored > 0) is expected


@pytest.mark.parametrize("raw", ["invalid", {"segments": []}])
def test_malformed_previous_timeline_rejected_before_encoding(basic_project, media_commands, raw):
    project = basic_project.root
    cfg = read_document(basic_project.paths.project_json)
    cfg["trim_timeline"] = raw
    write_json(basic_project.paths.project_json, cfg)
    before = basic_project.paths.project_json.read_bytes()
    basic_project.paths.trimmed.write_bytes(b"existing output")

    assert cli.main(["trim", str(project), "--overwrite"]) == 1
    assert not media_commands
    assert basic_project.paths.trimmed.read_bytes() == b"existing output"
    assert basic_project.paths.project_json.read_bytes() == before


def test_restored_notice_after_accepted_full_trim(
    basic_project, monkeypatch, media_commands, capsys
):
    project = basic_project.root
    write_trim_timeline(project, [trimmer.TrimSegment(0, 2)])

    def refresh(_):
        raise OSError("derived failure")

    monkeypatch.setattr(retrim, "refresh_transcript_markdown", refresh)
    plan = plan_with_timeline(project, trimmer.TrimSegment(0, 8))
    result = trimmer.run_trim_plan(plan, overwrite=True)

    assert result.path == basic_project.paths.trimmed and result.path.exists()
    captured = capsys.readouterr()
    assert "warning: Restored 6.00s" in captured.err
    assert f"vided ui {project}" in captured.err
    assert "derived metadata refresh failed" in captured.err


def test_smart_trim_samples_share_plan_and_prepare_badge_before_sampling(tmp_path, media_commands):
    project = write_basic_project(
        tmp_path / "project",
        trim=TrimSettings(
            loudness=LoudnessSettings(margin=(0, 0), smooth=(0, 0)),
            long_gap=3,
            gap_speed=2,
            speed_indicator=SpeedIndicatorSettings(enabled=True),
        ),
        encoding=EncodeSettings(video_tag="hvc1"),
    )
    paths = Project.load(project).paths
    paths.original.write_bytes(b"o" * 10000)
    # Speech at 2-4 s: the leading 2 s gap is cut and the rest plays at 2x, muted,
    # for 100 s of output. Long outputs sample several windows across that output.
    media_commands.probe(duration=200, audio_sample_rate=1000)
    media_commands.audio((2, 4))
    plan = trimmer.plan_trim(Project.load(project))
    protected = [
        paths.project_json,
        paths.original,
        paths.trimmed,
        paths.transcript_json,
        paths.transcript_md,
    ]
    for path in protected:
        if not path.exists():
            path.write_bytes(b"accepted")
    before = {path: path.read_bytes() for path in protected}

    # The shared ffmpeg fake fails if the badge input is not prepared before sampling.
    trimmer.run_trim_plan(plan, options=OutputOptions(compress="smart", sample_duration=1))

    samples = [c for c in media_commands if "compression-samples" in c[-1]]
    assert {c[c.index("-ss") + 1] for c in samples} == {"5", "45", "80"}
    for cmd in samples:
        assert cmd.index("-ss") > max(i for i, arg in enumerate(cmd) if arg == "-i")
        graph = filtergraph_from(cmd)
        assert "trim=start=2:end=4" in graph
        assert "trim=start=4:end=200,setpts=(PTS-STARTPTS)/2" in graph
        assert "volume=0" in graph
        assert "overlay=" in graph
        assert "-tag:v" not in cmd
    assert {path: path.read_bytes() for path in protected} == before


def test_trim_rejects_reserved_sample_before_preparation(basic_project, media_commands):
    project = basic_project.root
    plan = plan_with_timeline(project, trimmer.TrimSegment(source_start=0.0, source_end=10.0))
    original = basic_project.paths.original
    original.write_bytes(b"protected")
    alias = project / "alias.mp4"
    alias.symlink_to(original)
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}

    with pytest.raises(ValidationError):
        trimmer.run_trim_plan(
            plan, overwrite=True, options=OutputOptions(sample_duration=1, sample_output=alias)
        )
    assert not media_commands
    assert {p: p.read_bytes() for p in before} == before
