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
    document: dict[str, Any], timeline: TrimTimeline, stale_message: str
) -> None:
    """stale_message names the expected value through a {fingerprint} placeholder."""
    fingerprint = timeline_fingerprint(timeline)
    if document.get("trim_timeline") != fingerprint:
        raise ValidationError(stale_message.format(fingerprint=fingerprint))


def warn_stale_document(path: Path, timeline: TrimTimeline, stale_message: str) -> None:
    """Optional sidecars must never make an otherwise successful trim fail."""
    if not path.exists():
        return
    try:
        document = read_document(path)
        validate_fingerprint(
            document if isinstance(document, dict) else {}, timeline, stale_message
        )
    except ValidationError as exc:
        print(f"Warning: {exc}", file=sys.stderr)
