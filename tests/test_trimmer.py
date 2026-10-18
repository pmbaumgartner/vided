from __future__ import annotations

from pathlib import Path
import struct
import builtins
from dataclasses import asdict

from PIL import Image
import pytest

from helpers import (
    BasicProject,
    build_trim_command_for_test,
    filtergraph_from,
    patch_probe_media,
    stub_trim_segments,
    video_info,
    write_basic_project,
)
from vided.errors import ValidationError
from vided import transcribe, trimmer
from vided.project import default_project_config, load_project, save_project, write_json
from vided.trim_timeline import parse_trim_timeline_segments, timeline_fingerprint


@pytest.mark.parametrize("mode", ["full", "dry-run", "sample", "failed", "no-transcript"])
def test_run_trim_plan_refreshes_transcript_only_after_full_render(
    basic_project, monkeypatch, mode
) -> None:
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

    if mode == "no-transcript":
        paths.transcript_json.unlink()
        paths.transcript_md.unlink()

    writes = []
    write_text = Path.write_text

    def record_write(path, *args, **kwargs):
        if path == paths.transcript_md:
            writes.append(path)
        return write_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", record_write)
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(start=2.0, end=10.0))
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
        assert writes == []
        return

    markdown = paths.transcript_md.read_text(encoding="utf-8")
    assert paths.transcript_json.read_bytes() == original_json
    assert len(writes) == (1 if mode == "full" else 0)
    if mode == "full":
        new_timeline = load_project(project)["trim_timeline"]
        assert f"Trim timeline: {timeline_fingerprint(new_timeline)}" in markdown
        assert timeline_fingerprint(new_timeline) != timeline_fingerprint(old_timeline)
        assert "[00:00:03.0] Hello." in markdown
        assert "[00:00:05.0] Hello." not in markdown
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
    assert "renderer" not in cfg["trim"]
    assert "edit_method" not in cfg["trim"]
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
    timeline = trimmer.build_trim_timeline(
        [
            trimmer.TrimSegment(start=0.0, end=4.0),
            trimmer.TrimSegment(start=5.0, end=13.0, speed=8.0, mute_audio=True),
            trimmer.TrimSegment(start=14.0, end=18.0),
        ]
    )

    assert timeline == {
        "schema_version": 1,
        "segments": [
            {
                "source_start": 0.0,
                "source_end": 4.0,
                "output_start": 0.0,
                "output_end": 4.0,
                "speed": 1.0,
                "mute_audio": False,
            },
            {
                "source_start": 5.0,
                "source_end": 13.0,
                "output_start": 4.0,
                "output_end": 5.0,
                "speed": 8.0,
                "mute_audio": True,
            },
            {
                "source_start": 14.0,
                "source_end": 18.0,
                "output_start": 5.0,
                "output_end": 9.0,
                "speed": 1.0,
                "mute_audio": False,
            },
        ],
    }


def test_parse_trim_timeline_returns_typed_segments_for_preview_and_render() -> None:
    timeline = trimmer.build_trim_timeline(
        [
            trimmer.TrimSegment(start=0.0, end=4.0),
            trimmer.TrimSegment(start=5.0, end=13.0, speed=8.0, mute_audio=True),
        ]
    )

    segments = parse_trim_timeline_segments(timeline["segments"])

    assert segments[0].output_duration == 4.0
    assert segments[1].output_start == 4.0
    assert segments[1].output_duration == 1.0
    assert segments[1].to_trim_segment() == trimmer.TrimSegment(
        start=5.0,
        end=13.0,
        speed=8.0,
        mute_audio=True,
    )


def test_parse_trim_timeline_rejects_invalid_entries() -> None:
    timeline = trimmer.build_trim_timeline([trimmer.TrimSegment(start=0.0, end=4.0)])
    timeline["segments"][0]["output_end"] = 8.0

    with pytest.raises(ValidationError, match="output duration"):
        parse_trim_timeline_segments(timeline["segments"])


def test_speed_indicator_badge_generates_rgba_png(tmp_path) -> None:
    assert trimmer._speed_indicator_display_label("8x") == "\u25b6\u25b6 8x"
    assert all(not Path(candidate).is_absolute() for candidate in trimmer._FONT_CANDIDATES)

    for style in ["dark", "light"]:
        small = tmp_path / f"{style}-small.png"
        large = tmp_path / f"{style}-large.png"

        trimmer._write_speed_indicator_badge(
            small,
            label="8x",
            style=style,
            video_width=480,
            video_height=360,
        )
        trimmer._write_speed_indicator_badge(
            large,
            label="8x",
            style=style,
            video_width=1920,
            video_height=1080,
        )

        with Image.open(small) as image:
            assert image.mode == "RGBA"
            assert image.size[0] >= 48
            assert image.size[1] >= 20
            assert image.getchannel("A").getbbox() is not None
            small_size = image.size

        with Image.open(large) as image:
            assert image.mode == "RGBA"
            assert image.size[0] > small_size[0]
            assert image.size[1] > small_size[1]
            assert image.getchannel("A").getbbox() is not None


def test_pcm_audio_levels_chunks_peak_amplitude_across_channels() -> None:
    pcm = struct.pack("<hhhhhhhh", 0, 1000, -32768, 0, 100, 200, 3000, -4000)

    levels = trimmer._pcm_audio_levels(
        pcm,
        sample_rate=4,
        channels=2,
        timebase_fps=2.0,
    )

    assert levels == [1.0, 4000 / 32767.0]


def test_ffmpeg_trim_command_uses_concat_segments(basic_project: BasicProject, monkeypatch) -> None:
    project = basic_project.root
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(
        monkeypatch,
        trimmer.TrimSegment(start=0.0, end=2.0),
        trimmer.TrimSegment(start=3.0, end=7.0, speed=8.0, mute_audio=True),
    )

    cmd = build_trim_command_for_test(project)
    graph = filtergraph_from(cmd)

    assert "trim=start=0:end=2,setpts=(PTS-STARTPTS)/1[v0]" in graph
    assert "trim=start=3:end=7,setpts=(PTS-STARTPTS)/8[v1]" in graph
    assert "atempo=2,atempo=2,atempo=2,volume=0[a1]" in graph
    assert "concat=n=2:v=1:a=1[vout][aout]" in graph


def test_ffmpeg_trim_command_outputs_only_filtered_media_streams(
    basic_project: BasicProject, monkeypatch
) -> None:
    project = basic_project.root
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(start=0.0, end=10.0))

    cmd = build_trim_command_for_test(project)
    mapped_streams = [cmd[index + 1] for index, arg in enumerate(cmd[:-1]) if arg == "-map"]

    assert mapped_streams == ["[vout]", "[aout]"]
    assert "0:v" not in mapped_streams
    assert "0:a" not in mapped_streams
    assert "-sn" in cmd
    assert "-dn" in cmd
    assert cmd[cmd.index("-map_chapters") + 1] == "-1"
    assert "-shortest" in cmd


def test_trim_smart_compression_caps_high_fps(basic_project: BasicProject, monkeypatch) -> None:
    project = basic_project.root
    patch_probe_media(monkeypatch, trimmer, fps=60.0, audio_bit_rate=128_000)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(start=0.0, end=10.0))
    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(trimmer, "run_command", lambda *args, **kwargs: None)

    plan = trimmer.plan_trim(project, compress="smart")
    result = trimmer.run_trim_plan(plan, dry_run=True)

    cmd = result.command
    graph = filtergraph_from(cmd)
    assert result.compression is not None
    assert result.compression.candidate.name == "smart-h264-balanced"
    assert "fps=fps=30[voutfps]" in graph
    assert "[voutfps]" in cmd
    assert cmd[cmd.index("-crf") + 1] == "23"
    assert cmd[cmd.index("-b:a") + 1] == "96k"


def test_run_trim_plan_requires_sample_duration_before_writes(
    basic_project: BasicProject, monkeypatch
) -> None:
    project = basic_project.root
    patch_probe_media(monkeypatch, trimmer)
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(start=0.0, end=10.0))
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
    stub_trim_segments(monkeypatch, trimmer.TrimSegment(start=0.0, end=10.0))
    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")

    def write_output(cmd, *, dry_run=False):
        if not dry_run:
            Path(cmd[-1]).write_bytes(b"sample")

    monkeypatch.setattr(trimmer, "run_command", write_output)

    plan = trimmer.plan_trim(project)
    plan.output.write_bytes(b"existing trim")
    metadata = project / "project.json"
    metadata_before = metadata.read_bytes()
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
    assert result.command[result.command.index("-t") + 1] == "5"
    assert result.path.exists() is not dry_run
    assert plan.output.read_bytes() == b"existing trim"
    assert metadata.read_bytes() == metadata_before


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
        trimmer.TrimSegment(start=0.0, end=2.0),
        trimmer.TrimSegment(start=3.0, end=15.0, speed=8.0, mute_audio=True),
    )

    cmd = build_trim_command_for_test(project)
    graph = filtergraph_from(cmd)
    badge = project / "work" / "speed-indicator-8x-light.png"

    assert cmd[cmd.index("-loop") + 1] == "1"
    assert str(badge) in cmd
    assert not badge.exists()
    assert "trim=start=0:end=2,setpts=(PTS-STARTPTS)/1[v0]" in graph
    assert "trim=start=3:end=15,setpts=(PTS-STARTPTS)/8[v1base]" in graph
    assert (
        "[v1base][1:v]overlay=x=38:y=main_h-overlay_h-38:"
        "shortest=1:eof_action=repeat:repeatlast=1[v1]"
    ) in graph
    assert "concat=n=2:v=1:a=1[vout][aout]" in graph

    monkeypatch.setattr(trimmer, "ensure_tool", lambda _: "ffmpeg")
    monkeypatch.setattr(trimmer, "run_command", lambda *args, **kwargs: None)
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
        trimmer.TrimSegment(start=0.0, end=2.0),
        trimmer.TrimSegment(start=3.0, end=7.0, speed=8.0, mute_audio=True),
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

    assert plan.segments == [trimmer.TrimSegment(start=0.0, end=1.0, speed=8.0, mute_audio=True)]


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

    assert segments == [trimmer.TrimSegment(start=0.0, end=10.0)]


@pytest.mark.parametrize(
    "values", [(-1, 2, 1), (2, 1, 1), (0, 2, 0), (0, 2, float("inf")), (0, float("nan"), 1)]
)
def test_trim_segment_rejects_invalid_values(values) -> None:
    with pytest.raises(ValidationError):
        trimmer.TrimSegment(*values)


def test_trim_segment_allows_zero_duration() -> None:
    assert trimmer.TrimSegment(0, 0).duration == 0


def test_trim_threshold_rejects_excessive_decibels() -> None:
    with pytest.raises(ValidationError, match="threshold"):
        trimmer._parse_threshold("100000dB")


@pytest.mark.parametrize(
    "parser", [trimmer._parse_threshold, trimmer._parse_margin, trimmer._parse_smooth]
)
def test_trim_parsers_normalize_numeric_errors(parser) -> None:
    with pytest.raises(ValidationError):
        parser("invalid")
