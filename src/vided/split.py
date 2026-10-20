"""Cut the redacted final video into validated output-timeline sections."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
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

OWNERSHIP_MANIFEST = ".vided-sections.json"


def section_filename(number: int, title: str) -> str:
    normalized = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-") or "section"
    return f"{number:02d}-{slug}.mp4"


def split_project(
    project: Path, *, final_video: Path | None = None, overwrite: bool = False
) -> list[Path]:
    """Stage a complete owned set, then publish with rollback on rename failure."""
    sections = load_sections(project)
    config = load_project(project)
    p = project_paths(project, config=config)
    source = final_video if final_video is not None else p.output_dir / "final.mp4"
    if not source.is_absolute():
        source = p.root / source
    if not source.is_file():
        raise FileNotFoundError(f"Missing {source}. Run vided render first.")

    output_dir = p.output_dir / "sections"
    if output_dir.is_symlink():
        raise ValueError(f"Sections output directory must not be a symlink: {output_dir}")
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

    owned = _load_owned_section_names(output_dir)
    # Ownership covers files, never manually created directory trees.
    for name in set(owned) | {output.name for output in outputs} | {OWNERSHIP_MANIFEST}:
        candidate = output_dir / name
        if candidate.is_dir() and not candidate.is_symlink():
            raise IsADirectoryError(f"Section export cannot replace a directory: {candidate}")

    ensure_tool("ffmpeg")
    render_config = config.get("render", {})
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".sections-stage-", dir=output_dir.parent))
    try:
        if output_dir.exists():
            shutil.copytree(output_dir, staging, dirs_exist_ok=True, symlinks=True)
        for name in set(owned) | {output.name for output in outputs}:
            candidate = staging / name
            if candidate.exists() or candidate.is_symlink():
                candidate.unlink()
        for section, output in zip(sections, outputs, strict=True):
            command = ffmpeg_base_args(overwrite=overwrite)
            command.extend(["-ss", ffmpeg_seconds(section.start)])
            command.extend(ffmpeg_input_args(source))
            command.extend(["-t", ffmpeg_seconds(section.duration)])
            command.extend(video_encode_args(render_config))
            command.extend(audio_encode_args(render_config))
            command.extend(ffmpeg_output_args(staging / output.name, drop_non_media=True))
            run_command(command)
        staged_manifest = staging / OWNERSHIP_MANIFEST
        staged_manifest.unlink(missing_ok=True)
        staged_manifest.write_text(json.dumps([output.name for output in outputs]) + "\n")
        _publish_section_directory(staging, output_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return outputs


def _load_owned_section_names(output_dir: Path) -> list[str]:
    """Read the deletion boundary before staging or encoding any section."""
    manifest = output_dir / OWNERSHIP_MANIFEST
    if not manifest.exists() and not manifest.is_symlink():
        return []
    owned = json.loads(manifest.read_text())
    if not isinstance(owned, list) or any(
        not isinstance(name, str)
        or not name
        or name in {".", "..", OWNERSHIP_MANIFEST}
        or "/" in name
        or "\\" in name
        or "\0" in name
        for name in owned
    ):
        raise ValueError(f"Invalid sections ownership manifest: {manifest}")
    return owned


def _publish_section_directory(staging: Path, output_dir: Path) -> None:
    """Replace the complete set, retaining the prior set if rollback fails."""
    backup = None
    if output_dir.exists():
        backup = Path(tempfile.mkdtemp(prefix=".sections-backup-", dir=output_dir.parent))
        backup.rmdir()
        output_dir.rename(backup)
    try:
        staging.rename(output_dir)
    except OSError as publication_error:
        if backup is not None:
            try:
                backup.rename(output_dir)
            except OSError as rollback_error:
                raise RuntimeError(
                    f"Section publication failed ({publication_error}); rollback failed "
                    f"({rollback_error}). Recover the previous sections from {backup}"
                ) from rollback_error
        raise
    if backup is not None:
        shutil.rmtree(backup)
