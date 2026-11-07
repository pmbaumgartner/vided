"""Local, optional ASR; persisted words always use original-source time."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from importlib.metadata import version
import math
from pathlib import Path
import sys
import time
from typing import Any, Literal, Protocol

from .config import VadSettings
from .documents import check_fields, read_document, validate_envelope, write_json
from .errors import ExternalToolError, ValidationError, already_exists
from .project import Project
from .time_ranges import TimeRange
from .trim_timeline import TrimTimeline, timeline_fingerprint
from .vad import (
    VAD_CHUNK_SAMPLES,
    VAD_SAMPLE_RATE,
    SileroOnnxVadModel,
    extract_vad_audio,
    ranges_from_speech_probabilities,
    read_wav_16k_mono_float32,
    speech_probabilities,
)

MODEL_NAME = "nemo-parakeet-tdt-0.6b-v3"
QUANTIZATION = "int8"
TranscribeProfile = Literal["fast", "low-memory"]
PROFILE_CAPS = {"fast": 60, "low-memory": 20}
FRAME_SECONDS = VAD_CHUNK_SAMPLES / VAD_SAMPLE_RATE


class AsrChunkModel(Protocol):
    def recognize(self, waveform: Any, *, sample_rate: Literal[16000] = 16000) -> Any: ...


@dataclass(frozen=True)
class AsrChunk:
    id: str
    source_start: float
    source_end: float
    split: str


@dataclass
class Word:
    text: str
    start: float


@dataclass
class TranscriptLine:
    """One recognized sentence or phrase, in source time."""

    id: str
    chunk: str
    source_start: float
    text: str
    words: list[Word]


@dataclass(frozen=True)
class Transcript:
    """A parsed transcript.json: authoritative source-time lines."""

    lines: list[TranscriptLine]
    source_duration: float


@dataclass(frozen=True)
class TranscriptResult:
    json_path: Path
    markdown_path: Path
    audio_duration: float
    elapsed: float


def plan_chunks(
    ranges: list[TimeRange], probabilities: list[float], *, max_chunk_seconds: float
) -> list[AsrChunk]:
    """Merge nearby speech, splitting oversized spans near a low-probability frame."""
    merged: list[TimeRange] = []
    for span in ranges:
        if merged and (
            span.start <= merged[-1].end
            or (
                span.start - merged[-1].end < 0.5
                and span.end - merged[-1].start <= max_chunk_seconds
            )
        ):
            merged[-1] = TimeRange(merged[-1].start, max(span.end, merged[-1].end))
        else:
            merged.append(span)
    chunks: list[AsrChunk] = []
    for span in merged:
        start = span.start
        while span.end - start > max_chunk_seconds:
            limit = start + max_chunk_seconds
            first = math.ceil((start + max_chunk_seconds / 2) / FRAME_SECONDS)
            last = min(len(probabilities), math.floor(limit / FRAME_SECONDS) + 1)
            candidates = range(first, last)
            index = min(candidates, key=lambda i: probabilities[i], default=None)
            pause = index is not None and probabilities[index] < 0.5
            end = index * FRAME_SECONDS if pause and index is not None else limit
            chunks.append(
                AsrChunk(f"c{len(chunks) + 1:04d}", start, end, "pause" if pause else "hard")
            )
            start = end
        if span.end > start:
            chunks.append(AsrChunk(f"c{len(chunks) + 1:04d}", start, span.end, "none"))
    return chunks


def tokens_to_words(tokens: list[str], timestamps: list[float], chunk_start: float) -> list[Word]:
    words: list[Word] = []
    for token, timestamp in zip(tokens, timestamps, strict=True):
        if not token:
            continue
        if not words or token.startswith(" "):
            words.append(Word(token.lstrip(), chunk_start + timestamp))
        else:
            words[-1].text += token
    return [word for word in words if word.text]


def words_to_lines(words: list[Word], chunk: str, *, offset: int = 0) -> list[TranscriptLine]:
    lines: list[TranscriptLine] = []
    for word in words:
        previous = lines[-1] if lines else None
        if (
            previous is None
            or previous.text.endswith((".", "?", "!"))
            or word.start - previous.words[-1].start > 1.0
            or word.start - previous.source_start >= 30
        ):
            line_id = f"s{offset + len(lines) + 1:04d}"
            lines.append(TranscriptLine(line_id, chunk, word.start, word.text, [word]))
        else:
            previous.words.append(word)
            previous.text += " " + word.text
    return lines


def recognize_chunks(
    samples: Any, chunks: list[AsrChunk], *, model: AsrChunkModel | None = None
) -> list[TranscriptLine]:
    """The only ASR model boundary, replaceable with a fake for unit tests."""
    if model is None:
        try:
            import onnx_asr
        except ImportError as exc:
            raise ExternalToolError(
                "Transcription requires the optional extra. Install/run with "
                "uvx --from 'vided[transcribe]' vided transcribe PROJECT"
            ) from exc
        print(
            "Downloading model on first use (large download; cached for offline use).",
            file=sys.stderr,
        )
        model = onnx_asr.load_model(
            MODEL_NAME, quantization=QUANTIZATION, providers=["CPUExecutionProvider"]
        ).with_timestamps()
    lines: list[TranscriptLine] = []
    for i, chunk in enumerate(chunks, 1):
        print(f"chunk {i}/{len(chunks)}", file=sys.stderr)
        waveform = samples[
            round(chunk.source_start * VAD_SAMPLE_RATE) : round(chunk.source_end * VAD_SAMPLE_RATE)
        ]
        result = model.recognize(waveform, sample_rate=16000)
        words = tokens_to_words(result.tokens or [], result.timestamps or [], chunk.source_start)
        lines.extend(words_to_lines(words, chunk.id, offset=len(lines)))
    return lines


def _timestamp(seconds: float) -> str:
    tenths = round(seconds * 10)
    hours, remainder = divmod(tenths, 36000)
    minutes, remainder = divmod(remainder, 600)
    return f"{hours:02d}:{minutes:02d}:{remainder / 10:04.1f}"


@dataclass
class ProjectedLine:
    words: list[Word]
    source_starts: list[float]

    @property
    def start(self) -> float:
        return self.words[0].start

    @property
    def text(self) -> str:
        return " ".join(word.text for word in self.words)


def parse_transcript(data: Any) -> Transcript:
    """Validate transcript.json, the authoritative source words; never derived Markdown."""
    document = validate_envelope(data, "transcript.json", "source", _TRANSCRIPT_FIELDS)
    duration = _number(document.get("source_duration"), "transcript.json source_duration")
    raw_lines = document.get("lines")
    if not isinstance(raw_lines, list):
        raise ValidationError("transcript.json lines must be a list")
    return Transcript([_parse_line(raw, i) for i, raw in enumerate(raw_lines, 1)], duration)


def load_transcript(project: Project) -> Transcript | None:
    path = project.paths.transcript_json
    return parse_transcript(read_document(path)) if path.exists() else None


_TRANSCRIPT_FIELDS = {
    "source_path",
    "source_duration",
    "model",
    "onnx_asr_version",
    "quantization",
    "chunking",
    "chunks",
    "lines",
}


def _parse_line(raw: Any, index: int) -> TranscriptLine:
    context = f"transcript.json line {index}"
    check_fields(raw, {"id", "chunk", "source_start", "text", "words"}, context)
    texts = [raw.get(name) for name in ("id", "chunk", "text")]
    words = raw.get("words")
    if not all(isinstance(text, str) for text in texts) or not isinstance(words, list):
        raise ValidationError(f"{context} needs string id, chunk and text, and a words list")
    line_id, chunk, text = texts
    start = _number(raw.get("source_start"), f"{context} source_start")
    return TranscriptLine(
        line_id,
        chunk,
        start,
        text,
        [_parse_word(word, f"{context} word {i}") for i, word in enumerate(words, 1)],
    )


def _parse_word(raw: Any, context: str) -> Word:
    check_fields(raw, {"text", "start"}, context)
    if not isinstance(raw.get("text"), str):
        raise ValidationError(f"{context} text must be a string")
    return Word(raw["text"], _number(raw.get("start"), f"{context} start"))


def _number(value: Any, context: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValidationError(f"{context} must be a non-negative number")
    return float(value)


def project_transcript(
    lines: list[TranscriptLine], timeline: TrimTimeline | None
) -> list[ProjectedLine]:
    """Project audible word starts without inferring speech ends.

    Preserve source sentence/chunk boundaries and split at omitted words or cut/muted
    source intervals, even if those intervals contain no word starts. Contiguous
    audible speed changes do not split a line. Source words are never modified.
    """
    projected: list[ProjectedLine] = []
    for source_line in lines:
        line: ProjectedLine | None = None
        previous_span = None
        for word in source_line.words:
            span = timeline.containing_source_span(word.start) if timeline is not None else None
            if timeline is not None and (span is None or span.mute_audio):
                line = None
                continue
            interrupted = False
            if (
                timeline is not None
                and span is not None
                and previous_span is not None
                and span != previous_span
            ):
                between = timeline.spans[previous_span.index : span.index + 1]
                interrupted = any(s.mute_audio for s in between) or any(
                    left.source_end < right.source_start
                    for left, right in zip(between, between[1:])
                )
            start = (
                span.output_start + (word.start - span.source_start) / span.speed
                if span is not None
                else word.start
            )
            if line is None or interrupted:
                line = ProjectedLine([], [])
                projected.append(line)
            line.words.append(Word(word.text, start))
            line.source_starts.append(word.start)
            previous_span = span
    return projected


def transcript_markdown(transcript: Transcript, *, timeline: TrimTimeline | None) -> str:
    projected = project_transcript(transcript.lines, timeline)
    omitted = sum(len(line.words) for line in transcript.lines) - sum(
        len(line.words) for line in projected
    )
    lines: list[str] = []
    previous: ProjectedLine | None = None
    for line in projected:
        if previous is not None:
            gap = line.source_starts[0] - previous.source_starts[-1]
            if gap >= 3:
                lines.append(f"(source gap: {gap:g} s between word starts)")
        lines.append(f"[{_timestamp(line.start)}] {line.text}")
        previous = line
    duration = timeline.output_duration if timeline else transcript.source_duration
    fingerprint = timeline_fingerprint(timeline) if timeline is not None else "none"
    header = [
        "# Transcript",
        "",
        f"Timeline: {'trimmed output' if timeline is not None else 'source (no trim)'}",
        f"Duration: {duration:.1f} s",
        f"Trim timeline: {fingerprint}",
        f"Model: {MODEL_NAME} (int8)",
        "Times are approximate (±0.2 s).",
        f"Left-out words: {omitted}",
        "",
    ]
    return "\n".join(header + lines) + "\n"


def refresh_transcript_markdown(project: Project) -> None:
    """Re-project persisted source-time lines without loading or running ASR."""
    transcript = load_transcript(project)
    if transcript is None:
        return
    markdown = transcript_markdown(transcript, timeline=project.timeline)
    project.paths.transcript_md.write_text(markdown, encoding="utf-8")


def transcribe_project(
    project: Project, *, profile: TranscribeProfile = "fast", overwrite: bool = False
) -> TranscriptResult:
    started = time.monotonic()
    p = project.paths
    json_path, md_path = p.transcript_json, p.transcript_md
    if not overwrite:
        for destination in (json_path, md_path):
            if destination.exists():
                raise already_exists("Transcript", destination)
    cap = PROFILE_CAPS[profile]
    audio = extract_vad_audio(p.original, p.transcribe_wav)
    samples = read_wav_16k_mono_float32(audio)
    duration = len(samples) / VAD_SAMPLE_RATE
    vad = SileroOnnxVadModel()
    probabilities = speech_probabilities(samples, vad)
    ranges = ranges_from_speech_probabilities(
        probabilities,
        sample_count=len(samples),
        settings=VadSettings(threshold=0.5, min_silence_ms=150, speech_pad_ms=100),
    )
    chunks = plan_chunks(ranges, probabilities, max_chunk_seconds=cap)
    transcript = Transcript(recognize_chunks(samples, chunks), duration)
    write_json(
        json_path,
        {
            "schema_version": 1,
            "timeline": "source",
            "source_path": str(p.original.relative_to(p.root)),
            "source_duration": duration,
            "model": MODEL_NAME,
            "onnx_asr_version": version("onnx-asr"),
            "quantization": QUANTIZATION,
            "chunking": {"profile": profile, "max_chunk_seconds": cap},
            "chunks": [asdict(chunk) for chunk in chunks],
            "lines": [asdict(line) for line in transcript.lines],
        },
    )
    md_path.write_text(transcript_markdown(transcript, timeline=project.timeline), encoding="utf-8")
    return TranscriptResult(json_path, md_path, duration, time.monotonic() - started)
