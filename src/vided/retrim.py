"""Follow a published retrim through the annotations tied to the output timeline."""

from __future__ import annotations

from .documents import warn_stale_document
from .errors import VidedError, warn
from .overlays import STALE_OVERLAYS
from .project import Project
from .sections import STALE_SECTIONS
from .transcribe import refresh_transcript_markdown
from .trim_timeline import TrimTimeline


def restored_seconds(previous: TrimTimeline, current: TrimTimeline) -> float:
    """Source time the current trim keeps that the previous trim had removed."""
    return sum(
        segment.source_duration
        - sum(
            max(
                0.0,
                min(segment.source_end, prior.source_end)
                - max(segment.source_start, prior.source_start),
            )
            for prior in previous.segments
        )
        for segment in current.segments
    )


def refresh_after_trim(project: Project, previous: TrimTimeline | None) -> None:
    """Point out restored footage, warn about stale sidecars, and re-project the transcript.

    The trim is already published, so refresh failures only warn.
    """
    timeline = project.require_timeline()
    restored = 0.0 if previous is None else restored_seconds(previous, timeline)
    if restored > 1e-6:
        warn(
            f"Restored {restored:.2f}s of previously removed footage; it may need "
            f"redactions. Review it with {project.hint('ui')}"
        )
    try:
        warn_stale_document(project.paths.sections_json, timeline, STALE_SECTIONS)
        warn_stale_document(project.paths.overlays_json, timeline, STALE_OVERLAYS)
        refresh_transcript_markdown(project)
    except (VidedError, OSError) as exc:
        warn(f"media published, but derived metadata refresh failed: {exc}")
