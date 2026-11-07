"""The JSON documents vided reads: one reader, one field check, one envelope, one freshness check.

Every hand-editable document carries `schema_version: 1` and the `timeline` its times use.
Output-timeline documents also name the trim they were written against in `trim_timeline`.
"""

from __future__ import annotations

from collections.abc import Iterable
import json
from pathlib import Path
from typing import Any, Literal

from .errors import ValidationError, warn
from .trim_timeline import TrimTimeline, timeline_fingerprint

DocumentTimeline = Literal["source", "output"]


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


def validate_envelope(
    document: Any, name: str, timeline: DocumentTimeline, fields: Iterable[str]
) -> dict[str, Any]:
    """Check the shared envelope; `fields` are the document's own top-level keys."""
    allowed = {"schema_version", "timeline", *fields}
    if timeline == "output":
        allowed.add("trim_timeline")
    document = check_fields(document, allowed, name)
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise ValidationError(f"{name} schema_version must be 1")
    if document.get("timeline") != timeline:
        raise ValidationError(f'{name} timeline must be "{timeline}"')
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
        warn(str(exc))
