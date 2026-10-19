from __future__ import annotations

import io
import re
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Literal

import cyclopts
from cyclopts import App, Parameter

from ._version import get_version
from .audio_presets import list_audio_presets
from .audio_preview import render_audio_preview
from .compression import format_compression_decision, format_compression_result
from .contact_sheet import render_contact_sheet
from .encoding import format_sample_estimate, validate_sample_options
from .errors import ValidationError, VidedError
from .ffmpeg import ToolError, ensure_tool
from .project import create_project, project_paths
from .redactions import load_redactions, resolve_redactions, validate_redaction_document
from .render import copy_trimmed_to_final, render_project
from .skill_installer import install_skill
from .trimmer import TrimOptions, VadOptions, plan_trim, run_trim_plan

Detector = Literal["audio", "vad"]
TrimMode = Literal["hybrid", "speed", "cut", "keep"]
SpeedIndicatorCorner = Literal["top-left", "top-right", "bottom-left", "bottom-right"]
SpeedIndicatorStyle = Literal["dark", "light"]
AudioPreset = Literal["none", "level", "voice-safe"]
AgentName = Literal["codex", "claude"]
ContactSheetSource = Literal["preview", "final"]
RenderSource = Literal["auto", "trimmed", "original"]
CompressionMode = Literal["off", "smart"]
CompressionPriority = Literal["compatibility", "size"]

StoreTrue = Parameter(negative=())


def _default_project_dir(source: Path) -> Path:
    name = re.sub(r"[^A-Za-z0-9]+", "-", source.stem).strip("-").lower()
    return Path(name or "video-project")


@Parameter(name="*")
@dataclass(frozen=True)
class VadCliOptions:
    vad_threshold: float | None = None
    vad_min_speech_ms: Annotated[
        int | None, Parameter(help="Minimum speech duration in milliseconds.")
    ] = None
    vad_min_silence_ms: Annotated[
        int | None, Parameter(help="Minimum silence duration in milliseconds.")
    ] = None
    vad_speech_pad_ms: Annotated[int | None, Parameter(help="Speech padding in milliseconds.")] = (
        None
    )
    vad_merge_gap_seconds: Annotated[
        float | None, Parameter(help="Merge speech gaps up to this duration in seconds.")
    ] = None

    def to_vad_options(self) -> VadOptions:
        return VadOptions(
            threshold=self.vad_threshold,
            min_speech_duration_ms=self.vad_min_speech_ms,
            min_silence_duration_ms=self.vad_min_silence_ms,
            speech_pad_ms=self.vad_speech_pad_ms,
            merge_speech_gap_seconds=self.vad_merge_gap_seconds,
        )


@Parameter(name="*")
@dataclass(frozen=True)
class SpeedIndicatorCliOptions:
    speed_indicator: bool | None = None
    speed_indicator_corner: SpeedIndicatorCorner | None = None
    speed_indicator_style: SpeedIndicatorStyle | None = None
    speed_indicator_min_seconds: float | None = None


@Parameter(name="*")
@dataclass(frozen=True)
class TrimCliOptions:
    detector: Annotated[Detector | None, Parameter(name=["--detector", "--engine"])] = None
    mode: TrimMode | None = None
    margin: str | None = None
    smooth: str | None = None
    silent_speed: float | None = None
    mute_silent_audio: bool | None = None
    vad: VadCliOptions | None = None
    speed_indicator: SpeedIndicatorCliOptions | None = None

    def to_trim_options(self) -> TrimOptions:
        vad = self.vad or VadCliOptions()
        speed = self.speed_indicator or SpeedIndicatorCliOptions()
        return TrimOptions(
            detector=self.detector,
            mode=self.mode,
            margin=self.margin,
            smooth=self.smooth,
            silent_speed=self.silent_speed,
            mute_silent_audio=self.mute_silent_audio,
            vad=vad.to_vad_options(),
            speed_indicator=speed.speed_indicator,
            speed_indicator_corner=speed.speed_indicator_corner,
            speed_indicator_style=speed.speed_indicator_style,
            speed_indicator_min_display_seconds=speed.speed_indicator_min_seconds,
        )


def _trim_options_from_cli(options: TrimCliOptions | None) -> TrimOptions:
    return (options or TrimCliOptions()).to_trim_options()


app = App(
    name="vided",
    help="Local CLI for speeding up silence and adding rectangular blur redactions.",
    help_formatter="plain",
    version=get_version,
    version_flags=["--version", "-v"],
    result_action="return_int_as_exit_code_else_zero",
    print_error=False,
    exit_on_error=False,
)


@app.command(help="Create a one-video project folder.", sort_key=0)
def init(
    source: Path,
    /,
    *,
    output_dir: Annotated[
        Path | None,
        Parameter(
            alias="-o",
            help="Project folder to create. Defaults to a name based on the input video.",
        ),
    ] = None,
    frame_interval: Annotated[float, Parameter(help="Default thumbnail interval.")] = 1.0,
    symlink: Annotated[
        bool, StoreTrue, Parameter(help="Symlink instead of copying input video.")
    ] = False,
    overwrite: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Allow reusing a non-empty folder."),
    ] = False,
) -> int:
    project_root = output_dir or _default_project_dir(source)
    cfg = create_project(
        source,
        project_root,
        frame_interval=frame_interval,
        copy_input=not symlink,
        overwrite=overwrite,
    )
    action = "linked" if symlink else "copied"
    print(f"Created project: {project_root.resolve()}")
    print(f"Source {action} to: {cfg['original_path']}")
    print("Next: uvx vided trim <project>")
    return 0


@app.command(help="Run the trim renderer on the source video.", sort_key=1)
def trim(
    project: Path,
    /,
    *,
    options: TrimCliOptions | None = None,
    compress: CompressionMode = "off",
    compression_priority: Annotated[
        CompressionPriority,
        Parameter(help="Smart compression bias. compatibility keeps H.264; size may use H.265."),
    ] = "compatibility",
    max_fps: Annotated[
        float | None,
        Parameter(help="Smart compression FPS cap. Defaults to 30 when compression is smart."),
    ] = None,
    sample_duration: Annotated[
        float | None,
        Parameter(help="Render a short sample instead of writing work/trimmed.mp4."),
    ] = None,
    sample_output: Annotated[
        Path | None,
        Parameter(
            help="Sample output path. Requires --sample-duration. Defaults to output/trim-sample-LABEL.mp4."
        ),
    ] = None,
    allow_larger: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Keep compressed output even if it is larger than the source."),
    ] = False,
    final: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Also copy the trimmed video to the final output path."),
    ] = False,
    final_output: Annotated[
        Path | None,
        Parameter(help="Final output path; implies --final. Defaults to output/final.mp4."),
    ] = None,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    validate_sample_options(sample_duration, sample_output)
    if sample_duration is not None and (final or final_output is not None):
        raise ValidationError("--sample-duration cannot be combined with --final or --final-output")

    plan = plan_trim(
        project,
        options=_trim_options_from_cli(options),
        allow_vad_detection=not dry_run,
        compress=compress,
        compression_priority=compression_priority,
        max_fps=max_fps,
    )
    result = run_trim_plan(
        plan,
        overwrite=overwrite,
        dry_run=dry_run,
        allow_larger=allow_larger,
        sample_duration=sample_duration,
        sample_output=sample_output,
    )
    if result.sample is not None:
        compression = getattr(result, "compression", None)
        if compression is not None:
            print(format_compression_decision(compression))
        print(f"Trim sample: {result.path}")
        print(format_sample_estimate(result.sample))
        return 0

    compression = getattr(result, "compression", None)
    if compression is not None:
        print(format_compression_decision(compression))
    print(f"Trimmed video: {result.path}")
    if compression is not None:
        result_summary = format_compression_result(result.path, compression)
        if result_summary is not None:
            print(result_summary)
    if final or final_output is not None:
        output = copy_trimmed_to_final(
            project,
            source=result.path,
            output=final_output,
            overwrite=overwrite,
            dry_run=dry_run,
        )
        print(f"Final video: {output}")
    return 0


@app.command(help="Transcribe original audio locally to JSON and Markdown.", sort_key=2)
def transcribe(
    project: Path,
    /,
    *,
    profile: Annotated[
        Literal["fast", "low-memory"],
        Parameter(
            help=(
                "fast: faster processing with 60-second chunks; low-memory: lower memory "
                "use with 20-second chunks. Same int8 model; performance varies by machine "
                "and recording, and neither profile promises better accuracy."
            ),
        ),
    ] = "fast",
    overwrite: Annotated[bool, StoreTrue] = False,
) -> int:
    from .transcribe import transcribe_project

    json_path, md_path, duration, elapsed = transcribe_project(
        project, profile=profile, overwrite=overwrite
    )
    print(f"Transcript JSON: {json_path}")
    print(f"Transcript Markdown: {md_path}")
    print(f"Audio duration: {duration:.1f}s")
    print(f"Elapsed: {elapsed:.1f}s")
    speed = f"{duration / elapsed:.2f}" if elapsed > 0 else "∞"
    print(f"Speed: {speed}× real time")
    return 0


@app.command(help="Validate and print output-timeline sections.", sort_key=2)
def sections(
    project: Path,
    /,
    *,
    format: Literal["text", "youtube"] = "text",
) -> int:
    from .sections import format_sections, load_sections

    print(format_sections(load_sections(project), format=format))
    return 0


@app.command(help="Validate overlays and optionally write midpoint preview stills.", sort_key=2)
def overlays(
    project: Path,
    /,
    *,
    section_titles: Annotated[
        bool,
        StoreTrue,
        Parameter(
            help="Include section lower-thirds as in render; an opening title at 0 replaces the first."
        ),
    ] = False,
    preview: Annotated[bool, StoreTrue] = False,
    overwrite: Annotated[bool, StoreTrue] = False,
) -> int:
    from .overlays import format_overlays, load_overlays, preview_overlays
    from .sections import load_sections

    items = load_overlays(project, sections=load_sections(project) if section_titles else None)
    print(format_overlays(items))
    if preview:
        for path in preview_overlays(project, overlays=items, overwrite=overwrite):
            print(f"Overlay preview: {path}")
    return 0


@app.command(help="Split the final video into one file per section.", sort_key=5)
def split(
    project: Path,
    /,
    *,
    final_video: Annotated[
        Path | None,
        Parameter(
            help="Final render of the current output timeline (project-relative or absolute)."
        ),
    ] = None,
    overwrite: Annotated[bool, StoreTrue] = False,
) -> int:
    from .split import split_project

    for output in split_project(project, final_video=final_video, overwrite=overwrite):
        print(f"Section video: {output}")
    return 0


@app.command(help="Start the local annotation UI, generating frames if needed.", sort_key=3)
def ui(
    project: Path,
    /,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    no_open: Annotated[
        bool, StoreTrue, Parameter(help="Do not open the browser automatically.")
    ] = False,
    frame_interval: Annotated[
        float | None,
        Parameter(help="Seconds between thumbnails."),
    ] = None,
    thumbnail_width: int | None = None,
    regenerate_frames: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Regenerate thumbnails before opening the UI."),
    ] = False,
) -> int:
    from .ui_server import run_ui

    run_ui(
        project,
        host=host,
        port=port,
        open_browser=not no_open,
        frame_interval=frame_interval,
        thumbnail_width=thumbnail_width,
        regenerate_frames=regenerate_frames,
    )
    return 0


@app.command(help="Render the final video.", sort_key=4)
def render(
    project: Path,
    /,
    *,
    audio_preset: AudioPreset | None = None,
    render_source: RenderSource = "auto",
    chapters: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Embed validated sections.json as MP4 chapters (full renders only)."),
    ] = False,
    section_titles: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Show validated sections.json titles as lower-thirds (including samples)."),
    ] = False,
    compress: CompressionMode = "off",
    compression_priority: Annotated[
        CompressionPriority,
        Parameter(help="Smart compression bias. compatibility keeps H.264; size may use H.265."),
    ] = "compatibility",
    max_fps: Annotated[
        float | None,
        Parameter(help="Smart compression FPS cap. Defaults to 30 when compression is smart."),
    ] = None,
    sample_duration: Annotated[
        float | None,
        Parameter(help="Render a short sample instead of writing the final video."),
    ] = None,
    sample_output: Annotated[
        Path | None,
        Parameter(
            help="Sample output path. Requires --sample-duration. Defaults to output/final-sample-LABEL.mp4."
        ),
    ] = None,
    allow_larger: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Keep compressed output even if it is larger than the source."),
    ] = False,
    output: Path | None = None,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    result = render_project(
        project,
        output=output,
        audio_preset=audio_preset,
        render_source=render_source,
        chapters=chapters,
        section_titles=section_titles,
        compress=compress,
        compression_priority=compression_priority,
        max_fps=max_fps,
        sample_duration=sample_duration,
        sample_output=sample_output,
        allow_larger=allow_larger,
        overwrite=overwrite,
        dry_run=dry_run,
    )
    if result.sample is not None:
        compression = getattr(result, "compression", None)
        if compression is not None:
            print(format_compression_decision(compression))
        print(f"Render sample: {result.path}")
        print(format_sample_estimate(result.sample))
    else:
        compression = getattr(result, "compression", None)
        if compression is not None:
            print(format_compression_decision(compression))
        print(f"Rendered video: {result.path}")
        if compression is not None:
            result_summary = format_compression_result(result.path, compression)
            if result_summary is not None:
                print(result_summary)
    return 0


@app.command(
    name="contact-sheet",
    help="Render a contact sheet for preview or final review.",
    sort_key=5,
)
def contact_sheet_command(
    project: Path,
    /,
    *,
    source: ContactSheetSource = "preview",
    final_video: Annotated[
        Path | None,
        Parameter(help="Final video to sample when using --source final."),
    ] = None,
    output: Path | None = None,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    sheet = render_contact_sheet(
        project,
        source=source,
        final_video=final_video,
        output=output,
        overwrite=overwrite,
        dry_run=dry_run,
    )
    print(f"Contact sheet: {sheet}")
    return 0


@app.command(name="audio-presets", help="List available audio render presets.", sort_key=6)
def audio_presets() -> int:
    for preset in list_audio_presets():
        print(f"{preset.name}\t{preset.description}")
    return 0


@app.command(name="audio-preview", help="Render a short audio preset preview.", sort_key=7)
def audio_preview(
    project: Path,
    /,
    *,
    audio_preset: AudioPreset,
    start: float | None = None,
    duration: float | None = None,
    output: Path | None = None,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    result = render_audio_preview(
        project,
        audio_preset=audio_preset,
        start=start,
        duration=duration,
        output=output,
        overwrite=overwrite,
        dry_run=dry_run,
    )
    print(f"Audio preview: {result.path}")
    return 0


@app.command(show=False, sort_key=8)
def validate(project: Path, /) -> int:
    data = load_redactions(project)
    validate_redaction_document(data)
    redactions = resolve_redactions(data)
    print(f"OK: {len(redactions)} redaction(s) valid in {project_paths(project).redactions_json}")
    return 0


@app.command(help="Check external tool availability.", sort_key=9)
def doctor() -> int:
    ok = True
    for tool in ["ffmpeg", "ffprobe"]:
        try:
            resolved = ensure_tool(tool)
            print(f"OK: {tool} -> {resolved}")
        except ToolError as exc:
            ok = False
            print(f"MISSING: {exc}")
    try:
        import onnx_asr  # noqa: F401

        print(f"OK: onnx_asr {version('onnx-asr')} (optional)")
    except Exception:
        print("onnx_asr: not installed (optional)")
    return 0 if ok else 1


@app.command(name="install-skill", help="Install the packaged agent skill.", sort_key=10)
def install_skill_command(
    *,
    agent: Annotated[AgentName, Parameter(help="Personal skill directory to install into.")],
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    result = install_skill(
        agent,
        overwrite=overwrite,
        dry_run=dry_run,
    )
    action = "Would install" if result.dry_run else "Installed"
    print(f"{action} {agent} skill: {result.path}")
    return 0


def build_app() -> App:
    return app


def help_text(tokens: list[str] | None = None) -> str:
    output = io.StringIO()
    with redirect_stdout(output):
        app.help_print(tokens)
    return output.getvalue()


def main(argv: list[str] | None = None) -> int:
    tokens = sys.argv[1:] if argv is None else argv
    if not tokens:
        print(help_text(), end="")
        return 2

    try:
        return int(app(tokens))
    except cyclopts.CycloptsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (FileNotFoundError, FileExistsError, VidedError, ValueError, ToolError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
