from __future__ import annotations

from helpers import patch_probe_media
from vided import project as project_module


def test_project_paths_uses_configured_original_extension(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source.mov"
    source.write_bytes(b"video")
    project_root = tmp_path / "project"

    patch_probe_media(monkeypatch, project_module, duration=3)

    project_module.create_project(source, project_root)

    paths = project_module.project_paths(project_root)
    assert paths.original == project_root / "input" / "original.mov"
    assert paths.original.exists()


def test_read_json_default_can_be_none(tmp_path) -> None:
    assert project_module.read_json(tmp_path / "missing.json", default=None) is None


def test_copy_overwrite_detaches_existing_input_symlink(tmp_path, monkeypatch) -> None:
    source_a = tmp_path / "a.mp4"
    source_b = tmp_path / "b.mp4"
    source_a.write_bytes(b"external original A")
    source_b.write_bytes(b"replacement B")
    project_root = tmp_path / "project"
    patch_probe_media(monkeypatch, project_module, duration=3)

    project_module.create_project(source_a, project_root, copy_input=False)
    original = project_module.project_paths(project_root).original
    assert original.is_symlink()

    project_module.create_project(source_b, project_root, overwrite=True)

    assert source_a.read_bytes() == b"external original A"
    assert not original.is_symlink()
    assert original.is_file()
    assert original.read_bytes() == b"replacement B"
