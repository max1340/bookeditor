# -*- coding: utf-8 -*-
"""Хранилище библиотеки книг, раскладка папок по авторам и резервное копирование исходников."""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import math
import os
import re
import shutil
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .author_merge import AuthorAliasStore, build_author_map, suggest_duplicates
from .diagnostics import LOGGER_NAME
from .formats import registry as fmt_registry

_WIN_FORBIDDEN_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WHITESPACE_RE = re.compile(r"\s+")
# Значения меньше этого порога считаем Unix-секундами, больше — миллисекундами.
_MS_THRESHOLD = 100_000_000_000
# Поля записи, которые переносятся из прежней записи при повторном сохранении книги
PRESERVED_ENTRY_FIELDS = ("metadata_fix", "series", "series_no")
_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})

# Плейсхолдеры, которые в метаданных означают отсутствие автора.
# Согласовано с AUTHOR_PLACEHOLDER_PHRASES / AUTHOR_PLACEHOLDER_TOKENS в frontend/js/utils.js.
_AUTHOR_PLACEHOLDER_PHRASES = frozenset({
    "",
    "unknown",
    "неизвестен",
    "неизвестно",
    "неизвестный",
    "неизвестная",
    "неизвестный автор",
    "неизвестно кто",
    "n/a",
    "na",
    "none",
    "null",
    "без автора",
    "-",
    "—",
    "–",
})
_AUTHOR_PLACEHOLDER_TOKENS = frozenset({
    "unknown",
    "неизвестен",
    "неизвестно",
    "неизвестный",
    "неизвестная",
    "неизвестное",
    "неизвестные",
    "n/a",
    "na",
    "none",
    "null",
    "без",
    "автора",
    "-",
    "—",
    "–",
})
_AUTHOR_TOKEN_SPLIT_RE = re.compile(r"[\s,;()\"'«»]+")
_AUTHOR_TOKEN_EDGE_RE = re.compile(r"^[.:!?_\[\]{}]+|[.:!?_\[\]{}]+$")
_AUTHOR_DISPLAY_FALLBACK = "Без автора"


def normalize_author_display(author) -> str:
    """Возвращает человекочитаемое имя автора для показа в UI.

    Пустые значения и строки, все токены которых являются плейсхолдерами
    (``unknown``, ``Неизвестен Неизвестен``, ``Неизвестный автор``, ``n/a``,
    ``без автора`` и т.п., без учёта регистра и пунктуации), заменяются на
    «Без автора». Реальные и смешанные имена сохраняются.
    Сырое поле ``author`` не изменяется: оно используется для путей и поиска.
    """
    text = _WHITESPACE_RE.sub(" ", str(author or "")).strip()
    if not text:
        return _AUTHOR_DISPLAY_FALLBACK
    lower = text.casefold()
    if lower in _AUTHOR_PLACEHOLDER_PHRASES:
        return _AUTHOR_DISPLAY_FALLBACK
    tokens = []
    for token in _AUTHOR_TOKEN_SPLIT_RE.split(lower):
        cleaned = _AUTHOR_TOKEN_EDGE_RE.sub("", token)
        if cleaned:
            tokens.append(cleaned)
    if not tokens:
        return _AUTHOR_DISPLAY_FALLBACK
    if all(token in _AUTHOR_PLACEHOLDER_TOKENS for token in tokens):
        return _AUTHOR_DISPLAY_FALLBACK
    return text


def normalize_library_timestamp_ms(value, *, default: int | None = None) -> int | None:
    """Приводит время записи библиотеки к Unix-миллисекундам.

    Поддерживаются секунды, миллисекунды, числовые строки и ISO-8601.
    Повреждённые и пустые значения безопасно заменяются ``default``.
    """
    if value is None or value == "" or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number) or number <= 0:
            return default
        return int(round(number * 1000)) if number < _MS_THRESHOLD else int(round(number))
    text = str(value).strip()
    if not text:
        return default
    try:
        number = float(text)
    except ValueError:
        number = None
    if number is not None:
        if not math.isfinite(number) or number <= 0:
            return default
        return int(round(number * 1000)) if number < _MS_THRESHOLD else int(round(number))
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return default
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(round(parsed.timestamp() * 1000))


def _normalize_entry_timestamps(entry: dict, *, default: int = 0) -> dict:
    """Возвращает копию записи с created_at/updated_at в Unix-миллисекундах."""
    out = dict(entry)
    updated = normalize_library_timestamp_ms(out.get("updated_at"), default=default)
    created = normalize_library_timestamp_ms(out.get("created_at"), default=updated)
    out["updated_at"] = updated
    out["created_at"] = created
    return out


def get_library_data_dir() -> Path:
    """Возвращает служебный каталог метаданных и сессий библиотеки в %APPDATA%."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "FB2RepairStudio" / "library"
    return Path.home() / ".fb2_repair_studio" / "library"


def get_default_library_output_dir() -> Path:
    """Возвращает общую папку для готовых книг по умолчанию (Документы\\FB2 Repair Library)."""
    docs = Path.home() / "Documents"
    base = docs if docs.is_dir() else Path.home()
    return base / "FB2 Repair Library"


def sanitize_fs_name(raw: str, fallback: str = "Без названия", max_len: int = 80) -> str:
    """Очищает имя файла/папки от символов, запрещённых в Windows/NTFS, и зарезервированных имён."""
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


def make_entry_id(path: Path) -> str:
    """Возвращает стабильный ID книги для библиотеки на основе канонического пути исходника."""
    try:
        key_src = str(Path(path).resolve()).lower()
    except OSError:
        key_src = str(path).lower()
    return "lib_" + hashlib.sha1(key_src.encode("utf-8", errors="ignore")).hexdigest()[:16]


def _source_hash(source_path: Path | str) -> str:
    """Короткий стабильный хэш канонического пути источника для разрешения коллизий."""
    try:
        key = str(Path(source_path).resolve()).lower()
    except OSError:
        key = str(source_path).lower()
    return hashlib.sha1(key.encode("utf-8", errors="ignore")).hexdigest()[:8]


def _split_source_name(name: str) -> tuple[str, str]:
    """Делит имя исходника на (stem, ext), корректно обрабатывая .fb2.zip."""
    if name.lower().endswith(".fb2.zip"):
        return name[:-8], name[-8:]
    p = Path(name)
    return p.stem, p.suffix


def _files_equal(a: Path, b: Path) -> bool:
    """Сравнивает содержимое двух файлов без загрузки целиком в память."""
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
        with a.open("rb") as fa, b.open("rb") as fb:
            while True:
                ca = fa.read(65536)
                cb = fb.read(65536)
                if ca != cb:
                    return False
                if not ca:
                    return True
    except OSError:
        return False


def _book_dir_matches_source(book_dir: Path, src: Path) -> bool:
    """Проверяет, что существующая папка книги уже принадлежит этому источнику.

    Если в backup/ есть файл с тем же именем, что и исходник, считаем папку
    «своей» (повторный прогон той же книги). Если backup/ нет, но папка книги
    не пуста — тоже считаем «своей» (повторный прогон без бэкапа). Пустая
    папка или backup/ с другим именем означают коллизию с другой книгой.
    """
    backup_dir = book_dir / "backup"
    if backup_dir.is_dir():
        try:
            for child in backup_dir.iterdir():
                if child.is_file() and child.name == src.name:
                    return True
        except OSError:
            pass
        return False
    try:
        return any(book_dir.iterdir())
    except OSError:
        return False


def resolve_library_book_paths(
    library_root: Path | str,
    *,
    author: str,
    title: str,
    source_path: Path | str,
    ext: str = ".fb2",
) -> tuple[Path, Path, Path]:
    """Строит пути (book_dir, output_path, backup_path) в общей библиотеке с разбиением по авторам.

    Если базовая папка ``<автор>/<название>`` уже занята другой книгой, к имени
    папки добавляется короткий хэш пути источника, чтобы книги не перезаписывали
    друг друга. Пути существующих книг при этом не меняются.

    ``ext`` — расширение результата (``.fb2`` по умолчанию, ``.epub``, ``.azw3``);
    папка книги от него не зависит, поэтому смена формата остаётся в той же папке.
    """
    root = Path(library_root)
    src = Path(source_path)
    raw_stem = src.stem[:-4] if src.name.lower().endswith(".fb2.zip") else src.stem
    author_dir = sanitize_fs_name(author, fallback="Без автора")
    title_dir = sanitize_fs_name(title, fallback=sanitize_fs_name(raw_stem, fallback="Без названия"))
    book_dir = root / author_dir / title_dir
    if book_dir.exists() and not _book_dir_matches_source(book_dir, src):
        title_dir = f"{title_dir}_{_source_hash(src)}"
        book_dir = root / author_dir / title_dir
    ext_clean = "." + (str(ext or "").strip().lower().lstrip(".") or "fb2")
    output_path = book_dir / f"{title_dir}_fixed{ext_clean}"
    backup_path = book_dir / "backup" / src.name
    return book_dir, output_path, backup_path


def ensure_source_backup(source_path: Path | str, backup_path: Path | str) -> Path | None:
    """Однократно копирует исходный файл в backup/, не перезаписывая уже существующий эталон.

    Если в ``backup/`` уже лежит файл с тем же именем, но другим содержимым
    (одинаковые имена исходников из разных папок), создаётся отдельная копия
    с суффиксом хэша пути источника.
    """
    src = Path(source_path)
    bak = Path(backup_path)
    if not src.is_file():
        return bak if bak.is_file() else None
    try:
        if src.resolve() == bak.resolve():
            return bak if bak.is_file() else None
    except OSError:
        pass
    bak.parent.mkdir(parents=True, exist_ok=True)
    if bak.exists():
        if _files_equal(src, bak):
            return bak
        stem, ext = _split_source_name(bak.name)
        src_hash = _source_hash(src)
        alt = bak.with_name(f"{stem}_{src_hash}{ext}")
        if alt.exists():
            if _files_equal(src, alt):
                return alt
            counter = 2
            while True:
                candidate = bak.with_name(f"{stem}_{src_hash}_{counter}{ext}")
                if not candidate.exists():
                    alt = candidate
                    break
                if _files_equal(src, candidate):
                    return candidate
                counter += 1
        shutil.copy2(src, alt)
        return alt if alt.is_file() else None
    shutil.copy2(src, bak)
    return bak if bak.is_file() else None


class LibraryStore:
    """Постоянный индекс библиотеки книг (library.json) и сжатых сессий правок (sessions/*.json.gz)."""

    def __init__(self, data_dir: Path | str | None = None):
        self.data_dir = Path(data_dir) if data_dir is not None else get_library_data_dir()
        self.index_path = self.data_dir / "library.json"
        self.sessions_dir = self.data_dir / "sessions"
        # Рабочие FB2-копии книг, у которых результат EPUB/AZW3 (в папку библиотеки не попадают).
        self.work_dir = self.data_dir / "work"
        self._lock = threading.RLock()
        # Слияния авторов лежат отдельным файлом: формат library.json не меняется.
        self.author_aliases = AuthorAliasStore(self.data_dir)

    def work_copy_path(self, entry_id: str) -> Path:
        """Путь рабочей FB2-копии книги (``work/<entry_id>.fb2``); файл может ещё не существовать."""
        return self.work_dir / f"{sanitize_fs_name(entry_id, 'book')}.fb2"

    def _remove_work_copy(self, entry_id: str) -> None:
        """Удаляет рабочую FB2-копию книги и её черновик (служебные файлы приложения)."""
        work = self.work_copy_path(entry_id)
        for p in (work, work.with_name(work.stem + ".draft.fb2")):
            try:
                if p.exists() and not p.is_symlink():
                    p.unlink(missing_ok=True)
            except OSError:
                pass

    def _quarantine_corrupt_index(self, exc: Exception) -> None:
        """Сохраняет копию повреждённого library.json и пишет предупреждение в журнал."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        target = self.index_path.with_name(f"library.corrupt-{stamp}.json")
        try:
            shutil.copy2(self.index_path, target)
        except Exception:
            target = None
        try:
            logging.getLogger(LOGGER_NAME).warning(
                "Повреждён индекс библиотеки %s: %s. Копия: %s",
                self.index_path,
                exc,
                target.name if target is not None else "(не сохранена)",
            )
        except Exception:
            pass

    def _read_index_unlocked(self) -> list[dict]:
        if not self.index_path.is_file():
            return []
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
        except Exception as exc:
            self._quarantine_corrupt_index(exc)
            return []
        if isinstance(raw, list):
            return [
                _normalize_entry_timestamps(x)
                for x in raw
                if isinstance(x, dict) and x.get("id")
            ]
        if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
            return [
                _normalize_entry_timestamps(x)
                for x in raw["entries"]
                if isinstance(x, dict) and x.get("id")
            ]
        self._quarantine_corrupt_index(ValueError("неожиданная структура library.json"))
        return []

    def _write_index_unlocked(self, entries: list[dict]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.index_path.with_suffix(".tmp")
        payload = json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, indent=2)
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self.index_path)

    def _annotate_entry(
        self,
        entry: dict,
        checkpoint_pct_fn: Callable[[Path], int | None] | None = None,
    ) -> dict:
        out = _normalize_entry_timestamps(entry)
        out["author_display"] = normalize_author_display(out.get("author"))
        src_s = str(out.get("source_path") or "")
        out_s = str(out.get("output_path") or "")
        bak_s = str(out.get("backup_path") or "")
        bdir_s = str(out.get("book_dir") or "")

        out_exists = bool(out_s and Path(out_s).is_file())
        src_exists = bool(src_s and Path(src_s).is_file())
        bak_exists = bool(bak_s and Path(bak_s).is_file())
        bdir_exists = bool(bdir_s and Path(bdir_s).is_dir())
        if not bdir_exists and out_exists:
            bdir_exists = Path(out_s).parent.is_dir()
            out["book_dir"] = str(Path(out_s).parent)

        # Формат готового файла: у старых записей поля нет — берём по суффиксу output_path (→ fb2).
        out["out_format"] = fmt_registry.normalize_output_format(
            out.get("out_format"), default=fmt_registry.format_from_output_path(out_s)
        )
        work_s = str(out.get("work_path") or "")
        out["work_exists"] = bool(work_s and Path(work_s).is_file())
        # У старых записей поля нет — это обработка через FB2.
        out["pipeline_mode"] = fmt_registry.normalize_pipeline_mode(out.get("pipeline_mode"))

        out["output_exists"] = out_exists
        out["source_exists"] = src_exists
        out["backup_exists"] = bak_exists
        out["book_dir_exists"] = bdir_exists
        out["file_saved"] = out_exists
        out["saved_current"] = bool(out_exists and not out.get("unsaved"))
        out["missing_files"] = not (out_exists or src_exists or bak_exists)
        out["session_exists"] = (self.sessions_dir / f"{out['id']}.json.gz").is_file()

        if checkpoint_pct_fn is not None and src_s:
            try:
                live_ckpt = checkpoint_pct_fn(Path(src_s))
            except Exception:
                live_ckpt = None
            out["has_checkpoint"] = live_ckpt is not None
            if live_ckpt is not None:
                out["checkpoint_pct"] = live_ckpt
                if out.get("status") != "done":
                    out["status"] = "stopped"
        else:
            out["has_checkpoint"] = bool(out.get("status") == "stopped")
        return out

    def list_entries(
        self,
        *,
        checkpoint_pct_fn: Callable[[Path], int | None] | None = None,
    ) -> list[dict]:
        with self._lock:
            entries = self._read_index_unlocked()
            out = [self._annotate_entry(e, checkpoint_pct_fn=checkpoint_pct_fn) for e in entries]
            out.sort(key=lambda x: float(x.get("updated_at") or 0.0), reverse=True)
            self._assign_author_groups(out)
            return out

    def _assign_author_groups(self, entries: list[dict]) -> None:
        """``author_group`` — имя автора на полке с учётом слияний; ``author_display`` не меняется."""
        counts = Counter(str(e.get("author_display") or "") for e in entries)
        try:
            mapping = build_author_map(counts, self.author_aliases.aliases())
        except Exception:
            mapping = {}
        for e in entries:
            name = str(e.get("author_display") or "")
            e["author_group"] = mapping.get(name, name)

    def author_overview(self, entries: list[dict] | None = None) -> dict:
        """Подсказки дублей и уже сделанные слияния для окна «Авторы».

        ``entries`` — уже полученный ``list_entries()`` (с ``author_group``), чтобы не читать индекс дважды.
        """
        if entries is None:
            entries = self.list_entries()
        groups = Counter(str(e.get("author_group") or "") for e in entries)
        groups.pop(_AUTHOR_DISPLAY_FALLBACK, None)
        return {
            "authors": [
                {"name": name, "count": n}
                for name, n in sorted(groups.items(), key=lambda kv: kv[0].casefold())
            ],
            "suggestions": suggest_duplicates(groups, self.author_aliases.dismissed()),
            "merged": self.author_aliases.entries(),
        }

    def get_entry(
        self,
        entry_id: str,
        *,
        checkpoint_pct_fn: Callable[[Path], int | None] | None = None,
    ) -> dict | None:
        eid = str(entry_id or "").strip()
        if not eid:
            return None
        with self._lock:
            for e in self._read_index_unlocked():
                if e.get("id") == eid:
                    return self._annotate_entry(e, checkpoint_pct_fn=checkpoint_pct_fn)
        return None

    def upsert_entry(self, entry: dict, session_payload: dict | None = None) -> dict:
        eid = str(entry.get("id") or "").strip()
        if not eid:
            raise ValueError("Library entry requires non-empty id")
        now_ms = int(time.time() * 1000)
        rec = dict(entry)
        rec["author_display"] = normalize_author_display(rec.get("author"))
        rec["updated_at"] = normalize_library_timestamp_ms(rec.get("updated_at"), default=now_ms)
        rec["created_at"] = normalize_library_timestamp_ms(
            rec.get("created_at"), default=rec["updated_at"]
        )

        with self._lock:
            entries = self._read_index_unlocked()
            prev = next((e for e in entries if e.get("id") == eid), None)
            if prev is not None:
                rec["created_at"] = normalize_library_timestamp_ms(
                    prev.get("created_at"), default=rec["updated_at"]
                )
                if not rec.get("backup_path") and prev.get("backup_path"):
                    rec["backup_path"] = prev["backup_path"]
                # Исправление метаданных (этап 3): повторное сохранение книги не должно его стирать
                for key in PRESERVED_ENTRY_FIELDS:
                    if key not in rec and key in prev:
                        rec[key] = prev[key]
                entries = [rec if e.get("id") == eid else e for e in entries]
            else:
                entries.insert(0, rec)
            self._write_index_unlocked(entries)

            if session_payload is not None:
                self.sessions_dir.mkdir(parents=True, exist_ok=True)
                sess_path = self.sessions_dir / f"{eid}.json.gz"
                tmp = sess_path.with_suffix(".gz.tmp")
                raw_bytes = json.dumps(session_payload, ensure_ascii=False).encode("utf-8")
                with gzip.open(tmp, "wb", compresslevel=5) as gz:
                    gz.write(raw_bytes)
                os.replace(tmp, sess_path)

            return self._annotate_entry(rec)

    def patch_entry(
        self, entry_id: str, fields: dict, session_payload: dict | None = None
    ) -> dict | None:
        """Точечно обновляет поля записи (и, если передан, снимок сессии); остальное не трогает."""
        eid = str(entry_id or "").strip()
        if not eid:
            return None
        with self._lock:
            entries = self._read_index_unlocked()
            idx = next((i for i, e in enumerate(entries) if e.get("id") == eid), -1)
            if idx < 0:
                return None
            rec = dict(entries[idx])
            rec.update(fields)
            if "author" in fields:
                rec["author_display"] = normalize_author_display(rec.get("author"))
            rec["updated_at"] = int(time.time() * 1000)
            entries[idx] = rec
            self._write_index_unlocked(entries)
            if session_payload is not None:
                self.sessions_dir.mkdir(parents=True, exist_ok=True)
                sess_path = self.sessions_dir / f"{eid}.json.gz"
                tmp = sess_path.with_suffix(".gz.tmp")
                raw_bytes = json.dumps(session_payload, ensure_ascii=False).encode("utf-8")
                with gzip.open(tmp, "wb", compresslevel=5) as gz:
                    gz.write(raw_bytes)
                os.replace(tmp, sess_path)
            return self._annotate_entry(rec)

    def load_session(self, entry_id: str) -> dict | None:
        eid = str(entry_id or "").strip()
        if not eid:
            return None
        with self._lock:
            sess_path = self.sessions_dir / f"{eid}.json.gz"
            if not sess_path.is_file():
                return None
            try:
                with gzip.open(sess_path, "rb") as gz:
                    parsed = json.loads(gz.read().decode("utf-8"))
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None

    @staticmethod
    def _safe_resolve(path: Path | str) -> Path | None:
        try:
            return Path(path).resolve()
        except (OSError, ValueError, RuntimeError):
            return None

    @classmethod
    def _is_strictly_within(cls, target: Path | str, root: Path | str) -> bool:
        """Проверяет, что target строго внутри root (не равен root и не выходит за пределы)."""
        t_res = cls._safe_resolve(target)
        r_res = cls._safe_resolve(root)
        if t_res is None or r_res is None:
            return False
        if t_res == r_res:
            return False
        try:
            return t_res.is_relative_to(r_res)
        except AttributeError:
            try:
                t_res.relative_to(r_res)
                return True
            except ValueError:
                return False

    @classmethod
    def _prune_empty_parents(cls, start_dir: Path, root: Path) -> list[str]:
        """Удаляет пустые родительские папки вверх до root (не включая сам root)."""
        removed_dirs: list[str] = []
        r_res = cls._safe_resolve(root)
        if r_res is None:
            return removed_dirs
        cur = start_dir
        while True:
            c_res = cls._safe_resolve(cur)
            if c_res is None or c_res == r_res or not cls._is_strictly_within(c_res, r_res):
                break
            try:
                if not c_res.is_dir() or any(c_res.iterdir()):
                    break
                c_res.rmdir()
                removed_dirs.append(str(c_res))
            except OSError:
                break
            cur = cur.parent
        return removed_dirs

    @classmethod
    def _protected_paths(cls, entries: list[dict], fields: tuple[str, ...]) -> set[Path]:
        """Пути, которые нужно сохранить, включая цели ссылок из других записей."""
        return {
            path for entry in entries for field in fields
            if entry.get(field) and (path := cls._safe_resolve(str(entry[field]))) is not None
        }

    @staticmethod
    def _matches_generated_name(path: Path, source: Path, field: str) -> bool:
        stem, ext = _split_source_name(source.name)
        if field == "output_path":
            fmt = fmt_registry.format_from_output_path(path)
            return (
                path == source.with_name(fmt_registry.result_name(stem, fmt))
                or path.name == fmt_registry.result_name(path.parent.name, fmt)
            )
        if path == source.with_name(source.name + ".bak"):
            return True
        if path.parent.name != "backup":
            return False
        if path.name == source.name:
            return True
        # ensure_source_backup добавляет хэш и при необходимости номер.
        prefix = re.escape(f"{stem}_{_source_hash(source)}")
        return bool(re.fullmatch(prefix + r"(?:_\d+)?" + re.escape(ext), path.name))

    @classmethod
    def _delete_entry_files_unlocked(
        cls,
        entry: dict,
        library_dir: Path | str | None,
        protected: set[Path] | None = None,
    ) -> dict:
        """Удаляет только результаты и копии. book_dir может быть общей папкой."""
        deleted_files: list[str] = []
        deleted_dirs: list[str] = []
        skipped_outside: list[str] = []
        errors: list[str] = []
        result = {
            "deleted_files": deleted_files,
            "deleted_dirs": deleted_dirs,
            "skipped_outside": skipped_outside,
            "errors": errors,
        }
        root = cls._safe_resolve(library_dir) if library_dir else None
        if root is None or not root.is_dir():
            return result

        book_dir = str(entry.get("book_dir") or "")
        if book_dir and not cls._is_strictly_within(book_dir, root):
            skipped_outside.append(book_dir)

        source = Path(str(entry.get("source_path") or ""))
        src_res = cls._safe_resolve(source)
        if not source.is_absolute() or not source.name or src_res is None:
            return result

        for field in ("output_path", "backup_path"):
            raw = str(entry.get(field) or "")
            if not raw:
                continue
            path = Path(raw)
            resolved = cls._safe_resolve(path)
            # Не разыменовываем ссылки и junction даже внутри библиотеки.
            if resolved != path or path == root or not path.is_relative_to(root):
                skipped_outside.append(raw)
                continue
            if path == src_res or (protected and path in protected):
                continue
            if book_dir and path.parent != Path(book_dir) and not (
                field == "backup_path" and path.parent == Path(book_dir) / "backup"
            ):
                continue
            if not cls._matches_generated_name(path, source, field):
                continue
            try:
                if not path.is_file() or path.is_symlink() or path.stat().st_nlink > 1:
                    continue
                path.unlink()
                deleted_files.append(str(path))
                deleted_dirs.extend(cls._prune_empty_parents(path.parent, root))
            except OSError as exc:
                errors.append(f"{path}: {exc}")
        return result

    def delete_entry(
        self,
        entry_id: str,
        *,
        delete_files: bool = False,
        library_dir: Path | str | None = None,
    ) -> dict:
        """Удаляет запись из индекса и кэш сессии; при delete_files=True — файлы строго внутри library_dir."""
        eid = str(entry_id or "").strip()
        if not eid:
            return {
                "removed": False,
                "deleted_files": [],
                "deleted_dirs": [],
                "skipped_outside": [],
                "errors": [],
            }
        with self._lock:
            entries = self._read_index_unlocked()
            target_entry = next((e for e in entries if e.get("id") == eid), None)
            filtered = [e for e in entries if e.get("id") != eid]
            changed = len(filtered) != len(entries)
            if changed:
                self._write_index_unlocked(filtered)
            sess_path = self.sessions_dir / f"{eid}.json.gz"
            if sess_path.is_file():
                try:
                    sess_path.unlink()
                except OSError:
                    pass
            self._remove_work_copy(eid)
            file_res = (
                self._delete_entry_files_unlocked(
                    target_entry, library_dir,
                    self._protected_paths(filtered, ("source_path", "output_path", "backup_path")),
                )
                if (delete_files and target_entry is not None)
                else {
                    "deleted_files": [],
                    "deleted_dirs": [],
                    "skipped_outside": [],
                    "errors": [],
                }
            )
            return {"removed": changed, **file_res}

    def remove_entry(self, entry_id: str) -> bool:
        """Удаляет запись только с полки библиотеки и кэш сессии; файлы книг и бэкапы не трогает."""
        return bool(self.delete_entry(entry_id, delete_files=False).get("removed"))

    def clear_library(
        self,
        *,
        delete_files: bool = False,
        library_dir: Path | str | None = None,
    ) -> dict:
        """Полностью очищает индекс библиотеки и кэш сессий; при delete_files=True — файлы внутри library_dir."""
        with self._lock:
            entries = self._read_index_unlocked()
            removed_count = len(entries)
            deleted_files: list[str] = []
            deleted_dirs: list[str] = []
            skipped_outside: list[str] = []
            errors: list[str] = []

            if delete_files and library_dir:
                sources = self._protected_paths(entries, ("source_path",))
                for entry in entries:
                    res = self._delete_entry_files_unlocked(entry, library_dir, sources)
                    deleted_files.extend(res["deleted_files"])
                    deleted_dirs.extend(res["deleted_dirs"])
                    skipped_outside.extend(res["skipped_outside"])
                    errors.extend(res["errors"])

            self._write_index_unlocked([])

            if self.work_dir.is_dir():
                for work_p in list(self.work_dir.glob("*.fb2")):
                    try:
                        work_p.unlink()
                    except OSError:
                        pass

            if self.sessions_dir.is_dir():
                for sess_path in list(self.sessions_dir.glob("*.json.gz")):
                    try:
                        sess_path.unlink()
                    except OSError:
                        pass

            return {
                "removed_count": removed_count,
                "deleted_files": deleted_files,
                "deleted_dirs": deleted_dirs,
                "skipped_outside": skipped_outside,
                "errors": errors,
            }
