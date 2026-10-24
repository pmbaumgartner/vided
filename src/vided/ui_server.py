from __future__ import annotations

import json
import mimetypes
from math import isfinite
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .frames import generate_frames
from .project import project_paths, read_json, write_json
from .redactions import resolve_redactions, validate_redaction_document
from .errors import ValidationError
from .trim_timeline import project_timeline, timeline_fingerprint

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


def _redaction_payload(
    document: dict[str, Any], project: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Output-time editor DTO, deliberately distinct from the source document."""
    validate_redaction_document(document)
    timeline = project_timeline(project or {})
    items, resolved = [], []
    for item in document.get("redactions", []):
        interval = (
            timeline.project_interval(item["source_start"], item["source_end"])
            if timeline is not None
            else (item["source_start"], item["source_end"])
        )
        if interval is None:
            continue
        view = {k: v for k, v in item.items() if k not in ("source_start", "source_end")}
        view.update(selected_start_seconds=interval[0], selected_end_seconds=interval[1])
        items.append(view)
        effective = resolve_redactions({**document, "redactions": [item]}, timeline)[0]
        resolved.append(
            dict(effective_start_seconds=effective.start, effective_end_seconds=effective.end)
        )
    video = dict(document.get("video", {}))
    if timeline is not None:
        video["duration"] = timeline.output_duration
    return {
        "redactions": {**document, "timeline": "output", "video": video, "redactions": items},
        "resolved_redactions": resolved,
    }


def _source_document(
    payload: dict[str, Any], previous: dict[str, Any], project: dict[str, Any]
) -> dict[str, Any]:
    if payload.get("timeline") != "output":
        raise ValidationError("editor timeline must be output")
    timeline = project_timeline(project)
    old_views = _redaction_payload(previous, project)["redactions"]["redactions"]
    old = {item.get("id"): item for item in previous.get("redactions", [])}
    views = {item.get("id"): item for item in old_views}
    # Invisible, removed source intervals remain available for future retrims.
    items = [item for item in previous.get("redactions", []) if item.get("id") not in views]
    for item in payload.get("redactions", []):
        start, end = float(item["selected_start_seconds"]), float(item["selected_end_seconds"])
        if not isfinite(start) or not isfinite(end) or start < 0 or end <= start:
            raise ValidationError("output selection must be finite, non-negative and advancing")
        prior_view = views.get(item.get("id"))
        if prior_view is not None and (start, end) == (
            prior_view["selected_start_seconds"],
            prior_view["selected_end_seconds"],
        ):
            prior = old[item.get("id")]
            source_start, source_end = prior["source_start"], prior["source_end"]
        else:
            source_start = (
                timeline.inverse_point(start, boundary="start") if timeline is not None else start
            )
            source_end = (
                timeline.inverse_point(end, boundary="end") if timeline is not None else end
            )
        if source_start is None or source_end is None:
            raise ValidationError("selection is outside output timeline")
        clean = {
            k: v
            for k, v in item.items()
            if k not in ("selected_start_seconds", "selected_end_seconds")
        }
        clean.update(source_start=source_start, source_end=source_end)
        items.append(clean)
    result = {**previous, "defaults": payload.get("defaults", {}), "redactions": items}
    validate_redaction_document(result)
    return result


def make_handler(project_root: Path):
    p = project_paths(project_root)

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
                    _json_response(
                        self,
                        _redaction_payload(
                            read_json(
                                p.redactions_json, default={"timeline": "source", "redactions": []}
                            ),
                            read_json(p.project_json, default={}),
                        ),
                    )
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
                project = read_json(p.project_json, default={})
                previous = read_json(
                    p.redactions_json, default={"timeline": "source", "redactions": []}
                )
                document = _source_document(payload, previous, project)
                response = _redaction_payload(document, project)
                write_json(p.redactions_json, document)
                _json_response(self, response)
            except Exception as exc:
                _error(self, 400, str(exc))

        def _send_project(self) -> None:
            project = read_json(p.project_json, default={})
            frames = read_json(p.frames_json, default={"frames": []})
            redactions = read_json(
                p.redactions_json, default={"timeline": "source", "redactions": []}
            )
            _json_response(
                self,
                {
                    "project": project,
                    "frames": frames,
                    **_redaction_payload(redactions, project),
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
    project_root: Path, *, host: str = "127.0.0.1", port: int = 8765
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(project_root))


def _has_frame_images(frames_dir: Path) -> bool:
    return frames_dir.exists() and next(frames_dir.glob("frame_*.jpg"), None) is not None


def ensure_ui_frames(
    project_root: Path,
    *,
    interval_seconds: float | None = None,
    thumbnail_width: int | None = None,
    regenerate: bool = False,
) -> Path | None:
    p = project_paths(project_root)
    if not p.project_json.exists():
        raise FileNotFoundError(f"Project not found: {p.project_json}")

    has_images = _has_frame_images(p.frames_dir)
    has_frame_options = interval_seconds is not None or thumbnail_width is not None
    project = read_json(p.project_json)
    timeline = project_timeline(project)
    fingerprint = timeline_fingerprint(timeline) if timeline is not None else None
    frames = read_json(p.frames_json, default={})
    same_timeline = frames.get("trim_timeline") == fingerprint
    if (
        p.frames_json.exists()
        and has_images
        and not regenerate
        and not has_frame_options
        and same_timeline
    ):
        return None

    if p.frames_json.exists() and has_images:
        print("Regenerating thumbnails before opening the UI.")
    else:
        print("Frames not found. Generating thumbnails before opening the UI.")
    return generate_frames(
        project_root,
        interval_seconds=interval_seconds,
        thumbnail_width=thumbnail_width,
        overwrite=has_images,
    )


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
