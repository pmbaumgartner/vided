from __future__ import annotations

from pathlib import Path
import sys


class VidedError(Exception):
    """Base class for expected vided errors."""


class ValidationError(VidedError, ValueError):
    """Raised for invalid project files, settings, options, and domain objects."""


class ExternalToolError(VidedError, RuntimeError):
    """Raised when an external tool or optional dependency is missing or fails."""


def already_exists(label: str, path: Path) -> FileExistsError:
    """The overwrite refusal shared by commands that accept --overwrite."""
    return FileExistsError(f"{label} already exists: {path}. Use --overwrite to replace it.")


def warn(message: str) -> None:
    """Advisory output; every vided warning goes to stderr with this prefix."""
    print(f"warning: {message}", file=sys.stderr)
