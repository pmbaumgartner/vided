"""Source-time titles and callouts, placed on the trimmed output without shifting it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal, cast, get_args

from PIL import Image

from .config import Corner, Theme
from .documents import check_fields, read_document, seconds_field, validate_envelope
from .errors import ValidationError, already_exists, warn
from .ffmpeg import ffmpeg_base_args, ffmpeg_decimal, run_command
from .project import Project
from .sections import Section
from .text_images import fit_overlay, render_overlay
from .transcribe import lines_to_output, load_transcript
from .trim_timeline import TrimTimeline

FILE = "overlays.json"

OverlayType = Literal["title", "callout"]
Background = Literal["solid", "dim"]
DEFAULT_DURATION = {"title": 3.0, "callout": 4.0}
FADE_SECONDS = 0.25


@dataclass(frozen=True)
class Overlay:
    """One title or callout, placed on the current trim: start and end are output times."""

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


def _choice(item: dict[str, Any], name: str, *, choices: Any, default: str, prefix: str) -> str:
    value = item.get(name, default)
    if value not in get_args(choices):
        raise ValidationError(f"{prefix} {name} must be one of: {', '.join(get_args(choices))}")
    return value


def _parse_overlay(item: Any, index: int, timeline: TrimTimeline) -> Overlay | None:
    prefix = f"{FILE} overlay {index}"
    if not isinstance(item, dict):
        raise ValidationError(f"{prefix} must be an object")
    kind = item.get("type")
    if kind not in get_args(OverlayType):
        raise ValidationError(f"{prefix} type must be one of: {', '.join(get_args(OverlayType))}")
    title = kind == "title"
    allowed = {"type", "text", "subtitle", "source_start", "duration", "theme"}
    check_fields(item, allowed | {"background" if title else "corner"}, f"{prefix} ({kind})")
    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValidationError(f"{prefix} text must be non-empty")
    subtitle = item.get("subtitle")
    if "subtitle" in item and not isinstance(subtitle, str):
        raise ValidationError(f"{prefix} subtitle must be text")
    source_start = seconds_field(item.get("source_start"), f"{prefix} source_start")
    length = seconds_field(item.get("duration", DEFAULT_DURATION[kind]), f"{prefix} duration")
    if length <= 0:
        raise ValidationError(f"{prefix} duration must be positive")
    duration = timeline.output_duration
    start = timeline.point_to_output(source_start)
    if start >= duration:
        warn(f"{prefix} starts after the last kept moment of the trim; skipping it")
        return None
    return Overlay(
        type=cast(OverlayType, kind),
        text=text,
        start=start,
        end=min(start + length, duration),
        subtitle=subtitle,
        theme=cast(Theme, _choice(item, "theme", choices=Theme, default="dark", prefix=prefix)),
        background=cast(
            Background,
            _choice(item, "background", choices=Background, default="solid", prefix=prefix),
        )
        if title
        else None,
        corner=None
        if title
        else cast(
            Corner, _choice(item, "corner", choices=Corner, default="bottom-left", prefix=prefix)
        ),
    )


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


def parse_overlays(data: Any, timeline: TrimTimeline) -> list[Overlay]:
    """Validate an overlays document and place it on `timeline`.

    `source_start` is shown at its output time, or the next kept moment if the trim removed it;
    `duration` is output seconds, ending by the trimmed duration.
    """
    document = validate_envelope(data, FILE, fields={"overlays"})
    raw = document.get("overlays")
    if not isinstance(raw, list):
        raise ValidationError(f"{FILE} overlays must be a list")
    parsed = [_parse_overlay(item, index, timeline) for index, item in enumerate(raw, 1)]
    return [overlay for overlay in parsed if overlay is not None]


def load_overlays(project: Project, *, sections: Sequence[Section] = ()) -> list[Overlay]:
    """overlays.json, if present, followed by a callout for each of `sections`.

    An opening title at 0 replaces the first section callout. Every overlay must fit.
    """
    path = project.paths.overlays_json
    if not path.exists() and not sections:
        return []
    timeline = project.require_timeline(f"Run {project.hint('trim')} before defining overlays")
    overlays = parse_overlays(read_document(path), timeline) if path.exists() else []
    generated = section_overlays(sections)
    if any(overlay.type == "title" and overlay.start == 0 for overlay in overlays):
        generated = generated[1:]
    overlays.extend(generated)
    media_info = project.config.media_info
    for index, overlay in enumerate(overlays, 1):
        fit_overlay(
            overlay,
            media_info.width,
            media_info.height,
            name=f"overlay {index} ({overlay.text!r})",
        )
    return overlays


def overlay_warnings(project: Project, overlays: list[Overlay]) -> list[str]:
    """Advisory checks: reading time, collisions, and titles covering speech."""
    warnings: list[str] = []
    indicator = project.config.trim.speed_indicator
    speech: list[float] = []
    if any(overlay.type == "title" for overlay in overlays):
        lines = lines_to_output(load_transcript(project).lines, project.timeline)
        speech = [word.output_start for line in lines for word in line.words]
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
    media_info = project.config.media_info
    directory = project.paths.overlays_dir
    images = [
        (overlay, directory / f"{index:02d}.png") for index, overlay in enumerate(overlays, 1)
    ]
    if not dry_run and images:
        directory.mkdir(parents=True, exist_ok=True)
        for overlay, path in images:
            render_overlay(overlay, media_info.width, media_info.height).save(path, "PNG")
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
            layer.putalpha(
                layer.getchannel("A").point(lambda value, opacity=opacity: round(value * opacity))
            )
        if layer.size != result.size:
            layer = layer.resize(result.size, Image.Resampling.LANCZOS)
        result = Image.alpha_composite(result, layer)
    return result


def _still_command(trimmed: Path, timestamp: float, output: Path) -> list[str]:
    return [
        *ffmpeg_base_args(overwrite=True),
        "-ss",
        ffmpeg_decimal(timestamp),
        "-i",
        str(trimmed),
        "-frames:v",
        "1",
        "-update",
        "1",
        str(output),
    ]


def preview_overlays(
    project: Project, overlays: list[Overlay], *, overwrite: bool = False, dry_run: bool = False
) -> list[Path]:
    """Extract midpoint stills from trimmed video and composite the render PNGs.

    A dry run prints each still's ffmpeg command and writes nothing.
    """
    if not overlays:
        return []
    p = project.paths
    trimmed = project.require_file(p.trimmed, "Trimmed video", "trim")
    directory = p.overlay_previews_dir
    outputs = [directory / f"{index:02d}.jpg" for index in range(1, len(overlays) + 1)]
    if dry_run:
        for overlay, output in zip(overlays, outputs, strict=True):
            run_command(
                _still_command(trimmed, (overlay.start + overlay.end) / 2, output), dry_run=True
            )
        return outputs
    for output in outputs:
        if output.exists() and not overwrite:
            raise already_exists("Overlay preview", output)
    images = render_overlays(project, overlays)
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="overlay-previews-", dir=p.work_dir) as temporary:
        frame = Path(temporary) / "frame.png"
        for overlay, output in zip(overlays, outputs, strict=True):
            timestamp = (overlay.start + overlay.end) / 2
            frame.unlink(missing_ok=True)
            run_command(_still_command(trimmed, timestamp, frame))
            with Image.open(frame) as image:
                composite_overlays(image, timestamp, images).convert("RGB").save(
                    output, "JPEG", quality=92
                )
    return outputs
