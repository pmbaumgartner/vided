"""Cut the redacted final video into validated output-timeline sections."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import re
import unicodedata

from .config import EncodeSettings
from .errors import PublicationError, ValidationError, already_exists
from .ffmpeg import ffmpeg_base_args, ffmpeg_decimal, ffmpeg_output_args, run_command
from .media_command import audio_encode_args, video_encode_args
from .project import Project
from .sections import Section, require_sections

OWNERSHIP_MANIFEST = ".vided-sections.json"


def section_filename(number: int, title: str) -> str:
    normalized = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-") or "section"
    return f"{number:02d}-{slug}.mp4"


def _section_command(
    source: Path, section: Section, encoding: EncodeSettings, output: Path
) -> list[str]:
    return [
        *ffmpeg_base_args(overwrite=True),
        "-ss",
        ffmpeg_decimal(section.start),
        "-i",
        str(source),
        "-t",
        ffmpeg_decimal(section.duration),
        *video_encode_args(encoding),
        *audio_encode_args(encoding, reencode=True),
        *ffmpeg_output_args(output),
    ]


def split_project(
    project: Project,
    *,
    final_video: Path | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> list[Path]:
    """Stage a complete owned set, then publish with rollback on rename failure.

    A dry run prints each section's ffmpeg command and writes nothing.
    """
    sections = require_sections(project)
    p = project.paths
    final = p.final if final_video is None else final_video.resolve()
    source = project.require_file(final, "Final video", "render")
    encoding = project.config.encoding

    output_dir = p.sections_dir
    if output_dir.is_symlink():
        raise ValidationError(f"Sections output directory must not be a symlink: {output_dir}")
    outputs = [
        output_dir / section_filename(number, section.title)
        for number, section in enumerate(sections, 1)
    ]
    if dry_run:
        for section, output in zip(sections, outputs, strict=True):
            run_command(_section_command(source, section, encoding, output), dry_run=True)
        return outputs
    # Check every destination before writing any part.
    for output in outputs:
        if not overwrite and (output.exists() or output.is_symlink()):
            raise already_exists("Section video", output)

    owned = _load_owned_section_names(output_dir)
    # Ownership covers files, never manually created directory trees.
    for name in set(owned) | {output.name for output in outputs} | {OWNERSHIP_MANIFEST}:
        candidate = output_dir / name
        if candidate.is_dir() and not candidate.is_symlink():
            raise ValidationError(f"Section export cannot replace a directory: {candidate}")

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
            run_command(_section_command(source, section, encoding, staging / output.name))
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
    try:
        owned = json.loads(manifest.read_text())
    except ValueError as exc:
        raise ValidationError(f"Invalid sections ownership manifest: {manifest}") from exc
    if not isinstance(owned, list) or any(
        not isinstance(name, str)
        or not name
        or name in {".", "..", OWNERSHIP_MANIFEST}
        or "/" in name
        or "\\" in name
        or "\0" in name
        for name in owned
    ):
        raise ValidationError(f"Invalid sections ownership manifest: {manifest}")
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
                raise PublicationError(
                    f"Section publication failed ({publication_error}); rollback failed "
                    f"({rollback_error}). Recover the previous sections from {backup}"
                ) from rollback_error
        raise
    if backup is not None:
        shutil.rmtree(backup)
