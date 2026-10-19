from __future__ import annotations

import json
import math
import subprocess
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from urllib.request import urlopen

import pytest
from PIL import Image

from helpers import write_basic_project
from vided import contact_sheet, frames, trimmer
from vided.errors import ValidationError
from vided.frames import (
    FrameExtractionOptions,
    resolve_frame_extraction_options,
)
from vided.project import project_paths, read_json
from vided.trim_timeline import TrimSegment, TrimTimeline
from vided.ui_server import ensure_ui_frames


def write_frame_coded_video(video: Path) -> None:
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


@pytest.mark.e2e
@pytest.mark.parametrize("interval", [1.0, 0.35, 0.37, 0.03])
def test_thumbnail_labels_match_pixels_and_contact_sheet(tmp_path, interval) -> None:
    project = write_basic_project(tmp_path / "project")
    write_frame_coded_video(project / "work" / "trimmed.mp4")
    metadata = read_json(
        frames.generate_frames(project, interval_seconds=interval, thumbnail_width=32)
    )
    contact_sheet.render_contact_sheet(project)
    assert [frame["time"] for frame in metadata["frames"]] == [
        round(index * interval, 6) for index in range(math.floor(2.9 / interval) + 1)
    ]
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


@pytest.mark.e2e
def test_retrim_ui_and_contact_sheet_pixels_agree_around_cut(tmp_path, served_ui) -> None:
    project = write_basic_project(tmp_path / "project")
    original = project / "input" / "original.mp4"
    original.unlink()
    write_frame_coded_video(original)
    plan = trimmer.plan_trim(project, options=trimmer.TrimOptions(mode="keep"))
    trimmer.run_trim_plan(plan)
    frames.generate_frames(project, interval_seconds=0.35, thumbnail_width=64)

    def ui_pixels():
        # Read the actual images served for annotation, not just cached metadata.
        with served_ui(project) as url:
            with urlopen(f"{url}/api/project") as response:
                metadata = json.load(response)["frames"]
            pixels = {}
            for frame in metadata["frames"]:
                with urlopen(f"{url}/{frame['image']}") as response:
                    with Image.open(BytesIO(response.read())) as image:
                        assert image.size == (64, 64)
                        pixels[frame["time"]] = image.convert("RGB").getpixel((32, 32))
            return pixels

    before = ui_pixels()
    # Remove source [0.7, 1.7): output 0.7 now shows source frame 17,
    # rather than 7. Probe both sides and the exact cut boundary.
    plan = trimmer.plan_trim(project, options=trimmer.TrimOptions(mode="keep"))
    plan = replace(plan, timeline=TrimTimeline((TrimSegment(0, 0.7), TrimSegment(1.7, 3))))
    trimmer.run_trim_plan(plan, overwrite=True)
    assert ensure_ui_frames(project) is not None
    after = ui_pixels()
    assert after[0.7] != before[0.7]
    contact_sheet.render_contact_sheet(project)
    metadata = read_json(project_paths(project).frames_json)
    for frame in metadata["frames"]:
        time = frame["time"]
        source_index = math.ceil(time * 10 - 1e-6) + (10 if time >= 0.7 else 0)
        assert after[time][0] == pytest.approx(20 + source_index * 7, abs=3)
        tile = project / "work" / "contact-sheet-preview" / Path(frame["image"]).name
        with Image.open(tile) as image:
            assert image.convert("RGB").getpixel((32, 32)) == after[time]
