# -*- coding: utf-8 -*-
"""Тонкий локальный HTTP/SSE сервер Studio v2 поверх app.core.

Слушает только loopback. Раздаёт frontend/, выполняет REST-маршруты
из routes.py и отдаёт события прогресса через SSE /api/events
(поверх прежнего poll_events с coalescing в StudioService).
"""

from __future__ import annotations

import json
import mimetypes
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import routes as _routes
from .state import StudioService


def get_frontend_dir() -> Path:
    """Каталог фронтенда с учётом PyInstaller (_MEIPASS/frontend)."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.extend([Path(meipass) / "frontend", Path(meipass) / "web_assets"])
    candidates.append(Path(__file__).resolve().parents[2] / "frontend")
    for cand in candidates:
        if (cand / "index.html").is_file():
            return cand
    return candidates[-1]


def _parse_multipart(body: bytes, content_type: str) -> list[tuple[str, bytes]]:
    """Минимальный multipart/form-data парсер для браузерного fallback-загрузки."""
    match = None
    for part in (content_type or "").split(";"):
        part = part.strip()
        if part.startswith("boundary="):
            match = part[len("boundary="):].strip().strip('"')
            break
    if not match:
        return []
    boundary = b"--" + match.encode("utf-8", "ignore")
    out: list[tuple[str, bytes]] = []
    for chunk in body.split(boundary):
        if b"\r\n\r\n" not in chunk:
            continue
        head, data = chunk.split(b"\r\n\r\n", 1)
        head_text = head.decode("utf-8", "ignore")
        filename = ""
        for token in head_text.replace('"', " ").split(";"):
            token = token.strip()
            if token.startswith("filename="):
                filename = token.split("=", 1)[1].strip()
        if not filename:
            continue
        payload = data
        if payload.endswith(b"\r\n"):
            payload = payload[:-2]
        out.append((Path(filename).name, payload))
    return out


class _UploadStore:
    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="fb2-repair-upload-"))
        self._counter = 0
        self._lock = threading.Lock()

    def save(self, filename: str, data: bytes) -> Path:
        safe = Path(filename or "book.fb2").name or "book.fb2"
        with self._lock:
            self._counter += 1
            target = self.dir / f"{self._counter:03d}_{safe}"
        target.write_bytes(data)
        return target


STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
    ".ico": "image/x-icon",
}


def make_handler(service: StudioService, frontend_dir: Path):
    upload_store = _UploadStore()

    class Handler(BaseHTTPRequestHandler):
        server_version = "FB2RepairStudio/1.0"
        protocol_version = "HTTP/1.1"

        # Тихий лог сервера: в журнал приложения пишет diagnostics.
        def log_message(self, fmt, *args):  # noqa: A003 - имя базового класса
            return

        def _send(self, code: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_json(self, code: int, payload: dict) -> None:
            self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception:
                return {}
            return parsed if isinstance(parsed, dict) else {}

        def _serve_static(self, rel: str) -> None:
            root = Path(frontend_dir).resolve()
            target = (root / rel).resolve()
            if not str(target).startswith(str(root)):
                self._send_json(403, {"ok": False, "message": "Запрещено"})
                return
            if not target.is_file():
                self._send_json(404, {"ok": False, "message": "Файл не найден"})
                return
            data = target.read_bytes()
            ctype = STATIC_TYPES.get(target.suffix.lower()) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            self._send(200, data, ctype)

        def _serve_events(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            last_heartbeat = time.monotonic()
            try:
                while True:
                    events = service.wait_for_events(timeout=1.0)
                    if events:
                        for ev in events:
                            line = "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
                            self.wfile.write(line.encode("utf-8"))
                        self.wfile.flush()
                        last_heartbeat = time.monotonic()
                    elif time.monotonic() - last_heartbeat >= 15.0:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        last_heartbeat = time.monotonic()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def do_GET(self):  # noqa: N802 - имя базового класса
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            query = dict(urllib.parse.parse_qsl(parsed.query))
            if path == "/api/events":
                self._serve_events()
                return
            if path.startswith("/api/"):
                code, payload = _routes.dispatch(service, "GET", path, None, query)
                self._send_json(code, payload)
                return
            rel = path.lstrip("/") or "index.html"
            self._serve_static(rel)

        def do_HEAD(self):  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            if path.startswith("/api/"):
                code, payload = _routes.dispatch(service, "GET", path)
                self._send_json(code, payload)
                return
            self._serve_static(path.lstrip("/") or "index.html")

        def do_POST(self):  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            if path == "/api/books/upload":
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b""
                files = _parse_multipart(raw, self.headers.get("Content-Type", ""))
                paths = [str(upload_store.save(name, data)) for name, data in files if data]
                if not paths:
                    self._send_json(400, {"ok": False, "message": "Файлы не получены"})
                    return
                code, payload = _routes.dispatch(service, "POST", "/api/books/add-paths", {"paths": paths})
                self._send_json(code, payload)
                return
            body = self._read_json()
            code, payload = _routes.dispatch(service, "POST", path, body)
            self._send_json(code, payload)

        def do_OPTIONS(self):  # noqa: N802
            # CORS только для того же loopback-origin (браузерный режим на 127.0.0.1).
            origin = self.headers.get("Origin") or ""
            host = self.headers.get("Host") or ""
            allowed = ""
            try:
                o = urllib.parse.urlparse(origin)
                if o.netloc and o.netloc == host and o.hostname in ("127.0.0.1", "localhost", "::1"):
                    allowed = origin
            except Exception:
                allowed = ""
            self.send_response(204)
            if allowed:
                self.send_header("Access-Control-Allow-Origin", allowed)
                self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Content-Length", "0")
            self.end_headers()

    Handler.service = service  # type: ignore[attr-defined]
    Handler.frontend_dir = Path(frontend_dir)  # type: ignore[attr-defined]
    return Handler


def create_server(
    service: StudioService | None = None,
    frontend_dir: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
) -> ThreadingHTTPServer:
    """Создать локальный сервер (порт 0 — свободный); не запускает serve_forever."""
    if service is None:
        service = StudioService()
    root = Path(frontend_dir) if frontend_dir is not None else get_frontend_dir()
    handler = make_handler(service, root)
    server = ThreadingHTTPServer((host, int(port)), handler)
    server.daemon_threads = True
    server.service = service  # type: ignore[attr-defined]
    server.frontend_dir = root  # type: ignore[attr-defined]
    return server
