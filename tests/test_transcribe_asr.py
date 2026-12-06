"""Opt in with uv run --extra transcribe pytest --run-asr tests/test_transcribe_asr.py."""

from __future__ import annotations

import json
import re

import pytest

from vided.project import Project
from vided.transcribe import transcribe_project
from vided.trimmer import plan_trim, run_trim_plan


@pytest.mark.asr
def test_real_fixture_transcript(tmp_path, realistic_short_fixture, require_tools) -> None:
    require_tools("ffmpeg", "ffprobe")
    project = tmp_path / "project"
    run_trim_plan(
        plan_trim(Project.create(realistic_short_fixture, project, copy_input=False)),
        overwrite=True,
    )
    result = transcribe_project(Project.load(project))
    document = json.loads(result.json_path.read_text())
    lines = document["lines"]
    assert lines
    starts = [w["start"] for line in lines for w in line["words"]]
    assert starts == sorted(starts)
    assert all(0 <= start < result.audio_duration for start in starts)
    # NASA narration describes instruments lifted above the atmosphere.
    text = " ".join(line["text"] for line in lines).lower()
    assert {"electronic", "instruments", "rockets"} <= set(re.findall(r"\w+", text))
    markdown = result.markdown_path.read_text()
    output_duration = Project.load(project).require_timeline().output_duration
    times = []
    for hours, minutes, seconds in re.findall(
        r"^\[(\d+):(\d+):(\d+\.\d)\]", markdown, re.MULTILINE
    ):
        times.append(int(hours) * 3600 + int(minutes) * 60 + float(seconds))
    assert times and times == sorted(times)
    assert all(0 <= timestamp <= output_duration + 0.05 for timestamp in times)
