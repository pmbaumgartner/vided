from __future__ import annotations

from pathlib import Path

import pytest

from helpers import video_info
from vided.compression import (
    CompressionCandidate,
    choose_smart_compression,
    output_sample_command,
    render_config_with_compression,
    video_filter_args,
    sample_windows,
    smart_audio_bitrate,
    smart_compression_candidates,
    smart_fps_cap,
)
from vided.encoding import video_encode_args
from vided.errors import ValidationError


def sample_command(config, output, window):
    return output_sample_command(
        [
            "ffmpeg",
            *video_filter_args(config),
            *video_encode_args(config),
            "-b:a",
            config["audio_bitrate"],
            str(output),
        ],
        window,
    )


def test_selected_candidate_clears_inherited_tag_and_fps(tmp_path) -> None:
    inherited = {"video_tag": "hvc1", "max_fps": 12.0, "audio_preset": "speech"}
    decision = choose_smart_compression(
        tmp_path / "source.mp4",
        video_info(tmp_path / "source.mp4", fps=24.0),
        inherited,
        sample_command=sample_command,
        dry_run=True,
    )

    effective = render_config_with_compression(inherited, decision)

    assert effective["video_tag"] is None
    assert effective["max_fps"] is None
    assert "-tag:v" not in video_encode_args(effective)
    assert video_filter_args(effective) == []
    assert effective["audio_preset"] == "speech"
    assert inherited["max_fps"] == 12.0


def test_smart_fps_cap_only_caps_high_fps() -> None:
    assert smart_fps_cap(video_info(Path("source.mp4"), fps=60.0), max_fps=None) == 30.0
    assert smart_fps_cap(video_info(Path("source.mp4"), fps=30.0), max_fps=None) is None
    assert smart_fps_cap(video_info(Path("source.mp4"), fps=60.0), max_fps=24.0) == 24.0


def test_smart_audio_bitrate_never_increases_source_audio() -> None:
    assert (
        smart_audio_bitrate(
            video_info(Path("source.mp4"), audio_bit_rate=64_000),
            {"audio_bitrate": "192k"},
        )
        == "64k"
    )
    requested = smart_audio_bitrate(
        video_info(Path("source.mp4"), audio_bit_rate=192_000),
        {"audio_bitrate": "128k"},
    )
    assert 0 < int(requested.removesuffix("k")) <= 128


def test_compatibility_candidates_do_not_use_hevc() -> None:
    candidates = smart_compression_candidates(
        video_info(Path("source.mp4"), fps=60.0),
        {},
        priority="compatibility",
        max_fps=None,
    )

    assert candidates
    assert all(candidate.video_codec == "libx264" for candidate in candidates)
    assert all(candidate.max_fps == 30.0 for candidate in candidates)


def test_size_candidates_can_use_hevc() -> None:
    candidates = smart_compression_candidates(
        video_info(Path("source.mp4"), fps=60.0),
        {},
        priority="size",
        max_fps=None,
    )

    modern = [candidate for candidate in candidates if candidate.video_codec == "libx265"]
    assert modern
    assert all(candidate.video_tag == "hvc1" for candidate in modern)


def test_sample_windows_use_representative_points_for_long_videos() -> None:
    windows = sample_windows(1000.0)

    assert len(windows) > 1
    assert all(0 <= w.start < w.start + w.duration <= 1000 for w in windows)
    assert min(w.start for w in windows) < 250
    assert max(w.start for w in windows) > 750
    assert sum(w.duration for w in windows) < 1000


def test_choose_smart_compression_selects_smallest_viable_candidate(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("vided.compression.ensure_tool", lambda _: "ffmpeg")
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x" * 1000)
    candidates = [
        CompressionCandidate("first", "", "libx264", 21, "fast", "64k", max_fps=30),
        CompressionCandidate("second", "", "libx264", 29, "fast", "64k", max_fps=30),
    ]
    monkeypatch.setattr(
        "vided.compression.smart_compression_candidates", lambda *a, **k: candidates
    )
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str]) -> None:
        calls.append(cmd)
        output = Path(cmd[-1])
        if cmd[cmd.index("-crf") + 1] == "21":
            output.write_bytes(b"x" * 100)
        else:
            output.write_bytes(b"x" * 80)

    decision = choose_smart_compression(
        source,
        video_info(source, duration=10.0, fps=60.0, audio_bit_rate=128_000),
        {},
        sample_command=sample_command,
        full_duration=10.0,
        sample_dir=tmp_path / "samples",
        sample_label="final",
        runner=fake_runner,
    )

    assert decision.candidate == candidates[1]
    assert decision.estimate is not None
    assert decision.estimate.estimated_full_size_bytes == 80
    assert calls[0][calls[0].index("-vf") + 1] == "fps=fps=30"
    assert all(cmd[cmd.index("-b:a") + 1] == "64k" for cmd in calls)


def test_choose_smart_compression_rejects_when_samples_do_not_save_size(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("vided.compression.ensure_tool", lambda _: "ffmpeg")
    source = tmp_path / "source.mp4"
    source.write_bytes(b"x" * 1000)

    def fake_runner(cmd: list[str]) -> None:
        Path(cmd[-1]).write_bytes(b"x" * 1100)

    with pytest.raises(ValidationError, match="could not find"):
        choose_smart_compression(
            source,
            video_info(source, duration=10.0, fps=60.0),
            {},
            sample_command=sample_command,
            full_duration=10.0,
            sample_dir=tmp_path / "samples",
            runner=fake_runner,
        )


@pytest.mark.parametrize("value", ["bad", 0, -1, float("nan"), float("inf")])
def test_output_fps_rejects_invalid_values(value) -> None:
    from vided.compression import output_fps_filter

    with pytest.raises(ValidationError):
        output_fps_filter({"max_fps": value})


@pytest.mark.parametrize("value", ["bad", float("nan"), float("inf")])
def test_smart_fps_rejects_invalid_values(value) -> None:
    with pytest.raises(ValidationError):
        smart_fps_cap(video_info(Path("source.mp4")), max_fps=value)


def test_samples_use_retained_duration_and_cleanup_partial_failure(tmp_path, monkeypatch):
    monkeypatch.setattr("vided.compression.ensure_tool", lambda _: "ffmpeg")
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    windows = []

    def factory(config, output, window):
        windows.append(window)
        return ["ffmpeg", str(output)]

    def fail(cmd):
        Path(cmd[-1]).write_bytes(b"partial")
        raise RuntimeError("failed")

    with pytest.raises(RuntimeError, match="failed"):
        choose_smart_compression(
            source,
            video_info(source, duration=1000),
            {},
            full_duration=5,
            sample_command=factory,
            sample_dir=tmp_path / "samples",
            runner=fail,
        )
    assert [(w.start, w.duration) for w in windows] == [(0, 5)]
    assert not list((tmp_path / "samples").iterdir())


def test_real_trim_sample_excludes_discarded_footage_and_preserves_state(tmp_path):
    import shutil
    import subprocess

    from vided.compression import SampleWindow
    from vided.ffmpeg import probe_media
    from vided.trim_timeline import TrimSegment, TrimTimeline
    from vided.trimmer import SpeedIndicatorSettings, TrimPlan, build_trim_command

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
            "color=red:s=32x32:r=10:d=1",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=32x32:r=10:d=2",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            str(source),
        ],
        check=True,
    )
    accepted = tmp_path / "trimmed.mp4"
    accepted.write_bytes(b"accepted")
    metadata = tmp_path / "project.json"
    metadata.write_text('{"unchanged":true}')
    before = {path: path.read_bytes() for path in (source, accepted, metadata)}
    plan = TrimPlan(
        tmp_path,
        {},
        source,
        accepted,
        probe_media(source),
        TrimTimeline((TrimSegment(1, 3),)),
        {},
        "smart",
        "compatibility",
        None,
        SpeedIndicatorSettings(),
        None,
    )
    sample = tmp_path / "sample.mp4"
    command = output_sample_command(build_trim_command(plan, output=sample), SampleWindow(0.5, 0.5))
    subprocess.run(command, check=True, capture_output=True)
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
    assert pixels[2] > 200 and pixels[0] < 20  # retained blue, never discarded red
    assert probe_media(sample).duration == pytest.approx(0.5, abs=0.11)
    assert {path: path.read_bytes() for path in before} == before
