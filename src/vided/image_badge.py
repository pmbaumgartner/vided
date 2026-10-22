from __future__ import annotations

import math
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import TYPE_CHECKING

from .errors import ValidationError

if TYPE_CHECKING:
    from .overlays import Overlay

from PIL import Image, ImageDraw, ImageFilter, ImageFont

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


def load_badge_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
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


@cache
def _overlay_font(size: int, *, bold: bool) -> ImageFont.FreeTypeFont:
    """Load the bundled Inter weight used by titles and lower-thirds."""
    name = "Inter-SemiBold.ttf" if bold else "Inter-Regular.ttf"
    return ImageFont.truetype(str(resources.files("vided.data").joinpath(name)), size)


@dataclass(frozen=True)
class OverlayStyle:
    ground: tuple[int, int, int]
    text: tuple[int, int, int]
    edge: Color
    shadow_alpha: int


DARK_OVERLAY_STYLE = OverlayStyle((12, 13, 16), (255, 255, 255), (255, 255, 255, 28), 90)
LIGHT_OVERLAY_STYLE = OverlayStyle((246, 246, 247), (14, 15, 18), (0, 0, 0, 22), 60)
PANEL_ALPHA = {"dark": 200, "light": 218}
DIM_ALPHA = 215
SUBTITLE_ALPHA = 170


@dataclass(frozen=True)
class TextBlock:
    text: str
    font: ImageFont.FreeTypeFont
    bbox: tuple[float, float, float, float]
    spacing: int
    alpha: int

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
    padding_x: int
    padding_y: int
    gap: int

    @property
    def width(self) -> int:
        return math.ceil(max(block.width for block in self.blocks)) + 2 * self.padding_x

    @property
    def height(self) -> int:
        return (
            math.ceil(sum(block.height for block in self.blocks))
            + self.gap * (len(self.blocks) - 1)
            + 2 * self.padding_y
        )


def _wrap_text(text: str, font: ImageFont.FreeTypeFont, width: int) -> str:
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
    inset = max(8, round(short * 0.07))
    padding_x = max(8, round(short * 0.032))
    padding_y = max(6, round(short * 0.022))
    title = overlay.type == "title"
    max_width = width - 2 * (inset + padding_x)
    max_height = height - 2 * inset
    if not title:
        max_width = min(max_width, round(width * 0.8) - 2 * padding_x)
        max_height = min(max_height, round(height * 0.4))
    default = max(12, round(short * (0.08 if title else 0.04)))
    subtitle_scale = 0.42 if title else 0.64
    draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))

    def layout_at(size: int) -> OverlayLayout | None:
        blocks = []
        for text, font_size, bold, alpha in (
            (overlay.text, size, True, 255),
            (overlay.subtitle, max(8, round(size * subtitle_scale)), False, SUBTITLE_ALPHA),
        ):
            if not text:
                continue
            font = _overlay_font(font_size, bold=bold)
            wrapped = _wrap_text(text, font, max_width)
            spacing = max(2, round(font_size * 0.2))
            bbox = draw.multiline_textbbox((0, 0), wrapped, font=font, spacing=spacing)
            blocks.append(TextBlock(wrapped, font, bbox, spacing, alpha))
        gap = max(4, round(size * (0.45 if title else 0.3)))
        layout = OverlayLayout(tuple(blocks), inset, padding_x, padding_y, gap)
        fits = (
            blocks
            and all(
                block.width <= max_width and len(block.text.split("\n")) <= (3 if title else 2)
                for block in blocks
            )
            and layout.height <= max_height
        )
        return layout if fits else None

    # Text that fails at the minimum size fails at every size; reject it in one pass.
    if layout_at(12) is not None:
        for size in range(default, 11, -1):
            if layout := layout_at(size):
                return layout
    raise ValidationError(f"{label}: text does not fit at the minimum font size")


def _paint(image: Image.Image, mask: Image.Image, color: Color) -> None:
    """Composite one color through a coverage mask, keeping straight alpha correct."""
    layer = Image.new("RGBA", image.size, color)
    layer.putalpha(mask.point(lambda value: value * color[3] // 255))
    image.alpha_composite(layer)


def _lift(width: int, height: int) -> Image.Image:
    """Faint top-center glow mask for solid dark titles, blurred at reduced size."""
    scale = 8
    w, h = max(1, width // scale), max(1, height // scale)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).ellipse((w * 0.15, -h * 0.4, w * 0.85, h * 0.9), fill=18)
    mask = mask.filter(ImageFilter.GaussianBlur(max(1, 220 // scale)))
    return mask.resize((width, height), Image.Resampling.BICUBIC)


def _draw_overlay(overlay: Overlay, width: int, height: int, layout: OverlayLayout) -> Image.Image:
    style = DARK_OVERLAY_STYLE if overlay.theme == "dark" else LIGHT_OVERLAY_STYLE
    title = overlay.type == "title"
    size = (width, height)
    if title:
        alpha = DIM_ALPHA if overlay.background == "dim" else 255
        image = Image.new("RGBA", size, (*style.ground, alpha))
        if overlay.theme == "dark" and overlay.background != "dim":
            _paint(image, _lift(width, height), (255, 255, 255, 255))
        x = (width - layout.width) / 2
        y = (height - layout.height) / 2
    else:
        image = Image.new("RGBA", size, (0, 0, 0, 0))
        corner = overlay.position or "bottom-left"
        x = width - layout.inset - layout.width if corner.endswith("right") else layout.inset
        y = height - layout.inset - layout.height if corner.startswith("bottom") else layout.inset
        short = min(width, height)
        radius = max(4, round(short * 0.011))
        box = (x, y, x + layout.width - 1, y + layout.height - 1)
        offset = round(short * 0.0075)
        shadow = Image.new("L", size, 0)
        ImageDraw.Draw(shadow).rounded_rectangle(
            (x, y + offset, x + layout.width - 1, y + layout.height - 1 + offset),
            radius=radius,
            fill=255,
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(max(1, round(short * 0.02))))
        _paint(image, shadow, (0, 0, 0, style.shadow_alpha))
        panel = Image.new("L", size, 0)
        ImageDraw.Draw(panel).rounded_rectangle(box, radius=radius, fill=255)
        _paint(image, panel, (*style.ground, PANEL_ALPHA[overlay.theme]))
        edge = Image.new("L", size, 0)
        ImageDraw.Draw(edge).rounded_rectangle(box, radius=radius, outline=255, width=1)
        _paint(image, edge, style.edge)
    cursor = y + layout.padding_y
    for block in layout.blocks:
        left = x + (layout.width - block.width) / 2 if title else x + layout.padding_x
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).multiline_text(
            (left - block.bbox[0], cursor - block.bbox[1]),
            block.text,
            font=block.font,
            fill=255,
            spacing=block.spacing,
            align="center" if title else "left",
        )
        _paint(image, mask, (*style.text, block.alpha))
        cursor += block.height + layout.gap
    return image


def render_title_card(overlay: Overlay, width: int, height: int) -> Image.Image:
    """Render an opaque or dim full-frame title card."""
    if overlay.type != "title":
        raise ValidationError("render_title_card requires a title overlay")
    return _draw_overlay(overlay, width, height, fit_overlay(overlay, width, height))


def render_lower_third(overlay: Overlay, width: int, height: int) -> Image.Image:
    """Render a corner panel on a transparent full-frame canvas."""
    if overlay.type != "lower-third":
        raise ValidationError("render_lower_third requires a lower-third overlay")
    return _draw_overlay(overlay, width, height, fit_overlay(overlay, width, height))
