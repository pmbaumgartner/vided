"""The typed project.json tree: dataclass defaults, one parser, one serializer."""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from math import isfinite
from pathlib import Path
from types import NoneType, UnionType
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

from .audio_presets import AudioPresetName
from .errors import ValidationError
from .ffmpeg import VideoInfo
from .time_ranges import TimeRange
from .trim_timeline import TrimTimeline, parse_trim_timeline

Detector = Literal["audio", "vad"]
TrimMode = Literal["hybrid", "speed", "cut", "keep"]
SpeedIndicatorCorner = Literal["top-left", "top-right", "bottom-left", "bottom-right"]
SpeedIndicatorStyle = Literal["dark", "light"]


def _number(value: str) -> float:
    try:
        parsed = float(value)
    except (ValueError, OverflowError) as exc:
        raise ValidationError(f"invalid numeric trim setting: {value!r}") from exc
    if not isfinite(parsed):
        raise ValidationError("numeric trim settings must be finite")
    return parsed


def _seconds(value: str) -> float:
    raw = value.strip().lower()
    if raw.endswith("ms"):
        return _number(raw[:-2]) / 1000.0
    for suffix in ("seconds", "second", "secs", "sec", "s"):
        if raw.endswith(suffix):
            return _number(raw[: -len(suffix)])
    return _number(raw)


def _lengths(value: str, name: str) -> tuple[float, float]:
    """One length for both sides, or two comma-separated lengths."""
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if len(parts) not in (1, 2):
        raise ValidationError(f"{name} must be one or two comma-separated lengths")
    return _seconds(parts[0]), _seconds(parts[-1])


def _threshold(value: float | str) -> float:
    raw = str(value).strip()
    if raw.endswith("%"):
        threshold = _number(raw[:-1]) / 100.0
    elif raw.endswith("dB"):
        decibels = _number(raw[:-2])
        if decibels > 0:
            raise ValidationError(f"threshold must be between 0 and 1: {value}")
        threshold = 10 ** (decibels / 20.0)
    else:
        threshold = _number(raw)
    if not 0 <= threshold <= 1:
        raise ValidationError(f"threshold must be between 0 and 1: {value}")
    return threshold


@dataclass(frozen=True)
class SpeedIndicatorSettings:
    enabled: bool = False
    corner: SpeedIndicatorCorner = "top-right"
    style: SpeedIndicatorStyle = "dark"
    min_display_seconds: float = 1.0

    def __post_init__(self) -> None:
        if not self.min_display_seconds >= 0:
            raise ValidationError("speed indicator minimum display seconds must be non-negative")


@dataclass(frozen=True)
class VadSettings:
    threshold: float = 0.5
    min_speech_duration_ms: int = 250
    min_silence_duration_ms: int = 300
    speech_pad_ms: int = 150
    merge_speech_gap_seconds: float = 0.25
    manual_keep_ranges: tuple[TimeRange, ...] = ()

    def __post_init__(self) -> None:
        if not 0 <= self.threshold <= 1:
            raise ValidationError("vad threshold must be between 0 and 1")
        for name in ("min_speech_duration_ms", "min_silence_duration_ms", "speech_pad_ms"):
            if getattr(self, name) < 0:
                label = name.removesuffix("_ms").replace("_", " ")
                raise ValidationError(f"vad {label} must be greater than or equal to 0")
        if not (isfinite(self.merge_speech_gap_seconds) and self.merge_speech_gap_seconds >= 0):
            raise ValidationError("vad merge speech gap must be greater than or equal to 0")

    def detector_settings_dict(self) -> dict[str, float | int]:
        return {
            "threshold": self.threshold,
            "min_speech_duration_ms": self.min_speech_duration_ms,
            "min_silence_duration_ms": self.min_silence_duration_ms,
            "speech_pad_ms": self.speech_pad_ms,
            "merge_speech_gap_seconds": self.merge_speech_gap_seconds,
        }


@dataclass(frozen=True)
class TrimSettings:
    """Margin, smooth and threshold keep their written form; parsed values are derived."""

    detector: Detector = "audio"
    mode: TrimMode = "hybrid"
    margin: str = "0.2s"
    smooth: str = "0.2s,0.1s"
    audio_threshold: float | str = 0.04
    long_silence_min_seconds: float = 1.5
    silent_speed: float = 8.0
    mute_silent_audio: bool = True
    speed_indicator: SpeedIndicatorSettings = SpeedIndicatorSettings()
    vad: VadSettings = VadSettings()
    margin_seconds: tuple[float, float] = field(init=False, repr=False, compare=False)
    smooth_seconds: tuple[float, float] = field(init=False, repr=False, compare=False)
    audio_threshold_level: float = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "margin_seconds", _lengths(self.margin, "margin"))
        object.__setattr__(self, "smooth_seconds", _lengths(self.smooth, "smooth"))
        object.__setattr__(self, "audio_threshold_level", _threshold(self.audio_threshold))
        if not (isfinite(self.silent_speed) and self.silent_speed > 0):
            raise ValidationError("silent speed must be finite and greater than 0")


@dataclass(frozen=True)
class EncodeSettings:
    video_codec: str = "libx264"
    crf: int = 16
    preset: str = "medium"
    pixel_format: str = "yuv420p"
    audio_codec: str = "copy"
    audio_bitrate: str = "192k"
    video_tag: str | None = None
    max_fps: float | None = None

    def __post_init__(self) -> None:
        if self.max_fps is not None and not (isfinite(self.max_fps) and self.max_fps > 0):
            raise ValidationError("max fps must be greater than 0")


@dataclass(frozen=True)
class FrameSettings:
    interval_seconds: float = 1.0
    thumbnail_width: int = 640

    def __post_init__(self) -> None:
        if not isfinite(self.interval_seconds) or self.interval_seconds <= 0:
            raise ValidationError("interval_seconds must be greater than 0 and finite")
        if self.thumbnail_width <= 0:
            raise ValidationError("thumbnail_width must be greater than 0")


@dataclass(frozen=True)
class AudioSettings:
    preset: AudioPresetName = "none"


@dataclass(frozen=True, kw_only=True)
class ProjectConfig:
    schema_version: Literal[1] = 1
    original_path: Path
    video: VideoInfo
    trim: TrimSettings = TrimSettings()
    frames: FrameSettings = FrameSettings()
    render: EncodeSettings = EncodeSettings()
    audio: AudioSettings = AudioSettings()
    trim_timeline: TrimTimeline | None = None

    def __post_init__(self) -> None:
        if self.video.width <= 0 or self.video.height <= 0:
            raise ValidationError("video needs positive width and height")


def parse_project_config(raw: Any) -> ProjectConfig:
    """Validate a whole project.json; missing fields take the dataclass defaults."""
    return _parse(ProjectConfig, raw, "")


def project_config_dict(config: ProjectConfig) -> dict[str, Any]:
    return _plain(config)


def _parse(kind: Any, raw: Any, context: str) -> Any:
    label = f"project.json {context}".strip()
    origin, args = get_origin(kind), get_args(kind)
    if origin in (Union, UnionType):
        if raw is None and NoneType in args:
            return None
        errors = []
        for member in args:
            try:
                return _parse(member, raw, context)
            except ValidationError as exc:
                errors.append(exc)
        raise errors[0]
    if origin is Literal:
        if raw in args and type(raw) is type(args[0]):
            return raw
        raise ValidationError(f"{label} must be one of: {', '.join(map(str, args))}")
    if is_dataclass(kind):
        values = _object(raw, {item.name for item in fields(kind) if item.init}, label)
        if kind is not TrimTimeline:
            hints = get_type_hints(kind)
            values = {
                name: _parse(hints[name], value, f"{context}.{name}".lstrip("."))
                for name, value in values.items()
            }
        try:
            if kind is TrimTimeline:
                return parse_trim_timeline(values.get("segments"))
            return kind(**values)
        except (TypeError, ValidationError) as exc:
            raise ValidationError(f"invalid {label}: {exc}") from exc
    if origin is tuple and isinstance(raw, list):
        return tuple(_parse(args[0], item, f"{context}[{i}]") for i, item in enumerate(raw))
    if kind is float and type(raw) in (int, float) and isfinite(raw):
        return float(raw)
    if kind is Path and type(raw) is str:
        return Path(raw)
    if type(raw) is kind:
        return raw
    raise ValidationError(f"invalid {label}: {raw!r}")


def _object(raw: Any, names: set[str], label: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValidationError(f"{label} must be an object")
    if unknown := raw.keys() - names:
        raise ValidationError(f"{label} has unknown fields: {', '.join(sorted(unknown))}")
    return raw


def _plain(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _plain(getattr(value, item.name)) for item in fields(value) if item.init}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value
