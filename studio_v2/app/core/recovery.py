# -*- coding: utf-8 -*-
"""Журнал намерений и классификация незавершённых операций (этап 18 плана 2.16, DESIGN-2.16 §3).

Чистый Python: ни сервера, ни окна. Исполняет вердикты ``StudioService`` (``server/recovery_runner.py``),
здесь только запись намерения, чтение журнала и чистая функция :func:`classify`.

Намерение пишется ДО необратимого шага (``planned``), закрывается после согласования индекса
(``done`` — файл намерения удаляется). Файл на диске главнее индекса; чужое изменение файла
(хеш не равен ни прежнему, ни ожидаемому) — конфликт, а не повод что-то восстанавливать.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from . import durable
from .diagnostics import LOGGER_NAME
from .formats._staging import win_long_path
from .integrity import ReadOnlyProbe

RECOVERY_DIRNAME = "recovery"
INTENT_VERSION = 1
MAX_ATTEMPTS = 3

OPS = frozenset({
    "finalize", "passport", "relocate", "author_merge", "batch_finalize", "add_format",
    "version_output", "convert",
})
STATE_PLANNED, STATE_APPLIED, STATE_DONE, STATE_CONFLICT = "planned", "applied", "done", "conflict"

V_DONE, V_ROLL_FORWARD, V_ROLL_BACK, V_DEFER, V_CONFLICT = (
    "done", "roll_forward", "roll_back", "defer", "conflict")

# Роли файлов, по которым выносится вердикт; остальные («aux») только сопровождают.
CRITICAL_ROLES = frozenset({"output", "work", "draft", "baseline"})


def _log() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def _norm(path: Path | str) -> str:
    raw = os.fspath(path)
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return os.path.normcase(os.path.abspath(raw))


norm_path = _norm


# -- вердикт ------------------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class Verdict:
    """Решение по намерению. ``str(v)`` — имя вердикта (так его читает проверка целостности)."""

    kind: str
    reason: str = ""
    detail: dict = field(default_factory=dict)

    def __str__(self) -> str:
        return self.kind

    def __eq__(self, other) -> bool:
        return self.kind == (other.kind if isinstance(other, Verdict) else other)

    def __hash__(self) -> int:
        return hash(self.kind)


# -- намерение ----------------------------------------------------------------------------


class Intent:
    """Одно намерение: JSON-документ в ``recovery/op-<utc>-<uuid8>.json``."""

    def __init__(self, path: Path, doc: dict):
        self.path = Path(path)
        self.doc = doc
        self._lock = threading.RLock()

    # свойства только для чтения: документ меняется через методы ниже
    @property
    def op_id(self) -> str:
        return str(self.doc.get("op_id") or "")

    @property
    def op(self) -> str:
        return str(self.doc.get("op") or "")

    @property
    def entry_id(self) -> str:
        return str(self.doc.get("entry_id") or "")

    @property
    def state(self) -> str:
        return str(self.doc.get("state") or STATE_PLANNED)

    @property
    def files(self) -> list[dict]:
        return self.doc.setdefault("files", [])

    @property
    def moves(self) -> list[dict]:
        return self.doc.setdefault("moves", [])

    @property
    def args(self) -> dict:
        return self.doc.setdefault("args", {})

    def _persist(self) -> None:
        durable.write_bytes(self.path, json.dumps(self.doc, ensure_ascii=False, indent=1, default=str).encode("utf-8"))

    def record_file(self, path: Path | str, before_sha: str, after_sha: str, size: int = 0, role: str = "") -> None:
        """Запоминает файл, который сейчас будет заменён (вызывается ДО замены). Повтор по тому же
        пути сохраняет первый ``before_sha`` и обновляет ``after_sha``."""
        key = _norm(path)
        with self._lock:
            for f in self.files:
                if _norm(f.get("path") or "") == key:
                    f["after_sha"] = after_sha
                    f["size"] = int(size)
                    if role:
                        f["role"] = role
                    break
            else:
                self.files.append({"role": role or "aux", "path": str(path), "before_sha": before_sha,
                                   "after_sha": after_sha, "size": int(size)})
            self._persist()

    def set_args(self, **kw) -> None:
        with self._lock:
            self.args.update(kw)
            self._persist()

    def append_arg(self, key: str, value) -> None:
        """Добавляет элемент в список ``args[key]`` (например, обработанную книгу слияния)."""
        with self._lock:
            self.args.setdefault(key, []).append(value)
            self._persist()

    def set_moves(self, moves: Iterable[Iterable[str]]) -> None:
        with self._lock:
            self.doc["moves"] = [{"src": str(s), "dst": str(d)} for s, d in moves]
            self._persist()

    def applied(self) -> None:
        with self._lock:
            if self.state == STATE_PLANNED:
                self.doc["state"] = STATE_APPLIED
                self._persist()

    def bump_attempt(self) -> int:
        with self._lock:
            n = int(self.doc.get("attempts") or 0) + 1
            self.doc["attempts"] = n
            self._persist()
            return n

    def mark_conflict(self, **info) -> None:
        with self._lock:
            self.doc["state"] = STATE_CONFLICT
            if info:
                self.doc.setdefault("conflict", {}).update(info)
            self._persist()

    def done(self) -> None:
        """Закрывает намерение: удаляет файл. Повторный вызов безопасен."""
        with self._lock:
            self.doc["state"] = STATE_DONE
            try:
                win_long_path(self.path).unlink(missing_ok=True)
            except OSError as exc:
                _log().warning("Файл намерения не удалён (%s): %s", self.path.name, type(exc).__name__)

    def file_paths(self) -> list[str]:
        return [str(f.get("path")) for f in self.files if f.get("path")]


# -- журнал -------------------------------------------------------------------------------


class RecoveryJournal:
    """Каталог ``<data_dir>/recovery/``: намерения, ``bad/``, ``variants/``, ``.lock``."""

    def __init__(self, data_dir: Path | str):
        self.dir = Path(data_dir) / RECOVERY_DIRNAME
        self._lock_fh = None
        self._lock_mutex = threading.Lock()

    @property
    def bad_dir(self) -> Path:
        return self.dir / "bad"

    def variants_dir(self, op_id: str) -> Path:
        return self.dir / "variants" / str(op_id)

    # единственный экземпляр: блокировка recovery/.lock
    def acquire(self) -> bool:
        """True — блокировка взята (этот экземпляр исполняет вердикты). False — работает другой."""
        with self._lock_mutex:
            if self._lock_fh is not None:
                return True
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                fh = open(self.dir / ".lock", "a+b")
            except OSError:
                return False
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:  # pragma: no cover - платформа разработки Windows
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fh.close()
                return False
            self._lock_fh = fh
            return True

    def release(self) -> None:
        with self._lock_mutex:
            fh, self._lock_fh = self._lock_fh, None
        if fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass

    def begin(self, op: str, entry_id: str, *, files: Iterable[dict] = (), moves: Iterable[Iterable[str]] = (),
              args: dict | None = None, parent: str | None = None) -> Intent:
        """Записывает намерение (``planned``, с fsync) и возвращает его. Исключение ``OSError`` —
        намерение не записано, необратимый шаг начинать нельзя."""
        if op not in OPS:
            raise ValueError(f"Неизвестная операция журнала: {op}")
        op_id = uuid.uuid4().hex[:8]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        doc = {
            "version": INTENT_VERSION, "op": op, "op_id": op_id, "parent": parent,
            "entry_id": str(entry_id or ""), "state": STATE_PLANNED, "created_at": int(time.time() * 1000),
            "pid": os.getpid(), "attempts": 0,
            "files": [dict(f) for f in files],
            "moves": [{"src": str(s), "dst": str(d)} for s, d in moves],
            "args": dict(args or {}),
        }
        intent = Intent(self.dir / f"op-{stamp}-{op_id}.json", doc)
        self.dir.mkdir(parents=True, exist_ok=True)
        intent._persist()
        return intent

    def pending(self) -> list[Intent]:
        """Незавершённые намерения, старые первыми. Нечитаемые уходят в ``bad/`` (не удаляются)."""
        out: list[Intent] = []
        try:
            names = sorted(n for n in os.listdir(win_long_path(self.dir))
                           if n.startswith("op-") and n.endswith(".json"))
        except OSError:
            return out
        for name in names:
            path = self.dir / name
            try:
                doc = json.loads(win_long_path(path).read_text(encoding="utf-8"))
                if not isinstance(doc, dict) or not doc.get("op") or not doc.get("op_id"):
                    raise ValueError("bad_shape")
                if int(doc.get("version") or 1) > INTENT_VERSION:
                    raise ValueError("newer_version")
            except Exception as exc:
                self._quarantine(path, exc)
                continue
            out.append(Intent(path, doc))
        return out

    def _quarantine(self, path: Path, exc: Exception) -> None:
        try:
            self.bad_dir.mkdir(parents=True, exist_ok=True)
            os.replace(win_long_path(path), win_long_path(self.bad_dir / path.name))
            _log().warning("Намерение %s перенесено в recovery/bad: %s", path.name, type(exc).__name__)
        except OSError:
            pass

    def children_of(self, op_id: str) -> list[Intent]:
        return [i for i in self.pending() if i.doc.get("parent") == op_id]


# -- чтение состояния (probe) -------------------------------------------------------------


class DiskProbe(ReadOnlyProbe):
    """Реальное чтение диска и индекса для :func:`classify`; ничего не меняет."""

    def __init__(self, library=None):
        self._library = library

    def sha256(self, path: Path | str) -> str:
        try:
            return durable.sha256_file(path)
        except OSError:
            return ""

    def names(self, path: Path | str) -> list[str] | None:
        try:
            return os.listdir(win_long_path(path))
        except OSError:
            return None

    def entry_exists(self, entry_id: str) -> bool | None:
        if self._library is None:
            return None
        try:
            return self._library.get_entry(entry_id) is not None
        except Exception:
            return None


# -- классификация ------------------------------------------------------------------------


def _doc(intent) -> dict:
    return intent.doc if isinstance(intent, Intent) else dict(intent)


def _moved_path(path: str, relocated: list, probe, want_shas: tuple = ()) -> str:
    """Файл, лежавший в папке, которую перенесли (``args.relocated``: ``{old, new}``), ищем и по новому пути.

    Готовый файл при переносе мог получить имя по новой папке: тогда ищем в ней файл того же
    расширения с известным хешем."""
    if probe.is_file(path):
        return path
    key = _norm(path)
    for m in relocated or []:
        if not isinstance(m, dict) or not m.get("old") or not m.get("new"):
            continue
        old = _norm(m["old"])
        if key == old or key.startswith(old + os.sep):
            cand = str(Path(str(m["new"])) / os.path.relpath(key, old))
            if probe.is_file(cand):
                return cand
            names = probe.names(Path(cand).parent) if hasattr(probe, "names") else None
            for name in names or []:
                other = Path(cand).parent / name
                if other.suffix.lower() == Path(cand).suffix.lower() and probe.is_file(other):
                    sha = probe.sha256(other)
                    if sha and sha in want_shas:
                        return str(other)
    return path


def _file_state(f: dict, probe, relocated: list | None = None) -> str:
    path = str(f.get("path") or "")
    before = str(f.get("before_sha") or "")
    after = str(f.get("after_sha") or "")
    if not path:
        return "old"
    if not probe.available(path):
        return "unavailable"
    if relocated:
        path = _moved_path(path, relocated, probe, tuple(s for s in (before, after) if s))
    if not probe.is_file(path):
        return "old" if not before else "missing"
    sha = probe.sha256(path)
    if not sha:
        return "unreadable"
    if after and sha == after:
        return "new"
    if sha == before:
        return "old"
    return "other"


def _classify_files(raw: dict, probe) -> Verdict:
    args = raw.get("args") if isinstance(raw.get("args"), dict) else {}
    files = [f for f in (raw.get("files") or []) if isinstance(f, dict) and f.get("path")]
    crit = [f for f in files if str(f.get("role") or "aux") in CRITICAL_ROLES]
    if not crit:
        return Verdict(V_ROLL_BACK, "nothing_replaced")
    relocated = args.get("relocated") if isinstance(args.get("relocated"), list) else None
    states = [(f, _file_state(f, probe, relocated)) for f in crit]
    # N3: черновик нативного EPUB (.draft.fb2) уже перенесён в work/<id>.fb2 — на месте draft
    # файла нет, но work уже содержит его after_sha (или output заменён). Не считаем это потерей.
    work_new_shas = {str(f.get("after_sha") or "") for f, s in states if str(f.get("role")) == "work" and s == "new"}
    out_all_new = any(str(f.get("role")) == "output" and s == "new" for f, s in states)
    states = [
        (f, "new" if (str(f.get("role")) == "draft" and s == "missing"
                      and ((str(f.get("after_sha") or "") in work_new_shas) or out_all_new)) else s)
        for f, s in states
    ]
    kinds = {s for _f, s in states}
    if "unavailable" in kinds:
        return Verdict(V_DEFER, "path_unavailable")
    if "other" in kinds:
        return Verdict(V_CONFLICT, "changed_externally",
                       {"paths": [f["path"] for f, s in states if s == "other"]})
    if kinds & {"missing", "unreadable"}:
        return Verdict(V_DEFER, "file_missing_or_unreadable")
    if kinds == {"old"}:
        return Verdict(V_ROLL_BACK, "none_replaced")
    outs = [s for f, s in states if str(f.get("role")) == "output"]
    derive = bool(args.get("derive_output"))
    if not outs:
        # Готовый файл ещё не заменяли. Рабочая копия уже новая и готовый файл собирается из неё
        # (EPUB/AZW3) — довершаем; черновик нативного EPUB без замены самого EPUB остаётся черновиком.
        if derive and "new" in kinds:
            return Verdict(V_ROLL_FORWARD, "rebuild_output")
        return Verdict(V_ROLL_BACK, "output_not_replaced")
    if all(s == "new" for s in outs):
        return Verdict(V_ROLL_FORWARD, "output_replaced")
    others_new = any(s == "new" for f, s in states if str(f.get("role")) != "output")
    if others_new and derive:
        return Verdict(V_ROLL_FORWARD, "rebuild_output")
    return Verdict(V_ROLL_BACK, "output_not_replaced")


def _classify_relocate(raw: dict, probe) -> Verdict:
    args = raw.get("args") if isinstance(raw.get("args"), dict) else {}
    moves = [m for m in (raw.get("moves") or []) if isinstance(m, dict) and m.get("src") and m.get("dst")]
    if not moves:
        return Verdict(V_ROLL_BACK, "no_moves")
    if args.get("case_only"):
        tmp = str(args.get("tmp") or "")
        if tmp and probe.exists(tmp):
            return Verdict(V_ROLL_FORWARD, "case_tmp_left")
        new = str(moves[0]["dst"])
        names = probe.names(Path(new).parent) if hasattr(probe, "names") else None
        if names is None:
            return Verdict(V_DEFER, "listing_unavailable")
        return (Verdict(V_ROLL_FORWARD, "case_renamed") if Path(new).name in names
                else Verdict(V_ROLL_BACK, "case_not_renamed"))
    sts = []
    for m in moves:
        if not (probe.available(m["src"]) and probe.available(m["dst"])):
            return Verdict(V_DEFER, "path_unavailable")
        sts.append((bool(probe.exists(m["src"])), bool(probe.exists(m["dst"]))))
    if any(s and d for s, d in sts):
        return Verdict(V_CONFLICT, "both_exist")
    if all(d and not s for s, d in sts):
        return Verdict(V_ROLL_FORWARD, "moved")
    if all(s and not d for s, d in sts):
        return Verdict(V_ROLL_BACK, "not_moved")
    if any(not s and not d for s, d in sts):
        return Verdict(V_DEFER, "file_missing")
    return Verdict(V_ROLL_FORWARD, "partial_moves")


def classify(intent, probe=None) -> Verdict:
    """Решение по намерению без записи на диск. ``intent`` — :class:`Intent` или его JSON-словарь,
    ``probe`` — ``exists/is_file/is_dir/available/sha256`` (+ необязательные ``names``, ``entry_exists``)."""
    raw = _doc(intent)
    probe = probe if probe is not None else DiskProbe()
    state = str(raw.get("state") or STATE_PLANNED)
    if state == STATE_DONE:
        return Verdict(V_DONE, "closed")
    if state == STATE_CONFLICT:
        return Verdict(V_CONFLICT, "recorded")
    try:
        if int(raw.get("version") or 1) > INTENT_VERSION:
            return Verdict(V_DEFER, "newer_version")
        if int(raw.get("attempts") or 0) >= MAX_ATTEMPTS:
            return Verdict(V_CONFLICT, "too_many_attempts")
        op = str(raw.get("op") or "")
        if op == "relocate":
            return _classify_relocate(raw, probe)
        if op == "author_merge":
            return Verdict(V_ROLL_FORWARD, "resume_merge")
        if op == "add_format":
            args = raw.get("args") if isinstance(raw.get("args"), dict) else {}
            exists = getattr(probe, "entry_exists", lambda _eid: None)(str(args.get("new_id") or ""))
            if exists:
                return Verdict(V_DONE, "entry_exists")
        return _classify_files(raw, probe)
    except Exception as exc:  # неизвестное состояние — ничего не меняем
        return Verdict(V_DEFER, f"probe_error:{type(exc).__name__}")
