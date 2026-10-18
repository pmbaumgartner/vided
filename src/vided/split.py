"""Cut the redacted final video into validated output-timeline sections."""

from __future__ import annotations

from pathlib import Path
import re
import unicodedata

from .encoding import video_encode_args
from .ffmpeg import (
    audio_encode_args,
    ensure_tool,
    ffmpeg_base_args,
    ffmpeg_input_args,
    ffmpeg_output_args,
    ffmpeg_seconds,
    run_command,
)
from .project import load_project, project_paths
from .sections import load_sections


def section_filename(number: int, title: str) -> str:
    normalized = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-") or "section"
    return f"{number:02d}-{slug}.mp4"


def split_project(
    project: Path, *, final_video: Path | None = None, overwrite: bool = False
) -> list[Path]:
    """Split a final render corresponding to the project's current output timeline."""
    sections = load_sections(project)
    config = load_project(project)
    p = project_paths(project, config=config)
    source = final_video if final_video is not None else p.output_dir / "final.mp4"
    if not source.is_absolute():
        source = p.root / source
    if not source.is_file():
        raise FileNotFoundError(f"Missing {source}. Run vided render first.")

    output_dir = p.output_dir / "sections"
    outputs = [
        output_dir / section_filename(number, section.title)
        for number, section in enumerate(sections, 1)
    ]
    # Check every destination before writing any part.
    for output in outputs:
        if not overwrite and (output.exists() or output.is_symlink()):
            raise FileExistsError(
                f"Output already exists: {output}. Use --overwrite to replace it."
            )

    ensure_tool("ffmpeg")
    render_config = config.get("render", {})
    output_dir.mkdir(parents=True, exist_ok=True)
    for section, output in zip(sections, outputs, strict=True):
        command = ffmpeg_base_args(overwrite=overwrite)
        command.extend(["-ss", ffmpeg_seconds(section.start)])
        command.extend(ffmpeg_input_args(source))
        command.extend(["-t", ffmpeg_seconds(section.duration)])
        command.extend(video_encode_args(render_config))
        command.extend(audio_encode_args(render_config))
        command.extend(ffmpeg_output_args(output, drop_non_media=True))
        run_command(command)
    return outputs
