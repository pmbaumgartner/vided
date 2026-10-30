from __future__ import annotations

import wave

import numpy as np
import pytest

from helpers import (
    BasicProject,
    build_trim_command_for_test,
    patch_probe_media,
    video_info,
    write_basic_project,
)
from vided import trimmer, vad
from vided.config import TrimSettings, VadSettings
from vided.project import Project
from vided.time_ranges import TimeRange


def test_build_vad_report_merges_speech_and_manual_keep_ranges(tmp_path) -> None:
    project = tmp_path / "project"
    source = project / "input" / "original.mp4"
    audio = project / "work" / "vad.wav"
    settings = VadSettings(
        merge_speech_gap_seconds=0.25,
        manual_keep_ranges=(TimeRange(start=5.0, end=6.0),),
    )

    report = vad.build_vad_report(
        project_root=project,
        source_video=source,
        audio_source=audio,
        media_info=video_info(source, duration=8.0, fps=30.0),
        settings=settings,
        speech_ranges=[
            TimeRange(start=1.0, end=2.0),
            TimeRange(start=2.1, end=3.0),
        ],
    )

    assert report["speech_ranges"] == [{"start": 1.0, "end": 3.0}]
    assert report["normal_speed_ranges"] == [
        {"start": 1.0, "end": 3.0},
        {"start": 5.0, "end": 6.0},
    ]


def test_build_vad_report_keeps_full_video_when_no_speech_is_detected(tmp_path) -> None:
    project = tmp_path / "project"
    source = project / "input" / "original.mp4"

    report = vad.build_vad_report(
        project_root=project,
        source_video=source,
        audio_source=None,
        media_info=video_info(source, duration=8.0, fps=30.0),
        settings=VadSettings(),
        speech_ranges=[],
    )

    assert report["speech_ranges"] == []
    assert report["normal_speed_ranges"] == [{"start": 0.0, "end": 8.0}]


def test_activity_ranges_from_vad_report_keep_normal_speed_ranges() -> None:
    report = {
        "normal_speed_ranges": [
            {"start": 5.0, "end": 6.0},
            {"start": 1.0, "end": 3.0},
        ]
    }

    assert vad.activity_ranges_from_vad_report(report, duration=8.0) == [
        TimeRange(1.0, 3.0),
        TimeRange(5.0, 6.0),
    ]
    assert vad.activity_ranges_from_vad_report({}, duration=8.0) == [TimeRange(0.0, 8.0)]


def test_read_wav_16k_mono_float32_reads_ffmpeg_wav(tmp_path) -> None:
    audio = tmp_path / "vad.wav"
    with wave.open(str(audio), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x80\x00\x00\x00@\xff\x7f")

    samples = vad.read_wav_16k_mono_float32(audio)

    assert samples.dtype == np.float32
    np.testing.assert_array_equal(samples, [-1.0, 0.0, 0.5, 32767 / 32768])


@pytest.mark.parametrize(
    ("channels", "sample_width", "sample_rate", "message"),
    [(2, 2, 16000, "mono"), (1, 1, 16000, "16-bit"), (1, 2, 8000, "16000 Hz")],
)
def test_read_wav_rejects_incorrect_format(
    tmp_path, channels, sample_width, sample_rate, message
) -> None:
    audio = tmp_path / "vad.wav"
    with wave.open(str(audio), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(sample_width)
        wav.setframerate(sample_rate)
        wav.writeframes(b"\x00" * channels * sample_width)

    with pytest.raises(vad.ValidationError, match=message):
        vad.read_wav_16k_mono_float32(audio)


def test_speech_ranges_from_probabilities_uses_thresholds() -> None:
    class FakeModel:
        def __init__(self) -> None:
            self._probs = iter(())

        def reset_states(self) -> None:
            self._probs = iter([0.8, 0.8, 0.1])

        def __call__(self, chunk) -> float:
            return next(self._probs)

    model = FakeModel()

    ranges = vad.speech_ranges_from_probabilities(
        [0.0] * (vad.VAD_CHUNK_SAMPLES * 3),
        model=model,
        settings=VadSettings(
            threshold=0.5,
            min_speech_duration_ms=1,
            min_silence_duration_ms=0,
            speech_pad_ms=0,
        ),
    )

    assert ranges == [TimeRange(start=0.0, end=1024 / 16000)]
    # Reusing a stateful decoder must not leak the previous input's tail.
    assert (
        vad.speech_ranges_from_probabilities(
            [0.0] * (vad.VAD_CHUNK_SAMPLES * 3),
            model=model,
            settings=VadSettings(
                threshold=0.5,
                min_speech_duration_ms=1,
                min_silence_duration_ms=0,
                speech_pad_ms=0,
            ),
        )
        == ranges
    )


def test_vad_trim_command_uses_vad_activity_ranges(tmp_path, monkeypatch) -> None:
    project = write_basic_project(
        tmp_path / "project",
        trim=TrimSettings(
            detector="vad", vad=VadSettings(manual_keep_ranges=(TimeRange(5.0, 6.0),))
        ),
    )
    patch_probe_media(monkeypatch, trimmer, duration=10.0, fps=30.0)
    monkeypatch.setattr(
        trimmer,
        "load_or_create_vad_report",
        lambda *args, **kwargs: {
            "normal_speed_ranges": [{"start": 0.0, "end": 2.0}],
            "speech_ranges": [{"start": 0.0, "end": 2.0}],
        },
    )

    plan = trimmer.plan_trim(Project.load(project))
    assert list(plan.timeline.segments) == [
        trimmer.TrimSegment(0, 2),
        trimmer.TrimSegment(2, 10, speed=8, mute_audio=True),
    ]
    assert plan.timeline.output_duration == 3.0
    assert plan.timeline.project_point(6) == 2.5


def test_vad_trim_command_preview_does_not_create_vad_report(
    basic_project: BasicProject, monkeypatch
) -> None:
    project = basic_project.root
    patch_probe_media(monkeypatch, trimmer, duration=10.0, fps=30.0)

    with pytest.raises(vad.ProjectError, match="VAD ranges not found or stale"):
        build_trim_command_for_test(project, settings=TrimSettings(detector="vad"))

    assert not (project / "work" / "vad_ranges.json").exists()
    assert not (project / "work" / "vad.wav").exists()


@pytest.mark.parametrize(
    "settings",
    [{"threshold": 2}, {"speech_pad_ms": -1}, {"merge_speech_gap_seconds": float("nan")}],
)
def test_vad_settings_validate_at_construction(settings) -> None:
    with pytest.raises(vad.ValidationError):
        VadSettings(**settings)
