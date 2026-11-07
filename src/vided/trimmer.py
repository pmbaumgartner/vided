"""Plan a trim from detected activity, then encode and publish it."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path

from .audio_activity import audio_activity_ranges
from .compression import CompressionMode, CompressionPriority
from .config import EncodeSettings, TrimSettings
from .encoding import EncodeJob, MediaResult, encode_media, media_target
from .errors import ValidationError
from .ffmpeg import MediaInfo, probe_media
from .media_command import MediaSpec
from .project import Project
from .retrim import refresh_after_trim
from .speed_indicator import SpeedBadge, plan_speed_badge
from .time_ranges import TimeRange
from .trim_timeline import TrimSegment, TrimTimeline
from .vad import activity_ranges_from_vad_report, load_or_create_vad_report


@dataclass(frozen=True)
class TrimPlan:
    project: Project
    settings: TrimSettings
    media_info: MediaInfo
    timeline: TrimTimeline
    encoding: EncodeSettings
    compress: CompressionMode
    compression_priority: CompressionPriority
    max_fps: float | None
    speed_badge: SpeedBadge | None = None

    @property
    def media_spec(self) -> MediaSpec:
        return MediaSpec(
            self.project.paths.original,
            self.media_info,
            timeline=self.timeline,
            speed_badge=self.speed_badge,
        )


def plan_trim(
    project: Project,
    *,
    settings: TrimSettings | None = None,
    allow_vad_detection: bool = False,
    compress: CompressionMode = "off",
    compression_priority: CompressionPriority = "compatibility",
    max_fps: float | None = None,
) -> TrimPlan:
    """Plan with the project's trim settings, or command-line overrides of them.

    Publishing the plan saves these settings as the project's trim settings.
    """
    settings = settings or project.config.trim
    media_info = probe_media(project.paths.original)
    if not math.isfinite(media_info.duration) or media_info.duration <= 0:
        raise ValidationError("source duration must be finite and greater than zero")
    timeline = TrimTimeline(
        tuple(_trim_segments(project, settings, media_info, allow_vad_detection))
    )
    return TrimPlan(
        project=project,
        settings=settings,
        media_info=media_info,
        timeline=timeline,
        encoding=project.config.render,
        compress=compress,
        compression_priority=compression_priority,
        max_fps=max_fps,
        speed_badge=plan_speed_badge(
            settings.speed_indicator, timeline, media_info, project.paths.work_dir
        ),
    )


def _trim_segments(
    project: Project,
    settings: TrimSettings,
    media_info: MediaInfo,
    allow_vad_detection: bool,
) -> list[TrimSegment]:
    original = project.paths.original
    duration = media_info.duration
    if settings.mode == "keep":
        return [TrimSegment(source_start=0.0, source_end=duration)]
    if settings.detector == "audio":
        active = audio_activity_ranges(original, media_info, settings)
    else:
        report = load_or_create_vad_report(
            project.paths,
            source=original,
            media_info=media_info,
            settings=settings.vad,
            allow_detection=allow_vad_detection,
        )
        active = activity_ranges_from_vad_report(report, duration=duration)
    return _segments_from_activity(active, duration, settings)


def _segments_from_activity(
    active: list[TimeRange], duration: float, settings: TrimSettings
) -> list[TrimSegment]:
    """Keep active ranges at normal speed; speed up or cut the gaps between them."""
    segments: list[TrimSegment] = []
    cursor = 0.0
    for item in [*active, TimeRange(duration, duration)]:
        gap = item.start - cursor
        if gap > 0 and (
            settings.mode == "speed"
            or (settings.mode == "hybrid" and gap >= settings.long_silence_min_seconds)
        ):
            segments.append(
                TrimSegment(
                    source_start=cursor,
                    source_end=item.start,
                    speed=settings.silent_speed,
                    mute_audio=settings.mute_silent_audio,
                )
            )
        if item.end > item.start:
            segments.append(TrimSegment(source_start=item.start, source_end=item.end))
        cursor = item.end
    return segments or [TrimSegment(source_start=0.0, source_end=duration)]


def run_trim_plan(
    plan: TrimPlan,
    *,
    overwrite: bool = False,
    dry_run: bool = False,
    allow_larger: bool = False,
    sample_duration: float | None = None,
    sample_output: Path | None = None,
) -> MediaResult:
    p = plan.project.paths
    target = media_target(
        p,
        p.trimmed,
        sample_prefix=p.output_dir / "trim",
        sample_duration=sample_duration,
        sample_output=sample_output,
        smart=plan.compress == "smart",
        overwrite=overwrite,
        dry_run=dry_run,
        exists_label="Trimmed file",
    )
    if plan.speed_badge is not None and not dry_run:
        plan.speed_badge.write()
    # The timeline and the settings that produced it are saved together, so a re-trim
    # and an original-source render reproduce this trim.
    config = replace(plan.project.config, trim=plan.settings, trim_timeline=plan.timeline)
    published = replace(plan.project, config=config)
    result = encode_media(
        target,
        EncodeJob(plan.media_spec, plan.encoding),
        compress=plan.compress,
        compression_priority=plan.compression_priority,
        max_fps=plan.max_fps,
        allow_larger=allow_larger,
        dry_run=dry_run,
        project_to_save=published,
    )
    if not dry_run and result.sample is None:
        refresh_after_trim(published, plan.project.timeline)
    return result
