from __future__ import annotations

from collections.abc import Sequence
from importlib import resources
import wave
from pathlib import Path
from typing import Any, Protocol

from .config import VadSettings
from .errors import ProjectError, ValidationError
from .ffmpeg import VideoInfo, ensure_tool, ffmpeg_base_args, run_command
from .project import ProjectPaths, read_json, write_json
from .time_ranges import TimeRange, merge_close_ranges, sort_and_clamp_ranges, union_ranges

VAD_AUDIO_FILE = "vad.wav"
VAD_RANGES_FILE = "vad_ranges.json"
VAD_MODEL_RESOURCE = "silero_vad_16k_op15.onnx"
VAD_SAMPLE_RATE = 16000
VAD_CHUNK_SAMPLES = 512
VAD_CONTEXT_SAMPLES = 64


def build_vad_audio_command(source: Path, output: Path) -> list[str]:
    return [
        *ffmpeg_base_args(overwrite=True),
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        str(VAD_SAMPLE_RATE),
        "-f",
        "wav",
        str(output),
    ]


def extract_vad_audio(source: Path, output: Path) -> Path:
    ensure_tool("ffmpeg")
    output.parent.mkdir(parents=True, exist_ok=True)
    run_command(build_vad_audio_command(source, output))
    return output


def detect_speech_ranges(audio_path: Path, settings: VadSettings) -> list[TimeRange]:
    samples = read_wav_16k_mono_float32(audio_path)
    model = SileroOnnxVadModel()
    return speech_ranges_from_probabilities(samples, model=model, settings=settings)


class SileroOnnxVadModel:
    """The bundled Silero VAD; numpy and onnxruntime load lazily to keep CLI startup fast."""

    def __init__(self) -> None:
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 1
        providers = ["CPUExecutionProvider"]
        available = onnxruntime.get_available_providers()
        self._session = onnxruntime.InferenceSession(
            str(resources.files("vided.data").joinpath(VAD_MODEL_RESOURCE)),
            providers=providers if "CPUExecutionProvider" in available else None,
            sess_options=options,
        )
        self.reset_states()

    def reset_states(self) -> None:
        import numpy as np

        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, VAD_CONTEXT_SAMPLES), dtype=np.float32)

    def __call__(self, chunk) -> float:
        import numpy as np

        if chunk.shape[-1] != VAD_CHUNK_SAMPLES:
            raise ValidationError(f"Expected {VAD_CHUNK_SAMPLES} samples, got {chunk.shape[-1]}")

        chunk = chunk.reshape(1, -1).astype(np.float32, copy=False)
        model_input = np.concatenate([self._context, chunk], axis=1)
        outputs: Sequence[Any] = self._session.run(
            None,
            {
                "input": model_input,
                "state": self._state,
                "sr": np.array(VAD_SAMPLE_RATE, dtype=np.int64),
            },
        )
        output, self._state = outputs
        self._context = model_input[:, -VAD_CONTEXT_SAMPLES:]
        return float(output.reshape(-1)[0])


class VadProbabilityModel(Protocol):
    def reset_states(self) -> None: ...

    def __call__(self, chunk: Any) -> float: ...


def read_wav_16k_mono_float32(audio_path: Path):
    import numpy as np

    with wave.open(str(audio_path), "rb") as audio:
        channels = audio.getnchannels()
        sample_width = audio.getsampwidth()
        sample_rate = audio.getframerate()
        frame_count = audio.getnframes()
        raw = audio.readframes(frame_count)

    if sample_rate != VAD_SAMPLE_RATE:
        raise ValidationError(f"Expected {VAD_SAMPLE_RATE} Hz VAD audio, got {sample_rate}")
    if channels != 1:
        raise ValidationError(f"Expected mono VAD audio, got {channels} channels")
    if sample_width != 2:
        raise ValidationError(f"Expected 16-bit PCM VAD audio, got {sample_width * 8}-bit samples")

    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    samples /= 32768.0
    return samples


def speech_probabilities(samples, model: VadProbabilityModel) -> list[float]:
    sample_count = len(samples)
    if sample_count == 0:
        return []
    model.reset_states()
    speech_probs: list[float] = []
    for start in range(0, sample_count, VAD_CHUNK_SAMPLES):
        chunk = samples[start : start + VAD_CHUNK_SAMPLES]
        if len(chunk) < VAD_CHUNK_SAMPLES:
            chunk = _pad_chunk(chunk, VAD_CHUNK_SAMPLES)
        speech_probs.append(model(chunk))
    return speech_probs


def speech_ranges_from_probabilities(
    samples, *, model: VadProbabilityModel, settings: VadSettings
) -> list[TimeRange]:
    return ranges_from_speech_probabilities(
        speech_probabilities(samples, model), sample_count=len(samples), settings=settings
    )


def ranges_from_speech_probabilities(
    speech_probs: list[float], *, sample_count: int, settings: VadSettings
) -> list[TimeRange]:
    min_speech_samples = VAD_SAMPLE_RATE * settings.min_speech_duration_ms / 1000.0
    min_silence_samples = VAD_SAMPLE_RATE * settings.min_silence_duration_ms / 1000.0
    speech_pad_samples = int(VAD_SAMPLE_RATE * settings.speech_pad_ms / 1000.0)
    negative_threshold = max(settings.threshold - 0.15, 0.01)

    ranges: list[tuple[int, int]] = []
    triggered = False
    speech_start = 0
    pending_end = 0

    for idx, probability in enumerate(speech_probs):
        current_sample = idx * VAD_CHUNK_SAMPLES
        if probability >= settings.threshold:
            if pending_end:
                pending_end = 0
            if not triggered:
                triggered = True
                speech_start = current_sample
            continue

        if probability < negative_threshold and triggered:
            if not pending_end:
                pending_end = current_sample
            if current_sample - pending_end >= min_silence_samples:
                if pending_end - speech_start > min_speech_samples:
                    ranges.append((speech_start, pending_end))
                triggered = False
                pending_end = 0

    if triggered and sample_count - speech_start > min_speech_samples:
        ranges.append((speech_start, sample_count))

    return [
        TimeRange(
            start=max(0.0, (start - speech_pad_samples) / VAD_SAMPLE_RATE),
            end=min(sample_count / VAD_SAMPLE_RATE, (end + speech_pad_samples) / VAD_SAMPLE_RATE),
        )
        for start, end in ranges
        if end > start
    ]


def _pad_chunk(chunk, size: int):
    import numpy as np

    if len(chunk) >= size:
        return chunk
    output = np.zeros(size, dtype=np.float32)
    output[: len(chunk)] = chunk
    return output


def build_vad_report(
    *,
    project_root: Path,
    source_video: Path,
    audio_source: Path | None,
    media_info: VideoInfo,
    settings: VadSettings,
    speech_ranges: list[TimeRange] | tuple[TimeRange, ...],
) -> dict[str, Any]:
    duration = max(0.0, float(media_info.duration))
    raw_speech = sort_and_clamp_ranges(speech_ranges, duration)
    speech = merge_close_ranges(raw_speech, settings.merge_speech_gap_seconds)
    manual_keep = sort_and_clamp_ranges(settings.manual_keep_ranges, duration)
    normal_speed = sort_and_clamp_ranges(union_ranges(speech, manual_keep), duration)
    if duration > 0 and not normal_speed:
        normal_speed = [TimeRange(start=0.0, end=duration)]

    return {
        "schema_version": 1,
        "detector": "vad",
        "source_video": _project_relative(source_video, project_root),
        "audio_source": _project_relative(audio_source, project_root) if audio_source else None,
        "video_duration_seconds": round(duration, 6),
        "settings": settings.detector_settings_dict(),
        "speech_ranges": _ranges_to_dicts(speech),
        "manual_keep_ranges": _ranges_to_dicts(manual_keep),
        "normal_speed_ranges": _ranges_to_dicts(normal_speed),
    }


def load_or_create_vad_report(
    p: ProjectPaths,
    *,
    source: Path,
    media_info: VideoInfo,
    settings: VadSettings,
    allow_detection: bool = True,
) -> dict[str, Any]:
    report_path = p.work_dir / VAD_RANGES_FILE
    if report_path.exists():
        report = read_json(report_path)
        if _report_matches(
            report, root=p.root, source=source, media_info=media_info, settings=settings
        ):
            return report

    if not allow_detection:
        raise ProjectError(
            "VAD ranges not found or stale. Run "
            f"`vided trim {p.root} --detector vad` without --dry-run first."
        )

    report = create_vad_report(p, source=source, media_info=media_info, settings=settings)
    write_json(report_path, report)
    return report


def create_vad_report(
    p: ProjectPaths,
    *,
    source: Path,
    media_info: VideoInfo,
    settings: VadSettings,
) -> dict[str, Any]:
    audio_source: Path | None = None
    speech: list[TimeRange] = []
    if media_info.has_audio:
        audio_source = p.work_dir / VAD_AUDIO_FILE
        extract_vad_audio(source, audio_source)
        speech = detect_speech_ranges(audio_source, settings)

    return build_vad_report(
        project_root=p.root,
        source_video=source,
        audio_source=audio_source,
        media_info=media_info,
        settings=settings,
        speech_ranges=speech,
    )


def activity_ranges_from_vad_report(
    report: dict[str, Any],
    *,
    duration: float,
) -> list[TimeRange]:
    """Normal-speed ranges to keep; a report without speech keeps the whole source."""
    normal_speed = sort_and_clamp_ranges(
        _ranges_from_dicts(report.get("normal_speed_ranges", [])), duration
    )
    if not normal_speed and not report.get("speech_ranges"):
        return [TimeRange(start=0.0, end=duration)]
    return normal_speed


def _ranges_to_dicts(ranges: list[TimeRange] | tuple[TimeRange, ...]) -> list[dict[str, float]]:
    return [item.as_dict() for item in ranges]


def _ranges_from_dicts(raw: Any) -> list[TimeRange]:
    if not isinstance(raw, list):
        return []
    ranges: list[TimeRange] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            ranges.append(TimeRange(start=float(item["start"]), end=float(item["end"])))
        except (KeyError, TypeError, ValueError):
            continue
    return ranges


def _project_relative(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def _report_matches(
    report: dict[str, Any],
    *,
    root: Path,
    source: Path,
    media_info: VideoInfo,
    settings: VadSettings,
) -> bool:
    if report.get("detector") != "vad":
        return False
    if report.get("source_video") != _project_relative(source, root):
        return False
    if abs(float(report.get("video_duration_seconds", -1.0)) - float(media_info.duration)) > 0.001:
        return False
    if report.get("settings") != settings.detector_settings_dict():
        return False
    return report.get("manual_keep_ranges", []) == _ranges_to_dicts(settings.manual_keep_ranges)
