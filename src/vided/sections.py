"""Validated output-timeline sections, shared by display and media consumers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .documents import check_fields, read_document, validate_envelope, validate_fingerprint
from .errors import ValidationError
from .project import Project
from .time_ranges import parse_seconds
from .transcribe import load_transcript, project_transcript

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
    """Validate sections.json; each section ends where the next begins."""
    timeline = project.require_timeline("Run `vided trim` before defining output sections")
    document = validate_envelope(
        read_document(project.paths.sections_json), "sections.json", "output", {"sections"}
    )
    raw = document.get("sections")
    if not isinstance(raw, list) or not raw:
        raise ValidationError("sections must be a non-empty list")
    titles: list[str] = []
    starts: list[float] = []
    for index, raw_item in enumerate(raw, 1):
        item = check_fields(raw_item, {"title", "start"}, f"section {index}")
        title = item.get("title")
        if not isinstance(title, str) or not title.strip() or title.splitlines() != [title]:
            raise ValidationError(f"section {index} title must be non-empty with no line breaks")
        titles.append(title)
        try:
            starts.append(parse_seconds(item.get("start")))
        except ValidationError as exc:
            raise ValidationError(f"section {index} start: {exc}") from exc
    duration = timeline.output_duration
    if starts[0] != 0:
        raise ValidationError("first section start must be 0")
    for index, start in enumerate(starts):
        if index and start <= starts[index - 1]:
            raise ValidationError("section starts must strictly increase")
        if start >= duration:
            raise ValidationError("section starts must be less than the trimmed duration")
    validate_fingerprint(document, timeline, STALE_SECTIONS)
    return [
        Section(title, start, end)
        for title, start, end in zip(titles, starts, [*starts[1:], duration], strict=True)
    ]


def section_warnings(project: Project, sections: list[Section]) -> list[str]:
    """Advisory checks: short sections and starts far from any transcript line."""
    warnings = [
        f"section {index} ({section.title}) is shorter than 10 s"
        for index, section in enumerate(sections, 1)
        if section.duration < 10
    ]
    transcript = load_transcript(project)
    if transcript is not None:
        line_starts = [
            line.start for line in project_transcript(transcript.lines, project.timeline)
        ]
        warnings.extend(
            f"section {index} start is more than 0.5 s from any transcript line start"
            for index, section in enumerate(sections, 1)
            if not any(abs(section.start - start) <= 0.5 for start in line_starts)
        )
    return warnings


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
