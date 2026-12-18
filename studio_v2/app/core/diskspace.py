# -*- coding: utf-8 -*-
"""Оценка и проверка свободного места перед записью книг (этап 16 плана 2.16).

Чистый Python: без webview/clr/tkinter, без ``app.server`` / ``app.desktop``. Модуль ничего
не пишет и не удаляет: он считает, сколько байт нужно на каждом томе, сверяет с
``shutil.disk_usage`` и умеет распознавать реальную ошибку «диск заполнен» (ENOSPC).

Правила (см. DESIGN-2.16.md, §7):

* том определяется по ближайшему существующему предку пути; одно и то же место на одном
  томе считается один раз (ключ — нормализованный абсолютный путь);
* запас: 10 % от нужного, но не меньше 16 МБ на том;
* для пакета временные файлы (.part, черновики) считаются по ``workers`` самым тяжёлым
  одновременным книгам, а готовые файлы и копии накапливаются по всем книгам;
* параллельные записи внутри процесса резервируют место (``reserve``), иначе две книги
  одновременно увидят одно и то же свободное место.
"""

from __future__ import annotations

import errno
import os
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .i18n import normalize_lang, tr

MIN_RESERVE_BYTES = 16 * 1024 * 1024
RESERVE_RATIO = 0.10

# Во сколько раз итоговый файл может быть больше рабочего FB2.
FORMAT_FACTORS: dict[str, float] = {"fb2": 1.0, "epub": 1.2, "azw3": 1.5}

_WIN_DISK_FULL = (112, 39)  # ERROR_DISK_FULL, ERROR_HANDLE_DISK_FULL
_WIN_UNAVAILABLE = (3, 21, 53, 67, 1231)  # путь, устройство не готово, сеть
_ERRNO_UNAVAILABLE = tuple(
    getattr(errno, n) for n in ("ENODEV", "ENXIO", "EHOSTUNREACH", "ENETUNREACH", "ENETDOWN") if hasattr(errno, n)
)
_ERRNO_FULL = tuple(getattr(errno, n) for n in ("ENOSPC", "EDQUOT") if hasattr(errno, n))


# ---------------------------------------------------------------- ошибки ОС

def _walk_oserrors(exc: BaseException | None):
    seen = 0
    while exc is not None and seen < 5:
        if isinstance(exc, OSError):
            yield exc
        exc = exc.__cause__ or exc.__context__
        seen += 1


def is_no_space(exc: BaseException | None) -> bool:
    """Реальная ошибка «нет места»: ENOSPC / EDQUOT / WinError 112 и 39."""
    for err in _walk_oserrors(exc):
        if err.errno in _ERRNO_FULL or getattr(err, "winerror", None) in _WIN_DISK_FULL:
            return True
    return False


def is_unavailable(exc: BaseException | None) -> bool:
    """Том или сетевой путь недоступен (отключён диск, пропала сеть)."""
    for err in _walk_oserrors(exc):
        if is_no_space(err):
            return False
        if getattr(err, "winerror", None) in _WIN_UNAVAILABLE or err.errno in _ERRNO_UNAVAILABLE:
            return True
    return False


# ---------------------------------------------------------------- форматирование

def format_bytes(n: int | float, lang: str = "ru") -> str:
    """Короткая подпись объёма: «300 МБ», «1,2 ГБ» / «300 MB», «1.2 GB»."""
    units = ("Б", "КБ", "МБ", "ГБ", "ТБ") if normalize_lang(lang) == "ru" else ("B", "KB", "MB", "GB", "TB")
    value = float(max(0, int(n)))
    idx = 0
    while value >= 1024 and idx < len(units) - 1:
        value /= 1024.0
        idx += 1
    if idx == 0 or value >= 100:
        text = str(int(round(value)))
    else:
        text = f"{value:.1f}"
        if text.endswith(".0"):
            text = text[:-2]
    if normalize_lang(lang) == "ru":
        text = text.replace(".", ",")
    return f"{text} {units[idx]}"


# ---------------------------------------------------------------- тома

@dataclass(frozen=True)
class VolumeRef:
    key: str          # одинаков у всех путей одного тома
    label: str        # что показать пользователю: «D:» или «\\\\srv\\share»
    probe: str = ""   # существующий каталог для shutil.disk_usage; пусто — том недоступен


def _volume_of(path: Path | str) -> VolumeRef:
    """Том по ближайшему существующему предку пути (подменяется в тестах)."""
    raw = str(path or "")
    try:
        absolute = os.path.abspath(raw)
    except (OSError, ValueError):
        return VolumeRef(key="?", label=raw[:3] or "?")
    drive = os.path.splitdrive(absolute)[0]
    label = drive or absolute.split(os.sep)[0] or os.sep
    cur = absolute
    for _ in range(64):
        try:
            if os.path.isdir(cur):
                try:
                    dev = os.stat(cur).st_dev
                except OSError:
                    dev = 0
                key = f"dev:{dev}" if dev else f"drv:{os.path.normcase(drive) or os.sep}"
                return VolumeRef(key=key, label=label, probe=cur)
        except OSError:
            pass
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    return VolumeRef(key=f"drv:{os.path.normcase(drive) or os.sep}", label=label)


def volume_of(path: Path | str) -> VolumeRef:
    return _volume_of(path)


def _disk_usage(probe: str):
    """Свободное место на томе (подменяется в тестах)."""
    return shutil.disk_usage(probe)


def free_bytes(path: Path | str) -> int | None:
    """Свободно на томе пути; ``None`` — том недоступен."""
    ref = volume_of(path)
    if not ref.probe:
        return None
    try:
        return int(_disk_usage(ref.probe).free)
    except OSError:
        return None


# ---------------------------------------------------------------- план

def _path_key(path: Path | str) -> str:
    raw = os.fspath(path)
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    try:
        return os.path.normcase(os.path.abspath(raw))
    except (OSError, ValueError):
        return os.path.normcase(raw)


def _size_of(path: Path | str | None) -> int:
    if not path:
        return 0
    try:
        return int(os.stat(path).st_size)
    except OSError:
        return 0


def result_bytes(input_bytes: int, fmt: str = "fb2", *, native_epub: bool = False) -> int:
    """Оценка размера итогового файла по размеру рабочего FB2 (нативный EPUB — как есть)."""
    base = max(0, int(input_bytes))
    if native_epub:
        return base
    return int(base * FORMAT_FACTORS.get(str(fmt or "fb2").lower(), 1.0)) + (1 if base else 0)


@dataclass
class BookNeed:
    """Нужное место одной книги: постоянные файлы и временные (освобождаются после записи)."""

    label: str = ""
    keep: dict[str, tuple[Path, int]] = field(default_factory=dict)
    temp: dict[str, tuple[Path, int]] = field(default_factory=dict)

    def add(self, path: Path | str, nbytes: int, *, temp: bool = False) -> "BookNeed":
        n = max(0, int(nbytes))
        if n <= 0:
            return self
        bucket = self.temp if temp else self.keep
        key = _path_key(path)
        old = bucket.get(key)
        if old is None or old[1] < n:
            bucket[key] = (Path(path), n)
        return self

    def add_file(self, path: Path | str, new_bytes: int, *, via_part: bool = True) -> "BookNeed":
        """Запись файла: прирост на томе + временный .part рядом (полного размера).

        Старый файл освобождается только после замены, поэтому ``.part`` считается целиком,
        а постоянный прирост — только разница с тем, что уже лежит.
        """
        grow = max(0, int(new_bytes) - _size_of(path))
        self.add(path, grow)
        if via_part:
            self.add(path, new_bytes, temp=True)
        return self

    def add_new_file(self, path: Path | str, nbytes: int) -> "BookNeed":
        """Файл создаётся, только если его ещё нет (резерв исходника, эталон EPUB)."""
        if nbytes and not os.path.exists(path):
            self.add(path, nbytes, temp=False)
        return self


@dataclass
class SpacePlan:
    books: list[BookNeed] = field(default_factory=list)

    def book(self, label: str = "") -> BookNeed:
        need = BookNeed(label=label)
        self.books.append(need)
        return need

    def __bool__(self) -> bool:
        return any(b.keep or b.temp for b in self.books)


def plan_book_write(
    plan: SpacePlan,
    *,
    target: Path | str | None,
    size: int,
    fmt: str = "fb2",
    native_epub: bool = False,
    target_size: int | None = None,
    force_work: bool = False,
    work: Path | str | None = None,
    backup: Path | str | None = None,
    backup_size: int = 0,
    baseline: Path | str | None = None,
    baseline_size: int = 0,
    session_path: Path | str | None = None,
    session_size: int = 0,
    label: str = "",
) -> BookNeed:
    """Добавляет в план запись одной книги: результат, рабочую копию, резервы и сессию."""
    need = plan.book(label)
    out_bytes = result_bytes(size if target_size is None else target_size, fmt, native_epub=native_epub)
    if target:
        need.add_file(target, out_bytes)
    if work and (force_work or native_epub or str(fmt or "fb2").lower() != "fb2"):
        need.add_file(work, int(size))
        if native_epub:
            need.add(Path(str(work)).with_suffix(".draft.fb2"), int(size), temp=True)
    if backup:
        need.add_new_file(backup, backup_size)
        if backup_size and not os.path.exists(backup):
            need.add(backup, backup_size, temp=True)
    if baseline:
        need.add_new_file(baseline, baseline_size)
        if baseline_size and not os.path.exists(baseline):
            need.add(baseline, baseline_size, temp=True)
    if session_path and session_size:
        grow = max(0, int(session_size) - _size_of(session_path))
        need.add(session_path, grow)
        need.add(session_path, session_size, temp=True)
    return need


# ---------------------------------------------------------------- оценка и проверка

def estimate(plan: SpacePlan, *, workers: int = 1, margin: bool = True) -> dict[str, tuple[VolumeRef, int]]:
    """Сколько нужно на каждом томе: ``{ключ_тома: (том, байт)}``.

    Постоянные файлы всех книг складываются (готовые книги пакета место не освобождают);
    временные — только у ``workers`` самых тяжёлых одновременных книг.
    """
    keep_seen: dict[str, int] = {}
    refs: dict[str, VolumeRef] = {}
    keep_total: dict[str, int] = {}
    per_book_temp: dict[str, list[int]] = {}

    def ref_for(path: Path) -> VolumeRef:
        ref = volume_of(path)
        refs.setdefault(ref.key, ref)
        return ref

    for book in plan.books:
        for key, (path, n) in book.keep.items():
            if key in keep_seen and keep_seen[key] >= n:
                continue
            ref = ref_for(path)
            keep_total[ref.key] = keep_total.get(ref.key, 0) + n - keep_seen.get(key, 0)
            keep_seen[key] = n
        temp_sum: dict[str, int] = {}
        for _key, (path, n) in book.temp.items():
            ref = ref_for(path)
            temp_sum[ref.key] = temp_sum.get(ref.key, 0) + n
        for vkey, total in temp_sum.items():
            per_book_temp.setdefault(vkey, []).append(total)

    out: dict[str, tuple[VolumeRef, int]] = {}
    for vkey in set(keep_total) | set(per_book_temp):
        peaks = sorted(per_book_temp.get(vkey, []), reverse=True)[: max(1, int(workers))]
        raw = keep_total.get(vkey, 0) + sum(peaks)
        if raw <= 0:
            continue
        need = raw + (max(int(raw * RESERVE_RATIO), MIN_RESERVE_BYTES) if margin else 0)
        out[vkey] = (refs[vkey], need)
    return out


@dataclass(frozen=True)
class VolumeCheck:
    key: str
    volume: str
    need: int
    free: int
    status: str  # ok | not_enough | unavailable


@dataclass(frozen=True)
class SpaceVerdict:
    status: str = "ok"  # ok | not_enough | unavailable | cancelled
    volume: str = ""
    need: int = 0
    free: int = 0
    volumes: tuple[VolumeCheck, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def unavailable_keys(self) -> set[str]:
        return {v.key for v in self.volumes if v.status == "unavailable"}


def check(
    plan: SpacePlan,
    *,
    workers: int = 1,
    cancel: Callable[[], bool] | None = None,
    reserved: dict[str, int] | None = None,
) -> SpaceVerdict:
    """Сверяет оценку с реальным свободным местом. Ничего не пишет."""
    needs = estimate(plan, workers=workers)
    results: list[VolumeCheck] = []
    for vkey, (ref, need) in needs.items():
        if cancel is not None and cancel():
            return SpaceVerdict(status="cancelled", volumes=tuple(results))
        if not ref.probe:
            results.append(VolumeCheck(vkey, ref.label, need, 0, "unavailable"))
            continue
        try:
            free = int(_disk_usage(ref.probe).free)
        except OSError:
            results.append(VolumeCheck(vkey, ref.label, need, 0, "unavailable"))
            continue
        free -= int((reserved or {}).get(vkey, 0))
        results.append(VolumeCheck(vkey, ref.label, need, max(0, free), "ok" if free >= need else "not_enough"))
    for status in ("not_enough", "unavailable"):
        for v in results:
            if v.status == status:
                return SpaceVerdict(status=status, volume=v.volume, need=v.need, free=v.free,
                                    volumes=tuple(results))
    return SpaceVerdict(status="ok", volumes=tuple(results))


# ---------------------------------------------------------------- резервирование

_reserve_lock = threading.Lock()
_reserved: dict[str, int] = {}


class Reservation:
    """Место, закреплённое за идущей записью; освобождается выходом из ``with``."""

    def __init__(self, verdict: SpaceVerdict, held: dict[str, int]):
        self.verdict = verdict
        self._held = held

    @property
    def ok(self) -> bool:
        return self.verdict.ok

    def release(self) -> None:
        with _reserve_lock:
            for key, n in self._held.items():
                left = _reserved.get(key, 0) - n
                if left > 0:
                    _reserved[key] = left
                else:
                    _reserved.pop(key, None)
        self._held = {}

    def __enter__(self) -> "Reservation":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def reserve(plan: SpacePlan, *, workers: int = 1, cancel: Callable[[], bool] | None = None) -> Reservation:
    """Проверяет место и закрепляет его за записью (потокобезопасно внутри процесса)."""
    with _reserve_lock:
        verdict = check(plan, workers=workers, cancel=cancel, reserved=dict(_reserved))
        held: dict[str, int] = {}
        if verdict.ok:
            for v in verdict.volumes:
                _reserved[v.key] = _reserved.get(v.key, 0) + v.need
                held[v.key] = v.need
    return Reservation(verdict, held)


# ---------------------------------------------------------------- сообщения

def verdict_message(verdict: SpaceVerdict, lang: str = "ru") -> str:
    lang = normalize_lang(lang)
    if verdict.status == "unavailable":
        return tr("space.unavailable", lang, volume=verdict.volume)
    return tr("space.not_enough", lang, volume=verdict.volume,
              need=format_bytes(verdict.need, lang), free=format_bytes(verdict.free, lang))


def verdict_payload(verdict: SpaceVerdict, lang: str = "ru") -> dict:
    """Единый ответ API: ``code=no_space`` (или ``volume_unavailable``) с числами и томом."""
    code = "volume_unavailable" if verdict.status == "unavailable" else "no_space"
    return {
        "ok": False, "code": code, "message": verdict_message(verdict, lang),
        "volume": verdict.volume, "need": int(verdict.need), "free": int(verdict.free),
    }


def error_kind(exc: BaseException | None) -> str:
    """``"no_space"`` | ``"unavailable"`` | ``""`` — как классифицирована ошибка записи."""
    if is_no_space(exc):
        return "no_space"
    if is_unavailable(exc):
        return "unavailable"
    return ""


def exception_payload(exc: BaseException, path: Path | str | None = None, lang: str = "ru") -> dict | None:
    """Ответ для реальной ошибки записи (гонка за место, пропавший том); ``None`` — это другая ошибка."""
    kind = error_kind(exc)
    if not kind:
        return None
    for err in _walk_oserrors(exc):
        path = path or getattr(err, "filename", None) or getattr(err, "filename2", None)
    return kind_payload(kind, path, lang)


def kind_payload(kind: str, path: Path | str | None = None, lang: str = "ru") -> dict:
    """Ответ API по виду ошибки (``no_space`` / ``unavailable``) для пути записи."""
    lang = normalize_lang(lang)
    ref = volume_of(path) if path else VolumeRef(key="?", label="")
    anon = "" if ref.label else "_anon"
    if kind == "unavailable":
        return {"ok": False, "code": "volume_unavailable", "volume": ref.label, "need": 0, "free": 0,
                "message": tr("space.unavailable" + anon, lang, volume=ref.label)}
    free = int((free_bytes(path) if path else None) or 0)
    return {"ok": False, "code": "no_space", "volume": ref.label, "need": 0, "free": free,
            "message": tr("space.ran_out" + anon, lang, volume=ref.label, free=format_bytes(free, lang))}


__all__ = [
    "BookNeed", "SpacePlan", "SpaceVerdict", "VolumeCheck", "VolumeRef", "Reservation",
    "check", "estimate", "reserve", "plan_book_write", "result_bytes",
    "format_bytes", "is_no_space", "is_unavailable", "volume_of", "free_bytes",
    "verdict_message", "verdict_payload", "exception_payload", "kind_payload", "error_kind",
]
