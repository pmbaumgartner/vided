"""The local redaction UI and its JSON API.

GET /api/project    {"frames": [...], "frame_interval": seconds, "document": <editor document>}
PUT /api/redactions <editor document> -> the saved <editor document>

The editor document is redactions.editor_view(); its `video` and per-item
`effective_start`/`effective_end` are response-only and ignored on PUT. A PUT whose
`trim_id` names an earlier trim is refused with 409, since its output times have moved.
"""

from __future__ import annotations

import json
import mimetypes
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .config import FrameSettings
from .documents import read_document
from .errors import StaleDocumentError
from .frames import frames_are_current, generate_frames
from .project import Project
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


def make_handler(project: Project):
    # Each request reloads the project, so edits to its files are always current.
    p = project.paths

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            print(f"[ui] {self.address_string()} - {format % args}")

        def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            route = urlparse(self.path).path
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
                else:
                    _error(self, 404, f"Not found: {route}")
            except Exception as exc:  # A local server reports any failure to its own page.
                _error(self, 500, str(exc))

        def do_PUT(self) -> None:  # noqa: N802
            route = urlparse(self.path).path
            if route != "/api/redactions":
                _error(self, 404, f"Not found: {route}")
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
                current = Project.load(p.root)
                previous = load_redactions(current)
            except Exception as exc:
                _error(self, 500, str(exc))
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                document = apply_editor_view(payload, previous, current.timeline)
            except StaleDocumentError as exc:
                _error(self, 409, str(exc))
                return
            except ValueError as exc:  # Includes malformed JSON and invalid documents.
                _error(self, 400, str(exc))
                return
            except Exception as exc:
                _error(self, 500, str(exc))
                return
            try:
                save_redactions(current, document)
            except Exception as exc:
                _error(self, 500, str(exc))
                return
            _json_response(self, editor_view(document, current.timeline))

        def _send_project(self) -> None:
            current = Project.load(p.root)
            frames = read_document(p.frames_json) if p.frames_json.exists() else {}
            _json_response(
                self,
                {
                    "frames": frames.get("frames", []),
                    "frame_interval": frames.get("interval"),
                    "document": editor_view(load_redactions(current), current.timeline),
                },
            )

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
    project: Project, *, host: str = "127.0.0.1", port: int = 8765
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(project))


def ensure_ui_frames(project: Project, frames: FrameSettings, *, regenerate: bool = False) -> None:
    """Generate thumbnails unless current ones match `frames`."""
    if not regenerate and frames_are_current(project, frames):
        return
    if project.paths.frames_json.exists():
        print("Regenerating thumbnails before opening the UI.")
    else:
        print("Frames not found. Generating thumbnails before opening the UI.")
    generate_frames(project, frames=frames, overwrite=True)


def run_ui(
    project: Project,
    *,
    frames: FrameSettings,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    regenerate_frames: bool = False,
) -> None:
    """Serve the UI until Ctrl+C; `frames` are saved as the project's frame settings.

    Contact sheets then sample at the same interval as the UI's thumbnails.
    """
    if frames != project.config.frames:
        project = project.with_config(frames=frames)
        project.save()
    ensure_ui_frames(project, frames, regenerate=regenerate_frames)
    server = create_server(project, host=host, port=port)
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
