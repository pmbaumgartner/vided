"""The accepted-artifact journey across a real VAD retrim."""

from __future__ import annotations

import json
from urllib.request import Request, urlopen

import pytest

from vided import trimmer
from vided.ffmpeg import probe_media
from vided.frames import generate_frames
from vided.project import create_project, project_paths, read_json, write_json
from vided.redactions import resolve_redactions
from vided.render import render_project
from vided.trim_timeline import project_timeline, timeline_fingerprint
from vided.ui_server import ensure_ui_frames


def request_json(url, payload=None):
    request = Request(
        url,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"},
        method="PUT" if payload is not None else "GET",
    )
    with urlopen(request, timeout=10) as response:
        return json.load(response)


@pytest.mark.e2e
def test_trim_annotate_render_retrim_preserves_source_coverage(
    tmp_path, realistic_short_fixture, require_tools, served_ui, monkeypatch, capsys
):
    require_tools("ffmpeg", "ffprobe")
    project = tmp_path / "demo"
    create_project(realistic_short_fixture, project, copy_input=False)
    initial = trimmer.plan_trim(
        project,
        options=trimmer.TrimOptions(detector="vad", mode="cut"),
        allow_vad_detection=True,
    )
    trimmer.run_trim_plan(initial)
    generate_frames(project, interval_seconds=2, thumbnail_width=160)
    with served_ui(project) as url:
        view = request_json(f"{url}/api/redactions")["redactions"]
        view["redactions"] = [
            {
                "id": "private",
                "selected_start_seconds": 0.5,
                "selected_end_seconds": 2.0,
                "buffer_pre_seconds": 0,
                "buffer_post_seconds": 0,
                "rect": {"x": 20, "y": 20, "w": 60, "h": 60},
                "style": {"type": "solid", "color": "black"},
            }
        ]
        request_json(f"{url}/api/redactions", view)
    redactions = read_json(project / "redactions.json")
    item = redactions["redactions"][0]
    assert item["source_start"] == initial.timeline.inverse_point(0.5)
    assert item["source_end"] == initial.timeline.inverse_point(2, boundary="end")
    final = render_project(project).path
    assert probe_media(final).duration > 0

    # Saved source words refresh without invoking a recognizer.
    word_time = item["source_start"]
    write_json(
        project / "work/transcript.json",
        {
            "source_duration": initial.media_info.duration,
            "segments": [
                {
                    "id": "s1",
                    "chunk": "c1",
                    "source_start": word_time,
                    "text": "Private",
                    "words": [{"text": "Private", "start": word_time}],
                }
            ],
        },
    )
    from vided import transcribe

    transcribe.refresh_transcript_markdown(project)
    monkeypatch.setattr(transcribe, "recognize_chunks", lambda *a, **k: pytest.fail("ASR rerun"))
    tracked = [
        project / name
        for name in (
            "project.json",
            "redactions.json",
            "work/transcript.md",
            "work/trimmed.mp4",
            "output/final.mp4",
        )
    ]
    tracked.append(project_paths(project).frames_json)
    before = {path: path.read_bytes() for path in tracked}
    retrim = trimmer.plan_trim(
        project,
        options=trimmer.TrimOptions(detector="vad", mode="speed", silent_speed=4),
        allow_vad_detection=True,
    )
    trimmer.run_trim_plan(retrim, dry_run=True, overwrite=True)
    trimmer.run_trim_plan(retrim, sample_duration=1)
    assert {path: path.read_bytes() for path in tracked} == before
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise RuntimeError("encoder failed")

        patch.setattr(trimmer, "run_command", fail)
        with pytest.raises(RuntimeError, match="encoder failed"):
            trimmer.run_trim_plan(retrim, overwrite=True)
    assert {path: path.read_bytes() for path in tracked} == before

    capsys.readouterr()
    trimmer.run_trim_plan(retrim, overwrite=True)
    assert "Restored" in capsys.readouterr().out
    assert (project / "redactions.json").read_bytes() == before[project / "redactions.json"]
    cfg = read_json(project / "project.json")
    timeline = project_timeline(cfg)
    assert timeline is not None
    expected = timeline.project_interval(item["source_start"], item["source_end"])
    assert expected is not None
    effective = resolve_redactions(redactions, timeline)[0]
    assert (effective.start, effective.end) == expected
    assert (
        f"Trim timeline: {timeline_fingerprint(cfg['trim_timeline'])}"
        in (project / "work/transcript.md").read_text()
    )
    assert ensure_ui_frames(project) is not None
    assert ensure_ui_frames(project) is None
    with served_ui(project) as url:
        payload = request_json(f"{url}/api/project")
        assert payload["frames"]["trim_timeline"] == timeline_fingerprint(cfg["trim_timeline"])
        displayed = payload["redactions"]["redactions"][0]
        assert (displayed["selected_start_seconds"], displayed["selected_end_seconds"]) == expected
    assert probe_media(render_project(project, overwrite=True).path).duration > 0
    graph = (project / "work/filtergraph.txt").read_text()
    assert f"between(t\\,{expected[0]:.6f}\\,{expected[1]:.6f})" in graph
