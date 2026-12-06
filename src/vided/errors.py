"""Every expected failure is a VidedError, so the CLI can report it without a traceback."""

from __future__ import annotations

import shlex
import sys
from pathlib import Path


class VidedError(Exception):
    """Base class for expected vided errors."""


class ValidationError(VidedError, ValueError):
    """Raised for invalid project files, settings, options, and domain objects."""


class StaleDocumentError(ValidationError):
    """Raised when a redaction editor view was made for a different trim."""


class ExternalToolError(VidedError, RuntimeError):
    """Raised when an external tool or optional dependency is missing or fails."""


class AlreadyExistsError(VidedError, FileExistsError):
    """Raised instead of replacing an output without --overwrite."""


class MissingFileError(VidedError, FileNotFoundError):
    """Raised when an input file a command needs does not exist."""


class PublicationError(VidedError, RuntimeError):
    """Raised when publishing an output failed and rollback could not restore the old one."""


def already_exists(label: str, path: Path) -> AlreadyExistsError:
    """The overwrite refusal shared by commands that accept --overwrite."""
    return AlreadyExistsError(f"{label} already exists: {path}. Use --overwrite to replace it.")


def command_hint(command: str, project: Path, *options: str) -> str:
    """A runnable vided command for a message, such as `vided trim 'my video' --detector vad`."""
    return "`" + " ".join(["vided", command, shlex.quote(str(project)), *options]) + "`"


def warn(message: str) -> None:
    """Advisory output; every vided warning goes to stderr with this prefix."""
    print(f"warning: {message}", file=sys.stderr)  # noqa: T201 - the one warning sink
