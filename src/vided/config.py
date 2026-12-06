"""The typed project.json tree: dataclass defaults, one parser, one serializer."""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from math import isfinite
from pathlib import Path
from types import NoneType, UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin, get_type_hints

from .audio_presets import AudioPresetName
from .documents import check_fields
from .errors import ValidationError
from .ffmpeg import MediaInfo
from .time_ranges import (
    SECONDS,
    SECONDS_PAIR,
    Seconds,
    SecondsPair,
    SourceRange,
    parse_seconds,
    parse_seconds_pair,
)
from .trim_timeline import TrimTimeline

Detector = Literal["loudness", "vad"]
TrimMode = Literal["hybrid", "speed", "cut", "keep"]
Corner = Literal["top-left", "top-right", "bottom-left", "bottom-right"]
Theme = Literal["dark", "light"]


def _threshold_level(value: float | str) -> float:
    raw = str(value).strip()
    try:
        if raw.endswith("%"):
            threshold = float(raw[:-1]) / 100.0
        elif raw.endswith("dB"):
            threshold = 10 ** (float(raw[:-2]) / 20.0)
        else:
            threshold = float(raw)
    except (ValueError, OverflowError) as exc:
        raise ValidationError(f"invalid loudness threshold: {value!r}") from exc
    if not 0 <= threshold <= 1:
        raise ValidationError(f"loudness threshold must be between 0 and 1: {value}")
    return threshold


def _require_non_negative(settings: object, names: tuple[str, ...], label: str) -> None:
    for name in names:
        value = getattr(settings, name)
        if not (isfinite(value) and value >= 0):
            raise ValidationError(f"{label} {name} must be finite and non-negative")


@dataclass(frozen=True)
class SpeedIndicatorSettings:
    enabled: bool = False
    corner: Corner = "top-right"
    theme: Theme = "dark"
    min_duration: Seconds = 1.0

    def __post_init__(self) -> None:
        _require_non_negative(self, ("min_duration",), "speed indicator")


@dataclass(frozen=True)
class LoudnessSettings:
    """The loudness detector keeps sound at or above `threshold`, padded and smoothed.

    `threshold` keeps its written form (0.04, "4%", or "-28dB"); `level` is its value.
    """

    threshold: float | str = 0.04
    margin: SecondsPair = (0.2, 0.2)
    smooth: SecondsPair = (0.2, 0.1)

    def __post_init__(self) -> None:
        _threshold_level(self.threshold)
        if not all(isfinite(value) for value in (*self.margin, *self.smooth)):
            raise ValidationError("loudness margin and smooth must be finite")
        if min(self.smooth) < 0:
            raise ValidationError("loudness smooth must be non-negative")

    @property
    def level(self) -> float:
        return _threshold_level(self.threshold)


@dataclass(frozen=True)
class VadSettings:
    threshold: float = 0.5
    min_speech: Seconds = 0.25
    min_silence: Seconds = 0.3
    speech_pad: Seconds = 0.15
    merge_gap: Seconds = 0.25
    manual_keep_ranges: tuple[SourceRange, ...] = ()

    def __post_init__(self) -> None:
        if not 0 <= self.threshold <= 1:
            raise ValidationError("vad threshold must be between 0 and 1")
        _require_non_negative(self, ("min_speech", "min_silence", "speech_pad", "merge_gap"), "vad")

    def as_dict(self) -> dict[str, Any]:
        return _plain(self)


@dataclass(frozen=True)
class TrimSettings:
    detector: Detector = "loudness"
    mode: TrimMode = "hybrid"
    long_gap: Seconds = 1.5
    gap_speed: float = 8.0
    mute_gaps: bool = True
    loudness: LoudnessSettings = LoudnessSettings()
    vad: VadSettings = VadSettings()
    speed_indicator: SpeedIndicatorSettings = SpeedIndicatorSettings()

    def __post_init__(self) -> None:
        _require_non_negative(self, ("long_gap",), "trim")
        if not (isfinite(self.gap_speed) and self.gap_speed > 0):
            raise ValidationError("gap speed must be finite and greater than 0")


@dataclass(frozen=True)
class EncodeSettings:
    """ffmpeg encoders and their options; "copy" audio stays untouched when it can."""

    video_encoder: str = "libx264"
    crf: int = 16
    preset: str = "medium"
    pixel_format: str = "yuv420p"
    audio_encoder: str = "copy"
    audio_bitrate: str = "192k"
    video_tag: str | None = None


@dataclass(frozen=True)
class FrameSettings:
    interval: Seconds = 1.0
    thumbnail_width: int = 640

    def __post_init__(self) -> None:
        if not isfinite(self.interval) or self.interval <= 0:
            raise ValidationError("frame interval must be greater than 0 and finite")
        if self.thumbnail_width <= 0:
            raise ValidationError("thumbnail_width must be greater than 0")


@dataclass(frozen=True)
class AudioSettings:
    preset: AudioPresetName = "none"


@dataclass(frozen=True, kw_only=True)
class ProjectConfig:
    schema_version: Literal[1] = 1
    original_path: Path
    media_info: MediaInfo
    trim: TrimSettings = TrimSettings()
    frames: FrameSettings = FrameSettings()
    encoding: EncodeSettings = EncodeSettings()
    audio: AudioSettings = AudioSettings()
    trim_timeline: TrimTimeline | None = None

    def __post_init__(self) -> None:
        if self.media_info.width <= 0 or self.media_info.height <= 0:
            raise ValidationError("media_info needs positive width and height")

    def as_dict(self) -> dict[str, Any]:
        return _plain(self)


def parse_project_config(raw: Any) -> ProjectConfig:
    """Validate a whole project.json; missing fields take the dataclass defaults."""
    return _parse(ProjectConfig, raw, "")


def _parse(kind: Any, raw: Any, context: str) -> Any:
    label = f"project.json {context}".strip()
    origin, args = get_origin(kind), get_args(kind)
    if origin is Annotated:
        try:
            if SECONDS in args[1:]:
                return parse_seconds(raw)
            if SECONDS_PAIR in args[1:]:
                return parse_seconds_pair(raw, allow_negative=True)
        except ValidationError as exc:
            raise ValidationError(f"{label}: {exc}") from exc
        return _parse(args[0], raw, context)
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
        values = check_fields(raw, {item.name for item in fields(kind) if item.init}, label)
        hints = get_type_hints(kind, include_extras=True)
        values = {
            name: _parse(hints[name], value, f"{context}.{name}".lstrip("."))
            for name, value in values.items()
        }
        try:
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


def _plain(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _plain(getattr(value, item.name)) for item in fields(value) if item.init}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value
