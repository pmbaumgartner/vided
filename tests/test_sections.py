from __future__ import annotations

import pytest

from helpers import write_sections
from vided import cli
from vided.errors import ValidationError
from vided.project import project_paths, read_json, write_json
from vided.sections import Section, format_sections, load_sections
from vided.trim_timeline import (
    project_timeline,
    TrimSegment,
    build_trim_timeline,
    timeline_fingerprint,
)


@pytest.fixture
def section_project(tmp_path):
    timeline = build_trim_timeline([TrimSegment(0, 120)])
    write_json(tmp_path / "project.json", {"trim_timeline": timeline})
    write_sections(
        tmp_path,
        [
            {"title": "Introduction", "start": "00:00:00.0"},
            {"title": "Token setup", "start": 102.0},
        ],
    )
    return tmp_path


def test_load_sections_derives_touching_ends(section_project, capsys):
    assert load_sections(section_project) == [
        Section("Introduction", 0, 102),
        Section("Token setup", 102, 120),
    ]
    assert capsys.readouterr().err == ""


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
        ("sections", [{"title": "Intro", "start": 0, "end": 10}], "only title and start"),
        ("trim_timeline", "old", "new work/transcript.md"),
    ],
)
def test_validation(section_project, field, value, match):
    path = section_project / "sections.json"
    document = read_json(path)
    document[field] = value
    write_json(path, document)
    with pytest.raises(ValidationError, match=match):
        load_sections(section_project)


def test_first_failure_is_reported_before_stale_fingerprint(section_project):
    path = section_project / "sections.json"
    document = read_json(path)
    document["sections"][0]["title"] = ""
    document["trim_timeline"] = "stale"
    write_json(path, document)
    with pytest.raises(ValidationError, match="title"):
        load_sections(section_project)


def test_warnings_use_audible_projected_line_starts(section_project, capsys):
    # Source 10 maps to output 0; source 30 maps to output 10 at 2x.
    timeline = build_trim_timeline(
        [TrimSegment(10, 50, speed=2), TrimSegment(50, 60, mute_audio=True)]
    )
    write_json(section_project / "project.json", {"trim_timeline": timeline})
    path = section_project / "sections.json"
    document = read_json(path)
    document["trim_timeline"] = timeline_fingerprint(timeline)
    document["sections"] = [
        {"title": "Intro", "start": 0},
        {"title": "Aligned", "start": 10.5},
        {"title": "Off line", "start": 19.9},
        {"title": "Muted", "start": 20.5},
    ]
    write_json(path, document)
    p = project_paths(section_project)
    write_json(
        p.transcript_json,
        {
            "segments": [
                {
                    "id": str(t),
                    "chunk": "c1",
                    "text": "Word",
                    "source_start": t,
                    "words": [{"text": "Word", "start": t}],
                }
                for t in [5, 10, 30, 50.5]
            ]
        },
    )
    assert len(load_sections(section_project)) == 4
    warnings = capsys.readouterr().err
    assert "section 1" not in warnings
    assert "section 2 (Aligned) is shorter than 10 s" in warnings
    assert "section 2 start" not in warnings
    assert "section 3 start is more than 0.5 s" in warnings
    assert "section 4 start is more than 0.5 s" in warnings


def test_section_warnings_follow_split_multiword_markdown(section_project, capsys):
    from dataclasses import asdict

    from vided import transcribe as t

    timeline = build_trim_timeline(
        [TrimSegment(1, 3), TrimSegment(4, 6, mute_audio=True), TrimSegment(7, 30)]
    )
    write_json(section_project / "project.json", {"trim_timeline": timeline})
    document = read_json(section_project / "sections.json")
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
    segments = [t.Segment("s1", "c1", 0, "original sentence", words)]
    write_json(
        project_paths(section_project).transcript_json,
        {"segments": [asdict(segment) for segment in segments]},
    )
    markdown = t.transcript_markdown(
        segments, source_duration=30, timeline=project_timeline({"trim_timeline": timeline})
    )
    assert "[00:00:00.0] Hello there" in markdown
    assert "[00:00:04.0] Resume now." in markdown
    load_sections(section_project)
    warnings = capsys.readouterr().err
    assert "section 1 start" not in warnings
    assert "section 2 start" not in warnings
    assert "section 3 start is more than 0.5 s" in warnings


def test_empty_transcript_warns_for_every_start(section_project, capsys):
    write_json(project_paths(section_project).transcript_json, {"segments": []})
    load_sections(section_project)
    assert capsys.readouterr().err.count("more than 0.5 s") == 2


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
    document = read_json(section_project / "sections.json")
    document["trim_timeline"] = "stale"
    write_json(section_project / "sections.json", document)
    assert cli.main(["sections", str(section_project)]) == 1
    assert "Review the sections" in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["full", "dry-run", "sample"])
def test_trim_stale_warning_only_after_full_trim(basic_project, monkeypatch, capsys, mode):
    from helpers import capture_media_commands, patch_probe_media, stub_trim_segments
    from vided import trimmer

    root = basic_project.root
    patch_probe_media(monkeypatch, trimmer, duration=120)
    stub_trim_segments(monkeypatch, TrimSegment(0, 120))
    capture_media_commands(monkeypatch, trimmer)
    plan = trimmer.plan_trim(root)
    path = project_paths(root).sections_json
    write_json(path, {"trim_timeline": "old"})
    trimmer.run_trim_plan(
        plan, dry_run=mode == "dry-run", sample_duration=5 if mode == "sample" else None
    )
    warning = capsys.readouterr().err
    assert ("Review the sections against the new work/transcript.md" in warning) == (mode == "full")
    if mode == "full":
        write_json(path, {"trim_timeline": timeline_fingerprint(plan.timeline.as_dict())})
        trimmer.run_trim_plan(plan, overwrite=True)
        assert "Warning" not in capsys.readouterr().err
