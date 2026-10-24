from __future__ import annotations

import math
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Mapping

from .errors import ValidationError
from .ffmpeg import VideoInfo, probe_media

if TYPE_CHECKING:
    from .compression import CompressionDecision
    from .project import ProjectPaths


@dataclass(frozen=True)
class SampleEstimate:
    path: Path
    sample_duration: float
    full_duration: float
    sample_size_bytes: int | None
    estimated_full_size_bytes: int | None


@dataclass(frozen=True)
class MediaResult:
    path: Path
    command: list[str] | None
    dry_run: bool
    wrote_files: bool
    sample: SampleEstimate | None = None
    compression: CompressionDecision | None = None


def video_encode_args(render_config: Mapping[str, Any]) -> list[str]:
    video_codec = str(render_config.get("video_codec", "libx264"))
    crf = str(render_config.get("crf", 16))
    preset = str(render_config.get("preset", "medium"))
    pix_fmt = str(render_config.get("pixel_format", "yuv420p"))
    video_tag = render_config.get("video_tag")

    args = ["-c:v", video_codec]
    if video_codec in {"libx264", "libx265", "libsvtav1"}:
        args.extend(["-crf", crf, "-preset", preset])
    if pix_fmt:
        args.extend(["-pix_fmt", pix_fmt])
    if video_tag:
        args.extend(["-tag:v", str(video_tag)])
    return args


def sample_duration_seconds(value: float | int | None) -> float | None:
    if value is None:
        return None
    duration = float(value)
    if not math.isfinite(duration) or duration <= 0:
        raise ValidationError("sample duration must be finite and greater than 0 seconds")
    return duration


def validate_sample_options(sample_duration: float | None, sample_output: Path | None) -> None:
    if sample_output is not None and sample_duration is None:
        raise ValidationError("--sample-output requires --sample-duration (in seconds)")


def sample_output_path(
    *,
    requested: Path | None,
    default_dir: Path,
    label: str,
    suffix: str = "current",
) -> Path:
    if requested is not None:
        return requested
    return default_dir / f"{label}-sample-{suffix}.mp4"


def build_sample_estimate(
    path: Path,
    *,
    sample_duration: float,
    full_duration: float,
    dry_run: bool,
) -> SampleEstimate:
    if dry_run or not path.exists():
        return SampleEstimate(
            path=path,
            sample_duration=sample_duration,
            full_duration=full_duration,
            sample_size_bytes=None,
            estimated_full_size_bytes=None,
        )

    sample_size = path.stat().st_size
    measured_duration = (
        min(sample_duration, full_duration) if full_duration > 0 else sample_duration
    )
    if measured_duration <= 0:
        estimated_size = None
    else:
        estimated_size = round(sample_size * (full_duration / measured_duration))
    return SampleEstimate(
        path=path,
        sample_duration=sample_duration,
        full_duration=full_duration,
        sample_size_bytes=sample_size,
        estimated_full_size_bytes=estimated_size,
    )


def format_size(size_bytes: int | None) -> str:
    if size_bytes is None:
        return "unknown"
    units = ["B", "KiB", "MiB", "GiB"]
    value = float(size_bytes)
    unit = units[0]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            break
        value /= 1024
    if unit == "B":
        return f"{int(value)} {unit}"
    return f"{value:.1f} {unit}"


def format_sample_estimate(estimate: SampleEstimate) -> str:
    return (
        f"Sample size: {format_size(estimate.sample_size_bytes)}; "
        f"estimated full size: {format_size(estimate.estimated_full_size_bytes)}"
    )


def ensure_output_not_larger(
    output: Path,
    reference: Path,
    *,
    allow_larger: bool,
    dry_run: bool,
) -> None:
    if allow_larger or dry_run:
        return
    if not output.exists() or not reference.exists():
        return

    output_size = output.stat().st_size
    reference_size = reference.stat().st_size
    if output_size <= reference_size:
        return

    raise ValidationError(
        "compressed output would be larger than its source "
        f"({format_size(output_size)} > {format_size(reference_size)}). "
        "Use --allow-larger to keep it anyway, or try --compression-priority size "
        "or a lower --max-fps."
    )


def validate_completed_media(info: VideoInfo) -> None:

    if (
        not math.isfinite(info.duration)
        or info.duration <= 0
        or info.width <= 0
        or info.height <= 0
    ):
        raise ValidationError("completed media must contain video and a positive finite duration")


def publish_media(
    candidate: Path,
    output: Path,
    *,
    metadata: Path | None = None,
    write_metadata: Callable[[], None] | None = None,
) -> None:
    """Publish with local rollback; retain sibling backups if recovery fails.

    This protects caught I/O failures, not process termination or concurrent writers.
    """
    backups: list[tuple[Path, Path | None]] = []
    recovery_failed = False
    metadata_started = False
    try:
        for path in [output, *([metadata] if metadata is not None else [])]:
            backup = None
            if path.exists():
                fd, name = tempfile.mkstemp(prefix=f".{path.name}.recovery-", dir=path.parent)
                os.close(fd)
                backup = Path(name)
            backups.append((path, backup))
            if backup is not None:
                shutil.copy2(path, backup)
        try:
            if write_metadata is not None:
                metadata_started = True
                write_metadata()
            candidate.replace(output)
        except Exception:
            for path, backup in reversed(backups):
                # os.replace is atomic: on failure the accepted output is untouched.
                if path == output or not metadata_started:
                    continue
                try:
                    if backup is None:
                        path.unlink(missing_ok=True)
                    else:
                        shutil.copy2(backup, path)
                except Exception as recovery_error:
                    recovery_failed = True
                    raise RuntimeError(
                        f"Publication rollback failed; recovery backups retained: {backups}"
                    ) from recovery_error
            raise
    finally:
        if not recovery_failed:
            for _, backup in backups:
                if backup is not None:
                    _cleanup_backup(backup)


@contextmanager
def media_candidate(output: Path) -> Iterator[Path]:
    """An isolated same-filesystem destination, automatically cleaned on failure."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=f".{output.stem}-candidate-", dir=output.parent) as directory:
        yield Path(directory) / output.name


def _cleanup_backup(backup: Path) -> None:
    try:
        backup.unlink(missing_ok=True)
    except OSError as exc:
        print(f"warning: recovery backup retained at {backup}: {exc}", file=sys.stderr)


@dataclass(frozen=True)
class PreparedMediaJob:
    """Prepared inputs and callbacks; a None command denotes caller-owned copying."""

    source: Path
    source_info: VideoInfo | None
    render_config: dict[str, Any]
    full_duration: float
    build_command: Callable[[dict[str, Any], Path, float | None], tuple[Path, list[str] | None]]
    execute: Callable[[Path, list[str] | None], object]


@dataclass(frozen=True)
class OutputMediaPaths:
    output: Path
    root: Path
    work_dir: Path
    sample_dir: Path
    sample_label: str
    compression_label: str | None = None
    protected_paths: tuple[Path, ...] = ()


def protected_project_paths(p: ProjectPaths) -> tuple[Path, ...]:
    """Authoritative project artifacts that a disposable sample must not replace."""
    return (
        p.original,
        p.trimmed,
        p.output_dir / "final.mp4",
        p.project_json,
        p.redactions_json,
        p.sections_json,
        p.root / "overlays.json",
        p.transcript_json,
        p.transcript_md,
        p.frames_json,
    )


def run_output_media(
    *,
    paths: OutputMediaPaths | Callable[[], OutputMediaPaths],
    prepare: Callable[[float | None, str], PreparedMediaJob],
    sample_duration: float | None = None,
    sample_output: Path | None = None,
    sample_collision_error: str,
    exists_label: str,
    compress: str = "off",
    compression_priority: str = "compatibility",
    max_fps: float | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
    allow_larger: bool = False,
    metadata: Path | None = None,
    write_metadata: Callable[[VideoInfo, Path], None] | None = None,
) -> MediaResult:
    """Validate before preparation, then execute and atomically publish a candidate.

    Metadata receives probed candidate info and the public path; samples never
    update metadata. Execution callbacks own tools and caller-specific assets.
    """
    # Compression imports encoding's argument helpers.
    from .compression import (
        choose_smart_compression,
        normalize_compression_mode,
        normalize_compression_priority,
        output_sample_command,
        render_config_with_compression,
    )
    from .ffmpeg import run_command

    validate_sample_options(sample_duration, sample_output)
    duration = sample_duration_seconds(sample_duration)
    mode = normalize_compression_mode(compress)
    priority = normalize_compression_priority(compression_priority)
    resolved = paths if isinstance(paths, OutputMediaPaths) else paths()
    output = resolved.output
    if duration is not None:
        final_output = output
        output = sample_output_path(
            requested=sample_output,
            default_dir=resolved.sample_dir,
            label=resolved.sample_label,
            suffix="smart" if mode == "smart" else "current",
        )
        if not output.is_absolute():
            output = resolved.root / output
        if output.resolve() in {
            path.resolve() for path in (final_output, *resolved.protected_paths)
        }:
            raise ValidationError(sample_collision_error)
    if output.exists() and not overwrite and not dry_run:
        raise FileExistsError(
            f"{exists_label} already exists: {output}. Use --overwrite to replace it."
        )
    job = prepare(duration, mode)
    config = job.render_config
    decision = None
    if mode == "smart":
        assert job.source_info is not None

        def sample_command(encoding, destination, window):
            command = job.build_command({**config, **encoding}, destination, None)[1]
            assert command is not None
            return output_sample_command(command, window)

        decision = choose_smart_compression(
            job.source,
            job.source_info,
            config,
            sample_command=sample_command,
            priority=priority,
            max_fps=max_fps,
            full_duration=job.full_duration,
            sample_dir=resolved.work_dir / "compression-samples",
            sample_label=resolved.compression_label or output.stem,
            dry_run=dry_run,
            runner=lambda cmd: run_command(cmd, dry_run=False),
        )
        config = render_config_with_compression(config, decision)

    def execute(destination):
        rendered, command = job.build_command(config, destination, duration)
        job.execute(rendered, command)
        return command

    if dry_run:
        command = execute(output)
    else:
        with media_candidate(output) as candidate:
            command = execute(candidate)
            info = probe_media(candidate)
            validate_completed_media(info)
            if decision is not None and duration is None:
                ensure_output_not_larger(
                    candidate, job.source, allow_larger=allow_larger, dry_run=False
                )
            publish_media(
                candidate,
                output,
                metadata=metadata if duration is None else None,
                write_metadata=(lambda: write_metadata(info, output))
                if write_metadata is not None and duration is None
                else None,
            )
    sample = (
        None
        if duration is None
        else build_sample_estimate(
            output, sample_duration=duration, full_duration=job.full_duration, dry_run=dry_run
        )
    )
    return MediaResult(output, command, dry_run, not dry_run, sample, decision)
