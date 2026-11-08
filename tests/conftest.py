from __future__ import annotations

import importlib
import json
import pkgutil
import shutil
import subprocess
import threading
import wave
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

import vided
from helpers import BasicProject, basic_project_at, video_info, write_trim_timeline
from vided.config import FrameSettings
from vided.errors import ExternalToolError
from vided.ffmpeg import MediaInfo, probe_media
from vided.frames import generate_frames
from vided.project import Project
from vided.trim_timeline import TrimSegment
from vided.trimmer import plan_trim, run_trim_plan
from vided.ui_server import make_handler

REALISTIC_SHORT_FIXTURE = (
    Path(__file__).parent / "fixtures" / "media" / "realistic-speech-gaps-short.mp4"
)
REALISTIC_FIXTURE = Path(__file__).parent / "fixtures" / "media" / "realistic-speech-gaps.mp4"


@dataclass(frozen=True)
class PreparedE2EProject:
    root: Path
    trimmed: Path
    trimmed_info: MediaInfo
    frames_json: Path
    frames: list[dict[str, object]]


@pytest.fixture(autouse=True)
def _isolated_working_directory(tmp_path_factory, monkeypatch) -> None:
    """vided resolves relative paths from the current directory: keep them out of the repo."""
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-asr",
        action="store_true",
        default=False,
        help="run ASR tests requiring the transcription extra and model download",
    )
    parser.addoption(
        "--run-e2e",
        action="store_true",
        default=False,
        help="run e2e tests that use real media and external tools",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if "asr" in item.keywords and not config.getoption("--run-asr"):
            item.add_marker(pytest.mark.skip(reason="use --run-asr to run ASR tests"))
        if "e2e" in item.keywords and not config.getoption("--run-e2e"):
            item.add_marker(pytest.mark.skip(reason="use --run-e2e to run e2e tests"))


@pytest.fixture
def realistic_short_fixture() -> Path:
    return _fixture_media_path(REALISTIC_SHORT_FIXTURE)


@pytest.fixture
def realistic_fixture() -> Path:
    return _fixture_media_path(REALISTIC_FIXTURE)


@pytest.fixture
def basic_project(tmp_path: Path) -> BasicProject:
    return basic_project_at(tmp_path / "project")


@pytest.fixture
def trimmed_project(basic_project: BasicProject) -> BasicProject:
    basic_project.paths.trimmed.write_bytes(b"trimmed video")
    return basic_project


LOUD_SAMPLE = b"\x00\x20"  # s16le 8192: a quarter of full scale


class MediaCommands(list[list[str]]):
    """The ffmpeg/ffprobe boundary: records commands and fakes the media they touch.

    ffprobe reports `probe` settings, decoded audio is loud only where `audio` says,
    and a command fails like ffmpeg when an input file is missing.
    """

    def __init__(self) -> None:
        super().__init__()
        self.video: dict[str, Any] = {
            "duration": 20,
            "audio_sample_rate": 16000,
            "audio_channels": 1,
        }
        self.videos: dict[str, dict[str, Any]] = {}
        self.loud: list[tuple[float, float]] | None = None
        self.frame_color: Any = "navy"

    def probe(self, name: str | None = None, **changes: Any) -> None:
        """Change what ffprobe reports for every file, or only for files with this name."""
        (self.video if name is None else self.videos.setdefault(name, {})).update(changes)

    def audio(self, *loud: tuple[float, float]) -> None:
        """Make decoded audio loud only within these (start, end) seconds."""
        self.loud = list(loud)

    def info(self, path: Path) -> MediaInfo:
        return video_info(**{**self.video, **self.videos.get(Path(path).name, {})})

    def pcm(self, duration: float, rate: int, channels: int) -> bytes:
        frame = LOUD_SAMPLE * channels
        loud = [(0.0, duration)] if self.loud is None else self.loud
        audio = bytearray(len(frame) * round(duration * rate))
        for start, end in loud:
            first, last = (round(min(t, duration) * rate) * len(frame) for t in (start, end))
            audio[first:last] = frame * ((last - first) // len(frame))
        return bytes(audio)

    def run(self, command, *, cwd=None, dry_run=False, output="none"):
        self.append(list(command))
        if dry_run:
            print(f"[dry-run] {' '.join(command)}")
            return subprocess.CompletedProcess(command, 0, "", "")
        inputs = [
            Path(command[i + 1])
            for i, arg in enumerate(command[:-1])
            if arg == "-i" and command[i - 1 : i] != ["lavfi"]
        ]
        for path in inputs:
            if not str(path).startswith(("pipe:", "-")) and not path.exists():
                raise ExternalToolError(
                    f"Command failed: {' '.join(command)}\n{path}: No such file or directory"
                )
        source = self.info(inputs[0]) if inputs else self.info(Path(command[-1]))
        if output == "bytes":
            rate, channels = source.audio_sample_rate or 16000, source.audio_channels or 1
            return subprocess.CompletedProcess(
                command, 0, self.pcm(source.duration, rate, channels), b""
            )
        destination = Path(command[-1])
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.suffix == ".wav":
            with wave.open(str(destination), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(self.pcm(source.duration, 16000, 1))
        elif destination.suffix in {".jpg", ".png"}:
            size = (source.width, source.height)
            if "-vf" in command:
                # scale=W:-2 keeps the source aspect ratio at an even height.
                width = int(command[command.index("-vf") + 1].split("=")[1].split(":")[0])
                size = (width, round(width * source.height / source.width / 2) * 2)
            Image.new("RGB", size, self.frame_color).save(destination)
        else:
            codec = command[command.index("-c:v") + 1] if "-c:v" in command else "copy"
            destination.write_bytes(b"e" * (64 if codec == "libx265" else 128))
        return subprocess.CompletedProcess(command, 0, "", "")


@pytest.fixture
def media_commands(monkeypatch) -> MediaCommands:
    """Fake external media I/O while keeping planning, rendering and persistence real."""
    commands = MediaCommands()
    for module_info in pkgutil.iter_modules(vided.__path__):
        module = importlib.import_module(f"vided.{module_info.name}")
        if hasattr(module, "ensure_tool"):
            monkeypatch.setattr(module, "ensure_tool", lambda tool: tool)
        if hasattr(module, "probe_media"):
            monkeypatch.setattr(module, "probe_media", commands.info)
        if hasattr(module, "run_command"):
            monkeypatch.setattr(module, "run_command", commands.run)
    return commands


@pytest.fixture
def media_project(basic_project: BasicProject, media_commands) -> BasicProject:
    basic_project.paths.original.write_bytes(b"o" * 10000)
    basic_project.paths.trimmed.write_bytes(b"t" * 10000)
    write_trim_timeline(basic_project.root, [TrimSegment(0, 20)])
    return basic_project


@pytest.fixture
def require_tools() -> Callable[..., None]:
    def _require(*names: str) -> None:
        for name in names:
            if shutil.which(name) is None:
                pytest.skip(f"{name} is required for e2e tests")

    return _require


@pytest.fixture
def prepared_e2e_project(
    tmp_path: Path,
    realistic_short_fixture: Path,
    require_tools: Callable[..., None],
) -> PreparedE2EProject:
    return _prepare_e2e_project(
        tmp_path=tmp_path,
        fixture=realistic_short_fixture,
        require_tools=require_tools,
    )


@pytest.fixture
def prepared_full_e2e_project(
    tmp_path: Path,
    realistic_fixture: Path,
    require_tools: Callable[..., None],
) -> PreparedE2EProject:
    return _prepare_e2e_project(
        tmp_path=tmp_path,
        fixture=realistic_fixture,
        require_tools=require_tools,
    )


def _fixture_media_path(path: Path) -> Path:
    if not path.exists():
        pytest.skip(f"fixture is missing: {path}")
    if path.stat().st_size < 1024:
        pytest.skip(f"fixture appears to be a Git LFS pointer: {path}")
    return path


def _prepare_e2e_project(
    *,
    tmp_path: Path,
    fixture: Path,
    require_tools: Callable[..., None],
) -> PreparedE2EProject:
    require_tools("ffmpeg", "ffprobe")

    project = tmp_path / "e2e-project"
    created = Project.create(fixture, project, copy_input=False)
    trimmed = run_trim_plan(plan_trim(created), overwrite=True).path
    trimmed_info = probe_media(trimmed)
    frames_json = generate_frames(
        Project.load(project),
        frames=FrameSettings(interval=5.0, thumbnail_width=160),
        overwrite=True,
    )
    frames = json.loads(frames_json.read_text(encoding="utf-8"))["frames"]
    assert len(frames) >= 3

    return PreparedE2EProject(
        root=project,
        trimmed=trimmed,
        trimmed_info=trimmed_info,
        frames_json=frames_json,
        frames=frames,
    )


@pytest.fixture
def served_ui() -> Callable[[Path], AbstractContextManager[str]]:
    @contextmanager
    def _served(project: Path) -> Iterator[str]:
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Project.load(project)))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    return _served
