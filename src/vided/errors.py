from __future__ import annotations

from pathlib import Path


class VidedError(Exception):
    """Base class for expected vided errors."""


class ProjectError(VidedError):
    """Raised when a project file or project state is invalid."""


class ValidationError(VidedError, ValueError):
    """Raised for invalid media-domain inputs, including parsed settings and domain objects."""


class ExternalToolError(VidedError, RuntimeError):
    """Raised when an external media tool is missing or fails."""


def already_exists(label: str, path: Path) -> FileExistsError:
    """The overwrite refusal shared by commands that accept --overwrite."""
    return FileExistsError(f"{label} already exists: {path}. Use --overwrite to replace it.")
