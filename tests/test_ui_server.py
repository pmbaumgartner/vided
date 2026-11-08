from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from PIL import Image

from helpers import (
    BasicProject,
    write_existing_frame_state,
    write_trim_timeline,
)
from vided import ui_server
from vided.documents import read_document, write_json
from vided.frames import generate_frames
from vided.project import Project
from vided.redactions import BlurStyle, RedactionDocument, save_redactions
from vided.trim_timeline import TrimSegment


def test_redaction_api_returns_resolved_view_without_changing_editable_data(
    basic_project: BasicProject, served_ui
) -> None:
    path = basic_project.paths.redactions_json
    document = {
        "schema_version": 1,
        "times": "source",
        "defaults": {
            "buffer_pre": 0.5,
            "buffer_post": 0.5,
            "style": BlurStyle().as_dict(),
        },
        "redactions": [
            {
                "id": "face",
                "source_start": 2,
                "source_end": 3,
                "rect": {"x": 0, "y": 0, "w": 100, "h": 80},
            }
        ],
    }
    write_json(path, document)
    with served_ui(basic_project.root) as url:
        with urlopen(f"{url}/api/project") as response:
            editable = json.load(response)["document"]
        assert editable["times"] == "output"
        assert editable["video"] == {"width": 1920, "height": 1080, "duration": 10}
        item = editable["redactions"][0]
        assert (item["output_start"], item["output_end"]) == (2, 3)
        assert (item["effective_start"], item["effective_end"]) == (1.5, 3.5)
        item["rect"]["x"] = 1
        document["redactions"][0]["rect"]["x"] = 1
        request = Request(
            f"{url}/api/redactions",
            json.dumps(editable).encode(),
            headers={"Content-Type": "application/json", "Origin": url},
            method="PUT",
        )
        with urlopen(request) as response:
            saved = json.load(response)
        assert saved["times"] == "output"
        assert (
            saved["redactions"][0]["effective_start"],
            saved["redactions"][0]["effective_end"],
        ) == (1.5, 3.5)
        assert read_document(path) == document
        with urlopen(f"{url}/api/project") as response:
            assert json.load(response)["document"] == saved


def test_redaction_save_after_retrim_is_refused(basic_project: BasicProject, served_ui) -> None:
    write_trim_timeline(basic_project.root, [TrimSegment(0, 10)])
    with served_ui(basic_project.root) as url:
        with urlopen(f"{url}/api/project") as response:
            editable = json.load(response)["document"]
        editable["redactions"] = [
            {"id": "face", "output_start": 1, "output_end": 2, "rect": {"w": 10, "h": 10}}
        ]
        # Re-trimming while the page is open moves every output time it shows.
        write_trim_timeline(basic_project.root, [TrimSegment(0, 5)])
        request = Request(
            f"{url}/api/redactions",
            json.dumps(editable).encode(),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with pytest.raises(HTTPError) as exc:
            urlopen(request)
        assert exc.value.code == 409
        assert "Reload the page" in json.load(exc.value)["error"]
    assert not basic_project.paths.redactions_json.exists()


def test_redaction_api_rejects_invalid_style_before_replacing_document(
    basic_project: BasicProject, served_ui
) -> None:
    path = basic_project.paths.redactions_json
    project = Project.load(basic_project.root)
    save_redactions(project, RedactionDocument(project.config.media_info))
    saved = path.read_bytes()
    document = deepcopy(read_document(path))
    document["times"] = "output"
    document["redactions"] = [
        {
            "id": "face",
            "output_start": 0,
            "output_end": 1,
            "rect": {"w": 10, "h": 10},
            "style": "blur",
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


def _ensure(root: Path, *, regenerate: bool = False, **frames) -> None:
    project = Project.load(root)
    ui_server.ensure_ui_frames(
        project, replace(project.config.frames, **frames), regenerate=regenerate
    )


def test_ensure_ui_frames_generates_missing_frames(media_project) -> None:
    _ensure(media_project.root)
    _assert_frames(media_project, interval=1, width=640)


def test_ensure_ui_frames_regenerates_when_metadata_is_missing(media_project) -> None:
    write_existing_frame_state(media_project.root, with_metadata=False)
    _ensure(media_project.root)
    _assert_frames(media_project, interval=1, width=640)


def test_ensure_ui_frames_skips_existing_frames(media_project) -> None:
    generate_frames(Project.load(media_project.root))
    image = media_project.paths.frames_dir / "frame_000001.jpg"
    Image.new("RGB", (640, 360), "red").save(image)
    before = {p: p.read_bytes() for p in media_project.paths.frames_dir.iterdir()}
    _ensure(media_project.root)
    assert {p: p.read_bytes() for p in before} == before


def test_ensure_ui_frames_regenerates_when_requested(media_project) -> None:
    generate_frames(Project.load(media_project.root))
    image = media_project.paths.frames_dir / "frame_000001.jpg"
    Image.new("RGB", (640, 360), "red").save(image)
    cached = image.read_bytes()
    _ensure(media_project.root, regenerate=True)
    _assert_frames(media_project, interval=1, width=640)
    assert image.read_bytes() != cached


def test_ui_regenerates_and_saves_changed_frame_options(media_project, monkeypatch) -> None:
    class StoppedServer:
        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            pass

    monkeypatch.setattr(ui_server, "create_server", lambda *args, **kwargs: StoppedServer())
    project = Project.load(media_project.root)
    generate_frames(project)
    frames = replace(project.config.frames, interval=0.5, thumbnail_width=960)
    ui_server.run_ui(project, frames=frames, open_browser=False)
    _assert_frames(media_project, interval=0.5, width=960)
    saved = Project.load(media_project.root).config.frames
    assert (saved.interval, saved.thumbnail_width) == (0.5, 960)


def _assert_frames(project: BasicProject, *, interval: float, width: int) -> None:
    document = read_document(project.paths.frames_json)
    assert document["interval"] == interval
    assert document["thumbnail_width"] == width
    assert [f["time"] for f in document["frames"]] == [
        index * interval for index in range(int(20 / interval))
    ]
    for frame in document["frames"]:
        with Image.open(project.paths.work_dir / frame["image"]) as image:
            assert image.size == (width, width * 9 // 16)


def test_frames_reuse_requires_timeline_fingerprint(media_project) -> None:
    project = media_project.root
    write_existing_frame_state(project)
    write_trim_timeline(project, [TrimSegment(0, 5)])
    _ensure(project)
    _assert_frames(media_project, interval=1, width=640)
    first = read_document(media_project.paths.frames_json)
    assert first["trim_id"] == Project.load(project).require_timeline().id
    image = media_project.paths.frames_dir / "frame_000001.jpg"
    Image.new("RGB", (640, 360), "red").save(image)
    cached = image.read_bytes()
    metadata = media_project.paths.frames_json.read_bytes()
    _ensure(project)
    assert image.read_bytes() == cached
    assert media_project.paths.frames_json.read_bytes() == metadata

    write_trim_timeline(project, [TrimSegment(5, 10)])
    _ensure(project)
    _assert_frames(media_project, interval=1, width=640)
    assert image.read_bytes() != cached
    updated = read_document(media_project.paths.frames_json)
    assert updated["trim_id"] == Project.load(project).require_timeline().id
    assert updated["trim_id"] != first["trim_id"]
