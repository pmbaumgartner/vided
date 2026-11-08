from __future__ import annotations

import wave

import numpy as np
import pytest

from helpers import BasicProject, build_trim_command_for_test, video_info
from vided import vad
from vided.config import TrimSettings, VadSettings
from vided.errors import ValidationError
from vided.time_ranges import SourceRange


def test_build_vad_report_merges_speech_and_manual_keep_ranges(tmp_path) -> None:
    project = tmp_path / "project"
    source = project / "input" / "original.mp4"
    audio = project / "work" / "vad.wav"
    settings = VadSettings(
        merge_gap=0.25,
        manual_keep_ranges=(SourceRange(5.0, 6.0),),
    )

    report = vad.build_vad_report(
        project_root=project,
        source_video=source,
        audio_source=audio,
        media_info=video_info(duration=8.0, fps=30.0),
        settings=settings,
        speech_ranges=[
            SourceRange(1.0, 2.0),
            SourceRange(2.1, 3.0),
        ],
    )

    assert report["speech_ranges"] == [{"source_start": 1.0, "source_end": 3.0}]
    assert report["normal_speed_ranges"] == [
        {"source_start": 1.0, "source_end": 3.0},
        {"source_start": 5.0, "source_end": 6.0},
    ]


def test_build_vad_report_keeps_full_video_when_no_speech_is_detected(tmp_path) -> None:
    project = tmp_path / "project"
    source = project / "input" / "original.mp4"

    report = vad.build_vad_report(
        project_root=project,
        source_video=source,
        audio_source=None,
        media_info=video_info(duration=8.0, fps=30.0),
        settings=VadSettings(),
        speech_ranges=[],
    )

    assert report["speech_ranges"] == []
    assert report["normal_speed_ranges"] == [{"source_start": 0.0, "source_end": 8.0}]


def test_activity_ranges_from_vad_report_keep_normal_speed_ranges() -> None:
    report = {
        "normal_speed_ranges": [
            {"source_start": 5.0, "source_end": 6.0},
            {"source_start": 1.0, "source_end": 3.0},
        ]
    }

    assert vad.activity_ranges_from_vad_report(report, duration=8.0) == [
        SourceRange(1.0, 3.0),
        SourceRange(5.0, 6.0),
    ]
    assert vad.activity_ranges_from_vad_report({}, duration=8.0) == [SourceRange(0.0, 8.0)]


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
            min_speech=0.001,
            min_silence=0,
            speech_pad=0,
        ),
    )

    assert ranges == [SourceRange(0.0, 1024 / 16000)]
    # Reusing a stateful decoder must not leak the previous input's tail.
    assert (
        vad.speech_ranges_from_probabilities(
            [0.0] * (vad.VAD_CHUNK_SAMPLES * 3),
            model=model,
            settings=VadSettings(
                threshold=0.5,
                min_speech=0.001,
                min_silence=0,
                speech_pad=0,
            ),
        )
        == ranges
    )


def test_vad_trim_command_preview_does_not_create_vad_report(
    basic_project: BasicProject, media_commands
) -> None:
    project = basic_project.root

    with pytest.raises(ValidationError, match="VAD ranges not found or stale"):
        build_trim_command_for_test(project, settings=TrimSettings(detector="vad"))

    assert not (project / "work" / "vad_ranges.json").exists()
    assert not (project / "work" / "vad.wav").exists()


@pytest.mark.parametrize(
    "settings",
    [{"threshold": 2}, {"speech_pad": -1}, {"merge_gap": float("nan")}],
)
def test_vad_settings_validate_at_construction(settings) -> None:
    with pytest.raises(vad.ValidationError):
        VadSettings(**settings)
