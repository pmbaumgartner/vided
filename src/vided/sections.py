"""Validated output-timeline sections, shared by display and media consumers."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Any, Literal, cast

from .errors import ValidationError
from .project import load_project, project_paths, read_json
from .time_ranges import parse_timestamp
from .trim_timeline import (
    parse_trim_timeline_segments,
    project_time,
    segment_at_time,
    timeline_fingerprint,
)

STALE_SECTIONS = (
    "sections.json trim_timeline does not match the current trim. "
    "Review the sections against the new work/transcript.md and update trim_timeline."
)


@dataclass(frozen=True)
class Section:
    title: str
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


def _read_document(path: Path) -> Any:
    try:
        return read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError(f"Cannot read {path}: {exc}") from exc


def load_sections(project: Path) -> list[Section]:
    """Validate sections, derive touching ends, and print advisory warnings to stderr."""
    p = project_paths(project)
    document = _read_document(p.sections_json)
    if not isinstance(document, dict):
        raise ValidationError("sections.json must be an object")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise ValidationError("sections.json schema_version must be 1")
    if document.get("timeline") != "output":
        raise ValidationError('sections.json timeline must be "output"')
    raw = document.get("sections")
    if not isinstance(raw, list) or not raw:
        raise ValidationError("sections must be a non-empty list")
    titles: list[str] = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict) or set(item) != {"title", "start"}:
            raise ValidationError(f"section {index} must have only title and start")
        title = cast(dict[str, Any], item)["title"]
        if not isinstance(title, str) or not title.strip() or title.splitlines() != [title]:
            raise ValidationError(f"section {index} title must be non-empty with no line breaks")
        titles.append(title)
    cfg = load_project(project)
    timeline = cfg.get("trim_timeline")
    if not isinstance(timeline, dict):
        raise ValidationError("Run vided trim before defining output sections")
    segments = parse_trim_timeline_segments(timeline.get("segments"))
    duration = segments[-1].output_end
    starts = [parse_timestamp(item["start"]) for item in raw]
    if starts[0] != 0:
        raise ValidationError("first section start must be 0")
    for index, start in enumerate(starts):
        if index and start <= starts[index - 1]:
            raise ValidationError("section starts must strictly increase")
        if start >= duration:
            raise ValidationError("section starts must be less than the trimmed duration")
    if document.get("trim_timeline") != timeline_fingerprint(timeline):
        raise ValidationError(STALE_SECTIONS)
    sections = [
        Section(title, start, end)
        for title, start, end in zip(titles, starts, [*starts[1:], duration], strict=True)
    ]
    line_starts: list[float] | None = None
    if p.transcript_json.exists():
        transcript = _read_document(p.transcript_json)
        try:
            line_starts = []
            for line in transcript["segments"]:
                source_start = parse_timestamp(line["source_start"])
                interval = segment_at_time(segments, source_start)
                output_start = project_time(segments, source_start)
                if output_start is not None and interval is not None and not interval.mute_audio:
                    line_starts.append(output_start)
        except (KeyError, TypeError) as exc:
            raise ValidationError("transcript.json must contain source-time segments") from exc
    for index, section in enumerate(sections, 1):
        if section.duration < 10:
            print(
                f"Warning: section {index} ({section.title}) is shorter than 10 s", file=sys.stderr
            )
        if line_starts is not None and not any(
            abs(section.start - start) <= 0.5 for start in line_starts
        ):
            print(
                f"Warning: section {index} start is more than 0.5 s from any transcript line start",
                file=sys.stderr,
            )
    return sections


def warn_stale_sections(project: Path, timeline: dict[str, Any]) -> None:
    """A successful trim must not fail because an optional sections file is stale."""
    path = project_paths(project).sections_json
    if not path.exists():
        return
    try:
        document = _read_document(path)
        stale = not isinstance(document, dict) or document.get(
            "trim_timeline"
        ) != timeline_fingerprint(timeline)
    except ValidationError as exc:
        print(f"Warning: {exc}", file=sys.stderr)
        return
    if stale:
        print(f"Warning: {STALE_SECTIONS}", file=sys.stderr)


def format_sections(sections: list[Section], *, format: Literal["text", "youtube"] = "text") -> str:
    if format == "youtube":
        use_hours = sections[-1].end >= 3600
        lines = []
        for section in sections:
            minutes, seconds = divmod(int(section.start), 60)
            if use_hours:
                hours, minutes = divmod(minutes, 60)
                timestamp = f"{hours}:{minutes:02d}:{seconds:02d}"
            else:
                timestamp = f"{minutes:02d}:{seconds:02d}"
            lines.append(f"{timestamp} {section.title}")
        return "\n".join(lines)
    lines = ["#\tStart\tEnd\tDuration\tTitle"]
    lines.extend(
        f"{index}\t{section.start:.3f}\t{section.end:.3f}\t{section.duration:.3f}\t{section.title}"
        for index, section in enumerate(sections, 1)
    )
    return "\n".join(lines)
