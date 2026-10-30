from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import FrameSettings, ProjectConfig, parse_project_config, project_config_dict
from .errors import ValidationError
from .ffmpeg import probe_media
from .trim_timeline import TrimTimeline

PROJECT_FILE = "project.json"
_MISSING = object()


@dataclass(frozen=True)
class ProjectPaths:
    root: Path
    input_dir: Path
    work_dir: Path
    frames_dir: Path
    output_dir: Path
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


def project_paths(project_root: Path, original: Path) -> ProjectPaths:
    root = project_root.resolve()
    work_dir = root / "work"
    output_dir = root / "output"
    return ProjectPaths(
        root=root,
        input_dir=root / "input",
        work_dir=work_dir,
        frames_dir=work_dir / "frames",
        output_dir=output_dir,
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
            raise FileNotFoundError(f"Project not found: {path}")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationError(f"Cannot read {path}: {exc}") from exc
        config = parse_project_config(raw)
        return cls(project_paths(path.parent, config.original_path), config)

    @property
    def root(self) -> Path:
        return self.paths.root

    @property
    def timeline(self) -> TrimTimeline | None:
        return self.config.trim_timeline

    def require_timeline(self, message: str = "Run vided trim first") -> TrimTimeline:
        if self.config.trim_timeline is None:
            raise ValidationError(message)
        return self.config.trim_timeline

    def resolve(self, path: Path) -> Path:
        """User-supplied paths are project-relative unless absolute."""
        return path if path.is_absolute() else self.root / path

    def save(self) -> None:
        write_json(self.paths.project_json, project_config_dict(self.config))


def ensure_project_dirs(p: ProjectPaths) -> None:
    for directory in (p.input_dir, p.work_dir, p.frames_dir, p.output_dir):
        directory.mkdir(parents=True, exist_ok=True)


def read_json(path: Path, default: Any = _MISSING) -> Any:
    if not path.exists():
        if default is not _MISSING:
            return default
        raise FileNotFoundError(path)
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def create_project(
    source: Path,
    project_root: Path,
    *,
    frame_interval: float = 1.0,
    copy_input: bool = True,
    overwrite: bool = False,
) -> Project:
    from .redactions import new_project_redactions, save_redactions

    source = source.expanduser().resolve()
    project_root = project_root.expanduser().resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    if project_root.exists() and any(project_root.iterdir()) and not overwrite:
        raise FileExistsError(
            f"Project folder already exists and is not empty: {project_root}. "
            "Use --overwrite to reuse it."
        )

    frames = FrameSettings(interval_seconds=frame_interval)
    original_path = Path("input") / f"original{source.suffix.lower() or '.mp4'}"
    p = project_paths(project_root, original_path)
    ensure_project_dirs(p)
    if copy_input:
        if p.original.is_symlink():
            p.original.unlink()
        shutil.copy2(source, p.original)
    else:
        if p.original.exists() or p.original.is_symlink():
            p.original.unlink()
        p.original.symlink_to(source)

    config = ProjectConfig(
        original_path=original_path, video=probe_media(p.original), frames=frames
    )
    project = Project(p, config)
    project.save()
    save_redactions(project, new_project_redactions(config.video))
    return project
