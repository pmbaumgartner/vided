from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, overload

from .errors import ExternalToolError, ValidationError


@dataclass(frozen=True)
class MediaInfo:
    """What ffprobe reports about a file's first video and audio streams."""

    width: int
    height: int
    duration: float
    fps: float | None
    video_codec: str | None
    audio_codec: str | None
    has_audio: bool
    audio_sample_rate: int | None = None
    audio_channels: int | None = None
    file_size_bytes: int | None = None
    format_bitrate: int | None = None
    video_bitrate: int | None = None
    audio_bitrate: int | None = None


def ensure_tool(name: str) -> str:
    """The tool's path on PATH; run_command checks this before running anything."""
    resolved = shutil.which(name)
    if resolved is None:
        raise ExternalToolError(
            f"Required tool '{name}' was not found on PATH. Install it and try again."
        )
    return resolved


def ffmpeg_base_args(*, overwrite: bool) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-nostats",
        "-y" if overwrite else "-n",
    ]


def ffmpeg_output_args(output: Path, *, chapters_input: int | None = None) -> list[str]:
    """Write only mapped video/audio, with chapters from one input or none."""
    return [
        "-sn",
        "-dn",
        "-map_chapters",
        str(-1 if chapters_input is None else chapters_input),
        "-movflags",
        "+faststart",
        str(output),
    ]


@overload
def run_command(
    argv: list[str],
    *,
    cwd: Path | None = None,
    output: Literal["none"] = "none",
    dry_run: bool = False,
) -> subprocess.CompletedProcess[str]: ...


@overload
def run_command(
    argv: list[str],
    *,
    cwd: Path | None = None,
    output: Literal["text"],
    dry_run: bool = False,
) -> subprocess.CompletedProcess[str]: ...


@overload
def run_command(
    argv: list[str],
    *,
    cwd: Path | None = None,
    output: Literal["bytes"],
    dry_run: bool = False,
) -> subprocess.CompletedProcess[bytes]: ...


def run_command(
    argv: list[str],
    *,
    cwd: Path | None = None,
    output: Literal["none", "text", "bytes"] = "none",
    dry_run: bool = False,
) -> subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes]:
    """Run an external command with predictable output and error handling.

    A dry run prints the command; a real run first checks that its tool is installed.
    """

    printable = " ".join(argv)
    if dry_run:
        if output != "none":
            raise ValueError("dry_run is only supported when output='none'")
        print(f"[dry-run] {printable}")  # noqa: T201 - dry-run output is the command line
        return subprocess.CompletedProcess(argv, 0, "", "")

    ensure_tool(argv[0])
    text = output != "bytes"
    capture_output = output != "none"
    try:
        return subprocess.run(
            argv,
            cwd=str(cwd) if cwd else None,
            check=True,
            text=text,
            stdout=subprocess.PIPE if capture_output else None,
            stderr=subprocess.PIPE if capture_output else None,
        )
    except subprocess.CalledProcessError as exc:
        stderr = _command_output_text(exc.stderr)
        stdout = _command_output_text(exc.stdout)
        details = "\n".join(part for part in [stdout, stderr] if part.strip())
        raise ExternalToolError(f"Command failed: {printable}\n{details}".rstrip()) from exc


def _command_output_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value


def _parse_fraction(value: str | None) -> float | None:
    if not value or value == "0/0":
        return None
    if "/" in value:
        left, right = value.split("/", 1)
        try:
            denominator = float(right)
            if denominator == 0:
                return None
            return float(left) / denominator
        except ValueError:
            return None
    try:
        return float(value)
    except ValueError:
        return None


def _parse_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        if isinstance(value, int):
            parsed = value
        elif isinstance(value, str):
            parsed = int(value)
        else:
            return None
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def probe_media(path: Path) -> MediaInfo:
    """Return the basic media info this project needs."""

    result = run_command(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        output="text",
    )
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise ValidationError(f"No video stream found in {path}")

    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format", {})

    duration_raw = video.get("duration") or fmt.get("duration") or 0
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError):
        duration = 0.0

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)

    # Rotation metadata is not normalized: these are the encoded dimensions (see README).
    fps = _parse_fraction(video.get("avg_frame_rate")) or _parse_fraction(video.get("r_frame_rate"))

    return MediaInfo(
        width=width,
        height=height,
        duration=duration,
        fps=fps,
        video_codec=video.get("codec_name"),
        audio_codec=audio.get("codec_name") if audio else None,
        has_audio=audio is not None,
        audio_sample_rate=int(audio["sample_rate"]) if audio and audio.get("sample_rate") else None,
        audio_channels=int(audio["channels"]) if audio and audio.get("channels") else None,
        file_size_bytes=_parse_int(fmt.get("size")),
        format_bitrate=_parse_int(fmt.get("bit_rate")),
        video_bitrate=_parse_int(video.get("bit_rate")),
        audio_bitrate=_parse_int(audio.get("bit_rate")) if audio else None,
    )


def ffmpeg_decimal(value: float) -> str:
    """Six decimal places at most: seeks, durations, frame rates, and filter enable times."""
    return f"{float(value):.6f}".rstrip("0").rstrip(".") or "0"


def ffmpeg_number(value: float) -> str:
    """Full precision where rounding would move a cut: trim bounds and speed factors."""
    return str(int(value)) if float(value).is_integer() else str(value)
