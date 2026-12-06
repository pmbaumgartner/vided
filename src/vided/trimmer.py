"""Plan a trim from detected activity, then encode and publish it."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .audio_activity import audio_activity_ranges
from .config import EncodeSettings, TrimSettings
from .encoding import EncodeJob, MediaResult, OutputOptions, encode_media, media_target
from .errors import ValidationError
from .ffmpeg import MediaInfo, probe_media
from .media_command import MediaSpec
from .project import Project
from .retrim import refresh_after_trim
from .speed_indicator import SpeedBadge, plan_speed_badge
from .time_ranges import SourceRange
from .trim_timeline import TrimSegment, TrimTimeline
from .vad import activity_ranges_from_vad_report, load_or_create_vad_report


@dataclass(frozen=True)
class TrimPlan:
    project: Project
    settings: TrimSettings
    media_info: MediaInfo
    timeline: TrimTimeline
    encoding: EncodeSettings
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
) -> TrimPlan:
    """Plan with the project's trim settings, or command-line overrides of them.

    Publishing the plan saves these settings as the project's trim settings.
    """
    settings = settings or project.config.trim
    media_info = probe_media(project.paths.original)
    if not math.isfinite(media_info.duration) or media_info.duration <= 0:
        raise ValidationError("source duration must be finite and greater than zero")
    timeline = TrimTimeline(
        tuple(
            _trim_segments(
                project,
                settings,
                media_info=media_info,
                allow_vad_detection=allow_vad_detection,
            )
        )
    )
    return TrimPlan(
        project=project,
        settings=settings,
        media_info=media_info,
        timeline=timeline,
        encoding=project.config.encoding,
        speed_badge=plan_speed_badge(
            settings.speed_indicator,
            timeline,
            media_info=media_info,
            work_dir=project.paths.work_dir,
        ),
    )


def _trim_segments(
    project: Project,
    settings: TrimSettings,
    *,
    media_info: MediaInfo,
    allow_vad_detection: bool,
) -> list[TrimSegment]:
    original = project.paths.original
    duration = media_info.duration
    if settings.mode == "keep":
        return [TrimSegment(source_start=0.0, source_end=duration)]
    if settings.detector == "loudness":
        active = audio_activity_ranges(original, media_info, settings.loudness)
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
    active: list[SourceRange], duration: float, settings: TrimSettings
) -> list[TrimSegment]:
    """Keep active ranges at normal speed; speed up or cut the gaps between them."""
    segments: list[TrimSegment] = []
    cursor = 0.0
    for item in [*active, SourceRange(duration, duration)]:
        gap = item.source_start - cursor
        if gap > 0 and (
            settings.mode == "speed" or (settings.mode == "hybrid" and gap >= settings.long_gap)
        ):
            segments.append(
                TrimSegment(
                    source_start=cursor,
                    source_end=item.source_start,
                    speed=settings.gap_speed,
                    mute_audio=settings.mute_gaps,
                )
            )
        if item.source_end > item.source_start:
            segments.append(TrimSegment(item.source_start, item.source_end))
        cursor = item.source_end
    return segments or [TrimSegment(source_start=0.0, source_end=duration)]


def run_trim_plan(
    plan: TrimPlan,
    *,
    options: OutputOptions = OutputOptions(),
    overwrite: bool = False,
    dry_run: bool = False,
) -> MediaResult:
    """Encode work/trimmed.mp4, or a sample of it, and publish the plan with it.

    A full trim saves its timeline and the settings that produced it together, so a
    re-trim and an original-source render reproduce it.
    """
    p = plan.project.paths
    target = media_target(
        p,
        p.trimmed,
        sample_prefix=p.output_dir / "trim",
        options=options,
        overwrite=overwrite,
        dry_run=dry_run,
        exists_label="Trimmed video",
    )
    if plan.speed_badge is not None and not dry_run:
        plan.speed_badge.write()
    published = plan.project.with_config(trim=plan.settings, trim_timeline=plan.timeline)
    result = encode_media(
        target,
        EncodeJob(plan.media_spec, plan.encoding),
        dry_run=dry_run,
        save_project=published,
    )
    if not dry_run and result.sample is None:
        refresh_after_trim(published, plan.project.timeline)
    return result
