from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
import importlib
import json
from pathlib import Path
import shutil
import subprocess
import threading
import wave

import pytest
from PIL import Image

from helpers import BasicProject, basic_project_at, video_info, write_trim_timeline
from vided.trim_timeline import TrimSegment
from vided.ffmpeg import VideoInfo, probe_media
from vided.config import FrameSettings
from vided.frames import generate_frames
from vided.project import Project, create_project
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
    trimmed_info: VideoInfo
    frames_json: Path
    frames: list[dict[str, object]]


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


@pytest.fixture
def media_commands(monkeypatch) -> list[list[str]]:
    """Fake external media I/O while keeping planning, rendering and persistence real."""
    commands: list[list[str]] = []

    def run(command, *, dry_run=False, output="none"):
        commands.append(list(command))
        audio = b"\x00\x20" * (16000 * 20)
        if output == "bytes":
            return subprocess.CompletedProcess(command, 0, audio, b"")
        if not dry_run:
            destination = Path(command[-1])
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.suffix == ".wav":
                duration = 65 if destination.name == "transcribe.wav" else 20
                with wave.open(str(destination), "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(16000)
                    wav.writeframes(b"\x00\x20" * (16000 * duration))
            elif destination.suffix in {".jpg", ".png"}:
                width = 640
                if "-vf" in command:
                    width = int(command[command.index("-vf") + 1].split("=")[1].split(":")[0])
                Image.new("RGB", (width, width * 9 // 16), "navy").save(destination)
            else:
                codec = command[command.index("-c:v") + 1] if "-c:v" in command else "copy"
                destination.write_bytes(b"e" * (64 if codec == "libx265" else 128))
        return subprocess.CompletedProcess(command, 0, "", "")

    for name in (
        "ffmpeg",
        "project",
        "audio_activity",
        "trimmer",
        "render",
        "encoding",
        "compression",
        "frames",
        "contact_sheet",
        "audio_preview",
        "vad",
    ):
        module = importlib.import_module(f"vided.{name}")
        if hasattr(module, "ensure_tool"):
            monkeypatch.setattr(module, "ensure_tool", lambda tool: tool)
        if hasattr(module, "probe_media"):
            monkeypatch.setattr(
                module,
                "probe_media",
                lambda path: video_info(
                    path, duration=20, audio_sample_rate=16000, audio_channels=1
                ),
            )
        if hasattr(module, "run_command"):
            monkeypatch.setattr(module, "run_command", run)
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
    created = create_project(fixture, project, copy_input=False)
    trimmed = run_trim_plan(plan_trim(created), overwrite=True).path
    trimmed_info = probe_media(trimmed)
    frames_json = generate_frames(
        Project.load(project),
        settings=FrameSettings(interval_seconds=5.0, thumbnail_width=160),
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
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(project))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    return _served
