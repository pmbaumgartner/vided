from __future__ import annotations

from pathlib import Path

from .ffmpeg import ffmpeg_decimal
from .overlays import FADE_SECONDS, Overlay
from .redactions import BlurStyle, ResolvedRedaction, SolidStyle

# boxblur applies its radius this many times; strength only changes the radius.
BLUR_POWER = 3


def _expr_between(start: float, end: float) -> str:
    # Commas inside expressions must be escaped for ffmpeg's filtergraph parser.
    return f"between(t\\,{ffmpeg_decimal(start)}\\,{ffmpeg_decimal(end)})"


def build_final_filtergraph(
    redactions: list[ResolvedRedaction],
    *,
    overlays: list[Overlay] | None = None,
    input_label: str = "0:v",
    output_label: str = "vout",
    first_overlay_input: int = 1,
) -> str:
    """Composite overlays (inputs from `first_overlay_input` on) after redactions."""
    if not overlays:
        return _build_redaction_filtergraph(
            redactions, input_label=input_label, output_label=output_label
        )
    current = "redacted"
    parts = [
        _build_redaction_filtergraph(redactions, input_label=input_label, output_label=current)
    ]
    for index, overlay in enumerate(overlays):
        image_input = first_overlay_input + index
        out = output_label if index == len(overlays) - 1 else f"composite{index}"
        fade = ffmpeg_decimal(FADE_SECONDS)
        fade_out = ffmpeg_decimal(max(0, overlay.end - FADE_SECONDS))
        parts.append(
            f"[{image_input}:v]format=rgba,"
            f"fade=in:st={ffmpeg_decimal(overlay.start)}:d={fade}:alpha=1,"
            f"fade=out:st={fade_out}:d={fade}:alpha=1[ov{index}]"
        )
        # End with the finite main video, including when it has no audio stream.
        parts.append(
            f"[{current}][ov{index}]overlay=0:0:eof_action=pass:shortest=1:"
            f"enable='{_expr_between(overlay.start, overlay.end)}'[{out}]"
        )
        current = out
    return ";\n".join(parts)


def _build_redaction_filtergraph(
    redactions: list[ResolvedRedaction],
    *,
    input_label: str = "0:v",
    output_label: str = "vout",
) -> str:
    """Build the final blur/solid redaction filtergraph."""

    if not redactions:
        return f"[{input_label}]setpts=PTS-STARTPTS[{output_label}]"

    solid = [(r, r.style) for r in redactions if isinstance(r.style, SolidStyle)]
    blur = [(r, r.style) for r in redactions if isinstance(r.style, BlurStyle)]

    parts: list[str] = []
    base_label = "base0"
    parts.append(f"[{input_label}]setpts=PTS-STARTPTS[{base_label}]")

    for idx, (r, style) in enumerate(solid, start=1):
        out = f"base{idx}"
        enable = _expr_between(r.start, r.end)
        parts.append(
            f"[{base_label}]drawbox=x={r.rect.x}:y={r.rect.y}:w={r.rect.w}:h={r.rect.h}:"
            f"color={style.color}:t=fill:enable='{enable}'[{out}]"
        )
        base_label = out

    if not blur:
        # Relabel the last base as vout. ffmpeg's null filter is a simple way to do that.
        parts.append(f"[{base_label}]null[{output_label}]")
        return ";\n".join(parts)

    split_labels = "".join(f"[r{idx}src]" for idx in range(len(blur)))
    parts.append(f"[{base_label}]format=yuv444p,split={len(blur) + 1}[base]{split_labels}")

    for idx, (r, style) in enumerate(blur):
        # Full-resolution planes keep odd crop sizes and positions exact. ffmpeg needs
        # radius < side / 2; keep it positive so tiny crops fail rather than skip blur.
        min_side = min(r.rect.w, r.rect.h)
        radius = max(1, min(style.radius, (min_side - 1) // 2))
        enable = _expr_between(r.start, r.end)
        parts.append(
            f"[r{idx}src]crop=w={r.rect.w}:h={r.rect.h}:x={r.rect.x}:y={r.rect.y},"
            f"boxblur=luma_radius={radius}:luma_power={BLUR_POWER}:"
            f"chroma_radius={radius}:chroma_power={BLUR_POWER}:enable='{enable}'[r{idx}]"
        )

    current = "base"
    for idx, (r, _) in enumerate(blur):
        out = output_label if idx == len(blur) - 1 else f"vblur{idx}"
        enable = _expr_between(r.start, r.end)
        parts.append(
            f"[{current}][r{idx}]overlay=x={r.rect.x}:y={r.rect.y}:"
            f"format=yuv444:eof_action=pass:enable='{enable}'[{out}]"
        )
        current = out

    return ";\n".join(parts)


def write_filtergraph(path: Path, graph: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(graph + "\n", encoding="utf-8")
