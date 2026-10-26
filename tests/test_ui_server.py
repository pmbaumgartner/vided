from __future__ import annotations

from copy import deepcopy
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from PIL import Image

from vided.frames import generate_frames

from helpers import (
    BasicProject,
    video_info,
    write_existing_frame_state,
)
from vided import ui_server
from vided.project import default_redactions, read_json, write_json


def test_redaction_api_returns_resolved_view_without_changing_editable_data(
    basic_project: BasicProject, served_ui
) -> None:
    path = basic_project.paths.redactions_json
    document = default_redactions(video_info(path), source_path=path)
    document["defaults"]["buffer_pre_seconds"] = 0.5
    document["defaults"]["buffer_post_seconds"] = 0.5
    document["redactions"] = [
        {
            "id": "face",
            "source_start": 2,
            "source_end": 3,
            "rect": {"x": 0, "y": 0, "w": 100, "h": 80},
        }
    ]
    write_json(path, document)
    with served_ui(basic_project.root) as url:
        with urlopen(f"{url}/api/project") as response:
            payload = json.load(response)
        assert payload["redactions"]["timeline"] == "output"
        assert payload["resolved_redactions"] == [
            {"effective_start_seconds": 1.5, "effective_end_seconds": 3.5}
        ]
        editable = payload["redactions"]
        editable["redactions"][0]["rect"]["x"] = 1
        document["redactions"][0]["rect"]["x"] = 1
        request = Request(
            f"{url}/api/redactions",
            json.dumps(editable).encode(),
            headers={"Content-Type": "application/json", "Origin": url},
            method="PUT",
        )
        with urlopen(request) as response:
            payload = json.load(response)
        assert payload["redactions"]["timeline"] == "output"
        assert payload["resolved_redactions"] == [
            {"effective_start_seconds": 1.5, "effective_end_seconds": 3.5}
        ]
        assert read_json(path) == document
        with urlopen(f"{url}/api/redactions") as response:
            assert json.load(response) == payload


@pytest.mark.parametrize("style", ["blur", {"luma_radius": "18"}, {"type": "unknown"}])
def test_redaction_api_rejects_invalid_style_before_replacing_document(
    basic_project: BasicProject, served_ui, style
) -> None:
    path = basic_project.paths.redactions_json
    write_json(path, default_redactions(video_info(path), source_path=path))
    saved = path.read_bytes()
    document = deepcopy(read_json(path))
    document["timeline"] = "output"
    document["redactions"] = [
        {
            "id": "face",
            "selected_start_seconds": 0,
            "selected_end_seconds": 1,
            "rect": {"w": 10, "h": 10},
            "style": style,
        }
    ]
    with served_ui(basic_project.root) as url:
        request = Request(
            f"{url}/api/redactions",
            json.dumps(document).encode(),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with pytest.raises(HTTPError) as exc:
            urlopen(request)
        assert exc.value.code == 400
        error = json.load(exc.value)["error"]
        assert "face" in error and "style" in error
    assert path.read_bytes() == saved


def test_ensure_ui_frames_generates_missing_frames(media_project) -> None:
    assert ui_server.ensure_ui_frames(media_project.root) == media_project.paths.frames_json
    _assert_frames(media_project, interval=1, width=640)


def test_ensure_ui_frames_regenerates_when_metadata_is_missing(media_project) -> None:
    write_existing_frame_state(media_project.root, with_metadata=False)
    assert ui_server.ensure_ui_frames(media_project.root) == media_project.paths.frames_json
    _assert_frames(media_project, interval=1, width=640)


def test_ensure_ui_frames_skips_existing_frames(media_project) -> None:
    generate_frames(media_project.root)
    image = media_project.paths.frames_dir / "frame_000001.jpg"
    Image.new("RGB", (640, 360), "red").save(image)
    before = {p: p.read_bytes() for p in media_project.paths.frames_dir.iterdir()}
    assert ui_server.ensure_ui_frames(media_project.root) is None
    assert {p: p.read_bytes() for p in before} == before


def test_ensure_ui_frames_regenerates_when_requested(media_project) -> None:
    generate_frames(media_project.root)
    image = media_project.paths.frames_dir / "frame_000001.jpg"
    Image.new("RGB", (640, 360), "red").save(image)
    cached = image.read_bytes()
    assert (
        ui_server.ensure_ui_frames(media_project.root, regenerate=True)
        == media_project.paths.frames_json
    )
    _assert_frames(media_project, interval=1, width=640)
    assert image.read_bytes() != cached


def test_ensure_ui_frames_regenerates_when_frame_options_change(media_project) -> None:
    generate_frames(media_project.root)
    assert (
        ui_server.ensure_ui_frames(media_project.root, interval_seconds=0.5, thumbnail_width=960)
        == media_project.paths.frames_json
    )
    _assert_frames(media_project, interval=0.5, width=960)


def _assert_frames(project: BasicProject, *, interval: float, width: int) -> None:
    document = read_json(project.paths.frames_json)
    assert document["interval_seconds"] == interval
    assert document["thumbnail_width"] == width
    assert [f["time"] for f in document["frames"]] == [
        index * interval for index in range(int(20 / interval))
    ]
    for frame in document["frames"]:
        with Image.open(project.paths.work_dir / frame["image"]) as image:
            assert image.size == (width, width * 9 // 16)


def test_output_inverse_boundaries_and_geometry_roundtrip() -> None:
    from vided.ui_server import _redaction_payload, _source_document

    project = {
        "trim_timeline": {
            "segments": [
                {"source_start": 2, "source_end": 4},
                {"source_start": 8, "source_end": 12, "speed": 2, "mute_audio": True},
            ]
        }
    }
    source = {
        "timeline": "source",
        "redactions": [{"id": "r", "source_start": 1, "source_end": 10, "rect": {"w": 2, "h": 2}}],
    }
    view = _redaction_payload(source, project)["redactions"]
    assert (
        view["redactions"][0]["selected_start_seconds"],
        view["redactions"][0]["selected_end_seconds"],
    ) == (0, 3)
    view["redactions"][0]["rect"] = {"w": 3, "h": 3}
    saved = _source_document(view, source, project)
    assert saved["redactions"][0]["source_start"] == 1
    assert saved["redactions"][0]["source_end"] == 10
    view["redactions"][0]["selected_start_seconds"] = 2
    saved = _source_document(view, source, project)
    assert saved["redactions"][0]["source_start"] == 8
    view["redactions"][0]["selected_start_seconds"] = 0
    view["redactions"][0]["selected_end_seconds"] = 2
    saved = _source_document(view, source, project)
    assert saved["redactions"][0]["source_end"] == 4

    # A newly drawn selection uses the later side of the cut and traverses
    # the sped-up segment. Reloading must show the exact authored interval.
    view["redactions"] = [
        {
            "id": "new",
            "selected_start_seconds": 2,
            "selected_end_seconds": 4,
            "rect": {"w": 3, "h": 3},
        }
    ]
    saved = _source_document(view, source, project)
    assert (saved["redactions"][0]["source_start"], saved["redactions"][0]["source_end"]) == (
        8,
        12,
    )
    reloaded = _redaction_payload(saved, project)["redactions"]["redactions"][0]
    assert (reloaded["selected_start_seconds"], reloaded["selected_end_seconds"]) == (2, 4)


def test_frames_reuse_requires_timeline_fingerprint(media_project) -> None:
    from vided.trim_timeline import timeline_fingerprint

    project = media_project.root
    write_existing_frame_state(project)
    config = read_json(media_project.paths.project_json)
    config["trim_timeline"] = {"segments": [{"source_start": 0, "source_end": 5}]}
    write_json(media_project.paths.project_json, config)
    ui_server.ensure_ui_frames(project)
    _assert_frames(media_project, interval=1, width=640)
    first = read_json(media_project.paths.frames_json)
    assert first["trim_timeline"] == timeline_fingerprint(config["trim_timeline"])
    image = media_project.paths.frames_dir / "frame_000001.jpg"
    Image.new("RGB", (640, 360), "red").save(image)
    cached = image.read_bytes()
    metadata = media_project.paths.frames_json.read_bytes()
    assert ui_server.ensure_ui_frames(project) is None
    assert image.read_bytes() == cached
    assert media_project.paths.frames_json.read_bytes() == metadata

    config["trim_timeline"]["segments"] = [{"source_start": 5, "source_end": 10}]
    write_json(media_project.paths.project_json, config)
    ui_server.ensure_ui_frames(project)
    _assert_frames(media_project, interval=1, width=640)
    assert image.read_bytes() != cached
    updated = read_json(media_project.paths.frames_json)
    assert updated["trim_timeline"] == timeline_fingerprint(config["trim_timeline"])
    assert updated["trim_timeline"] != first["trim_timeline"]
