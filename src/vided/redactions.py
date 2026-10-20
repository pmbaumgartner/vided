from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
import re
from typing import Any

from .errors import ValidationError
from .project import REDACTIONS_FILE, project_paths, read_json, write_json
from .trim_timeline import TrimTimeline, parse_trim_timeline


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    def __post_init__(self) -> None:
        if any(not isfinite(value) for value in (self.x, self.y, self.w, self.h)):
            raise ValidationError("rectangle coordinates and dimensions must be finite")
        if self.x < 0 or self.y < 0:
            raise ValidationError("rectangle x/y cannot be negative")
        if self.w <= 0 or self.h <= 0:
            raise ValidationError("rectangle width and height must be greater than 0")

    @property
    def width(self) -> int:
        return self.w

    @property
    def height(self) -> int:
        return self.h


@dataclass(frozen=True)
class Redaction:
    id: str
    start: float
    end: float
    rect: Rect
    style: dict[str, Any]

    def __post_init__(self) -> None:
        validate_redaction(self.id, self.start, self.end, self.rect, width=0, height=0)
        _validate_style(self.style, f"{self.id}: style")


def _validate_style(style: Any, context: str) -> None:
    if not isinstance(style, dict):
        raise ValidationError(f"{context} must be an object")
    style_type = style.get("type", "blur")
    if style_type not in ("blur", "solid"):
        raise ValidationError(f"{context}.type must be blur or solid")
    if "filter" in style and style["filter"] != "boxblur":
        raise ValidationError(f"{context}.filter must be boxblur")
    if style_type == "blur":
        for field, default, minimum in (("luma_radius", 18, 1), ("luma_power", 3, 0)):
            value = style.get(field, default)
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                raise ValidationError(f"{context}.{field} must be an integer >= {minimum}")
    else:
        color = style.get("color", "black")
        if not isinstance(color, str) or not re.fullmatch(r"[A-Za-z0-9#@._-]+", color):
            raise ValidationError(f"{context}.color must be a safe ffmpeg color string")


@dataclass(frozen=True)
class RedactionDocument:
    schema_version: int
    video: dict[str, Any]
    defaults: dict[str, Any]
    redactions: list[dict[str, Any]]
    data: dict[str, Any]


def load_redactions(project_root: Path) -> dict[str, Any]:
    data = read_json(
        project_root.resolve() / REDACTIONS_FILE,
        default={"timeline": "source", "redactions": []},
    )

    validate_redaction_document(data)
    return data


def save_redactions(project_root: Path, data: dict[str, Any]) -> None:
    validate_redaction_document(data)
    write_json(project_paths(project_root).redactions_json, data)


def validate_redaction_document(data: dict[str, Any]) -> RedactionDocument:
    if not isinstance(data, dict):
        raise ValidationError("redaction document must be a JSON object")
    raw_video = data.get("video", {})
    if not isinstance(raw_video, dict):
        raise ValidationError("video must be an object")
    raw_defaults = data.get("defaults", {})
    if not isinstance(raw_defaults, dict):
        raise ValidationError("defaults must be an object")
    raw_redactions = data.get("redactions", [])
    if not isinstance(raw_redactions, list):
        raise ValidationError("redactions must be a list")
    resolve_redactions(data)
    try:
        schema_version = int(data.get("schema_version", 1))
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValidationError("schema_version must be an integer") from exc
    return RedactionDocument(
        schema_version=schema_version,
        video=dict(raw_video),
        defaults=dict(raw_defaults),
        redactions=[dict(item) for item in raw_redactions if isinstance(item, dict)],
        data=data,
    )


def resolve_redactions(
    data: dict[str, Any], timeline: TrimTimeline | None = None
) -> list[Redaction]:
    if not isinstance(data, dict):
        raise ValidationError("redaction document must be a JSON object")
    if data.get("timeline") != "source":
        raise ValidationError("redaction timeline must be source")
    for key in ("video", "defaults"):
        if not isinstance(data.get(key, {}), dict):
            raise ValidationError(f"{key} must be an object")
    if not isinstance(data.get("redactions", []), list):
        raise ValidationError("redactions must be a list")
    try:
        return _resolve_redactions(data, timeline)
    except ValidationError:
        raise
    except (KeyError, ValueError, TypeError, OverflowError) as exc:
        raise ValidationError(f"invalid redaction value: {exc}") from exc


def _resolve_redactions(data: dict[str, Any], timeline: TrimTimeline | None) -> list[Redaction]:
    video = data.get("video", {})
    duration = float(video.get("duration") or 0.0)
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if not isfinite(duration) or duration < 0 or width < 0 or height < 0:
        raise ValidationError("video duration and dimensions must be finite and non-negative")
    defaults = data.get("defaults", {})
    default_style = defaults.get("style", {})
    _validate_style(default_style, "defaults.style")

    parsed: list[Redaction] = []
    for index, item in enumerate(data.get("redactions", [])):
        if not isinstance(item, dict):
            raise ValidationError("redactions must contain objects")
        rect_raw = item.get("rect", {})
        if not isinstance(rect_raw, dict):
            raise ValidationError("redaction rect must be an object")
        rect = Rect(
            x=int(round(float(rect_raw.get("x", 0)))),
            y=int(round(float(rect_raw.get("y", 0)))),
            w=int(round(float(rect_raw.get("w", 0)))),
            h=int(round(float(rect_raw.get("h", 0)))),
        )

        unknown = item.keys() - {
            "id",
            "source_start",
            "source_end",
            "rect",
            "style",
            "buffer_pre_seconds",
            "buffer_post_seconds",
        }
        if unknown:
            raise ValidationError(f"unknown redaction fields: {', '.join(sorted(unknown))}")
        selected_start = float(item["source_start"])
        selected_end = float(item["source_end"])
        validate_redaction(
            str(item.get("id", index)),
            selected_start,
            selected_end,
            rect,
            width=width,
            height=height,
        )

        pre = float(item.get("buffer_pre_seconds", defaults.get("buffer_pre_seconds", 0.0)))
        post = float(item.get("buffer_post_seconds", defaults.get("buffer_post_seconds", 0.0)))
        if not isfinite(pre) or not isfinite(post) or pre < 0 or post < 0:
            raise ValidationError("redaction buffers must be finite and non-negative")
        projected = (
            timeline.project_interval(selected_start, selected_end)
            if timeline is not None
            else (selected_start, selected_end)
        )
        style = item.get("style", default_style)
        if style == {}:
            style = default_style
        _validate_style(style, f"{item.get('id', index)}: style")
        if projected is None:
            continue
        start = max(0.0, projected[0] - pre)
        end = projected[1] + post
        limit = timeline.output_duration if timeline is not None else duration
        if limit > 0:
            end = min(limit, end)

        rid = str(item.get("id") or f"redaction_{index + 1:03d}")

        validate_redaction(rid, start, end, rect, width=width, height=height)
        parsed.append(Redaction(id=rid, start=start, end=end, rect=rect, style=style))
    return parsed


def validate_redaction(
    redaction_id: str,
    start: float,
    end: float,
    rect: Rect,
    *,
    width: int,
    height: int,
) -> None:
    if not isfinite(start) or not isfinite(end) or start < 0 or start >= end:
        raise ValidationError(
            f"{redaction_id}: start must be non-negative and before end, both finite"
        )
    if rect.w <= 0 or rect.h <= 0:
        raise ValidationError(f"{redaction_id}: rectangle width and height must be greater than 0")
    if rect.x < 0 or rect.y < 0:
        raise ValidationError(f"{redaction_id}: rectangle x/y cannot be negative")
    if width and rect.x + rect.w > width:
        raise ValidationError(f"{redaction_id}: rectangle extends beyond video width")
    if height and rect.y + rect.h > height:
        raise ValidationError(f"{redaction_id}: rectangle extends beyond video height")


def project_timeline(project: dict[str, Any]) -> TrimTimeline | None:
    """Missing metadata is identity; malformed metadata is an error."""
    if "trim_timeline" not in project:
        return None
    raw = project["trim_timeline"]
    if not isinstance(raw, dict):
        raise ValidationError("trim_timeline must be an object")
    return parse_trim_timeline(raw.get("segments"))
