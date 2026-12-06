"""The JSON documents vided reads: one reader, one field check, one envelope.

Every document carries `schema_version: 1` and `times: "source"`: times are in the original
recording, so documents stay valid across re-trims and are projected onto the current trim when
used. Each document module offers a pure `parse_X` and a `load_X(project)` that reads the file;
a missing optional document loads as empty.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from math import isfinite
from pathlib import Path
from typing import Any

from .errors import ValidationError
from .time_ranges import parse_seconds


def read_document(path: Path) -> Any:
    """Parse a JSON file; unreadable or malformed files name the file in the error."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValidationError(f"Cannot read {path}: {exc}") from exc


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def check_fields(raw: Any, allowed: Iterable[str], context: str) -> dict[str, Any]:
    """Require an object whose keys are all in `allowed`, naming any others."""
    if not isinstance(raw, dict):
        raise ValidationError(f"{context} must be an object")
    if unknown := raw.keys() - set(allowed):
        raise ValidationError(f"{context} has unknown fields: {', '.join(sorted(unknown))}")
    return raw


def seconds_field(value: Any, context: str) -> float:
    """A non-negative time in the shared grammar; errors start with `context`."""
    try:
        return parse_seconds(value)
    except ValidationError as exc:
        raise ValidationError(f"{context}: {exc}") from exc


def number_field(value: Any, context: str) -> float:
    if type(value) not in (int, float) or not isfinite(value):
        raise ValidationError(f"{context} must be a finite number")
    return float(value)


def validate_envelope(document: Any, name: str, *, fields: Iterable[str]) -> dict[str, Any]:
    """Check the shared envelope; `fields` are the document's own top-level keys."""
    document = check_fields(document, {"schema_version", "times", *fields}, name)
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise ValidationError(f"{name} schema_version must be 1")
    if document.get("times") != "source":
        raise ValidationError(f'{name} times must be "source"')
    return document
