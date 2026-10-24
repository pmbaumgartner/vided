from __future__ import annotations

from PIL import ImageFont
import pytest

from vided.errors import ValidationError
from vided.image_badge import fit_overlay, render_lower_third, render_title_card
from vided.overlays import Overlay

from vided.image_badge import DARK_BADGE_STYLE, LIGHT_BADGE_STYLE, render_text_badge


def test_render_text_badge_generates_non_empty_rgba_image() -> None:
    font = ImageFont.load_default(size=16)

    image = render_text_badge("1.25s", font, style=DARK_BADGE_STYLE)

    assert image.mode == "RGBA"
    assert image.size[0] > 0
    assert image.size[1] > 0
    assert image.getchannel("A").getbbox() is not None


def test_render_text_badge_applies_style_and_scales_with_font() -> None:
    small_font = ImageFont.load_default(size=14)
    large_font = ImageFont.load_default(size=28)

    dark = render_text_badge("8x", small_font, style=DARK_BADGE_STYLE)
    light = render_text_badge("8x", small_font, style=LIGHT_BADGE_STYLE)
    large = render_text_badge("8x", large_font, style=DARK_BADGE_STYLE)

    assert dark.tobytes() != light.tobytes()
    assert large.size[0] > dark.size[0]
    assert large.size[1] > dark.size[1]


@pytest.mark.parametrize("corner", ["top-left", "top-right", "bottom-left", "bottom-right"])
def test_lower_third_corner_and_transparency(corner):
    overlay = Overlay("lower-third", "Renée — café", 0, 4, subtitle="NASA", position=corner)
    image = render_lower_third(overlay, 1280, 720)
    assert image.mode == "RGBA"
    assert image.size == (1280, 720)
    alpha = image.getchannel("A")
    # The panel is the only region above the soft shadow's opacity.
    panel = alpha.point(lambda value: 255 if value > 150 else 0).getbbox()
    assert panel is not None
    left, top, right, bottom = panel
    assert 0 < left < right < 1280
    assert 0 < top < bottom < 720
    assert (left < 1280 - right) if corner.endswith("left") else (left > 1280 - right)
    assert (top < 720 - bottom) if corner.startswith("top") else (top > 720 - bottom)
    assert alpha.getpixel((640, 360)) == 0


@pytest.mark.parametrize(
    "kind,renderer", [("title", render_title_card), ("lower-third", render_lower_third)]
)
def test_unfittable_text_identifies_overlay(kind, renderer):
    overlay = Overlay(kind, "Impossible" * 100, 0, 3)
    with pytest.raises(ValidationError, match="overlay.*Impossible.*does not fit"):
        renderer(overlay, 640, 360)
    with pytest.raises(ValidationError, match="overlay.*subtitle.*does not fit"):
        fit_overlay(
            Overlay(kind, "Short", 0, 3, subtitle="subtitle" * 100),
            640,
            360,
            name="overlay with subtitle",
        )


@pytest.mark.parametrize(
    "theme,background",
    [("dark", "solid"), ("dark", "dim"), ("light", "solid"), ("light", "dim")],
)
def test_title_background_and_frame(theme, background):
    image = render_title_card(
        Overlay("title", "NASA", 0, 3, subtitle="Universe", theme=theme, background=background),
        640,
        360,
    )
    assert image.size == (640, 360)
    assert image.mode == "RGBA"
    pixel = image.getpixel((0, 0))
    assert isinstance(pixel, tuple)
    *rgb, corner_alpha = pixel
    assert corner_alpha == 255 if background == "solid" else 0 < corner_alpha < 255
    assert max(rgb) < 40 if theme == "dark" else min(rgb) > 215


def test_long_title_wraps_and_shrinks():
    overlay = Overlay("title", "Exploring the universe and distant galaxies " * 5, 0, 3)
    layout = fit_overlay(overlay, 640, 360)
    main = layout.blocks[0]
    assert 1 < len(main.text.splitlines()) <= 3
    assert 12 <= main.font.size
    assert layout.width <= 640 - 2 * layout.inset
    assert layout.height <= 360 - 2 * layout.inset
