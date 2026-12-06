"""Source-time sections, projected onto the current trim for display and media consumers."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Literal

from .documents import check_fields, read_document, seconds_field, validate_envelope
from .errors import ValidationError, warn
from .project import Project
from .transcribe import lines_to_output, load_transcript
from .trim_timeline import TrimTimeline

FILE = "sections.json"
SectionFormat = Literal["text", "youtube"]


@dataclass(frozen=True)
class Section:
    """One outline entry, placed on the current trim: start and end are output times."""

    title: str
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


def parse_sections(data: Any, timeline: TrimTimeline) -> list[Section]:
    """Validate a sections document and place it on `timeline`.

    Each section ends where the next begins. A start the trim removed moves to the next kept
    moment, and a section the trim removes entirely is left out with a warning.
    """
    document = validate_envelope(data, FILE, fields={"sections"})
    raw = document.get("sections")
    if not isinstance(raw, list) or not raw:
        raise ValidationError(f"{FILE} sections must be a non-empty list")
    titles: list[str] = []
    starts: list[float] = []
    for index, raw_item in enumerate(raw, 1):
        context = f"{FILE} section {index}"
        item = check_fields(raw_item, {"title", "source_start"}, context)
        title = item.get("title")
        if not isinstance(title, str) or not title.strip() or title.splitlines() != [title]:
            raise ValidationError(f"{context} title must be non-empty with no line breaks")
        titles.append(title)
        starts.append(seconds_field(item.get("source_start"), f"{context} source_start"))
    if starts[0] != 0:
        raise ValidationError(f"{FILE} first section source_start must be 0")
    if any(start <= previous for previous, start in pairwise(starts)):
        raise ValidationError(f"{FILE} section source_start values must strictly increase")
    output = [timeline.point_to_output(start) for start in starts]
    sections = []
    for index, (title, start, end) in enumerate(
        zip(titles, output, [*output[1:], timeline.output_duration], strict=True), 1
    ):
        if end > start:
            sections.append(Section(title, start, end))
        else:
            warn(f"{FILE} section {index} ({title}) is entirely removed by the trim; skipping it")
    return sections


def load_sections(project: Project) -> list[Section]:
    """The project's sections; none when sections.json does not exist."""
    path = project.paths.sections_json
    if not path.exists():
        return []
    timeline = project.require_timeline(f"Run {project.hint('trim')} before defining sections")
    return parse_sections(read_document(path), timeline)


def require_sections(project: Project) -> list[Section]:
    """The project's sections, for commands that cannot run without them."""
    project.require_file(project.paths.sections_json, FILE)
    return load_sections(project)


def section_warnings(project: Project, sections: list[Section]) -> list[str]:
    """Advisory checks: short sections and starts far from any transcript line."""
    warnings = [
        f"section {index} ({section.title}) is shorter than 10 s"
        for index, section in enumerate(sections, 1)
        if section.duration < 10
    ]
    # Without a transcript there is nothing to compare; an empty one matches no start.
    if project.paths.transcript_json.exists():
        transcript = load_transcript(project)
        line_starts = [
            line.output_start for line in lines_to_output(transcript.lines, project.timeline)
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
