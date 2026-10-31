"""Validated output-timeline sections, shared by display and media consumers."""

from __future__ import annotations

from dataclasses import dataclass
import sys
from typing import Any, Literal, cast

from .errors import ValidationError
from .output_document import read_document, validate_envelope, validate_fingerprint
from .project import Project
from .time_ranges import parse_timestamp
from .transcribe import project_transcript, source_segments

SectionFormat = Literal["text", "youtube"]
STALE_SECTIONS = (
    "sections.json trim_timeline does not match the current trim. "
    'Review the sections against work/transcript.md, then set trim_timeline to "{fingerprint}".'
)


@dataclass(frozen=True)
class Section:
    title: str
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


def load_sections(project: Project) -> list[Section]:
    """Validate sections, derive touching ends, and print advisory warnings to stderr."""
    segments = project.require_timeline("Run vided trim before defining output sections")
    p = project.paths
    document = validate_envelope(read_document(p.sections_json), "sections.json")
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
    duration = segments.output_duration
    starts = [parse_timestamp(item["start"]) for item in raw]
    if starts[0] != 0:
        raise ValidationError("first section start must be 0")
    for index, start in enumerate(starts):
        if index and start <= starts[index - 1]:
            raise ValidationError("section starts must strictly increase")
        if start >= duration:
            raise ValidationError("section starts must be less than the trimmed duration")
    validate_fingerprint(document, segments, STALE_SECTIONS)
    sections = [
        Section(title, start, end)
        for title, start, end in zip(titles, starts, [*starts[1:], duration], strict=True)
    ]
    line_starts: list[float] | None = None
    if p.transcript_json.exists():
        transcript = read_document(p.transcript_json)
        try:
            projected, _ = project_transcript(source_segments(transcript), segments)
            line_starts = [line.start for line in projected]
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


def format_sections(sections: list[Section], *, format: SectionFormat = "text") -> str:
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
