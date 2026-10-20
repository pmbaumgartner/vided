"""Local, optional ASR; persisted words always use original-source time."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from importlib.metadata import version
import math
from pathlib import Path
import sys
import time
from typing import Any, Literal, Protocol

from .errors import ProjectError
from .project import load_project, project_paths, read_json, write_json
from .time_ranges import TimeRange
from .trim_timeline import (
    TrimTimeline,
    parse_trim_timeline,
    timeline_fingerprint,
)
from .vad import (
    VAD_CHUNK_SAMPLES,
    VAD_SAMPLE_RATE,
    SileroOnnxVadModel,
    VadSettings,
    default_onnx_model_path,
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
class Segment:
    id: str
    chunk: str
    source_start: float
    text: str
    words: list[Word]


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


def words_to_segments(words: list[Word], chunk: str, *, offset: int = 0) -> list[Segment]:
    segments: list[Segment] = []
    for word in words:
        previous = segments[-1] if segments else None
        if (
            previous is None
            or previous.text.endswith((".", "?", "!"))
            or word.start - previous.words[-1].start > 1.0
            or word.start - previous.source_start >= 30
        ):
            segments.append(
                Segment(f"s{offset + len(segments) + 1:04d}", chunk, word.start, word.text, [word])
            )
        else:
            previous.words.append(word)
            previous.text += " " + word.text
    return segments


def recognize_chunks(
    samples: Any, chunks: list[AsrChunk], *, model: AsrChunkModel | None = None
) -> list[Segment]:
    """The only ASR model boundary, replaceable with a fake for unit tests."""
    if model is None:
        try:
            import onnx_asr
        except ImportError as exc:
            raise ProjectError(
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
    segments: list[Segment] = []
    for i, chunk in enumerate(chunks, 1):
        print(f"chunk {i}/{len(chunks)}", file=sys.stderr)
        waveform = samples[
            round(chunk.source_start * VAD_SAMPLE_RATE) : round(chunk.source_end * VAD_SAMPLE_RATE)
        ]
        result = model.recognize(waveform, sample_rate=16000)
        words = tokens_to_words(result.tokens or [], result.timestamps or [], chunk.source_start)
        segments.extend(words_to_segments(words, chunk.id, offset=len(segments)))
    return segments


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


def source_segments(data: dict[str, Any]) -> list[Segment]:
    """Decode authoritative source words, never derived Markdown."""
    return [
        Segment(
            id=line["id"],
            chunk=line["chunk"],
            source_start=line["source_start"],
            text=line["text"],
            words=[Word(**word) for word in line["words"]],
        )
        for line in data["segments"]
    ]


def project_transcript(
    segments: list[Segment], timeline: TrimTimeline | None
) -> tuple[list[ProjectedLine], int]:
    """Project audible word starts without inferring speech ends.

    Preserve source sentence/chunk boundaries and split at omitted words or cut/muted
    source intervals, even if those intervals contain no word starts. Contiguous
    audible speed changes do not split a line. The count is excluded words, not
    excluded sentences or discontinuities; source words are never modified.
    """
    lines: list[ProjectedLine] = []
    omitted = 0
    for segment in segments:
        line: ProjectedLine | None = None
        previous_span = None
        for word in segment.words:
            span = timeline.containing_source_span(word.start) if timeline is not None else None
            if timeline is not None and (span is None or span.mute_audio):
                omitted += 1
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
                lines.append(line)
            line.words.append(Word(word.text, start))
            line.source_starts.append(word.start)
            previous_span = span
    return lines, omitted


def transcript_markdown(
    segments: list[Segment], *, source_duration: float, trim_timeline: dict[str, Any] | None
) -> str:
    timeline = (
        parse_trim_timeline(trim_timeline.get("segments")) if trim_timeline is not None else None
    )
    projected, omitted = project_transcript(segments, timeline)
    lines: list[str] = []
    previous: ProjectedLine | None = None
    for line in projected:
        if previous is not None:
            gap = line.source_starts[0] - previous.source_starts[-1]
            if gap >= 3:
                lines.append(f"(source gap: {gap:g} s between word starts)")
        lines.append(f"[{_timestamp(line.start)}] {line.text}")
        previous = line
    duration = timeline.output_duration if timeline else source_duration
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


def refresh_transcript_markdown(project: Path) -> None:
    """Re-project persisted source-time segments without loading or running ASR."""
    p = project_paths(project)
    if not p.transcript_json.exists():
        return
    data = read_json(p.transcript_json)
    segments = source_segments(data)
    cfg = load_project(project)
    markdown = transcript_markdown(
        segments,
        source_duration=data["source_duration"],
        trim_timeline=cfg.get("trim_timeline"),
    )
    p.transcript_md.write_text(markdown, encoding="utf-8")


def transcribe_project(
    project: Path, *, profile: TranscribeProfile = "fast", overwrite: bool = False
) -> tuple[Path, Path, float, float]:
    started = time.monotonic()
    cfg = load_project(project)
    p = project_paths(project, config=cfg)
    json_path, md_path = p.transcript_json, p.transcript_md
    if json_path.exists() and not overwrite:
        raise ProjectError(
            f"Transcript already exists: {json_path}. Use --overwrite to replace it."
        )
    cap = PROFILE_CAPS[profile]
    import numpy as np
    import onnxruntime

    audio = extract_vad_audio(p.original, p.transcribe_wav)
    samples = read_wav_16k_mono_float32(audio, np_module=np)
    duration = len(samples) / VAD_SAMPLE_RATE
    vad = SileroOnnxVadModel(
        model_path=default_onnx_model_path(), onnxruntime_module=onnxruntime, np_module=np
    )
    probabilities = speech_probabilities(samples, vad)
    ranges = ranges_from_speech_probabilities(
        probabilities,
        sample_count=len(samples),
        settings=VadSettings(threshold=0.5, min_silence_duration_ms=150, speech_pad_ms=100),
    )
    chunks = plan_chunks(ranges, probabilities, max_chunk_seconds=cap)
    segments = recognize_chunks(samples, chunks)
    markdown = transcript_markdown(
        segments, source_duration=duration, trim_timeline=cfg.get("trim_timeline")
    )
    write_json(
        json_path,
        {
            "schema_version": 1,
            "source_path": str(p.original.relative_to(p.root)),
            "source_duration": duration,
            "model": MODEL_NAME,
            "onnx_asr_version": version("onnx-asr"),
            "quantization": QUANTIZATION,
            "chunking": {"profile": profile, "max_chunk_seconds": cap},
            "chunks": [asdict(chunk) for chunk in chunks],
            "segments": [asdict(segment) for segment in segments],
        },
    )
    md_path.write_text(markdown, encoding="utf-8")
    return json_path, md_path, duration, time.monotonic() - started
