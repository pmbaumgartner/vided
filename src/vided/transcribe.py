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
    parse_trim_timeline_segments,
    project_time,
    segment_at_time,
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


def transcript_markdown(
    segments: list[Segment], *, source_duration: float, trim_timeline: dict[str, Any] | None
) -> str:
    timeline = (
        parse_trim_timeline_segments(trim_timeline["segments"])
        if trim_timeline is not None
        else None
    )
    lines: list[str] = []
    omitted = 0
    previous: Segment | None = None
    for segment in segments:
        output_time = project_time(timeline, segment.source_start)
        interval = segment_at_time(timeline, segment.source_start)
        if output_time is None or (interval is not None and interval.mute_audio):
            omitted += 1
            continue
        if previous is not None:
            gap = segment.source_start - previous.words[-1].start
            if gap >= 3:
                lines.append(f"(pause: {gap:g} s in the source recording)")
        lines.append(f"[{_timestamp(output_time)}] {segment.text}")
        previous = segment
    duration = timeline[-1].output_end if timeline else source_duration
    fingerprint = timeline_fingerprint(trim_timeline) if trim_timeline is not None else "none"
    header = [
        "# Transcript",
        "",
        f"Timeline: {'trimmed output' if timeline is not None else 'source (no trim)'}",
        f"Duration: {duration:.1f} s",
        f"Trim timeline: {fingerprint}",
        f"Model: {MODEL_NAME} (int8)",
        "Times are approximate (±0.2 s).",
        f"Left-out segments: {omitted}",
        "",
    ]
    return "\n".join(header + lines) + "\n"


def refresh_transcript_markdown(project: Path) -> None:
    """Re-project persisted source-time segments without loading or running ASR."""
    p = project_paths(project)
    if not p.transcript_json.exists():
        return
    data = read_json(p.transcript_json)
    segments = [
        Segment(
            id=segment["id"],
            chunk=segment["chunk"],
            source_start=segment["source_start"],
            text=segment["text"],
            words=[Word(**word) for word in segment["words"]],
        )
        for segment in data["segments"]
    ]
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
