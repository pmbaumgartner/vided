"""Source-time redactions: one parse, pure projections onto the output timeline."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from .documents import (
    check_fields,
    number_field,
    read_document,
    seconds_field,
    validate_envelope,
    write_json,
)
from .errors import StaleDocumentError, ValidationError
from .ffmpeg import MediaInfo
from .trim_timeline import TrimTimeline

if TYPE_CHECKING:
    from .project import Project

FILE = "redactions.json"
STALE_EDITOR = "The trim changed since this editor loaded. Reload the page to continue."
_SAFE_COLOR = re.compile(r"[A-Za-z0-9#@._-]+")
_DEFAULTS_FIELDS = {"buffer_pre", "buffer_post", "style"}
_ITEM_FIELDS = {"id", "source_start", "source_end", "rect", *_DEFAULTS_FIELDS}
_VIEW_FIELDS = {"schema_version", "times", "trim_id", "video", "defaults", "redactions"}
_VIEW_TIMES = ("output_start", "output_end")
_VIEW_RESPONSE_ONLY = ("effective_start", "effective_end")

BlurStrength = Literal["low", "medium", "high"]
BLUR_RADIUS: dict[BlurStrength, int] = {"low": 10, "medium": 18, "high": 30}


@dataclass(frozen=True)
class BlurStyle:
    strength: BlurStrength = "medium"

    @property
    def radius(self) -> int:
        """The blur radius in source pixels, before it is capped to fit each rectangle."""
        return BLUR_RADIUS[self.strength]

    def as_dict(self) -> dict[str, Any]:
        return {"type": "blur", "strength": self.strength}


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
class Redaction:
    """One redactions.json entry, in source seconds and source pixels."""

    id: str
    source_start: float
    source_end: float
    rect: Rect
    style: RedactionStyle | None = None
    buffer_pre: float | None = None
    buffer_post: float | None = None

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "source_start": self.source_start,
            "source_end": self.source_end,
            "rect": asdict(self.rect),
        }
        if self.style is not None:
            data["style"] = self.style.as_dict()
        for name in ("buffer_pre", "buffer_post"):
            if getattr(self, name) is not None:
                data[name] = getattr(self, name)
        return data


@dataclass(frozen=True)
class RedactionDefaults:
    buffer_pre: float = 0.5
    buffer_post: float = 0.5
    style: RedactionStyle = BlurStyle()

    def as_dict(self) -> dict[str, Any]:
        return {
            "buffer_pre": self.buffer_pre,
            "buffer_post": self.buffer_post,
            "style": self.style.as_dict(),
        }


@dataclass(frozen=True)
class RedactionDocument:
    """A parsed redactions.json, bound to the project's source video."""

    media_info: MediaInfo
    defaults: RedactionDefaults = RedactionDefaults()
    redactions: tuple[Redaction, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "times": "source",
            "defaults": self.defaults.as_dict(),
            "redactions": [item.as_dict() for item in self.redactions],
        }


@dataclass(frozen=True)
class ResolvedRedaction:
    """Where one redaction applies on the output timeline, buffers included."""

    id: str
    start: float
    end: float
    rect: Rect
    style: RedactionStyle


def load_redactions(project: Project) -> RedactionDocument:
    """Parse redactions.json against the project's source video; missing means none."""
    path = project.paths.redactions_json
    media_info = project.config.media_info
    if not path.exists():
        return RedactionDocument(media_info)
    return parse_redactions(read_document(path), media_info)


def save_redactions(project: Project, document: RedactionDocument) -> None:
    write_json(project.paths.redactions_json, document.as_dict())


def parse_redactions(data: Any, media_info: MediaInfo, *, name: str = FILE) -> RedactionDocument:
    """Validate a source-time redaction document; the only redaction validation.

    Errors start with `name`, the document they describe.
    """
    document = validate_envelope(data, name, fields={"defaults", "redactions"})
    raw_defaults = check_fields(document.get("defaults", {}), _DEFAULTS_FIELDS, f"{name} defaults")
    raw_items = document.get("redactions", [])
    if not isinstance(raw_items, list):
        raise ValidationError(f"{name} redactions must be a list")

    defaults = RedactionDefaults(
        **_buffers(raw_defaults, f"{name} defaults"),
        style=_parse_style(raw_defaults.get("style", {}), f"{name} defaults.style"),
    )
    items = tuple(
        _parse_item(raw, f"{name} redaction", index=index, media_info=media_info)
        for index, raw in enumerate(raw_items, 1)
    )
    ids = [item.id for item in items]
    if duplicates := sorted({rid for rid in ids if ids.count(rid) > 1}):
        raise ValidationError(f"{name} redaction ids must be unique: {', '.join(duplicates)}")
    return RedactionDocument(media_info, defaults, items)


def resolve_redactions(
    document: RedactionDocument, timeline: TrimTimeline | None
) -> list[ResolvedRedaction]:
    """Project source intervals through the trim, then buffer in output seconds."""
    return [resolved for _, _, resolved in _on_output(document, timeline)]


def editor_view(document: RedactionDocument, timeline: TrimTimeline | None) -> dict[str, Any]:
    """The output-time document the UI edits.

    Each item carries its output selection and, response-only, its effective coverage.
    Redactions wholly removed by the current trim are omitted; saving keeps them.
    `trim_id` names the trim these output times belong to.
    """
    items = []
    for item, (start, end), resolved in _on_output(document, timeline):
        view = {k: v for k, v in item.as_dict().items() if k not in ("source_start", "source_end")}
        items.append(
            {
                **view,
                "output_start": start,
                "output_end": end,
                "effective_start": resolved.start,
                "effective_end": resolved.end,
            }
        )
    media_info = document.media_info
    duration = timeline.output_duration if timeline is not None else media_info.duration
    return {
        "schema_version": 1,
        "times": "output",
        "trim_id": timeline.id if timeline is not None else None,
        "video": {"width": media_info.width, "height": media_info.height, "duration": duration},
        "defaults": document.defaults.as_dict(),
        "redactions": items,
    }


def apply_editor_view(
    view: Any, previous: RedactionDocument, timeline: TrimTimeline | None
) -> RedactionDocument:
    """Convert an edited output-time view back to a source-time document.

    Unmoved selections keep their exact source interval, and redactions hidden by
    the current trim stay for future retrims. Response-only fields are ignored.
    A view of another trim is refused with StaleDocumentError: its output times would
    land on the wrong source moments.
    """
    name = "editor document"
    view = check_fields(view, _VIEW_FIELDS, name)
    if view.get("times") != "output":
        raise ValidationError(f'{name} times must be "output"')
    if view.get("trim_id") != (timeline.id if timeline is not None else None):
        raise StaleDocumentError(STALE_EDITOR)
    raw_items = view.get("redactions", [])
    if not isinstance(raw_items, list):
        raise ValidationError(f"{name} redactions must be a list")
    shown = {item.id: (item, interval) for item, interval, _ in _on_output(previous, timeline)}
    items = [item.as_dict() for item in previous.redactions if item.id not in shown]
    for index, raw_item in enumerate(raw_items, 1):
        context = f"{name} redaction {index}"
        if not isinstance(raw_item, dict):
            raise ValidationError(f"{context} must be an object")
        raw = cast(dict[str, Any], raw_item)
        start, end = (seconds_field(raw.get(time), f"{context} {time}") for time in _VIEW_TIMES)
        if end <= start:
            raise ValidationError(f"{context} output_end must be after output_start")
        rid = raw.get("id")
        prior = shown.get(rid) if isinstance(rid, str) else None
        if prior is not None and prior[1] == (start, end):
            source = prior[0].source_start, prior[0].source_end
        elif timeline is None:
            source = start, end
        else:
            source = (
                timeline.to_source(start, boundary="start"),
                timeline.to_source(end, boundary="end"),
            )
            if None in source:
                raise ValidationError(f"{context} is outside the trimmed video")
        ignored = {*_VIEW_TIMES, *_VIEW_RESPONSE_ONLY}
        item = {k: v for k, v in raw.items() if k not in ignored}
        items.append({**item, "source_start": source[0], "source_end": source[1]})
    document = {
        "schema_version": 1,
        "times": "source",
        "defaults": view.get("defaults", previous.defaults.as_dict()),
        "redactions": items,
    }
    return parse_redactions(document, previous.media_info, name=name)


def _on_output(
    document: RedactionDocument, timeline: TrimTimeline | None
) -> Iterator[tuple[Redaction, tuple[float, float], ResolvedRedaction]]:
    """Each redaction the trim keeps, its output selection, and its buffered coverage."""
    defaults = document.defaults
    for item in document.redactions:
        interval = (
            timeline.interval_to_output(item.source_start, item.source_end)
            if timeline is not None
            else (item.source_start, item.source_end)
        )
        if interval is None:
            continue
        pre = defaults.buffer_pre if item.buffer_pre is None else item.buffer_pre
        post = defaults.buffer_post if item.buffer_post is None else item.buffer_post
        start = max(0.0, interval[0] - pre)
        end = interval[1] + post
        if timeline is not None:
            end = min(end, timeline.output_duration)
        style = item.style or defaults.style
        yield item, interval, ResolvedRedaction(item.id, start, end, item.rect, style)


def _parse_item(raw: Any, prefix: str, *, index: int, media_info: MediaInfo) -> Redaction:
    if not isinstance(raw, dict):
        raise ValidationError(f"{prefix} {index} must be an object")
    rid = raw.get("id")
    if not isinstance(rid, str) or not rid:
        raise ValidationError(f"{prefix} {index} needs a non-empty string id")
    context = f"{prefix} {rid}"
    check_fields(raw, _ITEM_FIELDS, context)
    start = seconds_field(raw.get("source_start"), f"{context} source_start")
    end = seconds_field(raw.get("source_end"), f"{context} source_end")
    if end <= start:
        raise ValidationError(f"{context} source_end must be after source_start")
    return Redaction(
        rid,
        start,
        end,
        _parse_rect(raw.get("rect"), media_info, f"{context} rect"),
        _parse_style(raw["style"], f"{context} style") if "style" in raw else None,
        **_buffers(raw, context),
    )


def _parse_rect(raw: Any, media_info: MediaInfo, context: str) -> Rect:
    if not isinstance(raw, dict):
        raise ValidationError(f"{context} must be an object")
    x, y, w, h = (round(number_field(raw.get(name, 0), f"{context}.{name}")) for name in "xywh")
    if x < 0 or y < 0:
        raise ValidationError(f"{context} x/y cannot be negative")
    if w <= 0 or h <= 0:
        raise ValidationError(f"{context} width and height must be greater than 0")
    width, height = media_info.width, media_info.height
    if x + w > width or y + h > height:
        raise ValidationError(f"{context} extends beyond the {width}x{height} frame")
    return Rect(x, y, w, h)


def _parse_style(raw: Any, context: str) -> RedactionStyle:
    if not isinstance(raw, dict):
        raise ValidationError(f"{context} must be an object")
    kind = raw.get("type", "blur")
    if kind == "solid":
        check_fields(raw, {"type", "color"}, context)
        solid = SolidStyle(**{k: v for k, v in raw.items() if k != "type"})
        if not isinstance(solid.color, str) or not _SAFE_COLOR.fullmatch(solid.color):
            raise ValidationError(f"{context}.color must be a safe ffmpeg color string")
        return solid
    if kind != "blur":
        raise ValidationError(f"{context}.type must be blur or solid")
    check_fields(raw, {"type", "strength"}, context)
    strength = raw.get("strength", "medium")
    if strength not in BLUR_RADIUS:
        raise ValidationError(f"{context}.strength must be one of: {', '.join(BLUR_RADIUS)}")
    return BlurStyle(cast(BlurStrength, strength))


def _buffers(raw: dict[str, Any], context: str) -> dict[str, float]:
    return {
        name: seconds_field(raw[name], f"{context} {name}")
        for name in ("buffer_pre", "buffer_post")
        if name in raw
    }
