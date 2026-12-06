from __future__ import annotations

import io
import re
import sys
from collections.abc import Sequence
from contextlib import redirect_stdout
from dataclasses import dataclass, fields, is_dataclass, replace
from importlib.metadata import PackageNotFoundError, version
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
from .encoding import MediaResult, OutputOptions, format_sample_estimate
from .errors import ExternalToolError, ValidationError, VidedError, already_exists, warn
from .ffmpeg import ensure_tool
from .overlays import format_overlays, load_overlays, overlay_warnings, preview_overlays
from .project import Project
from .redactions import load_redactions
from .render import RenderSource, render_project
from .sections import (
    SectionFormat,
    format_sections,
    load_sections,
    require_sections,
    section_warnings,
)
from .skill_installer import AgentName, install_skill
from .split import split_project
from .time_ranges import SECONDS_FORMS, parse_seconds, parse_seconds_pair
from .transcribe import TranscribeProfile, load_transcript, transcribe_project
from .trimmer import plan_trim, run_trim_plan

StoreTrue = Parameter(negative=())


def _seconds_converter(type_: Any, tokens: Sequence[Token]) -> float:
    return parse_seconds(tokens[0].value)


def _seconds_pair_converter(type_: Any, tokens: Sequence[Token]) -> tuple[float, float]:
    return parse_seconds_pair(tokens[0].value, allow_negative=True)


def _threshold_converter(type_: Any, tokens: Sequence[Token]) -> float | str:
    """A level keeps its written form unless it is a plain number."""
    value = tokens[0].value
    try:
        return float(value)
    except ValueError:
        return value


# Flags that take a time accept the same forms as the project files.
SecondsFlag = Parameter(converter=_seconds_converter)
SecondsPairFlag = Parameter(converter=_seconds_pair_converter, n_tokens=1, negative=())
SECONDS_HELP = f"Accepts {SECONDS_FORMS}."
PATH_HELP = "Relative paths are from the current directory."


def _default_project_dir(source: Path) -> Path:
    name = re.sub(r"[^A-Za-z0-9]+", "-", source.stem).strip("-").lower()
    return Path(name or "video-project")


# Each option is the project.json `trim` setting of the same name: --loudness-X sets
# trim.loudness.X, --vad-X sets trim.vad.X, and --speed-indicator-X sets
# trim.speed_indicator.X. Unset options keep the project's value; a full trim saves
# the values it used.
@Parameter(name="*")
@dataclass(frozen=True)
class LoudnessCliOptions:
    threshold: Annotated[
        float | str | None,
        Parameter(
            name="--loudness-threshold",
            converter=_threshold_converter,
            n_tokens=1,
            help="Sound at or above this level is kept: 0.04, 4%, or -28dB.",
        ),
    ] = None
    margin: Annotated[
        tuple[float, float] | None,
        SecondsPairFlag,
        Parameter(
            name="--loudness-margin",
            allow_leading_hyphen=True,
            help="Time kept before and after each sound: one time, or BEFORE,AFTER. "
            f"Negative times cut into the sound. {SECONDS_HELP}",
        ),
    ] = None
    smooth: Annotated[
        tuple[float, float] | None,
        SecondsPairFlag,
        Parameter(
            name="--loudness-smooth",
            help="SILENCE,SOUND: bridge silences shorter than the first time and ignore "
            f"sounds shorter than the second. {SECONDS_HELP}",
        ),
    ] = None


@Parameter(name="*")
@dataclass(frozen=True)
class VadCliOptions:
    threshold: Annotated[
        float | None,
        Parameter(
            name="--vad-threshold", help="Speech probability from 0 to 1 that counts as speech."
        ),
    ] = None
    min_speech: Annotated[
        float | None,
        SecondsFlag,
        Parameter(name="--vad-min-speech", help=f"Ignore speech shorter than this. {SECONDS_HELP}"),
    ] = None
    min_silence: Annotated[
        float | None,
        SecondsFlag,
        Parameter(
            name="--vad-min-silence",
            help=f"Silence must last this long to end speech. {SECONDS_HELP}",
        ),
    ] = None
    speech_pad: Annotated[
        float | None,
        SecondsFlag,
        Parameter(name="--vad-speech-pad", help=f"Time kept around speech. {SECONDS_HELP}"),
    ] = None
    merge_gap: Annotated[
        float | None,
        SecondsFlag,
        Parameter(
            name="--vad-merge-gap",
            help=f"Merge speech separated by gaps up to this long. {SECONDS_HELP}",
        ),
    ] = None


@Parameter(name="*")
@dataclass(frozen=True)
class SpeedIndicatorCliOptions:
    enabled: Annotated[
        bool | None,
        Parameter(name="--speed-indicator", help="Show a ▶▶ badge on sped-up gaps."),
    ] = None
    corner: Annotated[Corner | None, Parameter(name="--speed-indicator-corner")] = None
    theme: Annotated[Theme | None, Parameter(name="--speed-indicator-theme")] = None
    min_duration: Annotated[
        float | None,
        SecondsFlag,
        Parameter(
            name="--speed-indicator-min-duration",
            help=f"Shortest sped-up output stretch that shows the badge. {SECONDS_HELP}",
        ),
    ] = None


@Parameter(name="*")
@dataclass(frozen=True)
class TrimCliOptions:
    detector: Annotated[
        Detector | None,
        Parameter(help="loudness keeps any sound loud enough; vad keeps speech."),
    ] = None
    mode: Annotated[
        TrimMode | None,
        Parameter(
            help="What happens to gaps: hybrid cuts short gaps and speeds up long ones; "
            "speed speeds up every gap; cut removes every gap; keep trims nothing."
        ),
    ] = None
    long_gap: Annotated[
        float | None,
        SecondsFlag,
        Parameter(
            help="In hybrid mode, gaps at least this long are sped up and shorter ones "
            f"are cut. {SECONDS_HELP}"
        ),
    ] = None
    gap_speed: Annotated[float | None, Parameter(help="Playback speed of sped-up gaps.")] = None
    mute_gaps: Annotated[bool | None, Parameter(help="Mute the audio of sped-up gaps.")] = None
    loudness: LoudnessCliOptions | None = None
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


# Output options are per-run choices, never saved. Each command's subclass documents
# its own sample options.
@Parameter(name="*")
@dataclass(frozen=True)
class OutputCliOptions:
    compress: Annotated[
        CompressionMode,
        Parameter(help="smart test-encodes short samples to pick smaller settings."),
    ] = "off"
    compression_priority: Annotated[
        CompressionPriority,
        Parameter(help="Smart compression bias. compatibility keeps H.264; size may use H.265."),
    ] = "compatibility"
    max_fps: Annotated[
        float | None,
        Parameter(help="Smart compression FPS cap. Defaults to 30 when compression is smart."),
    ] = None
    sample_start: Annotated[float | None, SecondsFlag] = None
    sample_duration: Annotated[float | None, SecondsFlag] = None
    sample_output: Path | None = None
    allow_larger: Annotated[
        bool,
        StoreTrue,
        Parameter(help="Keep compressed output even if it is larger than the source."),
    ] = False

    def options(self) -> OutputOptions:
        return OutputOptions(**{item.name: getattr(self, item.name) for item in fields(self)})


@dataclass(frozen=True)
class TrimOutputCliOptions(OutputCliOptions):
    """Output options for trim.

    Parameters
    ----------
    sample_start
        Trimmed-video time the sample starts at. Defaults to 0.
    sample_duration
        Write a sample this long instead of work/trimmed.mp4.
    sample_output
        Sample path. Defaults to output/trim-sample-current.mp4 (smart with --compress smart).
        Relative paths are from the current directory.
    """


@dataclass(frozen=True)
class RenderOutputCliOptions(OutputCliOptions):
    """Output options for render.

    Parameters
    ----------
    sample_start
        Final-video time the sample starts at. Defaults to 0.
    sample_duration
        Write a sample this long instead of the final video.
    sample_output
        Sample path. Defaults to FINAL-sample-current.mp4 beside the final video (smart with
        --compress smart). Relative paths are from the current directory.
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
    project: Annotated[
        Path | None,
        Parameter(help="Project folder to create. Defaults to a name based on the input video."),
    ] = None,
    /,
    *,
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
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    created = Project.create(
        source,
        project or _default_project_dir(source),
        frames=FrameSettings(interval=frame_interval),
        copy_input=not symlink,
        overwrite=overwrite,
        dry_run=dry_run,
    )
    if dry_run:
        print(f"Would create project: {created.root}")
        return 0
    action = "linked" if symlink else "copied"
    print(f"Created project: {created.root}")
    print(f"Source {action} to: {created.config.original_path}")
    print(f"Next: {created.hint('trim')}")
    return 0


@app.command(
    help="Remove or speed up silence in the source video.\n\n"
    "A full trim saves its trim options to project.json, so later trims and "
    "`render --source original` reuse them. Dry runs and samples save nothing.",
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
        Parameter(help="Then render output/final.mp4 as `vided render` would."),
    ] = False,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    # Fail on option mistakes before detection, which can be slow.
    output = (output_options or TrimOutputCliOptions()).options()
    if output.window is not None and final:
        raise ValidationError("--sample-duration cannot be combined with --final")

    loaded = Project.load(project)
    final_path = loaded.paths.final
    if final and final_path.exists() and not overwrite and not dry_run:
        raise already_exists("Final video", final_path)
    plan = plan_trim(
        loaded,
        settings=_with_overrides(loaded.config.trim, options or TrimCliOptions()),
        allow_vad_detection=not dry_run,
    )
    result = run_trim_plan(plan, options=output, overwrite=overwrite, dry_run=dry_run)
    _print_media_result(
        result, sample_label="Trim sample", output_label="Trimmed video", dry_run=dry_run
    )
    if final and dry_run:
        _print_output("Rendered video", final_path, dry_run=True)
    elif final:
        rendered = render_project(Project.load(project), overwrite=overwrite)
        _print_output("Rendered video", rendered.path, dry_run=False)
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
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    result = transcribe_project(
        Project.load(project), profile=profile, overwrite=overwrite, dry_run=dry_run
    )
    _print_output("Transcript JSON", result.json_path, dry_run=dry_run)
    _print_output("Transcript Markdown", result.markdown_path, dry_run=dry_run)
    if dry_run:
        return 0
    print(f"Audio duration: {result.audio_duration:.1f}s")
    print(f"Elapsed: {result.elapsed:.1f}s")
    speed = f"{result.audio_duration / result.elapsed:.2f}" if result.elapsed > 0 else "∞"
    print(f"Speed: {speed}× real time")
    return 0


@app.command(help="Validate sections.json and print it as a table or YouTube chapters.", sort_key=2)
def sections(
    project: Path,
    /,
    *,
    format: SectionFormat = "text",
) -> int:
    loaded = Project.load(project)
    items = require_sections(loaded)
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
    preview: Annotated[
        bool, StoreTrue, Parameter(help="Write one still per overlay to output/overlay-previews/.")
    ] = False,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[
        bool, StoreTrue, Parameter(help="With --preview, print commands instead of writing.")
    ] = False,
) -> int:
    loaded = Project.load(project)
    if not section_titles:
        loaded.require_file(loaded.paths.overlays_json, "overlays.json")
    items = load_overlays(loaded, sections=require_sections(loaded) if section_titles else ())
    _warn_all(overlay_warnings(loaded, items))
    print(format_overlays(items))
    if preview:
        for path in preview_overlays(loaded, items, overwrite=overwrite, dry_run=dry_run):
            _print_output("Overlay preview", path, dry_run=dry_run)
    return 0


@app.command(help="Split the final video into one file per section.", sort_key=5)
def split(
    project: Path,
    /,
    *,
    final_video: Annotated[
        Path | None,
        Parameter(
            help="Final render of the current trim. Defaults to output/final.mp4. " + PATH_HELP
        ),
    ] = None,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    for output in split_project(
        Project.load(project), final_video=final_video, overwrite=overwrite, dry_run=dry_run
    ):
        _print_output("Section video", output, dry_run=dry_run)
    return 0


@app.command(
    help="Start the local annotation UI, generating frames if needed.\n\n"
    "Frame options are saved to project.json and reused by later runs and contact sheets.",
    sort_key=3,
)
def ui(
    project: Path,
    /,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: Annotated[
        bool, Parameter(name="--open", help="Open the browser automatically.")
    ] = True,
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
            frames.interval if frame_interval is None else frame_interval,
            frames.thumbnail_width if thumbnail_width is None else thumbnail_width,
        ),
        host=host,
        port=port,
        open_browser=open_browser,
        regenerate_frames=regenerate_frames,
    )
    return 0


@app.command(
    help="Render the final video.\n\n"
    "A full render saves --audio-preset to project.json; output options are never saved.",
    sort_key=4,
)
def render(
    project: Path,
    /,
    *,
    audio_preset: Annotated[
        AudioPresetName | None,
        Parameter(help="Defaults to the project's audio preset. See `vided audio-presets`."),
    ] = None,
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
    output: Annotated[
        Path | None,
        Parameter(help="Where to write the video. Defaults to output/final.mp4. " + PATH_HELP),
    ] = None,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    result = render_project(
        Project.load(project),
        output=output,
        audio_preset=audio_preset,
        source=source,
        chapters=chapters,
        section_titles=section_titles,
        options=(output_options or RenderOutputCliOptions()).options(),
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
    source: Annotated[
        ContactSheetSource | None,
        Parameter(help="Defaults to final with --final-video, and to trimmed otherwise."),
    ] = None,
    final_video: Annotated[
        Path | None,
        Parameter(help="Final video to sample. Defaults to output/final.mp4. " + PATH_HELP),
    ] = None,
    output: Annotated[
        Path | None,
        Parameter(
            help="A .jpg or .png path. Defaults to output/contact-sheet-SOURCE.jpg. " + PATH_HELP
        ),
    ] = None,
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
    sample_start: Annotated[
        float | None,
        SecondsFlag,
        Parameter(
            help="Trimmed-video time to start at. Defaults to the longest normal-speed "
            f"stretch. {SECONDS_HELP}"
        ),
    ] = None,
    sample_duration: Annotated[
        float | None,
        SecondsFlag,
        Parameter(help=f"Preview length. Defaults to 15 seconds. {SECONDS_HELP}"),
    ] = None,
    output: Annotated[
        Path | None,
        Parameter(help="Defaults to output/audio-preview-PRESET-START.mp4. " + PATH_HELP),
    ] = None,
    overwrite: Annotated[bool, StoreTrue] = False,
    dry_run: Annotated[bool, StoreTrue] = False,
) -> int:
    result = render_audio_preview(
        Project.load(project),
        audio_preset=audio_preset,
        sample_start=sample_start,
        sample_duration=sample_duration,
        output=output,
        overwrite=overwrite,
        dry_run=dry_run,
    )
    _print_output("Audio preview", result.path, dry_run=dry_run)
    return 0


@app.command(
    help="Validate every project file.\n\n"
    "Checks project.json and redactions.json, and sections.json, overlays.json and "
    "work/transcript.json when present.",
    sort_key=8,
)
def validate(project: Path, /) -> int:
    loaded = Project.load(project)
    p = loaded.paths
    print(f"OK: {p.project_json}")
    count = len(load_redactions(loaded).redactions)
    print(f"OK: {count} redaction(s) in {p.redactions_json}")
    if p.sections_json.exists():
        items = load_sections(loaded)
        _warn_all(section_warnings(loaded, items))
        print(f"OK: {len(items)} section(s) in {p.sections_json}")
    if p.overlays_json.exists():
        overlay_items = load_overlays(loaded)
        _warn_all(overlay_warnings(loaded, overlay_items))
        print(f"OK: {len(overlay_items)} overlay(s) in {p.overlays_json}")
    if p.transcript_json.exists():
        lines = load_transcript(loaded).lines
        print(f"OK: {len(lines)} transcript line(s) in {p.transcript_json}")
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
    except (ImportError, PackageNotFoundError):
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
    # Every expected failure is a VidedError; OSError covers the filesystem itself,
    # such as permissions or a full disk.
    except (VidedError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
