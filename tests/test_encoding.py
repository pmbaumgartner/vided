from __future__ import annotations

from pathlib import Path

import pytest

from vided.compression import SizeEstimate
from vided.config import EncodeSettings
from vided.encoding import ensure_output_not_larger, format_sample_estimate, media_target
from vided.errors import ValidationError
from vided.media_command import video_encode_args
from vided.project import project_paths


def test_h264_video_args_use_crf_preset_and_pixel_format() -> None:
    args = video_encode_args(
        EncodeSettings(video_codec="libx264", crf=23, preset="slow", pixel_format="yuv420p")
    )

    for option, value in {
        "-c:v": "libx264",
        "-crf": "23",
        "-preset": "slow",
        "-pix_fmt": "yuv420p",
    }.items():
        assert args[args.index(option) + 1] == value


def test_hevc_video_args_include_compatibility_tag() -> None:
    args = video_encode_args(
        EncodeSettings(
            video_codec="libx265", crf=28, preset="medium", pixel_format="yuv420p", video_tag="hvc1"
        )
    )

    for option, value in {
        "-c:v": "libx265",
        "-crf": "28",
        "-preset": "medium",
        "-pix_fmt": "yuv420p",
        "-tag:v": "hvc1",
    }.items():
        assert args[args.index(option) + 1] == value


def _target(
    root: Path,
    *,
    sample_duration: float = 1.0,
    sample_output: Path | None = None,
    smart: bool = False,
    overwrite: bool = False,
):
    paths = project_paths(root, Path("custom/source.mp4"))
    target = media_target(
        paths,
        paths.final,
        sample_prefix=paths.output_dir / "final",
        sample_duration=sample_duration,
        sample_output=sample_output,
        smart=smart,
        overwrite=overwrite,
        dry_run=False,
        exists_label="output",
    )
    return paths, target


def test_sample_target_defaults_beside_output_with_mode_suffix(tmp_path: Path) -> None:
    paths, target = _target(tmp_path, smart=True)

    assert target.path == paths.output_dir / "final-sample-smart.mp4"


def test_sample_estimate_scales_sample_size() -> None:
    estimate = SizeEstimate(sample_duration=10.0, full_duration=60.0, sample_size_bytes=100)

    assert estimate.estimated_full_size_bytes == 600
    assert "estimated full size" in format_sample_estimate(estimate)


def test_size_guard_preserves_rejected_output(tmp_path: Path) -> None:
    output = tmp_path / "output.mp4"
    reference = tmp_path / "reference.mp4"
    output.write_bytes(b"x" * 20)
    reference.write_bytes(b"x" * 10)

    with pytest.raises(ValidationError, match="would be larger"):
        ensure_output_not_larger(output, reference, allow_larger=False)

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


@pytest.mark.parametrize("duration", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_sample_duration_rejected(tmp_path, duration):
    with pytest.raises(ValidationError, match="finite"):
        _target(tmp_path, sample_duration=duration)


def test_samples_cannot_replace_project_artifacts(tmp_path):
    paths = project_paths(tmp_path, Path("custom/source.mp4"))
    for destination in (paths.original, paths.trimmed, paths.final):
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"preserved")
        with pytest.raises(ValidationError, match="cannot replace"):
            _target(tmp_path, sample_output=destination, overwrite=True)
        assert destination.read_bytes() == b"preserved"
