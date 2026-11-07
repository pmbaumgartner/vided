"""Validated, non-time-shifting overlays on the trimmed output timeline."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal, cast, get_args

from PIL import Image

from .config import Corner, Theme
from .documents import read_document, validate_envelope, validate_fingerprint, check_fields
from .errors import ValidationError, already_exists
from .ffmpeg import ensure_tool, ffmpeg_base_args, run_command
from .project import Project
from .sections import Section
from .text_images import fit_overlay, render_overlay
from .time_ranges import parse_seconds
from .transcribe import load_transcript, project_transcript

STALE_OVERLAYS = (
    "overlays.json trim_timeline does not match the current trim. "
    'Review the overlays against work/transcript.md, then set trim_timeline to "{fingerprint}".'
)

OverlayType = Literal["title", "callout"]
Background = Literal["solid", "dim"]
DEFAULT_DURATION = {"title": 3.0, "callout": 4.0}
FADE_SECONDS = 0.25


@dataclass(frozen=True)
class Overlay:
    type: OverlayType
    text: str
    start: float
    end: float
    subtitle: str | None = None
    theme: Theme = "dark"
    background: Background | None = None
    corner: Corner | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start


# An overlay and the full-frame PNG that render and previews composite for it.
OverlayImage = tuple[Overlay, Path]


def _choice(item: dict[str, Any], name: str, choices: Any, default: str, prefix: str) -> str:
    value = item.get(name, default)
    if value not in get_args(choices):
        raise ValidationError(f"{prefix} {name} must be one of: {', '.join(get_args(choices))}")
    return value


def _parse_overlay(item: Any, index: int, duration: float) -> Overlay:
    prefix = f"overlay {index}"
    if not isinstance(item, dict):
        raise ValidationError(f"{prefix} must be an object")
    kind = item.get("type")
    if kind not in get_args(OverlayType):
        raise ValidationError(f"{prefix} type must be one of: {', '.join(get_args(OverlayType))}")
    title = kind == "title"
    allowed = {"type", "text", "subtitle", "start", "duration", "theme"}
    check_fields(item, allowed | {"background" if title else "corner"}, f"{prefix} ({kind})")
    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{prefix} text must be non-empty")
    subtitle = item.get("subtitle")
    if "subtitle" in item and not isinstance(subtitle, str):
        raise ValidationError(f"{prefix} subtitle must be text")
    start, length = (
        _seconds(item.get(name, DEFAULT_DURATION[kind]), f"{prefix} {name}")
        for name in ("start", "duration")
    )
    if start >= duration:
        raise ValidationError(f"{prefix} start must be less than the trimmed duration")
    if length <= 0:
        raise ValidationError(f"{prefix} duration must be positive")
    return Overlay(
        type=cast(OverlayType, kind),
        text=text,
        start=start,
        end=min(start + length, duration),
        subtitle=subtitle,
        theme=cast(Theme, _choice(item, "theme", Theme, "dark", prefix)),
        background=cast(Background, _choice(item, "background", Background, "solid", prefix))
        if title
        else None,
        corner=None
        if title
        else cast(Corner, _choice(item, "corner", Corner, "bottom-left", prefix)),
    )


def _seconds(value: Any, context: str) -> float:
    try:
        return parse_seconds(value)
    except ValidationError as exc:
        raise ValidationError(f"{context}: {exc}") from exc


def section_overlays(sections: Sequence[Section]) -> list[Overlay]:
    """Section titles as default four-second callouts on the output timeline."""
    return [
        Overlay(
            "callout",
            section.title,
            section.start,
            min(section.start + DEFAULT_DURATION["callout"], sections[-1].end),
            corner="bottom-left",
        )
        for section in sections
    ]


def load_overlays(project: Project, *, sections: Sequence[Section] = ()) -> list[Overlay]:
    """overlays.json, if present, followed by a callout for each of `sections`.

    An opening title at 0 replaces the first section callout. Every overlay must fit.
    """
    path = project.paths.overlays_json
    if not path.exists() and not sections:
        return []
    timeline = project.require_timeline("Run `vided trim` before defining output overlays")
    overlays: list[Overlay] = []
    if path.exists():
        document = validate_envelope(read_document(path), "overlays.json", "output", {"overlays"})
        raw = document.get("overlays")
        if not isinstance(raw, list):
            raise ValidationError("overlays must be a list")
        validate_fingerprint(document, timeline, STALE_OVERLAYS)
        overlays = [
            _parse_overlay(item, index, timeline.output_duration)
            for index, item in enumerate(raw, 1)
        ]
    generated = section_overlays(sections)
    if any(overlay.type == "title" and overlay.start == 0 for overlay in overlays):
        generated = generated[1:]
    overlays.extend(generated)
    video = project.config.video
    for index, overlay in enumerate(overlays, 1):
        fit_overlay(overlay, video.width, video.height, name=f"overlay {index} ({overlay.text!r})")
    return overlays


def overlay_warnings(project: Project, overlays: list[Overlay]) -> list[str]:
    """Advisory checks: reading time, collisions, and titles covering speech."""
    warnings: list[str] = []
    indicator = project.config.trim.speed_indicator
    speech: list[float] = []
    transcript = load_transcript(project) if any(o.type == "title" for o in overlays) else None
    if transcript is not None:
        lines = project_transcript(transcript.lines, project.timeline)
        speech = [word.start for line in lines for word in line.words]
    for index, overlay in enumerate(overlays, 1):
        words = len((overlay.text + " " + (overlay.subtitle or "")).split())
        if overlay.duration < 1 + words / 3:
            warnings.append(f"overlay {index} duration is shorter than 1 s + words/3")
        warnings.extend(
            f"overlays {other_index} and {index} overlap in the same corner"
            for other_index, other in enumerate(overlays[: index - 1], 1)
            if overlay.corner == other.corner
            and overlay.start < other.end
            and other.start < overlay.end
        )
        if overlay.type == "callout" and indicator.enabled and overlay.corner == indicator.corner:
            warnings.append(f"overlay {index} is in the speed-indicator corner")
        if overlay.type == "title" and any(
            overlay.start <= start < overlay.end for start in speech
        ):
            warnings.append(f"title overlay {index} overlaps unmuted transcript speech")
    return warnings


def render_overlays(
    project: Project, overlays: list[Overlay], *, dry_run: bool = False
) -> list[OverlayImage]:
    """Each overlay with its full-frame RGBA PNG, work/overlays/01.png, etc.

    A dry run names the images without writing them.
    """
    video = project.config.video
    directory = project.paths.work_dir / "overlays"
    images = [
        (overlay, directory / f"{index:02d}.png") for index, overlay in enumerate(overlays, 1)
    ]
    if not dry_run and images:
        directory.mkdir(parents=True, exist_ok=True)
        for overlay, path in images:
            render_overlay(overlay, video.width, video.height).save(path, "PNG")
    return images


def format_overlays(overlays: list[Overlay]) -> str:
    lines = ["#\tType\tStart\tEnd\tText"]
    lines.extend(
        f"{index}\t{overlay.type}\t{overlay.start:.3f}\t{overlay.end:.3f}\t"
        + " ".join(overlay.text.split())
        for index, overlay in enumerate(overlays, 1)
    )
    return "\n".join(lines)


def composite_overlays(
    image: Image.Image, timestamp: float, overlays: Sequence[OverlayImage]
) -> Image.Image:
    """Composite render PNGs in render order, including its quarter-second fades."""
    result = image.convert("RGBA")
    for overlay, path in overlays:
        if not overlay.start <= timestamp < overlay.end:
            continue
        fade_in = min(1.0, (timestamp - overlay.start) / FADE_SECONDS)
        fade_out = min(
            1.0, max(0.0, 1 - (timestamp - max(0, overlay.end - FADE_SECONDS)) / FADE_SECONDS)
        )
        with Image.open(path) as png:
            layer = png.convert("RGBA")
        opacity = fade_in * fade_out
        if opacity < 1:
            layer.putalpha(layer.getchannel("A").point(lambda value: round(value * opacity)))
        if layer.size != result.size:
            layer = layer.resize(result.size, Image.Resampling.LANCZOS)
        result = Image.alpha_composite(result, layer)
    return result


def preview_overlays(
    project: Project, overlays: list[Overlay], *, overwrite: bool = False
) -> list[Path]:
    """Extract midpoint stills from trimmed video and composite the render PNGs."""
    if not overlays:
        return []
    p = project.paths
    trimmed = project.require_file(p.trimmed, "Trimmed video", "trim")
    directory = p.output_dir / "overlay-previews"
    outputs = [directory / f"{index:02d}.jpg" for index in range(1, len(overlays) + 1)]
    for output in outputs:
        if output.exists() and not overwrite:
            raise already_exists("Overlay preview", output)
    ensure_tool("ffmpeg")
    images = render_overlays(project, overlays)
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="overlay-previews-", dir=p.work_dir) as temporary:
        frame = Path(temporary) / "frame.png"
        for overlay, output in zip(overlays, outputs, strict=True):
            timestamp = (overlay.start + overlay.end) / 2
            frame.unlink(missing_ok=True)
            run_command(
                [
                    *ffmpeg_base_args(overwrite=True),
                    "-ss",
                    f"{timestamp:.6f}",
                    "-i",
                    str(trimmed),
                    "-frames:v",
                    "1",
                    "-update",
                    "1",
                    str(frame),
                ]
            )
            with Image.open(frame) as image:
                composite_overlays(image, timestamp, images).convert("RGB").save(
                    output, "JPEG", quality=92
                )
    return outputs
