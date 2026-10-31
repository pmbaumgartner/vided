"""Validated, non-time-shifting overlays on the trimmed output timeline."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from typing import Any, Literal, cast

from PIL import Image

from .errors import ValidationError, already_exists
from .ffmpeg import ensure_tool, ffmpeg_base_args, run_command
from .image_badge import fit_overlay, render_lower_third, render_title_card
from .output_document import read_document, validate_envelope, validate_fingerprint
from .config import SpeedIndicatorSettings
from .project import Project
from .sections import Section
from .time_ranges import parse_timestamp
from .transcribe import project_transcript, source_segments
from .trim_timeline import TrimTimeline

STALE_OVERLAYS = (
    "overlays.json trim_timeline does not match the current trim. "
    'Review the overlays against work/transcript.md, then set trim_timeline to "{fingerprint}".'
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

    @property
    def duration(self) -> float:
        return self.end - self.start


def _parse_overlay(item: Any, index: int, duration: float) -> Overlay:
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
    )


def _speech_starts(path: Path, segments: TrimTimeline) -> list[float]:
    if not path.exists():
        return []
    try:
        transcript = read_document(path)
        projected, _ = project_transcript(source_segments(transcript), segments)
        return [word.start for line in projected for word in line.words]
    except (ValidationError, KeyError, TypeError) as exc:
        print(f"Warning: cannot check overlay speech overlap: {exc}", file=sys.stderr)
        return []


def _warn_overlays(
    overlays: list[Overlay], indicator: SpeedIndicatorSettings, speech: list[float]
) -> None:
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
            and indicator.enabled
            and overlay.position == indicator.corner
        ):
            print(f"Warning: overlay {index} is in the speed-indicator corner", file=sys.stderr)
        if overlay.type == "title" and any(
            overlay.start <= start < overlay.end for start in speech
        ):
            print(
                f"Warning: title overlay {index} overlaps unmuted transcript speech",
                file=sys.stderr,
            )


def section_overlays(sections: list[Section]) -> list[Overlay]:
    """Build default four-second lower-thirds on the output timeline."""
    return [
        Overlay(
            "lower-third",
            section.title,
            section.start,
            min(section.start + 4, sections[-1].end),
            position="bottom-left",
        )
        for section in sections
    ]


def load_overlays(project: Project, *, sections: list[Section] | None = None) -> list[Overlay]:
    """Load and merge overlays, applying defaults/clipping and advisory warnings."""
    segments = project.require_timeline("Run vided trim before defining output overlays")
    path = project.paths.overlays_json
    document = (
        validate_envelope(read_document(path), "overlays.json")
        if path.exists() or sections is None
        else {"overlays": []}
    )
    if set(document) - {"schema_version", "timeline", "trim_timeline", "overlays"}:
        raise ValidationError("overlays.json has unknown keys")
    raw = document.get("overlays")
    if not isinstance(raw, list):
        raise ValidationError("overlays must be a list")
    if path.exists():
        validate_fingerprint(document, segments, STALE_OVERLAYS)
    overlays = [
        _parse_overlay(item, index, segments.output_duration) for index, item in enumerate(raw, 1)
    ]
    if sections:
        generated = section_overlays(sections)
        if any(overlay.type == "title" and overlay.start == 0 for overlay in overlays):
            generated = generated[1:]
        overlays.extend(generated)
    video = project.config.video
    for index, overlay in enumerate(overlays, 1):
        fit_overlay(overlay, video.width, video.height, name=f"overlay {index} ({overlay.text!r})")
    speech = (
        _speech_starts(project.paths.transcript_json, segments)
        if any(o.type == "title" for o in overlays)
        else []
    )
    _warn_overlays(overlays, project.config.trim.speed_indicator, speech)
    return overlays


def render_overlays(project: Project, overlays: list[Overlay]) -> list[Path]:
    """Write overlays as full-frame RGBA PNGs to work/overlays/01.png, etc."""
    if not overlays:
        return []
    video = project.config.video
    directory = project.paths.work_dir / "overlays"
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for index, overlay in enumerate(overlays, 1):
        render = render_title_card if overlay.type == "title" else render_lower_third
        image = render(overlay, video.width, video.height)
        path = directory / f"{index:02d}.png"
        image.save(path, "PNG")
        paths.append(path)
    return paths


def format_overlays(overlays: list[Overlay]) -> str:
    lines = ["#\tType\tStart\tEnd\tText"]
    lines.extend(
        f"{index}\t{overlay.type}\t{overlay.start:.3f}\t{overlay.end:.3f}\t"
        + " ".join(overlay.text.split())
        for index, overlay in enumerate(overlays, 1)
    )
    return "\n".join(lines)


def composite_overlays(
    image: Image.Image,
    timestamp: float,
    overlays: list[Overlay],
    paths: list[Path],
) -> Image.Image:
    """Composite render PNGs in render order, including its quarter-second fades."""
    result = image.convert("RGBA")
    for overlay, path in zip(overlays, paths, strict=True):
        if not overlay.start <= timestamp < overlay.end:
            continue
        fade_in = min(1.0, (timestamp - overlay.start) / 0.25)
        fade_out = min(1.0, max(0.0, 1 - (timestamp - max(0, overlay.end - 0.25)) / 0.25))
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
    project: Project, *, overlays: list[Overlay] | None = None, overwrite: bool = False
) -> list[Path]:
    """Extract midpoint stills from trimmed video and composite the render PNGs."""
    if overlays is None:
        overlays = load_overlays(project)
    if not overlays:
        return []
    p = project.paths
    if not p.trimmed.is_file():
        raise FileNotFoundError(f"Trimmed video not found: {p.trimmed}. Run `vided trim` first.")
    directory = p.output_dir / "overlay-previews"
    outputs = [directory / f"{index:02d}.jpg" for index in range(1, len(overlays) + 1)]
    for output in outputs:
        if output.exists() and not overwrite:
            raise already_exists("Overlay preview", output)
    ensure_tool("ffmpeg")
    paths = render_overlays(project, overlays)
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
                    str(p.trimmed),
                    "-frames:v",
                    "1",
                    "-update",
                    "1",
                    str(frame),
                ]
            )
            with Image.open(frame) as image:
                composite_overlays(image, timestamp, overlays, paths).convert("RGB").save(
                    output, "JPEG", quality=92
                )
    return outputs
