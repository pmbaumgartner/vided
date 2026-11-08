from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from vided.encoding import OutputOptions, ensure_output_not_larger
from vided.errors import PublicationError, ValidationError
from vided.project import Project


def saving_project(project_json: Path, save: Callable[[], object]) -> Project:
    """A project whose save() runs `save`, so tests can fail metadata writes."""
    return cast(
        Project, SimpleNamespace(paths=SimpleNamespace(project_json=project_json), save=save)
    )


def test_size_guard_preserves_rejected_output(tmp_path: Path) -> None:
    output = tmp_path / "output.mp4"
    reference = tmp_path / "reference.mp4"
    output.write_bytes(b"x" * 20)
    reference.write_bytes(b"x" * 10)

    with pytest.raises(ValidationError, match="would be larger"):
        ensure_output_not_larger(output, reference, allow_larger=False, priority="size")

    assert output.read_bytes() == b"x" * 20


@pytest.mark.parametrize("failure", ["metadata", "publication"])
def test_publication_restores_media_and_metadata(tmp_path, monkeypatch, failure):
    from vided.encoding import publish_media

    output = tmp_path / "final.mp4"
    candidate = tmp_path / "candidate.mp4"
    metadata = tmp_path / "project.json"
    output.write_bytes(b"old media")
    candidate.write_bytes(b"new media")
    metadata.write_bytes(b"old timeline")

    def write_metadata():
        metadata.write_bytes(b"new timeline")
        if failure == "metadata":
            raise OSError("metadata failed")

    original_replace = Path.replace

    def replace(path, target):
        if path == candidate and failure == "publication":
            raise OSError("publication failed")
        return original_replace(path, target)

    monkeypatch.setattr(Path, "replace", replace)
    with pytest.raises(OSError):
        publish_media(candidate, output, save_project=saving_project(metadata, write_metadata))
    assert output.read_bytes() == b"old media"
    assert metadata.read_bytes() == b"old timeline"


def test_publication_retains_backups_when_rollback_fails(tmp_path, monkeypatch):
    import shutil

    from vided.encoding import publish_media

    output = tmp_path / "final.mp4"
    candidate = tmp_path / "candidate.mp4"
    output.write_bytes(b"old")
    candidate.write_bytes(b"new")
    metadata = tmp_path / "project.json"
    metadata.write_bytes(b"old metadata")
    copy = shutil.copy2

    def copy2(source, target):
        if ".recovery-" in str(source):
            raise OSError("recovery failed")
        return copy(source, target)

    monkeypatch.setattr(shutil, "copy2", copy2)

    def fail():
        raise OSError("metadata failed")

    with pytest.raises(PublicationError, match="backups retained"):
        publish_media(candidate, output, save_project=saving_project(metadata, fail))
    backups = list(tmp_path.glob("*.recovery-*"))
    assert len(backups) == 2
    assert {backup.read_bytes() for backup in backups} == {b"old", b"old metadata"}


def test_publication_cleanup_failure_warns_after_success(tmp_path, monkeypatch, capsys):
    from vided.encoding import publish_media

    output = tmp_path / "final.mp4"
    candidate = tmp_path / "candidate.mp4"
    metadata = tmp_path / "project.json"
    output.write_bytes(b"old")
    candidate.write_bytes(b"completed")
    metadata.write_bytes(b"old metadata")
    unlink = Path.unlink

    def fail_backup_cleanup(path, **kwargs):
        if ".recovery-" in path.name:
            raise OSError("cleanup denied")
        return unlink(path, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_backup_cleanup)
    publish_media(
        candidate,
        output,
        save_project=saving_project(metadata, lambda: metadata.write_bytes(b"new metadata")),
    )
    assert output.read_bytes() == b"completed"
    assert metadata.read_bytes() == b"new metadata"
    backups = list(tmp_path.glob("*.recovery-*"))
    assert len(backups) == 2
    warning = capsys.readouterr().err
    assert all(str(backup) in warning for backup in backups)


@pytest.mark.parametrize(
    "options",
    [{"sample_duration": float("nan")}, {"sample_duration": 1, "sample_start": float("inf")}],
)
def test_nonfinite_sample_window_rejected(options):
    with pytest.raises(ValidationError, match="finite"):
        OutputOptions(**options)
