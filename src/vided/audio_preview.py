from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

from .audio_presets import get_audio_preset
from .encoding import MediaResult
from .media_command import audio_encode_args
from .errors import ProjectError, ValidationError
from .ffmpeg import (
    ensure_tool,
    ffmpeg_base_args,
    ffmpeg_input_args,
    ffmpeg_output_args,
    ffmpeg_seconds,
    probe_media,
    run_command,
)
from .project import Project
from .trim_timeline import TimelineSpan

DEFAULT_PREVIEW_DURATION = 15.0


@dataclass(frozen=True)
class AudioPreviewWindow:
    start: float
    duration: float


def render_audio_preview(
    project_root: Path,
    *,
    audio_preset: str,
    start: float | None = None,
    duration: float | None = None,
    output: Path | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> MediaResult:
    ensure_tool("ffmpeg")
    project = Project.load(project_root)
    p = project.paths
    trimmed = p.trimmed
    if not trimmed.exists():
        raise FileNotFoundError(f"Trimmed video not found: {trimmed}. Run `vided trim` first.")

    media_info = probe_media(trimmed)
    preset = get_audio_preset(audio_preset)
    audio_filter = preset.filter_chain
    window = select_audio_preview_window(
        project, media_duration=media_info.duration, start=start, duration=duration
    )

    if output is None:
        output = p.output_dir / f"audio-preview-{preset.name}-{_seconds_label(window.start)}.mp4"
    else:
        output = project.resolve(output)
    if not dry_run:
        output.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        *ffmpeg_base_args(overwrite=overwrite),
        "-ss",
        ffmpeg_seconds(window.start),
        *ffmpeg_input_args(trimmed),
        "-t",
        ffmpeg_seconds(window.duration),
        "-map",
        "0:v:0",
        "-c:v",
        "copy",
    ]

    if audio_filter is None:
        cmd.extend(["-map", "0:a?", "-c:a", "copy"])
    elif media_info.has_audio:
        cmd.extend(
            [
                "-map",
                "0:a:0",
                "-af",
                audio_filter,
                *audio_encode_args(project.config.render),
            ]
        )
    else:
        print(
            "warning: audio preset requested but trimmed video has no audio stream", file=sys.stderr
        )

    cmd.extend(ffmpeg_output_args(output))
    run_command(cmd, dry_run=dry_run)
    return MediaResult(output, cmd)


def select_audio_preview_window(
    project: Project,
    *,
    media_duration: float,
    start: float | None = None,
    duration: float | None = None,
) -> AudioPreviewWindow:
    requested_duration = _preview_duration(duration)
    media_duration = max(0.0, float(media_duration))

    if start is not None:
        start_seconds = _preview_start(start)
        return AudioPreviewWindow(
            start=start_seconds,
            duration=_cap_duration(requested_duration, start_seconds, media_duration),
        )

    segment = _longest_preview_segment(project)
    if segment is None:
        print(
            "warning: no normal-speed audio segment found; previewing from the start",
            file=sys.stderr,
        )
        return AudioPreviewWindow(
            start=0.0,
            duration=_cap_duration(requested_duration, 0.0, media_duration),
        )

    return AudioPreviewWindow(
        start=segment.output_start,
        duration=_cap_duration(
            min(requested_duration, segment.output_duration),
            segment.output_start,
            media_duration,
        ),
    )


def _longest_preview_segment(project: Project) -> TimelineSpan | None:
    timeline = project.timeline
    if timeline is None:
        raise ProjectError(
            "Automatic audio preview requires saved trim timeline metadata. "
            "Pass --start in trimmed-video seconds to choose a snippet, "
            f"or re-trim with `vided trim {project.root} --overwrite`."
        )
    candidates = [
        item
        for item in timeline.spans
        if item.output_duration > 0 and not item.mute_audio and abs(item.speed - 1.0) < 0.000001
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item.output_duration, -item.output_start))


def _preview_duration(value: float | None) -> float:
    duration = DEFAULT_PREVIEW_DURATION if value is None else float(value)
    if not math.isfinite(duration) or duration <= 0:
        raise ValidationError("audio preview duration must be finite and greater than 0")
    return duration


def _preview_start(value: float) -> float:
    start = float(value)
    if not math.isfinite(start) or start < 0:
        raise ValidationError("audio preview start must be finite and greater than or equal to 0")
    return start


def _cap_duration(duration: float, start: float, media_duration: float) -> float:
    if media_duration <= 0:
        return duration
    if start >= media_duration:
        raise ValidationError("audio preview start must be before the end of the trimmed video")
    return min(duration, max(0.0, media_duration - start))


def _seconds_label(value: float) -> str:
    return ffmpeg_seconds(value).replace(".", "p") + "s"
