"""FFmetadata chapters and the stream-copy remux that adds them to unprocessed media."""

from __future__ import annotations

from pathlib import Path

from .ffmpeg import ffmpeg_base_args, ffmpeg_output_args
from .sections import Section


def format_chapters(sections: list[Section]) -> str:
    lines = [";FFMETADATA1"]
    for section in sections:
        title = "".join("\\" + char if char in "=;#\\\r\n" else char for char in section.title)
        lines.extend(
            [
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={round(section.start * 1000)}",
                f"END={round(section.end * 1000)}",
                f"title={title}",
            ]
        )
    return "\n".join(lines) + "\n"


def chapter_remux_command(source: Path, metadata: Path, output: Path) -> list[str]:
    """Copy every media stream of `source` unchanged, with chapters from `metadata`."""
    return [
        *ffmpeg_base_args(overwrite=True),
        "-i",
        str(source),
        "-f",
        "ffmetadata",
        "-i",
        str(metadata),
        "-map",
        "0",
        "-map_metadata",
        "0",
        "-c",
        "copy",
        *ffmpeg_output_args(output, chapters_input=1),
    ]
