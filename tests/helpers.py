from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from vided.config import ProjectConfig, TrimSettings, project_config_dict
from vided.ffmpeg import MediaInfo
from vided.project import Project, ProjectPaths
from vided.documents import write_json
from vided.trim_timeline import TrimSegment, TrimTimeline, timeline_fingerprint
from vided.media_command import build_media_graph
from vided.transcribe import TranscriptLine, Word
from vided.trimmer import TrimPlan, plan_trim


@dataclass(frozen=True)
class BasicProject:
    root: Path
    paths: ProjectPaths


def video_info(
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
) -> MediaInfo:
    return MediaInfo(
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
    return replace(ProjectConfig(original_path=original, video=video_info()), **changes)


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


def plan_with_timeline(
    project: Path,
    *segments: TrimSegment,
    settings: TrimSettings | None = None,
    **plan_options: Any,
) -> TrimPlan:
    """Plan a trim of `project` that keeps exactly `segments`.

    Planning runs in keep mode, so no detection runs and no speed badge is planned;
    to test badges, drive real detection with `media_commands.audio(...)` instead.
    """
    loaded = Project.load(project)
    keep = replace(settings or loaded.config.trim, mode="keep")
    plan = plan_trim(loaded, settings=keep, **plan_options)
    return replace(plan, timeline=TrimTimeline(segments))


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


def word_lines(*starts: float, text: str = "Word") -> list[TranscriptLine]:
    """One single-word transcript line per source start."""
    return [
        TranscriptLine(f"s{index}", "c1", start, text, [Word(text, start)])
        for index, start in enumerate(starts, 1)
    ]


def write_transcript(
    project: Path, lines: Sequence[TranscriptLine], *, source_duration: float = 60.0
) -> None:
    write_json(
        project / "work" / "transcript.json",
        {
            "schema_version": 1,
            "timeline": "source",
            "source_duration": source_duration,
            "lines": [asdict(line) for line in lines],
        },
    )
