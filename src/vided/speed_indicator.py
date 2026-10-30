"""The trim speed badge: one label, one PNG, and its corner on sped-up segments."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .config import SpeedIndicatorSettings
from .ffmpeg import VideoInfo, ffmpeg_number
from .image_badge import DARK_BADGE_STYLE, LIGHT_BADGE_STYLE, bundled_font, render_text_badge
from .trim_timeline import TrimSegment, TrimTimeline

_ICON = "▶▶"


def _shows_badge(segment: TrimSegment, settings: SpeedIndicatorSettings) -> bool:
    return (
        segment.speed > 1.0
        and segment.source_duration / segment.speed >= settings.min_display_seconds
    )


def _scaled(short_edge: int, ratio: float, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, int(round(short_edge * ratio))))


@dataclass(frozen=True)
class SpeedBadge:
    path: Path
    label: str
    settings: SpeedIndicatorSettings
    short_edge: int

    def shows_on(self, segment: TrimSegment) -> bool:
        return _shows_badge(segment, self.settings)

    @property
    def position(self) -> str:
        """Overlay coordinates inset from the configured corner, scaled to the frame."""
        inset = _scaled(self.short_edge, 0.035, 8, 48)
        corner = self.settings.corner
        x = str(inset) if corner.endswith("left") else f"main_w-overlay_w-{inset}"
        y = str(inset) if corner.startswith("top") else f"main_h-overlay_h-{inset}"
        return f"x={x}:y={y}"

    def write(self) -> None:
        font = bundled_font(_scaled(self.short_edge, 0.04, 14, 52), bold=True)
        style = DARK_BADGE_STYLE if self.settings.style == "dark" else LIGHT_BADGE_STYLE
        image = render_text_badge(f"{_ICON} {self.label}", font, style=style)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        image.save(self.path, "PNG")


def plan_speed_badge(
    settings: SpeedIndicatorSettings,
    timeline: TrimTimeline,
    video: VideoInfo,
    work_dir: Path,
) -> SpeedBadge | None:
    """A badge for segments sped up long enough to show it, labelled with their top speed."""
    if not settings.enabled:
        return None
    speeds = [segment.speed for segment in timeline.segments if _shows_badge(segment, settings)]
    if not speeds:
        return None
    label = f"{ffmpeg_number(max(speeds))}x"
    safe = "".join(char if char.isalnum() else "_" for char in label).strip("_") or "speed"
    return SpeedBadge(
        work_dir / f"speed-indicator-{safe}-{settings.style}.png",
        label,
        settings,
        max(1, min(video.width, video.height)),
    )
