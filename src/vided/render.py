from __future__ import annotations

import shutil
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from .audio_presets import audio_filter_for_preset
from .chapters import format_chapters, remux_chapters
from .compression import (
    output_sample_command,
    CompressionDecision,
    CompressionMode,
    CompressionPriority,
    append_output_video_filter,
    choose_smart_compression,
    normalize_compression_mode,
    normalize_compression_priority,
    render_config_with_compression,
    video_filter_args,
)
from .encoding import (
    media_candidate,
    publish_media,
    validate_completed_media,
    SampleEstimate,
    build_sample_estimate,
    ensure_output_not_larger,
    sample_duration_seconds,
    sample_output_path,
    validate_sample_options,
    video_encode_args,
)
from .errors import ValidationError
from .ffmpeg import (
    VideoInfo,
    audio_config_args,
    audio_encode_args,
    ensure_tool,
    ffmpeg_base_args,
    ffmpeg_input_args,
    ffmpeg_output_args,
    probe_media,
    run_command,
)
from .filtergraph import build_final_filtergraph, write_filtergraph
from .overlays import Overlay, _load_overlays, _render_overlays
from .project import ProjectPaths, load_project, project_paths
from .redactions import Redaction, load_redactions, project_timeline, resolve_redactions
from .sections import Section, _load_sections
from .trim_timeline import TrimTimeline
from .trimmer import build_trim_filtergraph

RenderSource = Literal["auto", "trimmed", "original"]


@dataclass(frozen=True)
class RenderResult:
    path: Path
    command: list[str] | None
    dry_run: bool
    wrote_files: bool
    sample: SampleEstimate | None = None
    compression: CompressionDecision | None = None


def copy_trimmed_to_final(
    project_root: Path,
    *,
    source: Path | None = None,
    output: Path | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> Path:
    cfg = load_project(project_root)
    p = project_paths(project_root, config=cfg)
    return _copy_trimmed_to_final(
        p, source=source, output=output, overwrite=overwrite, dry_run=dry_run
    )


def _copy_trimmed_to_final(
    p: ProjectPaths,
    *,
    source: Path | None = None,
    output: Path | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> Path:
    trimmed = source or p.trimmed
    if source is not None and not trimmed.is_absolute() and not trimmed.exists():
        trimmed = p.root / trimmed
    if output is None:
        output = p.output_dir / "final.mp4"
    elif not output.is_absolute():
        output = p.root / output

    if not dry_run:
        if not trimmed.exists():
            raise FileNotFoundError(f"Trimmed video not found: {trimmed}. Run `vided trim` first.")
        same_file = trimmed.resolve() == output.resolve()
        if output.exists() and not overwrite and not same_file:
            raise FileExistsError(
                f"Final video already exists: {output}. Use --overwrite to replace it."
            )
        output.parent.mkdir(parents=True, exist_ok=True)
        if not same_file:
            with media_candidate(output) as candidate:
                shutil.copy2(trimmed, candidate)
                validate_completed_media(probe_media(candidate))
                publish_media(candidate, output)

    return output


def render_project(
    project_root: Path,
    *,
    output: Path | None = None,
    audio_preset: str | None = None,
    render_source: RenderSource = "auto",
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
) -> RenderResult:
    validate_sample_options(sample_duration, sample_output)
    if render_source not in {"auto", "trimmed", "original"}:
        raise ValidationError("render source must be one of: auto, trimmed, original")
    compress = normalize_compression_mode(compress)
    compression_priority = normalize_compression_priority(compression_priority)
    sample_duration = sample_duration_seconds(sample_duration)
    cfg = load_project(project_root)
    p = project_paths(project_root, config=cfg)
    timeline = project_timeline(cfg)
    sections = (
        _load_sections(p, timeline)
        if section_titles or (chapters and sample_duration is None)
        else None
    )
    if output is None:
        output = p.output_dir / "final.mp4"
    elif not output.is_absolute():
        output = p.root / output

    final_output = output
    if sample_duration is not None:
        output = sample_output_path(
            requested=sample_output,
            default_dir=final_output.parent,
            label=final_output.stem,
            suffix="smart" if compress == "smart" else "current",
        )
        if not output.is_absolute():
            output = p.root / output
        if output.resolve() == final_output.resolve():
            raise ValidationError("render sample output cannot be the final output path")

    def render_candidate(destination: Path) -> RenderResult:
        return _render_candidate(
            p,
            cfg=cfg,
            timeline=timeline,
            sections=sections,
            output=destination,
            final_output=final_output,
            audio_preset=audio_preset,
            render_source=render_source,
            chapters=chapters,
            section_titles=section_titles,
            compress=compress,
            compression_priority=compression_priority,
            max_fps=max_fps,
            sample_duration=sample_duration,
            overwrite=overwrite if dry_run else True,
            dry_run=dry_run,
        )

    if dry_run:
        return render_candidate(output)
    if output.exists() and not overwrite:
        raise FileExistsError(
            f"Final video already exists: {output}. Use --overwrite to replace it."
        )
    with media_candidate(output) as candidate:
        result = render_candidate(candidate)
        validate_completed_media(probe_media(candidate))
        if result.compression is not None and sample_duration is None:
            reference = p.original if render_source == "original" else p.trimmed
            ensure_output_not_larger(candidate, reference, allow_larger=allow_larger, dry_run=False)
        publish_media(candidate, output)
        sample = replace(result.sample, path=output) if result.sample is not None else None
        return replace(result, path=output, sample=sample)


def _render_candidate(
    p: ProjectPaths,
    *,
    cfg: dict[str, Any],
    timeline: TrimTimeline | None,
    sections: list[Section] | None,
    output: Path,
    final_output: Path,
    audio_preset: str | None,
    render_source: RenderSource,
    chapters: bool,
    section_titles: bool,
    compress: CompressionMode,
    compression_priority: CompressionPriority,
    max_fps: float | None,
    sample_duration: float | None,
    overwrite: bool,
    dry_run: bool,
) -> RenderResult:
    """Build a completed render at the caller-owned candidate destination."""
    chapter_sections = sections if chapters and sample_duration is None else None
    chapter_metadata = p.work_dir / "chapters.ffmeta" if chapter_sections is not None else None
    redaction_data = load_redactions(p.root)
    redactions = resolve_redactions(redaction_data, timeline)
    overlays = (
        _load_overlays(p, cfg, timeline, sections=sections if section_titles else None)
        if section_titles or (p.root / "overlays.json").exists()
        else []
    )
    overlay_paths = [
        p.work_dir / "overlays" / f"{index:02d}.png" for index in range(1, len(overlays) + 1)
    ]

    render_cfg_raw = cfg.get("render", {})
    render_cfg: dict[str, Any] = render_cfg_raw if isinstance(render_cfg_raw, dict) else {}
    audio_cfg_raw = cfg.get("audio", {})
    audio_cfg: dict[str, Any] = audio_cfg_raw if isinstance(audio_cfg_raw, dict) else {}
    selected_audio_preset = audio_preset if audio_preset is not None else audio_cfg.get("preset")
    audio_filter = audio_filter_for_preset(str(selected_audio_preset or "none"))

    if chapter_metadata is not None and chapter_sections is not None and not dry_run:
        chapter_metadata.parent.mkdir(parents=True, exist_ok=True)
        chapter_metadata.write_text(format_chapters(chapter_sections), encoding="utf-8")

    if (
        render_source != "original"
        and not redactions
        and not overlays
        and audio_filter is None
        and compress == "off"
        and sample_duration is None
    ):
        if not dry_run:
            if not p.trimmed.exists():
                raise FileNotFoundError(
                    f"Trimmed video not found: {p.trimmed}. Run `vided trim` first."
                )
            shutil.copy2(p.trimmed, output)
        if chapter_metadata is not None:
            remux_chapters(output, output, chapter_metadata, overwrite=True, dry_run=dry_run)
        return _render_result(
            output,
            command=None,
            dry_run=dry_run,
            sample_duration=None,
            full_duration=0.0,
            compression=None,
        )

    source = p.original if render_source == "original" else p.trimmed
    full_duration = 0.0
    if render_source == "original":
        one_pass_error = _one_pass_error(cfg, source, timeline)
        if one_pass_error is not None:
            raise ValidationError(f"Original-source render is unavailable: {one_pass_error}")
        assert timeline is not None
        full_duration = timeline.output_duration

    source_info = None
    if (
        compress == "smart"
        or sample_duration is not None
        or render_source == "original"
        or audio_filter is not None
    ):
        source_info = probe_media(source)
        if render_source != "original":
            full_duration = source_info.duration

    if overlays and not dry_run:
        overlay_paths = _render_overlays(p, cfg, overlays)

    def build_command(encoding: dict[str, Any], destination: Path, duration: float | None):
        if render_source == "original":
            assert timeline is not None
            rendered, command = _build_one_pass(
                source,
                destination,
                timeline=timeline,
                redactions=redactions,
                overlays=overlays,
                overlay_paths=overlay_paths,
                render_cfg=encoding,
                audio_filter=audio_filter,
                media_info=source_info,
                sample_duration=duration,
                overwrite=overwrite,
            )
        else:
            force_video_encode = compress == "smart" or (
                sample_duration is not None
                and not redactions
                and not overlays
                and audio_filter is None
            )
            rendered, command = _build_from_trimmed(
                source,
                destination,
                redactions=redactions,
                overlays=overlays,
                overlay_paths=overlay_paths,
                render_cfg=encoding,
                audio_filter=audio_filter,
                media_info=source_info,
                force_video_encode=force_video_encode,
                sample_duration=duration,
                overwrite=overwrite,
            )
        return rendered, command

    compression_decision: CompressionDecision | None = None
    if compress == "smart":
        assert source_info is not None
        compression_decision = choose_smart_compression(
            source,
            source_info,
            render_cfg,
            sample_command=lambda encoding, destination, window: output_sample_command(
                build_command({**render_cfg, **encoding}, destination, None)[1], window
            ),
            priority=compression_priority,
            max_fps=max_fps,
            full_duration=full_duration,
            sample_dir=p.work_dir / "compression-samples",
            sample_label=final_output.stem,
            dry_run=dry_run,
            runner=lambda cmd: run_command(cmd, dry_run=False),
        )
        render_cfg = render_config_with_compression(render_cfg, compression_decision)

    rendered, command = build_command(render_cfg, output, sample_duration)
    ensure_tool("ffmpeg")
    if not dry_run:
        output.parent.mkdir(parents=True, exist_ok=True)
        if "-filter_complex" in command:
            write_filtergraph(
                p.work_dir / "filtergraph.txt", command[command.index("-filter_complex") + 1]
            )
    run_command(command, dry_run=dry_run)
    if chapter_metadata is not None:
        remux_chapters(rendered, rendered, chapter_metadata, overwrite=True, dry_run=dry_run)
    return _render_result(
        rendered,
        command=command,
        dry_run=dry_run,
        sample_duration=sample_duration,
        full_duration=full_duration,
        compression=compression_decision,
    )


def _build_from_trimmed(
    trimmed: Path,
    output: Path,
    *,
    redactions: list[Redaction],
    overlays: list[Overlay],
    overlay_paths: list[Path],
    render_cfg: dict[str, Any],
    audio_filter: str | None,
    media_info: VideoInfo | None,
    force_video_encode: bool,
    sample_duration: float | None,
    overwrite: bool,
) -> tuple[Path, list[str]]:
    sample_duration = sample_duration_seconds(sample_duration)
    if not trimmed.exists():
        raise FileNotFoundError(f"Trimmed video not found: {trimmed}. Run `vided trim` first.")

    graph = build_final_filtergraph(redactions, overlays=overlays)
    video_label = "vout"
    graph, video_label = append_output_video_filter(graph, render_cfg, input_label=video_label)

    base_cmd = [
        *ffmpeg_base_args(overwrite=overwrite),
        *ffmpeg_input_args(trimmed),
        *_overlay_input_args(overlay_paths),
    ]
    if audio_filter is None:
        cmd = [
            *base_cmd,
            "-filter_complex",
            graph,
            "-map",
            f"[{video_label}]",
            "-map",
            "0:a?",
        ]
        cmd.extend(video_encode_args(render_cfg))
        cmd.extend(audio_config_args(render_cfg, default_codec="copy"))
    else:
        assert media_info is not None
        if not media_info.has_audio:
            print(
                "warning: audio preset requested but trimmed video has no audio stream",
                file=sys.stderr,
            )

        if redactions or overlays:
            graph_for_render = graph
            cmd = [
                *base_cmd,
                "-filter_complex",
                graph_for_render,
                "-map",
                f"[{video_label}]",
            ]
            if media_info.has_audio:
                graph_for_render = f"{graph};\n[0:a]{audio_filter}[aout]"
                cmd[cmd.index("-filter_complex") + 1] = graph_for_render
                cmd.extend(["-map", "[aout]"])
            cmd.extend(video_encode_args(render_cfg))
        else:
            cmd = [*base_cmd, "-map", "0:v:0"]
            if media_info.has_audio:
                cmd.extend(["-map", "0:a:0", "-af", audio_filter])
            if force_video_encode:
                cmd.extend(video_filter_args(render_cfg))
                cmd.extend(video_encode_args(render_cfg))
            else:
                cmd.extend(["-c:v", "copy"])

        if media_info.has_audio:
            cmd.extend(audio_encode_args(render_cfg))

    cmd.extend(ffmpeg_output_args(output, sample_duration=sample_duration))
    return output, cmd


def _build_one_pass(
    original: Path,
    output: Path,
    *,
    timeline: TrimTimeline,
    redactions: list[Redaction],
    overlays: list[Overlay],
    overlay_paths: list[Path],
    render_cfg: dict[str, Any],
    audio_filter: str | None,
    media_info: VideoInfo | None,
    sample_duration: float | None,
    overwrite: bool,
) -> tuple[Path, list[str]]:
    sample_duration = sample_duration_seconds(sample_duration)
    assert media_info is not None
    if any(segment.source_end > media_info.duration for segment in timeline.segments):
        raise ValidationError("trim segment exceeds source duration")
    trim_graph = build_trim_filtergraph(
        timeline.segments,
        has_audio=media_info.has_audio,
        video_output_label="trimv",
        audio_output_label="trima",
    )
    final_graph = build_final_filtergraph(
        redactions, overlays=overlays, input_label="trimv", output_label="vout"
    )
    graph_parts = [trim_graph, final_graph]
    video_label = "vout"

    cmd = [
        *ffmpeg_base_args(overwrite=overwrite),
        *ffmpeg_input_args(original),
        *_overlay_input_args(overlay_paths),
        "-filter_complex",
        "",
        "-map",
        "[vout]",
    ]

    if audio_filter is not None and not media_info.has_audio:
        print(
            "warning: audio preset requested but original video has no audio stream",
            file=sys.stderr,
        )

    if media_info.has_audio:
        if audio_filter is None:
            cmd.extend(["-map", "[trima]"])
        else:
            graph_parts.append(f"[trima]{audio_filter}[aout]")
            cmd.extend(["-map", "[aout]"])

    graph = ";\n".join(graph_parts)
    graph, video_label = append_output_video_filter(graph, render_cfg, input_label=video_label)
    cmd[cmd.index("-filter_complex") + 1] = graph
    cmd[cmd.index("-map") + 1] = f"[{video_label}]"

    cmd.extend(video_encode_args(render_cfg))
    if media_info.has_audio:
        cmd.extend(audio_encode_args(render_cfg))
    cmd.extend(
        ffmpeg_output_args(
            output,
            sample_duration=sample_duration,
            drop_non_media=True,
            shortest=True,
        )
    )

    return output, cmd


def _overlay_input_args(paths: list[Path]) -> list[str]:
    return [arg for path in paths for arg in ("-loop", "1", "-i", str(path))]


def _one_pass_error(
    cfg: dict[str, Any], original: Path, timeline: TrimTimeline | None
) -> str | None:
    if not original.exists():
        return f"original input not found: {original}"
    if _trim_speed_indicator_enabled(cfg):
        return "trim speed indicators are not supported by original-source render yet"
    if timeline is None:
        return "project is missing trim_timeline; run `vided trim` first"
    return None


def _trim_speed_indicator_enabled(cfg: dict[str, Any]) -> bool:
    trim_cfg_raw = cfg.get("trim", {})
    trim_cfg: dict[str, Any] = trim_cfg_raw if isinstance(trim_cfg_raw, dict) else {}
    speed_indicator_raw = trim_cfg.get("speed_indicator", {})
    speed_indicator: dict[str, Any] = (
        speed_indicator_raw if isinstance(speed_indicator_raw, dict) else {}
    )
    return bool(speed_indicator.get("enabled", False))


def _render_result(
    path: Path,
    *,
    command: list[str] | None,
    dry_run: bool,
    sample_duration: float | None,
    full_duration: float,
    compression: CompressionDecision | None,
) -> RenderResult:
    sample = None
    if sample_duration is not None:
        sample = build_sample_estimate(
            path,
            sample_duration=sample_duration,
            full_duration=full_duration,
            dry_run=dry_run,
        )
    return RenderResult(
        path=path,
        command=command,
        dry_run=dry_run,
        wrote_files=not dry_run,
        sample=sample,
        compression=compression,
    )
