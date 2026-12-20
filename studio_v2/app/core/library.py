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

from . import durable
from .library_trash import LibraryTrash
from .author_merge import AuthorAiCache, AuthorAliasStore, build_author_map, suggest_duplicates
from .diagnostics import LOGGER_NAME
from .formats import registry as fmt_registry
from .formats._staging import win_long_path

_WIN_FORBIDDEN_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WHITESPACE_RE = re.compile(r"\s+")
# Значения меньше этого порога считаем Unix-секундами, больше — миллисекундами.
_MS_THRESHOLD = 100_000_000_000
# Поля записи, которые переносятся из прежней записи при повторном сохранении книги
PRESERVED_ENTRY_FIELDS = ("work_id", "preserve_version_outputs", "metadata_fix", "series", "series_no",
                          "metadata_verified", "metadata_verified_at",
                          "metadata_checked_at", "metadata_checked_sig", "metadata_ignored_sig")
# Хеш и размер готового файла на момент последней подтверждённой записи (этап 18). Не входят в
# PRESERVED_ENTRY_FIELDS: ``upsert_entry`` переносит их, только если файл с тех пор не изменился
# (тот же путь и размер) — иначе устаревший хеш давал бы ложные тревоги проверки целостности.
OUTPUT_FINGERPRINT_FIELDS = ("output_sha256", "output_size")
# Копия предыдущего исправного индекса (одно поколение) не чаще раза в это число секунд.
INDEX_PREV_INTERVAL_SEC = 600.0
# Необязательный ключ сессии: хэш аварийного снимка ``.draft.fb2``, который сессия уже содержит.
SESSION_DRAFT_SHA_KEY = "draft_sha256"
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


def native_baseline_path(data_dir: Path | str, entry_id: str) -> Path:
    """Эталон исходного EPUB черновика нативной книги: ``<data_dir>/baselines/<entry_id>.epub``."""
    return Path(data_dir) / "baselines" / f"{sanitize_fs_name(entry_id, 'book')}.epub"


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


def protected_output(entry: dict) -> bool:
    """Прежний результат рядом с книгой, исходник и резервная копия не принадлежат Studio."""
    if (entry.get("save_mode") or "library") != "library":
        return True
    if not entry.get("output_path"):
        return False
    try:
        out = Path(entry["output_path"]).resolve()
        if entry.get("backup_path") and out == Path(entry["backup_path"]).resolve():
            return True
        if entry.get("source_path"):
            src = Path(entry["source_path"]).resolve()
            # В 2.22.0 фоновая запись могла уже заменить старый режим на library.
            if out == src or out == Path(str(src) + ".bak"):
                return True
            stem, _ = _split_source_name(src.name)
            fmt = fmt_registry.format_from_output_path(out)
            return out == src.with_name(fmt_registry.result_name(stem, fmt))
    except (OSError, RuntimeError, ValueError):
        return True
    return False


def _check_library_path(root: Path, path: Path) -> None:
    if (not _within(path, root) or _has_link(path)
            or not LibraryStore._is_strictly_within(path, root)):
        raise ValueError("Небезопасный путь в библиотеке")


def _can_retry_directory(book_dir: Path, source: Path, reservation: tuple) -> bool:
    """Повтор в том же процессе допускает только свою папку и её резервную копию."""
    if not reservation or reservation[0] != str(book_dir):
        return False
    try:
        folder = win_long_path(book_dir)
        info = folder.stat()
        if not info.st_ino or reservation[1:] != (info.st_dev, info.st_ino):
            return False
        backup = folder / "backup" / source.name
        if _has_link(backup) or any(p != backup.parent for p in folder.iterdir()):
            return False
        return not backup.parent.exists() or all(
            p == backup and p.is_file() for p in backup.parent.iterdir()
        )
    except OSError:
        return False


def resolve_library_book_paths(
    library_root: Path | str,
    *,
    author: str,
    title: str,
    source_path: Path | str,
    ext: str = ".fb2",
    owned_output: Path | None = None,
    reservation: tuple = (),
    pin_in_place: bool = False,
    create: bool = False,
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
    ext_clean = "." + (str(ext or "").strip().lower().lstrip(".") or "fb2")
    if not re.fullmatch(r"\.[a-z0-9]+", ext_clean):
        raise ValueError("Недопустимое расширение книги")
    base = root / author_dir / title_dir
    hashed = f"{title_dir}_{_source_hash(src)}"
    # Только индекс может подтвердить владение. Сохраняем также имя после
    # переноса с коллизией, даже если исходная папка с тех пор освободилась.
    reuse = False
    if owned_output is not None:
        old = owned_output.parent
        reuse = pin_in_place or (old.parent == base.parent and (
            old == base or old.name == hashed or re.fullmatch(re.escape(hashed) + r"_\d+", old.name)
        ))
    if reuse:
        book_dir = owned_output.parent if pin_in_place or old != base else base
        output_path = owned_output.with_suffix(ext_clean)
        if output_path != owned_output and os.path.lexists(win_long_path(output_path)):
            raise FileExistsError(output_path)
    else:
        for number in range(1000):
            book_dir = base if not number else base.with_name(hashed if number == 1 else f"{hashed}_{number}")
            _check_library_path(root, book_dir)
            if not os.path.lexists(win_long_path(book_dir)):
                break
            if _can_retry_directory(book_dir, src, reservation):
                reuse = True
                break
        else:
            raise FileExistsError(base)
        output_path = book_dir / f"{book_dir.name}_fixed{ext_clean}"
    backup_path = book_dir / "backup" / src.name
    _check_library_path(root, output_path)
    _check_library_path(root, backup_path)
    if create:
        win_long_path(book_dir).mkdir(parents=True, exist_ok=bool(reuse))
        _check_library_path(root, output_path)
        _check_library_path(root, backup_path)
    return book_dir, output_path, backup_path


def _unlink_quiet(path: Path | str) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def copy_file_clean(src: Path | str, dst: Path | str) -> None:
    """``shutil.copy2``, который при обрыве или нехватке места не оставляет недописанную копию."""
    try:
        shutil.copy2(src, dst)
    except BaseException:
        _unlink_quiet(dst)
        raise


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
    if _has_link(bak):
        raise ValueError("Небезопасный путь резервной копии")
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
        if _has_link(alt):
            raise ValueError("Небезопасный путь резервной копии")
        durable.copy_verified(src, alt)
        return alt if alt.is_file() else None
    durable.copy_verified(src, bak)
    return bak if bak.is_file() else None


def _norm_abs(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _has_link(path: Path | str) -> bool:
    """True, если путь (существующая его часть) проходит через ссылку или junction.

    Проверяется каждый компонент через ``lstat`` (а не сравнение с ``resolve()``: короткие
    имена 8.3 вроде ``RUNNER~1`` в TEMP не должны считаться ссылкой).
    """
    import stat as _stat

    # Облачные папки (OneDrive) тоже reparse point, но это не ссылка: смотрим только на тег.
    link_tags = {getattr(_stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
                 getattr(_stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)}
    cur = Path(os.path.abspath(str(path)))
    try:
        while True:
            if os.path.lexists(win_long_path(cur)):
                st = os.lstat(win_long_path(cur))
                if _stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in link_tags:
                    return True
            if cur.parent == cur:
                return False
            cur = cur.parent
    except (OSError, ValueError):
        return True


def _within(child: Path | str, parent: Path | str, *, strict: bool = True) -> bool:
    c, p = _norm_abs(child), _norm_abs(parent)
    if c == p:
        return not strict
    return c.startswith(p.rstrip("\\/") + os.sep)


def relocate_book_dir(
    library_root: Path | str,
    old_dir: Path | str,
    new_dir: Path | str,
    *,
    output_path: Path | str = "",
    backup_path: Path | str = "",
    out_format: str | None = None,
    protected_paths: tuple | list = (),
    on_plan: Callable[[dict], None] | None = None,
) -> dict:
    """Безопасно переносит папку книги внутри библиотеки (``<автор>/<название>`` → новые имена).

    ``on_plan`` (журнал намерений, этап 18) получает план ПЕРЕД первым переименованием:
    ``{"old", "new", "case_only", "shared", "moves": [[src, dst], …], "tmp"}``. Если обработчик
    бросает ``OSError``, ничего не переносится.

    Контракт:
    - обе папки строго внутри ``library_root``; ни старый, ни новый путь не проходят через
      ссылки/junction (ничего не разыменовываем); новая не вложена в старую и наоборот;
    - занятое имя новой папки не перезаписывается: добавляется суффикс ``_2``, ``_3``…;
    - если в старой папке лежат чужие файлы из ``protected_paths`` (исходник, файлы других книг),
      переносятся только ``output_path`` и ``backup_path`` этой книги, иначе папка целиком
      (``os.rename``, без копирования);
    - готовый файл с типовым именем ``<старая папка>_fixed.<ext>`` переименовывается под новую папку;
    - опустевшие родительские папки (старый автор) удаляются вверх до ``library_root``;
    - при ошибке (файл занят другой программой и т.п.) всё, что успели перенести, возвращается
      назад, и результат ``ok=False`` с прежними путями.

    Возвращает ``{"ok", "moved", "code", "message", "book_dir", "output_path", "backup_path",
    "removed_dirs"}``; пути — строки (пустые, если не были заданы).
    """
    root = Path(library_root)
    old = Path(old_dir)
    new = Path(new_dir)
    out_s = str(output_path or "")
    bak_s = str(backup_path or "")
    res = {"ok": False, "moved": False, "code": "", "message": "", "book_dir": str(old),
           "output_path": out_s, "backup_path": bak_s, "removed_dirs": []}

    def fail(code: str, message: str) -> dict:
        res.update(code=code, message=message)
        return res

    if not str(library_root or "").strip() or not win_long_path(root).is_dir() or _has_link(root):
        return fail("no_root", "Папка библиотеки не найдена")
    if not win_long_path(old).is_dir() or win_long_path(old).is_symlink() or _has_link(old):
        return fail("bad_source", "Папка книги не найдена или это ссылка")
    if not _within(old, root) or not _within(new, root):
        return fail("outside", "Перенос возможен только внутри папки библиотеки")
    if _norm_abs(old) == _norm_abs(new) and str(old) == str(new):
        res.update(ok=True)
        return res
    if _within(new, old) or (_within(old, new) and _norm_abs(old) != _norm_abs(new)):
        return fail("nested", "Новая папка не может быть внутри старой")
    anc = new.parent
    while not win_long_path(anc).exists() and anc != anc.parent:
        anc = anc.parent
    if _has_link(anc) or not _within(anc, root, strict=False):
        return fail("outside", "Перенос возможен только внутри папки библиотеки")

    case_only = _norm_abs(old) == _norm_abs(new)
    if not case_only:
        base_name = new.name
        n = 2
        while win_long_path(new).exists():
            if n > 99:
                return fail("collision", "Не удалось подобрать свободное имя папки")
            new = new.with_name(f"{base_name}_{n}")
            n += 1

    own = [Path(p) for p in (out_s, bak_s) if p]
    shared = any(
        _within(p, old) and _norm_abs(p) not in {_norm_abs(o) for o in own}
        for p in (Path(str(x)) for x in protected_paths if x)
    )
    if shared and case_only:
        return fail("shared", "В папке книги есть чужие файлы")
    created_parents: list[Path] = []
    p = new.parent
    while not win_long_path(p).exists():
        created_parents.append(p)
        p = p.parent

    def undo_parents() -> None:
        for d in created_parents:
            try:
                os.rmdir(win_long_path(d))
            except OSError:
                pass

    moved_files: list[tuple[Path, Path]] = []
    try:
        win_long_path(new.parent).mkdir(parents=True, exist_ok=True)
        if on_plan is not None:
            plan_moves = (
                [[str(old), str(new)]] if not shared else
                [[str(s), str(new / Path(os.path.relpath(s, old)))]
                 for s in own if win_long_path(s).is_file() and not win_long_path(s).is_symlink() and _within(s, old)]
            )
            on_plan({"old": str(old), "new": str(new), "case_only": case_only, "shared": shared,
                     "moves": plan_moves, "tmp": str(old.with_name(f".{old.name}.relocate")) if case_only else ""})
        if not shared:
            if case_only:
                tmp = old.with_name(f".{old.name}.relocate")
                os.rename(win_long_path(old), win_long_path(tmp))
                durable.crash_point("relocate.mid_moves")
                try:
                    os.rename(win_long_path(tmp), win_long_path(new))
                except OSError:
                    os.rename(win_long_path(tmp), win_long_path(old))
                    raise
            else:
                durable.crash_point("relocate.mid_moves")
                os.rename(win_long_path(old), win_long_path(new))
        else:
            win_long_path(new).mkdir()
            created_parents.insert(0, new)
            for src_p in own:
                if not win_long_path(src_p).is_file() or win_long_path(src_p).is_symlink() or not _within(src_p, old):
                    continue
                dst = new / Path(os.path.relpath(src_p, old))
                win_long_path(dst.parent).mkdir(parents=True, exist_ok=True)
                if dst.parent != new and dst.parent not in created_parents:
                    created_parents.insert(0, dst.parent)
                os.rename(win_long_path(src_p), win_long_path(dst))
                moved_files.append((src_p, dst))
                durable.crash_point("relocate.mid_moves")
        durable.crash_point("relocate.after_move")
    except OSError as exc:
        for src_p, dst in reversed(moved_files):
            try:
                os.rename(win_long_path(dst), win_long_path(src_p))
            except OSError:
                pass
        undo_parents()
        return fail("locked", f"Не удалось перенести папку книги: {exc}")

    def mapped(path_s: str) -> str:
        if not path_s:
            return ""
        p_ = Path(path_s)
        if not _within(p_, old):
            return path_s
        if shared and not any(_norm_abs(p_) == _norm_abs(s) for s, _d in moved_files):
            return path_s
        return str(new / Path(os.path.relpath(p_, old)))

    new_out = mapped(out_s)
    new_bak = mapped(bak_s)
    if new_out and not case_only:
        fmt = out_format or fmt_registry.format_from_output_path(new_out)
        cur = Path(new_out)
        if cur.parent == new and cur.name == fmt_registry.result_name(old.name, fmt):
            renamed = new / fmt_registry.result_name(new.name, fmt)
            if not win_long_path(renamed).exists():
                try:
                    os.rename(win_long_path(cur), win_long_path(renamed))
                    new_out = str(renamed)
                except OSError:
                    pass  # имя файла не главное: книга уже в новой папке
    removed: list[str] = []
    if shared:
        removed.extend(LibraryStore._prune_empty_parents(old / "backup", root))
    removed.extend(LibraryStore._prune_empty_parents(old if shared else old.parent, root))
    res.update(ok=True, moved=True, book_dir=str(new), output_path=new_out, backup_path=new_bak,
               removed_dirs=removed)
    return res


class IndexDamagedError(OSError):
    """Индекс библиотеки повреждён и ещё не восстановлен: запись отклонена, чтобы не затереть записи."""


class LibraryStore:
    """Постоянный индекс библиотеки книг (library.json) и сжатых сессий правок (sessions/*.json.gz)."""

    def __init__(self, data_dir: Path | str | None = None):
        self.data_dir = Path(data_dir) if data_dir is not None else get_library_data_dir()
        self.index_path = self.data_dir / "library.json"
        self.sessions_dir = self.data_dir / "sessions"
        # Рабочие FB2-копии книг, у которых результат EPUB/AZW3 (в папку библиотеки не попадают).
        self.work_dir = self.data_dir / "work"
        self._lock = threading.RLock()
        self.trash = LibraryTrash(self)
        # Защита индекса (этап 18): флаг повреждения, кэш сборки и время последней копии .prev.
        self._index_damaged = False
        self._damaged_cache: tuple | None = None
        self._prev_written_at: float | None = None
        # Слияния авторов лежат отдельным файлом: формат library.json не меняется.
        self.author_aliases = AuthorAliasStore(self.data_dir)
        self.author_ai_cache = AuthorAiCache(self.data_dir)
        self._draft_sha_cache: dict[str, tuple[tuple, str]] = {}

    def work_copy_path(self, entry_id: str) -> Path:
        """Путь рабочей FB2-копии книги (``work/<entry_id>.fb2``); файл может ещё не существовать."""
        return self.work_dir / f"{sanitize_fs_name(entry_id, 'book')}.fb2"

    def baseline_path(self, entry_id: str) -> Path:
        """Эталон исходного EPUB нативной книги (``baselines/<entry_id>.epub``); может не существовать."""
        return native_baseline_path(self.data_dir, entry_id)

    def _delete_cached_files(self, eid: str, errors: list[str]) -> None:
        """Удаляет только файлы конкретной записи, сохраняя чужие и потерянные черновики."""
        if not eid or Path(eid).name != eid:
            errors.append(str(eid))
            return
        for path in (self.sessions_dir / f"{eid}.json.gz", self.work_copy_path(eid),
                     self.draft_copy_path(eid), self.baseline_path(eid)):
            try:
                if path.is_symlink():
                    errors.append(str(path))
                    continue
                path.unlink(missing_ok=True)
            except OSError as exc:
                errors.append(f"{path}: {exc}")

    def draft_copy_path(self, entry_id: str) -> Path:
        """Аварийный снимок нативного EPUB (``work/<entry_id>.draft.fb2``); может не существовать."""
        work = self.work_copy_path(entry_id)
        return work.with_name(work.stem + ".draft.fb2")

    def draft_sha256(self, entry_id: str) -> str:
        """SHA-256 текущего ``.draft.fb2`` книги («» — снимка нет или он не читается).

        Хэш кэшируется по (размер, mtime): сессия пишется часто, а снимок меняется редко.
        """
        p = self.draft_copy_path(entry_id)
        try:
            if not p.is_file() or p.is_symlink():
                return ""
            st = p.stat()
            key = (str(p), int(st.st_size), int(st.st_mtime_ns))
            cached = self._draft_sha_cache.get(key[0])
            if cached and cached[0] == key:
                return cached[1]
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            sha = h.hexdigest()
            self._draft_sha_cache[key[0]] = (key, sha)
            return sha
        except OSError:
            return ""

    def session_supersedes_draft(self, entry_id: str, session: dict | None) -> bool:
        """Сессия новее аварийного снимка ``.draft.fb2``: её ``editor_xml`` — актуальный текст черновика.

        При записи сессии в неё кладётся ``draft_sha256`` — хэш снимка, лежавшего на диске в тот
        момент (сессия пишется из актуального состояния книги, значит, этот снимок она уже
        содержит). Снимок, записанный позже (сбой посреди «Сохранить»), имеет другой хэш —
        тогда новее он. Старые сессии без метки сравниваются по времени изменения файлов.
        """
        if not isinstance(session, dict) or not str(session.get("editor_xml") or "").strip():
            return False
        cur = self.draft_sha256(entry_id)
        if not cur:
            return True
        stamp = session.get(SESSION_DRAFT_SHA_KEY)
        if isinstance(stamp, str):
            return stamp == cur
        try:
            sess_path = self.sessions_dir / f"{str(entry_id).strip()}.json.gz"
            return sess_path.stat().st_mtime_ns > self.draft_copy_path(entry_id).stat().st_mtime_ns
        except OSError:
            return False

    def _write_session_unlocked(self, eid: str, session_payload: dict) -> None:
        """Атомарная запись ``sessions/<id>.json.gz`` с меткой текущего аварийного снимка."""
        payload = dict(session_payload)
        payload[SESSION_DRAFT_SHA_KEY] = self.draft_sha256(eid)
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        sess_path = self.sessions_dir / f"{eid}.json.gz"
        raw_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        # Нет места или обрыв: прежняя сессия остаётся, недописанный .part удаляется (durable).
        durable.write_bytes(sess_path, gzip.compress(raw_bytes, compresslevel=5))

    def _remove_work_copy(self, entry_id: str) -> None:
        """Удаляет рабочую FB2-копию книги и её черновик (служебные файлы приложения)."""
        work = self.work_copy_path(entry_id)
        for p in (work, self.draft_copy_path(entry_id)):
            try:
                if p.exists() and not p.is_symlink():
                    p.unlink(missing_ok=True)
            except OSError:
                pass

    def _quarantine_corrupt_index(self, exc: Exception) -> Path | None:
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
        return target

    @staticmethod
    def _entries_from_raw(raw) -> list[dict] | None:
        """Записи из разобранного JSON индекса; ``None`` — структура не похожа на индекс."""
        items = raw if isinstance(raw, list) else (raw.get("entries") if isinstance(raw, dict) else None)
        if not isinstance(items, list):
            return None
        return [_normalize_entry_timestamps(x) for x in items if isinstance(x, dict) and x.get("id")]

    @property
    def index_prev_path(self) -> Path:
        """Предыдущее поколение исправного индекса (``library.json.prev``)."""
        return self.index_path.with_name(self.index_path.name + ".prev")

    def _read_index_unlocked(self) -> list[dict]:
        """Читает индекс. Нет файла — норма (``[]``). Повреждённый индекс не затирается пустым
        списком: из него (и из ``.prev``/сессий) собираются записи, копия остаётся в карантине."""
        if not self.index_path.is_file():
            return []
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return self._on_damaged_index(exc)
        entries = self._entries_from_raw(raw)
        if entries is None:
            return self._on_damaged_index(ValueError("неожиданная структура library.json"))
        return entries

    def _index_signature(self) -> tuple | None:
        try:
            st = self.index_path.stat()
            return (int(st.st_size), int(st.st_mtime_ns))
        except OSError:
            return None

    def _on_damaged_index(self, exc: Exception) -> list[dict]:
        """Повреждённый индекс: карантин, сборка записей, перезапись исправным файлом.

        Пока исправный индекс не записан (``_index_damaged``), любая другая запись индекса
        отклоняется — иначе остальные книги пропали бы из списка.
        """
        sig = self._index_signature()
        cached = getattr(self, "_damaged_cache", None)
        if cached is not None and cached[0] == sig:
            return [dict(e) for e in cached[1]]
        quarantined = self._quarantine_corrupt_index(exc)
        entries, source = self._rebuild_index_entries()
        self._index_damaged = True
        self._damaged_cache = (sig, entries)
        if quarantined is not None:
            try:
                self._write_index_unlocked(entries, _recovering=True)
            except OSError as werr:
                logging.getLogger(LOGGER_NAME).warning(
                    "Индекс библиотеки не перезаписан после повреждения: %s", type(werr).__name__)
            else:
                self._index_damaged = False
                self._damaged_cache = None
        try:
            logging.getLogger(LOGGER_NAME).warning(
                "Индекс библиотеки собран заново: источник=%s, записей=%d", source, len(entries))
        except Exception:
            pass
        return [dict(e) for e in entries]

    def _rebuild_index_entries(self) -> tuple[list[dict], str]:
        """Записи для повреждённого индекса: ``.prev``, иначе сессии и рабочие копии (по файлам книг)."""
        prev = self.index_prev_path
        if prev.is_file():
            try:
                entries = self._entries_from_raw(json.loads(prev.read_text(encoding="utf-8")))
            except Exception:
                entries = None
            if entries is not None:
                return entries, "prev"
        return self._entries_from_disk(), "disk"

    def _entries_from_disk(self) -> list[dict]:
        """Минимальные записи по ``sessions/*.json.gz`` и ``work/*.fb2``: статус «нужно проверить»."""
        found: dict[str, dict] = {}
        now_ms = int(time.time() * 1000)
        try:
            session_files = sorted(self.sessions_dir.glob("*.json.gz"))
        except OSError:
            session_files = []
        for sp in session_files:
            eid = sp.name[:-len(".json.gz")]
            if not eid:
                continue
            try:
                with gzip.open(sp, "rb") as gz:
                    sess = json.loads(gz.read().decode("utf-8"))
            except Exception:
                sess = None
            st = sess.get("stats") if isinstance(sess, dict) and isinstance(sess.get("stats"), dict) else {}
            out_path = str(st.get("fixed_path") or "")
            if out_path and not Path(out_path).is_file():
                out_path = ""
            work_p = self.work_copy_path(eid)
            title = str(st.get("book_title") or "").strip() or eid
            author = str(st.get("book_author") or "").strip()
            found[eid] = {
                "id": eid, "title": title, "author": author, "author_display": normalize_author_display(author),
                "source_path": str(st.get("source_path") or out_path or ""),
                "output_path": out_path, "book_dir": str(st.get("book_dir") or (Path(out_path).parent if out_path else "")),
                "backup_path": str(st.get("backup_path") or ""),
                "work_path": str(work_p) if work_p.is_file() else str(st.get("work_path") or ""),
                "status": "done", "finalized": bool(out_path), "unsaved": True,
                "recovered_from": "session", "updated_at": now_ms, "created_at": now_ms,
            }
        try:
            work_files = sorted(self.work_dir.glob("*.fb2"))
        except OSError:
            work_files = []
        for wp in work_files:
            stem = wp.name[:-len(".fb2")]
            eid = stem[:-len(".draft")] if stem.endswith(".draft") else stem
            if not eid or eid in found:
                continue
            found[eid] = {
                "id": eid, "title": eid, "author": "", "author_display": normalize_author_display(""),
                "source_path": "", "output_path": "", "book_dir": "", "backup_path": "",
                "work_path": str(self.work_copy_path(eid)), "status": "done", "finalized": False,
                "unsaved": True, "recovered_from": "work", "updated_at": now_ms, "created_at": now_ms,
            }
        return list(found.values())

    def recover_index(self) -> dict:
        """Явное восстановление индекса: ``{"ok", "source", "count"}``. Файлы книг не трогаются.

        Исправный индекс остаётся как есть (``source="intact"``); повреждённый собирается из
        ``library.json.prev``, иначе из сессий и рабочих копий, и перезаписывается.
        """
        with self._lock:
            if self.index_path.is_file():
                try:
                    entries = self._entries_from_raw(json.loads(self.index_path.read_text(encoding="utf-8")))
                except Exception:
                    entries = None
                if entries is not None:
                    self._index_damaged = False
                    return {"ok": True, "source": "intact", "count": len(entries)}
                entries = self._on_damaged_index(ValueError("recover_index"))
                return {"ok": not self._index_damaged, "source": "rebuilt", "count": len(entries)}
            # Нет файла индекса — это норма (свежая установка, очищенная библиотека): ничего не собираем.
            return {"ok": True, "source": "absent", "count": 0}

    def _keep_prev_index(self) -> None:
        """Перед записью нового индекса сохраняет прежний исправный как ``.prev`` (раз в 10 минут).

        Первая запись за сессию делает копию всегда. Одно поколение, без истории; сбой копии
        (нет места и т. п.) запись индекса не останавливает — это страховка, а не условие записи.
        """
        now = time.monotonic()
        last = getattr(self, "_prev_written_at", None)
        if last is not None and now - last < INDEX_PREV_INTERVAL_SEC:
            return
        try:
            if not self.index_path.is_file():
                return
            raw = self.index_path.read_bytes()
            if self._entries_from_raw(json.loads(raw.decode("utf-8"))) is None:
                return  # текущий индекс повреждён: его .prev не заменяем
            durable.write_bytes(self.index_prev_path, raw)
            self._prev_written_at = now
        except Exception as exc:
            try:
                logging.getLogger(LOGGER_NAME).info("Копия индекса .prev не записана: %s", type(exc).__name__)
            except Exception:
                pass

    def _write_index_unlocked(self, entries: list[dict], *, _recovering: bool = False) -> None:
        if getattr(self, "_index_damaged", False) and not _recovering:
            raise IndexDamagedError("Индекс библиотеки повреждён и ещё не восстановлен: запись отклонена")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, indent=2)
        if not _recovering:
            self._keep_prev_index()
        durable.write_bytes(self.index_path, payload.encode("utf-8"))  # прежний индекс остаётся целым при сбое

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

        # Жизненный цикл (этап 2): «черновик» живёт в служебной папке приложения, «финализирована» —
        # итоговый файл записан по «Сохранить». У старых записей поля нет: книга, у которой готовый
        # файл уже лежит на диске, считается финализированной (полная обратная совместимость).
        if "finalized" not in out:
            out["finalized"] = out_exists
        finalized = bool(out.get("finalized"))
        out["finalized"] = finalized
        out["metadata_verified"] = bool(out.get("metadata_verified"))
        out["metadata_verified_at"] = normalize_library_timestamp_ms(out.get("metadata_verified_at"))

        out["output_exists"] = out_exists
        out["source_exists"] = src_exists
        out["backup_exists"] = bak_exists
        out["book_dir_exists"] = bdir_exists
        out["file_saved"] = out_exists
        # «Сохранено» — только финализированная книга без правок после сохранения.
        out["saved_current"] = bool(finalized and out_exists and not out.get("unsaved"))
        draft_copy = bool(out["work_exists"] or (
            work_s and Path(work_s).with_name(Path(work_s).stem + ".draft.fb2").is_file()
        ))
        out["missing_files"] = not (out_exists or src_exists or bak_exists or draft_copy)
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
        # Обработанная, но ещё не сохранённая книга (итоговый файл не записан или устарел).
        out["is_draft"] = bool(out.get("status") == "done" and not finalized)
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

    def exclusive_output(self, entry_id: str) -> Path | None:
        """Готовый файл этого ID, если на него не указывает другая запись старого индекса."""
        with self._lock:
            entries = self._read_index_unlocked()
        entry = next((e for e in entries if e.get("id") == entry_id), None)
        if not entry or not entry.get("output_path"):
            return None
        target = Path(entry["output_path"])
        for other in entries:
            if other.get("id") == entry_id:
                continue
            for key in ("output_path", "source_path", "backup_path"):
                if other.get(key) and _norm_abs(other[key]) == _norm_abs(target):
                    return None
        return target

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
                self._carry_output_fingerprint(rec, prev)
                entries = [rec if e.get("id") == eid else e for e in entries]
            else:
                entries.insert(0, rec)
            self._write_index_unlocked(entries)

            if session_payload is not None:
                self._write_session_unlocked(eid, session_payload)

            return self._annotate_entry(rec)

    @staticmethod
    def _carry_output_fingerprint(rec: dict, prev: dict) -> None:
        """Хеш готового файла переносится из прежней записи, только пока файл тот же (путь и размер)."""
        if any(k in rec for k in OUTPUT_FINGERPRINT_FIELDS) or not prev.get("output_sha256"):
            return
        out_s = str(rec.get("output_path") or "")
        if not out_s or _norm_abs(out_s) != _norm_abs(str(prev.get("output_path") or "")):
            return
        try:
            if int(Path(out_s).stat().st_size) != int(prev.get("output_size") or -1):
                return
        except (OSError, ValueError):
            return
        for key in OUTPUT_FINGERPRINT_FIELDS:
            if key in prev:
                rec[key] = prev[key]

    def link_works(self, entry_ids: set[str], work_id: str) -> bool:
        """Commit one confirmed grouping in a single index replacement."""
        with self._lock:
            entries = self._read_index_unlocked()
            if not entry_ids.issubset({e["id"] for e in entries}):
                return False
            for e in entries:
                if e["id"] in entry_ids:
                    e["work_id"] = work_id
            self._write_index_unlocked(entries)
            return True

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
                self._write_session_unlocked(eid, session_payload)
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
        skipped_files: list[str] = []
        result = {
            "skipped_files": skipped_files,
            "deleted_files": deleted_files,
            "deleted_dirs": deleted_dirs,
            "skipped_outside": skipped_outside,
            "errors": errors,
        }
        candidates = [str(entry[k]) for k in ("output_path", "backup_path") if entry.get(k)]
        root = cls._safe_resolve(library_dir) if library_dir else None
        if root is None or not root.is_dir():
            skipped_outside.extend(candidates)
            return result

        book_dir = str(entry.get("book_dir") or "")
        if book_dir and not cls._is_strictly_within(book_dir, root):
            skipped_outside.append(book_dir)

        source = Path(str(entry.get("source_path") or ""))
        src_res = cls._safe_resolve(source)
        if not source.is_absolute() or not source.name or src_res is None:
            skipped_files.extend(candidates)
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
                skipped_files.append(raw)
                continue
            if book_dir and path.parent != Path(book_dir) and not (
                field == "backup_path" and path.parent == Path(book_dir) / "backup"
            ):
                skipped_files.append(raw)
                continue
            if not cls._matches_generated_name(path, source, field):
                skipped_files.append(raw)
                continue
            try:
                if not path.is_file() or path.is_symlink() or path.stat().st_nlink > 1:
                    skipped_files.append(raw)
                    continue
                path.unlink()
                deleted_files.append(str(path))
                deleted_dirs.extend(cls._prune_empty_parents(path.parent, root))
            except OSError as exc:
                errors.append(f"{path}: {exc}")
        return result

    @staticmethod
    def has_draft(entry: dict) -> bool:
        return bool(entry.get("unsaved") or (
            entry.get("finalized") is False and entry.get("status") == "done"
        ))

    def delete_entry(
        self,
        entry_id: str,
        *,
        delete_files: bool = False,
        library_dir: Path | str | None = None,
    ) -> dict:
        """По умолчанию переносит запись с кэшем в корзину. Полное удаление ограничено папкой библиотеки."""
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
            if target_entry is None or (not delete_files and self.has_draft(target_entry)):
                return {"removed": False, "draft_blocked": target_entry is not None,
                        "deleted_files": [], "deleted_dirs": [], "skipped_outside": [], "errors": []}
            filtered = [e for e in entries if e.get("id") != eid]
            changed = len(filtered) != len(entries)
            if delete_files:
                self._write_index_unlocked(filtered)
            else:
                self.trash.remove_from_index([target_entry], filtered)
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
            self._delete_cached_files(eid, file_res["errors"])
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
        """Переносит всю полку в корзину либо явно удаляет записи вместе с файлами в library_dir."""
        with self._lock:
            entries = self._read_index_unlocked()
            if not delete_files and any(self.has_draft(e) for e in entries):
                return {"removed_count": 0, "draft_blocked": True, "deleted_files": [],
                        "deleted_dirs": [], "skipped_outside": [], "errors": []}
            removed_count = len(entries)
            deleted_files: list[str] = []
            deleted_dirs: list[str] = []
            skipped_outside: list[str] = []
            errors: list[str] = []

            skipped_files: list[str] = []
            if delete_files:
                sources = self._protected_paths(entries, ("source_path",))
                for entry in entries:
                    res = self._delete_entry_files_unlocked(entry, library_dir, sources)
                    deleted_files.extend(res["deleted_files"])
                    deleted_dirs.extend(res["deleted_dirs"])
                    skipped_outside.extend(res["skipped_outside"])
                    skipped_files.extend(res["skipped_files"])
                    errors.extend(res["errors"])

            if delete_files:
                self._write_index_unlocked([])
            else:
                self.trash.remove_from_index(entries, [])

            # Очищаем только известные записи. Сироты могут понадобиться для восстановления.
            for entry in entries:
                self._delete_cached_files(entry.get("id"), errors)

            return {
                "removed_count": removed_count,
                "skipped_files": skipped_files,
                "deleted_files": deleted_files,
                "deleted_dirs": deleted_dirs,
                "skipped_outside": skipped_outside,
                "errors": errors,
            }
