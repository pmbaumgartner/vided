from __future__ import annotations

from copy import deepcopy
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from helpers import (
    BasicProject,
    video_info,
    GenerateFramesCall,
    stub_generate_frames,
    write_existing_frame_state,
)
from vided import ui_server
from vided.project import default_redactions, read_json, write_json


def test_redaction_api_returns_resolved_view_without_changing_editable_data(
    basic_project: BasicProject, served_ui
) -> None:
    path = basic_project.paths.redactions_json
    document = default_redactions(video_info(path), trimmed_path=path)
    document["defaults"]["buffer_pre_seconds"] = 0.5
    document["defaults"]["buffer_post_seconds"] = 0.5
    document["redactions"] = [
        {
            "id": "face",
            "selected_start_seconds": 2,
            "selected_end_seconds": 3,
            "rect": {"x": 0, "y": 0, "w": 100, "h": 80},
        }
    ]
    write_json(path, document)
    with served_ui(basic_project.root) as url:
        with urlopen(f"{url}/api/project") as response:
            payload = json.load(response)
        assert payload["redactions"] == document
        assert payload["resolved_redactions"] == [
            {"effective_start_seconds": 1.5, "effective_end_seconds": 3.5}
        ]
        document["redactions"][0]["effective_start_seconds"] = 1
        document["redactions"][0]["effective_end_seconds"] = 4
        request = Request(f"{url}/api/redactions", json.dumps(document).encode(), method="PUT")
        with urlopen(request) as response:
            payload = json.load(response)
        assert payload["redactions"] == document
        assert payload["resolved_redactions"] == [
            {"effective_start_seconds": 1, "effective_end_seconds": 4}
        ]
        assert read_json(path) == document
        with urlopen(f"{url}/api/redactions") as response:
            assert json.load(response) == payload


@pytest.mark.parametrize("style", ["blur", {"luma_radius": "18"}, {"type": "unknown"}])
def test_redaction_api_rejects_invalid_style_before_replacing_document(
    basic_project: BasicProject, served_ui, style
) -> None:
    path = basic_project.paths.redactions_json
    write_json(path, default_redactions(video_info(path), trimmed_path=path))
    saved = path.read_bytes()
    document = deepcopy(read_json(path))
    document["redactions"] = [
        {"id": "face", "start": 0, "end": 1, "rect": {"w": 10, "h": 10}, "style": style}
    ]
    with served_ui(basic_project.root) as url:
        request = Request(f"{url}/api/redactions", json.dumps(document).encode(), method="PUT")
        with pytest.raises(HTTPError) as exc:
            urlopen(request)
        assert exc.value.code == 400
        error = json.load(exc.value)["error"]
        assert "face" in error and "style" in error
    assert path.read_bytes() == saved


def test_ensure_ui_frames_generates_missing_frames(
    basic_project: BasicProject, monkeypatch
) -> None:
    project = basic_project.root
    calls = stub_generate_frames(monkeypatch, ui_server, basic_project.paths.frames_json)

    assert ui_server.ensure_ui_frames(project) == basic_project.paths.frames_json
    assert calls == [
        GenerateFramesCall(
            project,
            {"interval_seconds": None, "thumbnail_width": None, "overwrite": False},
        )
    ]


def test_ensure_ui_frames_regenerates_when_metadata_is_missing(
    basic_project: BasicProject, monkeypatch
) -> None:
    project = basic_project.root
    write_existing_frame_state(project, with_metadata=False)
    calls = stub_generate_frames(monkeypatch, ui_server, basic_project.paths.frames_json)

    assert ui_server.ensure_ui_frames(project) == basic_project.paths.frames_json
    assert calls == [
        GenerateFramesCall(
            project,
            {"interval_seconds": None, "thumbnail_width": None, "overwrite": True},
        )
    ]


def test_ensure_ui_frames_skips_existing_frames(basic_project: BasicProject, monkeypatch) -> None:
    project = basic_project.root
    write_existing_frame_state(project)
    calls = stub_generate_frames(monkeypatch, ui_server, basic_project.paths.frames_json)

    assert ui_server.ensure_ui_frames(project) is None
    assert calls == []


def test_ensure_ui_frames_regenerates_when_requested(
    basic_project: BasicProject, monkeypatch
) -> None:
    project = basic_project.root
    write_existing_frame_state(project)
    calls = stub_generate_frames(monkeypatch, ui_server, basic_project.paths.frames_json)

    assert ui_server.ensure_ui_frames(project, regenerate=True) == basic_project.paths.frames_json
    assert calls == [
        GenerateFramesCall(
            project,
            {"interval_seconds": None, "thumbnail_width": None, "overwrite": True},
        )
    ]


def test_ensure_ui_frames_regenerates_when_frame_options_change(
    basic_project: BasicProject, monkeypatch
) -> None:
    project = basic_project.root
    write_existing_frame_state(project)
    calls = stub_generate_frames(monkeypatch, ui_server, basic_project.paths.frames_json)

    assert (
        ui_server.ensure_ui_frames(project, interval_seconds=0.5, thumbnail_width=960)
        == basic_project.paths.frames_json
    )
    assert calls == [
        GenerateFramesCall(
            project,
            {"interval_seconds": 0.5, "thumbnail_width": 960, "overwrite": True},
        )
    ]
