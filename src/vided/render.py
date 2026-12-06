from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal

from .audio_presets import AudioPresetName, get_audio_preset
from .chapters import chapter_remux_command, format_chapters
from .config import AudioSettings
from .encoding import (
    EncodeJob,
    MediaResult,
    OutputOptions,
    encode_media,
    media_candidate,
    media_target,
    publish_media,
    validate_completed_media,
)
from .errors import warn
from .ffmpeg import probe_media, run_command
from .media_command import MediaSpec
from .overlays import Overlay, load_overlays, render_overlays
from .project import Project
from .redactions import ResolvedRedaction, load_redactions, resolve_redactions
from .sections import require_sections
from .speed_indicator import plan_speed_badge

RenderSource = Literal["trimmed", "original"]


def render_project(  # noqa: PLR0913 - keyword-only
    project: Project,
    *,
    output: Path | None = None,
    audio_preset: AudioPresetName | None = None,
    source: RenderSource = "trimmed",
    chapters: bool = False,
    section_titles: bool = False,
    options: OutputOptions = OutputOptions(),
    overwrite: bool = False,
    dry_run: bool = False,
) -> MediaResult:
    """Render one snapshot of the project, even if project.json changes meanwhile.

    A full render saves `audio_preset` as the project's audio preset.
    """
    p = project.paths
    destination = (p.final if output is None else output).resolve()
    target = media_target(
        p,
        destination,
        sample_prefix=destination.with_suffix(""),
        options=options,
        overwrite=overwrite,
        dry_run=dry_run,
        exists_label="Final video",
    )
    # Samples omit chapters, so they neither need nor validate sections for them.
    sample = options.window is not None
    sections = require_sections(project) if section_titles or (chapters and not sample) else []
    chapter_metadata = p.chapters if chapters and not sample else None
    if chapter_metadata is not None and not dry_run:
        chapter_metadata.parent.mkdir(parents=True, exist_ok=True)
        chapter_metadata.write_text(format_chapters(sections), encoding="utf-8")
    redactions = resolve_redactions(load_redactions(project), project.timeline)
    overlays = load_overlays(project, sections=sections if section_titles else ())
    preset = audio_preset or project.config.audio.preset
    audio_filter = get_audio_preset(preset).filter_chain
    processing = bool(redactions or overlays or audio_filter)
    saved = (
        project.with_config(audio=AudioSettings(preset))
        if preset != project.config.audio.preset
        else None
    )

    if source == "trimmed" and not processing and options.compress == "off" and not sample:
        command = _publish_trimmed_copy(
            project,
            target.destination,
            chapters=chapter_metadata,
            dry_run=dry_run,
            save_project=saved,
        )
        return MediaResult(target.destination, command)

    spec = _render_media(
        project,
        source,
        redactions=redactions,
        overlays=overlays,
        audio_filter=audio_filter,
        # Without processing, ffmpeg runs only to sample or smart-compress the video.
        force_video_encode=options.compress == "smart" or not processing,
        dry_run=dry_run,
    )
    return encode_media(
        target,
        EncodeJob(
            spec, project.config.encoding, chapters=chapter_metadata, filtergraph_log=p.filtergraph
        ),
        dry_run=dry_run,
        save_project=saved,
    )


def _render_media(  # noqa: PLR0913 - keyword-only
    project: Project,
    source: RenderSource,
    *,
    redactions: list[ResolvedRedaction],
    overlays: list[Overlay],
    audio_filter: str | None,
    force_video_encode: bool,
    dry_run: bool,
) -> MediaSpec:
    """Probe the source and write overlay and speed-badge images for one render.

    An original-source render replays the saved trim, with the trim's speed indicator.
    """
    p = project.paths
    timeline = None
    if source == "original":
        video = project.require_file(p.original, "Original video")
        timeline = project.require_timeline(
            f"--source original replays the saved trim; run {project.hint('trim')} first"
        )
    else:
        video = project.require_file(p.trimmed, "Trimmed video", "trim")
    media_info = probe_media(video)
    if audio_filter is not None and not media_info.has_audio:
        warn(f"audio preset requested but the {source} video has no audio stream")
    badge = None
    if timeline is not None:
        indicator = project.config.trim.speed_indicator
        badge = plan_speed_badge(indicator, timeline, media_info=media_info, work_dir=p.work_dir)
    images = render_overlays(project, overlays, dry_run=dry_run)
    if badge is not None and not dry_run:
        badge.write()
    return MediaSpec(
        video,
        media_info,
        timeline=timeline,
        speed_badge=badge,
        redactions=tuple(redactions),
        overlays=tuple(images),
        audio_filter=audio_filter,
        force_video_encode=force_video_encode,
    )


def _publish_trimmed_copy(
    project: Project,
    output: Path,
    *,
    chapters: Path | None,
    dry_run: bool,
    save_project: Project | None,
) -> list[str] | None:
    """Publish the trimmed video unchanged: byte for byte, or remuxed once to add chapters."""
    trimmed = project.paths.trimmed
    if dry_run:
        if chapters is None:
            return None
        command = chapter_remux_command(trimmed, chapters, output)
        run_command(command, dry_run=True)
        return command
    project.require_file(trimmed, "Trimmed video", "trim")
    command = None
    with media_candidate(output) as candidate:
        if chapters is None:
            shutil.copy2(trimmed, candidate)
        else:
            command = chapter_remux_command(trimmed, chapters, candidate)
            run_command(command)
        validate_completed_media(probe_media(candidate))
        publish_media(candidate, output, save_project=save_project)
    return command
