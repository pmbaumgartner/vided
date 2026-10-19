"""Opt in with uv run --extra transcribe pytest --run-asr tests/test_transcribe_asr.py."""

from __future__ import annotations

import json
import re

import pytest

from vided.project import create_project, load_project
from vided.transcribe import transcribe_project
from vided.trimmer import plan_trim, run_trim_plan
from vided.trim_timeline import parse_trim_timeline


@pytest.mark.asr
def test_real_fixture_transcript(tmp_path, realistic_short_fixture, require_tools) -> None:
    require_tools("ffmpeg", "ffprobe")
    project = tmp_path / "project"
    create_project(realistic_short_fixture, project, copy_input=False)
    run_trim_plan(plan_trim(project), overwrite=True)
    json_path, md_path, duration, _ = transcribe_project(project)
    document = json.loads(json_path.read_text())
    segments = document["segments"]
    assert segments
    starts = [w["start"] for s in segments for w in s["words"]]
    assert starts == sorted(starts)
    assert all(0 <= start < duration for start in starts)
    # NASA narration describes instruments lifted above the atmosphere.
    text = " ".join(s["text"] for s in segments).lower()
    assert {"electronic", "instruments", "rockets"} <= set(re.findall(r"\w+", text))
    markdown = md_path.read_text()
    output_duration = parse_trim_timeline(
        load_project(project)["trim_timeline"]["segments"]
    ).output_duration
    times = []
    for hours, minutes, seconds in re.findall(r"^\[(\d+):(\d+):(\d+\.\d)\]", markdown, re.M):
        times.append(int(hours) * 3600 + int(minutes) * 60 + float(seconds))
    assert times and times == sorted(times)
    assert all(0 <= timestamp <= output_duration + 0.05 for timestamp in times)
