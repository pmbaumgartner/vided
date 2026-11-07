from __future__ import annotations

from collections.abc import Sequence
import io
import re
import shlex
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass, fields, is_dataclass, replace
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any

import cyclopts
from cyclopts import App, Parameter, Token

from ._version import get_version
from .audio_presets import AudioPresetName, list_audio_presets
from .audio_preview import render_audio_preview
from .compression import (
    CompressionMode,
    CompressionPriority,
    format_compression_decision,
    format_compression_result,
)
from .config import Corner, Detector, FrameSettings, Theme, TrimMode
from .contact_sheet import ContactSheetSource, render_contact_sheet
from .encoding import MediaResult, format_sample_estimate, validate_sample_options
from .errors import ExternalToolError, ValidationError, VidedError, warn
from .ffmpeg import ensure_tool
from .overlays import format_overlays, load_overlays, overlay_warnings, preview_overlays
from .project import Project, create_project
from .redactions import load_redactions
from .render import RenderSource, copy_trimmed_to_final, render_project
from .sections import SectionFormat, format_sections, load_sections, section_warnings
from .skill_installer import AgentName, install_skill
from .split import split_project
from .time_ranges import SECONDS_FORMS, parse_seconds
from .transcribe import TranscribeProfile, transcribe_project
from .trimmer import plan_trim, run_trim_plan

StoreTrue = Parameter(negative=())


def _seconds_converter(type_: Any, tokens: Sequence[Token]) -> float:
    return parse_seconds(tokens[0].value)


# Flags that take a time accept the same forms as the project files.
SecondsFlag = Parameter(converter=_seconds_converter)
SECONDS_HELP = f"Accepts {SECONDS_FORMS}."


def _default_project_dir(source: Path) -> Path:
    name = re.sub(r"[^A-Za-z0-9]+", "-", source.stem).strip("-").lower()
    return Path(name or "video-project")


# Each option is the project.json `trim` setting of the same name: --vad-X sets
# trim.vad.X and --speed-indicator-X sets trim.speed_indicator.X. Unset options keep
# the project's value; a published trim saves the values it used.
@Parameter(name="*")
@dataclass(frozen=True)
class VadCliOptions:
    threshold: Annotated[float | None, Parameter(name="--vad-threshold")] = None
    min_speech_ms: Annotated[
        int | None,
        Parameter(name="--vad-min-speech-ms", help="Minimum speech duration in milliseconds."),
    ] = None
    min_silence_ms: Annotated[
        int | None,
        Parameter(name="--vad-min-silence-ms", help="Minimum silence duration in milliseconds."),
    ] = None
    speech_pad_ms: Annotated[
        int | None, Parameter(name="--vad-speech-pad-ms", help="Speech padding in milliseconds.")
    ] = None
    merge_gap_seconds: Annotated[
        float | None,
        SecondsFlag,
        Parameter(
            name="--vad-merge-gap-seconds",
            help=f"Merge speech separated by gaps up to this long. {SECONDS_HELP}",
        ),
    ] = None


@Parameter(name="*")
@dataclass(frozen=True)
class SpeedIndicatorCliOptions:
    enabled: Annotated[bool | None, Parameter(name="--speed-indicator")] = None
    corner: Annotated[Corner | None, Parameter(name="--speed-indicator-corner")] = None
    theme: Annotated[Theme | None, Parameter(name="--speed-indicator-theme")] = None
    min_seconds: Annotated[
        float | None,
        SecondsFlag,
        Parameter(
            name="--speed-indicator-min-seconds",
            help=f"Shortest sped-up output stretch that shows the badge. {SECONDS_HELP}",
        ),
    ] = None


@Parameter(name="*")
@dataclass(frozen=True)
class TrimCliOptions:
    detector: Detector | None = None
    mode: TrimMode | None = None
    margin: str | None = None
    smooth: str | None = None
    silent_speed: float | None = None
    mute_silent_audio: bool | None = None
    vad: VadCliOptions | None = None
    speed_indicator: SpeedIndicatorCliOptions | None = None


def _with_overrides(settings: Any, options: Any) -> Any:
    changes = {}
    for item in fields(options):
        value = getattr(options, item.name)
        if is_dataclass(value):
            value = _with_overrides(getattr(settings, item.name), value)
        if value is not None:
            changes[item.name] = value
    return replace(settings, **changes)


@Parameter(name="*")
@dataclass(frozen=True)
class OutputCliOptions:
    compress: CompressionMode = "off"
    compression_priority: Annotated[
        CompressionPriority,
        Parameter(help="Smart compression bias. compatibility keeps H.264; size may use H.265."),
    ] = "compatibility"
    max_fps: Annotated[
        float | None,
        Parameter(help="Smart compression FPS cap. Defaults to 30 when compression is smart."),
    ] = None
    sample_duration: Annotated[float | None, SecondsFlag] = None
    sample_output: Path | None = None
    allow_larger: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Keep compressed output even if it is larger than the source."),
    ] = False

    def __post_init__(self) -> None:
        if self.max_fps is not None and self.compress != "smart":
            raise ValidationError("--max-fps requires --compress smart")


@dataclass(frozen=True)
class TrimOutputCliOptions(OutputCliOptions):
    """Output options for trim.

    Parameters
    ----------
    sample_duration
        Render a short sample instead of writing work/trimmed.mp4.
    sample_output
        Sample output path. Requires --sample-duration. Defaults to output/trim-sample-LABEL.mp4.
    """


@dataclass(frozen=True)
class RenderOutputCliOptions(OutputCliOptions):
    """Output options for render.

    Parameters
    ----------
    sample_duration
        Render a short sample instead of writing the final video.
    sample_output
        Sample output path. Requires --sample-duration. Defaults to output/final-sample-LABEL.mp4.
    """


def _print_output(label: str, path: Path, *, dry_run: bool) -> None:
    print(f"Would write {label.lower()}: {path}" if dry_run else f"{label}: {path}")


def _print_media_result(
    result: MediaResult, *, sample_label: str, output_label: str, dry_run: bool
) -> None:
    compression = result.compression
    if compression is not None:
        print(format_compression_decision(compression))
    if result.sample is not None:
        _print_output(sample_label, result.path, dry_run=dry_run)
        if not dry_run:
            print(format_sample_estimate(result.sample))
        return
    _print_output(output_label, result.path, dry_run=dry_run)
    if compression is not None and not dry_run:
        result_summary = format_compression_result(result.path, compression)
        if result_summary is not None:
            print(result_summary)


def _warn_all(warnings: list[str]) -> None:
    for message in warnings:
        warn(message)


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
    frame_interval: Annotated[
        float, SecondsFlag, Parameter(help=f"Default thumbnail interval. {SECONDS_HELP}")
    ] = 1.0,
    symlink: Annotated[
        bool, StoreTrue, Parameter(help="Symlink instead of copying input video.")
    ] = False,
    overwrite: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Allow reusing a non-empty folder."),
    ] = False,
) -> int:
    project = create_project(
        source,
        output_dir or _default_project_dir(source),
        frames=FrameSettings(interval_seconds=frame_interval),
        copy_input=not symlink,
        overwrite=overwrite,
    )
    action = "linked" if symlink else "copied"
    print(f"Created project: {project.root}")
    print(f"Source {action} to: {project.config.original_path}")
    print(f"Next: uvx vided trim {shlex.quote(str(project.root))}")
    return 0


@app.command(
    help="Remove or speed up silence in the source video.\n\n"
    "The settings a published trim used are saved as the project's trim settings.",
    sort_key=1,
)
def trim(
    project: Path,
    /,
    *,
    options: TrimCliOptions | None = None,
    output_options: TrimOutputCliOptions | None = None,
    final: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Also copy the trimmed video to output/final.mp4."),
    ] = False,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    output_options = output_options or TrimOutputCliOptions()
    # Fail on option mistakes before detection, which can be slow.
    validate_sample_options(output_options.sample_duration, output_options.sample_output)
    if output_options.sample_duration is not None and final:
        raise ValidationError("--sample-duration cannot be combined with --final")

    loaded = Project.load(project)
    plan = plan_trim(
        loaded,
        settings=_with_overrides(loaded.config.trim, options or TrimCliOptions()),
        allow_vad_detection=not dry_run,
        compress=output_options.compress,
        compression_priority=output_options.compression_priority,
        max_fps=output_options.max_fps,
    )
    result = run_trim_plan(
        plan,
        overwrite=overwrite,
        dry_run=dry_run,
        allow_larger=output_options.allow_larger,
        sample_duration=output_options.sample_duration,
        sample_output=output_options.sample_output,
    )
    _print_media_result(
        result, sample_label="Trim sample", output_label="Trimmed video", dry_run=dry_run
    )
    if final:
        output = copy_trimmed_to_final(loaded, overwrite=overwrite, dry_run=dry_run)
        _print_output("Final video", output, dry_run=dry_run)
    return 0


@app.command(help="Transcribe original audio locally to JSON and Markdown.", sort_key=2)
def transcribe(
    project: Path,
    /,
    *,
    profile: Annotated[
        TranscribeProfile,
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
    result = transcribe_project(Project.load(project), profile=profile, overwrite=overwrite)
    print(f"Transcript JSON: {result.json_path}")
    print(f"Transcript Markdown: {result.markdown_path}")
    print(f"Audio duration: {result.audio_duration:.1f}s")
    print(f"Elapsed: {result.elapsed:.1f}s")
    speed = f"{result.audio_duration / result.elapsed:.2f}" if result.elapsed > 0 else "∞"
    print(f"Speed: {speed}× real time")
    return 0


@app.command(help="Validate and print output-timeline sections.", sort_key=2)
def sections(
    project: Path,
    /,
    *,
    format: SectionFormat = "text",
) -> int:
    loaded = Project.load(project)
    items = load_sections(loaded)
    _warn_all(section_warnings(loaded, items))
    print(format_sections(items, format=format))
    return 0


@app.command(
    help="Validate overlays and optionally write midpoint preview stills.",
    sort_key=2,
)
def overlays(
    project: Path,
    /,
    *,
    section_titles: Annotated[
        bool,
        StoreTrue,
        Parameter(
            help="Include section callouts as in render; an opening title at 0 replaces the first."
        ),
    ] = False,
    preview: Annotated[bool, StoreTrue] = False,
    overwrite: Annotated[bool, StoreTrue] = False,
) -> int:
    loaded = Project.load(project)
    if not section_titles:
        loaded.require_file(loaded.paths.overlays_json, "overlays.json")
    items = load_overlays(loaded, sections=load_sections(loaded) if section_titles else ())
    _warn_all(overlay_warnings(loaded, items))
    print(format_overlays(items))
    if preview:
        for path in preview_overlays(loaded, items, overwrite=overwrite):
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
    for output in split_project(
        Project.load(project), final_video=final_video, overwrite=overwrite
    ):
        print(f"Section video: {output}")
    return 0


@app.command(
    help="Start the local annotation UI, generating frames if needed.\n\n"
    "Frame options are saved as the project's frame settings.",
    sort_key=3,
)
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
        SecondsFlag,
        Parameter(help=f"Time between thumbnails. {SECONDS_HELP}"),
    ] = None,
    thumbnail_width: int | None = None,
    regenerate_frames: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Regenerate thumbnails before opening the UI."),
    ] = False,
) -> int:
    from .ui_server import run_ui

    loaded = Project.load(project)
    frames = loaded.config.frames
    run_ui(
        loaded,
        frames=FrameSettings(
            frames.interval_seconds if frame_interval is None else frame_interval,
            frames.thumbnail_width if thumbnail_width is None else thumbnail_width,
        ),
        host=host,
        port=port,
        open_browser=not no_open,
        regenerate_frames=regenerate_frames,
    )
    return 0


@app.command(help="Render the final video.", sort_key=4)
def render(
    project: Path,
    /,
    *,
    audio_preset: AudioPresetName | None = None,
    source: Annotated[
        RenderSource,
        Parameter(
            help="trimmed renders work/trimmed.mp4; original replays the saved trim on the "
            "original input, with the trim's speed indicator."
        ),
    ] = "trimmed",
    chapters: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Embed validated sections.json as MP4 chapters (full renders only)."),
    ] = False,
    section_titles: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Show validated sections.json titles as callouts (including samples)."),
    ] = False,
    output_options: RenderOutputCliOptions | None = None,
    output: Path | None = None,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    output_options = output_options or RenderOutputCliOptions()
    result = render_project(
        Project.load(project),
        output=output,
        audio_preset=audio_preset,
        source=source,
        chapters=chapters,
        section_titles=section_titles,
        compress=output_options.compress,
        compression_priority=output_options.compression_priority,
        max_fps=output_options.max_fps,
        sample_duration=output_options.sample_duration,
        sample_output=output_options.sample_output,
        allow_larger=output_options.allow_larger,
        overwrite=overwrite,
        dry_run=dry_run,
    )
    _print_media_result(
        result, sample_label="Render sample", output_label="Rendered video", dry_run=dry_run
    )
    return 0


@app.command(
    name="contact-sheet",
    help="Render a contact sheet for preview or final review.\n\n"
    "--source trimmed outlines redactions and shows overlays; --source final samples the render.",
    sort_key=5,
)
def contact_sheet_command(
    project: Path,
    /,
    *,
    source: ContactSheetSource = "trimmed",
    final_video: Annotated[
        Path | None,
        Parameter(help="Final video to sample when using --source final."),
    ] = None,
    output: Path | None = None,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    sheet = render_contact_sheet(
        Project.load(project),
        source=source,
        final_video=final_video,
        output=output,
        overwrite=overwrite,
        dry_run=dry_run,
    )
    _print_output("Contact sheet", sheet, dry_run=dry_run)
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
    audio_preset: AudioPresetName,
    start: Annotated[
        float | None,
        SecondsFlag,
        Parameter(help=f"Trimmed-video time to start at. {SECONDS_HELP}"),
    ] = None,
    duration: Annotated[
        float | None, SecondsFlag, Parameter(help=f"Preview length. {SECONDS_HELP}")
    ] = None,
    output: Path | None = None,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    result = render_audio_preview(
        Project.load(project),
        audio_preset=audio_preset,
        start=start,
        duration=duration,
        output=output,
        overwrite=overwrite,
        dry_run=dry_run,
    )
    _print_output("Audio preview", result.path, dry_run=dry_run)
    return 0


@app.command(
    help="Validate every project file.\n\n"
    "Checks project.json, redactions.json, and sections.json and overlays.json when present.",
    sort_key=8,
)
def validate(project: Path, /) -> int:
    loaded = Project.load(project)
    p = loaded.paths
    print(f"OK: {p.project_json}")
    count = len(load_redactions(loaded).redactions)
    print(f"OK: {count} redaction(s) in {p.redactions_json}")
    sections = load_sections(loaded) if p.sections_json.exists() else []
    if sections:
        _warn_all(section_warnings(loaded, sections))
        print(f"OK: {len(sections)} section(s) in {p.sections_json}")
    if p.overlays_json.exists():
        items = load_overlays(loaded)
        _warn_all(overlay_warnings(loaded, items))
        print(f"OK: {len(items)} overlay(s) in {p.overlays_json}")
    return 0


@app.command(help="Check external tool availability.", sort_key=9)
def doctor() -> int:
    ok = True
    for tool in ["ffmpeg", "ffprobe"]:
        try:
            resolved = ensure_tool(tool)
            print(f"OK: {tool} -> {resolved}")
        except ExternalToolError as exc:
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
    path = install_skill(agent, overwrite=overwrite, dry_run=dry_run)
    action = "Would install" if dry_run else "Installed"
    print(f"{action} {agent} skill: {path}")
    return 0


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
    # OSError covers missing, existing and unwritable files; ValueError covers bad values.
    except (OSError, VidedError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
