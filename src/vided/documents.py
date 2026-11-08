"""The JSON documents vided reads: one reader, one field check, one envelope, one freshness check.

Every hand-editable document carries `schema_version: 1` and the `times` it uses, "source" or
"output". Output-time documents also name the trim they were written against in `trim_id`.
Each document module offers a pure `parse_X` and a `load_X(project)` that reads the file;
a missing optional document loads as empty.
"""

from __future__ import annotations

from collections.abc import Iterable
import json
from math import isfinite
from pathlib import Path
from typing import Any, Literal

from .errors import StaleDocumentError, ValidationError, warn
from .time_ranges import parse_seconds
from .trim_timeline import TrimTimeline

DocumentTimes = Literal["source", "output"]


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


def validate_envelope(
    document: Any, name: str, times: DocumentTimes, fields: Iterable[str]
) -> dict[str, Any]:
    """Check the shared envelope; `fields` are the document's own top-level keys."""
    allowed = {"schema_version", "times", *fields}
    if times == "output":
        allowed.add("trim_id")
    document = check_fields(document, allowed, name)
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise ValidationError(f"{name} schema_version must be 1")
    if document.get("times") != times:
        raise ValidationError(f'{name} times must be "{times}"')
    return document


def validate_trim_id(document: dict[str, Any], timeline: TrimTimeline, stale_message: str) -> None:
    """stale_message names the expected value through a {trim_id} placeholder."""
    if document.get("trim_id") != timeline.id:
        raise StaleDocumentError(stale_message.format(trim_id=timeline.id))


def warn_stale_document(path: Path, timeline: TrimTimeline, stale_message: str) -> None:
    """Optional sidecars must never make an otherwise successful trim fail."""
    if not path.exists():
        return
    try:
        document = read_document(path)
        validate_trim_id(document if isinstance(document, dict) else {}, timeline, stale_message)
    except ValidationError as exc:
        warn(str(exc))
