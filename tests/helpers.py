from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import vided.trimmer as trimmer_module
from vided.config import ProjectConfig, TrimSettings, project_config_dict
from vided.ffmpeg import VideoInfo
from vided.project import Project, ProjectPaths, write_json
from vided.trim_timeline import TrimSegment, TrimTimeline, timeline_fingerprint
from vided.media_command import build_media_graph
from vided.trimmer import plan_trim


@dataclass(frozen=True)
class BasicProject:
    root: Path
    paths: ProjectPaths


def video_info(
    path: Path,
    *,
    duration: float = 10.0,
    fps: float | None = 60.0,
    has_audio: bool = True,
    width: int = 1920,
    height: int = 1080,
    video_codec: str | None = "h264",
    audio_codec: str | None = None,
    audio_sample_rate: int | None = 48000,
    audio_channels: int | None = 2,
    file_size_bytes: int | None = None,
    format_bit_rate: int | None = None,
    video_bit_rate: int | None = None,
    audio_bit_rate: int | None = 128_000,
) -> VideoInfo:
    return VideoInfo(
        path=path,
        width=width,
        height=height,
        duration=duration,
        fps=fps,
        video_codec=video_codec,
        audio_codec=(audio_codec or "aac") if has_audio else None,
        has_audio=has_audio,
        audio_sample_rate=audio_sample_rate if has_audio else None,
        audio_channels=audio_channels if has_audio else None,
        file_size_bytes=file_size_bytes,
        format_bit_rate=format_bit_rate,
        video_bit_rate=video_bit_rate,
        audio_bit_rate=audio_bit_rate if has_audio else None,
    )


def project_config(**changes: Any) -> ProjectConfig:
    """The real defaults for a 10-second 1080p input/original.mp4, plus changes."""
    original = Path("input/original.mp4")
    return replace(ProjectConfig(original_path=original, video=video_info(original)), **changes)


def write_project_config(project: Path, **changes: Any) -> None:
    write_json(project / "project.json", project_config_dict(project_config(**changes)))


def write_basic_project(project: Path, **changes: Any) -> Path:
    (project / "input").mkdir(parents=True)
    (project / "work").mkdir()
    (project / "input" / "original.mp4").write_bytes(b"")
    write_project_config(project, **changes)
    return project


def basic_project_at(project: Path, **changes: Any) -> BasicProject:
    root = write_basic_project(project, **changes)
    return BasicProject(root=root, paths=Project.load(root).paths)


def write_existing_frame_state(
    project: Path,
    *,
    with_metadata: bool = True,
    image: str = "frames/frame_000001.jpg",
) -> Path:
    p = Project.load(project).paths
    frame_path = p.work_dir / image
    frame_path.parent.mkdir(parents=True, exist_ok=True)
    frame_path.write_bytes(b"jpg")
    if with_metadata:
        write_json(p.frames_json, {"frames": [{"image": image}]})
    return p.frames_json


def stub_trim_segments(monkeypatch: Any, *segments: TrimSegment) -> None:
    monkeypatch.setattr(
        trimmer_module,
        "_trim_segments",
        lambda *args, **kwargs: list(segments),
    )


def patch_probe_media(monkeypatch, module, **video_info_kwargs: Any) -> None:
    if module.__name__ in {"vided.render", "vided.trimmer"}:
        import vided.encoding as encoding

        monkeypatch.setattr(
            encoding, "probe_media", lambda path: video_info(path, **video_info_kwargs)
        )
    monkeypatch.setattr(
        module,
        "probe_media",
        lambda path: video_info(path, **video_info_kwargs),
    )


def filtergraph_from(cmd: Sequence[str]) -> str:
    assert "-filter_complex" in cmd
    return cmd[cmd.index("-filter_complex") + 1]


def build_trim_command_for_test(
    project: Path,
    *,
    settings: TrimSettings | None = None,
    allow_vad_detection: bool = False,
) -> list[str]:
    plan = plan_trim(
        Project.load(project), settings=settings, allow_vad_detection=allow_vad_detection
    )
    return build_media_graph(plan.media_spec, plan.encoding).command(plan.project.paths.trimmed)


@dataclass(frozen=True)
class CommandCall:
    command: list[str]
    dry_run: bool


def capture_media_commands(monkeypatch: Any, module: Any = None) -> list[CommandCall]:
    """Record ffmpeg commands (trim/render encodes by default), writing placeholder media."""
    import vided.encoding as encoding

    module = module or encoding
    calls: list[CommandCall] = []
    monkeypatch.setattr(module, "ensure_tool", lambda _: "ffmpeg")

    def run_command(command: list[str], *, dry_run: bool = False) -> None:
        calls.append(CommandCall(command=list(command), dry_run=dry_run))
        if not dry_run:
            output = Path(command[-1])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"media")

    monkeypatch.setattr(module, "run_command", run_command)
    return calls


def write_trim_timeline(project: Path, segments: Sequence[TrimSegment]) -> None:
    loaded = Project.load(project)
    timeline = TrimTimeline(tuple(segments))
    replace(loaded, config=replace(loaded.config, trim_timeline=timeline)).save()


def write_sections(project: Path, sections: Sequence[Mapping[str, Any]]) -> None:
    write_json(
        project / "sections.json",
        {
            "schema_version": 1,
            "timeline": "output",
            "trim_timeline": timeline_fingerprint(Project.load(project).require_timeline()),
            "sections": list(sections),
        },
    )
