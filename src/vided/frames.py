from __future__ import annotations

from dataclasses import replace
from math import ceil
import shutil
from pathlib import Path

from .config import FrameSettings
from .errors import ValidationError
from .ffmpeg import ensure_tool, ffmpeg_base_args, probe_media, run_command
from .project import Project, read_json, write_json
from .trim_timeline import timeline_fingerprint


def frame_timestamps(duration: float, interval_seconds: float) -> list[float]:
    count = max(1, ceil(max(duration, 0.0) / interval_seconds))
    return [index * interval_seconds for index in range(count)]


def build_frame_extraction_command(
    source: Path,
    output: Path,
    *,
    timestamp: float,
    options: FrameSettings,
    overwrite: bool,
) -> list[str]:
    # Accurate seek selects the first available frame at/after the requested time.
    # Use the same request for thumbnails and contact-sheet tiles, including when
    # the sampling interval is shorter than one video frame.
    return [
        *ffmpeg_base_args(overwrite=overwrite),
        "-ss",
        f"{timestamp:.6f}",
        "-i",
        str(source),
        "-frames:v",
        "1",
        "-vf",
        f"scale={options.thumbnail_width}:-2",
        "-pix_fmt",
        "yuvj420p",
        "-q:v",
        "2",
        "-update",
        "1",
        str(output),
    ]


def frames_are_current(project: Project, settings: FrameSettings) -> bool:
    """Thumbnails exist for the current trim at the requested sampling."""
    p = project.paths
    if not p.frames_json.exists() or next(p.frames_dir.glob("frame_*.jpg"), None) is None:
        return False
    frames = read_json(p.frames_json)
    timeline = project.timeline
    return (
        frames.get("trim_timeline")
        == (timeline_fingerprint(timeline) if timeline is not None else None)
        and frames.get("interval_seconds") == settings.interval_seconds
        and frames.get("thumbnail_width") == settings.thumbnail_width
    )


def generate_frames(
    project: Project,
    *,
    settings: FrameSettings | None = None,
    overwrite: bool = False,
) -> Path:
    """Extract thumbnails; new sampling settings become the project's frame settings."""
    ensure_tool("ffmpeg")
    p = project.paths
    trimmed = p.trimmed
    if not trimmed.exists():
        raise FileNotFoundError(f"Trimmed video not found: {trimmed}. Run `vided trim` first.")
    options = settings or project.config.frames

    if overwrite and p.frames_dir.exists():
        shutil.rmtree(p.frames_dir)
    elif next(p.frames_dir.glob("frame_*.jpg"), None) is not None:
        raise FileExistsError(
            f"Frames already exist in {p.frames_dir}. Use --overwrite to regenerate them."
        )
    p.frames_dir.mkdir(parents=True, exist_ok=True)

    info = probe_media(trimmed)
    timestamps = frame_timestamps(info.duration, options.interval_seconds)
    frames = []
    for idx, t in enumerate(timestamps):
        file = p.frames_dir / f"frame_{idx + 1:06d}.jpg"
        cmd = build_frame_extraction_command(
            trimmed, file, timestamp=t, options=options, overwrite=overwrite
        )
        run_command(cmd)
        if not file.is_file():
            # A final request may lie after the last video frame's presentation
            # time but before the container duration. Do not invent a frame.
            continue
        frames.append(
            {
                "index": idx,
                "time": round(t, 6),
                "image": f"frames/{file.name}",
            }
        )

    if not frames:
        raise ValidationError(f"No frames were extracted from {trimmed}")

    timeline = project.timeline
    frames_json = {
        "schema_version": 1,
        "trim_timeline": timeline_fingerprint(timeline) if timeline is not None else None,
        "video": {
            "path": str(trimmed),
            "width": info.width,
            "height": info.height,
            "duration": info.duration,
        },
        "interval_seconds": options.interval_seconds,
        "thumbnail_width": options.thumbnail_width,
        "frames": frames,
    }
    write_json(p.frames_json, frames_json)
    if options != project.config.frames:
        # Contact sheets sample at the same interval as the UI's latest thumbnails.
        replace(project, config=replace(project.config, frames=options)).save()
    return p.frames_json
