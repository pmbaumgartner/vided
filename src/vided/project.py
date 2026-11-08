from __future__ import annotations

from dataclasses import dataclass, fields, replace
from pathlib import Path
import shutil
from typing import Any, Literal

from .config import FrameSettings, ProjectConfig, parse_project_config
from .documents import read_document, write_json
from .errors import AlreadyExistsError, MissingFileError, ValidationError, command_hint
from .ffmpeg import probe_media
from .redactions import RedactionDocument, save_redactions
from .trim_timeline import TrimTimeline

PROJECT_FILE = "project.json"


@dataclass(frozen=True)
class ProjectPaths:
    """Every path vided reads or writes in a project; `*_dir` fields are directories."""

    root: Path
    input_dir: Path
    work_dir: Path
    output_dir: Path
    frames_dir: Path
    overlays_dir: Path
    compression_samples_dir: Path
    overlay_previews_dir: Path
    sections_dir: Path
    original: Path
    trimmed: Path
    final: Path
    project_json: Path
    redactions_json: Path
    sections_json: Path
    overlays_json: Path
    transcript_json: Path
    transcript_md: Path
    transcribe_wav: Path
    frames_json: Path
    filtergraph: Path
    chapters: Path
    vad_ranges_json: Path
    vad_wav: Path

    def contact_sheet(self, source: Literal["trimmed", "final"]) -> Path:
        return self.output_dir / f"contact-sheet-{source}.jpg"

    def contact_sheet_frames_dir(self, source: Literal["trimmed", "final"]) -> Path:
        return self.work_dir / f"contact-sheet-{source}"

    def files(self) -> tuple[Path, ...]:
        """Every fixed file path; disposable samples must not replace any of them."""
        return tuple(
            getattr(self, item.name)
            for item in fields(self)
            if item.name != "root" and not item.name.endswith("_dir")
        )


def project_paths(project_root: Path, original: Path) -> ProjectPaths:
    root = project_root.resolve()
    work_dir = root / "work"
    output_dir = root / "output"
    return ProjectPaths(
        root=root,
        input_dir=root / "input",
        work_dir=work_dir,
        output_dir=output_dir,
        frames_dir=work_dir / "frames",
        overlays_dir=work_dir / "overlays",
        compression_samples_dir=work_dir / "compression-samples",
        overlay_previews_dir=output_dir / "overlay-previews",
        sections_dir=output_dir / "sections",
        original=root / original,
        trimmed=work_dir / "trimmed.mp4",
        final=output_dir / "final.mp4",
        project_json=root / PROJECT_FILE,
        redactions_json=root / "redactions.json",
        sections_json=root / "sections.json",
        overlays_json=root / "overlays.json",
        transcript_json=work_dir / "transcript.json",
        transcript_md=work_dir / "transcript.md",
        transcribe_wav=work_dir / "transcribe.wav",
        frames_json=work_dir / "frames" / "frames.json",
        filtergraph=work_dir / "filtergraph.txt",
        chapters=work_dir / "chapters.ffmeta",
        vad_ranges_json=work_dir / "vad_ranges.json",
        vad_wav=work_dir / "vad.wav",
    )


@dataclass(frozen=True)
class Project:
    """One validated snapshot of a project folder and its project.json."""

    paths: ProjectPaths
    config: ProjectConfig

    @classmethod
    def load(cls, project_root: Path) -> Project:
        path = project_root.resolve() / PROJECT_FILE
        if not path.exists():
            raise MissingFileError(f"Project not found: {path}")
        config = parse_project_config(read_document(path))
        return cls(project_paths(path.parent, config.original_path), config)

    @classmethod
    def create(
        cls,
        source: Path,
        project_root: Path,
        *,
        frames: FrameSettings = FrameSettings(),
        copy_input: bool = True,
        overwrite: bool = False,
        dry_run: bool = False,
    ) -> Project:
        """Copy or link `source` into a new project folder; a dry run writes nothing."""
        source = source.expanduser().resolve()
        project_root = project_root.expanduser().resolve()
        if not source.exists():
            raise MissingFileError(f"Input video not found: {source}")
        if project_root.exists() and any(project_root.iterdir()) and not overwrite and not dry_run:
            raise AlreadyExistsError(
                f"Project folder already exists and is not empty: {project_root}. "
                "Use --overwrite to reuse it."
            )

        original_path = Path("input") / f"original{source.suffix.lower() or '.mp4'}"
        p = project_paths(project_root, original_path)
        if dry_run:
            return cls(
                p, ProjectConfig(original_path=original_path, media_info=probe_media(source))
            )
        for directory in (p.input_dir, p.work_dir, p.frames_dir, p.output_dir):
            directory.mkdir(parents=True, exist_ok=True)
        if copy_input:
            if p.original.is_symlink():
                p.original.unlink()
            shutil.copy2(source, p.original)
        else:
            if p.original.exists() or p.original.is_symlink():
                p.original.unlink()
            p.original.symlink_to(source)

        config = ProjectConfig(
            original_path=original_path, media_info=probe_media(p.original), frames=frames
        )
        project = cls(p, config)
        project.save()
        save_redactions(project, RedactionDocument(config.media_info))
        return project

    @property
    def root(self) -> Path:
        return self.paths.root

    @property
    def timeline(self) -> TrimTimeline | None:
        return self.config.trim_timeline

    def with_config(self, **changes: Any) -> Project:
        """This project with some project.json settings replaced; nothing is saved."""
        return replace(self, config=replace(self.config, **changes))

    def hint(self, command: str, *options: str) -> str:
        """A runnable command for this project, for messages."""
        return command_hint(command, self.root, *options)

    def require_timeline(self, message: str | None = None) -> TrimTimeline:
        if self.config.trim_timeline is None:
            raise ValidationError(message or f"Run {self.hint('trim')} first")
        return self.config.trim_timeline

    def require_file(self, path: Path, label: str, command: str | None = None) -> Path:
        """`path`, or an error naming it and the vided command that creates it."""
        if not path.is_file():
            hint = f" Run {self.hint(command)} first." if command else ""
            raise MissingFileError(f"{label} not found: {path}.{hint}")
        return path

    def save(self) -> None:
        write_json(self.paths.project_json, self.config.as_dict())
