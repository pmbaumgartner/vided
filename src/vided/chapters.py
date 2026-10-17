"""FFmetadata chapters and lossless chapter remuxing."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from .ffmpeg import ensure_tool, ffmpeg_base_args, ffmpeg_input_args, run_command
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


def remux_chapters(
    source: Path,
    output: Path,
    metadata: Path,
    *,
    overwrite: bool = False,
    dry_run: bool = False,
) -> list[str]:
    """Remux directly on the copy path; replace in-place renders only after success."""
    ensure_tool("ffmpeg")
    in_place = source.resolve() == output.resolve()
    if not dry_run:
        if not source.is_file():
            raise FileNotFoundError(f"Video not found: {source}. Run `vided trim` first.")
        if output.exists() and not overwrite and not in_place:
            raise FileExistsError(
                f"Final video already exists: {output}. Use --overwrite to replace it."
            )
        output.parent.mkdir(parents=True, exist_ok=True)

    def run(destination: Path) -> list[str]:
        command = [
            *ffmpeg_base_args(overwrite=overwrite),
            *ffmpeg_input_args(source),
            "-f",
            "ffmetadata",
            *ffmpeg_input_args(metadata),
            "-map",
            "0",
            "-map_metadata",
            "0",
            "-map_chapters",
            "1",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(destination),
        ]
        run_command(command, dry_run=dry_run)
        return command

    if not in_place:
        return run(output)
    if dry_run:
        return run(output.with_stem(output.stem + ".chapters"))
    with TemporaryDirectory(prefix=".vided-chapters-", dir=output.parent) as directory:
        temporary = Path(directory) / output.name
        command = run(temporary)
        temporary.replace(output)
        return command
