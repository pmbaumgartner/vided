from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Literal

from .config import EncodeSettings
from .errors import ValidationError
from .ffmpeg import VideoInfo, ensure_tool, ffmpeg_seconds, run_command

CompressionMode = Literal["off", "smart"]
CompressionPriority = Literal["compatibility", "size"]

_DEFAULT_MAX_FPS = 30.0
_MAX_AUDIO_BIT_RATE = 96_000
_MIN_SAVINGS_RATIO = 0.95


@dataclass(frozen=True)
class SampleWindow:
    """A span of fully filtered output time."""

    start: float
    duration: float


@dataclass(frozen=True)
class SizeEstimate:
    """Extrapolate a full output size from samples of its retained duration."""

    sample_duration: float
    full_duration: float
    sample_size_bytes: int | None = None

    @property
    def estimated_full_size_bytes(self) -> int | None:
        measured = min(self.sample_duration, self.full_duration)
        if self.sample_size_bytes is None or measured <= 0:
            return None
        return round(self.sample_size_bytes * (self.full_duration / measured))


def format_size(size_bytes: int | None) -> str:
    if size_bytes is None:
        return "unknown"
    units = ["B", "KiB", "MiB", "GiB"]
    value = float(size_bytes)
    unit = units[0]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            break
        value /= 1024
    if unit == "B":
        return f"{int(value)} {unit}"
    return f"{value:.1f} {unit}"


@dataclass(frozen=True)
class CompressionCandidate:
    name: str
    video_codec: str
    crf: int
    preset: str
    audio_bitrate: str
    audio_codec: str = "aac"
    pixel_format: str = "yuv420p"
    video_tag: str | None = None
    max_fps: float | None = None

    def apply(self, settings: EncodeSettings) -> EncodeSettings:
        """Replace every encode choice, including an inherited tag or FPS cap."""
        return replace(
            settings,
            video_codec=self.video_codec,
            crf=self.crf,
            preset=self.preset,
            pixel_format=self.pixel_format,
            audio_codec=self.audio_codec,
            audio_bitrate=self.audio_bitrate,
            video_tag=self.video_tag,
            max_fps=self.max_fps,
        )


@dataclass(frozen=True)
class CompressionDecision:
    priority: CompressionPriority
    candidate: CompressionCandidate
    reference_size_bytes: int | None
    source_fps: float | None
    output_fps: float | None
    source_audio_bit_rate: int | None
    estimate: SizeEstimate | None = None


SampleCommandFactory = Callable[[CompressionCandidate, Path, SampleWindow], list[str]]


def choose_smart_compression(
    reference: Path,
    media_info: VideoInfo,
    settings: EncodeSettings,
    *,
    sample_command: SampleCommandFactory,
    priority: CompressionPriority = "compatibility",
    max_fps: float | None = None,
    full_duration: float | None = None,
    sample_dir: Path | None = None,
    sample_label: str = "smart",
    dry_run: bool = False,
) -> CompressionDecision:
    reference_size = _reference_size(reference, media_info)
    candidates = smart_compression_candidates(
        media_info,
        settings,
        priority=priority,
        max_fps=max_fps,
    )
    if dry_run:
        candidate = candidates[0]
        return CompressionDecision(
            priority=priority,
            candidate=candidate,
            reference_size_bytes=reference_size,
            source_fps=media_info.fps,
            output_fps=candidate.max_fps,
            source_audio_bit_rate=media_info.audio_bit_rate,
            estimate=None,
        )

    if sample_dir is None:
        sample_dir = reference.parent
    sample_dir.mkdir(parents=True, exist_ok=True)
    ensure_tool("ffmpeg")

    duration = full_duration if full_duration is not None else media_info.duration
    windows = sample_windows(duration)

    decisions: list[CompressionDecision] = []
    for candidate in candidates:
        estimate = sample_candidate(
            candidate,
            sample_command=sample_command,
            windows=windows,
            full_duration=duration,
            sample_dir=sample_dir,
            sample_label=sample_label,
        )
        decisions.append(
            CompressionDecision(
                priority=priority,
                candidate=candidate,
                reference_size_bytes=reference_size,
                source_fps=media_info.fps,
                output_fps=candidate.max_fps,
                source_audio_bit_rate=media_info.audio_bit_rate,
                estimate=estimate,
            )
        )

    viable = [
        decision
        for decision in decisions
        if _beats_reference(
            decision.estimate.estimated_full_size_bytes if decision.estimate else None,
            reference_size,
        )
    ]
    if viable:
        return min(
            viable,
            key=lambda decision: decision.estimate.estimated_full_size_bytes or 0,
        )

    best = min(
        decisions,
        key=lambda decision: (
            decision.estimate.estimated_full_size_bytes
            if decision.estimate and decision.estimate.estimated_full_size_bytes is not None
            else float("inf")
        ),
    )
    estimated = best.estimate.estimated_full_size_bytes if best.estimate else None
    raise ValidationError(
        "smart compression could not find a meaningfully smaller output from samples "
        f"(best estimate {format_size(estimated)} vs source {format_size(reference_size)}). "
        "Try --compression-priority size or lower --max-fps."
    )


def smart_compression_candidates(
    media_info: VideoInfo,
    settings: EncodeSettings,
    *,
    priority: CompressionPriority,
    max_fps: float | None,
) -> list[CompressionCandidate]:
    audio_bitrate = smart_audio_bitrate(media_info, settings)
    fps_cap = smart_fps_cap(media_info, max_fps=max_fps)
    h264_balanced = CompressionCandidate(
        name="smart-h264-balanced",
        video_codec="libx264",
        crf=23,
        preset="slow",
        audio_bitrate=audio_bitrate,
        max_fps=fps_cap,
    )
    h264_small = CompressionCandidate(
        name="smart-h264-small",
        video_codec="libx264",
        crf=26,
        preset="slow",
        audio_bitrate=audio_bitrate,
        max_fps=fps_cap,
    )
    if priority == "compatibility":
        return [h264_balanced, h264_small]

    return [
        h264_small,
        CompressionCandidate(
            name="smart-hevc-balanced",
            video_codec="libx265",
            crf=28,
            preset="medium",
            audio_bitrate=audio_bitrate,
            video_tag="hvc1",
            max_fps=fps_cap,
        ),
        CompressionCandidate(
            name="smart-hevc-small",
            video_codec="libx265",
            crf=30,
            preset="medium",
            audio_bitrate=audio_bitrate,
            video_tag="hvc1",
            max_fps=fps_cap,
        ),
    ]


def smart_fps_cap(media_info: VideoInfo, *, max_fps: float | None) -> float | None:
    try:
        cap = _DEFAULT_MAX_FPS if max_fps is None else float(max_fps)
    except (TypeError, ValueError) as exc:
        raise ValidationError("max fps must be a number") from exc
    if not math.isfinite(cap) or cap <= 0:
        raise ValidationError("max fps must be greater than 0")
    if media_info.fps is None or media_info.fps <= cap + 0.01:
        return None
    return cap


def smart_audio_bitrate(media_info: VideoInfo, settings: EncodeSettings) -> str:
    if media_info.audio_bit_rate is not None and media_info.audio_bit_rate > 0:
        return _bitrate_arg(min(media_info.audio_bit_rate, _MAX_AUDIO_BIT_RATE))
    parsed = _parse_bitrate_arg(settings.audio_bitrate)
    if parsed is not None:
        return _bitrate_arg(min(parsed, _MAX_AUDIO_BIT_RATE))
    return _bitrate_arg(_MAX_AUDIO_BIT_RATE)


def sample_windows(duration: float) -> list[SampleWindow]:
    if duration <= 0:
        return [SampleWindow(start=0.0, duration=15.0)]
    if duration <= 90.0:
        return [SampleWindow(start=0.0, duration=min(15.0, duration))]

    window_duration = min(10.0, duration)
    starts: list[float] = []
    for ratio in [0.10, 0.50, 0.85]:
        center = duration * ratio
        start = max(0.0, min(center - (window_duration / 2.0), duration - window_duration))
        if not any(abs(start - existing) < 0.001 for existing in starts):
            starts.append(start)
    return [SampleWindow(start=start, duration=window_duration) for start in starts]


def sample_candidate(
    candidate: CompressionCandidate,
    *,
    sample_command: SampleCommandFactory,
    windows: list[SampleWindow],
    full_duration: float,
    sample_dir: Path,
    sample_label: str,
) -> SizeEstimate:
    sample_size = 0
    sample_duration = 0.0
    written: list[Path] = []
    try:
        for index, window in enumerate(windows, start=1):
            output = sample_dir / f"{sample_label}-{candidate.name}-{index}.mp4"
            written.append(output)
            cmd = sample_command(candidate, output, window)
            run_command(cmd)
            if output.exists():
                sample_size += output.stat().st_size
            sample_duration += window.duration
    finally:
        for output in written:
            try:
                output.unlink()
            except OSError:
                pass

    return SizeEstimate(sample_duration, full_duration, sample_size)


def format_compression_decision(decision: CompressionDecision) -> str:
    lines = [
        "Compression: smart",
        f"Strategy: {_format_strategy(decision)}",
    ]
    if decision.estimate is not None:
        lines.append(
            "Sample estimate: "
            f"{format_size(decision.estimate.estimated_full_size_bytes)} "
            f"from {format_size(decision.reference_size_bytes)} source"
        )
    return "\n".join(lines)


def format_compression_result(path: Path, decision: CompressionDecision) -> str | None:
    if not path.exists() or decision.reference_size_bytes is None:
        return None
    output_size = path.stat().st_size
    if decision.reference_size_bytes <= 0:
        return f"Final size: {format_size(output_size)}"
    saved = max(0.0, 1.0 - (output_size / decision.reference_size_bytes))
    return f"Final size: {format_size(output_size)}, saved {saved:.0%}"


def _reference_size(reference: Path, media_info: VideoInfo) -> int | None:
    if reference.exists():
        return reference.stat().st_size
    return media_info.file_size_bytes


def _beats_reference(estimated_size: int | None, reference_size: int | None) -> bool:
    if estimated_size is None or reference_size is None or reference_size <= 0:
        return False
    return estimated_size <= round(reference_size * _MIN_SAVINGS_RATIO)


def _bitrate_arg(bits_per_second: int) -> str:
    return f"{max(1, round(bits_per_second / 1000))}k"


def _parse_bitrate_arg(value: str) -> int | None:
    stripped = value.strip().lower()
    if not stripped:
        return None
    multiplier = 1
    if stripped.endswith("k"):
        multiplier = 1000
        stripped = stripped[:-1]
    elif stripped.endswith("m"):
        multiplier = 1_000_000
        stripped = stripped[:-1]
    try:
        return round(float(stripped) * multiplier)
    except (ValueError, OverflowError):
        return None


def _format_strategy(decision: CompressionDecision) -> str:
    parts = [
        decision.candidate.video_codec,
        f"CRF {decision.candidate.crf}",
    ]
    if decision.source_fps is not None and decision.output_fps is not None:
        parts.append(
            f"{ffmpeg_seconds(decision.source_fps)}fps -> {ffmpeg_seconds(decision.output_fps)}fps"
        )
    elif decision.source_fps is not None:
        parts.append(f"{ffmpeg_seconds(decision.source_fps)}fps")

    if decision.source_audio_bit_rate is not None:
        parts.append(
            f"audio {_bitrate_arg(decision.source_audio_bit_rate)} -> "
            f"{decision.candidate.audio_bitrate}"
        )
    else:
        parts.append(f"audio {decision.candidate.audio_bitrate}")
    return ", ".join(parts)
