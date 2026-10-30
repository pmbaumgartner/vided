from __future__ import annotations

import json
import mimetypes
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .config import FrameSettings
from .frames import frames_are_current, generate_frames
from .project import Project, read_json
from .redactions import apply_editor_view, editor_view, load_redactions, save_redactions

STATIC_DIR = Path(__file__).parent / "static"


def _json_response(handler: BaseHTTPRequestHandler, payload: Any, status: int = 200) -> None:
    raw = json.dumps(payload, indent=2).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def _error(handler: BaseHTTPRequestHandler, status: int, message: str) -> None:
    _json_response(handler, {"error": message}, status=status)


def _safe_join(base: Path, relative: str) -> Path | None:
    relative = unquote(relative).lstrip("/")
    candidate = (base / relative).resolve()
    try:
        candidate.relative_to(base.resolve())
    except ValueError:
        return None
    return candidate


def make_handler(project_root: Path):
    p = Project.load(project_root).paths

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            print(f"[ui] {self.address_string()} - {format % args}")

        def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            parsed = urlparse(self.path)
            route = parsed.path
            try:
                if route == "/" or route == "/index.html":
                    self._send_file(STATIC_DIR / "index.html")
                elif route.startswith("/static/"):
                    file = _safe_join(STATIC_DIR, route.removeprefix("/static/"))
                    if file is None:
                        _error(self, 400, "Invalid static path")
                    else:
                        self._send_file(file)
                elif route.startswith("/frames/"):
                    file = _safe_join(p.frames_dir, route.removeprefix("/frames/"))
                    if file is None:
                        _error(self, 400, "Invalid frame path")
                    else:
                        self._send_file(file)
                elif route == "/api/project":
                    self._send_project()
                elif route == "/api/redactions":
                    project = Project.load(p.root)
                    _json_response(self, editor_view(load_redactions(project), project.timeline))
                elif route == "/api/health":
                    _json_response(self, {"ok": True})
                else:
                    _error(self, 404, f"Not found: {route}")
            except Exception as exc:  # intentionally broad for a local dev server
                _error(self, 500, str(exc))

        def do_POST(self) -> None:  # noqa: N802
            self._handle_write()

        def do_PUT(self) -> None:  # noqa: N802
            self._handle_write()

        def _handle_write(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/api/redactions":
                _error(self, 404, f"Not found: {parsed.path}")
                return
            # Check authority against the actual local endpoint, not an attacker-controlled
            # Host. JSON excludes browser-simple writes; any supplied Origin must match.
            address, port = self.connection.getsockname()[:2]
            hosts = {address}
            if address == "127.0.0.1":
                hosts.add("localhost")
            authorities = {f"{host}:{port}" for host in hosts}
            if port == 80:
                authorities.update(hosts)
            authority = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            if authority not in authorities or (
                origin is not None and origin != f"http://{authority}"
            ):
                _error(self, 403, "Redaction writes require the UI's own origin")
                return
            if self.headers.get_content_type() != "application/json":
                _error(self, 415, "Redaction writes require application/json")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8")
                payload = json.loads(body)
                project = Project.load(p.root)
                document = apply_editor_view(payload, load_redactions(project), project.timeline)
                save_redactions(project, document)
                _json_response(self, editor_view(document, project.timeline))
            except Exception as exc:
                _error(self, 400, str(exc))

        def _send_project(self) -> None:
            project = Project.load(p.root)
            frames = read_json(p.frames_json, default={"frames": []})
            redactions = editor_view(load_redactions(project), project.timeline)
            _json_response(self, {"frames": frames, **redactions})

        def _send_file(self, path: Path) -> None:
            if not path.exists() or not path.is_file():
                _error(self, 404, f"File not found: {path.name}")
                return
            content_type, _ = mimetypes.guess_type(str(path))
            content_type = content_type or "application/octet-stream"
            raw = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return Handler


def create_server(
    project_root: Path, *, host: str = "127.0.0.1", port: int = 8765
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(project_root))


def ensure_ui_frames(
    project_root: Path,
    *,
    interval_seconds: float | None = None,
    thumbnail_width: int | None = None,
    regenerate: bool = False,
) -> Path | None:
    project = Project.load(project_root)
    frames = project.config.frames
    settings = FrameSettings(
        frames.interval_seconds if interval_seconds is None else interval_seconds,
        frames.thumbnail_width if thumbnail_width is None else thumbnail_width,
    )
    if not regenerate and frames_are_current(project, settings):
        return None

    if project.paths.frames_json.exists():
        print("Regenerating thumbnails before opening the UI.")
    else:
        print("Frames not found. Generating thumbnails before opening the UI.")
    return generate_frames(project, settings=settings, overwrite=True)


def run_ui(
    project_root: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    frame_interval: float | None = None,
    thumbnail_width: int | None = None,
    regenerate_frames: bool = False,
) -> None:
    ensure_ui_frames(
        project_root,
        interval_seconds=frame_interval,
        thumbnail_width=thumbnail_width,
        regenerate=regenerate_frames,
    )

    server = create_server(project_root, host=host, port=port)
    url = f"http://{host}:{port}/"
    print(f"Serving annotation UI at {url}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping UI server.")
    finally:
        server.server_close()
