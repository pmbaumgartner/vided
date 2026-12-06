from __future__ import annotations

import builtins
from itertools import pairwise
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from vided import transcribe as t
from vided.errors import ExternalToolError
from vided.project import Project
from vided.time_ranges import SourceRange
from vided.trim_timeline import TrimSegment, TrimTimeline


class FakeModel:
    def __init__(self) -> None:
        self.lengths: list[int] = []

    def recognize(self, waveform: Any, *, sample_rate: int = 16000) -> Any:
        assert sample_rate == 16000
        self.lengths.append(len(waveform))
        return SimpleNamespace(
            tokens=[" Hello", ",", " world", "!"], timestamps=[0.08, 0.16, 0.24, 0.32]
        )


def test_chunks_merge_pause_and_hard_split() -> None:
    merged = t.plan_chunks([SourceRange(0, 2), SourceRange(2.4, 4)], [], max_chunk_seconds=20)
    assert [(c.source_start, c.source_end) for c in merged] == [(0, 4)]
    assert (
        len(t.plan_chunks([SourceRange(0, 15), SourceRange(15.2, 22)], [], max_chunk_seconds=20))
        == 2
    )
    probabilities = [0.9] * 2000
    probabilities[500] = 0.1  # 16 seconds: second half of a 20-second window
    chunks = t.plan_chunks([SourceRange(0, 45)], probabilities, max_chunk_seconds=20)
    assert (chunks[0].source_start, chunks[0].source_end) == (0, 16)
    assert all(a.source_end == b.source_start for a, b in pairwise(chunks))
    assert chunks[-1].source_end == 45
    assert all(c.source_end - c.source_start <= 20 for c in chunks)
    # Speech padding can overlap adjacent ranges: do not transcribe audio twice.
    overlapping = t.plan_chunks(
        [SourceRange(0, 15), SourceRange(14.95, 40)], [], max_chunk_seconds=20
    )
    assert [(c.source_start, c.source_end) for c in overlapping] == [(0, 20), (20, 40)]


def test_tokens_words_and_segment_boundaries() -> None:
    words = t.tokens_to_words([" Hel", "lo", " world", "."], [0, 0.08, 0.4, 0.48], 5)
    assert words == [t.Word("Hello", 5), t.Word("world.", 5.4)]
    assert t.tokens_to_words([" First", " ", "second"], [0, 0.4, 0.48], 0) == [
        t.Word("First", 0),
        t.Word("second", 0.4),
    ]
    words = [
        t.Word("Hi.", 0),
        t.Word("Yes?", 0.4),
        t.Word("No!", 0.8),
        t.Word("After", 1.2),
        t.Word("gap", 3),
    ]
    segments = t.words_to_lines(words, "c0001")
    assert [s.text for s in segments[:3]] == ["Hi.", "Yes?", "No!"]
    # Pause and long-span grouping may change; no words or source times may be lost.
    assert [w for s in segments for w in s.words] == words
    continuous = [t.Word("word", i * 0.5) for i in range(62)]
    segments = t.words_to_lines(continuous, "c0001")
    assert [w for s in segments for w in s.words] == continuous
    assert all(s.chunk == "c0001" and s.source_start == s.words[0].source_start for s in segments)


def test_fake_model_offsets_chunks_and_progress(capsys) -> None:
    model = FakeModel()
    chunks = [t.AsrChunk("c0001", 0, 1, "none"), t.AsrChunk("c0002", 2, 3, "none")]
    segments = t.recognize_chunks(np.zeros(48000), chunks, model=model)
    assert model.lengths == [16000, 16000]
    assert len({s.id for s in segments}) == 2
    assert [s.chunk for s in segments] == ["c0001", "c0002"]
    assert [s.source_start for s in segments] == [0.08, 2.08]
    assert [s.text for s in segments] == ["Hello, world!"] * 2
    progress = capsys.readouterr().err
    assert "1/2" in progress and "2/2" in progress


def test_model_load_is_int8_and_uses_timestamps(monkeypatch) -> None:
    import sys

    model = FakeModel()
    calls = []

    def load(name, **kwargs):
        calls.append((name, kwargs))
        return SimpleNamespace(with_timestamps=lambda: model)

    monkeypatch.setitem(sys.modules, "onnx_asr", SimpleNamespace(load_model=load))
    segments = t.recognize_chunks(np.zeros(16000), [t.AsrChunk("c0001", 0, 1, "none")])
    assert len(calls) == 1
    assert calls[0][0] == t.MODEL_NAME
    assert calls[0][1]["quantization"] == "int8"
    assert [(s.source_start, s.text) for s in segments] == [(0.08, "Hello, world!")]
    assert model.lengths == [16000]


def test_missing_extra_has_install_command(monkeypatch) -> None:
    real_import = builtins.__import__

    def missing(name, *args, **kwargs):
        if name == "onnx_asr":
            raise ImportError("no extra")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", missing)
    with pytest.raises(ExternalToolError, match=r"uvx --from 'vided\[transcribe\]'"):
        t.recognize_chunks([], [])


def test_markdown_preserves_projected_content_pause_cut_and_mute() -> None:
    words = [t.Word("Hello.", 1), t.Word("Cut.", 3), t.Word("Muted.", 5), t.Word("Again!", 8)]
    segments = [
        t.TranscriptLine(f"s{i:04d}", "c0001", w.source_start, w.text, [w])
        for i, w in enumerate(words, 1)
    ]
    timeline = TrimTimeline(
        (TrimSegment(0, 2), TrimSegment(4, 6, speed=2, mute_audio=True), TrimSegment(7, 10))
    )
    markdown = t.transcript_markdown(t.Transcript(segments, 10), timeline=timeline)
    assert "and output (the current trim)" in markdown
    assert "Duration: 6.0 s (trimmed)" in markdown
    assert "Left-out words: 2" in markdown
    assert "[source 00:00:01.0 | output 00:00:01.0] Hello." in markdown
    assert "[source 00:00:08.0 | output 00:00:04.0] Again!" in markdown
    assert "Cut." not in markdown and "Muted." not in markdown
    assert "source gap: 7 s between word starts" in markdown
    identity = t.transcript_markdown(t.Transcript(segments, 10), timeline=None)
    assert "output" not in identity
    assert "[source 00:00:08.0] Again!" in identity
    assert "Left-out words: 0" in identity


def _timeline(segments: list[dict[str, Any]]) -> TrimTimeline:
    return TrimTimeline(tuple(TrimSegment(**segment) for segment in segments))


def test_word_first_projection_cut_mute_boundaries_and_speed():
    timeline = {
        "segments": [
            {"source_start": 2, "source_end": 4, "speed": 2},
            {"source_start": 5, "source_end": 6, "mute_audio": True},
            {"source_start": 6, "source_end": 10},
        ]
    }
    words = [
        t.Word(text, start)
        for text, start in [
            ("Removed", 1),
            ("Keep", 2),
            ("this", 3),
            ("cut", 4),
            ("muted", 5),
            ("Resume", 6),
            ("now.", 7),
            ("end", 10),
        ]
    ]
    segments = [t.TranscriptLine("s1", "c1", 1, "stale full sentence", words)]
    lines = t.lines_to_output(segments, _timeline(timeline["segments"]))
    assert [(line.output_start, line.text) for line in lines] == [
        (0, "Keep this"),
        (2, "Resume now."),
    ]
    assert [word.output_start for line in lines for word in line.words] == [0, 0.5, 2, 3]
    markdown = t.transcript_markdown(
        t.Transcript(segments, 11), timeline=_timeline(timeline["segments"])
    )
    assert "[source 00:00:02.0 | output 00:00:00.0] Keep this" in markdown
    assert "[source 00:00:06.0 | output 00:00:02.0] Resume now." in markdown
    assert "Left-out words: 4" in markdown
    assert "stale full sentence" not in markdown
    assert [word.source_start for word in words] == [1, 2, 3, 4, 5, 6, 7, 10]


@pytest.mark.parametrize("middle", [[], [{"source_start": 3, "source_end": 5, "mute_audio": True}]])
def test_wordless_removed_or_muted_span_splits_line(middle):
    timeline = _timeline(
        [
            {"source_start": 0, "source_end": 3},
            *middle,
            {"source_start": 5, "source_end": 8},
        ]
    )
    segment = t.TranscriptLine(
        "s1", "c1", 1, "Before after", [t.Word("Before", 1), t.Word("after", 6)]
    )
    lines = t.lines_to_output([segment], timeline)
    assert [line.text for line in lines] == ["Before", "after"]


@pytest.mark.parametrize("identity", [None, [{"source_start": 0, "source_end": 4}]])
def test_identity_projection_preserves_multiword_lines(identity):
    segments = t.words_to_lines(
        [t.Word("Hello", 1), t.Word("world.", 2), t.Word("Again!", 3)], "c1"
    )
    timeline = _timeline(identity) if identity is not None else None
    lines = t.lines_to_output(segments, timeline)
    assert [(line.output_start, line.text) for line in lines] == [
        (1, "Hello world."),
        (3, "Again!"),
    ]


def test_contiguous_speed_change_keeps_sentence_and_projects_each_word():
    timeline = _timeline(
        [
            {"source_start": 0, "source_end": 2},
            {"source_start": 2, "source_end": 4, "speed": 2},
        ]
    )
    segments = t.words_to_lines([t.Word("One", 1), t.Word("two", 2), t.Word("three.", 3)], "c1")
    lines = t.lines_to_output(segments, timeline)
    assert [line.text for line in lines] == ["One two three."]
    assert [word.output_start for word in lines[0].words] == [1, 2, 2.5]
    assert [word.source_start for word in lines[0].words] == [1, 2, 3]


def test_cut_middle_word_splits_sentence_without_claiming_output_pause():
    segments = t.words_to_lines([t.Word("One", 1), t.Word("two", 2), t.Word("three.", 3)], "c1")
    markdown = t.transcript_markdown(
        t.Transcript(segments, 4),
        timeline=_timeline(
            [
                {"source_start": 0, "source_end": 1.5},
                {"source_start": 2.5, "source_end": 4},
            ]
        ),
    )
    assert markdown.endswith(
        "[source 00:00:01.0 | output 00:00:01.0] One\n[source 00:00:03.0 | output 00:00:02.0] three.\n"
    )
    assert "Left-out words: 1" in markdown


@pytest.mark.parametrize("destination", ["transcript_json", "transcript_md"])
def test_existing_transcript_rejected_before_expensive_work(
    basic_project, monkeypatch, destination
):
    p = basic_project.paths
    existing = getattr(p, destination)
    contents = b"existing transcript\n"
    existing.write_bytes(contents)

    def unexpected_work(*args, **kwargs):
        pytest.fail("Existing transcript must be rejected before extraction or model work")

    monkeypatch.setattr(t, "extract_vad_audio", unexpected_work)
    monkeypatch.setattr(t, "SileroOnnxVadModel", unexpected_work)
    monkeypatch.setattr(t, "recognize_chunks", unexpected_work)

    with pytest.raises(FileExistsError, match="--overwrite"):
        t.transcribe_project(Project.load(basic_project.root))

    assert existing.read_bytes() == contents
    other = p.transcript_md if destination == "transcript_json" else p.transcript_json
    assert not other.exists()
