from __future__ import annotations

from pathlib import Path
import math
import subprocess

from PIL import Image

from helpers import write_basic_project
from vided import contact_sheet, frames
from vided.project import read_json

import pytest

from vided.errors import ValidationError
from vided.frames import (
    FrameExtractionOptions,
    build_frame_extraction_command,
    resolve_frame_extraction_options,
)


@pytest.mark.e2e
@pytest.mark.parametrize("interval", [1.0, 0.35, 0.37])
def test_thumbnail_labels_match_pixels_and_contact_sheet(tmp_path, interval) -> None:
    project = write_basic_project(tmp_path / "project")
    video = project / "work" / "trimmed.mp4"
    # Uniform frame luminance encodes its 10-fps frame index.
    raw = b"".join(bytes([20 + index * 7]) * (32 * 32 * 3) for index in range(30))
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            "32x32",
            "-r",
            "10",
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "libx264rgb",
            "-crf",
            "0",
            str(video),
        ],
        input=raw,
        check=True,
        capture_output=True,
    )
    metadata = read_json(
        frames.generate_frames(project, interval_seconds=interval, thumbnail_width=32)
    )
    contact_sheet.render_contact_sheet(project)
    assert len(metadata["frames"]) >= math.floor(2.9 / interval)
    for frame in metadata["frames"]:
        expected_index = math.ceil(frame["time"] * 10 - 1e-6)
        with Image.open(project / "work" / frame["image"]) as image:
            pixel = image.convert("RGB").getpixel((16, 16))
        assert isinstance(pixel, tuple)
        assert pixel[0] == pytest.approx(20 + expected_index * 7, abs=2)
        tile = project / "work" / "contact-sheet-preview" / Path(frame["image"]).name
        with Image.open(tile) as image:
            assert image.convert("RGB").getpixel((16, 16)) == pixel


def test_resolve_frame_extraction_options_uses_defaults_and_overrides() -> None:
    assert resolve_frame_extraction_options({}) == FrameExtractionOptions(
        interval_seconds=1.0,
        thumbnail_width=640,
    )
    assert resolve_frame_extraction_options(
        {"frames": {"interval_seconds": 2.0, "thumbnail_width": 320}},
        interval_seconds=0.5,
        thumbnail_width=960,
    ) == FrameExtractionOptions(interval_seconds=0.5, thumbnail_width=960)


def test_resolve_frame_extraction_options_validates_explicit_zeroes() -> None:
    with pytest.raises(ValidationError, match="interval_seconds must be greater than 0"):
        resolve_frame_extraction_options(
            {"frames": {"interval_seconds": 2.0}},
            interval_seconds=0,
        )
    with pytest.raises(ValidationError, match="thumbnail_width must be greater than 0"):
        resolve_frame_extraction_options(
            {"frames": {"thumbnail_width": 320}},
            thumbnail_width=0,
        )


def test_build_frame_extraction_command_uses_timestamp_seek() -> None:
    cmd = build_frame_extraction_command(
        Path("input.mp4"),
        Path("frames/frame_000001.jpg"),
        timestamp=0.5,
        options=FrameExtractionOptions(interval_seconds=0.5, thumbnail_width=960),
        overwrite=False,
    )

    assert cmd == [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-nostats",
        "-n",
        "-ss",
        "0.500000",
        "-i",
        "input.mp4",
        "-frames:v",
        "1",
        "-vf",
        "scale=960:-2",
        "-pix_fmt",
        "yuvj420p",
        "-q:v",
        "2",
        "-update",
        "1",
        "frames/frame_000001.jpg",
    ]
    assert (
        build_frame_extraction_command(
            Path("input.mp4"),
            Path("frames/frame_000001.jpg"),
            timestamp=0,
            options=FrameExtractionOptions(interval_seconds=1.0, thumbnail_width=640),
            overwrite=True,
        )[5]
        == "-y"
    )
