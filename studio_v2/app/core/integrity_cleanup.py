"""Уборка найденных проверкой целостности лишних файлов (отдельно от read-only ``integrity``).

Файл можно убрать, только если он по-прежнему числится лишним при свежей проверке: так нельзя
удалить файл книги, которая успела появиться в индексе. Файлы уходят в корзину Windows
(возврат — обычным «Восстановить»), безвозвратно ничего не удаляется.
"""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from typing import Any, Callable

from app.core import integrity

# Коды находок, которые можно убрать. Остальные (повреждённый индекс, недоступный том и т.п.) — только показать.
CLEANABLE_CODES = frozenset({
    "orphan_work", "orphan_session", "orphan_baseline", "orphan_library_file", "temp_leftover",
})


def _recycle_windows(path: Path) -> None:
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("wFunc", ctypes.c_uint),
            ("pFrom", ctypes.c_wchar_p),
            ("pTo", ctypes.c_wchar_p),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", ctypes.c_int),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_wchar_p),
        ]

    FO_DELETE, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_NOERRORUI, FOF_SILENT = 3, 0x40, 0x10, 0x400, 0x4
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = str(path) + "\0"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0 or op.fAnyOperationsAborted:
        raise OSError(f"SHFileOperation rc={rc}")


def move_to_recycle_bin(path: Path) -> None:
    if sys.platform != "win32":
        raise OSError("recycle bin is available on Windows only")
    _recycle_windows(path)


def current_extras(data_dir: Path, library_dir: Path | None, lang: str = "ru") -> list[dict[str, Any]]:
    entries, _ = integrity._read_index_raw(Path(data_dir) / "library.json")
    return integrity._scan_orphans_and_extras(
        data_dir=Path(data_dir),
        library_dir=library_dir,
        entries=entries,
        seen_temp_paths=set(),
        cancel_event=None,
        lang=lang,
    )


def cleanup(
    data_dir: Path,
    library_dir: Path | None,
    paths: list[str],
    *,
    recycle: Callable[[Path], None] = move_to_recycle_bin,
    lang: str = "ru",
) -> dict[str, Any]:
    """Убирает в корзину запрошенные пути, подтверждённые свежей проверкой. Возвращает отчёт."""
    allowed = {
        integrity._norm_abs(x["path"]): x
        for x in current_extras(data_dir, library_dir, lang)
        if x.get("code") in CLEANABLE_CODES and x.get("path")
    }
    moved: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []
    for raw in paths:
        key = integrity._norm_abs(str(raw))
        found = allowed.get(key)
        if found is None:
            skipped.append(str(raw))
            continue
        target = Path(found["path"])
        if not target.is_file():
            skipped.append(str(raw))
            continue
        try:
            recycle(target)
            moved.append(str(target))
        except OSError as exc:
            errors.append(f"{target.name}: {exc}")
    return {"moved": moved, "skipped": skipped, "errors": errors}


def revealable(data_dir: Path, library_dir: Path | None, path: str, lang: str = "ru") -> Path | None:
    """Путь можно показать в проводнике, только если он значится в свежем списке находок."""
    key = integrity._norm_abs(str(path))
    for x in current_extras(data_dir, library_dir, lang):
        if x.get("path") and integrity._norm_abs(x["path"]) == key and os.path.exists(x["path"]):
            return Path(x["path"])
    return None
