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
from .ffmpeg import VideoInfo

if TYPE_CHECKING:
    from .compression import CompressionDecision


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
    if duration <= 0:
        raise ValidationError("sample duration must be greater than 0 seconds")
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
