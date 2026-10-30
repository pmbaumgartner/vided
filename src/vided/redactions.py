"""Source-time redactions: one parse, pure projections onto the output timeline."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import asdict, dataclass
from math import isfinite
import re
from typing import TYPE_CHECKING, Any

from .errors import ValidationError
from .ffmpeg import VideoInfo
from .project import read_json, write_json
from .trim_timeline import TrimTimeline

if TYPE_CHECKING:
    from .project import Project

_SAFE_COLOR = re.compile(r"[A-Za-z0-9#@._-]+")
_DOCUMENT_FIELDS = {"schema_version", "timeline", "defaults", "redactions"}
_DEFAULTS_FIELDS = {"buffer_pre_seconds", "buffer_post_seconds", "style"}
_ITEM_FIELDS = {"id", "source_start", "source_end", "rect", *_DEFAULTS_FIELDS}
_SELECTION_FIELDS = ("selected_start_seconds", "selected_end_seconds")


@dataclass(frozen=True)
class BlurStyle:
    luma_radius: int = 18
    luma_power: int = 3

    def as_dict(self) -> dict[str, Any]:
        return {"type": "blur", "filter": "boxblur", **asdict(self)}


@dataclass(frozen=True)
class SolidStyle:
    color: str = "black"

    def as_dict(self) -> dict[str, Any]:
        return {"type": "solid", **asdict(self)}


RedactionStyle = BlurStyle | SolidStyle


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True)
class SourceRedaction:
    id: str
    source_start: float
    source_end: float
    rect: Rect
    style: RedactionStyle | None = None
    buffer_pre_seconds: float | None = None
    buffer_post_seconds: float | None = None

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "source_start": self.source_start,
            "source_end": self.source_end,
            "rect": asdict(self.rect),
        }
        if self.style is not None:
            data["style"] = self.style.as_dict()
        for name in ("buffer_pre_seconds", "buffer_post_seconds"):
            if getattr(self, name) is not None:
                data[name] = getattr(self, name)
        return data


@dataclass(frozen=True)
class RedactionDefaults:
    buffer_pre_seconds: float = 0.0
    buffer_post_seconds: float = 0.0
    style: RedactionStyle = BlurStyle()


@dataclass(frozen=True)
class RedactionDocument:
    """A parsed redactions.json, bound to the project's source video."""

    video: VideoInfo
    defaults: RedactionDefaults = RedactionDefaults()
    redactions: tuple[SourceRedaction, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "timeline": "source",
            "defaults": {
                "buffer_pre_seconds": self.defaults.buffer_pre_seconds,
                "buffer_post_seconds": self.defaults.buffer_post_seconds,
                "style": self.defaults.style.as_dict(),
            },
            "redactions": [item.as_dict() for item in self.redactions],
        }


@dataclass(frozen=True)
class Redaction:
    """Effective output-time coverage of one source redaction."""

    id: str
    start: float
    end: float
    rect: Rect
    style: RedactionStyle


def new_project_redactions(video: VideoInfo) -> RedactionDocument:
    """New projects buffer redactions by half a second on each side."""
    return RedactionDocument(video, RedactionDefaults(0.5, 0.5))


def load_redactions(project: Project) -> RedactionDocument:
    """Parse redactions.json against the project's source video; missing means none."""
    path = project.paths.redactions_json
    video = project.config.video
    return parse_redactions(read_json(path), video) if path.exists() else RedactionDocument(video)


def save_redactions(project: Project, document: RedactionDocument) -> None:
    write_json(project.paths.redactions_json, document.as_dict())


def parse_redactions(data: Any, video: VideoInfo) -> RedactionDocument:
    """Validate a source-time redaction document; the only redaction validation."""
    _check_object(data, _DOCUMENT_FIELDS, "redaction document")
    if data.get("timeline") != "source":
        raise ValidationError("redaction timeline must be source")
    schema_version = data.get("schema_version", 1)
    if type(schema_version) is not int or schema_version != 1:
        raise ValidationError("redaction schema_version must be 1")
    raw_defaults = data.get("defaults", {})
    _check_object(raw_defaults, _DEFAULTS_FIELDS, "defaults")
    raw_items = data.get("redactions", [])
    if not isinstance(raw_items, list):
        raise ValidationError("redactions must be a list")

    defaults = RedactionDefaults(
        **_buffers(raw_defaults, "defaults"),
        style=_parse_style(raw_defaults.get("style", {}), "defaults.style"),
    )
    items = tuple(_parse_item(raw, index, video) for index, raw in enumerate(raw_items, 1))
    ids = [item.id for item in items]
    if duplicates := sorted({rid for rid in ids if ids.count(rid) > 1}):
        raise ValidationError(f"redaction ids must be unique: {', '.join(duplicates)}")
    return RedactionDocument(video, defaults, items)


def resolve_redactions(
    document: RedactionDocument, timeline: TrimTimeline | None
) -> list[Redaction]:
    """Project source intervals through the trim, then buffer in output seconds."""
    return [redaction for _, _, redaction in _project(document, timeline)]


def editor_view(document: RedactionDocument, timeline: TrimTimeline | None) -> dict[str, Any]:
    """The output-time editor document and its parallel effective coverage.

    Redactions wholly removed by the current trim are omitted; saving keeps them.
    """
    items, resolved = [], []
    for item, (start, end), redaction in _project(document, timeline):
        view = {k: v for k, v in item.as_dict().items() if k not in ("source_start", "source_end")}
        items.append({**view, "selected_start_seconds": start, "selected_end_seconds": end})
        resolved.append(
            {"effective_start_seconds": redaction.start, "effective_end_seconds": redaction.end}
        )
    video = document.video
    duration = timeline.output_duration if timeline is not None else video.duration
    return {
        "redactions": {
            **document.as_dict(),
            "timeline": "output",
            "video": {"width": video.width, "height": video.height, "duration": duration},
            "redactions": items,
        },
        "resolved_redactions": resolved,
    }


def apply_editor_view(
    view: Any, previous: RedactionDocument, timeline: TrimTimeline | None
) -> RedactionDocument:
    """Convert an edited output-time view back to a source-time document.

    Unmoved selections keep their exact source interval, and redactions hidden by
    the current trim stay for future retrims.
    """
    if not isinstance(view, dict) or view.get("timeline") != "output":
        raise ValidationError("editor timeline must be output")
    raw_items = view.get("redactions", [])
    if not isinstance(raw_items, list):
        raise ValidationError("redactions must be a list")
    shown = {item.id: (item, interval) for item, interval, _ in _project(previous, timeline)}
    items = [item.as_dict() for item in previous.redactions if item.id not in shown]
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise ValidationError("redactions must contain objects")
        start, end = (_number(raw.get(name), name) for name in _SELECTION_FIELDS)
        if start < 0 or end <= start:
            raise ValidationError("output selection must be non-negative and advancing")
        rid = raw.get("id")
        prior = shown.get(rid) if isinstance(rid, str) else None
        if prior is not None and prior[1] == (start, end):
            source = prior[0].source_start, prior[0].source_end
        elif timeline is None:
            source = start, end
        else:
            source = (
                timeline.inverse_point(start, boundary="start"),
                timeline.inverse_point(end, boundary="end"),
            )
            if None in source:
                raise ValidationError("selection is outside output timeline")
        item = {k: v for k, v in raw.items() if k not in _SELECTION_FIELDS}
        items.append({**item, "source_start": source[0], "source_end": source[1]})
    defaults = view.get("defaults", previous.as_dict()["defaults"])
    return parse_redactions(
        {"timeline": "source", "defaults": defaults, "redactions": items}, previous.video
    )


def _project(
    document: RedactionDocument, timeline: TrimTimeline | None
) -> Iterator[tuple[SourceRedaction, tuple[float, float], Redaction]]:
    defaults = document.defaults
    for item in document.redactions:
        interval = (
            timeline.project_interval(item.source_start, item.source_end)
            if timeline is not None
            else (item.source_start, item.source_end)
        )
        if interval is None:
            continue
        pre = item.buffer_pre_seconds
        post = item.buffer_post_seconds
        start = max(0.0, interval[0] - (defaults.buffer_pre_seconds if pre is None else pre))
        end = interval[1] + (defaults.buffer_post_seconds if post is None else post)
        if timeline is not None:
            end = min(end, timeline.output_duration)
        style = item.style or defaults.style
        yield item, interval, Redaction(item.id, start, end, item.rect, style)


def _parse_item(raw: Any, index: int, video: VideoInfo) -> SourceRedaction:
    if not isinstance(raw, dict):
        raise ValidationError(f"redaction {index} must be an object")
    rid = raw.get("id")
    if not isinstance(rid, str) or not rid:
        raise ValidationError(f"redaction {index} needs a non-empty string id")
    _check_object(raw, _ITEM_FIELDS, rid)
    start = _number(raw.get("source_start"), f"{rid}: source_start")
    end = _number(raw.get("source_end"), f"{rid}: source_end")
    if start < 0 or end <= start:
        raise ValidationError(f"{rid}: source_start must be non-negative and before source_end")
    return SourceRedaction(
        rid,
        start,
        end,
        _parse_rect(raw.get("rect"), video, f"{rid}: rect"),
        _parse_style(raw["style"], f"{rid}: style") if "style" in raw else None,
        **_buffers(raw, rid),
    )


def _parse_rect(raw: Any, video: VideoInfo, context: str) -> Rect:
    if not isinstance(raw, dict):
        raise ValidationError(f"{context} must be an object")
    x, y, w, h = (round(_number(raw.get(name, 0), f"{context}.{name}")) for name in "xywh")
    if x < 0 or y < 0:
        raise ValidationError(f"{context} x/y cannot be negative")
    if w <= 0 or h <= 0:
        raise ValidationError(f"{context} width and height must be greater than 0")
    if x + w > video.width or y + h > video.height:
        raise ValidationError(f"{context} extends beyond the {video.width}x{video.height} frame")
    return Rect(x, y, w, h)


def _parse_style(raw: Any, context: str) -> RedactionStyle:
    if not isinstance(raw, dict):
        raise ValidationError(f"{context} must be an object")
    kind = raw.get("type", "blur")
    if kind == "solid":
        _check_object(raw, {"type", "color"}, context)
        solid = SolidStyle(**{k: v for k, v in raw.items() if k != "type"})
        if not isinstance(solid.color, str) or not _SAFE_COLOR.fullmatch(solid.color):
            raise ValidationError(f"{context}.color must be a safe ffmpeg color string")
        return solid
    if kind != "blur":
        raise ValidationError(f"{context}.type must be blur or solid")
    _check_object(raw, {"type", "filter", "luma_radius", "luma_power"}, context)
    if raw.get("filter", "boxblur") != "boxblur":
        raise ValidationError(f"{context}.filter must be boxblur")
    blur = BlurStyle(**{k: v for k, v in raw.items() if k not in ("type", "filter")})
    for name, minimum in (("luma_radius", 1), ("luma_power", 0)):
        value = getattr(blur, name)
        if type(value) is not int or value < minimum:
            raise ValidationError(f"{context}.{name} must be an integer >= {minimum}")
    return blur


def _buffers(raw: dict[str, Any], context: str) -> dict[str, float]:
    buffers = {}
    for name in ("buffer_pre_seconds", "buffer_post_seconds"):
        if name in raw:
            buffers[name] = _number(raw[name], f"{context}: {name}")
            if buffers[name] < 0:
                raise ValidationError(f"{context}: {name} must be non-negative")
    return buffers


def _number(value: Any, context: str) -> float:
    if type(value) not in (int, float) or not isfinite(value):
        raise ValidationError(f"{context} must be a finite number")
    return float(value)


def _check_object(raw: Any, fields: set[str], context: str) -> None:
    if not isinstance(raw, dict):
        raise ValidationError(f"{context} must be an object")
    if unknown := raw.keys() - fields:
        raise ValidationError(f"{context} has unknown fields: {', '.join(sorted(unknown))}")
