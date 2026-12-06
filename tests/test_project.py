from __future__ import annotations

import json
from dataclasses import replace

import pytest

from helpers import write_basic_project
from vided import project as project_module
from vided.config import FrameSettings, LoudnessSettings, TrimSettings, VadSettings
from vided.errors import ValidationError
from vided.project import Project
from vided.time_ranges import SourceRange
from vided.trim_timeline import TrimSegment, TrimTimeline


def test_project_paths_uses_configured_original_extension(tmp_path, media_commands) -> None:
    source = tmp_path / "source.mov"
    source.write_bytes(b"video")
    project_root = tmp_path / "project"

    media_commands.probe(duration=3)

    project_module.Project.create(source, project_root)

    paths = Project.load(project_root).paths
    assert paths.original == project_root / "input" / "original.mov"
    assert paths.original.exists()


def test_saved_settings_load_back_unchanged(tmp_path, media_commands) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    media_commands.probe(duration=3)
    created = project_module.Project.create(
        source, tmp_path / "project", frames=FrameSettings(interval=2.5)
    )
    config = replace(
        created.config,
        trim=TrimSettings(
            loudness=LoudnessSettings(threshold="-30dB", margin=(-0.1, 0.3)),
            vad=VadSettings(manual_keep_ranges=(SourceRange(1, 2),)),
        ),
        trim_timeline=TrimTimeline((TrimSegment(0, 1), TrimSegment(1, 3, speed=4))),
    )
    replace(created, config=config).save()

    loaded = Project.load(created.root)

    assert loaded.config == config
    assert loaded.config.frames.interval == 2.5
    assert loaded.config.trim.loudness.margin == (-0.1, 0.3)


@pytest.mark.parametrize(
    ("keys", "value"),
    [
        (("trim", "long_gpa"), "0.2s"),
        (("trim", "mode"), "fast"),
        (("trim", "loudness", "margin"), "soon"),
        (("trim", "loudness", "margin"), [0.1, 0.2, 0.3]),
        (("trim", "loudness", "threshold"), "2"),
        (("trim", "loudness", "threshold"), "100000dB"),
        (("trim", "vad", "threshold"), 2),
        (("trim", "vad", "manual_keep_ranges"), [{"source_start": 2, "source_end": 1}]),
        (("frames", "interval"), "invalid"),
        (("frames", "interval"), 0),
        (("frames", "interval"), float("nan")),
        (("frames", "thumbnail_width"), 0),
        (("trim_timeline",), {"segments": []}),
        (("trim_timeline",), "invalid"),
    ],
)
def test_load_rejects_invalid_settings(tmp_path, keys, value) -> None:
    project = write_basic_project(tmp_path / "project")
    path = project / "project.json"
    config = json.loads(path.read_text())
    section = config
    for key in keys[:-1]:
        section = section[key]
    section[keys[-1]] = value
    path.write_text(json.dumps(config))

    with pytest.raises(ValidationError, match=r"project\.json"):
        Project.load(project)


def test_copy_overwrite_detaches_existing_input_symlink(tmp_path, media_commands) -> None:
    source_a = tmp_path / "a.mp4"
    source_b = tmp_path / "b.mp4"
    source_a.write_bytes(b"external original A")
    source_b.write_bytes(b"replacement B")
    project_root = tmp_path / "project"
    media_commands.probe(duration=3)

    original = project_module.Project.create(
        source_a, project_root, copy_input=False
    ).paths.original
    assert original.is_symlink()

    project_module.Project.create(source_b, project_root, overwrite=True)

    assert source_a.read_bytes() == b"external original A"
    assert not original.is_symlink()
    assert original.is_file()
    assert original.read_bytes() == b"replacement B"
