from __future__ import annotations

import builtins
import json
import re
import shutil
import struct
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest
import vided.encoding as encoding
import vided.compression as compression
from PIL import Image

from helpers import (
    BasicProject,
    build_trim_command_for_test,
    filtergraph_from,
    patch_probe_media,
    stub_trim_segments,
    video_info,
    write_basic_project,
    write_trim_timeline,
)
from vided import transcribe, trimmer
from vided.errors import ValidationError
from vided.project import default_project_config, load_project, write_json
from vided.trim_timeline import (
    project_timeline,
    build_trim_timeline,
    parse_trim_timeline,
    timeline_fingerprint,
)


@pytest.mark.parametrize("mode", ["full", "dry-run", "sample", "failed", "no-transcript"])
def test_run_trim_plan_refreshes_transcript_only_after_full_render(
    basic_project, monkeypatch, mode
) -> None:
    project = basic_project.root
    paths = basic_project.paths
    segments = [
        transcribe.Segment(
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
    old_timeline = load_project(project)["trim_timeline"]
    write_json(
        paths.transcript_json, {"source_duration": 10.0, "segments": [asdict(s) for s in segments]}
    )
    original_json = paths.transcript_json.read_bytes()
    old_markdown = transcribe.transcript_markdown(
        segments, source_duration=10.0, timeline=project_timeline({"trim_timeline": old_timeline})
    )
    paths.transcript_md.write_text(old_markdown, encoding="utf-8")

    if mode == "no-transcript":
        paths.transcript_json.unlink()
        paths.transcript_md.unlink()

    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(source_start=2.0, source_end=10.0))
    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")

    def render(cmd, **kwargs):
        if mode == "failed":
            raise RuntimeError("render failed")
        if not kwargs.get("dry_run"):
            Path(cmd[-1]).write_bytes(b"rendered")

    monkeypatch.setattr(trimmer, "run_command", render)
    monkeypatch.setattr(transcribe, "recognize_chunks", lambda *a, **k: pytest.fail("ASR ran"))
    real_import = builtins.__import__

    def without_asr(name, *args, **kwargs):
        if name in {"onnx_asr", "onnxruntime", "numpy"}:
            pytest.fail(f"Refresh imported {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_asr)
    plan = trimmer.plan_trim(project)
    if mode == "failed":
        with pytest.raises(RuntimeError, match="render failed"):
            trimmer.run_trim_plan(plan)
    else:
        trimmer.run_trim_plan(
            plan,
            dry_run=mode == "dry-run",
            sample_duration=2.0 if mode == "sample" else None,
        )

    if mode == "no-transcript":
        assert not paths.transcript_json.exists()
        assert not paths.transcript_md.exists()
        return

    markdown = paths.transcript_md.read_text(encoding="utf-8")
    assert paths.transcript_json.read_bytes() == original_json
    if mode == "full":
        new_timeline = load_project(project)["trim_timeline"]
        assert f"Trim timeline: {timeline_fingerprint(new_timeline)}" in markdown
        assert timeline_fingerprint(new_timeline) != timeline_fingerprint(old_timeline)
        assert "[00:00:03.0] Hello world." in markdown
        assert "Left-out words: 1" in markdown
        assert "Removed" not in markdown
    else:
        assert markdown == old_markdown


def test_default_project_config_uses_hybrid_trim_mode() -> None:
    cfg = default_project_config(
        original_path=Path("/tmp/project/input/original.mp4"),
        source_path=Path("/tmp/source.mp4"),
        source_info=video_info(Path("/tmp/source.mp4"), duration=12.0),
        frame_interval=1.0,
    )

    assert cfg["trim"]["detector"] == "audio"
    assert cfg["trim"]["mode"] == "hybrid"
    assert cfg["trim"]["smooth"] == "0.2s,0.1s"
    assert cfg["trim"]["long_silence_min_seconds"] == 1.5
    assert cfg["trim"]["audio_threshold"] == 0.04
    assert cfg["trim"]["speed_indicator"] == {
        "enabled": False,
        "corner": "top-right",
        "style": "dark",
        "min_display_seconds": 1.0,
    }
    assert cfg["trim"]["vad"]["threshold"] == 0.5
    assert cfg["trim"]["vad"]["manual_keep_ranges"] == []
    assert cfg["audio"]["preset"] == "none"


def test_build_trim_timeline_maps_source_segments_to_trimmed_output() -> None:
    timeline = build_trim_timeline(
        [
            trimmer.TrimSegment(source_start=0.0, source_end=4.0),
            trimmer.TrimSegment(source_start=5.0, source_end=13.0, speed=8.0, mute_audio=True),
            trimmer.TrimSegment(source_start=14.0, source_end=18.0),
        ]
    )

    assert timeline == {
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


def test_parse_trim_timeline_returns_typed_segments_for_preview_and_render() -> None:
    timeline = build_trim_timeline(
        [
            trimmer.TrimSegment(source_start=0.0, source_end=4.0),
            trimmer.TrimSegment(source_start=5.0, source_end=13.0, speed=8.0, mute_audio=True),
        ]
    )

    segments = parse_trim_timeline(timeline["segments"]).spans

    assert segments[0].output_duration == 4.0
    assert segments[1].output_start == 4.0
    assert segments[1].output_duration == 1.0
    assert segments[1].segment == trimmer.TrimSegment(
        source_start=5.0,
        source_end=13.0,
        speed=8.0,
        mute_audio=True,
    )


def test_parse_trim_timeline_rejects_invalid_entries() -> None:
    with pytest.raises(ValidationError):
        parse_trim_timeline([{"source_start": 4.0, "source_end": 2.0}])


def test_speed_indicator_badge_generates_rgba_png(tmp_path) -> None:
    for style in ["dark", "light"]:
        badge = tmp_path / f"{style}.png"
        trimmer._write_speed_indicator_badge(
            badge, label="8x", style=style, video_width=480, video_height=360
        )
        with Image.open(badge) as image:
            assert image.mode == "RGBA"
            alpha = image.getchannel("A")
            assert alpha.getbbox() is not None
            assert 0 in alpha.tobytes()


def test_pcm_audio_levels_chunks_peak_amplitude_across_channels() -> None:
    pcm = struct.pack("<hhhhhhhh", 0, 1000, -32768, 0, 100, 200, 3000, -4000)

    levels = trimmer._pcm_audio_levels(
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


def test_ffmpeg_trim_command_uses_concat_segments(tmp_path, monkeypatch) -> None:
    from dataclasses import replace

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
    stub_trim_segments(
        monkeypatch,
        trimmer.TrimSegment(0, 2),
        trimmer.TrimSegment(3, 7, speed=8, mute_audio=True),
    )
    plan = trimmer.plan_trim(project)
    plan = replace(plan, render_config={**plan.render_config, "max_fps": 30})
    cmd = trimmer.build_trim_command(plan)
    subprocess.run(cmd, check=True, capture_output=True)
    output_info = probe_media(plan.output)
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
                str(plan.output),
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
                str(plan.output),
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
                str(plan.output),
            ],
            check=True,
            capture_output=True,
        ).stdout
    )
    assert sorted(stream["codec_type"] for stream in inventory["streams"]) == ["audio", "video"]
    assert inventory["chapters"] == []


def test_ffmpeg_trim_command_outputs_only_filtered_media_streams(
    basic_project: BasicProject, monkeypatch
) -> None:
    project = basic_project.root
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(source_start=0.0, source_end=10.0))

    cmd = build_trim_command_for_test(project)
    mapped_streams = [cmd[index + 1] for index, arg in enumerate(cmd[:-1]) if arg == "-map"]

    assert len(mapped_streams) == 2
    assert all(stream.startswith("[") and stream.endswith("]") for stream in mapped_streams)
    assert "0:v" not in mapped_streams
    assert "0:a" not in mapped_streams
    assert cmd[cmd.index("-map_chapters") + 1] == "-1"


def test_trim_smart_compression_caps_high_fps(basic_project: BasicProject, monkeypatch) -> None:
    project = basic_project.root
    patch_probe_media(monkeypatch, trimmer, fps=60.0, audio_bit_rate=128_000)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(source_start=0.0, source_end=10.0))
    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(trimmer, "run_command", lambda *args, **kwargs: None)

    plan = trimmer.plan_trim(project, compress="smart")
    result = trimmer.run_trim_plan(plan, dry_run=True)

    cmd = result.command
    assert cmd is not None
    graph = filtergraph_from(cmd)
    assert result.compression is not None
    assert result.compression.candidate.max_fps == 30
    assert "fps=fps=30" in graph
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert float(cmd[cmd.index("-b:a") + 1].removesuffix("k")) <= 128


def test_run_trim_plan_requires_sample_duration_before_writes(
    basic_project: BasicProject, monkeypatch
) -> None:
    project = basic_project.root
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(source_start=0.0, source_end=10.0))
    plan = trimmer.plan_trim(project)
    plan.output.write_bytes(b"existing trim")
    before = {p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file()}

    def unexpected_work(*args, **kwargs):
        pytest.fail("invalid sample options must fail before media work")

    monkeypatch.setattr(trimmer, "ensure_tool", unexpected_work)
    with pytest.raises(ValidationError, match="--sample-output requires --sample-duration"):
        trimmer.run_trim_plan(plan, sample_output=Path("output/probe.mp4"), overwrite=True)
    assert {
        p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file()
    } == before


@pytest.mark.parametrize("dry_run", [False, True])
def test_trim_sample_uses_sample_output_and_skips_project_metadata(
    basic_project: BasicProject, monkeypatch, dry_run
) -> None:
    project = basic_project.root
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(source_start=0.0, source_end=10.0))
    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")

    def write_output(cmd, *, dry_run=False):
        if not dry_run:
            Path(cmd[-1]).write_bytes(b"sample")

    monkeypatch.setattr(trimmer, "run_command", write_output)

    plan = trimmer.plan_trim(project)
    plan.output.write_bytes(b"existing trim")
    metadata = project / "project.json"
    metadata_before = metadata.read_bytes()
    original_before = plan.original.read_bytes()
    result = trimmer.run_trim_plan(
        plan,
        dry_run=dry_run,
        sample_duration=5.0,
        sample_output=Path("output/sample.mp4"),
    )

    assert result.path == project / "output" / "sample.mp4"
    assert result.sample is not None
    assert result.sample.sample_duration == 5.0
    assert result.sample.full_duration == 10.0
    assert result.sample.sample_size_bytes == (None if dry_run else len(b"sample"))
    assert result.command is not None
    assert float(result.command[result.command.index("-t") + 1]) == 5.0
    assert result.path.exists() is not dry_run
    assert plan.output.read_bytes() == b"existing trim"
    assert metadata.read_bytes() == metadata_before
    assert plan.original.read_bytes() == original_before


def test_ffmpeg_trim_command_overlays_speed_indicator_on_sped_segments(
    tmp_path, monkeypatch
) -> None:
    project = write_basic_project(
        tmp_path / "project",
        trim_overrides={
            "speed_indicator": {
                "enabled": True,
                "corner": "bottom-left",
                "style": "light",
            },
        },
    )
    patch_probe_media(monkeypatch, trimmer, duration=20.0)
    stub_trim_segments(
        monkeypatch,
        trimmer.TrimSegment(source_start=0.0, source_end=2.0),
        trimmer.TrimSegment(source_start=3.0, source_end=15.0, speed=8.0, mute_audio=True),
    )

    plan = trimmer.plan_trim(project)
    cmd = trimmer.build_trim_command(plan)
    graph = filtergraph_from(cmd)
    badge = plan.speed_indicator_path
    assert badge is not None
    assert str(badge) in cmd
    assert not badge.exists()
    assert plan.speed_indicator.style == "light"
    assert plan.speed_indicator.corner == "bottom-left"
    assert graph.count("overlay=") == 1
    sped_video = re.search(r"trim=start=3:end=15,setpts=\(PTS-STARTPTS\)/8\[([^]]+)\]", graph)
    assert sped_video is not None
    assert f"[{sped_video[1]}][1:v]overlay=" in graph
    # Bottom placement is relative to the frame and badge heights, not a fixed pixel inset.
    assert re.search(r"overlay=x=\d+:y=main_h-overlay_h-\d+", graph)

    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")

    def encode(cmd, **kwargs):
        if not kwargs.get("dry_run"):
            Path(cmd[-1]).write_bytes(b"encoded")

    monkeypatch.setattr(trimmer, "run_command", encode)
    plan = trimmer.plan_trim(project)
    dry_result = trimmer.run_trim_plan(plan, overwrite=True, dry_run=True)
    assert dry_result.wrote_files is False
    assert not badge.exists()

    result = trimmer.run_trim_plan(plan, overwrite=True)
    assert result.wrote_files is True
    assert badge.exists()


def test_ffmpeg_trim_command_skips_speed_indicator_for_short_sped_segments(
    tmp_path, monkeypatch
) -> None:
    project = write_basic_project(
        tmp_path / "project",
        trim_overrides={
            "speed_indicator": {
                "enabled": True,
                "min_display_seconds": 1.0,
            },
        },
    )
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(
        monkeypatch,
        trimmer.TrimSegment(source_start=0.0, source_end=2.0),
        trimmer.TrimSegment(source_start=3.0, source_end=7.0, speed=8.0, mute_audio=True),
    )

    cmd = build_trim_command_for_test(project)
    graph = filtergraph_from(cmd)

    assert "-loop" not in cmd
    assert "overlay=" not in graph
    assert not list((project / "work").glob("speed-indicator-*.png"))


def test_ffmpeg_trim_command_skips_speed_indicator_without_sped_segments(
    tmp_path, monkeypatch
) -> None:
    project = write_basic_project(
        tmp_path / "project",
        trim_overrides={
            "mode": "keep",
            "speed_indicator": {"enabled": True},
        },
    )
    patch_probe_media(monkeypatch, trimmer)

    cmd = build_trim_command_for_test(project)
    graph = filtergraph_from(cmd)

    assert "-loop" not in cmd
    assert "overlay=" not in graph
    assert not list((project / "work").glob("speed-indicator-*.png"))


def test_smooth_activity_removes_alternating_short_speech_before_filling_gaps() -> None:
    assert trimmer._smooth_activity([True, False] * 15, 6, 3) == [False] * 30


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
    assert trimmer._smooth_activity(active, mincut, minclip) == expected


def test_plan_trim_smooths_alternating_audio_levels(tmp_path, monkeypatch) -> None:
    project = write_basic_project(
        tmp_path / "project", trim_overrides={"margin": "0s", "mode": "speed"}
    )
    patch_probe_media(monkeypatch, trimmer, duration=1.0, fps=30.0)
    monkeypatch.setattr(trimmer, "_read_audio_levels", lambda *args, **kwargs: [0.05, 0.0] * 15)

    plan = trimmer.plan_trim(project)

    assert list(plan.timeline.segments) == [
        trimmer.TrimSegment(source_start=0.0, source_end=1.0, speed=8.0, mute_audio=True)
    ]


def test_activity_ranges_apply_margin_and_smoothing(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"")
    monkeypatch.setattr(
        trimmer,
        "_read_audio_levels",
        lambda *args, **kwargs: [
            0.05,
            0.05,
            0.0,
            0.05,
            0.05,
            0.0,
            0.0,
            0.05,
            0.0,
            0.0,
        ],
    )

    ranges = trimmer._activity_ranges(
        source,
        media_info=video_info(
            source,
            duration=1.0,
            fps=10.0,
            audio_sample_rate=10,
            audio_channels=1,
        ),
        duration=1.0,
        threshold=0.04,
        margin=(0.0, 0.0),
        smooth=(0.2, 0.2),
        timebase_fps=10.0,
    )

    assert ranges == [
        (0.0, 0.5, True),
        (0.5, 1.0, False),
    ]


def test_no_audio_trim_segments_keep_whole_video(tmp_path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"")

    segments = trimmer._trim_segments(
        source,
        media_info=video_info(
            source,
            duration=10.0,
            fps=30.0,
            has_audio=False,
        ),
        duration=10.0,
        mode="hybrid",
        threshold=0.04,
        margin=(0.2, 0.2),
        smooth=(0.2, 0.1),
        timebase_fps=30.0,
        silent_speed=8.0,
        mute_silent_audio=True,
        long_silence_min_seconds=1.5,
    )

    assert segments == [trimmer.TrimSegment(source_start=0.0, source_end=10.0)]


@pytest.mark.parametrize(
    "values", [(-1, 2, 1), (2, 1, 1), (0, 2, 0), (0, 2, float("inf")), (0, float("nan"), 1)]
)
def test_trim_segment_rejects_invalid_values(values) -> None:
    with pytest.raises(ValidationError):
        trimmer.TrimSegment(*values)


def test_trim_segment_rejects_zero_duration() -> None:
    with pytest.raises(ValidationError):
        trimmer.TrimSegment(0, 0)


def test_trim_threshold_rejects_excessive_decibels() -> None:
    with pytest.raises(ValidationError, match="threshold"):
        trimmer._parse_threshold("100000dB")


@pytest.mark.parametrize(
    "parser", [trimmer._parse_threshold, trimmer._parse_margin, trimmer._parse_smooth]
)
def test_trim_parsers_normalize_numeric_errors(parser) -> None:
    with pytest.raises(ValidationError):
        parser("invalid")


def test_plan_trim_diagnoses_zero_duration_source(basic_project, monkeypatch):
    patch_probe_media(monkeypatch, trimmer, duration=0)
    with pytest.raises(
        ValidationError, match="source duration must be finite and greater than zero"
    ):
        trimmer.plan_trim(basic_project.root)


def test_plan_trim_rejects_segments_beyond_source(basic_project, monkeypatch):
    patch_probe_media(monkeypatch, trimmer, duration=10)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(0, 11))
    with pytest.raises(ValidationError, match="exceeds source duration"):
        trimmer.plan_trim(basic_project.root)


def test_plan_timeline_is_immutable(basic_project, monkeypatch):
    patch_probe_media(monkeypatch, trimmer, duration=10)
    segments = [trimmer.TrimSegment(0, 10)]
    monkeypatch.setattr(trimmer, "_trim_segments", lambda *a, **kw: segments)
    plan = trimmer.plan_trim(basic_project.root)
    segments.clear()
    assert plan.timeline.output_duration == 10
    assert list(plan.timeline.segments) == [trimmer.TrimSegment(0, 10)]
    assert plan.timeline.project_point(5) == 5


@pytest.mark.parametrize("failure", ["encode", "metadata", "size"])
def test_trim_failed_candidate_preserves_accepted_media_and_timeline(
    basic_project, monkeypatch, failure
):
    project = basic_project.root
    paths = basic_project.paths
    paths.trimmed.write_bytes(b"accepted")
    before = paths.project_json.read_bytes()
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(2, 8))
    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")
    plan = trimmer.plan_trim(project)

    def encode(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"partial")
        if failure == "encode":
            raise OSError("encode failed")

    monkeypatch.setattr(trimmer, "run_command", encode)
    if failure == "metadata":

        def save(*args):
            paths.project_json.write_bytes(b"partial metadata")
            raise OSError("metadata failed")

        monkeypatch.setattr(trimmer, "save_project", save)
    if failure == "size":
        from dataclasses import replace

        plan = replace(plan, compress="smart")
        monkeypatch.setattr(compression, "choose_smart_compression", lambda *a, **k: object())
        monkeypatch.setattr(compression, "render_config_with_compression", lambda cfg, _: cfg)

        def reject(*a, **k):
            raise ValidationError("size failed")

        monkeypatch.setattr(encoding, "ensure_output_not_larger", reject)
    with pytest.raises((OSError, ValidationError)):
        trimmer.run_trim_plan(plan, overwrite=True)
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
def test_restored_notice_compares_source_coverage(
    basic_project, monkeypatch, capsys, old_segments, new_segments, expected
):
    write_trim_timeline(basic_project.root, [trimmer.TrimSegment(*s) for s in old_segments])
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, *[trimmer.TrimSegment(*s) for s in new_segments])
    plan = trimmer.plan_trim(basic_project.root)
    trimmer._notice_restored_footage(plan, project_timeline(plan.config))
    assert ("Restored" in capsys.readouterr().out) is expected


@pytest.mark.parametrize("raw", [None, "invalid", {"segments": []}])
@pytest.mark.parametrize("mode", ["full", "sample", "dry-run"])
def test_malformed_previous_timeline_rejected_before_encoding(
    basic_project, monkeypatch, raw, mode
):
    project = basic_project.root
    cfg = load_project(project)
    cfg["trim_timeline"] = raw
    write_json(basic_project.paths.project_json, cfg)
    before = basic_project.paths.project_json.read_bytes()
    basic_project.paths.trimmed.write_bytes(b"existing output")
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(0, 8))
    plan = trimmer.plan_trim(project)
    commands = []
    monkeypatch.setattr(trimmer, "run_command", lambda *args, **kwargs: commands.append(args))
    with pytest.raises(ValidationError, match="trim_timeline"):
        trimmer.run_trim_plan(
            plan,
            overwrite=True,
            dry_run=mode == "dry-run",
            sample_duration=1 if mode == "sample" else None,
        )
    assert commands == []
    assert basic_project.paths.trimmed.read_bytes() == b"existing output"
    assert basic_project.paths.project_json.read_bytes() == before


@pytest.mark.parametrize("mode", ["full", "sample", "dry-run", "failed"])
def test_restored_notice_only_after_accepted_full_trim(basic_project, monkeypatch, capsys, mode):
    project = basic_project.root
    write_trim_timeline(project, [trimmer.TrimSegment(0, 2)])
    before = basic_project.paths.project_json.read_bytes()
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(0, 8))
    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")

    def encode(cmd, **kwargs):
        if mode == "failed":
            raise OSError("failed")
        if not kwargs.get("dry_run"):
            Path(cmd[-1]).write_bytes(b"completed")

    monkeypatch.setattr(trimmer, "run_command", encode)

    def refresh(_):
        raise OSError("derived failure")

    monkeypatch.setattr(transcribe, "refresh_transcript_markdown", refresh)
    plan = trimmer.plan_trim(project)
    if mode == "failed":
        with pytest.raises(OSError):
            trimmer.run_trim_plan(plan, overwrite=True)
    else:
        result = trimmer.run_trim_plan(
            plan,
            overwrite=True,
            dry_run=mode == "dry-run",
            sample_duration=1 if mode == "sample" else None,
        )
        if mode == "full":
            assert result.path.read_bytes() == b"completed"
    captured = capsys.readouterr()
    assert ("Restored 6.00s" in captured.out) is (mode == "full")
    assert (f"vided ui {project}" in captured.out) is (mode == "full")
    assert ("derived metadata refresh failed" in captured.err) is (mode == "full")
    if mode != "full":
        assert basic_project.paths.project_json.read_bytes() == before


def test_smart_trim_samples_share_plan_and_prepare_badge_before_sampling(
    basic_project, monkeypatch
):
    from dataclasses import replace
    from vided.compression import (
        CompressionCandidate,
        CompressionDecision,
        SampleWindow,
    )

    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(
        monkeypatch, trimmer.TrimSegment(2, 4), trimmer.TrimSegment(6, 10, speed=2, mute_audio=True)
    )
    plan = trimmer.plan_trim(
        basic_project.root, compress="smart", options=trimmer.TrimOptions(speed_indicator=True)
    )
    plan = replace(plan, render_config={**plan.render_config, "video_tag": "hvc1", "max_fps": 12})
    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")
    protected = [
        basic_project.root / "project.json",
        plan.original,
        plan.output,
        basic_project.paths.transcript_json,
        basic_project.paths.transcript_md,
    ]
    for path in protected:
        if not path.exists():
            path.write_bytes(b"accepted")
    before = {path: path.read_bytes() for path in protected}
    samples = []

    def choose(reference, info, config, *, sample_command, **kwargs):
        assert plan.speed_indicator_path is not None and plan.speed_indicator_path.exists()
        candidate = CompressionCandidate("test", "test", "libx264", 26, "fast", "64k")
        destination = basic_project.root / "sample.mp4"
        window = SampleWindow(2.5, 0.5)
        cmd = sample_command(candidate.as_render_config(), destination, window)
        # Output seconds 2.5--3.0 lie in the sped/muted source interval
        # 7--8, after two seconds retained at normal speed.
        assert cmd[-1] == str(destination)
        assert float(cmd[cmd.index("-ss") + 1]) == 2.5
        assert float(cmd[cmd.index("-t") + 1]) == 0.5
        assert cmd.index("-ss") > max(i for i, arg in enumerate(cmd) if arg == "-i")
        assert kwargs["full_duration"] == 4.0
        samples.append(cmd)
        return CompressionDecision("smart", "compatibility", candidate, 1000, 60, None, None)

    monkeypatch.setattr(compression, "choose_smart_compression", choose)
    monkeypatch.setattr(
        trimmer, "run_command", lambda cmd, **kw: Path(cmd[-1]).write_bytes(b"sample")
    )
    trimmer.run_trim_plan(plan, sample_duration=1)
    graph = filtergraph_from(samples[0])
    assert "trim=start=2:end=4" in graph
    assert "trim=start=6:end=10,setpts=(PTS-STARTPTS)/2" in graph
    assert "volume=0" in graph
    assert "overlay=" in graph
    assert "fps=fps=12" not in graph
    assert "-tag:v" not in samples[0]
    assert {path: path.read_bytes() for path in protected} == before


@pytest.mark.parametrize(
    "target,alias",
    [
        ("input/original.mp4", True),
        ("work/trimmed.mp4", False),
        ("output/final.mp4", False),
        ("project.json", False),
        ("work/transcript.json", False),
        ("sections.json", False),
    ],
)
def test_trim_rejects_reserved_sample_before_preparation(basic_project, monkeypatch, target, alias):
    project = basic_project.root
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(source_start=0.0, source_end=10.0))
    plan = trimmer.plan_trim(project)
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

    monkeypatch.setattr(trimmer, "ensure_tool", unexpected)
    with pytest.raises(ValidationError):
        trimmer.run_trim_plan(plan, sample_duration=1, sample_output=destination, overwrite=True)
    assert {p: p.read_bytes() for p in before} == before
