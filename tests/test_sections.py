from __future__ import annotations

import pytest

from helpers import (
    plan_with_timeline,
    word_lines,
    write_project_config,
    write_sections,
    write_transcript,
)
from vided import cli, trimmer
from vided.errors import ValidationError
from vided.project import Project
from vided.documents import read_document, write_json
from vided.sections import Section, format_sections, load_sections, section_warnings
from vided.trim_timeline import (
    TrimSegment,
    TrimTimeline,
    timeline_fingerprint,
)


@pytest.fixture
def section_project(tmp_path):
    timeline = TrimTimeline((TrimSegment(0, 120),))
    write_project_config(tmp_path, trim_timeline=timeline)
    write_sections(
        tmp_path,
        [
            {"title": "Introduction", "start": "00:00:00.0"},
            {"title": "Token setup", "start": 102.0},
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
        ("timeline", "source", "timeline"),
        ("sections", [], "non-empty"),
        ("sections", [{"title": "", "start": 0}], "title"),
        ("sections", [{"title": "  ", "start": 0}], "title"),
        ("sections", [{"title": "a\nb", "start": 0}], "title"),
        ("sections", [{"title": "a\r", "start": 0}], "title"),
        ("sections", [{"title": "Intro", "start": 1}], "first section"),
        (
            "sections",
            [{"title": "Intro", "start": 0}, {"title": "Next", "start": 0}],
            "strictly increase",
        ),
        (
            "sections",
            [
                {"title": "Intro", "start": 0},
                {"title": "Next", "start": 20},
                {"title": "Last", "start": 10},
            ],
            "strictly increase",
        ),
        (
            "sections",
            [{"title": "Intro", "start": 0}, {"title": "Next", "start": 120}],
            "less than",
        ),
        ("sections", [{"title": "Intro", "start": -1}], "non-negative"),
        ("sections", [{"title": "Intro", "start": 0, "end": 10}], "unknown fields: end"),
        ("trim_timeline", "old", "against work/transcript.md"),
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
    # Source 10 maps to output 0; source 30 maps to output 10 at 2x.
    timeline = TrimTimeline((TrimSegment(10, 50, speed=2), TrimSegment(50, 60, mute_audio=True)))
    write_project_config(section_project, trim_timeline=timeline)
    path = section_project / "sections.json"
    document = read_document(path)
    document["trim_timeline"] = timeline_fingerprint(timeline)
    document["sections"] = [
        {"title": "Intro", "start": 0},
        {"title": "Aligned", "start": 10.5},
        {"title": "Off line", "start": 19.9},
        {"title": "Muted", "start": 20.5},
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
    document["trim_timeline"] = timeline_fingerprint(timeline)
    document["sections"] = [
        {"title": "Retained after removed first word", "start": 0},
        {"title": "After cut and mute", "start": 4},
        {"title": "Not a line start", "start": 10},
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
    assert "[00:00:00.0] Hello there" in markdown
    assert "[00:00:04.0] Resume now." in markdown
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
    document = read_document(section_project / "sections.json")
    document["trim_timeline"] = "stale"
    write_json(section_project / "sections.json", document)
    assert cli.main(["sections", str(section_project)]) == 1
    assert "Review the sections" in capsys.readouterr().err


def test_trim_warns_until_sections_match_new_timeline(basic_project, media_commands, capsys):
    media_commands.probe(duration=120)
    plan = plan_with_timeline(basic_project.root, TrimSegment(0, 120))
    path = basic_project.paths.sections_json
    write_json(path, {"trim_timeline": "old"})
    trimmer.run_trim_plan(plan)
    warning = capsys.readouterr().err
    current = timeline_fingerprint(plan.timeline)
    assert f'set trim_timeline to "{current}"' in warning
    write_json(path, {"trim_timeline": current})
    trimmer.run_trim_plan(plan, overwrite=True)
    assert "warning" not in capsys.readouterr().err
