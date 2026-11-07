"""Output media lifecycle: validated targets, sibling candidates, and publication."""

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

from .compression import (
    CompressionDecision,
    CompressionMode,
    CompressionPriority,
    SampleWindow,
    SizeEstimate,
    choose_smart_compression,
    compression_hint,
    format_size,
    smart_fps_cap,
)
from .config import EncodeSettings
from .errors import ValidationError, already_exists
from .ffmpeg import MediaInfo, ensure_tool, probe_media, run_command
from .filtergraph import write_filtergraph
from .media_command import MediaSpec, build_media_graph
from .project import Project, ProjectPaths


@dataclass(frozen=True)
class MediaResult:
    path: Path
    command: list[str] | None
    sample: SizeEstimate | None = None
    compression: CompressionDecision | None = None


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


def format_sample_estimate(estimate: SizeEstimate) -> str:
    return (
        f"Sample size: {format_size(estimate.sample_size_bytes)}; "
        f"estimated full size: {format_size(estimate.estimated_full_size_bytes)}"
    )


def ensure_output_not_larger(
    output: Path,
    reference: Path,
    *,
    allow_larger: bool,
    priority: CompressionPriority,
) -> None:
    if allow_larger:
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
        f"Use --allow-larger to keep it anyway. {compression_hint(priority)}"
    )


def validate_completed_media(info: MediaInfo) -> None:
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


def protected_project_paths(p: ProjectPaths) -> tuple[Path, ...]:
    """Authoritative project artifacts that a disposable sample must not replace."""
    return (
        p.original,
        p.trimmed,
        p.final,
        p.project_json,
        p.redactions_json,
        p.sections_json,
        p.overlays_json,
        p.transcript_json,
        p.transcript_md,
        p.frames_json,
    )


@dataclass(frozen=True)
class MediaTarget:
    """Where one trim or render writes: its `full_output`, or a disposable sample of it."""

    destination: Path
    full_output: Path
    sample_duration: float | None
    work_dir: Path


def media_target(
    paths: ProjectPaths,
    output: Path,
    *,
    sample_prefix: Path,
    sample_duration: float | None,
    sample_output: Path | None,
    smart: bool,
    overwrite: bool,
    dry_run: bool,
    exists_label: str,
) -> MediaTarget:
    """Check the destination before any media is prepared.

    Samples default to SAMPLE_PREFIX-sample-{current,smart}.mp4 and never replace
    the full output or another protected project artifact.
    """
    validate_sample_options(sample_duration, sample_output)
    duration = sample_duration_seconds(sample_duration)
    path = output
    if duration is not None:
        suffix = "smart" if smart else "current"
        default = sample_prefix.with_name(f"{sample_prefix.name}-sample-{suffix}.mp4")
        path = paths.root / (sample_output or default)
        protected = {item.resolve() for item in (output, *protected_project_paths(paths))}
        if path.resolve() in protected:
            raise ValidationError(
                "sample output cannot replace project artifacts or the full output"
            )
    if path.exists() and not overwrite and not dry_run:
        raise already_exists(exists_label, path)
    return MediaTarget(path, output, duration, paths.work_dir)


@dataclass(frozen=True)
class EncodeJob:
    """One prepared encode, the chapters its full output carries, and where to log its graph."""

    spec: MediaSpec
    encoding: EncodeSettings
    chapters: Path | None = None
    filtergraph_log: Path | None = None


def encode_media(
    target: MediaTarget,
    job: EncodeJob,
    *,
    compress: CompressionMode = "off",
    compression_priority: CompressionPriority = "compatibility",
    max_fps: float | None = None,
    allow_larger: bool = False,
    dry_run: bool = False,
    project_to_save: Project | None = None,
) -> MediaResult:
    """Encode a sibling candidate, validate it, then publish it with `project_to_save`.

    A smart-compressed full output larger than its source is refused unless
    `allow_larger`. Samples never save project metadata.
    """
    ensure_tool("ffmpeg")
    spec, encoding = job.spec, job.encoding
    decision = fps_cap = None
    if compress == "smart":
        fps_cap = smart_fps_cap(spec.info, max_fps=max_fps)
        decision = choose_smart_compression(
            spec.source,
            spec.info,
            encoding,
            sample_command=lambda candidate, destination, window: build_media_graph(
                spec, candidate.encoding, fps_cap=fps_cap
            ).command(destination, window=window),
            priority=compression_priority,
            output_fps=fps_cap,
            full_duration=spec.output_duration,
            sample_dir=target.work_dir / "compression-samples",
            sample_label=target.full_output.stem,
            dry_run=dry_run,
        )
        encoding = decision.candidate.encoding
    window = None if target.sample_duration is None else SampleWindow(0.0, target.sample_duration)
    graph = build_media_graph(spec, encoding, fps_cap=fps_cap, chapters=job.chapters)
    if dry_run:
        command = graph.command(target.destination, window=window)
        run_command(command, dry_run=True)
    else:
        with media_candidate(target.destination) as candidate:
            command = graph.command(candidate, window=window)
            if job.filtergraph_log is not None and graph.filtergraph is not None:
                write_filtergraph(job.filtergraph_log, graph.filtergraph)
            run_command(command)
            validate_completed_media(probe_media(candidate))
            if decision is not None and window is None:
                ensure_output_not_larger(
                    candidate,
                    spec.source,
                    allow_larger=allow_larger,
                    priority=compression_priority,
                )
            metadata = project_to_save if window is None else None
            publish_media(
                candidate,
                target.destination,
                metadata=None if metadata is None else metadata.paths.project_json,
                write_metadata=None if metadata is None else metadata.save,
            )
    sample = None
    if window is not None:
        size = None if dry_run else target.destination.stat().st_size
        sample = SizeEstimate(window.duration, spec.output_duration, size)
    return MediaResult(target.destination, command, sample, decision)
