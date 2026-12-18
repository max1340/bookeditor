# -*- coding: utf-8 -*-
"""Надёжная запись файлов и точки обрыва для тестов (этап 18 плана 2.16).

* :func:`write_bytes` — ``.part`` рядом, ``fsync``, замена; при ошибке временный файл удаляется.
* :func:`copy_verified` — копия через ``.part`` с проверкой хеша: обрыв не оставляет полуфайл на месте цели.
* :func:`crash_point` — в обычной работе ничего не делает; только при одновременно заданных
  ``FB2RS_TEST_PROFILE`` и ``FB2RS_CRASH_POINT`` завершает процесс (``os._exit(86)``) в названной точке.
  Нужна только стресс-тестам дочернего процесса.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from .formats._staging import (  # noqa: F401  (реэкспорт для сервиса)
    discard_part,
    new_part,
    notify_replace,
    replace_with_retry,
    watch_replacements,
    win_long_path,
)

CRASH_EXIT_CODE = 86
_UNSET = object()
_crash_name = _UNSET


def sha256_file(path: Path | str) -> str:
    """SHA-256 файла; ``""`` — файла нет."""
    h = hashlib.sha256()
    try:
        with open(win_long_path(path), "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
    except FileNotFoundError:
        return ""
    return h.hexdigest()


def write_bytes(path: Path | str, data: bytes, *, track: bool = False,
                crash_before: str = "", crash_after: str = "") -> str:
    """Атомарно записывает ``data`` в ``path`` (``.part`` + fsync + замена). Возвращает SHA-256.

    ``track=True`` — готовый файл книги: замена видна наблюдателю намерений
    (:func:`watch_replacements`). Служебные записи (индекс, сессии, алиасы) идут без него.
    ``crash_before`` / ``crash_after`` — имена точек обрыва до и после замены (для стресс-тестов).
    """
    target = win_long_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = new_part(target)
    try:
        with open(part, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if crash_before:
            crash_point(crash_before)
        replace_with_retry(part, target, track=track)
    except BaseException:
        discard_part(part)
        raise
    if crash_after:
        crash_point(crash_after)
    return hashlib.sha256(data).hexdigest()


def copy_verified(src: Path | str, dst: Path | str, expected_sha: str = "", *, track: bool = False) -> str:
    """Копирует ``src`` в ``dst`` через ``.part`` и сверяет хеш (и ``expected_sha``, если задан).

    Возвращает SHA-256 копии. Несовпадение или ошибка — ``OSError`` без изменения ``dst``.
    """
    import shutil

    source = win_long_path(src)
    target = win_long_path(dst)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = new_part(target)
    try:
        shutil.copy2(source, part)
        digest = sha256_file(part)
        if expected_sha and digest != expected_sha:
            raise OSError("copy_verified: хеш источника не совпал с ожидаемым")
        if digest != sha256_file(source):
            raise OSError("copy_verified: копия не совпала с источником")
        replace_with_retry(part, target, track=track)
    except BaseException:
        discard_part(part)
        raise
    return digest


def _read_crash_env() -> str:
    if not os.environ.get("FB2RS_TEST_PROFILE"):
        return ""
    return str(os.environ.get("FB2RS_CRASH_POINT") or "")


def _die() -> None:  # подменяется в тестах
    os._exit(CRASH_EXIT_CODE)


def crash_point(name: str) -> None:
    """Точка обрыва для стресс-тестов. Окружение читается один раз; без него — пустая операция."""
    global _crash_name
    if _crash_name is _UNSET:
        _crash_name = _read_crash_env()
    if _crash_name and _crash_name == name:
        _die()
