from __future__ import annotations

import math
import shutil
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .errors import ValidationError, already_exists
from .ffmpeg import probe_media, run_command
from .frames import build_frame_extraction_command, frame_timestamps
from .overlays import OverlayImage, composite_overlays, load_overlays, render_overlays
from .project import Project
from .redactions import ResolvedRedaction, load_redactions, resolve_redactions
from .text_images import DARK_BADGE_STYLE, bundled_font, render_text_badge

BACKGROUND = "#101218"
NORMAL_BORDER = "#303746"
REDACTION_BORDER = "#7db8ff"
REDACTION_FILL = (125, 184, 255, 34)
CAPTION_TEXT = "#eef1f5"
ContactSheetSource = Literal["trimmed", "final"]
IMAGE_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}


def render_contact_sheet(
    project: Project,
    *,
    source: ContactSheetSource | None = None,
    final_video: Path | None = None,
    output: Path | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> Path:
    """Sample frames at the UI's thumbnail interval into one image.

    The trimmed sheet previews redactions and overlays; the final sheet shows the render.
    `source` defaults to final when `final_video` is given, and to trimmed otherwise.
    """
    p = project.paths
    if source is None:
        source = "trimmed" if final_video is None else "final"
    if final_video is not None and source != "final":
        raise ValidationError(
            "--final-video samples a final render; it cannot be used with --source trimmed"
        )
    if source == "trimmed":
        video = project.require_file(p.trimmed, "Trimmed video", "trim")
    else:
        final = p.final if final_video is None else final_video.resolve()
        video = project.require_file(final, "Final video", "render")
    output = p.contact_sheet(source) if output is None else output.resolve()
    if output.suffix.lower() not in IMAGE_FORMATS:
        raise ValidationError(f"contact sheet output must be a .jpg, .jpeg or .png file: {output}")
    if output.exists() and not overwrite and not dry_run:
        raise already_exists("Contact sheet", output)

    overlays = load_overlays(project) if source == "trimmed" else []
    overlay_images = render_overlays(project, overlays, dry_run=dry_run)

    frames = project.config.frames
    info = probe_media(video)
    timestamps = frame_timestamps(info.duration, frames.interval)

    work_dir = p.contact_sheet_frames_dir(source)
    frame_paths = [work_dir / f"frame_{index + 1:06d}.jpg" for index in range(len(timestamps))]

    if not dry_run:
        output.parent.mkdir(parents=True, exist_ok=True)
        if work_dir.exists():
            shutil.rmtree(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)

    for timestamp, frame_path in zip(timestamps, frame_paths, strict=True):
        cmd = build_frame_extraction_command(
            video,
            frame_path,
            timestamp=timestamp,
            thumbnail_width=frames.thumbnail_width,
            overwrite=True,
        )
        run_command(cmd, dry_run=dry_run)
    if dry_run:
        return output

    extracted = [
        (path, time) for path, time in zip(frame_paths, timestamps, strict=True) if path.is_file()
    ]
    if not extracted:
        raise ValidationError(f"No frames were extracted from {source} video: {video}")

    redactions = resolve_redactions(load_redactions(project), project.timeline)
    compose_contact_sheet(
        [path for path, _ in extracted],
        timestamps=[time for _, time in extracted],
        redactions=redactions,
        output=output,
        draw_redactions=source == "trimmed",
        video_size=(info.width, info.height),
        overlays=overlay_images,
    )
    return output


def compose_contact_sheet(  # noqa: PLR0913 - keyword-only
    frame_paths: list[Path],
    *,
    timestamps: list[float],
    redactions: list[ResolvedRedaction],
    output: Path,
    draw_redactions: bool = False,
    video_size: tuple[int, int] | None = None,
    overlays: list[OverlayImage] | None = None,
) -> Path:
    if len(frame_paths) != len(timestamps):
        raise ValidationError("frame_paths and timestamps must have the same length")
    if not frame_paths:
        raise ValidationError("contact sheet needs at least one frame")

    images = _load_images(frame_paths)
    tile_width = max(image.width for image in images)
    tile_height = max(image.height for image in images)
    columns = min(4, len(images))
    rows = math.ceil(len(images) / columns)
    padding = 16
    gap = 12
    border = 6
    cell_width = tile_width + border * 2
    cell_height = tile_height + border * 2
    width = padding * 2 + columns * cell_width + (columns - 1) * gap
    height = padding * 2 + rows * cell_height + (rows - 1) * gap

    sheet = Image.new("RGBA", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(sheet, "RGBA")
    font = bundled_font(_timestamp_font_size(tile_width, tile_height), bold=True)

    for index, (image, timestamp) in enumerate(zip(images, timestamps, strict=True)):
        row, column = divmod(index, columns)
        x = padding + column * (cell_width + gap)
        y = padding + row * (cell_height + gap)
        image_x = x + border
        image_y = y + border
        active_redactions = redactions_at_timestamp(timestamp, redactions)
        redacted = bool(active_redactions)
        border_color = REDACTION_BORDER if redacted else NORMAL_BORDER
        border_width = border if redacted else 2
        display_image = image
        if draw_redactions:
            display_image = _blur_redaction_regions(
                image,
                active_redactions,
                video_size=video_size,
            )

        if overlays:
            display_image = composite_overlays(display_image, timestamp, overlays)

        draw.rectangle(
            [x, y, x + tile_width + border * 2 - 1, y + tile_height + border * 2 - 1],
            outline=border_color,
            width=border_width,
        )
        sheet.alpha_composite(display_image.convert("RGBA"), (image_x, image_y))
        if draw_redactions:
            _draw_redaction_rectangles(
                sheet,
                active_redactions,
                video_size=video_size,
                image_origin=(image_x, image_y),
                image_size=display_image.size,
            )
        _draw_timestamp_chip(
            sheet,
            image_origin=(image_x, image_y),
            image_size=image.size,
            label=_format_seconds(timestamp),
            font=font,
        )

    image_format = IMAGE_FORMATS[output.suffix.lower()]
    if image_format == "JPEG":
        sheet.convert("RGB").save(output, format=image_format, quality=92)
    else:
        sheet.save(output, format=image_format)
    return output


def redactions_at_timestamp(
    timestamp: float, redactions: list[ResolvedRedaction]
) -> list[ResolvedRedaction]:
    return [redaction for redaction in redactions if redaction.start <= timestamp < redaction.end]


def _draw_redaction_rectangles(
    sheet: Image.Image,
    redactions: list[ResolvedRedaction],
    *,
    video_size: tuple[int, int] | None,
    image_origin: tuple[int, int],
    image_size: tuple[int, int],
) -> None:
    if not redactions or video_size is None:
        return
    video_width, video_height = video_size
    if video_width <= 0 or video_height <= 0:
        return

    outline_width = max(2, round(min(image_size) * 0.015))
    boxes: list[tuple[int, int, int, int]] = []
    for redaction in redactions:
        box = _scaled_redaction_box(
            redaction,
            video_size=video_size,
            image_origin=image_origin,
            image_size=image_size,
        )
        if box is None:
            continue
        boxes.append(box)

    if not boxes:
        return

    overlay = Image.new("RGBA", sheet.size, (0, 0, 0, 0))
    overlay_draw = ImageDraw.Draw(overlay, "RGBA")
    for box in boxes:
        overlay_draw.rectangle(box, fill=REDACTION_FILL)
    sheet.alpha_composite(overlay)

    outline_draw = ImageDraw.Draw(sheet)
    for box in boxes:
        outline_draw.rectangle(box, outline=REDACTION_BORDER, width=outline_width)


def _blur_redaction_regions(
    image: Image.Image,
    redactions: list[ResolvedRedaction],
    *,
    video_size: tuple[int, int] | None,
) -> Image.Image:
    if not redactions or video_size is None:
        return image

    blurred_image = image.copy()
    radius = max(2, round(min(image.size) * 0.035))
    for redaction in redactions:
        box = _scaled_redaction_box(
            redaction,
            video_size=video_size,
            image_origin=(0, 0),
            image_size=image.size,
        )
        if box is None:
            continue
        crop = blurred_image.crop(_inclusive_box_to_crop_box(box))
        blurred_image.paste(crop.filter(ImageFilter.GaussianBlur(radius=radius)), box[:2])
    return blurred_image


def _scaled_redaction_box(
    redaction: ResolvedRedaction,
    *,
    video_size: tuple[int, int],
    image_origin: tuple[int, int],
    image_size: tuple[int, int],
) -> tuple[int, int, int, int] | None:
    video_width, video_height = video_size
    image_x, image_y = image_origin
    image_width, image_height = image_size
    sx = image_width / video_width
    sy = image_height / video_height
    x0 = image_x + round(redaction.rect.x * sx)
    y0 = image_y + round(redaction.rect.y * sy)
    x1 = image_x + round((redaction.rect.x + redaction.rect.w) * sx)
    y1 = image_y + round((redaction.rect.y + redaction.rect.h) * sy)
    x0 = _clamp(x0, image_x, image_x + image_width - 1)
    y0 = _clamp(y0, image_y, image_y + image_height - 1)
    x1 = _clamp(x1, image_x, image_x + image_width - 1)
    y1 = _clamp(y1, image_y, image_y + image_height - 1)
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def _inclusive_box_to_crop_box(box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    return x0, y0, x1 + 1, y1 + 1


def _clamp(value: int, lower: int, upper: int) -> int:
    return max(lower, min(upper, value))


def _load_images(paths: list[Path]) -> list[Image.Image]:
    images: list[Image.Image] = []
    for path in paths:
        with Image.open(path) as image:
            images.append(image.convert("RGB"))
    return images


def _timestamp_font_size(tile_width: int, tile_height: int) -> int:
    short_edge = max(1, min(tile_width, tile_height))
    return max(12, min(34, round(short_edge * 0.052)))


def _draw_timestamp_chip(
    sheet: Image.Image,
    *,
    image_origin: tuple[int, int],
    image_size: tuple[int, int],
    label: str,
    font: ImageFont.FreeTypeFont,
) -> None:
    chip = render_text_badge(label, font, style=DARK_BADGE_STYLE)
    inset = max(8, round(min(image_size) * 0.025))
    chip_x = image_origin[0] + inset
    chip_y = image_origin[1] + image_size[1] - chip.height - inset
    sheet.alpha_composite(chip, (chip_x, chip_y))


def _format_seconds(seconds: float) -> str:
    seconds = max(0.0, seconds)
    whole = int(seconds)
    tenths = round((seconds - whole) * 10)
    if tenths == 10:
        whole += 1
        tenths = 0
    minutes, second = divmod(whole, 60)
    hours, minute = divmod(minutes, 60)
    if hours:
        return f"{hours:d}:{minute:02d}:{second:02d}.{tenths:d}"
    return f"{minute:02d}:{second:02d}.{tenths:d}"
