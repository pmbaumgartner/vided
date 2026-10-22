from __future__ import annotations

from dataclasses import dataclass
from math import ceil, isfinite
import shutil
from pathlib import Path
from typing import Any

from .errors import ValidationError
from .ffmpeg import ensure_tool, ffmpeg_base_args, probe_media, run_command
from .project import load_project, project_paths, save_project, write_json
from .trim_timeline import project_timeline, timeline_fingerprint


@dataclass(frozen=True)
class FrameExtractionOptions:
    interval_seconds: float
    thumbnail_width: int

    def __post_init__(self) -> None:
        if not isfinite(self.interval_seconds) or self.interval_seconds <= 0:
            raise ValidationError("interval_seconds must be greater than 0 and finite")
        if self.thumbnail_width <= 0:
            raise ValidationError("thumbnail_width must be greater than 0")


def resolve_frame_extraction_options(
    cfg: dict[str, Any],
    *,
    interval_seconds: float | None = None,
    thumbnail_width: int | None = None,
    error_prefix: str = "",
) -> FrameExtractionOptions:
    frame_cfg: dict[str, Any] = cfg.get("frames", {})
    try:
        resolved_interval = float(
            frame_cfg.get("interval_seconds", 1.0) if interval_seconds is None else interval_seconds
        )
        resolved_width = int(
            frame_cfg.get("thumbnail_width", 640) if thumbnail_width is None else thumbnail_width
        )
        return FrameExtractionOptions(
            interval_seconds=resolved_interval,
            thumbnail_width=resolved_width,
        )
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValidationError(f"{error_prefix}{exc}") from exc


def frame_timestamps(duration: float, interval_seconds: float) -> list[float]:
    count = max(1, ceil(max(duration, 0.0) / interval_seconds))
    return [index * interval_seconds for index in range(count)]


def build_frame_extraction_command(
    source: Path,
    output: Path,
    *,
    timestamp: float,
    options: FrameExtractionOptions,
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


def generate_frames(
    project_root: Path,
    *,
    interval_seconds: float | None = None,
    thumbnail_width: int | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> Path:
    ensure_tool("ffmpeg")
    cfg = load_project(project_root)
    timeline = project_timeline(cfg)
    p = project_paths(project_root, config=cfg)
    trimmed = p.trimmed
    if not trimmed.exists():
        raise FileNotFoundError(f"Trimmed video not found: {trimmed}. Run `vided trim` first.")

    options = resolve_frame_extraction_options(
        cfg,
        interval_seconds=interval_seconds,
        thumbnail_width=thumbnail_width,
    )

    if not dry_run:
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
        run_command(cmd, dry_run=dry_run)
        if not dry_run and not file.is_file():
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

    if dry_run:
        return p.frames_json
    if not frames:
        raise ValidationError(f"No frames were extracted from {trimmed}")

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

    cfg.setdefault("frames", {})
    cfg["frames"].update(
        {
            "interval_seconds": options.interval_seconds,
            "thumbnail_width": options.thumbnail_width,
            "last_generated_count": len(frames),
        }
    )
    cfg["trimmed_video"] = info.as_dict()
    save_project(project_root, cfg)
    return p.frames_json
