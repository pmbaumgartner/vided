from __future__ import annotations

from pathlib import Path

import pytest

from vided.encoding import (
    build_sample_estimate,
    ensure_output_not_larger,
    format_sample_estimate,
    sample_output_path,
    video_encode_args,
)
from vided.errors import ValidationError


def test_h264_video_args_use_crf_preset_and_pixel_format() -> None:
    args = video_encode_args(
        {
            "video_codec": "libx264",
            "crf": 23,
            "preset": "slow",
            "pixel_format": "yuv420p",
        }
    )

    assert args == [
        "-c:v",
        "libx264",
        "-crf",
        "23",
        "-preset",
        "slow",
        "-pix_fmt",
        "yuv420p",
    ]


def test_hevc_video_args_include_compatibility_tag() -> None:
    args = video_encode_args(
        {
            "video_codec": "libx265",
            "crf": 28,
            "preset": "medium",
            "pixel_format": "yuv420p",
            "video_tag": "hvc1",
        }
    )

    assert args == [
        "-c:v",
        "libx265",
        "-crf",
        "28",
        "-preset",
        "medium",
        "-pix_fmt",
        "yuv420p",
        "-tag:v",
        "hvc1",
    ]


def test_sample_output_path_uses_suffix() -> None:
    assert sample_output_path(
        requested=None,
        default_dir=Path("output"),
        label="final",
        suffix="smart",
    ) == Path("output/final-sample-smart.mp4")


def test_sample_estimate_scales_sample_size(tmp_path: Path) -> None:
    sample = tmp_path / "sample.mp4"
    sample.write_bytes(b"x" * 100)

    estimate = build_sample_estimate(
        sample,
        sample_duration=10.0,
        full_duration=60.0,
        dry_run=False,
    )

    assert estimate.sample_size_bytes == 100
    assert estimate.estimated_full_size_bytes == 600
    assert "estimated full size" in format_sample_estimate(estimate)


def test_size_guard_preserves_rejected_output(tmp_path: Path) -> None:
    output = tmp_path / "output.mp4"
    reference = tmp_path / "reference.mp4"
    output.write_bytes(b"x" * 20)
    reference.write_bytes(b"x" * 10)

    with pytest.raises(ValidationError, match="would be larger"):
        ensure_output_not_larger(
            output,
            reference,
            allow_larger=False,
            dry_run=False,
        )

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
        publish_media(candidate, output, metadata=metadata, write_metadata=write_metadata)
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

    with pytest.raises(RuntimeError, match="backups retained"):
        publish_media(candidate, output, metadata=metadata, write_metadata=fail)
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
        metadata=metadata,
        write_metadata=lambda: metadata.write_bytes(b"new metadata"),
    )
    assert output.read_bytes() == b"completed"
    assert metadata.read_bytes() == b"new metadata"
    backups = list(tmp_path.glob("*.recovery-*"))
    assert len(backups) == 2
    warning = capsys.readouterr().err
    assert all(str(backup) in warning for backup in backups)


def test_metadata_failure_does_not_rewrite_accepted_media(tmp_path, monkeypatch):
    import shutil
    from vided.encoding import publish_media

    output = tmp_path / "final.mp4"
    candidate = tmp_path / "candidate.mp4"
    metadata = tmp_path / "project.json"
    output.write_bytes(b"accepted")
    candidate.write_bytes(b"new")
    metadata.write_bytes(b"old metadata")
    copy = shutil.copy2

    def refuse_media_restore(source, destination):
        assert destination != output, "untouched accepted media must not be rewritten"
        return copy(source, destination)

    monkeypatch.setattr(shutil, "copy2", refuse_media_restore)

    def fail_metadata():
        metadata.write_bytes(b"partial")
        raise OSError("metadata failed")

    with pytest.raises(OSError, match="metadata failed"):
        publish_media(candidate, output, metadata=metadata, write_metadata=fail_metadata)
    assert output.read_bytes() == b"accepted"
    assert metadata.read_bytes() == b"old metadata"


@pytest.mark.parametrize("duration", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_sample_duration_rejected_before_paths(duration):
    from vided.encoding import run_output_media

    def unexpected(*args):
        pytest.fail("invalid duration must fail before resolving paths or preparing")

    with pytest.raises(ValidationError, match="finite"):
        run_output_media(
            paths=unexpected,
            prepare=unexpected,
            sample_duration=duration,
            sample_collision_error="collision",
            exists_label="output",
            dry_run=True,
        )


def test_reserved_sample_paths_follow_custom_project_media_paths(tmp_path):
    from vided.encoding import OutputMediaPaths, protected_project_paths, run_output_media
    from vided.project import project_paths

    project = project_paths(
        tmp_path, config={"original_path": "custom/source.mp4", "trimmed_path": "custom/cut.mp4"}
    )
    paths = OutputMediaPaths(
        tmp_path / "chosen.mp4",
        tmp_path,
        project.work_dir,
        project.output_dir,
        "test",
        protected_paths=protected_project_paths(project),
    )

    def unexpected(*args):
        pytest.fail("reserved paths must fail before preparation")

    for destination in (project.original, project.trimmed):
        destination.parent.mkdir(exist_ok=True)
        destination.write_bytes(b"preserved")
        with pytest.raises(ValidationError, match="reserved"):
            run_output_media(
                paths=paths,
                prepare=unexpected,
                sample_duration=1,
                sample_output=destination,
                sample_collision_error="reserved",
                exists_label="output",
                overwrite=True,
            )
        assert destination.read_bytes() == b"preserved"
