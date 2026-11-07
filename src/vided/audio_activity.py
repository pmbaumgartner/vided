"""The audio-level detector: per-frame PCM peaks, margins, and smoothing."""

from __future__ import annotations

import array
import math
import sys
from pathlib import Path

from .config import TrimSettings
from .errors import ValidationError
from .ffmpeg import MediaInfo, run_command
from .time_ranges import TimeRange


def audio_activity_ranges(
    source: Path, media_info: MediaInfo, settings: TrimSettings
) -> list[TimeRange]:
    """Ranges loud enough to keep; a source without audio is active throughout."""
    duration = media_info.duration
    timebase = _trim_timebase(media_info)
    levels = _read_audio_levels(source, media_info=media_info, timebase_fps=timebase)
    if not levels:
        return [TimeRange(0.0, duration)]

    def ticks(seconds: float) -> int:
        return int(seconds * timebase)

    active = [level >= settings.audio_threshold_level for level in levels]
    margin_start, margin_end = settings.margin_seconds
    active = _apply_margin(active, ticks(margin_start), ticks(margin_end))
    mincut, minclip = settings.smooth_seconds
    active = smooth_activity(active, ticks(mincut), ticks(minclip))

    ranges: list[TimeRange] = []
    run_start: int | None = None
    for index, is_active in enumerate([*active, False]):
        if is_active and run_start is None:
            run_start = index
        elif not is_active and run_start is not None:
            start = min(run_start / timebase, duration)
            end = duration if index == len(active) else min(index / timebase, duration)
            if end > start:
                ranges.append(TimeRange(start, end))
            run_start = None
    return ranges


def smooth_activity(active: list[bool], mincut: int, minclip: int) -> list[bool]:
    """Remove short speech runs, then fill short silence runs in the result.

    Runs at either boundary follow the same strict length thresholds as interior
    runs. Removing speech first lets neighboring silence merge before gap filling.
    Gap filling has the final say, even if it produces speech shorter than minclip.
    Exactly two linear passes guarantee termination; no fixed point is required.
    """
    output = active.copy()
    for target, minimum in ((True, minclip), (False, mincut)):
        previous = output.copy()
        start_idx = 0
        for end_idx in range(1, len(previous) + 1):
            if end_idx < len(previous) and previous[end_idx] == previous[start_idx]:
                continue
            if previous[start_idx] == target and end_idx - start_idx < minimum:
                output[start_idx:end_idx] = [not target] * (end_idx - start_idx)
            start_idx = end_idx
    return output


def pcm_audio_levels(
    pcm: bytes,
    *,
    sample_rate: int,
    channels: int,
    timebase_fps: float,
) -> list[float]:
    """Peak absolute level of interleaved s16le samples per timebase frame, from 0 to 1."""
    if sample_rate <= 0 or channels <= 0 or timebase_fps <= 0:
        return []

    sample_data = array.array("h")
    sample_data.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if sys.byteorder != "little":
        sample_data.byteswap()

    total_frames = len(sample_data) // channels
    if total_frames <= 0:
        return []

    exact_size = sample_rate / timebase_fps
    needed_frames = max(1, math.ceil(exact_size))
    accumulated_error = 0.0
    frame_start = 0
    levels: list[float] = []

    while total_frames - frame_start >= needed_frames:
        size_with_error = exact_size + accumulated_error
        current_size = max(1, int(math.floor(size_with_error + 0.5)))
        accumulated_error = size_with_error - current_size

        frame_end = min(total_frames, frame_start + current_size)
        sample_start = frame_start * channels
        sample_end = frame_end * channels
        max_abs = 0
        for sample_idx in range(sample_start, sample_end):
            sample = sample_data[sample_idx]
            max_abs = max(max_abs, min(abs(sample), 32767))
        levels.append(max_abs / 32767.0)
        frame_start = frame_end

    return levels


def _trim_timebase(media_info: MediaInfo) -> float:
    fps = media_info.fps
    if fps is None or fps <= 0:
        return 30.0

    rounded = round(float(fps), 2)
    for rate in [60000 / 1001, 30000 / 1001, 24000 / 1001]:
        if rounded == round(rate, 2):
            return rate
    return rounded


def _read_audio_levels(source: Path, *, media_info: MediaInfo, timebase_fps: float) -> list[float]:
    if not media_info.has_audio:
        return []
    if not media_info.audio_sample_rate or not media_info.audio_channels:
        raise ValidationError(f"Audio stream metadata is incomplete for {source}")

    result = run_command(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-vn",
            "-sn",
            "-dn",
            "-f",
            "s16le",
            "-c:a",
            "pcm_s16le",
            "-",
        ],
        output="bytes",
    )
    return pcm_audio_levels(
        result.stdout,
        sample_rate=media_info.audio_sample_rate,
        channels=media_info.audio_channels,
        timebase_fps=timebase_fps,
    )


def _apply_margin(active: list[bool], start_margin: int, end_margin: int) -> list[bool]:
    output = active.copy()
    starts: list[int] = []
    ends: list[int] = []

    for idx in range(1, len(active)):
        if active[idx] == active[idx - 1]:
            continue
        if active[idx]:
            starts.append(idx)
        else:
            ends.append(idx)

    if start_margin > 0:
        for idx in starts:
            for margin_idx in range(max(idx - start_margin, 0), idx):
                output[margin_idx] = True
    elif start_margin < 0:
        for idx in starts:
            for margin_idx in range(idx, min(idx - start_margin, len(output))):
                output[margin_idx] = False

    if end_margin > 0:
        for idx in ends:
            for margin_idx in range(idx, min(idx + end_margin, len(output))):
                output[margin_idx] = True
    elif end_margin < 0:
        for idx in ends:
            for margin_idx in range(max(idx + end_margin, 0), idx):
                output[margin_idx] = False

    return output
