# -*- coding: utf-8 -*-
"""Read-only проверка целостности библиотеки (этап 17 плана 2.16).

Модуль строго ничего не пишет, не переименовывает и не удаляет на диске:
- ``library.json`` читается напрямую (без карантина из ``LibraryStore``);
- проверяются связи индекса, ожидаемые пути, известные хеши, форматы
  FB2/XML, EPUB/ZIP (с лимитами ``EpubArchive``) и AZW3, черновики,
  рабочие копии, сессии, эталоны, перемещения, остаточные ``.part``/``.tmp``
  и недоступные тома;
- версии одного произведения (``work_id``) проверяются независимо;
- отсутствующий необязательный исходник при живой готовой книге не считается потерей;
- журнал намерений ``recovery/`` оценивается через ``recovery.classify``
  (если модуль доступен) с read-only ``probe``.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib
import json
import os
import re
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from lxml import etree

from . import diskspace
from .formats import registry as fmt_registry
from .formats import xsd as fb2_xsd
from .formats._staging import win_long_path
from .formats.epub_native.archive import (
    MAX_MEMBER_BYTES,
    MAX_TOTAL_BYTES,
    EpubArchive,
    safe_xml_parser,
)
from .formats.epub_native.errors import NativeEpubError
from .formats.epub_native.projection import ATTR_SIG, make_sig
from .formats.export import azw3 as azw3_export
from .i18n import normalize_lang, tr
from .library import normalize_author_display, sanitize_fs_name

# Локальное определение winerror без зависимости от сторонних модулей
_WIN_UNAVAILABLE_EXACT = (21, 53, 67, 1231)
_BOOK_EXTENSIONS = (".fb2", ".epub", ".azw3", ".fb2.zip")
_MAX_ORPHAN_DEPTH = 6
_READ_CHUNK = 256 * 1024
_CORRUPT_INDEX_RE = re.compile(r"^library\.corrupt-.*\.json$", re.IGNORECASE)
_INTENT_FILE_RE = re.compile(r"^op-.*\.json$", re.IGNORECASE)


class IntegrityCancelled(Exception):
    """Проверка прервана пользователем."""


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise IntegrityCancelled()


def _norm_abs(path: Path | str) -> str:
    raw = os.fspath(path)
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    try:
        return os.path.normcase(os.path.abspath(raw))
    except (OSError, ValueError):
        return os.path.normcase(raw)


def _is_within(child: Path | str, parent: Path | str, *, strict: bool = False) -> bool:
    c, p = _norm_abs(child), _norm_abs(parent)
    if c == p:
        return not strict
    return c.startswith(p.rstrip("\\/") + os.sep)


def _volume_label(path: Path | str) -> str:
    try:
        vol = diskspace.volume_of(path)
        if vol.label:
            return vol.label
    except Exception:
        pass
    raw = str(path or "")
    drv = os.path.splitdrive(raw)[0]
    return drv or "?"


def _is_unavailable_oserror(exc: BaseException) -> bool:
    if diskspace.is_no_space(exc):
        return False
    winerr = getattr(exc, "winerror", None)
    if winerr in _WIN_UNAVAILABLE_EXACT:
        return True
    return getattr(exc, "errno", None) in diskspace._ERRNO_UNAVAILABLE


def _probe_path(path: Path | str) -> tuple[str, os.stat_result | None, str]:
    """Определяет состояние пути без записи на диск.

    Возвращает ``(status, stat_result_or_none, volume_label)``, где ``status``:
    ``"file" | "dir" | "missing" | "unavailable" | "permission" | "error"``.
    """
    vol = diskspace.volume_of(path)
    label = vol.label or _volume_label(path)
    if not vol.probe:
        return "unavailable", None, label
    lp = win_long_path(path)
    try:
        st = os.stat(lp)
    except PermissionError:
        return "permission", None, label
    except FileNotFoundError:
        return "missing", None, label
    except OSError as exc:
        if _is_unavailable_oserror(exc):
            return "unavailable", None, label
        return "error", None, label
    import stat as _stat

    if _stat.S_ISDIR(st.st_mode):
        return "dir", st, label
    if _stat.S_ISREG(st.st_mode):
        return "file", st, label
    return "error", st, label


def _make_issue(
    code: str,
    severity: str,
    *,
    path: str = "",
    detail: str = "",
    params: dict[str, Any] | None = None,
    lang: str = "ru",
) -> dict[str, Any]:
    clean_params = dict(params or {})
    return {
        "code": code,
        "severity": severity,
        "path": str(path or ""),
        "detail": str(detail or ""),
        "params": clean_params,
        "message": tr(f"integrity.{code}", lang, **clean_params),
    }


def _localize_issue_dict(issue: dict[str, Any], lang: str) -> dict[str, Any]:
    out = dict(issue)
    code = str(out.get("code") or "")
    params = out.get("params") if isinstance(out.get("params"), dict) else {}
    out["message"] = tr(f"integrity.{code}", lang, **params)
    return out


def empty_state(lang: str = "ru") -> dict[str, Any]:
    """Пустой снимок состояния проверки до первого запуска."""
    return {
        "running": False,
        "cancelling": False,
        "cancelled": False,
        "done": 0,
        "total": 0,
        "phase": "idle",
        "lang": normalize_lang(lang),
        "started_at": 0.0,
        "finished_at": 0.0,
        "summary": {
            "total": 0,
            "ok": 0,
            "warning": 0,
            "error": 0,
            "unavailable": 0,
            "extras": 0,
            "intents": 0,
            "index_errors": 0,
        },
        "index_issues": [],
        "books": [],
        "extras": [],
        "intents": [],
        "error": "",
    }


def localize_report(report: dict[str, Any], lang: str) -> dict[str, Any]:
    """Возвращает копию отчёта с переведёнными сообщениями под ``lang`` без повторного чтения диска."""
    norm = normalize_lang(lang)
    out = dict(report)
    out["lang"] = norm
    out["index_issues"] = [_localize_issue_dict(i, norm) for i in (report.get("index_issues") or ())]
    out["extras"] = [_localize_issue_dict(i, norm) for i in (report.get("extras") or ())]
    out["intents"] = [_localize_issue_dict(i, norm) for i in (report.get("intents") or ())]
    books_out: list[dict[str, Any]] = []
    for book in report.get("books") or ():
        b = dict(book)
        b["author_display"] = normalize_author_display(b.get("author"))
        b["issues"] = [_localize_issue_dict(i, norm) for i in (book.get("issues") or ())]
        books_out.append(b)
    out["books"] = books_out
    if isinstance(report.get("summary"), dict):
        out["summary"] = dict(report["summary"])
    return out


@dataclass
class _FormatReadResult:
    ok: bool
    code: str = ""
    detail: str = ""
    sha256: str = ""
    size: int = 0
    projection_sig: str = ""
    warnings: tuple[str, ...] = ()


def _read_bytes_limited(
    path: Path,
    *,
    max_bytes: int,
    cancel_event: threading.Event | None,
) -> tuple[bytes | None, str, str, int]:
    """Читает файл чанками с проверкой лимита и отмены. Возвращает ``(data, sha256, err_code, size)``."""
    lp = win_long_path(path)
    try:
        st = os.stat(lp)
    except PermissionError:
        return None, "", "output_permission", 0
    except FileNotFoundError:
        return None, "", "output_missing", 0
    except OSError as exc:
        return None, "", ("output_unavailable" if _is_unavailable_oserror(exc) else "output_unreadable"), 0

    if st.st_size > max_bytes:
        return None, "", "output_too_big", int(st.st_size)

    digest = hashlib.sha256()
    buf = bytearray()
    try:
        with open(lp, "rb") as fh:
            while True:
                _check_cancel(cancel_event)
                chunk = fh.read(_READ_CHUNK)
                if not chunk:
                    break
                if len(buf) + len(chunk) > max_bytes:
                    return None, "", "output_too_big", len(buf) + len(chunk)
                digest.update(chunk)
                buf.extend(chunk)
    except IntegrityCancelled:
        raise
    except PermissionError:
        return None, "", "output_permission", 0
    except OSError as exc:
        return None, "", ("output_unavailable" if _is_unavailable_oserror(exc) else "output_unreadable"), 0
    return bytes(buf), digest.hexdigest(), "", len(buf)


def _check_fb2_file(
    path: Path,
    *,
    cancel_event: threading.Event | None,
    corrupt_code: str = "output_corrupt_fb2",
) -> _FormatReadResult:
    raw, sha, err, size = _read_bytes_limited(path, max_bytes=MAX_MEMBER_BYTES, cancel_event=cancel_event)
    if raw is None:
        return _FormatReadResult(ok=False, code=err, size=size)
    if not raw.strip():
        return _FormatReadResult(ok=False, code=corrupt_code, detail="empty", sha256=sha, size=size)
    try:
        root = fb2_xsd._parse_xml_bytes(raw)
    except Exception as exc:
        return _FormatReadResult(ok=False, code=corrupt_code, detail=type(exc).__name__, sha256=sha, size=size)
    tag = root.tag.rsplit("}", 1)[-1].lower() if isinstance(root.tag, str) else ""
    if tag != "fictionbook":
        return _FormatReadResult(ok=False, code=corrupt_code, detail=f"root={tag}", sha256=sha, size=size)
    sig = str(root.get(ATTR_SIG) or "")
    return _FormatReadResult(ok=True, sha256=sha, size=size, projection_sig=sig)


def _check_epub_file(
    path: Path,
    *,
    cancel_event: threading.Event | None,
    corrupt_code: str = "output_corrupt_epub",
) -> _FormatReadResult:
    st_kind, st, _vol = _probe_path(path)
    if st_kind == "unavailable":
        return _FormatReadResult(ok=False, code="output_unavailable")
    if st_kind == "permission":
        return _FormatReadResult(ok=False, code="output_permission")
    if st_kind == "missing":
        return _FormatReadResult(ok=False, code="output_missing")
    if st_kind != "file" or st is None:
        return _FormatReadResult(ok=False, code="output_unreadable")
    file_size = int(st.st_size)

    try:
        arch = EpubArchive.open(path)
    except NativeEpubError as exc:
        code = "output_too_big" if exc.code == "too_big" else corrupt_code
        return _FormatReadResult(ok=False, code=code, detail=exc.code, size=file_size)
    except Exception as exc:
        return _FormatReadResult(ok=False, code=corrupt_code, detail=type(exc).__name__, size=file_size)

    warnings: list[str] = []
    try:
        _check_cancel(cancel_event)
        if any(iss.code == "unsafe_path" for iss in arch.issues):
            warnings.append("epub_unsafe_path")
        opf_member = arch.opf_member
        etree.fromstring(arch.read(opf_member), safe_xml_parser())

        total_uncompressed = 0
        for name in arch.names:
            _check_cancel(cancel_event)
            info = arch.infos[name]
            member_read = 0
            with arch._zf.open(info, "r") as zfh:
                while True:
                    _check_cancel(cancel_event)
                    chunk = zfh.read(_READ_CHUNK)
                    if not chunk:
                        break
                    member_read += len(chunk)
                    total_uncompressed += len(chunk)
                    if member_read > MAX_MEMBER_BYTES or total_uncompressed > MAX_TOTAL_BYTES:
                        return _FormatReadResult(
                            ok=False,
                            code="output_too_big",
                            detail=f"uncompressed>{MAX_TOTAL_BYTES}",
                            sha256=arch.sha256,
                            size=file_size,
                        )
        return _FormatReadResult(
            ok=True,
            sha256=arch.sha256,
            size=file_size,
            warnings=tuple(warnings),
        )
    except IntegrityCancelled:
        raise
    except NativeEpubError as exc:
        code = "output_too_big" if exc.code == "too_big" else corrupt_code
        return _FormatReadResult(ok=False, code=code, detail=exc.code, sha256=arch.sha256, size=file_size)
    except (zipfile.BadZipFile, OSError, etree.XMLSyntaxError, RuntimeError, ValueError, EOFError, zlib_error()) as exc:
        return _FormatReadResult(ok=False, code=corrupt_code, detail=type(exc).__name__, sha256=arch.sha256, size=file_size)
    finally:
        arch.close()


def zlib_error():
    import zlib
    return zlib.error


def _check_azw3_file(path: Path, *, cancel_event: threading.Event | None) -> _FormatReadResult:
    raw, sha, err, size = _read_bytes_limited(path, max_bytes=MAX_MEMBER_BYTES, cancel_event=cancel_event)
    if raw is None:
        return _FormatReadResult(ok=False, code=err, size=size)
    if len(raw) < 78 or raw[60:68] != b"BOOKMOBI":
        return _FormatReadResult(ok=False, code="output_corrupt_azw3", detail="not_bookmobi", sha256=sha, size=size)
    try:
        azw3_export.read_azw3(raw)
    except Exception as exc:
        return _FormatReadResult(ok=False, code="output_corrupt_azw3", detail=type(exc).__name__, sha256=sha, size=size)
    return _FormatReadResult(ok=True, sha256=sha, size=size)


def _check_session_file(path: Path, *, cancel_event: threading.Event | None) -> tuple[bool, bool, str]:
    """Проверяет ``sessions/<id>.json.gz``. Возвращает ``(ok, has_editor_xml, detail)``."""
    lp = win_long_path(path)
    buf = bytearray()
    try:
        with gzip.open(lp, "rb") as gz:
            while True:
                _check_cancel(cancel_event)
                chunk = gz.read(_READ_CHUNK)
                if not chunk:
                    break
                if len(buf) + len(chunk) > MAX_MEMBER_BYTES:
                    return False, False, "too_big"
                buf.extend(chunk)
        parsed = json.loads(bytes(buf).decode("utf-8"))
        if not isinstance(parsed, dict):
            return False, False, "not_dict"
        has_xml = bool(str(parsed.get("editor_xml") or "").strip())
        return True, has_xml, ""
    except IntegrityCancelled:
        raise
    except Exception as exc:
        return False, False, type(exc).__name__


def _read_index_raw(index_path: Path) -> tuple[list[dict], list[dict[str, Any]]]:
    """Читает ``library.json`` строго без записи карантина и без изменения диска."""
    issues: list[dict[str, Any]] = []
    if not index_path.exists():
        return [], issues
    try:
        raw_text = win_long_path(index_path).read_text(encoding="utf-8")
        raw = json.loads(raw_text)
    except Exception as exc:
        issues.append(_make_issue("index_corrupt", "error", path=str(index_path), detail=type(exc).__name__))
        return [], issues

    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict) and isinstance(raw.get("entries"), list):
        items = raw["entries"]
    else:
        issues.append(_make_issue("index_corrupt", "error", path=str(index_path), detail="unexpected_shape"))
        return [], issues

    valid: list[dict] = []
    seen_ids: set[str] = set()
    malformed = 0
    for item in items:
        if not isinstance(item, dict) or not str(item.get("id") or "").strip():
            malformed += 1
            continue
        eid = str(item["id"]).strip()
        if eid in seen_ids:
            issues.append(
                _make_issue("index_duplicate_id", "warning", path=str(index_path), params={"id": eid})
            )
            continue
        seen_ids.add(eid)
        valid.append(item)
    if malformed:
        issues.append(
            _make_issue("index_malformed_entry", "warning", path=str(index_path), detail=f"count={malformed}")
        )
    return valid, issues


def _entry_work_path(data_dir: Path, entry: dict) -> Path:
    raw = str(entry.get("work_path") or "").strip()
    if raw:
        return Path(raw)
    eid = sanitize_fs_name(str(entry.get("id") or ""), "book")
    return data_dir / "work" / f"{eid}.fb2"


def _entry_draft_path(data_dir: Path, entry: dict, work_path: Path) -> Path:
    if work_path:
        return work_path.with_name(work_path.stem + ".draft.fb2")
    eid = sanitize_fs_name(str(entry.get("id") or ""), "book")
    return data_dir / "work" / f"{eid}.draft.fb2"


def _entry_baseline_path(data_dir: Path, entry: dict) -> Path:
    eid = sanitize_fs_name(str(entry.get("id") or ""), "book")
    return data_dir / "baselines" / f"{eid}.epub"


def _entry_session_path(data_dir: Path, entry: dict) -> Path:
    eid = str(entry.get("id") or "").strip()
    return data_dir / "sessions" / f"{eid}.json.gz"


def _scan_book_temp_files(
    *,
    book_dir: Path | None,
    library_dir: Path | None,
    out_path: Path | None,
    work_path: Path | None,
    add_issue: Callable[..., None],
    seen_temp_paths: set[str],
) -> None:
    """Ищет незавершённые ``.part``/``.tmp``/``.relocate`` рядом с книгой."""
    candidates: list[Path] = []
    if book_dir and library_dir and _is_within(book_dir, library_dir, strict=True):
        if _probe_path(book_dir)[0] == "dir":
            for scan_dir in (book_dir, book_dir / "backup"):
                if _probe_path(scan_dir)[0] != "dir":
                    continue
                try:
                    with os.scandir(win_long_path(scan_dir)) as it:
                        for dent in it:
                            nl = dent.name.lower()
                            if nl.endswith((".part", ".tmp")) or (nl.startswith(".") and nl.endswith(".relocate")):
                                candidates.append(Path(dent.path))
                except OSError:
                    pass
    elif out_path:
        # В общей папке пользователя (старые записи «Рядом/Заменить») проверяем только имена, явно относящиеся к этой книге.
        parent = out_path.parent
        if _probe_path(parent)[0] == "dir":
            stem_l = out_path.stem.lower()
            name_l = out_path.name.lower()
            try:
                with os.scandir(win_long_path(parent)) as it:
                    for dent in it:
                        nl = dent.name.lower()
                        if nl in (f"{name_l}.tmp", f"{name_l}.part") or (
                            nl.startswith(f".studio-{stem_l}-") and nl.endswith(".part")
                        ):
                            candidates.append(Path(dent.path))
            except OSError:
                pass

    if work_path and _probe_path(work_path.parent)[0] == "dir":
        stem_l = work_path.stem.lower()
        name_l = work_path.name.lower()
        try:
            with os.scandir(win_long_path(work_path.parent)) as it:
                for dent in it:
                    nl = dent.name.lower()
                    if nl in (f"{name_l}.tmp", f"{name_l}.part", f"{stem_l}.draft.fb2.tmp", f"{stem_l}.draft.fb2.part") or (
                        nl.startswith(f".studio-{stem_l}") and nl.endswith(".part")
                    ):
                        candidates.append(Path(dent.path))
        except OSError:
            pass

    for p in candidates:
        key = _norm_abs(p)
        if key in seen_temp_paths:
            continue
        seen_temp_paths.add(key)
        code = "relocate_leftover" if p.name.lower().endswith(".relocate") else "temp_leftover"
        add_issue(code, "warning", path=str(p))


def _check_one_entry(
    entry: dict,
    *,
    data_dir: Path,
    library_dir: Path | None,
    duplicate_output_ids: set[str],
    seen_temp_paths: set[str],
    cancel_event: threading.Event | None,
    lang: str,
) -> dict[str, Any]:
    _check_cancel(cancel_event)
    eid = str(entry.get("id") or "")
    work_id = str(entry.get("work_id") or eid)
    title = str(entry.get("title") or "")
    author = str(entry.get("author") or "")
    status_raw = str(entry.get("status") or "done")
    out_s = str(entry.get("output_path") or "").strip()
    out_p = Path(out_s) if out_s else None
    out_fmt = fmt_registry.normalize_output_format(
        entry.get("out_format"),
        default=fmt_registry.format_from_output_path(out_s),
    )
    pipeline_mode = fmt_registry.normalize_pipeline_mode(entry.get("pipeline_mode"))
    finalized = bool(entry["finalized"]) if "finalized" in entry else bool(out_s and status_raw == "done")
    unsaved = bool(entry.get("unsaved"))

    bdir_s = str(entry.get("book_dir") or "").strip()
    bdir_p = Path(bdir_s) if bdir_s else None
    src_s = str(entry.get("source_path") or "").strip()
    src_p = Path(src_s) if src_s else None
    bak_s = str(entry.get("backup_path") or "").strip()
    bak_p = Path(bak_s) if bak_s else None

    work_p = _entry_work_path(data_dir, entry)
    explicit_work = bool(str(entry.get("work_path") or "").strip())
    draft_p = _entry_draft_path(data_dir, entry, work_p)
    baseline_p = _entry_baseline_path(data_dir, entry)
    session_p = _entry_session_path(data_dir, entry)

    issues: list[dict[str, Any]] = []

    def add_issue(code: str, severity: str, *, path: str = "", detail: str = "", params: dict[str, Any] | None = None) -> None:
        issues.append(_make_issue(code, severity, path=path, detail=detail, params=params, lang=lang))

    if eid in duplicate_output_ids:
        add_issue("duplicate_output_link", "warning", path=out_s)

    # Проверяем рабочие/служебные файлы книги.
    work_kind, _w_st, _ = _probe_path(work_p)
    work_valid = False
    if work_kind == "file":
        w_res = _check_fb2_file(work_p, cancel_event=cancel_event, corrupt_code="work_corrupt")
        work_valid = w_res.ok
        if not w_res.ok:
            add_issue(w_res.code if w_res.code == "work_corrupt" else "work_corrupt", "warning", path=str(work_p), detail=w_res.detail or w_res.code)
        elif pipeline_mode == fmt_registry.PIPELINE_NATIVE_EPUB and entry.get("native_sha256"):
            if w_res.projection_sig and w_res.projection_sig != make_sig(str(entry["native_sha256"])):
                add_issue("projection_stale", "warning", path=str(work_p))

    draft_kind, _d_st, _ = _probe_path(draft_p)
    draft_valid = False
    if draft_kind == "file":
        d_res = _check_fb2_file(draft_p, cancel_event=cancel_event, corrupt_code="draft_corrupt")
        draft_valid = d_res.ok
        if not d_res.ok:
            add_issue("draft_corrupt", "warning", path=str(draft_p), detail=d_res.detail or d_res.code)
        elif pipeline_mode == fmt_registry.PIPELINE_NATIVE_EPUB and entry.get("native_sha256"):
            if d_res.projection_sig and d_res.projection_sig != make_sig(str(entry["native_sha256"])):
                add_issue("projection_stale", "warning", path=str(draft_p))

    sess_kind, _s_st, _ = _probe_path(session_p)
    sess_valid = False
    sess_has_xml = False
    if sess_kind == "file":
        sess_valid, sess_has_xml, sess_det = _check_session_file(session_p, cancel_event=cancel_event)
        if not sess_valid:
            add_issue("session_corrupt", "warning", path=str(session_p), detail=sess_det)

    # Необязательный source_path: проверяем для информации и только для paused-книг без других копий.
    src_kind, _src_st, src_vol = _probe_path(src_p) if src_p else ("missing", None, "")
    source_missing = bool(src_s and src_kind != "file")

    # Проверяем готовый файл, если он задан и книга финализирована (или файл уже есть на диске).
    output_ok = False
    output_unavailable = False
    out_kind, _o_st, out_vol = _probe_path(out_p) if out_p else ("missing", None, "")

    if finalized:
        if out_p is None:
            add_issue("output_missing", "error")
        elif out_kind == "unavailable":
            output_unavailable = True
            add_issue("output_unavailable", "unavailable", path=out_s, params={"volume": out_vol})
        elif out_kind == "missing":
            add_issue("output_missing", "error", path=out_s)
        elif out_kind == "permission":
            add_issue("output_permission", "error", path=out_s)
        elif out_kind != "file":
            add_issue("output_unreadable", "error", path=out_s)
        else:
            if out_fmt == fmt_registry.EPUB:
                fmt_res = _check_epub_file(out_p, cancel_event=cancel_event)
            elif out_fmt == fmt_registry.AZW3:
                fmt_res = _check_azw3_file(out_p, cancel_event=cancel_event)
            else:
                fmt_res = _check_fb2_file(out_p, cancel_event=cancel_event, corrupt_code="output_corrupt_fb2")

            if not fmt_res.ok:
                if fmt_res.code == "output_unavailable":
                    output_unavailable = True
                    add_issue("output_unavailable", "unavailable", path=out_s, params={"volume": out_vol})
                else:
                    add_issue(fmt_res.code or "output_unreadable", "error", path=out_s, detail=fmt_res.detail)
            else:
                output_ok = True
                for w_code in fmt_res.warnings:
                    add_issue(w_code, "warning", path=out_s)

                # Сверка хеша/размера: только если известны в индексе.
                expected_sha = str(entry.get("output_sha256") or "").strip().lower()
                if not expected_sha and pipeline_mode == fmt_registry.PIPELINE_NATIVE_EPUB and src_p and _norm_abs(out_p) == _norm_abs(src_p):
                    expected_sha = str(entry.get("native_overwrite_sha256") or "").strip().lower()
                if expected_sha and fmt_res.sha256 and fmt_res.sha256.lower() != expected_sha:
                    add_issue("output_hash_mismatch", "warning", path=out_s)
                else:
                    expected_size = entry.get("output_size")
                    if expected_size is not None and int(expected_size or 0) > 0 and fmt_res.size != int(expected_size):
                        add_issue("output_size_mismatch", "warning", path=out_s)

                # Папка книги и соответствие расположения.
                if bdir_p is not None:
                    b_kind, _, _ = _probe_path(bdir_p)
                    if b_kind == "missing":
                        add_issue("book_dir_missing", "warning", path=bdir_s)
                    elif b_kind == "dir" and not _is_within(out_p, bdir_p, strict=True):
                        add_issue("path_mismatch", "warning", path=out_s)

                # Рабочая копия у финализированной не-FB2 / native книги: предупреждение (не потеря книги).
                needs_work = (out_fmt != fmt_registry.FB2) or (pipeline_mode == fmt_registry.PIPELINE_NATIVE_EPUB)
                if needs_work and explicit_work and work_kind == "missing" and not draft_valid:
                    add_issue("work_missing", "warning", path=str(work_p))

                if draft_kind == "file" and not unsaved and work_valid:
                    add_issue("draft_leftover", "warning", path=str(draft_p))
    else:
        # Черновик: отсутствующий output_path — норма.
        if status_raw == "done":
            if not (work_valid or draft_valid or (sess_valid and sess_has_xml)):
                add_issue("draft_missing", "error", path=str(work_p))
            if pipeline_mode == fmt_registry.PIPELINE_NATIVE_EPUB:
                # Проверяем эталон (baselines/<id>.epub) и наличие хоть одного базового EPUB.
                base_kind, _, _ = _probe_path(baseline_p)
                if base_kind == "file":
                    b_res = _check_epub_file(baseline_p, cancel_event=cancel_event, corrupt_code="baseline_corrupt")
                    if not b_res.ok:
                        add_issue("baseline_corrupt", "warning", path=str(baseline_p), detail=b_res.detail or b_res.code)
                    elif entry.get("native_sha256") and b_res.sha256 != str(entry["native_sha256"]).lower():
                        add_issue("baseline_hash_mismatch", "warning", path=str(baseline_p))
                else:
                    # Ищем альтернативные источники эталона без ошибки, если хотя бы один доступен.
                    alt_candidates = [p for p in (bak_p, src_p, Path(src_s + ".bak") if src_s else None) if p is not None]
                    alt_statuses = [_probe_path(p) for p in alt_candidates]
                    has_alt_file = any(st == "file" for st, _, _ in alt_statuses)
                    if not has_alt_file:
                        unavail = next((vol for st, _, vol in alt_statuses if st == "unavailable"), "")
                        if unavail:
                            add_issue("output_unavailable", "unavailable", path=str(baseline_p), params={"volume": unavail})
                        else:
                            add_issue("native_baseline_missing", "warning", path=str(baseline_p))
        elif status_raw == "stopped":
            if not (work_valid or draft_valid or output_ok or (out_p and out_kind == "file")):
                if src_p is not None:
                    if src_kind == "unavailable":
                        add_issue("source_unavailable_paused", "unavailable", path=src_s, params={"volume": src_vol})
                    elif src_kind == "missing":
                        add_issue("source_missing_paused", "warning", path=src_s)

    _scan_book_temp_files(
        book_dir=bdir_p,
        library_dir=library_dir,
        out_path=out_p,
        work_path=work_p if (explicit_work or work_kind == "file" or draft_kind == "file") else None,
        add_issue=add_issue,
        seen_temp_paths=seen_temp_paths,
    )

    severities = {i["severity"] for i in issues}
    if "error" in severities:
        book_status = "error"
    elif "unavailable" in severities:
        book_status = "unavailable"
    elif "warning" in severities:
        book_status = "warning"
    else:
        book_status = "ok"

    return {
        "id": eid,
        "work_id": work_id,
        "title": title,
        "author": author,
        "author_display": normalize_author_display(author),
        "out_format": out_fmt,
        "pipeline_mode": pipeline_mode,
        "finalized": finalized,
        "output_path": out_s,
        "status": book_status,
        "source_missing": source_missing,
        "issues": issues,
    }


def _scan_orphans_and_extras(
    *,
    data_dir: Path,
    library_dir: Path | None,
    entries: list[dict],
    seen_temp_paths: set[str],
    cancel_event: threading.Event | None,
    lang: str,
) -> list[dict[str, Any]]:
    extras: list[dict[str, Any]] = []
    known_ids = {str(e.get("id") or "").strip() for e in entries if e.get("id")}
    known_sanitized = {sanitize_fs_name(eid, "book") for eid in known_ids}
    known_works = {_norm_abs(_entry_work_path(data_dir, e)) for e in entries if e.get("id")}
    known_drafts = {_norm_abs(_entry_draft_path(data_dir, e, _entry_work_path(data_dir, e))) for e in entries if e.get("id")}

    known_lib_files: set[str] = set()
    for e in entries:
        for k in ("output_path", "backup_path", "source_path"):
            val = str(e.get(k) or "").strip()
            if val:
                known_lib_files.add(_norm_abs(val))

    def add_extra(code: str, severity: str = "warning", *, path: str = "", detail: str = "", params: dict[str, Any] | None = None) -> None:
        extras.append(_make_issue(code, severity, path=path, detail=detail, params=params, lang=lang))

    # 1. Карантин повреждённого индекса и временные файлы в data_dir.
    if _probe_path(data_dir)[0] == "dir":
        try:
            with os.scandir(win_long_path(data_dir)) as it:
                for dent in it:
                    _check_cancel(cancel_event)
                    nl = dent.name.lower()
                    if _CORRUPT_INDEX_RE.match(dent.name):
                        add_extra("corrupt_index_backup", "warning", path=dent.path)
                    elif nl.endswith((".tmp", ".part")) and _norm_abs(dent.path) not in seen_temp_paths:
                        seen_temp_paths.add(_norm_abs(dent.path))
                        add_extra("temp_leftover", "warning", path=dent.path)
        except OSError:
            pass

    # 2. work/
    work_dir = data_dir / "work"
    if _probe_path(work_dir)[0] == "dir":
        try:
            with os.scandir(win_long_path(work_dir)) as it:
                for dent in it:
                    _check_cancel(cancel_event)
                    if not dent.is_file(follow_symlinks=False):
                        continue
                    nl = dent.name.lower()
                    np = _norm_abs(dent.path)
                    if nl.endswith((".part", ".tmp")):
                        if np not in seen_temp_paths:
                            seen_temp_paths.add(np)
                            add_extra("temp_leftover", "warning", path=dent.path)
                    elif nl.endswith(".fb2") and np not in known_works and np not in known_drafts:
                        add_extra("orphan_work", "warning", path=dent.path)
        except OSError:
            pass

    # 3. sessions/
    sess_dir = data_dir / "sessions"
    if _probe_path(sess_dir)[0] == "dir":
        try:
            with os.scandir(win_long_path(sess_dir)) as it:
                for dent in it:
                    _check_cancel(cancel_event)
                    if not dent.is_file(follow_symlinks=False):
                        continue
                    nl = dent.name.lower()
                    np = _norm_abs(dent.path)
                    if nl.endswith((".part", ".tmp")):
                        if np not in seen_temp_paths:
                            seen_temp_paths.add(np)
                            add_extra("temp_leftover", "warning", path=dent.path)
                    elif nl.endswith(".json.gz"):
                        eid = dent.name[:-8]
                        if eid not in known_ids:
                            add_extra("orphan_session", "warning", path=dent.path)
        except OSError:
            pass

    # 4. baselines/
    base_dir = data_dir / "baselines"
    if _probe_path(base_dir)[0] == "dir":
        try:
            with os.scandir(win_long_path(base_dir)) as it:
                for dent in it:
                    _check_cancel(cancel_event)
                    if not dent.is_file(follow_symlinks=False):
                        continue
                    nl = dent.name.lower()
                    np = _norm_abs(dent.path)
                    if nl.endswith((".part", ".tmp")):
                        if np not in seen_temp_paths:
                            seen_temp_paths.add(np)
                            add_extra("temp_leftover", "warning", path=dent.path)
                    elif nl.endswith(".epub"):
                        stem = dent.name[:-5]
                        if stem not in known_sanitized:
                            add_extra("orphan_baseline", "warning", path=dent.path)
        except OSError:
            pass

    # 5. library_dir (только если задана и существует; недоступный том -> статус unavailable, не падаем).
    if library_dir is not None and str(library_dir).strip():
        lib_status, _, lib_vol = _probe_path(library_dir)
        if lib_status == "unavailable":
            add_extra("library_dir_unavailable", "unavailable", path=str(library_dir), params={"volume": lib_vol})
        elif lib_status == "dir":
            stack: list[tuple[Path, int]] = [(library_dir, 0)]
            while stack:
                _check_cancel(cancel_event)
                cur, depth = stack.pop()
                if depth > _MAX_ORPHAN_DEPTH:
                    continue
                try:
                    with os.scandir(win_long_path(cur)) as it:
                        for dent in it:
                            _check_cancel(cancel_event)
                            try:
                                if dent.is_symlink():
                                    continue
                                nl = dent.name.lower()
                                np = _norm_abs(dent.path)
                                if dent.is_dir(follow_symlinks=False):
                                    if nl.startswith(".") and nl.endswith(".relocate"):
                                        if np not in seen_temp_paths:
                                            seen_temp_paths.add(np)
                                            add_extra("relocate_leftover", "warning", path=dent.path)
                                    elif nl != "backup":
                                        stack.append((Path(dent.path), depth + 1))
                                elif dent.is_file(follow_symlinks=False):
                                    if nl.endswith((".part", ".tmp")):
                                        if np not in seen_temp_paths:
                                            seen_temp_paths.add(np)
                                            add_extra("temp_leftover", "warning", path=dent.path)
                                    elif any(nl.endswith(ext) for ext in _BOOK_EXTENSIONS):
                                        if np not in known_lib_files:
                                            add_extra("orphan_library_file", "warning", path=dent.path)
                            except OSError:
                                continue
                except OSError:
                    continue
    return extras


class ReadOnlyProbe:
    """Чистый read-only probe для ``recovery.classify(intent, probe)``."""

    def exists(self, path: Path | str) -> bool:
        return _probe_path(path)[0] in ("file", "dir")

    def is_file(self, path: Path | str) -> bool:
        return _probe_path(path)[0] == "file"

    def is_dir(self, path: Path | str) -> bool:
        return _probe_path(path)[0] == "dir"

    def available(self, path: Path | str) -> bool:
        return _probe_path(path)[0] != "unavailable"

    def sha256(self, path: Path | str) -> str:
        p = Path(path)
        if _probe_path(p)[0] != "file":
            return ""
        raw, sha, _err, _sz = _read_bytes_limited(p, max_bytes=MAX_TOTAL_BYTES, cancel_event=None)
        return sha if raw is not None else ""

    def size(self, path: Path | str) -> int:
        kind, st, _ = _probe_path(path)
        return int(st.st_size) if kind == "file" and st is not None else 0


def _inspect_recovery_intents(
    *,
    data_dir: Path,
    cancel_event: threading.Event | None,
    lang: str,
) -> list[dict[str, Any]]:
    rec_dir = data_dir / "recovery"
    if _probe_path(rec_dir)[0] != "dir":
        return []
    classify_fn = None
    try:
        rec_mod = importlib.import_module("app.core.recovery")
        cand = getattr(rec_mod, "classify", None)
        if callable(cand):
            classify_fn = cand
    except Exception:
        classify_fn = None

    probe = ReadOnlyProbe()
    out: list[dict[str, Any]] = []
    try:
        entries = sorted(os.scandir(win_long_path(rec_dir)), key=lambda d: d.name)
    except OSError:
        return out

    for dent in entries:
        _check_cancel(cancel_event)
        if not dent.is_file(follow_symlinks=False) or not _INTENT_FILE_RE.match(dent.name):
            continue
        try:
            raw = json.loads(Path(win_long_path(dent.path)).read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("not_dict")
        except Exception as exc:
            out.append(_make_issue("bad_intent", "warning", path=dent.path, detail=type(exc).__name__, lang=lang))
            continue

        op = str(raw.get("op") or "unknown")
        state = str(raw.get("state") or "planned")
        verdict = state
        if classify_fn is not None:
            try:
                verdict = str(classify_fn(raw, probe) or state)
            except Exception:
                verdict = state
        severity = "error" if verdict == "conflict" else "warning"
        out.append(
            _make_issue(
                "pending_intent",
                severity,
                path=dent.path,
                detail=f"op_id={raw.get('op_id', '')}",
                params={"op": op, "verdict": verdict},
                lang=lang,
            )
        )
    return out


def run_integrity_check(
    data_dir: Path | str,
    library_dir: Path | str | None = None,
    *,
    entry_ids: list[str] | set[str] | None = None,
    scan_orphans: bool = True,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    lang: str = "ru",
) -> dict[str, Any]:
    """Выполняет полную read-only проверку библиотеки.

    Возвращает отчёт со сводкой, списком ошибок индекса, статусом по каждой
    книге, найденными файлами вне индекса (``extras``) и незавершёнными
    намерениями (``intents``). При отмене через ``cancel_event`` возвращает
    частичный отчёт с ``cancelled=True``.
    """
    norm_lang = normalize_lang(lang)
    d_dir = Path(data_dir)
    l_dir = Path(library_dir) if library_dir is not None and str(library_dir).strip() else None

    entries, index_issues = _read_index_raw(d_dir / "library.json")
    wanted = {str(x).strip() for x in entry_ids if str(x).strip()} if entry_ids else None
    targets = [e for e in entries if wanted is None or str(e.get("id") or "") in wanted]

    # Дублирующие ссылки output_path по полному индексу.
    out_owners: dict[str, list[str]] = {}
    for e in entries:
        out_s = str(e.get("output_path") or "").strip()
        eid = str(e.get("id") or "").strip()
        if out_s and eid:
            out_owners.setdefault(_norm_abs(out_s), []).append(eid)
    duplicate_output_ids = {
        eid for owners in out_owners.values() if len(owners) > 1 for eid in owners
    }

    total = len(targets)
    books: list[dict[str, Any]] = []
    extras: list[dict[str, Any]] = []
    intents: list[dict[str, Any]] = []
    seen_temp_paths: set[str] = set()
    cancelled = False

    def build_snapshot(*, running: bool, phase: str, done_n: int) -> dict[str, Any]:
        counts = {"ok": 0, "warning": 0, "error": 0, "unavailable": 0}
        for b in books:
            st = b.get("status")
            if st in counts:
                counts[st] += 1
        return {
            "running": running,
            "cancelling": bool(running and cancel_event is not None and cancel_event.is_set()),
            "cancelled": cancelled,
            "done": done_n,
            "total": total,
            "phase": phase,
            "lang": norm_lang,
            "summary": {
                "total": total,
                "ok": counts["ok"],
                "warning": counts["warning"],
                "error": counts["error"],
                "unavailable": counts["unavailable"],
                "extras": len(extras),
                "intents": len(intents),
                "index_errors": len(index_issues),
            },
            "index_issues": list(index_issues),
            "books": list(books),
            "extras": list(extras),
            "intents": list(intents),
            "error": "",
        }

    def emit(snap: dict[str, Any]) -> None:
        if on_progress is not None:
            try:
                on_progress(snap)
            except Exception:
                pass

    emit(build_snapshot(running=True, phase="books", done_n=0))

    try:
        for idx, entry in enumerate(targets, 1):
            _check_cancel(cancel_event)
            book_res = _check_one_entry(
                entry,
                data_dir=d_dir,
                library_dir=l_dir,
                duplicate_output_ids=duplicate_output_ids,
                seen_temp_paths=seen_temp_paths,
                cancel_event=cancel_event,
                lang=norm_lang,
            )
            books.append(book_res)
            emit(build_snapshot(running=True, phase="books", done_n=idx))

        if scan_orphans and wanted is None:
            _check_cancel(cancel_event)
            emit(build_snapshot(running=True, phase="orphans", done_n=len(books)))
            extras = _scan_orphans_and_extras(
                data_dir=d_dir,
                library_dir=l_dir,
                entries=entries,
                seen_temp_paths=seen_temp_paths,
                cancel_event=cancel_event,
                lang=norm_lang,
            )

        _check_cancel(cancel_event)
        emit(build_snapshot(running=True, phase="intents", done_n=len(books)))
        intents = _inspect_recovery_intents(
            data_dir=d_dir,
            cancel_event=cancel_event,
            lang=norm_lang,
        )
    except IntegrityCancelled:
        cancelled = True

    final = build_snapshot(running=False, phase=("cancelled" if cancelled else "done"), done_n=len(books))
    emit(final)
    return final
