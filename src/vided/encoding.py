"""Output media lifecycle: validated targets, sibling candidates, and publication."""

from __future__ import annotations

import math
import os
import shutil
import tempfile
from collections.abc import Iterator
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
from .errors import PublicationError, ValidationError, already_exists, warn
from .ffmpeg import MediaInfo, ffmpeg_decimal, probe_media, run_command
from .filtergraph import write_filtergraph
from .media_command import MediaSpec, build_media_graph
from .project import Project, ProjectPaths


@dataclass(frozen=True)
class OutputOptions:
    """How one trim or render writes its output, or a disposable sample of it.

    These are per-run choices, never project settings, so nothing saves them.
    """

    compress: CompressionMode = "off"
    compression_priority: CompressionPriority = "compatibility"
    max_fps: float | None = None
    sample_start: float | None = None
    sample_duration: float | None = None
    sample_output: Path | None = None
    allow_larger: bool = False

    def __post_init__(self) -> None:
        if self.max_fps is not None and self.compress != "smart":
            raise ValidationError("--max-fps requires --compress smart")
        if self.sample_duration is None:
            for name in ("sample_start", "sample_output"):
                if getattr(self, name) is not None:
                    flag = "--" + name.replace("_", "-")
                    raise ValidationError(f"{flag} requires --sample-duration")
            return
        if not math.isfinite(self.sample_duration) or self.sample_duration <= 0:
            raise ValidationError("sample duration must be finite and greater than 0 seconds")
        start = self.sample_start
        if start is not None and (not math.isfinite(start) or start < 0):
            raise ValidationError("sample start must be finite and non-negative")

    @property
    def window(self) -> SampleWindow | None:
        """The output-time span a sample covers, or None for a full output."""
        if self.sample_duration is None:
            return None
        return SampleWindow(self.sample_start or 0.0, self.sample_duration)


@dataclass(frozen=True)
class MediaResult:
    path: Path
    command: list[str] | None
    sample: SizeEstimate | None = None
    compression: CompressionDecision | None = None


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


def publish_media(candidate: Path, output: Path, *, save_project: Project | None = None) -> None:
    """Replace `output` with `candidate`, saving `save_project` with it as one change.

    Local rollback restores project.json if publishing fails, and sibling backups are
    kept if recovery fails. This protects caught I/O failures, not process termination
    or concurrent writers.
    """
    metadata = None if save_project is None else save_project.paths.project_json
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
            if save_project is not None:
                metadata_started = True
                save_project.save()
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
                    raise PublicationError(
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
        warn(f"recovery backup retained at {backup}: {exc}")


@dataclass(frozen=True)
class MediaTarget:
    """Where one trim or render writes: its `full_output`, or a disposable sample of it."""

    destination: Path
    full_output: Path
    options: OutputOptions
    compression_samples_dir: Path


def media_target(  # noqa: PLR0913 - keyword-only
    paths: ProjectPaths,
    output: Path,
    *,
    sample_prefix: Path,
    options: OutputOptions,
    overwrite: bool,
    dry_run: bool,
    exists_label: str,
) -> MediaTarget:
    """Check the destination before any media is prepared.

    Samples default to SAMPLE_PREFIX-sample-{current,smart}.mp4 and never replace
    the full output or another project file.
    """
    path = output.resolve()
    if options.window is not None:
        suffix = "smart" if options.compress == "smart" else "current"
        default = sample_prefix.with_name(f"{sample_prefix.name}-sample-{suffix}.mp4")
        path = (options.sample_output or default).resolve()
        protected = {item.resolve() for item in (output, *paths.files())}
        if path in protected:
            raise ValidationError("sample output cannot replace a project file or the full output")
    if path.exists() and not overwrite and not dry_run:
        raise already_exists(exists_label, path)
    return MediaTarget(path, output.resolve(), options, paths.compression_samples_dir)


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
    dry_run: bool = False,
    save_project: Project | None = None,
) -> MediaResult:
    """Encode a sibling candidate, validate it, then publish it with `save_project`.

    A smart-compressed full output larger than its source is refused unless
    `allow_larger`. Samples never save the project.
    """
    options = target.options
    spec, encoding = job.spec, job.encoding
    window = options.window
    if window is not None:
        remaining = spec.output_duration - window.start
        if remaining <= 0:
            raise ValidationError(
                "sample start must be before the end of the output "
                f"({ffmpeg_decimal(spec.output_duration)}s)"
            )
        window = SampleWindow(window.start, min(window.duration, remaining))
    decision = fps_cap = None
    if options.compress == "smart":
        fps_cap = smart_fps_cap(spec.media_info, max_fps=options.max_fps)
        decision = choose_smart_compression(
            spec.source,
            spec.media_info,
            encoding,
            sample_command=lambda candidate, destination, sample: build_media_graph(
                spec, candidate.encoding, fps_cap=fps_cap
            ).command(destination, window=sample),
            priority=options.compression_priority,
            output_fps=fps_cap,
            full_duration=spec.output_duration,
            sample_dir=target.compression_samples_dir,
            sample_label=target.full_output.stem,
            dry_run=dry_run,
        )
        encoding = decision.candidate.encoding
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
                    allow_larger=options.allow_larger,
                    priority=options.compression_priority,
                )
            publish_media(
                candidate,
                target.destination,
                save_project=save_project if window is None else None,
            )
    sample = None
    if window is not None:
        size = None if dry_run else target.destination.stat().st_size
        sample = SizeEstimate(window.duration, spec.output_duration, size)
    return MediaResult(target.destination, command, sample, decision)
