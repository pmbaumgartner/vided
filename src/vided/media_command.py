"""The one ffmpeg command behind every trim and render encode.

Inputs are numbered in order: source, speed badge, overlay images, chapter metadata.
Video runs trim → redactions → overlays → smart compression's fps cap; audio runs
trim → audio preset.
Untouched video is stream-copied unless encoding is forced. Audio uses the configured
encoder ("copy" by default); audio that must be re-encoded uses AAC when that encoder is "copy".
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .compression import SampleWindow
from .config import EncodeSettings
from .errors import ValidationError
from .ffmpeg import MediaInfo, ffmpeg_base_args, ffmpeg_decimal, ffmpeg_number, ffmpeg_output_args
from .filtergraph import build_final_filtergraph
from .overlays import Overlay
from .redactions import ResolvedRedaction
from .speed_indicator import SpeedBadge
from .trim_timeline import TrimTimeline


def video_encode_args(settings: EncodeSettings) -> list[str]:
    args = ["-c:v", settings.video_encoder]
    if settings.video_encoder in {"libx264", "libx265", "libsvtav1"}:
        args.extend(["-crf", str(settings.crf), "-preset", settings.preset])
    if settings.pixel_format:
        args.extend(["-pix_fmt", settings.pixel_format])
    if settings.video_tag:
        args.extend(["-tag:v", settings.video_tag])
    return args


def audio_encode_args(settings: EncodeSettings, *, reencode: bool) -> list[str]:
    """The configured audio encoder; re-encoded audio cannot be copied, so it falls back to AAC."""
    encoder = "aac" if reencode and settings.audio_encoder == "copy" else settings.audio_encoder
    if encoder == "copy":
        return ["-c:a", "copy"]
    return ["-c:a", encoder, "-b:a", settings.audio_bitrate]


@dataclass(frozen=True)
class MediaSpec:
    """What one encode reads and changes, before encode settings are chosen."""

    source: Path
    media_info: MediaInfo
    timeline: TrimTimeline | None = None
    speed_badge: SpeedBadge | None = None
    redactions: tuple[ResolvedRedaction, ...] = ()
    overlays: tuple[tuple[Overlay, Path], ...] = ()
    audio_filter: str | None = None
    force_video_encode: bool = False

    @property
    def output_duration(self) -> float:
        return self.media_info.duration if self.timeline is None else self.timeline.output_duration


@dataclass(frozen=True)
class MediaGraph:
    """Numbered inputs, the filtergraph, and how each output stream is produced."""

    encoding: EncodeSettings
    inputs: tuple[tuple[str, ...], ...]
    filtergraph: str | None
    video_map: str
    audio_map: str | None
    copy_video: bool
    reencode_audio: bool
    shortest: bool
    chapters_input: int | None = None

    def command(self, output: Path, *, window: SampleWindow | None = None) -> list[str]:
        command = ffmpeg_base_args(overwrite=True)
        for item in self.inputs:
            command.extend(item)
        if self.filtergraph is not None:
            command.extend(["-filter_complex", self.filtergraph])
        command.extend(["-map", self.video_map])
        command.extend(["-c:v", "copy"] if self.copy_video else video_encode_args(self.encoding))
        if self.audio_map is not None:
            command.extend(["-map", self.audio_map])
            command.extend(audio_encode_args(self.encoding, reencode=self.reencode_audio))
        if window is not None:
            if window.start:
                command.extend(["-ss", ffmpeg_decimal(window.start)])
            command.extend(["-t", ffmpeg_decimal(window.duration)])
        if self.shortest:
            command.append("-shortest")
        return [*command, *ffmpeg_output_args(output, chapters_input=self.chapters_input)]


def build_media_graph(
    spec: MediaSpec,
    encoding: EncodeSettings,
    *,
    fps_cap: float | None = None,
    chapters: Path | None = None,
) -> MediaGraph:
    inputs: list[tuple[str, ...]] = [("-i", str(spec.source))]
    chains: list[str] = []
    video = "0:v"
    audio = "0:a" if spec.media_info.has_audio else None
    if spec.timeline is not None:
        if any(segment.source_end > spec.media_info.duration for segment in spec.timeline.segments):
            raise ValidationError("trim segment exceeds source duration")
        badge_input = len(inputs)
        if spec.speed_badge is not None:
            inputs.append(_looped(spec.speed_badge.path))
        chains.append(
            _trim_graph(
                spec.timeline,
                has_audio=audio is not None,
                badge=spec.speed_badge,
                badge_input=badge_input,
            )
        )
        video, audio = "trimv", "trima" if audio is not None else None
    if spec.redactions or spec.overlays:
        first_overlay_input = len(inputs)
        inputs.extend(_looped(path) for _, path in spec.overlays)
        chains.append(
            build_final_filtergraph(
                list(spec.redactions),
                overlays=[overlay for overlay, _ in spec.overlays],
                input_label=video,
                output_label="vout",
                first_overlay_input=first_overlay_input,
            )
        )
        video = "vout"
    if fps_cap is not None:
        chains.append(f"[{video}]fps=fps={ffmpeg_decimal(fps_cap)}[voutfps]")
        video = "voutfps"
    if spec.audio_filter is not None and audio is not None:
        chains.append(f"[{audio}]{spec.audio_filter}[aout]")
        audio = "aout"
    chapters_input = None
    if chapters is not None:
        chapters_input = len(inputs)
        inputs.append(("-f", "ffmetadata", "-i", str(chapters)))
    return MediaGraph(
        encoding=encoding,
        inputs=tuple(inputs),
        filtergraph=";\n".join(chains) if chains else None,
        video_map="0:v:0" if video == "0:v" else f"[{video}]",
        audio_map=None if audio is None else "0:a:0" if audio == "0:a" else f"[{audio}]",
        copy_video=video == "0:v" and not spec.force_video_encode,
        reencode_audio=audio != "0:a",
        shortest=spec.timeline is not None,
        chapters_input=chapters_input,
    )


def _looped(image: Path) -> tuple[str, ...]:
    return ("-loop", "1", "-i", str(image))


def _trim_graph(
    timeline: TrimTimeline, *, has_audio: bool, badge: SpeedBadge | None, badge_input: int
) -> str:
    """Cut and retime each retained segment, then concatenate them as [trimv] and [trima]."""
    parts: list[str] = []
    concat: list[str] = []
    for index, segment in enumerate(timeline.segments):
        bounds = (
            f"start={ffmpeg_number(segment.source_start)}:end={ffmpeg_number(segment.source_end)}"
        )
        retimed = f"[0:v]trim={bounds},setpts=(PTS-STARTPTS)/{ffmpeg_number(segment.speed)}"
        if badge is not None and badge.shows_on(segment):
            parts.append(f"{retimed}[v{index}base]")
            parts.append(
                f"[v{index}base][{badge_input}:v]overlay={badge.position}:"
                f"shortest=1:eof_action=repeat:repeatlast=1[v{index}]"
            )
        else:
            parts.append(f"{retimed}[v{index}]")
        concat.append(f"[v{index}]")
        if has_audio:
            filters = [f"atrim={bounds}", "asetpts=PTS-STARTPTS", *_atempo(segment.speed)]
            if segment.mute_audio:
                filters.append("volume=0")
            parts.append(f"[0:a]{','.join(filters)}[a{index}]")
            concat.append(f"[a{index}]")
    outputs = "[trimv][trima]" if has_audio else "[trimv]"
    count = len(timeline.segments)
    parts.append(f"{''.join(concat)}concat=n={count}:v=1:a={int(has_audio)}{outputs}")
    return ";".join(parts)


def _atempo(speed: float) -> list[str]:
    """atempo accepts factors from 0.5 to 2, so larger changes chain several."""
    if speed == 1.0:
        return []
    factors: list[float] = []
    while speed > 2.0:
        factors.append(2.0)
        speed /= 2.0
    while speed < 0.5:
        factors.append(0.5)
        speed /= 0.5
    factors.append(speed)
    return [f"atempo={ffmpeg_number(factor)}" for factor in factors]
