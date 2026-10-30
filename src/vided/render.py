from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Literal, get_args

from .audio_presets import audio_filter_for_preset
from .chapters import chapter_remux_command, format_chapters
from .compression import CompressionMode, CompressionPriority
from .encoding import (
    EncodeJob,
    MediaResult,
    encode_media,
    media_candidate,
    media_target,
    publish_media,
    validate_completed_media,
)
from .errors import ValidationError, already_exists
from .ffmpeg import ensure_tool, probe_media, run_command
from .media_command import MediaSpec
from .overlays import Overlay, load_overlays, render_overlays
from .project import Project
from .redactions import Redaction, load_redactions, resolve_redactions
from .sections import load_sections
from .speed_indicator import plan_speed_badge

RenderSource = Literal["trimmed", "original"]


def copy_trimmed_to_final(
    project: Project,
    *,
    output: Path | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> Path:
    p = project.paths
    output = p.final if output is None else project.resolve(output)
    if not dry_run and output.resolve() == p.trimmed.resolve():
        return output  # The trim itself published there.
    if output.exists() and not overwrite and not dry_run:
        raise already_exists("Final video", output)
    _publish_trimmed_copy(project, output, chapters=None, dry_run=dry_run)
    return output


def render_project(
    project_root: Path,
    *,
    output: Path | None = None,
    audio_preset: str | None = None,
    render_source: RenderSource = "trimmed",
    chapters: bool = False,
    section_titles: bool = False,
    compress: CompressionMode = "off",
    compression_priority: CompressionPriority = "compatibility",
    max_fps: float | None = None,
    sample_duration: float | None = None,
    sample_output: Path | None = None,
    allow_larger: bool = False,
    overwrite: bool = False,
    dry_run: bool = False,
) -> MediaResult:
    """Render from one snapshot of the project, even if project.json changes meanwhile."""
    if render_source not in get_args(RenderSource):
        raise ValidationError(f"render source must be one of: {', '.join(get_args(RenderSource))}")
    project = Project.load(project_root)
    p = project.paths
    destination = p.final if output is None else project.resolve(output)
    target = media_target(
        p,
        destination,
        sample_prefix=destination.with_suffix(""),
        sample_duration=sample_duration,
        sample_output=sample_output,
        smart=compress == "smart",
        overwrite=overwrite,
        dry_run=dry_run,
        exists_label="Final video",
    )
    # Samples omit chapters, so they neither need nor validate sections for them.
    sample = target.sample_duration is not None
    sections = load_sections(project) if section_titles or (chapters and not sample) else None
    chapter_metadata = p.work_dir / "chapters.ffmeta" if chapters and not sample else None
    if chapter_metadata is not None and sections is not None and not dry_run:
        chapter_metadata.parent.mkdir(parents=True, exist_ok=True)
        chapter_metadata.write_text(format_chapters(sections), encoding="utf-8")
    redactions = resolve_redactions(load_redactions(project), project.timeline)
    overlays = (
        load_overlays(project, sections=sections if section_titles else None)
        if section_titles or p.overlays_json.exists()
        else []
    )
    encoding = project.config.render
    audio_filter = audio_filter_for_preset(
        audio_preset if audio_preset is not None else project.config.audio.preset
    )
    processing = bool(redactions or overlays or audio_filter or encoding.max_fps)

    if render_source == "trimmed" and not processing and compress == "off" and not sample:
        command = _publish_trimmed_copy(
            project, target.path, chapters=chapter_metadata, dry_run=dry_run
        )
        return MediaResult(target.path, command)

    spec = _render_media(
        project,
        render_source,
        redactions=redactions,
        overlays=overlays,
        audio_filter=audio_filter,
        # Without processing, ffmpeg runs only to sample or smart-compress the video.
        force_video_encode=compress == "smart" or not processing,
        dry_run=dry_run,
    )
    return encode_media(
        target,
        EncodeJob(spec, encoding, chapters=chapter_metadata, filtergraph_log=p.filtergraph),
        compress=compress,
        compression_priority=compression_priority,
        max_fps=max_fps,
        allow_larger=allow_larger,
        dry_run=dry_run,
    )


def _render_media(
    project: Project,
    render_source: RenderSource,
    *,
    redactions: list[Redaction],
    overlays: list[Overlay],
    audio_filter: str | None,
    force_video_encode: bool,
    dry_run: bool,
) -> MediaSpec:
    """Probe the source and write overlay and speed-badge images for one render."""
    p = project.paths
    timeline = None
    if render_source == "original":
        if not p.original.exists():
            raise ValidationError(
                f"Original-source render is unavailable: original input not found: {p.original}"
            )
        timeline = project.require_timeline(
            "Original-source render is unavailable: "
            "project is missing trim_timeline; run `vided trim` first"
        )
        source = p.original
    else:
        source = p.trimmed
        if not source.exists():
            raise FileNotFoundError(f"Trimmed video not found: {source}. Run `vided trim` first.")
    info = probe_media(source)
    if audio_filter is not None and not info.has_audio:
        print(
            f"warning: audio preset requested but {render_source} video has no audio stream",
            file=sys.stderr,
        )
    badge = None
    if timeline is not None:
        badge = plan_speed_badge(project.config.trim.speed_indicator, timeline, info, p.work_dir)
    images = [p.work_dir / "overlays" / f"{index:02d}.png" for index in range(1, len(overlays) + 1)]
    if not dry_run:
        images = render_overlays(project, overlays)
        if badge is not None:
            badge.write()
    return MediaSpec(
        source,
        info,
        timeline=timeline,
        speed_badge=badge,
        redactions=tuple(redactions),
        overlays=tuple(zip(overlays, images, strict=True)),
        audio_filter=audio_filter,
        force_video_encode=force_video_encode,
    )


def _publish_trimmed_copy(
    project: Project, output: Path, *, chapters: Path | None, dry_run: bool
) -> list[str] | None:
    """Publish the trimmed video unchanged: byte for byte, or remuxed once to add chapters."""
    trimmed = project.paths.trimmed
    if dry_run:
        if chapters is None:
            return None
        command = chapter_remux_command(trimmed, chapters, output)
        run_command(command, dry_run=True)
        return command
    if not trimmed.is_file():
        raise FileNotFoundError(f"Trimmed video not found: {trimmed}. Run `vided trim` first.")
    command = None
    with media_candidate(output) as candidate:
        if chapters is None:
            shutil.copy2(trimmed, candidate)
        else:
            ensure_tool("ffmpeg")
            command = chapter_remux_command(trimmed, chapters, candidate)
            run_command(command)
        validate_completed_media(probe_media(candidate))
        publish_media(candidate, output)
    return command
