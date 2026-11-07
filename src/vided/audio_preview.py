from __future__ import annotations

import math
from pathlib import Path

from .audio_presets import AudioPresetName, get_audio_preset
from .compression import SampleWindow
from .encoding import MediaResult, media_candidate, publish_media, validate_completed_media
from .errors import ValidationError, already_exists, warn
from .ffmpeg import (
    ensure_tool,
    ffmpeg_base_args,
    ffmpeg_decimal,
    ffmpeg_input_args,
    ffmpeg_output_args,
    probe_media,
    run_command,
)
from .media_command import audio_encode_args
from .project import Project
from .trim_timeline import TimelineSpan

DEFAULT_PREVIEW_DURATION = 15.0


def render_audio_preview(
    project: Project,
    *,
    audio_preset: AudioPresetName,
    start: float | None = None,
    duration: float | None = None,
    output: Path | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> MediaResult:
    ensure_tool("ffmpeg")
    p = project.paths
    trimmed = project.require_file(p.trimmed, "Trimmed video", "trim")
    media_info = probe_media(trimmed)
    preset = get_audio_preset(audio_preset)
    window = select_audio_preview_window(
        project, media_duration=media_info.duration, start=start, duration=duration
    )
    if output is None:
        label = ffmpeg_decimal(window.start).replace(".", "p") + "s"
        output = p.output_dir / f"audio-preview-{preset.name}-{label}.mp4"
    else:
        output = project.resolve(output)
    if output.exists() and not overwrite and not dry_run:
        raise already_exists("Audio preview", output)

    def command(destination: Path) -> list[str]:
        args = [
            *ffmpeg_base_args(overwrite=True),
            "-ss",
            ffmpeg_decimal(window.start),
            *ffmpeg_input_args(trimmed),
            "-t",
            ffmpeg_decimal(window.duration),
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
        ]
        if preset.filter_chain is None:
            args.extend(["-map", "0:a?", "-c:a", "copy"])
        elif media_info.has_audio:
            args.extend(["-map", "0:a:0", "-af", preset.filter_chain])
            args.extend(audio_encode_args(project.config.render, reencode=True))
        return [*args, *ffmpeg_output_args(destination)]

    if preset.filter_chain is not None and not media_info.has_audio:
        warn("audio preset requested but the trimmed video has no audio stream")
    if dry_run:
        cmd = command(output)
        run_command(cmd, dry_run=True)
        return MediaResult(output, cmd)
    with media_candidate(output) as candidate:
        cmd = command(candidate)
        run_command(cmd)
        validate_completed_media(probe_media(candidate))
        publish_media(candidate, output)
    return MediaResult(output, cmd)


def select_audio_preview_window(
    project: Project,
    *,
    media_duration: float,
    start: float | None = None,
    duration: float | None = None,
) -> SampleWindow:
    requested_duration = DEFAULT_PREVIEW_DURATION if duration is None else float(duration)
    if not math.isfinite(requested_duration) or requested_duration <= 0:
        raise ValidationError("audio preview duration must be finite and greater than 0")
    media_duration = max(0.0, float(media_duration))

    if start is not None:
        if not math.isfinite(start) or start < 0:
            raise ValidationError("audio preview start must be finite and non-negative")
        return SampleWindow(start, _cap_duration(requested_duration, start, media_duration))

    segment = _longest_preview_segment(project)
    if segment is None:
        warn("no normal-speed audio segment found; previewing from the start")
        return SampleWindow(0.0, _cap_duration(requested_duration, 0.0, media_duration))

    return SampleWindow(
        segment.output_start,
        _cap_duration(
            min(requested_duration, segment.output_duration),
            segment.output_start,
            media_duration,
        ),
    )


def _longest_preview_segment(project: Project) -> TimelineSpan | None:
    timeline = project.require_timeline(
        "Automatic audio preview needs the project's trim_timeline. Pass --start in "
        "trimmed-video seconds to choose a snippet, or run `vided trim` again."
    )
    candidates = [
        item
        for item in timeline.spans
        if item.output_duration > 0 and not item.mute_audio and abs(item.speed - 1.0) < 0.000001
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item.output_duration, -item.output_start))


def _cap_duration(duration: float, start: float, media_duration: float) -> float:
    if media_duration <= 0:
        return duration
    if start >= media_duration:
        raise ValidationError("audio preview start must be before the end of the trimmed video")
    return min(duration, max(0.0, media_duration - start))
