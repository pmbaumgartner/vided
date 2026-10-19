"""Shared envelope and freshness checks for output-timeline documents."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

from .errors import ValidationError
from .project import read_json
from .trim_timeline import TrimTimeline, timeline_fingerprint


def read_document(path: Path) -> Any:
    try:
        return read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError(f"Cannot read {path}: {exc}") from exc


def validate_envelope(document: Any, filename: str) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise ValidationError(f"{filename} must be an object")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise ValidationError(f"{filename} schema_version must be 1")
    if document.get("timeline") != "output":
        raise ValidationError(f'{filename} timeline must be "output"')
    return document


def validate_fingerprint(
    document: dict[str, Any], timeline: TrimTimeline | dict[str, Any], stale_message: str
) -> None:
    if document.get("trim_timeline") != timeline_fingerprint(timeline):
        raise ValidationError(stale_message)


def warn_stale_document(
    path: Path, timeline: TrimTimeline | dict[str, Any], stale_message: str
) -> None:
    """Optional sidecars must never make an otherwise successful trim fail."""
    if not path.exists():
        return
    try:
        document = read_document(path)
        if not isinstance(document, dict):
            raise ValidationError(stale_message)
        validate_fingerprint(document, timeline, stale_message)
    except ValidationError as exc:
        print(f"Warning: {exc}", file=sys.stderr)
