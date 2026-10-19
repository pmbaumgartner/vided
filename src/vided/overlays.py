"""Validated, non-time-shifting overlays on the trimmed output timeline."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
from typing import Any, Literal, cast

from PIL import ImageFont

from .errors import ValidationError
from .image_badge import fit_overlay, render_lower_third, render_title_card
from .output_document import (
    read_document,
    validate_envelope,
    validate_fingerprint,
    warn_stale_document,
)
from .project import load_project, project_paths
from .sections import Section
from .time_ranges import parse_timestamp
from .trim_timeline import (
    TrimTimelineSegment,
    parse_trim_timeline_segments,
    project_time,
    segment_at_time,
)

STALE_OVERLAYS = (
    "overlays.json trim_timeline does not match the current trim. "
    "Review the overlays against the new work/transcript.md and update trim_timeline."
)

OverlayType = Literal["title", "lower-third"]
Theme = Literal["dark", "light"]
Background = Literal["solid", "dim"]
Position = Literal["bottom-left", "bottom-right", "top-left", "top-right"]


@dataclass(frozen=True)
class Overlay:
    type: OverlayType
    text: str
    start: float
    end: float
    subtitle: str | None = None
    theme: Theme = "dark"
    background: Background | None = None
    position: Position | None = None
    # None selects the renderer's built-in font candidates.
    font: Path | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start


def _font_path(project: Path, document: dict[str, Any]) -> Path | None:
    if "font" not in document:
        return None
    value = document["font"]
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("font must be a TTF/OTF path")
    try:
        path = (project / value).resolve()
        if path.suffix.lower() not in {".ttf", ".otf"} or not path.is_file():
            raise ValidationError(
                f"Cannot load overlay font: {path} (expected an existing TTF/OTF)"
            )
        ImageFont.truetype(str(path), size=24)
    except (OSError, ValueError, RuntimeError) as exc:
        raise ValidationError(f"Cannot load overlay font: {value}: {exc}") from exc
    return path


def _parse_overlay(item: Any, index: int, duration: float, font: Path | None) -> Overlay:
    prefix = f"overlay {index}"
    if not isinstance(item, dict):
        raise ValidationError(f"{prefix} must be an object")
    kind = item.get("type")
    if kind not in ("title", "lower-third"):
        raise ValidationError(f"{prefix} type must be title or lower-third")
    allowed = {"type", "text", "subtitle", "start", "duration", "theme"}
    allowed.add("background" if kind == "title" else "position")
    if set(item) - allowed:
        raise ValidationError(
            f"{prefix} fields not valid for {kind}: {sorted(set(item) - allowed)}"
        )
    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{prefix} text must be non-empty")
    subtitle = item.get("subtitle")
    if "subtitle" in item and not isinstance(subtitle, str):
        raise ValidationError(f"{prefix} subtitle must be text")
    start = parse_timestamp(item.get("start"))
    if start >= duration:
        raise ValidationError(f"{prefix} start must be less than the trimmed duration")
    length = parse_timestamp(item.get("duration", 3 if kind == "title" else 4))
    if length <= 0:
        raise ValidationError(f"{prefix} duration must be positive")
    theme = item.get("theme", "dark")
    if theme not in ("dark", "light"):
        raise ValidationError(f"{prefix} theme must be dark or light")
    background = item.get("background", "solid") if kind == "title" else None
    if kind == "title" and background not in ("solid", "dim"):
        raise ValidationError(f"{prefix} background must be solid or dim")
    position = item.get("position", "bottom-left") if kind == "lower-third" else None
    if kind == "lower-third" and position not in (
        "bottom-left",
        "bottom-right",
        "top-left",
        "top-right",
    ):
        raise ValidationError(f"{prefix} position must be a supported corner")
    return Overlay(
        type=cast(OverlayType, kind),
        text=text,
        start=start,
        end=min(start + length, duration),
        subtitle=subtitle,
        theme=cast(Theme, theme),
        background=cast(Background | None, background),
        position=cast(Position | None, position),
        font=font,
    )


def _speech_starts(project: Path, segments: list[TrimTimelineSegment]) -> list[float]:
    path = project_paths(project).transcript_json
    if not path.exists():
        return []
    try:
        transcript = read_document(path)
        starts = []
        # Transcripts provide line/word starts, not speech or word end times.
        # Use those observed speech points rather than inventing end times.
        for line in transcript["segments"]:
            times = [line["source_start"], *(word["start"] for word in line.get("words", []))]
            for value in times:
                start = parse_timestamp(value)
                segment = segment_at_time(segments, start)
                output = project_time(segments, start)
                if segment is not None and not segment.mute_audio and output is not None:
                    starts.append(output)
        return starts
    except (ValidationError, KeyError, TypeError) as exc:
        print(f"Warning: cannot check overlay speech overlap: {exc}", file=sys.stderr)
        return []


def _warn_overlays(overlays: list[Overlay], cfg: dict[str, Any], speech: list[float]) -> None:
    indicator = cfg.get("trim", {}).get("speed_indicator", {})
    for index, overlay in enumerate(overlays, 1):
        words = len((overlay.text + " " + (overlay.subtitle or "")).split())
        if overlay.duration < 1 + words / 3:
            print(
                f"Warning: overlay {index} duration is shorter than 1 s + words/3", file=sys.stderr
            )
        for other_index, other in enumerate(overlays[: index - 1], 1):
            if (
                overlay.position == other.position
                and overlay.start < other.end
                and other.start < overlay.end
            ):
                print(
                    f"Warning: overlays {other_index} and {index} overlap at the same position",
                    file=sys.stderr,
                )
        if (
            overlay.type == "lower-third"
            and indicator.get("enabled", False)
            and overlay.position == indicator.get("corner", "top-right")
        ):
            print(f"Warning: overlay {index} is in the speed-indicator corner", file=sys.stderr)
        if overlay.type == "title" and any(
            overlay.start <= start < overlay.end for start in speech
        ):
            print(
                f"Warning: title overlay {index} overlaps unmuted transcript speech",
                file=sys.stderr,
            )


def section_overlays(sections: list[Section], *, font: Path | None = None) -> list[Overlay]:
    """Build default four-second lower-thirds on the output timeline."""
    return [
        Overlay(
            "lower-third",
            section.title,
            section.start,
            min(section.start + 4, sections[-1].end),
            position="bottom-left",
            font=font,
        )
        for section in sections
    ]


def load_overlays(project: Path, *, sections: list[Section] | None = None) -> list[Overlay]:
    """Load and merge overlays, applying defaults/clipping and advisory warnings."""
    path = project / "overlays.json"
    document = (
        validate_envelope(read_document(path), "overlays.json")
        if path.exists() or sections is None
        else {"overlays": []}
    )
    if set(document) - {"schema_version", "timeline", "trim_timeline", "font", "overlays"}:
        raise ValidationError("overlays.json has unknown keys")
    raw = document.get("overlays")
    if not isinstance(raw, list):
        raise ValidationError("overlays must be a list")
    cfg = load_project(project)
    timeline = cfg.get("trim_timeline")
    if not isinstance(timeline, dict):
        raise ValidationError("Run vided trim before defining output overlays")
    segments = parse_trim_timeline_segments(timeline.get("segments"))
    if path.exists():
        validate_fingerprint(document, timeline, STALE_OVERLAYS)
    font = _font_path(project, document)
    overlays = [
        _parse_overlay(item, index, segments[-1].output_end, font)
        for index, item in enumerate(raw, 1)
    ]
    if sections:
        generated = section_overlays(sections, font=font)
        if any(overlay.type == "title" and overlay.start == 0 for overlay in overlays):
            generated = generated[1:]
        overlays.extend(generated)
    if overlays:
        width, height = _video_dimensions(cfg)
        for index, overlay in enumerate(overlays, 1):
            fit_overlay(overlay, width, height, name=f"overlay {index} ({overlay.text!r})")
    speech = _speech_starts(project, segments) if any(o.type == "title" for o in overlays) else []
    _warn_overlays(overlays, cfg, speech)
    return overlays


def _video_dimensions(cfg: dict[str, Any]) -> tuple[int, int]:
    video = cfg.get("video", {})
    width, height = video.get("width"), video.get("height")
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        raise ValidationError("Overlay fit requires positive project video width and height")
    return width, height


def render_overlays(project: Path, *, overlays: list[Overlay] | None = None) -> list[Path]:
    """Write validated overlays as full-frame RGBA PNGs to work/overlays/01.png, etc."""
    if overlays is None:
        overlays = load_overlays(project)
    if not overlays:
        return []
    width, height = _video_dimensions(load_project(project))
    directory = project / "work" / "overlays"
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for index, overlay in enumerate(overlays, 1):
        render = render_title_card if overlay.type == "title" else render_lower_third
        image = render(overlay, width, height)
        path = directory / f"{index:02d}.png"
        image.save(path, "PNG")
        paths.append(path)
    return paths


def warn_stale_overlays(project: Path, timeline: dict[str, Any]) -> None:
    warn_stale_document(project / "overlays.json", timeline, STALE_OVERLAYS)
