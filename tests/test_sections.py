from __future__ import annotations

import pytest

from helpers import (
    word_lines,
    write_project_config,
    write_sections,
    write_transcript,
)
from vided import cli
from vided.documents import read_document, write_json
from vided.errors import ValidationError
from vided.project import Project
from vided.sections import Section, format_sections, load_sections, section_warnings
from vided.trim_timeline import (
    TrimSegment,
    TrimTimeline,
)


@pytest.fixture
def section_project(tmp_path):
    timeline = TrimTimeline((TrimSegment(0, 120),))
    write_project_config(tmp_path, trim_timeline=timeline)
    write_sections(
        tmp_path,
        [
            {"title": "Introduction", "source_start": "00:00:00.0"},
            {"title": "Token setup", "source_start": 102.0},
        ],
    )
    return tmp_path


def test_load_sections_derives_touching_ends(section_project):
    assert load_sections(Project.load(section_project)) == [
        Section("Introduction", 0, 102),
        Section("Token setup", 102, 120),
    ]


@pytest.mark.parametrize(
    "field,value,match",
    [
        ("schema_version", 2, "schema_version"),
        ("schema_version", True, "schema_version"),
        ("times", "output", "times must be"),
        ("sections", [], "non-empty"),
        ("sections", [{"title": "", "source_start": 0}], "title"),
        ("sections", [{"title": "  ", "source_start": 0}], "title"),
        ("sections", [{"title": "a\nb", "source_start": 0}], "title"),
        ("sections", [{"title": "a\r", "source_start": 0}], "title"),
        ("sections", [{"title": "Intro", "source_start": 1}], "first section"),
        (
            "sections",
            [{"title": "Intro", "source_start": 0}, {"title": "Next", "source_start": 0}],
            "strictly increase",
        ),
        (
            "sections",
            [
                {"title": "Intro", "source_start": 0},
                {"title": "Next", "source_start": 20},
                {"title": "Last", "source_start": 10},
            ],
            "strictly increase",
        ),
        ("sections", [{"title": "Intro", "source_start": -1}], "non-negative"),
        ("sections", [{"title": "Intro", "source_start": 0, "end": 10}], "unknown fields: end"),
    ],
)
def test_validation(section_project, field, value, match):
    path = section_project / "sections.json"
    document = read_document(path)
    document[field] = value
    write_json(path, document)
    with pytest.raises(ValidationError, match=match):
        load_sections(Project.load(section_project))


def test_warnings_use_audible_projected_line_starts(section_project):
    # Source 10 maps to output 0; source 30 maps to output 10 at 2x; source 50.5 to 20.5.
    timeline = TrimTimeline((TrimSegment(10, 50, speed=2), TrimSegment(50, 60, mute_audio=True)))
    write_project_config(section_project, trim_timeline=timeline)
    path = section_project / "sections.json"
    document = read_document(path)
    document["sections"] = [
        {"title": "Intro", "source_start": 0},
        {"title": "Aligned", "source_start": 31},
        {"title": "Off line", "source_start": 49.8},
        {"title": "Muted", "source_start": 50.5},
    ]
    write_json(path, document)
    write_transcript(section_project, word_lines(5, 10, 30, 50.5))
    project = Project.load(section_project)
    sections = load_sections(project)
    assert len(sections) == 4
    warnings = "\n".join(section_warnings(project, sections))
    assert "section 1" not in warnings
    assert "section 2 (Aligned) is shorter than 10 s" in warnings
    assert "section 2 start" not in warnings
    assert "section 3 start is more than 0.5 s" in warnings
    assert "section 4 start is more than 0.5 s" in warnings


def test_section_warnings_follow_split_multiword_markdown(section_project):
    from vided import transcribe as t

    timeline = TrimTimeline(
        (TrimSegment(1, 3), TrimSegment(4, 6, mute_audio=True), TrimSegment(7, 30))
    )
    write_project_config(section_project, trim_timeline=timeline)
    document = read_document(section_project / "sections.json")
    document["sections"] = [
        {"title": "Retained after removed first word", "source_start": 0},
        {"title": "After cut and mute", "source_start": 7},
        {"title": "Not a line start", "source_start": 13},
    ]
    write_json(section_project / "sections.json", document)
    words = [
        t.Word(text, start)
        for text, start in [
            ("Removed", 0),
            ("Hello", 1),
            ("there", 2),
            ("cut", 3),
            ("muted", 4),
            ("Resume", 7),
            ("now.", 8),
        ]
    ]
    lines = [t.TranscriptLine("s1", "c1", 0, "original sentence", words)]
    write_transcript(section_project, lines, source_duration=30)
    markdown = t.transcript_markdown(t.Transcript(lines, 30), timeline=timeline)
    assert "[source 00:00:01.0 | output 00:00:00.0] Hello there" in markdown
    assert "[source 00:00:07.0 | output 00:00:04.0] Resume now." in markdown
    project = Project.load(section_project)
    warnings = "\n".join(section_warnings(project, load_sections(project)))
    assert "section 1 start" not in warnings
    assert "section 2 start" not in warnings
    assert "section 3 start is more than 0.5 s" in warnings


def test_empty_transcript_warns_for_every_start(section_project):
    write_transcript(section_project, [])
    project = Project.load(section_project)
    warnings = section_warnings(project, load_sections(project))
    assert sum("more than 0.5 s" in warning for warning in warnings) == 2


@pytest.mark.parametrize(
    "duration,expected",
    [
        (3599.9, "00:00 Intro\n01:42 Tokens"),
        (3600, "0:00:00 Intro\n0:01:42 Tokens"),
        (7200, "0:00:00 Intro\n1:01:42 Tokens"),
    ],
)
def test_youtube_format(duration, expected):
    start = 3702.9 if duration == 7200 else 102.9
    assert (
        format_sections(
            [Section("Intro", 0, start), Section("Tokens", start, duration)], format="youtube"
        )
        == expected
    )


def test_cli_formats_and_validation(section_project, capsys):
    assert cli.main(["sections", str(section_project)]) == 0
    output = capsys.readouterr().out
    assert "#\tStart\tEnd\tDuration\tTitle" in output
    assert "2\t102.000\t120.000\t18.000\tToken setup" in output
    assert cli.main(["sections", str(section_project), "--format", "youtube"]) == 0
    assert capsys.readouterr().out == "00:00 Introduction\n01:42 Token setup\n"


def test_sections_follow_source_moments_across_retrims(section_project, capsys):
    write_sections(
        section_project,
        [
            {"title": "Intro", "source_start": 0},
            {"title": "Removed", "source_start": 30},
            {"title": "Setup", "source_start": 50},
        ],
    )
    assert load_sections(Project.load(section_project)) == [
        Section("Intro", 0, 30),
        Section("Removed", 30, 50),
        Section("Setup", 50, 120),
    ]
    # A re-trim that removes source 30-60 and speeds up the rest: Setup's start moves to the
    # next kept moment, and the fully removed section is skipped rather than failing.
    retrim = TrimTimeline((TrimSegment(10, 30), TrimSegment(60, 120, speed=2)))
    write_project_config(section_project, trim_timeline=retrim)
    capsys.readouterr()
    assert load_sections(Project.load(section_project)) == [
        Section("Intro", 0, 20),
        Section("Setup", 20, 50),
    ]
    assert "section 2 (Removed) is entirely removed by the trim" in capsys.readouterr().err
