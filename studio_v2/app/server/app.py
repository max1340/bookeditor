# -*- coding: utf-8 -*-
"""Тонкий локальный HTTP/SSE сервер Studio v2 поверх app.core.

Слушает только loopback. Раздаёт frontend/, выполняет REST-маршруты
из routes.py и отдаёт события прогресса через SSE /api/events
(поверх прежнего poll_events с coalescing в StudioService).
"""

from __future__ import annotations

import atexit
import hashlib
import json
import mimetypes
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import routes as _routes
from .state import StudioService, make_import_issue
from ..core import i18n as _i18n

try:  # app/server может импортировать app/core
    from ..core.library import sanitize_fs_name as _core_sanitize_fs_name
except Exception:  # pragma: no cover - защитный фолбэк
    _core_sanitize_fs_name = None

_WIN_FORBIDDEN_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE_RE = re.compile(r"\s+")
_WIN_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _sanitize_fs_name(raw: str, fallback: str = "book", max_len: int = 80) -> str:
    """Санитизация имени файла: core-реализация или локальный безопасный аналог."""
    if _core_sanitize_fs_name is not None:
        try:
            return _core_sanitize_fs_name(raw, fallback=fallback, max_len=max_len)
        except Exception:
            pass
    s = _WIN_FORBIDDEN_RE.sub(" ", str(raw or ""))
    s = _WHITESPACE_RE.sub(" ", s).strip(" .")
    if max_len > 0 and len(s) > max_len:
        s = s[:max_len].strip(" .")
    if not s:
        return fallback
    stem = s.split(".")[0].strip().upper()
    if s.upper() in _WIN_RESERVED_NAMES or stem in _WIN_RESERVED_NAMES:
        s = f"_{s}"
    return s


MAX_UPLOAD_FILE_BYTES = 200 * 1024 * 1024
MAX_UPLOAD_REQUEST_BYTES = 1024 * 1024 * 1024
UPLOAD_TTL_SECONDS = 24 * 3600
_UPLOAD_DIR_PREFIX = "fb2-repair-upload-"


class _BodyTooLarge(Exception):
    """Тело запроса превышает допустимый лимит."""


class _BodyReadError(Exception):
    """Не удалось корректно прочитать тело запроса."""


class _UploadTooLarge(Exception):
    """Файл превышает допустимый лимит размера."""


class _MultipartPart:
    """Часть multipart/form-data с полями name/filename/content_type/data/error."""

    __slots__ = ("name", "filename", "content_type", "data", "error")

    def __init__(
        self,
        name: str = "",
        filename: str = "",
        content_type: str = "",
        data: bytes = b"",
        error: str = "",
    ) -> None:
        self.name = name
        self.filename = filename
        self.content_type = content_type
        self.data = data
        self.error = error

    def __getitem__(self, key: str):
        return getattr(self, key)

    def get(self, key: str, default=None):
        return getattr(self, key, default)

    def keys(self) -> tuple[str, ...]:
        return ("name", "filename", "content_type", "data", "error")

    def items(self):
        return [(k, getattr(self, k)) for k in self.keys()]

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.keys()}


def _split_header_params(value: str) -> list[str]:
    """Делит заголовок по ';' с учётом кавычек и экранирования."""
    items: list[str] = []
    buf: list[str] = []
    in_quote = False
    escape = False
    for ch in value:
        if escape:
            buf.append(ch)
            escape = False
            continue
        if ch == "\\" and in_quote:
            escape = True
            continue
        if ch == '"':
            in_quote = not in_quote
            buf.append(ch)
            continue
        if ch == ";" and not in_quote:
            items.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    items.append("".join(buf))
    return items


def _unquote_header_value(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        inner = value[1:-1]
        out: list[str] = []
        escape = False
        for ch in inner:
            if escape:
                out.append(ch)
                escape = False
            elif ch == "\\":
                escape = True
            else:
                out.append(ch)
        if escape:
            out.append("\\")
        return "".join(out)
    return value


def _parse_header_params(value: str) -> tuple[str, dict[str, str]]:
    """Возвращает (основное значение, {параметр: значение}) для заголовка."""
    items = _split_header_params(value or "")
    main = items[0].strip() if items else ""
    params: dict[str, str] = {}
    for item in items[1:]:
        if "=" not in item:
            continue
        key, val = item.split("=", 1)
        key = key.strip().lower()
        if not key:
            continue
        params[key] = _unquote_header_value(val)
    return main, params


def _decode_rfc5987(value: str) -> str:
    """Декодирует значение filename* по RFC 5987 (charset'lang'percent-encoded)."""
    parts = value.split("'", 2)
    if len(parts) == 3:
        charset, _lang, encoded = parts
    else:
        charset, encoded = "utf-8", value
    charset = (charset or "utf-8").strip() or "utf-8"
    try:
        raw = urllib.parse.unquote_to_bytes(encoded)
    except Exception:
        raw = encoded.encode("utf-8", "replace")
    try:
        return raw.decode(charset, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


def _basename_any(filename: str) -> str:
    """Оставляет только имя файла, отбрасывая пути Windows/POSIX."""
    name = (filename or "").replace("\\", "/").split("/")[-1]
    return name.replace("\x00", "").strip()


def _decode_header_bytes(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", "replace")


def _extract_boundary(content_type: str) -> str:
    _main, params = _parse_header_params(content_type or "")
    boundary = params.get("boundary", "").strip()
    return boundary


def _parse_multipart(body: bytes, content_type: str) -> list[_MultipartPart]:
    """Разбор multipart/form-data с поддержкой filename* (RFC 5987) и UTF-8."""
    boundary = _extract_boundary(content_type)
    if not boundary:
        return []
    delimiter = b"--" + boundary.encode("utf-8", "ignore")
    out: list[_MultipartPart] = []
    for chunk in body.split(delimiter)[1:]:
        if chunk.startswith(b"--"):
            break  # закрывающий boundary
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        elif chunk.startswith(b"\n"):
            chunk = chunk[1:]
        if not chunk:
            continue
        if b"\r\n\r\n" in chunk:
            head, data = chunk.split(b"\r\n\r\n", 1)
        elif b"\n\n" in chunk:
            head, data = chunk.split(b"\n\n", 1)
        else:
            out.append(_MultipartPart(error="malformed_part"))
            continue
        if data.endswith(b"\r\n"):
            data = data[:-2]
        elif data.endswith(b"\n"):
            data = data[:-1]
        head_text = _decode_header_bytes(head)
        headers: dict[str, str] = {}
        for line in head_text.replace("\r\n", "\n").split("\n"):
            if not line.strip():
                continue
            if ":" not in line:
                continue
            hname, hval = line.split(":", 1)
            headers[hname.strip().lower()] = hval.strip()
        disposition = headers.get("content-disposition", "")
        if not disposition:
            out.append(_MultipartPart(error="missing_content_disposition", data=data))
            continue
        _disp_type, disp_params = _parse_header_params(disposition)
        name = disp_params.get("name", "")
        filename = ""
        if "filename*" in disp_params:
            filename = _decode_rfc5987(disp_params["filename*"])
        elif "filename" in disp_params:
            filename = disp_params["filename"]
        filename = _basename_any(filename)
        out.append(_MultipartPart(
            name=name,
            filename=filename,
            content_type=headers.get("content-type", ""),
            data=data,
        ))
    return out


def _read_request_body(handler, max_bytes: int) -> bytes:
    """Читает тело запроса потоково с поддержкой chunked и лимитом размера."""
    transfer_encoding = (handler.headers.get("Transfer-Encoding") or "").lower()
    if "chunked" in transfer_encoding:
        chunks: list[bytes] = []
        total = 0
        while True:
            line = handler.rfile.readline(65537)
            if not line:
                raise _BodyReadError("Неожиданный конец chunked-потока")
            size_token = line.split(b";", 1)[0].strip()
            try:
                size = int(size_token, 16)
            except ValueError:
                raise _BodyReadError("Некорректный размер chunk")
            if size == 0:
                while True:
                    trailer = handler.rfile.readline(65537)
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                break
            total += size
            if total > max_bytes:
                raise _BodyTooLarge("Размер запроса превышает допустимый лимит")
            data = handler.rfile.read(size)
            if len(data) < size:
                raise _BodyReadError("Неполный chunk")
            chunks.append(data)
            handler.rfile.read(2)  # CRLF после chunk
        return b"".join(chunks)
    raw_length = handler.headers.get("Content-Length")
    if raw_length is None:
        return b""
    try:
        length = int(raw_length)
    except (TypeError, ValueError):
        raise _BodyReadError("Некорректный Content-Length")
    if length <= 0:
        return b""
    if length > max_bytes:
        raise _BodyTooLarge("Размер запроса превышает допустимый лимит")
    chunks = []
    remaining = length
    while remaining > 0:
        chunk = handler.rfile.read(min(remaining, 1024 * 1024))
        if not chunk:
            raise _BodyReadError("Соединение закрыто до чтения тела запроса")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _sanitize_upload_name(filename: str) -> str:
    """Безопасное имя файла для временного хранилища загрузок."""
    raw = _basename_any(filename)
    if not raw:
        return "book.fb2"
    p = Path(raw)
    suffix = p.suffix
    stem = p.stem if suffix else p.name
    if suffix and len(suffix) > 12:
        suffix = ""
    safe_stem = _sanitize_fs_name(stem, fallback="book", max_len=80)
    safe_suffix = "".join(ch for ch in suffix if ch.isalnum() or ch == ".")[:12]
    if safe_suffix and not safe_suffix.startswith("."):
        safe_suffix = "." + safe_suffix
    return (safe_stem + safe_suffix) or "book.fb2"


class _UploadStore:
    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix=_UPLOAD_DIR_PREFIX))
        self._counter = 0
        self._lock = threading.Lock()
        atexit.register(self.cleanup)
        self._sweep_stale()

    def _sweep_stale(self) -> None:
        """Удаляет старые временные каталоги загрузок (TTL)."""
        try:
            root = Path(tempfile.gettempdir())
            now = time.time()
            for entry in root.iterdir():
                if not entry.is_dir():
                    continue
                if not entry.name.lower().startswith(_UPLOAD_DIR_PREFIX):
                    continue
                if entry.resolve() == self.dir.resolve():
                    continue
                try:
                    if now - entry.stat().st_mtime > UPLOAD_TTL_SECONDS:
                        shutil.rmtree(entry, ignore_errors=True)
                except OSError:
                    continue
        except Exception:
            pass

    def cleanup(self) -> None:
        try:
            shutil.rmtree(self.dir, ignore_errors=True)
        except Exception:
            pass

    def save(self, filename: str, data: bytes) -> Path:
        if len(data) > MAX_UPLOAD_FILE_BYTES:
            limit_mb = MAX_UPLOAD_FILE_BYTES // (1024 * 1024)
            raise _UploadTooLarge(f"Файл больше {limit_mb} МБ")
        safe = _sanitize_upload_name(filename)
        with self._lock:
            self._counter += 1
            target = self.dir / f"{self._counter:03d}_{safe}"
        try:
            with open(target, "wb") as fh:
                for offset in range(0, len(data), 1024 * 1024):
                    fh.write(data[offset:offset + 1024 * 1024])
        except Exception:
            try:
                target.unlink()
            except OSError:
                pass
            raise
        return target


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


STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
    ".ico": "image/x-icon",
}


def make_handler(service: StudioService, frontend_dir: Path):
    upload_store = _UploadStore()
    # Номер последнего SSE-подключения (список — чтобы менять из вложенных функций).
    _sse_generation = [0]
    _sse_lock = threading.Lock()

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
                self._send_json(403, {"ok": False, "message": _i18n.tr("http.forbidden", service._lang())})
                return
            if not target.is_file():
                self._send_json(404, {"ok": False, "message": _i18n.tr("http.not_found", service._lang())})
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
            # Новое подключение вытесняет прежние: устаревший поток (окно перезагрузили)
            # больше не забирает события из общей очереди.
            with _sse_lock:
                _sse_generation[0] += 1
                my_gen = _sse_generation[0]

            def _is_current() -> bool:
                return _sse_generation[0] == my_gen

            last_heartbeat = time.monotonic()
            try:
                while _is_current():
                    events = service.wait_for_events(timeout=1.0, is_current=_is_current)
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

        def _handle_upload(self) -> None:
            issues: list[dict] = []
            try:
                raw = _read_request_body(self, MAX_UPLOAD_REQUEST_BYTES)
            except _BodyTooLarge as exc:
                self.close_connection = True
                issues.append(make_import_issue(
                    "rejected", "", "", "too_large", str(exc), stage="upload",
                ))
                self._send_json(413, {
                    "ok": False,
                    "message": _i18n.tr("http.upload_too_large", service._lang()),
                    "issues": issues,
                })
                return
            except _BodyReadError as exc:
                self.close_connection = True
                issues.append(make_import_issue(
                    "error", "", "", "read_failed", str(exc), stage="upload",
                ))
                self._send_json(400, {
                    "ok": False,
                    "message": _i18n.tr("http.bad_body", service._lang()),
                    "issues": issues,
                })
                return
            content_type = self.headers.get("Content-Type", "")
            parts = _parse_multipart(raw, content_type)
            if not parts and raw:
                issues.append(make_import_issue(
                    "rejected", "", "", "missing_boundary",
                    "Некорректный multipart-запрос: не найден boundary", stage="upload",
                ))
            paths: list[str] = []
            uploaded: list[dict] = []
            precomputed_hashes: dict[str, str] = {}
            for part in parts:
                if part.error:
                    issues.append(make_import_issue(
                        "rejected", "", part.filename or part.name, part.error,
                        "Не удалось разобрать часть multipart-запроса", stage="upload",
                    ))
                    continue
                if not part.filename:
                    continue
                if not part.data:
                    issues.append(make_import_issue(
                        "rejected", "", part.filename, "empty_file",
                        "Файл пуст", stage="upload",
                    ))
                    continue
                try:
                    target = upload_store.save(part.filename, part.data)
                except _UploadTooLarge as exc:
                    issues.append(make_import_issue(
                        "rejected", "", part.filename, "too_large", str(exc), stage="upload",
                    ))
                    continue
                except OSError as exc:
                    issues.append(make_import_issue(
                        "error", "", part.filename, "save_failed",
                        f"Не удалось сохранить файл: {exc}", stage="upload",
                    ))
                    continue
                sha = hashlib.sha256(part.data).hexdigest()
                paths.append(str(target))
                precomputed_hashes[str(target)] = sha
                uploaded.append({
                    "name": part.filename,
                    "size": len(part.data),
                    "sha256": sha,
                })
            if not paths:
                if not issues:
                    issues.append(make_import_issue(
                        "rejected", "", "", "no_files", "Файлы не получены", stage="upload",
                    ))
                self._send_json(400, {
                    "ok": False,
                    "message": _i18n.tr("http.no_files", service._lang()),
                    "issues": issues,
                })
                return
            code, payload = _routes.dispatch(
                service,
                "POST",
                "/api/books/add-paths",
                {"paths": paths, "source": "upload", "precomputed_hashes": precomputed_hashes},
            )
            if isinstance(payload, dict):
                payload = dict(payload)
                payload["uploaded"] = uploaded
                payload["upload_issues"] = issues
            self._send_json(code, payload)

        def do_POST(self):  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            if path == "/api/books/upload":
                self._handle_upload()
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
