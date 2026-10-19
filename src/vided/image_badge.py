from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .errors import ValidationError

if TYPE_CHECKING:
    from .overlays import Overlay

from PIL import Image, ImageDraw, ImageFont

Color = tuple[int, int, int, int]

_FONT_CANDIDATES = [
    "Arial Unicode.ttf",
    "DejaVuSans-Bold.ttf",
    "DejaVuSans.ttf",
    "NotoSansSymbols2-Regular.ttf",
    "NotoSansSymbols-Regular.ttf",
    "Segoe UI Symbol.ttf",
    "Apple Symbols.ttf",
    "Arial Bold.ttf",
    "Arial.ttf",
    "Helvetica.ttf",
    "Helvetica.ttc",
    "DejaVuSans-Bold.ttf",
    "DejaVuSans.ttf",
    "LiberationSans-Bold.ttf",
    "LiberationSans-Regular.ttf",
]


def load_badge_font(
    size: int, path: Path | None = None
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if path is not None:
        try:
            return ImageFont.truetype(str(path), size)
        except (OSError, ValueError) as exc:
            raise ValidationError(f"Cannot load overlay font: {path}: {exc}") from exc
    for candidate in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


@dataclass(frozen=True)
class BadgeStyle:
    box_fill: Color
    box_outline: Color
    text_fill: Color
    stroke_fill: Color


DARK_BADGE_STYLE = BadgeStyle(
    box_fill=(0, 0, 0, 166),
    box_outline=(255, 255, 255, 80),
    text_fill=(255, 255, 255, 255),
    stroke_fill=(0, 0, 0, 220),
)
LIGHT_BADGE_STYLE = BadgeStyle(
    box_fill=(255, 255, 255, 178),
    box_outline=(0, 0, 0, 84),
    text_fill=(0, 0, 0, 255),
    stroke_fill=(255, 255, 255, 230),
)


def render_text_badge(
    label: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    *,
    style: BadgeStyle,
) -> Image.Image:
    measure = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    font_size = max(12, int(getattr(font, "size", 16)))
    stroke_width = max(1, round(font_size * 0.08))
    padding_x = max(8, round(font_size * 0.55))
    padding_y = max(5, round(font_size * 0.35))
    left, top, right, bottom = measure.textbbox(
        (0, 0),
        label,
        font=font,
        stroke_width=stroke_width,
    )
    text_width = int(math.ceil(right - left))
    text_height = int(math.ceil(bottom - top))
    width = text_width + padding_x * 2
    height = text_height + padding_y * 2

    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (0, 0, width - 1, height - 1),
        radius=max(6, round(height * 0.22)),
        fill=style.box_fill,
        outline=style.box_outline,
        width=1,
    )
    text_x = (width - text_width) / 2 - left
    text_y = (height - text_height) / 2 - top
    draw.text(
        (text_x, text_y),
        label,
        font=font,
        fill=style.text_fill,
        stroke_width=stroke_width,
        stroke_fill=style.stroke_fill,
    )
    return image


@dataclass(frozen=True)
class TextBlock:
    text: str
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont
    bbox: tuple[float, float, float, float]
    spacing: int

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]


@dataclass(frozen=True)
class OverlayLayout:
    blocks: tuple[TextBlock, ...]
    inset: int
    padding: int
    gap: int

    @property
    def width(self) -> int:
        return math.ceil(max(block.width for block in self.blocks)) + 2 * self.padding

    @property
    def height(self) -> int:
        return (
            math.ceil(sum(block.height for block in self.blocks))
            + self.gap * (len(self.blocks) - 1)
            + 2 * self.padding
        )


def _wrap_text(text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont, width: int) -> str:
    """Wrap words, preserving explicit newlines; overlong words fail the fit check."""
    draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}" if line else word
            if line and draw.textlength(candidate, font=font) > width:
                lines.append(line)
                line = word
            else:
                line = candidate
        lines.append(line)
    return "\n".join(lines)


def fit_overlay(
    overlay: Overlay, width: int, height: int, *, name: str | None = None
) -> OverlayLayout:
    """Measure exactly the layout used by rendering, or reject text that cannot fit.

    Titles allow three lines per text block, lower-thirds two. Both main text
    and subtitle shrink together; the minimum main font size is 12 pixels.
    """
    label = name or f"overlay {overlay.text!r}"
    if width <= 0 or height <= 0:
        raise ValidationError(f"{label}: video dimensions must be positive")
    short = min(width, height)
    inset = max(8, min(48, round(short * 0.035)))
    padding = max(6, round(short * 0.025))
    title = overlay.type == "title"
    max_width = width - 2 * (inset + padding)
    max_height = height - 2 * inset
    if not title:
        max_width = min(max_width, round(width * 0.8) - 2 * padding)
        max_height = min(max_height, round(height * 0.4))
    default = max(12, round(short * (0.075 if title else 0.045)))
    draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    for size in range(default, 11, -1):
        blocks = []
        for text, font_size in (
            (overlay.text, size),
            (overlay.subtitle, max(8, round(size * 0.6))),
        ):
            if not text:
                continue
            font = load_badge_font(font_size, overlay.font)
            wrapped = _wrap_text(text, font, max_width)
            spacing = max(2, round(font_size * 0.2))
            bbox = draw.multiline_textbbox((0, 0), wrapped, font=font, spacing=spacing)
            blocks.append(TextBlock(wrapped, font, bbox, spacing))
        layout = OverlayLayout(tuple(blocks), inset, padding, max(4, round(size * 0.3)))
        if (
            blocks
            and all(
                block.width <= max_width and len(block.text.split("\n")) <= (3 if title else 2)
                for block in blocks
            )
            and layout.height <= max_height
        ):
            return layout
    raise ValidationError(f"{label}: text does not fit at the minimum font size")


def _draw_overlay(overlay: Overlay, width: int, height: int, layout: OverlayLayout) -> Image.Image:
    style = DARK_BADGE_STYLE if overlay.theme == "dark" else LIGHT_BADGE_STYLE
    title = overlay.type == "title"
    background = (
        (*style.box_fill[:3], 255 if overlay.background != "dim" else style.box_fill[3])
        if title
        else (0, 0, 0, 0)
    )
    image = Image.new("RGBA", (width, height), background)
    draw = ImageDraw.Draw(image)
    if title:
        x = (width - layout.width) / 2
        y = (height - layout.height) / 2
    else:
        corner = overlay.position or "bottom-left"
        x = width - layout.inset - layout.width if corner.endswith("right") else layout.inset
        y = height - layout.inset - layout.height if corner.startswith("bottom") else layout.inset
        draw.rounded_rectangle(
            (x, y, x + layout.width - 1, y + layout.height - 1),
            radius=max(4, layout.padding),
            fill=style.box_fill,
            outline=style.box_outline,
        )
    cursor = y + layout.padding
    for block in layout.blocks:
        left = x + (layout.width - block.width) / 2 if title else x + layout.padding
        draw.multiline_text(
            (left - block.bbox[0], cursor - block.bbox[1]),
            block.text,
            font=block.font,
            fill=style.text_fill,
            spacing=block.spacing,
            align="center" if title else "left",
        )
        cursor += block.height + layout.gap
    return image


def render_title_card(overlay: Overlay, width: int, height: int) -> Image.Image:
    """Render an opaque or dim full-frame title card."""
    if overlay.type != "title":
        raise ValidationError("render_title_card requires a title overlay")
    return _draw_overlay(overlay, width, height, fit_overlay(overlay, width, height))


def render_lower_third(overlay: Overlay, width: int, height: int) -> Image.Image:
    """Render a corner banner on a transparent full-frame canvas."""
    if overlay.type != "lower-third":
        raise ValidationError("render_lower_third requires a lower-third overlay")
    return _draw_overlay(overlay, width, height, fit_overlay(overlay, width, height))
