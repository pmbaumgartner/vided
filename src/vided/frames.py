from __future__ import annotations

from math import ceil
import shutil
from pathlib import Path

from .config import FrameSettings
from .errors import ValidationError, already_exists
from .ffmpeg import ffmpeg_base_args, ffmpeg_decimal, probe_media, run_command
from .documents import read_document, write_json
from .project import Project


def frame_timestamps(duration: float, interval: float) -> list[float]:
    count = max(1, ceil(max(duration, 0.0) / interval))
    return [index * interval for index in range(count)]


def build_frame_extraction_command(
    source: Path,
    output: Path,
    *,
    timestamp: float,
    thumbnail_width: int,
    overwrite: bool,
) -> list[str]:
    # Accurate seek selects the first available frame at/after the requested time.
    # Use the same request for thumbnails and contact-sheet tiles, including when
    # the sampling interval is shorter than one video frame.
    return [
        *ffmpeg_base_args(overwrite=overwrite),
        "-ss",
        ffmpeg_decimal(timestamp),
        "-i",
        str(source),
        "-frames:v",
        "1",
        "-vf",
        f"scale={thumbnail_width}:-2",
        "-pix_fmt",
        "yuvj420p",
        "-q:v",
        "2",
        "-update",
        "1",
        str(output),
    ]


def frames_are_current(project: Project, frames: FrameSettings) -> bool:
    """Thumbnails exist for the current trim at the requested sampling."""
    p = project.paths
    if not p.frames_json.exists() or next(p.frames_dir.glob("frame_*.jpg"), None) is None:
        return False
    document = read_document(p.frames_json)
    timeline = project.timeline
    return (
        isinstance(document, dict)
        and document.get("trim_id") == (timeline.id if timeline is not None else None)
        and document.get("interval") == frames.interval
        and document.get("thumbnail_width") == frames.thumbnail_width
    )


def generate_frames(
    project: Project,
    *,
    frames: FrameSettings | None = None,
    overwrite: bool = False,
) -> Path:
    """Extract thumbnails of the trimmed video and describe them in frames.json."""
    p = project.paths
    trimmed = project.require_file(p.trimmed, "Trimmed video", "trim")
    settings = frames or project.config.frames

    if overwrite and p.frames_dir.exists():
        shutil.rmtree(p.frames_dir)
    elif next(p.frames_dir.glob("frame_*.jpg"), None) is not None:
        raise already_exists("Frames", p.frames_dir)
    p.frames_dir.mkdir(parents=True, exist_ok=True)

    info = probe_media(trimmed)
    timestamps = frame_timestamps(info.duration, settings.interval)
    extracted = []
    for idx, t in enumerate(timestamps):
        file = p.frames_dir / f"frame_{idx + 1:06d}.jpg"
        cmd = build_frame_extraction_command(
            trimmed,
            file,
            timestamp=t,
            thumbnail_width=settings.thumbnail_width,
            overwrite=overwrite,
        )
        run_command(cmd)
        if not file.is_file():
            # A final request may lie after the last video frame's presentation
            # time but before the container duration. Do not invent a frame.
            continue
        extracted.append(
            {
                "index": idx,
                "time": round(t, 6),
                "image": f"frames/{file.name}",
            }
        )

    if not extracted:
        raise ValidationError(f"No frames were extracted from {trimmed}")

    timeline = project.timeline
    frames_json = {
        "schema_version": 1,
        "trim_id": timeline.id if timeline is not None else None,
        "video": {"width": info.width, "height": info.height, "duration": info.duration},
        "interval": settings.interval,
        "thumbnail_width": settings.thumbnail_width,
        "frames": extracted,
    }
    write_json(p.frames_json, frames_json)
    return p.frames_json
