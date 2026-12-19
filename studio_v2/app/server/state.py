# -*- coding: utf-8 -*-
"""Состояние приложения StudioService (прежний WebBridge) и очередь событий.

Бизнес-логика поверх app.core: очередь книг, ревью правок, настройки,
библиотека, OTA-координация и запуск обработки. Нативные ОС-операции
делегируются desktop bridge; события отдаются через poll_events()
(совместимость) и wait_for_events() для SSE в app.server.
"""

from __future__ import annotations

import atexit
import base64
import concurrent.futures
import contextlib
import copy
import html as _html
import hashlib
import inspect
import io
import itertools
import json
import logging
import os
import queue
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser
import zipfile
from pathlib import Path

from lxml import etree
from PIL import Image

from app.core import author_merge
from app.core.ai_outcome import (
    RETRYABLE_STATES as RETRYABLE_AI_STATES,
    compute_ai_outcome,
    final_stage_states,
    worst_outcome,
)
from app.core import changelog
from app.core import config as app_meta
from app.core import diagnostics as diag
from app.core import diskspace
from app.core import durable
from app.core import i18n
from app.core import integrity as lib_integrity
from app.core import integrity_cleanup as lib_integrity_cleanup
from app.core import messages as msg_catalog
from app.core import library as lib_store
from app.core import metadata_audit as maudit
from app.core import metadata_fix as mfix
from app.core import library_works
from app.core import recovery as rec
from app.core import usage_ledger
from app.core.formats import fb2 as core
from app.core.formats import fb2_meta
from app.core.formats import output as fmt_output
from app.core.formats import preview as pv
from app.core.formats import registry as fmt_registry
from app.core.formats import xsd as fbs
from app.core.formats.fb2 import FB2Document
from app.core.languages.base import detect_language, get_language_profile
from app.core.pipeline import engine as bc
from app.core.providers import catalog as aip
from app.core.providers import model_switch
from app.core.providers import rate_control as rc
from app.core.formats._staging import watch_replacements
from app.desktop import updater
from app.server.recovery_runner import RecoveryRunner
from app.server.source_choices import choose_sources

APP_VERSION = app_meta.APP_VERSION
GITHUB_REPO = app_meta.GITHUB_REPO
MAX_LOG_ENTRIES = 200
STREAM_COALESCE_INTERVAL_SEC = 0.15
COALESCED_EVENT_TYPES = frozenset({"stream", "progress", "usage", "stats", "ai_phase", "update_progress"})
# Статусы книги, которые считаются уже завершённой обработкой и не идут в смету очереди.
COMPLETED_ITEM_STATUSES = frozenset({"done", "completed", "ready"})
# Канонический порядок этапов обработки (для enabled_stages, completed_stages, stage_states).
CANONICAL_STAGE_ORDER = (
    "encoding",
    "structure",
    "ocr",
    "headings",
    "metadata",
    "proofread",
    "save",
)


def canonical_stage_order(stages) -> list[str]:
    """Возвращает уникальные этапы в каноническом порядке, неизвестные — в конце."""
    seen: list[str] = []
    for raw in stages or []:
        sid = str(raw or "").strip()
        if sid and sid not in seen:
            seen.append(sid)
    known = [sid for sid in CANONICAL_STAGE_ORDER if sid in seen]
    unknown = [sid for sid in seen if sid not in CANONICAL_STAGE_ORDER]
    return known + unknown


_log = logging.getLogger(__name__)

# Ограничения импорта и сканирования папок (защита от гигантских каталогов/файлов).
MAX_IMPORT_FILE_BYTES = 512 * 1024 * 1024
MAX_FOLDER_SCAN_FILES = 5000
MAX_FOLDER_SCAN_DEPTH = 12
_PRELOAD_ALL_LIMIT = 200
_PRELOAD_HEAD_LIMIT = 20
_CKPT_CACHE_TTL_SEC = 0.5


def make_import_issue(
    kind: str,
    path: str = "",
    name: str = "",
    reason: str = "",
    message: str = "",
    *,
    stage: str = "",
    details: dict | None = None,
    lang: str = "ru",
) -> dict:
    """Структурированная запись о результате импорта файла (skipped/rejected/error/warning).

    ``message`` и ``hint`` — человеческий текст из каталога app.core.messages;
    исходная техническая строка (исключение, путь) сохраняется в ``detail``.
    """
    clean_lang = i18n.normalize_lang(lang)
    reason_s = str(reason or "")
    raw = str(message or "")
    det = dict(details or {})
    if msg_catalog.known(reason_s):
        info = msg_catalog.describe(reason_s, lang=clean_lang)
        human = info["message"]
        hint = info["hint"]
        if reason_s == "unsupported_extension":
            ext = str(det.get("ext") or "").strip()
            if clean_lang == "en":
                human = f"Format {ext} is not supported." if ext else "Files without an extension are not supported."
            else:
                human = f"Формат {ext} не поддерживается." if ext else "Файл без расширения не поддерживается."
        if raw and raw != human:
            det.setdefault("detail", raw)
    else:
        human, hint = (raw, "")
    return {
        "kind": str(kind or "error"),
        "path": str(path or ""),
        "name": str(name or ""),
        "reason": reason_s,
        "message": human,
        "hint": hint,
        "stage": str(stage or ""),
        "details": det,
    }


def _classify_import_path(p: Path) -> tuple[str, str]:
    """Возвращает (ext_label, kind): fb2_zip | fb2 | zip | epub | docx | import | unsupported."""
    name_l = p.name.lower()
    if name_l.endswith(".fb2.zip"):
        return "FB2.ZIP", "fb2_zip"
    suffix = p.suffix.lower()
    if suffix in bc.ALL_EXTS:
        if suffix in bc.FB2_EXTS:
            return "FB2", "fb2"
        if suffix == ".zip":
            return "ZIP", "zip"
        if suffix == ".epub":
            return "EPUB", "epub"
        if suffix == ".docx":
            return "DOCX", "docx"
        return (suffix.lstrip(".") or "FILE").upper()[:5], "import"
    return (suffix.lstrip(".") or "FILE").upper()[:5], "unsupported"


def _is_browser_upload_path(p: Path) -> bool:
    try:
        return any(part.lower().startswith("fb2-repair-upload-") for part in p.parts)
    except Exception:
        return False


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _classify_load_error(exc: Exception) -> str:
    if isinstance(exc, PermissionError):
        return "locked"
    if isinstance(exc, zipfile.BadZipFile):
        return "bad_zip"
    if isinstance(exc, etree.XMLSyntaxError):
        return "bad_xml"
    if isinstance(exc, OSError):
        return "unreadable"
    msg = str(exc).lower()
    if "zip" in msg and ("поврежд" in msg or "bad" in msg or "архив" in msg):
        return "bad_zip"
    if "drm" in msg or "защищ" in msg:
        return "drm_protected"
    if "opf" in msg:
        return "opf_parse_failed"
    if "xml" in msg or "разбор" in msg:
        return "bad_xml"
    if "неподдерживаем" in msg:
        return "unsupported_extension"
    if "пуст" in msg:
        return "empty_content"
    return "load_failed"

STUDIO_DIR = Path(__file__).resolve().parents[2]
ROOT_DIR = Path(__file__).resolve().parents[3]

# Отложенные gzip-сессии библиотеки: entry_id -> item. Позволяет другому
# экземпляру WebBridge (перезапуск/переоткрытие) сбросить актуальную сессию
# на диск до чтения, не теряя отложенную запись.
_PENDING_SESSION_FLUSH: dict[str, dict] = {}
_PENDING_SESSION_LOCK = threading.Lock()


class _UpdateStepError(RuntimeError):
    """Ошибка шага OTA с ключом каталога; ``detail`` — техническая причина (журнал, «Подробности»)."""

    def __init__(self, code: str, detail: str = "", *, failed_step: str = "install") -> None:
        super().__init__(detail or code)
        self.code = str(code or "update_installer_failed")
        self.detail = str(detail or "")
        self.failed_step = str(failed_step or "install")


def _update_error_fields(exc: BaseException, *, default_code: str, default_step: str) -> dict:
    """Поля ошибки OTA для состояния: текст для пользователя из каталога, деталь отдельно."""
    code, step, detail = default_code, default_step, str(exc)
    if isinstance(exc, (updater.UpdateVerificationError, _UpdateStepError)):
        code = exc.code or default_code
        step = exc.failed_step or default_step
        detail = exc.detail or str(exc)
    described = msg_catalog.describe(code)
    return {
        "error": described["message"],
        "code": described["code"],
        "detail": diag.mask_secrets(detail),
        "failed_step": step,
        "message": f"{described['message']} {described['hint']}".strip(),
    }


def _language_fields(source: dict) -> dict:
    """Keep the source language distinct from the user-selected processing profile."""
    language = str(source.get("language") or "").strip().lower()
    override = str(source.get("language_override") or "")
    code = override or source.get("language_profile")
    if not code and language:
        code = get_language_profile(language).code
    return {"language": language, "language_override": override, "language_profile": code or ""}


def _item_profile(item: dict):
    return get_language_profile(_language_fields(item)["language_profile"] or "generic")


class WebBridge:
    """JSON-API для WebView2-интерфейса. Не зависит от окна — тестируется напрямую."""

    def __init__(self, config_path: Path | None = None, library_data_dir: Path | None = None, native_bridge=None):
        if config_path is None:
            self._store = bc.SettingsStoreV2(None)
        else:
            self._store = bc.SettingsStoreV2(config_path)
        self._settings: dict = self._store.load()
        self._register_known_secrets()
        try:
            bc.cleanup_stale_checkpoints(max_age_days=7)
        except Exception:
            pass
        if config_path is not None:
            cfg_p = Path(config_path)
            raw_has_lib = False
            if cfg_p.is_file():
                try:
                    raw_has_lib = bool(json.loads(cfg_p.read_text(encoding="utf-8")).get("library_dir"))
                except Exception:
                    raw_has_lib = False
            if not raw_has_lib:
                self._settings["library_dir"] = str(cfg_p.parent / "library_books")

        lib_dir = (
            Path(library_data_dir)
            if library_data_dir is not None
            else (Path(config_path).parent / "library" if config_path is not None else lib_store.get_library_data_dir())
        )
        self._library = lib_store.LibraryStore(lib_dir)
        # Восстановление после сбоя (этап 18): журнал намерений рядом с индексом; операции записи
        # ждут ``_recovery_ready`` (исполнитель стартует в конце __init__ только если есть что разбирать).
        self._recovery = rec.RecoveryJournal(lib_dir)
        self._recovery_runner = RecoveryRunner(self)
        self._recovery_ready = threading.Event()
        self._recovery_thread_ident: int | None = None
        self._live_intents: dict[str, rec.Intent] = {}
        self._reloc_intent: rec.Intent | None = None
        # Журнал расходов лежит рядом с каталогом библиотеки (%APPDATA%\FB2RepairStudio\usage_ledger.jsonl).
        self._ledger = usage_ledger.UsageLedger(Path(lib_dir).parent / usage_ledger.LEDGER_FILENAME)
        try:
            # Единоразовый бэкфилл из сохранённых стоимостей библиотеки (индекс только читается)
            self._ledger.ensure_backfill(self._library.list_entries(), app=app_meta.APP_VERSION)
        except Exception:
            _log.warning("Не удалось подготовить журнал расходов")

        self._meta_lock = threading.Lock()
        # Одна запись книги/метаданных за раз: сохранение, диалог метаданных, исправление и откат.
        self._book_save_lock = threading.RLock()
        self._meta_seq = 0
        self._meta_scan: dict = {"running": False, "done": 0, "total": 0, "results": [], "conflicts": [],
                                 "ai_used": False, "model": "", "error": "", "seq": 0}
        # Проверка целостности библиотеки (этап 17): только чтение, состояние под _integrity_lock.
        self._integrity_lock = threading.Lock()
        self._integrity_seq = 0
        self._integrity_cancel: threading.Event | None = None
        self._integrity_thread: threading.Thread | None = None
        self._integrity_state: dict = lib_integrity.empty_state(self._lang())
        self._lib_head_lock = threading.Lock()
        self._lib_head_cache: dict[str, tuple[int, dict]] = {}
        # Проверка авторов через ИИ: найденные группы кэшируются в %APPDATA% по хэшу набора имён
        self._author_ai_lock = threading.RLock()
        self._author_ai: dict = {"running": False, "done": 0, "total": 0, "groups": [], "error": "",
                                 "model": "", "checked": False, "checked_names": set(), "seq": 0}

        # Фоновый пакетный аудит паспортов очереди («Приёмка»): состояние под _qaudit_lock
        self._qaudit_lock = threading.Lock()
        self._qaudit_timer: threading.Timer | None = None
        self._qaudit_timer_token: object | None = None
        self._qaudit_snapshot_id = 0
        self._qaudit: dict = {"seq": 0, "running": False, "phase": "idle", "done": 0, "total": 0,
                              "suggestions": {}, "conflicts": [], "ai_used": False, "model": "",
                              "error": "", "partial": False, "failed_batches": 0, "settled": set()}

        self._queue: list[dict] = []
        self._items_by_id: dict[str, dict] = {}
        self._next_id = 1
        self._active_id: str | None = None

        self._running = False
        self._run_item_ids: set[str] = set()
        self._run_queue_ids: list[str] = []
        self._active_run_ids: set[str] = set()
        self._run_item_id: str | None = None
        self._run_total: int = 0
        self._run_item_fracs: dict[str, float] = {}
        self._run_checkpoint_action: str = "resume"
        # Очередь повторов «Повторить с ИИ», нажатых во время работы: id книг, без дублей.
        self._retry_queue: list[str] = []
        self._retry_lock = threading.RLock()
        # «Умная очередь»: общий регулятор текущего запуска и отложенный автоповтор после суточного лимита.
        self._run_regulator: "rc.RunRegulator | None" = None
        self._retry_later: dict | None = None
        self._last_model_suggestion: dict | None = None
        self._stop_event = threading.Event()
        self._eta = bc.ETATracker()
        self._run_started_at: float = 0.0

        self._connected_models: list[str] = []
        cached_init = self._current_provider_models_meta()
        self._connected_models = [m["id"] for m in cached_init if m.get("id")]
        self._connection_state: dict = {
            "connected": False,
            "kind": "idle",
            "message": i18n.tr("state.conn_not_checked", self._lang()),
            "latency_ms": None,
            "provider_id": self._current_provider_id(),
            "model": self._settings.get("model", ""),
        }
        self._event_q: "queue.Queue[dict]" = queue.Queue()
        self._event_lock = threading.Lock()
        self._coalesced_events: dict[tuple[str, str], dict] = {}
        self._last_stream_emit_ts: float = 0.0
        self._edits_lock = threading.Lock()
        self._queue_lock = threading.RLock()
        self._run_state_lock = threading.Lock()
        self._run_cond = threading.Condition(self._queue_lock)
        self._lib_sync_timers: dict[str, threading.Timer] = {}
        # Все запущенные таймеры отложенной записи (и уже выполняющиеся): их дожидается
        # flush_background_writes, иначе запись library.json могла бы прийти после закрытия.
        self._lib_sync_active: set[threading.Timer] = set()
        self._lib_sync_active_lock = threading.Lock()
        self._bg_meta_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="book-meta")
        atexit.register(self._shutdown_bg_pool)
        self._update_lock = threading.Lock()
        self._update_stop_event = threading.Event()
        self._verified_update_sha = ""
        self._update_state: dict = {
            "checking": False,
            "downloading": False,
            "installing": False,
            "phase": "idle",
            "update_available": False,
            "ready_to_install": False,
            "processing_active": False,
            "downloaded_path": "",
            "progress_pct": 0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "speed_bps": 0,
            "eta_sec": 0,
            "retry_attempt": 0,
            "retry_max": 0,
            "install_on_exit": False,
            "current_version": app_meta.APP_VERSION,
            "latest_version": "",
            "tag_name": "",
            "release_name": "",
            "release_notes": "",
            "release_url": f"https://github.com/{app_meta.GITHUB_REPO}/releases",
            "asset": None,
            "install_mode": updater.detect_install_mode(),
            "error": "",
            "code": "",
            "detail": "",
            "failed_step": "",
            "message": "",
            "is_frozen": bool(getattr(sys, "frozen", False)),
            "repo": app_meta.GITHUB_REPO,
        }
        self._update_thread: threading.Thread | None = None
        self._window = None
        self._native_bridge = native_bridge
        self._update_shutdown_callback = None
        self._start_recovery()

    # -- Восстановление после сбоя (этап 18 плана 2.16) --------------------------------------

    RECOVERY_GATE_TIMEOUT_SEC = 30.0

    def _start_recovery(self) -> None:
        """Разбор журнала намерений в фоне; интерфейс открывается сразу, чтение полки не блокируется."""
        if not self._recovery_runner.has_pending():
            self._recovery_ready.set()
            return

        def _run() -> None:
            self._recovery_thread_ident = threading.get_ident()
            try:
                self._recovery_runner.run()
            finally:
                self._recovery_ready.set()

        threading.Thread(target=_run, name="recovery", daemon=True).start()

    def wait_recovery(self, timeout: float | None = None) -> bool:
        return self._recovery_ready.wait(timeout)

    def _recovery_gate(self) -> dict | None:
        """None — записывать можно. Иначе понятная ошибка «идёт проверка после сбоя» (таймаут 30 с)."""
        if self._recovery_ready.is_set() or threading.get_ident() == self._recovery_thread_ident:
            return None
        if self._recovery_ready.wait(self.RECOVERY_GATE_TIMEOUT_SEC):
            return None
        return {"ok": False, "code": "recovery_busy", "message": i18n.tr("recovery.busy", self._lang())}

    def _begin_relocate_intent(self, entry_id: str, plan: dict) -> None:
        """План переноса папки записывается до первого переименования (``relocate_book_dir(on_plan=…)``)."""
        self._close_reloc_intent()
        # Файлы, которые другое намерение этой книги уже записало в переносимой папке, после переноса
        # лежат по новому пути: запоминаем соответствие, чтобы восстановление нашло их и там, и там.
        for other in list(self._live_intents.values()):
            if other.entry_id == str(entry_id or "") and other.op != "relocate":
                other.append_arg("relocated", {"old": plan.get("old"), "new": plan.get("new")})
        self._reloc_intent = self._begin_intent(
            "relocate", entry_id, moves=plan.get("moves") or (),
            args={k: plan.get(k) for k in ("old", "new", "case_only", "shared", "tmp")},
        )

    def _begin_intent(self, op: str, entry_id: str, *, targets=(), args: dict | None = None,
                      moves=()) -> rec.Intent:
        """Записывает намерение ДО первого необратимого шага. ``OSError`` — шаг начинать нельзя.

        Прежние живые намерения той же операции над той же книгой завершены в этом процессе
        (повтор после сбоя) и заменяются новым, иначе позднее восстановление принимало бы
        новый файл за чужое изменение."""
        eid = str(entry_id or "")
        for oid, old in list(self._live_intents.items()):
            if old.op == op and old.entry_id == eid:
                self._finish_intent(old)
        intent = self._recovery.begin(
            op, eid, args={**(args or {}), "targets": [[str(p), r] for p, r in targets]}, moves=moves,
        )
        self._live_intents[intent.op_id] = intent
        return intent

    @contextlib.contextmanager
    def _watch_intent(self, intent: rec.Intent, targets=()):
        """Пока открыт блок, каждая замена файла в этом потоке записывается в намерение до замены."""
        roles = {rec.norm_path(p): r for p, r in targets}

        def observer(dst, before, after, size):
            intent.record_file(dst, before, after, size, roles.get(rec.norm_path(dst), "aux"))

        with watch_replacements(observer):
            yield intent

    def _finish_intent(self, intent: rec.Intent | None) -> None:
        if intent is None:
            return
        intent.done()
        self._live_intents.pop(intent.op_id, None)

    def _abandon_intent_if_untouched(self, intent: rec.Intent) -> None:
        """После исключения: если ни один файл ещё не заменён, намерению нечего восстанавливать."""
        if not any(str(f.get("role")) in rec.CRITICAL_ROLES for f in intent.files):
            self._finish_intent(intent)

    @contextlib.contextmanager
    def _intent(self, op: str, entry_id: str, *, targets=(), args: dict | None = None):
        """Намерение на весь блок: закрывается при нормальном выходе, остаётся при исключении (если
        что-то уже заменено)."""
        intent = self._begin_intent(op, entry_id, targets=targets, args=args)
        try:
            with self._watch_intent(intent, targets):
                yield intent
        except BaseException:
            self._abandon_intent_if_untouched(intent)
            raise
        self._finish_intent(intent)

    def _close_reloc_intent(self) -> None:
        intent, self._reloc_intent = self._reloc_intent, None
        self._finish_intent(intent)

    def _quiesce_writes(self, timeout: float | None = 30.0) -> bool:
        """Перед закрытием и установкой обновления: отложенные записи сброшены, активная запись завершена."""
        if not self.flush_background_writes(timeout=None):
            return False
        if not self._book_save_lock.acquire(timeout=-1 if timeout is None else max(0.0, float(timeout))):
            return False
        self._book_save_lock.release()
        return True

    def close_recovery(self) -> None:
        self._recovery.release()

    def recovery_status(self) -> dict:
        conflicts = self._recovery_runner.conflicts() if self._recovery_ready.is_set() else []
        return {"ok": True, "ready": self._recovery_ready.is_set(), "running": self._recovery_runner.running,
                "report": dict(self._recovery_runner.report), "conflicts": len(conflicts)}

    def recovery_conflicts(self) -> dict:
        return {"ok": True, "conflicts": self._recovery_runner.conflicts()}

    def recovery_resolve(self, op_id: str, choice: str) -> dict:
        with self._book_save_lock:
            res = self._recovery_runner.resolve(str(op_id or ""), str(choice or ""), self._lang())
        if res.get("ok"):
            res["library"] = self._list_library()
            res["conflicts"] = self._recovery_runner.conflicts()
        return res

    def _register_known_secrets(self) -> None:
        for slot in (self._settings.get("providers") or {}).values():
            if isinstance(slot, dict):
                diag.register_secret(slot.get("api_key") or "")
        diag.register_secret(self._settings.get("api_key") or "")

    def _current_provider_id(self) -> str:
        pid = str(self._settings.get("active_provider") or "").strip().lower()
        return pid if pid in aip.PROVIDER_ORDER else aip.infer_provider_from_url(self._settings.get("base_url", ""))

    def _current_provider_models_meta(self, provider_id: str = "") -> list[dict]:
        pid = str(provider_id or self._current_provider_id()).strip().lower()
        p_cfg = (self._settings.get("providers") or {}).get(pid) or {}
        cache = p_cfg.get("models_cache") or []
        if cache:
            return list(cache)
        if pid == self._current_provider_id() and self._connected_models:
            is_loc = aip.get_provider_def(pid).get("is_local", False)
            return aip.sanitize_models_cache(self._connected_models, is_local=is_loc)
        return []

    def _find_catalog_item(self, provider_id: str, model_id: str) -> dict | None:
        mid = str(model_id or "").strip()
        if not mid:
            return None
        for m in self._current_provider_models_meta(provider_id):
            if m.get("id") == mid:
                return m
        return None

    def _current_pricing(self, provider_id: str = "", model_id: str = "") -> dict:
        pid = str(provider_id or self._current_provider_id()).strip().lower()
        mid = str(model_id or self._settings.get("model") or "").strip()
        p_cfg = (self._settings.get("providers") or {}).get(pid) or {}
        url = str(p_cfg.get("base_url") or self._settings.get("base_url") or "")
        cat = self._find_catalog_item(pid, mid)
        return aip.resolve_model_pricing(pid, mid, base_url=url, catalog_item=cat)

    @staticmethod
    def _is_item_completed(item: dict) -> bool:
        return str(item.get("status") or "").strip().lower() in COMPLETED_ITEM_STATUSES

    def _openrouter_api_key(self) -> str:
        providers = self._settings.get("providers")
        if isinstance(providers, dict):
            slot = providers.get("openrouter")
            if isinstance(slot, dict):
                key = str(slot.get("api_key") or "").strip()
                if key:
                    return key
        return str(self._settings.get("api_key") or "").strip()

    def _pricing_for_provider(
        self,
        provider_id: str,
        model_id: str,
        fallback: dict | None = None,
    ) -> dict:
        """Тариф модели с учётом выбранного хоста OpenRouter (с fallback на дефолт)."""
        pid = str(provider_id or self._current_provider_id()).strip().lower()
        mid = str(model_id or self._settings.get("model") or "").strip()
        base = fallback if isinstance(fallback, dict) else self._current_pricing(pid, mid)
        tag = str(self._settings.get("openrouter_provider") or "").strip()
        if pid != "openrouter" or not mid or not tag:
            return base
        try:
            return aip.resolve_openrouter_model_pricing(
                mid,
                tag,
                api_key=self._openrouter_api_key(),
                fallback_pricing=base,
            )
        except Exception:
            return base

    def _select_pending_items(self, opts: dict | None = None) -> list[dict]:
        """Книги, которые пойдут в обработку при запуске (общая логика для start и сметы)."""
        options = opts or {}
        raw_ids = options.get("item_ids")
        if isinstance(raw_ids, list):
            wanted: list[str] = []
            seen: set[str] = set()
            for raw_id in raw_ids:
                sid = str(raw_id or "").strip()
                if sid and sid not in seen and sid in self._items_by_id:
                    seen.add(sid)
                    wanted.append(sid)
            if not wanted:
                return []
            wanted_set = set(wanted)
            selected = [it for it in self._queue if str(it.get("id") or "") in wanted_set]
            if len(selected) < len(wanted):
                in_q = {str(it.get("id") or "") for it in selected}
                for sid in wanted:
                    if sid not in in_q and sid in self._items_by_id:
                        selected.append(self._items_by_id[sid])
            return selected
        target_id = str(options.get("item_id") or "").strip()
        run_all = bool(options.get("run_all", False))
        if target_id and target_id in self._items_by_id:
            return [self._items_by_id[target_id]]
        if not target_id and not run_all:
            active_item = self._items_by_id.get(self._active_id) if self._active_id else None
            if active_item is not None and (
                active_item.get("status") in ("stopped", "done", "error")
                or bc.has_proofread_checkpoint(
                    Path(active_item["path"]),
                    pipeline_mode=self._item_pipeline_mode(active_item),
                    source_sha256=str(active_item.get("native_sha256") or active_item.get("source_sha256") or "") or None,
                )
            ):
                return [active_item]
            pending_items = [it for it in self._queue if it.get("status") == "pending"]
            if pending_items:
                if active_item is not None and active_item in pending_items:
                    pending_items = [active_item] + [it for it in pending_items if it["id"] != active_item["id"]]
                return pending_items
        return list(self._queue)

    def attach_window(self, window) -> None:
        self._window = window
        if window is not None and self._native_bridge is None:
            try:
                from app.desktop.bridge import NativeBridge

                self._native_bridge = NativeBridge(window)
            except Exception:
                pass

    def attach_native_bridge(self, bridge) -> None:
        """Подключить нативный desktop bridge (диалоги, Проводник, буфер)."""
        self._native_bridge = bridge
        if bridge is not None:
            self._window = getattr(bridge, "window", self._window)

    def attach_update_shutdown(self, callback) -> None:
        """Callback остановки HTTP-сервера и desktop-ресурсов перед тихим OTA."""
        self._update_shutdown_callback = callback

    def _notify_run_done(self, event: dict) -> None:
        """Системное уведомление о конце пачки, если окно не в фокусе (внутри окна — тост приложения)."""
        try:
            bridge = self._native_bridge
            if bridge is None or not self._settings.get("notify_on_finish", True):
                return
            if bridge.window_is_active():
                return
            from app.core.notify_text import build_run_summary

            summary = build_run_summary(event, self._lang())
            if summary:
                bridge.notify(summary[0], summary[1], sound=bool(self._settings.get("notify_sound", False)))
        except Exception as exc:  # noqa: BLE001 - уведомление не должно ломать обработку
            _log.debug("Уведомление о завершении пропущено: %s", exc)

    def _native_open_file(self, target: Path) -> None:
        if self._native_bridge is not None:
            self._native_bridge.open_file(target)
            return
        from app.desktop.bridge import NativeBridge

        NativeBridge().open_file(target)

    def wait_for_events(self, timeout: float = 25.0, is_current=None) -> list[dict]:
        """Блокирующе дождаться событий для SSE (поверх прежнего poll_events).

        ``is_current`` — проверка, что SSE-подключение ещё актуально. После
        перезагрузки окна прежний поток живёт на сервере, пока не упадёт запись,
        и без этой проверки забирал бы события у новой страницы (терялся run_start).
        """
        deadline = time.monotonic() + max(0.0, float(timeout or 0.0))
        while True:
            if is_current is not None and not is_current():
                return []
            events = self.poll_events()
            if events:
                return events
            if time.monotonic() >= deadline:
                return []
            time.sleep(0.02)

    @staticmethod
    def _append_item_log(it: dict, msg: str) -> None:
        logs = it.setdefault("logs", [])
        logs.append(msg)
        if len(logs) > MAX_LOG_ENTRIES:
            del logs[:-MAX_LOG_ENTRIES]

    @staticmethod
    def _append_item_log_entry(it: dict, entry: dict) -> None:
        entries = it.setdefault("log_entries", [])
        entries.append(entry)
        if len(entries) > MAX_LOG_ENTRIES:
            del entries[:-MAX_LOG_ENTRIES]

    def _clear_coalesced_events(self) -> None:
        with self._event_lock:
            self._coalesced_events.clear()
            self._last_stream_emit_ts = 0.0

    def _push_event(self, ev: dict) -> None:
        etype = str(ev.get("type") or "")
        if etype in COALESCED_EVENT_TYPES:
            key = (etype, str(ev.get("item_id") or ""))
            with self._event_lock:
                self._coalesced_events[key] = ev
            return
        self._event_q.put(ev)

    def poll_events(self) -> list[dict]:
        """Забирает накопленные дискретные события и коалесцированные метрики без блокировки."""
        discrete: list[dict] = []
        for _ in range(250):
            try:
                discrete.append(self._event_q.get_nowait())
            except queue.Empty:
                break

        has_batch_done = any(e.get("type") == "batch_done" for e in discrete)
        has_terminal = any(e.get("type") in ("file_done", "run_done") for e in discrete)
        now = time.monotonic()

        coalesced: list[dict] = []
        with self._event_lock:
            if self._coalesced_events:
                for k in list(self._coalesced_events):
                    etype = k[0]
                    if etype == "stream":
                        if not (has_batch_done or has_terminal) and (now - self._last_stream_emit_ts) < STREAM_COALESCE_INTERVAL_SEC:
                            continue
                        self._last_stream_emit_ts = now
                    ev_snap = self._coalesced_events.pop(k, None)
                    if ev_snap is not None:
                        coalesced.append(ev_snap)

        if not coalesced:
            return discrete
        if not discrete:
            return coalesced

        term_idx = next(
            (i for i, ev in enumerate(discrete) if ev.get("type") in ("file_done", "run_done")),
            len(discrete),
        )
        return discrete[:term_idx] + coalesced + discrete[term_idx:]

    # -- настройки и подключение к ИИ ---------------------------------------

    def _processing_entry_match(self, entry_id: str, source_path: str = "") -> dict | None:
        """Возвращает элемент очереди, если книга входит в текущий запуск обработки."""
        if not self._running:
            return None
        with self._update_lock:
            run_ids = set(self._run_item_ids)
        norm_src = os.path.normcase(os.path.abspath(source_path)) if source_path else ""
        for item_id in run_ids:
            it = self._items_by_id.get(item_id)
            if not isinstance(it, dict):
                continue
            it_path = str(it.get("path") or "")
            path_match = bool(
                source_path and (
                    it_path == source_path
                    or (it_path and os.path.normcase(os.path.abspath(it_path)) == norm_src)
                )
            )
            if (entry_id and it.get("library_id") == entry_id) or (path_match and not it.get("library_id")):
                return it
        return None

    def _is_item_in_current_run(self, item_id: str) -> bool:
        with self._update_lock:
            return bool(self._running and item_id and item_id in self._run_item_ids)

    def _processing_block(self, item_id: str, message: str) -> dict | None:
        it = self._items_by_id.get(item_id)
        if it is not None and it.get("status") in ("done", "error", "stopped"):
            return None
        if self._is_item_in_current_run(item_id):
            return {"ok": False, "message": message}
        return None

    def _lib_entry_head(self, entry: dict) -> dict:
        """Кэшированное чтение начала книги для детектора конфликтов форматов библиотеки."""
        eid = str(entry.get("id") or "")
        upd = int(entry.get("updated_at") or 0)
        with self._lib_head_lock:
            cached = self._lib_head_cache.get(eid)
        if cached is not None and cached[0] == upd:
            return cached[1]
        path = self._meta_entry_file(entry)
        if path is None:
            for k in ("output_path", "source_path", "backup_path"):
                raw = str(entry.get(k) or "")
                if raw and Path(raw).is_file():
                    path = Path(raw)
                    break
        head = maudit.read_book_head(path) if path is not None else {"fmt": "", "sample": "", "text_head": "", "cover_sha": ""}
        with self._lib_head_lock:
            self._lib_head_cache[eid] = (upd, head)
        return head

    def _library_format_conflicts(self, entries: list[dict]) -> list[maudit.BookDuplicateConflict]:
        """Находит одинаковые книги в разных форматах с расходящимися метаданными (без O(n²))."""
        # Один снимок на книгу. Удаляем выбывшие книги, сохраняя кэш аудита одиночных книг.
        live_ids = {str(e.get("id") or "") for e in entries}
        with self._lib_head_lock:
            for eid in self._lib_head_cache.keys() - live_ids:
                del self._lib_head_cache[eid]
        if len(entries) < 2:
            return []
        by_title: dict[str, list[dict]] = {}
        for e in entries:
            tk = maudit.title_key(str(e.get("title") or ""))
            if len(tk) >= 3:
                by_title.setdefault(tk, []).append(e)
        cand_ids: set[str] = set()
        for grp in by_title.values():
            if len(grp) < 2:
                continue
            fmts = {str(x.get("out_format") or "").lower() for x in grp}
            authors = {str(x.get("author") or "").strip().casefold() for x in grp}
            if len(fmts) >= 2 or len(authors) >= 2:
                for x in grp:
                    cand_ids.add(str(x.get("id") or ""))
        if len(cand_ids) < 2:
            return []
        inputs: list[maudit.AuditBookInput] = []
        for e in entries:
            eid = str(e.get("id") or "")
            if eid not in cand_ids:
                continue
            head = self._lib_entry_head(e)
            fmt = str(e.get("out_format") or head.get("fmt") or "").lower()
            src = str(e.get("source_path") or e.get("output_path") or "")
            inputs.append(maudit.AuditBookInput(
                book_id=eid,
                title=str(e.get("title") or ""),
                author=str(e.get("author") or ""),
                series=str(e.get("series") or ""),
                series_no=e.get("series_no"),
                fmt=fmt,
                filename=Path(src).name if src else "",
                sample=str(head.get("sample") or ""),
                text_head=str(head.get("text_head") or ""),
                cover_sha=str(head.get("cover_sha") or ""),
                source="library",
            ))
        return [c for c in maudit.find_library_format_conflicts(inputs) if c.has_conflict]

    def _list_library(self) -> list[dict]:
        entries = self._library.list_entries(checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
        try:
            ledger_costs = usage_ledger.costs_by_book(self._ledger.read_events())
        except Exception:
            ledger_costs = {}
        try:
            conflicts = self._library_format_conflicts(entries)
        except Exception:
            conflicts = []
        conflict_by_id: dict[str, dict] = {}
        for c in conflicts:
            fmts = sorted({str(f or "").upper() for f in c.formats.values() if f})
            fields = sorted(c.fields.keys())
            for bid in c.book_ids:
                conflict_by_id[bid] = {
                    "conflict_id": c.conflict_id,
                    "formats": fmts,
                    "fields": fields,
                    "peer_ids": [x for x in c.book_ids if x != bid],
                }
        library_works.annotate_works(entries, self._lib_entry_head)
        for entry in entries:
            eid = str(entry.get("id") or "")
            lc = ledger_costs.get(eid)
            if lc is not None:
                # Только в ответе API (в индекс библиотеки не пишется)
                entry["ledger_cost_usd"] = lc["cost_usd"]
                entry["ledger_cost_estimate"] = lc["has_estimate"]
            fc = conflict_by_id.get(eid)
            if fc is not None:
                entry["format_conflict"] = fc
            pct = WebBridge._normalize_pct_value(entry.get("checkpoint_pct"))
            if self._running:
                item = self._processing_entry_match(
                    eid,
                    str(entry.get("source_path") or ""),
                )
                if item is not None:
                    pct = WebBridge._unified_item_pct(item)
                    entry["is_processing"] = True
                    entry["processing_pct"] = pct
            fix = entry.get("metadata_fix") if isinstance(entry.get("metadata_fix"), dict) else None
            entry["metadata_suspect"] = bool(
                (
                    mfix.is_open_suspect(fix, entry.get("title"), entry.get("author"), Path(str(entry.get("source_path") or "")).stem, checked_at=entry.get("metadata_checked_at") or 0, checked_sig=str(entry.get("metadata_checked_sig") or ""), ignored_sig=str(entry.get("metadata_ignored_sig") or ""))
                    or fc is not None
                )
                and not entry.get("is_processing")
                and str(entry.get("status") or "") == "done"
            )
            entry_pct = pct if pct is not None else 0
            entry["checkpoint_pct"] = entry_pct
            entry["item_pct"] = entry_pct
            entry["progress_pct"] = entry_pct
        return entries

    def _lang(self) -> str:
        return i18n.normalize_lang(self._settings.get("ui_lang"))

    def get_initial_state(self) -> dict:
        lang = self._lang()
        if not self._connection_state.get("connected") and self._connection_state.get("kind") == "idle":
            self._connection_state["message"] = i18n.tr("state.conn_not_checked", lang)
        pid = self._current_provider_id()
        meta = self._current_provider_models_meta(pid)
        with self._update_lock:
            upd_snap = dict(self._update_state)
        conn = dict(self._connection_state)
        if not conn.get("connected") and conn.get("kind") == "idle":
            conn["message"] = i18n.tr("state.conn_not_checked", lang)
        return {
            "app_version": app_meta.APP_VERSION,
            "github_repo": app_meta.GITHUB_REPO,
            "is_frozen": bool(getattr(sys, "frozen", False)),
            "update_state": upd_snap,
            "settings": dict(self._settings),
            "presets": list(bc.SERVER_PRESETS),
            "provider_defs": aip.get_provider_defs_localized(lang),
            "models": [m["id"] for m in meta] if meta else list(self._connected_models),
            "models_meta": meta,
            "active_pricing": self._current_pricing(pid),
            "connection": conn,
            "estimate": self.get_cost_estimate(),
            "queue": self._serialize_queue(),
            "active_id": self._active_id,
            "running": self._running,
            "run_item_id": self._run_item_id if self._running else None,
            "active_run_ids": sorted(self._active_run_ids) if self._running else [],
            "supported_exts": sorted(bc.ALL_EXTS),
            "can_pick_export_folder": self._native_bridge is not None,
            "output_formats": fmt_output.describe_available(lang),
            "library": self._list_library(),
        }

    # -- OTA-обновления через GitHub Releases -------------------------------

    def _update_snapshot(self) -> dict:
        with self._update_lock:
            self._update_state["processing_active"] = bool(self._running)
            return dict(self._update_state)

    def get_update_state(self) -> dict:
        return {"ok": True, **self._update_snapshot()}

    def _set_update_state(self, **patch) -> dict:
        with self._update_lock:
            self._update_state.update(patch)
            return dict(self._update_state)

    def _drop_pending_update_progress(self) -> None:
        """Убирает ещё не отправленный update_progress: он устарел после смены фазы."""
        with self._event_lock:
            self._coalesced_events.pop(("update_progress", "ota"), None)

    def _push_update_status(self, manual: bool = False) -> dict:
        if str(self._update_state.get("phase") or "") not in ("downloading", "preparing"):
            self._drop_pending_update_progress()
        snap = self._update_snapshot()
        self._push_event({"type": "update_status", "manual": bool(manual), **snap})
        return snap

    def _has_unsaved_changes(self) -> bool:
        """Есть правки, которых нет ни в итоговом файле, ни в сохранённом черновике приложения.

        Черновик (обработан, ещё не «Сохранить книгу») хранится в ``sessions/`` + ``work/`` и
        переживает перезапуск и обновление — он не мешает установке обновления, если отложенная
        запись его сессии уже выполнена (её сбрасывает ``_cancel_all_lib_sync_timers(flush=True)``).
        """
        return any(
            isinstance(it, dict) and it.get("_unsaved") and not self._is_persisted_draft(it)
            for it in list(self._items_by_id.values())
        )

    def _is_persisted_draft(self, item: dict) -> bool:
        """Черновик книги целиком лежит в служебной папке (сессия записана, отложенных записей нет)."""
        if item.get("status") != "done" or item.get("finalized") is not False:
            return False
        entry_id = str(item.get("library_id") or "")
        if not entry_id or item.get("_xml_dirty_decisions"):
            return False
        if str(item.get("id") or "") in self._lib_sync_timers:
            return False
        with _PENDING_SESSION_LOCK:
            if entry_id in _PENDING_SESSION_FLUSH:
                return False
        try:
            return (self._library.sessions_dir / f"{entry_id}.json.gz").is_file() and \
                self._library.get_entry(entry_id) is not None
        except Exception:
            return False

    def _update_busy(self) -> bool:
        with self._update_lock:
            return bool(self._update_state.get("downloading") or self._update_state.get("installing"))

    UPDATE_BG_FIRST_DELAY_SEC = 4.0
    UPDATE_BG_INTERVAL_SEC = 3600.0

    def start_background_update_checks(
        self,
        first_delay: float | None = None,
        interval: float | None = None,
    ) -> threading.Event:
        """Тихая проверка обновлений: через несколько секунд после запуска и затем периодически.

        Настройка ``check_updates_on_start`` читается перед каждой проверкой, поэтому
        её можно включить или выключить, не перезапуская приложение. Возвращает Event:
        ``set()`` останавливает цикл.
        """
        stop = threading.Event()
        delay = self.UPDATE_BG_FIRST_DELAY_SEC if first_delay is None else float(first_delay)
        period = max(0.01, self.UPDATE_BG_INTERVAL_SEC if interval is None else float(interval))

        def _loop() -> None:
            wait = delay
            while not stop.wait(wait):
                wait = period
                try:
                    if not self._settings.get("check_updates_on_start", True):
                        continue
                    if self._update_busy():
                        continue
                    self.check_for_updates(manual=False)
                except Exception:
                    _log.debug("OTA: фоновая проверка не удалась", exc_info=True)

        threading.Thread(target=_loop, name="update-bg-check", daemon=True).start()
        return stop

    def check_for_updates(self, manual: bool = False, api_url: str | None = None) -> dict:
        with self._update_lock:
            if any(self._update_state.get(k) for k in ("checking", "downloading", "installing")):
                return {"ok": True, **dict(self._update_state)}
            previous = dict(self._update_state)
            prev_tag = str(previous.get("tag_name") or "")
            self._update_state["checking"] = True
            self._update_state["phase"] = "checking"
            self._update_state["error"] = ""
            if manual:
                self._update_state["message"] = i18n.tr("state.update_checking", self._lang())

        try:
            res = updater.check_for_update(
                current_version=app_meta.APP_VERSION,
                repo=app_meta.GITHUB_REPO,
                timeout=8.0,
                api_url=api_url,
                lang=self._lang(),
            )
            if not res.get("ok") and previous["ready_to_install"] and Path(previous["downloaded_path"]).is_file():
                with self._update_lock:
                    self._update_state.update(checking=False, phase=previous["phase"], message=previous["message"])
                    snap = dict(self._update_state)
                self._push_event({"type": "update_status", "manual": bool(manual), **snap})
                return {**snap, "ok": False, "message": res.get("message", ""), "error": res.get("error", "")}
            new_tag = str(res.get("tag_name") or "")
            old_asset = previous.get("asset") or {}
            new_asset = res.get("asset") or {}
            changed = any(old_asset.get(k) != new_asset.get(k) for k in (
                "id", "name", "size", "sha256_expected", "browser_download_url", "updated_at"
            ))
            with self._update_lock:
                self._update_state["checking"] = False
                self._update_state["current_version"] = res.get("current_version", app_meta.APP_VERSION)
                self._update_state["latest_version"] = res.get("latest_version", "")
                self._update_state["tag_name"] = new_tag
                self._update_state["release_name"] = res.get("release_name", "")
                self._update_state["release_notes"] = res.get("release_notes", "")
                self._update_state["release_url"] = res.get("release_url", self._update_state["release_url"])
                self._update_state["asset"] = res.get("asset")
                self._update_state["install_mode"] = res.get("install_mode", self._update_state["install_mode"])
                self._update_state["update_available"] = bool(res.get("update_available"))
                if changed or new_tag != prev_tag or not res.get("update_available"):
                    self._verified_update_sha = ""
                    self._update_state["install_on_exit"] = False
                    self._update_state["ready_to_install"] = False
                    self._update_state["downloaded_path"] = ""
                    self._update_state["progress_pct"] = 0
                    self._update_state["downloaded_bytes"] = 0
                if not self._update_state.get("downloading") and not self._update_state.get("installing"):
                    ready_path = str(self._update_state.get("downloaded_path") or "")
                    ready_pkg = bool(
                        self._update_state.get("ready_to_install")
                        and self._update_state.get("update_available")
                        and ready_path
                        and Path(ready_path).is_file()
                    )
                    if ready_pkg:
                        self._update_state["phase"] = "ready_to_install"
                        self._update_state["progress_pct"] = 100
                    else:
                        self._update_state["phase"] = "idle" if res.get("ok") else "error"
                self._update_state["error"] = str(res.get("error") or "")
                self._update_state["code"] = str(res.get("code") or "")
                self._update_state["detail"] = str(res.get("detail") or "")
                self._update_state["failed_step"] = str(res.get("failed_step") or "")
                self._update_state["message"] = str(res.get("message") or "")
                snap = dict(self._update_state)
            self._push_event({"type": "update_status", "manual": bool(manual), **snap})
            return {"ok": bool(res.get("ok")), **snap}
        except Exception as exc:
            with self._update_lock:
                self._update_state["checking"] = False
                self._update_state["phase"] = "error"
                self._update_state["error"] = msg_catalog.describe("update_check_failed", lang=self._lang())["message"]
                self._update_state["code"] = "update_check_failed"
                self._update_state["detail"] = diag.mask_secrets(f"{type(exc).__name__}: {exc}")
                self._update_state["failed_step"] = ""
                self._update_state["message"] = msg_catalog.describe("update_check_failed", lang=self._lang())["message"]
                snap = dict(self._update_state)
            if manual:
                self._push_event({"type": "update_status", "manual": True, **snap})
            return {"ok": False, **snap}

    def cancel_update_download(self) -> dict:
        lang = self._lang()
        if not self._connection_state.get("connected") and self._connection_state.get("kind") == "idle":
            self._connection_state["message"] = i18n.tr("state.conn_not_checked", lang)
        with self._update_lock:
            if not self._update_state.get("downloading"):
                return {"ok": False, "message": i18n.tr("state.update_not_downloading", lang)}
            self._update_stop_event.set()
            self._update_state.update(
                phase="cancelling",
                message=("Cancelling update download…" if lang == "en" else "Отменяем загрузку обновления…"),
            )
        self._push_update_status(manual=False)
        return {
            "ok": True,
            "message": ("Update download will be cancelled" if lang == "en" else "Загрузка обновления будет отменена"),
        }

    def _flush_settings_for_update(self) -> None:
        try:
            self._cancel_all_lib_sync_timers(flush=True)
            self.save_settings({})
        except Exception:
            pass

    def _schedule_close_for_update(self) -> None:
        if self._window is None and self._update_shutdown_callback is None:
            return

        def _close_for_update():
            self._stop_event.set()
            self._update_stop_event.set()
            try:
                if self._update_shutdown_callback is not None:
                    self._update_shutdown_callback()
            except Exception:
                pass
            if self._window is not None:
                try:
                    self._window.destroy()
                except Exception:
                    pass
            try:
                logging.shutdown()
            except Exception:
                pass
            for stream in (sys.stdout, sys.stderr):
                try:
                    if stream is not None:
                        stream.flush()
                except Exception:
                    pass
            os._exit(0)

        t = threading.Timer(0.6, _close_for_update)
        t.daemon = True
        t.start()

    def _install_downloaded_path(self, downloaded_path: Path) -> dict:
        lang = self._lang()
        if not self._connection_state.get("connected") and self._connection_state.get("kind") == "idle":
            self._connection_state["message"] = i18n.tr("state.conn_not_checked", lang)
        self._flush_settings_for_update()
        res = updater.apply_windows_update(
            Path(downloaded_path),
            current_exe=Path(sys.executable).resolve(),
            pid=os.getpid(),
            lang=lang,
        )
        if res.get("ok"):
            self._set_update_state(
                downloading=False,
                installing=True,
                phase="installing",
                ready_to_install=False,
                progress_pct=100,
                error="",
                message=i18n.tr("state.update_installing_msg", lang),
            )
            self._push_update_status(manual=False)
            self._schedule_close_for_update()
        return res

    def _wait_for_processing_stop(self, timeout: float = 180.0) -> bool:
        """Ждёт штатного завершения пайплайна: движок успевает сохранить чекпоинт."""
        deadline = time.monotonic() + max(0.1, float(timeout))
        while self._running and time.monotonic() < deadline:
            time.sleep(0.05)
        return not self._running

    def _start_install_worker(self, downloaded_path: Path) -> None:
        def install_worker():
            try:
                if self._running:
                    self._set_update_state(
                        downloading=False,
                        installing=True,
                        ready_to_install=False,
                        phase="stopping_processing",
                        error="",
                        message="Аккуратно останавливаем обработку книги и сохраняем прогресс…",
                    )
                    self._push_update_status(manual=False)
                    self._stop_event.set()
                    if not self._wait_for_processing_stop():
                        raise _UpdateStepError(
                            "update_install_deferred",
                            "Обработка книги не остановилась вовремя — установка отложена, прогресс сохранён",
                        )
                self._cancel_all_lib_sync_timers(flush=True)  # черновики — в sessions/ до проверки
                if self._has_unsaved_changes():
                    raise _UpdateStepError(
                        "update_install_deferred",
                        "Есть несохранённые правки книги — сохраните их и повторите установку",
                    )
                # Запись книги идёт — установщик ждёт её конца (без таймаута флаша), иначе установка откладывается.
                if not self._quiesce_writes():
                    raise _UpdateStepError("update_install_deferred", i18n.tr("recovery.flush_busy", self._lang()))
                if not updater.verify_file_sha256(downloaded_path, self._verified_update_sha):
                    raise _UpdateStepError("update_checksum_mismatch", "SHA-256 изменился", failed_step="verify")
                self.close_recovery()
                self._set_update_state(
                    downloading=False,
                    installing=True,
                    ready_to_install=False,
                    phase="installing",
                    progress_pct=100,
                    error="",
                    code="",
                    detail="",
                    failed_step="",
                    message="Запускаем установку и перезапуск приложения…",
                )
                self._push_update_status(manual=False)
                res = self._install_downloaded_path(Path(downloaded_path))
                if not res.get("ok"):
                    raise _UpdateStepError(
                        str(res.get("code") or "update_installer_failed"),
                        str(res.get("detail") or res.get("message") or "Не удалось подготовить установку обновления"),
                        failed_step=str(res.get("failed_step") or "install"),
                    )
            except Exception as exc:
                fields = _update_error_fields(exc, default_code="update_installer_failed", default_step="install")
                phase = "verification_failed" if fields["failed_step"] == "verify" else "error"
                self._set_update_state(
                    downloading=False,
                    installing=False,
                    ready_to_install=False,
                    phase=phase,
                    progress_pct=0,
                    **fields,
                )
                self._push_update_status(manual=True)

        self._update_thread = threading.Thread(target=install_worker, daemon=True)
        self._update_thread.start()

    def start_update_download(self) -> dict:
        """Скачать и проверить пакет обновления. Установка запускается только отдельным подтверждением."""
        with self._update_lock:
            if self._update_state.get("downloading") or self._update_state.get("installing"):
                return {"ok": False, "message": i18n.tr("state.update_already_running", self._lang())}
            if self._update_state.get("checking"):
                return {"ok": False, "message": i18n.tr("state.update_wait_check", self._lang())}
            ready_path = (
                str(self._update_state.get("downloaded_path") or "")
                if self._update_state.get("ready_to_install")
                else ""
            )
            rel_url = str(self._update_state.get("release_url") or "")
            asset = self._update_state.get("asset")
            snap = dict(self._update_state)
        if ready_path and Path(ready_path).is_file():
            return {"ok": True, "started": False, **snap}
        if not getattr(sys, "frozen", False):
            if rel_url:
                try:
                    webbrowser.open(rel_url)
                except Exception:
                    pass
            return {
                "ok": False,
                "dev_mode": True,
                "release_url": rel_url,
                "message": i18n.tr("state.update_dev_mode", self._lang()),
            }
        if not isinstance(asset, dict) or not asset.get("browser_download_url"):
            return {
                "ok": False,
                "message": i18n.tr("state.update_no_windows_asset", self._lang()),
            }

        with self._update_lock:
            if (any(self._update_state.get(k) for k in ("checking", "downloading", "installing"))
                    or self._update_state.get("asset") != asset
                    or self._update_state.get("downloaded_path") != snap.get("downloaded_path")):
                return {"ok": False, "message": i18n.tr("state.update_state_changed", self._lang())}
            self._update_stop_event.clear()
            self._verified_update_sha = ""
            self._update_state.update(code="", detail="", failed_step="")
            self._update_state["downloading"] = True
            self._update_state["installing"] = False
            self._update_state["phase"] = "downloading"
            self._update_state["ready_to_install"] = False
            self._update_state["downloaded_path"] = ""
            self._update_state["progress_pct"] = 0
            self._update_state["downloaded_bytes"] = 0
            self._update_state["total_bytes"] = int(asset.get("size") or 0)
            self._update_state.update(speed_bps=0, eta_sec=0, retry_attempt=0, retry_max=0, install_on_exit=False)
            self._update_state["error"] = ""
            self._update_state["message"] = "Загружаем обновление…"
            asset_copy = dict(asset)
            resume_key = str(self._update_state.get("tag_name") or "")
        self._push_update_status(manual=False)

        def ota_worker():
            try:
                tmp_dir = updater.make_temp_update_dir(resume_key)
                speed = {"t": 0.0, "b": -1, "ema": 0.0}

                def on_prog(dl_b: int, tot_b: int, pct: int):
                    now_t = time.monotonic()
                    if speed["b"] < 0 or dl_b < speed["b"]:
                        speed.update(t=now_t, b=int(dl_b), ema=0.0)
                    elif now_t - speed["t"] >= 0.5:
                        inst = (dl_b - speed["b"]) / max(now_t - speed["t"], 1e-6)
                        speed["ema"] = inst if speed["ema"] <= 0 else 0.7 * speed["ema"] + 0.3 * inst
                        speed.update(t=now_t, b=int(dl_b))
                    bps = int(speed["ema"])
                    eta = int((tot_b - dl_b) / speed["ema"]) if speed["ema"] > 0 and tot_b > dl_b else 0
                    recovered = False
                    with self._update_lock:
                        self._update_state["downloaded_bytes"] = int(dl_b)
                        self._update_state["total_bytes"] = int(tot_b)
                        self._update_state["progress_pct"] = int(pct)
                        self._update_state["speed_bps"] = bps
                        self._update_state["eta_sec"] = eta
                        if self._update_state.get("retry_attempt"):
                            self._update_state["retry_attempt"] = 0
                            self._update_state["retry_max"] = 0
                            self._update_state["message"] = "Загружаем обновление…"
                            recovered = True
                        # Финальный on_progress(100) приходит уже после проверки SHA-256;
                        # он не должен откатывать фазу preparing обратно в downloading.
                        if self._update_state.get("phase") != "preparing":
                            self._update_state["phase"] = "downloading"
                        phase = str(self._update_state.get("phase") or "downloading")
                    if recovered:
                        # Связь восстановилась: полный статус снимает «повторяем» на клиенте
                        # (update_progress несёт только счётчики и фазу не меняет).
                        self._push_update_status(manual=False)
                    self._push_event({
                        "type": "update_progress",
                        "item_id": "ota",
                        "phase": phase,
                        "retry_attempt": 0 if recovered else int(self._update_state.get("retry_attempt") or 0),
                        "retry_max": 0 if recovered else int(self._update_state.get("retry_max") or 0),
                        "downloaded_bytes": int(dl_b),
                        "total_bytes": int(tot_b),
                        "progress_pct": int(pct),
                        "speed_bps": bps,
                        "eta_sec": eta,
                    })

                prepare_started: float | None = None

                def on_phase(phase_name: str):
                    nonlocal prepare_started
                    if str(phase_name or "").startswith("retrying:"):
                        try:
                            _, n_s, m_s = str(phase_name).split(":")
                            n_i, m_i = int(n_s), int(m_s)
                        except ValueError:
                            return
                        speed.update(t=0.0, b=-1, ema=0.0)
                        self._set_update_state(
                            phase="downloading",
                            retry_attempt=n_i,
                            retry_max=m_i,
                            speed_bps=0,
                            eta_sec=0,
                            message=f"Связь прервалась — повторяем загрузку ({n_i}/{m_i})…",
                        )
                        self._push_update_status(manual=False)
                        return
                    if str(phase_name or "") != "preparing":
                        return
                    if self._update_stop_event.is_set():
                        return
                    prepare_started = time.monotonic()
                    self._set_update_state(
                        downloading=True,
                        installing=False,
                        ready_to_install=False,
                        phase="preparing",
                        error="",
                        message="Проверяем размер и контрольную сумму SHA-256…",
                    )
                    snap = self._push_update_status(manual=False)
                    _log.info(
                        "OTA: статус preparing отправлен (downloaded=%s, total=%s)",
                        int(snap.get("downloaded_bytes") or 0),
                        int(snap.get("total_bytes") or 0),
                    )
                    self._push_event({
                        "type": "update_progress",
                        "item_id": "ota",
                        "phase": "preparing",
                        "downloaded_bytes": int(snap.get("downloaded_bytes") or 0),
                        "total_bytes": int(snap.get("total_bytes") or 0),
                        "progress_pct": int(snap.get("progress_pct") or 0),
                    })

                verified_sha = ""

                def remember_digest(digest: str) -> None:
                    nonlocal verified_sha
                    verified_sha = digest

                target_path = updater.download_update_asset(
                    asset_copy,
                    tmp_dir,
                    on_verified=remember_digest,
                    on_progress=on_prog,
                    on_phase=on_phase,
                    stop_event=self._update_stop_event,
                )
                if self._update_stop_event.is_set():
                    raise InterruptedError("Проверка обновления отменена")
                if not Path(target_path).is_file():
                    raise RuntimeError("Скачанный файл обновления не найден после проверки")
                with self._update_lock:
                    if self._update_stop_event.is_set():
                        raise InterruptedError("Проверка обновления отменена")
                    self._verified_update_sha = verified_sha
                    self._update_state.update(
                        downloading=False,
                        installing=False,
                        ready_to_install=True,
                        phase="ready_to_install",
                        downloaded_path=str(target_path),
                        speed_bps=0,
                        eta_sec=0,
                        retry_attempt=0,
                        progress_pct=100,
                        error="",
                        message="Обновление скачано и проверено. Готово к установке.",
                    )
                self._push_update_status(manual=False)
                if prepare_started is not None:
                    _log.info(
                        "OTA: preparing → ready_to_install за %.2f с",
                        time.monotonic() - prepare_started,
                    )
                else:
                    _log.info("OTA: ready_to_install достигнут без фазы preparing")
            except InterruptedError:
                self._set_update_state(
                    downloading=False,
                    installing=False,
                    phase="cancelled",
                    ready_to_install=False,
                    downloaded_path="",
                    progress_pct=0,
                    downloaded_bytes=0,
                    error="",
                    message="Загрузка обновления отменена",
                )
                self._push_update_status(manual=True)
            except Exception as exc:
                _log.warning("OTA: ошибка подготовки обновления: %s", diag.mask_secrets(f"{type(exc).__name__}: {exc}"))
                fields = _update_error_fields(exc, default_code="update_download_failed", default_step="download")
                phase = "verification_failed" if fields["failed_step"] == "verify" else "error"
                self._set_update_state(
                    downloading=False,
                    installing=False,
                    phase=phase,
                    ready_to_install=False,
                    downloaded_path="",
                    progress_pct=0,
                    **fields,
                )
                self._push_update_status(manual=True)

        self._update_thread = threading.Thread(target=ota_worker, daemon=True)
        self._update_thread.start()
        return {"ok": True, "started": True}

    def set_install_on_exit(self, enabled: bool = True) -> dict:
        """Отложенная установка: пакет ставится при закрытии приложения, без перезапуска."""
        lang = self._lang()
        if not self._connection_state.get("connected") and self._connection_state.get("kind") == "idle":
            self._connection_state["message"] = i18n.tr("state.conn_not_checked", lang)
        with self._update_lock:
            ready_path = str(self._update_state.get("downloaded_path") or "")
            ready = bool(self._update_state.get("ready_to_install")) and bool(ready_path) and Path(ready_path).is_file()
            if enabled and not ready:
                return {"ok": False, "message": i18n.tr("state.update_not_ready", lang)}
            self._update_state["install_on_exit"] = bool(enabled and ready)
            flag = bool(self._update_state["install_on_exit"])
        self._push_update_status(manual=False)
        return {"ok": True, "install_on_exit": flag}

    def run_install_on_exit(self) -> dict:
        """Вызывается при закрытии окна: запускает отложенную установку без перезапуска."""
        with self._update_lock:
            path_s = str(self._update_state.get("downloaded_path") or "")
            armed = bool(
                self._update_state.get("install_on_exit")
                and self._update_state.get("ready_to_install")
                and path_s
            )
        if not armed or not Path(path_s).is_file():
            return {"ok": False, "skipped": True}
        if not self._running:
            self._cancel_all_lib_sync_timers(flush=True)
        if self._running or self._has_unsaved_changes():
            _log.info("OTA: установка при закрытии пропущена (идёт обработка или есть несохранённые правки)")
            return {"ok": False, "skipped": True}
        # Установщик запускается только после того, как активные записи завершены и журнал закрыт.
        if not self._quiesce_writes():
            _log.info("OTA: установка при закрытии отложена (идёт запись книги)")
            return {"ok": False, "skipped": True}
        try:
            if not updater.verify_file_sha256(Path(path_s), self._verified_update_sha):
                return {"ok": False, "code": "update_checksum_mismatch"}
            self.close_recovery()
            res = updater.apply_windows_update(
                Path(path_s),
                current_exe=Path(sys.executable).resolve(),
                pid=os.getpid(),
                relaunch=False,
            )
        except Exception as exc:
            _log.warning("OTA: установка при закрытии не удалась: %s", diag.mask_secrets(str(exc)))
            return {"ok": False, "message": str(exc)}
        _log.info("OTA: установка при закрытии запущена: ok=%s", bool(res.get("ok")))
        return res

    # -- «Что нового» после обновления ----------------------------------------

    @staticmethod
    def _whats_new_file() -> Path:
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) / "FB2RepairStudio" if appdata else Path.home() / ".fb2_repair_studio"
        return base / "whats_new.json"

    def _read_last_seen_version(self) -> str:
        try:
            data = json.loads(self._whats_new_file().read_text(encoding="utf-8"))
            return str(data.get("last_seen_version") or "") if isinstance(data, dict) else ""
        except (OSError, ValueError):
            return ""

    def _write_last_seen_version(self, version: str) -> None:
        path = self._whats_new_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"last_seen_version": version}), encoding="utf-8")
        except OSError:
            pass

    def get_whats_new(self) -> dict:
        """Заметки из CHANGELOG.md для версий, вышедших с прошлого запуска."""
        current = app_meta.APP_VERSION
        last = self._read_last_seen_version()
        if not last:
            self._write_last_seen_version(current)
            return {"ok": True, "show": False, "version": current}
        if last == current:
            return {"ok": True, "show": False, "version": current}
        notes = changelog.notes_between(changelog.read_changelog(), last, current)
        if not notes:
            self._write_last_seen_version(current)
        return {"ok": True, "show": bool(notes), "version": current, "from_version": last, "notes": notes}

    def ack_whats_new(self) -> dict:
        self._write_last_seen_version(app_meta.APP_VERSION)
        return {"ok": True}

    def download_and_install_update(self) -> dict:
        """Совместимый алиас: скачивает пакет, но установку запускает только install_update_and_restart."""
        return self.start_update_download()

    def install_update_and_restart(self) -> dict:
        """Явное подтверждение установки. При активной обработке сначала штатно останавливает пайплайн."""
        lang = self._lang()
        if not self._connection_state.get("connected") and self._connection_state.get("kind") == "idle":
            self._connection_state["message"] = i18n.tr("state.conn_not_checked", lang)
        with self._update_lock:
            if self._update_state.get("downloading"):
                return {"ok": False, "message": i18n.tr("state.update_wait_download", lang)}
            if self._update_state.get("installing"):
                return {"ok": False, "message": i18n.tr("state.update_already_running", lang)}
            dl_path_s = str(self._update_state.get("downloaded_path") or "")
            ready = bool(self._update_state.get("ready_to_install"))
            rel_url = str(self._update_state.get("release_url") or "")
        if not getattr(sys, "frozen", False):
            if rel_url:
                try:
                    webbrowser.open(rel_url)
                except Exception:
                    pass
            return {
                "ok": False,
                "dev_mode": True,
                "release_url": rel_url,
                "message": i18n.tr("state.update_dev_mode", self._lang()),
            }
        if not ready or not dl_path_s or not Path(dl_path_s).is_file():
            return {"ok": False, "message": i18n.tr("state.update_download_first", self._lang())}
        self._cancel_all_lib_sync_timers(flush=True)  # черновики — в sessions/ до проверки
        if self._has_unsaved_changes():
            return {"ok": False, "message": i18n.tr("state.update_save_edits_first", self._lang())}
        if not self._running and not self._quiesce_writes():
            return {"ok": False, "code": "flush_busy", "message": i18n.tr("recovery.flush_busy", lang)}

        was_running = bool(self._running)
        phase = "stopping_processing" if was_running else "installing"
        message = (
            "Аккуратно останавливаем обработку книги и сохраняем прогресс…"
            if was_running
            else "Запускаем установку и перезапуск приложения…"
        )
        with self._update_lock:
            if self._update_state.get("downloading") or self._update_state.get("installing"):
                return {"ok": False, "message": i18n.tr("state.update_already_running", self._lang())}
            if (self._update_state.get("checking") or not self._update_state.get("ready_to_install")
                    or self._update_state.get("downloaded_path") != dl_path_s):
                return {"ok": False, "message": i18n.tr("state.update_not_ready", lang)}
            self._update_state.update({
                "downloading": False,
                "installing": True,
                "ready_to_install": False,
                "phase": phase,
                "progress_pct": 100,
                "error": "",
                "message": message,
            })
            snap = dict(self._update_state)
        self._push_event({"type": "update_status", "manual": False, **snap})
        self._start_install_worker(Path(dl_path_s))
        return {"ok": True, "started": True, "stopping_processing": was_running, **snap}

    def open_release_page(self, url: str = "") -> dict:
        with self._update_lock:
            target = str(url or self._update_state.get("release_url") or f"https://github.com/{app_meta.GITHUB_REPO}/releases").strip()
        try:
            webbrowser.open(target)
            return {"ok": True, "url": target}
        except Exception as exc:
            return msg_catalog.user_error("open_file_failed", detail=str(exc))

    def save_settings(self, patch: dict | None = None) -> dict:
        prev_use_ai = bool(self._settings.get("use_ai", True))
        prev_active = self._current_provider_id()
        prev_url = self._settings.get("base_url")
        prev_key = self._settings.get("api_key")
        prev_model = str(self._settings.get("model") or "").strip()
        prev_auto_norm = bool(self._settings.get("auto_normalize_authors"))
        prev_epub_native = bool(self._settings.get("epub_native", True))
        prev_output_fmt = str(self._settings.get("output_format") or "")
        self._settings = self._store.save(patch or {})
        if prev_use_ai and not self._settings.get("use_ai", True):
            with self._qaudit_lock:
                had_ai = self._qaudit["ai_used"] or any(
                    s["origin"] == maudit.ORIGIN_AI for s in self._qaudit["suggestions"].values()
                )
            if had_ai:
                self.cancel_queue_metadata_audit()
                self.start_queue_metadata_audit()
        self._register_known_secrets()
        if not prev_auto_norm and bool(self._settings.get("auto_normalize_authors")):
            self._maybe_auto_merge_authors()
        new_active = self._current_provider_id()
        new_model = str(self._settings.get("model") or "").strip()
        if new_active != prev_active or new_model != prev_model:
            with self._author_ai_lock:
                self._author_ai["seq"] += 1
                self._author_ai.update({
                    "running": False,
                    "checked": False,
                    "groups": [],
                    "error": "",
                    "checked_names": set(),
                })
        if (
            new_active != prev_active
            or self._settings.get("base_url") != prev_url
            or self._settings.get("api_key") != prev_key
        ):
            self._connection_state["connected"] = False
            self._connection_state["kind"] = "idle"
            meta = self._current_provider_models_meta(new_active)
            self._connected_models = [m["id"] for m in meta]
        self._connection_state["provider_id"] = new_active
        if self._settings.get("model"):
            self._connection_state["model"] = self._settings["model"]
        lang = self._lang()
        if not self._connection_state.get("connected") and self._connection_state.get("kind") == "idle":
            self._connection_state["message"] = i18n.tr("state.conn_not_checked", lang)
        new_epub_native = bool(self._settings.get("epub_native", True))
        new_output_fmt = str(self._settings.get("output_format") or "")
        queue_changed = False
        if new_epub_native != prev_epub_native or new_output_fmt != prev_output_fmt:
            with self._queue_lock:
                for it in self._queue:
                    if it.get("status") != "pending":
                        continue
                    if self._refresh_pending_epub_mode(it, lang):
                        queue_changed = True
        queue_snap = self._serialize_queue()
        if queue_changed:
            self._push_event({
                "type": "queue_updated",
                "queue": queue_snap,
                "active_id": self._active_id,
            })
        meta = self._current_provider_models_meta(new_active)
        return {
            "ok": True,
            "settings": dict(self._settings),
            "provider_defs": aip.get_provider_defs_localized(lang),
            "output_formats": fmt_output.describe_available(lang),
            "connection": dict(self._connection_state),
            "models": [m["id"] for m in meta] if meta else list(self._connected_models),
            "models_meta": meta,
            "active_pricing": self._current_pricing(new_active),
            "queue": queue_snap,
        }

    def _refresh_pending_epub_mode(self, it: dict, lang: str) -> bool:
        """Пересчитывает контур (нативный/через FB2) у ещё не запущенного EPUB; True — режим сменился."""
        if it.get("status") != "pending" or Path(str(it.get("path") or "")).suffix.lower() != ".epub":
            return False
        new_mode = self._item_pipeline_mode(it, for_run=True)
        if it.get("pipeline_mode") == new_mode:
            return False
        it["pipeline_mode"] = new_mode
        if not it.get("_unsaved") and not it.get("edits"):
            it["original_full_xml"] = ""
            it["current_full_xml"] = ""
            it["baseline_editor_xml"] = ""
            it["editor_xml"] = ""
            it["bin_map"] = {}
            it.pop("_orig_root_cache", None)
            it["encoding"] = i18n.tr("epub.native.label", lang) if new_mode == fmt_registry.PIPELINE_NATIVE_EPUB else "UTF-8 (EPUB)"
        return True

    def reset_model_prefs(self, provider_id: str | None = None) -> dict:
        """Сброс закреплённых моделей (и прежних скрытых) к полному списку каталога.

        provider_id задан — сбрасывается только этот провайдер, пусто — все.
        """
        lang = self._lang()
        if not self._connection_state.get("connected") and self._connection_state.get("kind") == "idle":
            self._connection_state["message"] = i18n.tr("state.conn_not_checked", lang)
        pid = str(provider_id or "").strip().lower()
        if pid and pid not in aip.PROVIDER_ORDER:
            return {"ok": False, "message": i18n.tr("state.unknown_provider_short", lang)}
        targets = [pid] if pid else list(aip.PROVIDER_ORDER)
        res = self.save_settings({"model_prefs": {t: None for t in targets}})
        res["provider_id"] = pid
        res["model_prefs"] = dict(self._settings.get("model_prefs") or {})
        return res

    def save_provider_config(self, provider_id: str, patch: dict | None = None) -> dict:
        pid = str(provider_id or "").strip().lower()
        if pid not in aip.PROVIDER_ORDER:
            return {"ok": False, "message": i18n.tr("state.unknown_provider", self._lang(), provider_id=provider_id)}
        p_patch = {}
        raw = patch or {}
        if "base_url" in raw:
            p_patch["base_url"] = aip.normalize_provider_url(pid, str(raw.get("base_url") or ""))
        if "api_key" in raw:
            p_patch["api_key"] = str(raw.get("api_key") or "").strip()
        if "model" in raw:
            p_patch["model"] = str(raw.get("model") or "").strip()
        if "models_cache" in raw and isinstance(raw.get("models_cache"), list):
            p_patch["models_cache"] = raw["models_cache"]

        save_body: dict = {"providers": {pid: p_patch}}
        if pid == self._current_provider_id():
            for k in ("base_url", "api_key", "model"):
                if k in p_patch:
                    save_body[k] = p_patch[k]
        res = self.save_settings(save_body)
        return {"ok": True, "provider_id": pid, **res}

    def select_quick_model(self, provider_id: str, model_id: str) -> dict:
        pid = str(provider_id or "").strip().lower()
        mid = str(model_id or "").strip()
        if pid not in aip.PROVIDER_ORDER:
            return {"ok": False, "message": i18n.tr("state.unknown_provider_short", self._lang())}
        if not mid:
            return {"ok": False, "message": i18n.tr("state.model_missing", self._lang())}

        cur_provs = self._settings.get("providers") or {}
        p_cfg = dict(cur_provs.get(pid) or {})
        eff_url = p_cfg.get("base_url") or aip.get_provider_def(pid)["default_url"]
        eff_key = p_cfg.get("api_key") or ""
        p_cfg["model"] = mid

        self._settings = self._store.save({
            "active_provider": pid,
            "base_url": eff_url,
            "api_key": eff_key,
            "model": mid,
            "providers": {pid: {"model": mid}},
        })
        meta = self._current_provider_models_meta(pid)
        self._connected_models = [m["id"] for m in meta] or [mid]
        pdef = aip.get_provider_def(pid)
        has_creds = bool(eff_key) or (not pdef.get("requires_key"))
        if has_creds and meta:
            self._connection_state = {
                "connected": True,
                "kind": "ok",
                "message": i18n.tr("state.model_selected", self._lang(), model=mid),
                "latency_ms": self._connection_state.get("latency_ms"),
                "provider_id": pid,
                "model": mid,
            }
        else:
            self._connection_state["connected"] = False
            self._connection_state["kind"] = "idle"
            self._connection_state["provider_id"] = pid
            self._connection_state["model"] = mid
            self._connection_state["message"] = "Нужен API-ключ" if not has_creds else "Нажмите «Проверить»"

        return {
            "ok": True,
            "provider_id": pid,
            "model": mid,
            "settings": dict(self._settings),
            "connection": dict(self._connection_state),
            "models": list(self._connected_models),
            "models_meta": meta,
            "active_pricing": self._current_pricing(pid, mid),
        }

    def fetch_provider_models(self, provider_id: str = "", base_url: str = "", api_key: str = "") -> dict:
        pid = str(provider_id or self._current_provider_id()).strip().lower()
        if pid not in aip.PROVIDER_ORDER:
            pid = self._current_provider_id()
        p_cfg = (self._settings.get("providers") or {}).get(pid) or {}
        eff_url = aip.normalize_provider_url(pid, base_url or p_cfg.get("base_url") or "")
        eff_key = (api_key if api_key != "" else p_cfg.get("api_key", "")).strip()
        timeout = min(float(self._settings.get("timeout", 15)), 20.0)
        try:
            meta = aip.fetch_provider_models(pid, eff_url, eff_key, timeout=timeout)
            if not meta:
                return {"ok": False, "kind": "empty", "message": i18n.tr("state.server_no_models", self._lang())}
            cur_m = str(p_cfg.get("model") or "").strip()
            ids = [m["id"] for m in meta if m.get("id")]
            sel = cur_m if cur_m in ids else ids[0]
            upd = {"base_url": eff_url, "models_cache": meta, "model": sel}
            if api_key != "":
                upd["api_key"] = eff_key
            save_body: dict = {"providers": {pid: upd}}
            if pid == self._current_provider_id():
                save_body["base_url"] = eff_url
                save_body["model"] = sel
                if api_key != "":
                    save_body["api_key"] = eff_key
            self._settings = self._store.save(save_body)
            return {
                "ok": True,
                "provider_id": pid,
                "models": ids,
                "models_meta": meta,
                "selected_model": sel,
                "settings": dict(self._settings),
            }
        except Exception as exc:
            kind, msg = core.classify_api_error(exc)
            if kind != "empty":
                msg = diag.format_user_error(exc)
            return {"ok": False, "kind": kind, "message": msg, "provider_id": pid}

    def get_book_dictionary(self, item_id: str = "") -> dict:
        """Возвращает автоопределённые имена книги, пользовательский словарь и исключения."""
        custom_terms = list(self._settings.get("custom_dictionary") or [])
        auto_names: list[str] = []
        excluded_terms: list[str] = []
        item = self._items_by_id.get(item_id) if item_id else (self._items_by_id.get(self._active_id) if self._active_id else None)
        if item is not None:
            profile = _item_profile(item)
            excluded_terms = profile.normalize_excluded_terms(item.get("excluded_auto_terms"))
            item["excluded_auto_terms"] = excluded_terms
            if item.get("book_proper_nouns"):
                auto_names = list(item["book_proper_nouns"])
            else:
                try:
                    self._ensure_item_loaded(item)
                    full_xml = pv.restore_binaries_from_editor(item["editor_xml"], item["bin_map"])
                    _, _, root = pv.validate_fb2_xml(full_xml)
                    if root is not None:
                        texts = [" ".join("".join(p.itertext()).split()) for p in bc.iter_editable_paragraphs(root)]
                        profile = _item_profile(item)
                        _, auto_names = profile.vocab_terms(texts, user_terms=custom_terms)
                except Exception:
                    auto_names = []
            auto_names = profile.filter_auto_names(auto_names, excluded_terms, user_terms=custom_terms)
            item["book_proper_nouns"] = auto_names
        return {
            "ok": True,
            "auto_names": auto_names,
            "custom_terms": custom_terms,
            "excluded_auto_terms": excluded_terms,
        }

    def exclude_book_auto_term(self, term: str, item_id: str = "") -> dict:
        """Исключает автотермин книги из промпта/guard и сохраняет выбор пользователя."""
        clean = " ".join(str(term or "").split()).strip()
        if not clean:
            return {"ok": False, "message": i18n.tr("state.term_missing", self._lang())}
        item = (
            self._items_by_id.get(item_id)
            if item_id
            else (self._items_by_id.get(self._active_id) if self._active_id else None)
        )
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        custom_terms = list(self._settings.get("custom_dictionary") or [])
        current = self.get_book_dictionary(item["id"])
        auto_names = list(current.get("auto_names") or [])
        profile = _item_profile(item)
        key = profile.normalize_term_key(clean)
        existing_excluded = list(item.get("excluded_auto_terms") or [])
        canonical = next(
            (t for t in existing_excluded if profile.normalize_term_key(t) == key),
            None,
        ) or next(
            (n for n in auto_names if profile.normalize_term_key(n) == key),
            clean,
        )
        excluded = profile.normalize_excluded_terms(existing_excluded + [canonical])
        item["excluded_auto_terms"] = excluded
        filtered = profile.filter_auto_names(
            list(item.get("book_proper_nouns") or auto_names),
            excluded,
            user_terms=custom_terms,
        )
        item["book_proper_nouns"] = filtered
        if item.get("library_id"):
            try:
                self._save_item_to_library(item)
            except Exception:
                pass
        return {
            "ok": True,
            "term": canonical,
            "auto_names": filtered,
            "book_proper_nouns": list(filtered),
            "custom_terms": custom_terms,
            "excluded_auto_terms": excluded,
        }

    def save_custom_dictionary(self, terms: list[str] | None = None) -> dict:
        """Сохраняет список защищённых терминов и имён пользователя."""
        res = self.save_settings({"custom_dictionary": list(terms or [])})
        return {"ok": True, "custom_terms": list(res["settings"].get("custom_dictionary") or []), "settings": res["settings"]}

    def test_connection(
        self,
        base_url: str = "",
        api_key: str = "",
        timeout: float | None = None,
        provider_id: str = "",
        *,
        draft: bool = False,
    ) -> dict:
        pid = str(provider_id or "").strip().lower() or self._current_provider_id()
        if pid not in aip.PROVIDER_ORDER:
            pid = self._current_provider_id()

        p_cfg = dict((self._settings.get("providers") or {}).get(pid) or {})
        url = base_url if draft else base_url or p_cfg.get("base_url") or self._settings.get("base_url", "")
        eff_url = aip.normalize_provider_url(pid, url)
        eff_key = (api_key if draft or api_key else p_cfg.get("api_key") or "").strip()
        is_local = aip.get_provider_def(pid).get("is_local", False) or aip.is_local_url(eff_url)

        eff_timeout = min(float(timeout or self._settings.get("timeout", 15)), 20.0)
        engine = None
        t0 = time.perf_counter()
        cur_model = str(p_cfg.get("model") or "").strip()
        result = {"ok": False, "connected": False, "provider_id": pid, "models": [],
                  "models_meta": [], "selected_model": "", "model": cur_model}
        try:
            if aip.get_provider_def(pid).get("requires_key") and not eff_key:
                return {**result, "kind": "auth", "message": i18n.tr("state.conn_key_required", self._lang())}
            models_meta: list[dict] = []
            try:
                models_meta = aip.fetch_provider_models(pid, eff_url, eff_key, timeout=eff_timeout)
            except Exception as fetch_exc:
                # Если провайдер OpenAI-совместимый (или локальный), пробуем fallback через OpenAI SDK
                fk, _ = core.classify_api_error(fetch_exc)
                if fk == "auth":
                    raise
                if not draft and pid in ("local", "custom"):
                    engine = bc.FB2RepairEngineV2()
                    client = engine.make_client(eff_url, api_key=eff_key, timeout=eff_timeout, provider_id=pid)
                    raw_ids = engine.list_models(client)
                    models_meta = aip.sanitize_models_cache(raw_ids, is_local=is_local)
                else:
                    raise

            models = [m["id"] for m in models_meta if m.get("id")]
            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            if not models:
                conn = {
                    "connected": False,
                    "kind": "empty",
                    "message": i18n.tr("state.server_no_models_long", self._lang()),
                    "latency_ms": latency_ms,
                    "provider_id": pid,
                    "model": "",
                }
                if not draft:
                    self._connected_models = []
                    self._connection_state = conn
                return {**result, **conn}

            selected = cur_model if cur_model in models else models[0]
            if draft:
                return {
                    **result, "ok": True, "connected": True, "kind": "ok", "message": "",
                    "latency_ms": latency_ms, "models": models, "models_meta": models_meta,
                    "selected_model": selected, "model": selected,
                }
            self._settings = self._store.save({
                "active_provider": pid,
                "base_url": eff_url,
                "api_key": eff_key,
                "model": selected,
                "providers": {
                    pid: {
                        "base_url": eff_url,
                        "api_key": eff_key,
                        "model": selected,
                        "models_cache": models_meta,
                    }
                },
            })
            self._connected_models = list(models)
            pricing = self._current_pricing(pid, selected)
            self._connection_state = {
                "connected": True,
                "kind": "ok",
                "message": i18n.tr("state.conn_model_count", self._lang(), count=len(models)),
                "latency_ms": latency_ms,
                "provider_id": pid,
                "model": selected,
            }
            return {
                "ok": True,
                "provider_id": pid,
                "models": list(models),
                "models_meta": models_meta,
                "selected_model": selected,
                "active_pricing": pricing,
                "settings": dict(self._settings),
                **self._connection_state,
            }
        except Exception as exc:
            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            error = diag.classify_user_error(exc)
            reason = getattr(exc, "reason", None)
            if error["kind"] == "unknown" and isinstance(reason, OSError):
                error = diag.classify_user_error(reason)
            _log.warning("Connection test (%s): %s", error["kind"], error["tech"])
            message_key = f"state.conn_error_{error['kind']}"
            if error["kind"] == "timeout" and is_local:
                message_key = "state.conn_error_local"
            conn = {
                "connected": False,
                "kind": "auth" if error["kind"] == "auth" else "connection",
                "message": i18n.tr(message_key, self._lang()),
                "latency_ms": latency_ms,
                "provider_id": pid,
                "model": cur_model,
            }
            if not draft:
                self._connected_models = []
                self._connection_state = conn
            return {**result, **conn}
        finally:
            if engine is not None:
                engine._close_active_http_client()

    def read_clipboard_text(self) -> dict:
        """Чтение буфера обмена — нативная операция desktop bridge."""
        if self._native_bridge is not None:
            return self._native_bridge.read_clipboard_text()
        from app.desktop.bridge import NativeBridge

        return NativeBridge().read_clipboard_text()

    # -- очередь файлов и импорт --------------------------------------------

    @staticmethod
    def _edit_decision_counts(edits) -> dict:
        """Один проход по карточкам правок: total/accepted/pending/rejected."""
        edits_list = edits or []
        accepted = pending = rejected = 0
        for c in edits_list:
            d = c.get("decision") or "accepted"
            if d == "pending":
                pending += 1
            elif d == "rejected":
                rejected += 1
            else:
                accepted += 1
        return {
            "total": len(edits_list),
            "accepted": accepted,
            "pending": pending,
            "rejected": rejected,
        }

    @staticmethod
    def _bump_edits_version(item: dict) -> None:
        """Инвалидирует кэш счётчиков решений после изменения edits/решений."""
        item["_edits_version"] = int(item.get("_edits_version") or 0) + 1
        item.pop("_decision_counts_cache", None)

    @staticmethod
    def _get_decision_counts(item: dict) -> dict:
        """O(1) счётчики решений с кэшем по ссылке/длине/версии списка edits."""
        edits_list = item.get("edits") or []
        version = int(item.get("_edits_version") or 0)
        cached = item.get("_decision_counts_cache")
        if isinstance(cached, tuple) and len(cached) == 4:
            c_list, c_len, c_ver, c_counts = cached
            if c_list is edits_list and c_len == len(edits_list) and c_ver == version:
                return c_counts
        counts = WebBridge._edit_decision_counts(edits_list)
        item["_decision_counts_cache"] = (edits_list, len(edits_list), version, counts)
        return counts

    @staticmethod
    def _build_book_stats_summary(item: dict) -> dict | None:
        st = item.get("stats") or {}
        ai_u = st.get("ai_usage") or item.get("ai_usage")
        edits_list = item.get("edits") or []
        if not st and not ai_u and not edits_list and item.get("status") not in ("done", "stopped", "error"):
            return None

        used_ai = bool(st.get("used_ai") or item.get("used_ai"))
        model_id = str(st.get("ai_model_used") or item.get("model") or (ai_u or {}).get("model") or "").strip()
        pid = str(
            st.get("ai_provider_id")
            or item.get("ai_provider_id")
            or ((ai_u or {}).get("provider_id") if used_ai else "")
        ).strip().lower()
        if used_ai and pid and pid in aip.PROVIDER_ORDER:
            p_def = aip.get_provider_def(pid)
            p_label = str(p_def.get("title") or p_def.get("label") or pid)
        elif used_ai:
            p_label = pid or "ИИ"
        else:
            pid = ""
            p_label = "Без ИИ (только типографика)"

        counts = WebBridge._get_decision_counts(item)
        accepted_cnt = counts["accepted"]
        pending_cnt = counts["pending"]
        rejected_cnt = counts["rejected"]
        totals_clean = {
            k: int(st.get(k, 0) or 0)
            for k in (
                "paragraphs_fixed",
                "headings_found",
                "ocr_merged",
                "broken_links_removed",
                "empty_removed",
                "metadata_restored",
                "typography_fixed",
                "text_corrected",
            )
        }
        return {
            "book_title": str(item.get("book_title") or st.get("book_title") or item.get("name") or "Книга"),
            "book_author": str(item.get("book_author") or st.get("book_author") or ""),
            "book_author_display": lib_store.normalize_author_display(
                item.get("book_author") or st.get("book_author") or ""
            ),
            "status": str(item.get("status") or st.get("status") or ""),
            "elapsed_sec": round(float(st.get("elapsed_sec") or item.get("elapsed_sec") or 0.0), 1),
            "finished_at": float(st.get("finished_at") or item.get("finished_at") or 0.0),
            "used_ai": used_ai,
            "provider_id": pid,
            "provider_label": p_label,
            "model": model_id,
            "proofread_mode": str(st.get("proofread_mode") or item.get("proofread_mode") or ""),
            "fast_no_think": bool(st.get("fast_no_think", item.get("fast_no_think", True))),
            "save_mode": str(st.get("save_mode") or item.get("save_mode") or ""),
            "ai_usage": dict(ai_u) if isinstance(ai_u, dict) else None,
            "totals": totals_clean,
            "edits_total": len(edits_list),
            "accepted_count": accepted_cnt,
            "pending_count": pending_cnt,
            "rejected_count": rejected_cnt,
        }

    @staticmethod
    def _normalize_pct_value(value) -> int | None:
        """Приводит процент к целому 0..100 (None для пустых/невалидных значений)."""
        if value is None or isinstance(value, bool):
            return None
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        if num != num:  # NaN
            return None
        return max(0, min(100, int(round(num))))

    def _shutdown_bg_pool(self) -> None:
        pool = getattr(self, "_bg_meta_pool", None)
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    @staticmethod
    def _checkpoint_info_cached(it: dict) -> dict | None:
        """Кэширует get_proofread_checkpoint_info по пути/статусу/времени (TTL)."""
        raw_path = str((it or {}).get("path") or "")
        if not raw_path:
            return None
        try:
            st = os.stat(raw_path)
            file_sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            file_sig = (0, 0)
        sig = (
            raw_path,
            file_sig,
            str(it.get("status") or ""),
            str(it.get("pipeline_mode") or ""),
            it.get("language_profile"),
            it.get("overall_pct"),
            it.get("last_pct"),
            it.get("resume_pct"),
            int(time.monotonic() / _CKPT_CACHE_TTL_SEC),
        )
        cached = it.get("_ckpt_cache")
        if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == sig:
            return cached[1]
        try:
            known_sha = str(it.get("source_sha256") or it.get("native_sha256") or "").strip() or None
            pm = str(it.get("pipeline_mode") or "").strip() or None
            info = bc.get_proofread_checkpoint_info(
                Path(raw_path), source_sha256=known_sha, pipeline_mode=pm
            )
        except Exception:
            info = None
        if info and it.get("language_profile") and info.get("language_profile", "ru") != it["language_profile"]:
            info = None
        it["_ckpt_cache"] = (sig, info)
        return info

    @staticmethod
    def _invalidate_checkpoint_cache(it: dict | None) -> None:
        if isinstance(it, dict):
            it.pop("_ckpt_cache", None)

    @staticmethod
    def _unified_item_pct(it: dict, ckpt_info: dict | None = None) -> int:
        """Единый процент книги: сохранённый в чекпоинте overall_pct/pct,
        иначе overall_pct/last_pct самого элемента (без пересчёта по порциям)."""
        # Книга в работе: живой процент важнее чекпоинта. Чекпоинт может остаться от
        # прошлого прогона (например, 100%) и не обновиться до первой порции.
        if isinstance(it, dict) and it.get("status") == "running":
            for key in ("overall_pct", "last_pct"):
                live = WebBridge._normalize_pct_value(it.get(key))
                if live is not None:
                    return live
        if not isinstance(ckpt_info, dict):
            ckpt_info = WebBridge._checkpoint_info_cached(it if isinstance(it, dict) else {})
        if isinstance(ckpt_info, dict):
            for key in ("pct", "overall_pct"):
                pct = WebBridge._normalize_pct_value(ckpt_info.get(key))
                if pct is not None:
                    return pct
        item = it if isinstance(it, dict) else {}
        for key in ("overall_pct", "last_pct"):
            pct = WebBridge._normalize_pct_value(item.get(key))
            if pct is not None:
                return pct
        return 0

    def _serialize_item(self, it: dict) -> dict:
        # Обработанная книга — режим, в котором она собрана; ещё не запущенная — тот, что будет.
        mode = (
            fmt_registry.normalize_pipeline_mode(it.get("pipeline_mode"))
            if it.get("pipeline_mode") and it.get("status") != "pending"
            else self._item_pipeline_mode(it, for_run=True)
        )
        return self._serialize_queue_item(
            it,
            in_current_run=self._is_item_in_current_run(str(it.get("id") or "")),
            lang=self._lang(),
            pipeline_mode=mode,
        )

    def _serialize_queue(self, items: list[dict] | None = None) -> list[dict]:
        with self._queue_lock:
            snap = list(self._queue if items is None else items)
        return [self._serialize_item(it) for it in snap]

    @staticmethod
    def _can_retry_save(it: dict) -> bool:
        if it.get("status") != "error":
            return False
        st = it.get("stats") or {}
        if not (it.get("export_failed") or st.get("export_failed")):
            return False
        work_s = str(it.get("work_path") or st.get("work_path") or "")
        if not work_s:
            return False
        work_p = Path(work_s)
        return work_p.is_file() or fmt_output.draft_projection_path(work_p).is_file()

    @staticmethod
    def _serialize_queue_item(
        it: dict, *, in_current_run: bool = False, lang: str = "ru", pipeline_mode: str = "",
    ) -> dict:
        st = it.get("stats") or {}
        edits_list = it.get("edits") or []
        edits_total = len(edits_list) if edits_list else (
            st.get("paragraphs_fixed", 0)
            + st.get("headings_found", 0)
            + st.get("ocr_merged", 0)
            + st.get("broken_links_removed", 0)
            + st.get("metadata_restored", 0)
            + st.get("text_corrected", 0)
            + st.get("typography_fixed", 0)
        )
        pending_rev = WebBridge._get_decision_counts(it)["pending"]
        ckpt_info = WebBridge._checkpoint_info_cached(it)
        ckpt_pct = WebBridge._normalize_pct_value(ckpt_info.get("pct")) if ckpt_info else None
        item_pct = WebBridge._unified_item_pct(it, ckpt_info)
        has_pct_source = (
            ckpt_info is not None
            or ckpt_pct is not None
            or it.get("last_pct") is not None
            or it.get("overall_pct") is not None
        )
        ai_usage = st.get("ai_usage") or it.get("ai_usage")
        # used_ai задаётся по завершении книги (см. run_processing); до этого — None.
        raw_used_ai = it.get("used_ai")
        used_ai_val = bool(raw_used_ai) if isinstance(raw_used_ai, bool) else None
        ai_outcome = WebBridge._item_ai_outcome(it)
        return {
            "id": it["id"],
            "name": it["name"],
            "path": it["path"],
            "ext": it["ext"],
            # Выбор формата для этой книги ("" — как в настройках) и формат уже готового файла.
            **_language_fields(it),
            "output_format": str(it.get("output_format") or ""),
            "out_format": str(it.get("out_format") or ""),
            # Режим обработки: native_epub — EPUB → EPUB без пересборки, fb2_pipeline — через FB2.
            "pipeline_mode": fmt_registry.normalize_pipeline_mode(pipeline_mode or it.get("pipeline_mode")),
            "can_retry_save": WebBridge._can_retry_save(it),
            "size_bytes": int(it.get("size_bytes", 0)),
            "has_checkpoint": ckpt_info is not None,
            "checkpoint_pct": item_pct if has_pct_source else None,
            "item_pct": item_pct,
            "progress_pct": item_pct,
            "checkpoint_completed": int(ckpt_info.get("completed_batches") or 0) if ckpt_info else 0,
            "checkpoint_total": int(ckpt_info.get("total_batches") or 0) if ckpt_info else 0,
            "checkpoint_text": str(ckpt_info.get("text") or "") if ckpt_info else "",
            "pending_review_count": pending_rev,
            # Черновик / финализация (кнопка «Сохранить все готовые» считает книги по ним).
            "unsaved": bool(it.get("_unsaved")),
            "finalized": bool(it.get("finalized")),
            "resumed": bool(it.get("resumed")),
            "completed_stages": list(it.get("completed_stages") or []),
            "stage_states": dict(it.get("stage_states") or {}),
            "enabled_stages": list(it.get("enabled_stages") or []),
            "resume_pct": it.get("resume_pct"),
            "current_batch": it.get("current_batch"),
            "cover_url": it.get("cover_url") or "",
            "book_title": it.get("book_title") or "",
            "book_author": it.get("book_author") or "",
            "book_author_display": lib_store.normalize_author_display(it.get("book_author")),
            "status": it["status"],
            "status_label": msg_catalog.status_label(it.get("status", "pending"), lang=lang),
            "stage_detail": it["stage_detail"],
            "encoding": it["encoding"],
            "in_current_run": bool(in_current_run),
            "edits_total": edits_total,
            "ai_usage": dict(ai_usage) if isinstance(ai_usage, dict) else None,
            "used_ai": used_ai_val,
            "ai_outcome": ai_outcome,
            "retry_queued": bool(it.get("_retry_queued")),
            "can_retry_ai": bool(ai_outcome and ai_outcome.get("can_retry_ai") and it.get("status") == "done"),
            # Ожидание лимита провайдера: {"sec", "until_ts" (epoch, с), "kind"} либо None.
            "rate_limit_wait": it.get("rate_limit_wait") if it.get("status") == "running" else None,
            "suggest_model_switch": it.get("_suggest_model_switch") if ai_outcome and ai_outcome.get("can_retry_ai") else None,
            "run_stats": WebBridge._build_book_stats_summary(it),
            "stats": st if st else None,
        }

    @staticmethod
    def _edit_stable_key(rec: dict) -> tuple:
        """Стабильный ключ дедупликации правки (синхронизирован с engine._edit_key_from_payload)."""
        kind = str(rec.get("kind") or "")
        p_idx = rec.get("p_idx")
        if p_idx is not None:
            try:
                p_norm: object = int(p_idx)
            except (TypeError, ValueError):
                p_norm = str(p_idx)
            span_b = rec.get("span_before")
            span_a = rec.get("span_after")
            if span_b in (None, ""):
                span_b = rec.get("before") or ""
            if span_a in (None, ""):
                span_a = rec.get("after") or ""
            return (
                kind,
                "p",
                p_norm,
                str(span_b or "")[:240],
                str(span_a or "")[:240],
            )
        return (
            kind,
            "g",
            str(rec.get("chapter") or "")[:120],
            str(rec.get("before") or "")[:240],
            str(rec.get("after") or "")[:240],
            str(rec.get("search_text") or "")[:120],
        )

    @staticmethod
    def _make_edit_card(ev: dict, card_id: str, *, lang: str = "ru") -> dict:
        """Собирает карточку правки из payload события edit/чекпоинта."""
        conf = str(ev.get("confidence") or "confident")
        def_dec = ev.get("decision") or ("pending" if conf == "review" else "accepted")
        card = {
            "id": card_id,
            "kind": ev.get("kind", "edit"),
            "category": ev.get("category") or ev.get("kind", "edit"),
            "confidence": conf,
            "decision": def_dec,
            "reason": ev.get("reason") or ev.get("summary", ""),
            "summary": ev.get("summary") or ev.get("reason", ""),
            "group_key": ev.get("group_key") or "",
            "group_label": ev.get("group_label") or "",
            "before": ev.get("before", ""),
            "after": ev.get("after", ""),
            "span_before": ev.get("span_before", ""),
            "span_after": ev.get("span_after", ""),
            "before_html": ev.get("before_html", ""),
            "after_html": ev.get("after_html", ""),
            "sentence_before": ev.get("sentence_before", ""),
            "sentence_after": ev.get("sentence_after", ""),
            "sentence_before_html": ev.get("sentence_before_html", ""),
            "sentence_after_html": ev.get("sentence_after_html", ""),
            "search_text": ev.get("search_text", ""),
            "chapter": ev.get("chapter") or i18n.tr("state.chapter_general", lang),
            "p_idx": ev.get("p_idx"),
            "context_before": ev.get("context_before", ""),
            "context_after": ev.get("context_after", ""),
            "revertible": bool(ev.get("revertible", False)),
            "extra": dict(ev.get("extra") or {}) if isinstance(ev.get("extra"), dict) else {},
        }
        if ev.get("native_ref"):
            card["native_ref"] = str(ev["native_ref"])
        if ev.get("native_merged_refs"):
            card["native_merged_refs"] = [str(r) for r in ev["native_merged_refs"] if r]
        return card

    @staticmethod
    def _normalize_batch_event(ev: dict, item_id: str, lang: str = "ru") -> dict:
        """Нормализует events batch/batch_done, добавляя единые items_* и сохраняя алиасы."""
        out = dict(ev)
        out["item_id"] = item_id
        stage_id = str(ev.get("stage_id") or "")
        clean_lang = i18n.normalize_lang(lang)
        unit_map = (
            {"proofread": "paras", "ocr": "pairs", "headings": "candidates"}
            if clean_lang == "en"
            else {"proofread": "абз.", "ocr": "пар", "headings": "кандидатов"}
        )
        out["item_unit"] = str(ev.get("item_unit") or unit_map.get(stage_id, unit_map["proofread"]))
        paragraphs_done = ev.get("paragraphs_done")
        paragraphs_in_batch = ev.get("paragraphs_in_batch")
        paragraphs_total = ev.get("paragraphs_total")
        items_done = ev.get("items_done")
        if items_done is None:
            items_done = paragraphs_done
        items_in_batch = ev.get("items_in_batch")
        if items_in_batch is None:
            items_in_batch = paragraphs_in_batch
        items_total = ev.get("items_total")
        if items_total is None:
            items_total = paragraphs_total
        out["items_done"] = items_done
        out["items_in_batch"] = items_in_batch
        out["items_total"] = items_total
        scope_label = str(ev.get("scope_label") or ev.get("chapter") or "Вся книга")
        out["scope_label"] = scope_label
        if stage_id == "proofread" or any(
            k in ev for k in ("paragraphs_done", "paragraphs_in_batch", "paragraphs_total")
        ):
            # Сохраняем прежние имена полей как алиасы для вычитки/старого фронтенда.
            if "paragraphs_done" not in ev and items_done is not None:
                out["paragraphs_done"] = items_done
            if "paragraphs_in_batch" not in ev and items_in_batch is not None:
                out["paragraphs_in_batch"] = items_in_batch
            if "paragraphs_total" not in ev and items_total is not None:
                out["paragraphs_total"] = items_total
            if not ev.get("chapter"):
                out["chapter"] = scope_label
        return out

    @staticmethod
    def _normalize_resume_event(ev: dict) -> dict:
        """Нормализует событие resume_info / stats['resume'] в единый формат."""
        if not isinstance(ev, dict):
            return {}

        def _to_int(value, default: int = 0) -> int:
            try:
                return int(value)
            except (TypeError, ValueError):
                return default

        stages = [str(s) for s in (ev.get("completed_stages") or []) if str(s)]
        try:
            pct_val = float(ev.get("pct") or 0.0)
        except (TypeError, ValueError):
            pct_val = 0.0
        usage = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
        raw_edits = ev.get("edits")
        if not isinstance(raw_edits, list) or not raw_edits:
            raw_edits = ev.get("offline_edits")
        edits = (
            [dict(r) for r in raw_edits if isinstance(r, dict)]
            if isinstance(raw_edits, list)
            else []
        )
        cur_batch = ev.get("current_batch")
        if cur_batch is None:
            cur_batch = ev.get("batch_index")
        cost = ev.get("cost_usd")
        if cost is None:
            cost = usage.get("cost_usd")
        return {
            "resumed": bool(ev.get("resumed", True)),
            "completed_stages": stages,
            "enabled_stages": [str(s) for s in (ev.get("enabled_stages") or []) if str(s)],
            "pct": round(pct_val, 1),
            "completed_batches": _to_int(ev.get("completed_batches")),
            "total_batches": _to_int(ev.get("total_batches")),
            "current_batch": cur_batch,
            "batch_index": cur_batch,
            "chunk_index": _to_int(ev.get("chunk_index")),
            "offline_edits": edits,
            "edits": edits,
            "auto_dictionary": list(ev.get("auto_dictionary") or []),
            "usage": dict(usage),
            "cost_usd": cost,
            "source_sha256": str(ev.get("source_sha256") or ""),
            "preprocess_fingerprint": str(ev.get("preprocess_fingerprint") or ""),
            "snapshot_path": str(ev.get("snapshot_path") or ""),
        }

    @staticmethod
    def _make_progress_event(
        it: dict,
        frac: float,
        elapsed_sec: int,
        eta_sec,
        eta_text: str,
        *,
        active_run_ids: list[str] | None = None,
        run_frac: float | None = None,
    ) -> dict:
        """Собирает событие progress; в первое после Resume добавляет resume-поля.

        ``frac``/``pct``/``pct_exact`` — прогресс ИМЕННО этой книги; общий прогресс
        запуска (все книги очереди) идёт отдельно в ``run_frac``/``run_pct``.
        """
        ai_usage = it.get("ai_usage")
        if not isinstance(ai_usage, dict):
            st = it.get("stats")
            if isinstance(st, dict) and isinstance(st.get("ai_usage"), dict):
                ai_usage = st.get("ai_usage")
        ev = {
            "type": "progress",
            "item_id": str(it.get("id") or ""),
            "frac": frac,
            "pct": int(round(frac * 100)),
            "pct_exact": round(frac * 100.0, 1),
            "elapsed_sec": elapsed_sec,
            "eta_sec": eta_sec,
            "eta_text": eta_text,
            "ai_usage": dict(ai_usage) if isinstance(ai_usage, dict) else None,
            "active_run_ids": list(active_run_ids or []),
        }
        if run_frac is not None:
            ev["run_frac"] = run_frac
            ev["run_pct"] = int(round(run_frac * 100))
            ev["run_pct_exact"] = round(run_frac * 100.0, 1)
        wait = it.get("rate_limit_wait")
        if isinstance(wait, dict) and float(wait.get("until_ts") or 0) > time.time():
            # Вместо «замороженного» процента UI показывает секунды до продолжения.
            ev["rate_limit_wait"] = True
            ev["wait_sec"] = round(max(0.0, float(wait["until_ts"]) - time.time()), 1)
            ev["wait_until_ts"] = float(wait["until_ts"])
            ev["wait_kind"] = str(wait.get("kind") or "rate_limit")
        else:
            ev["rate_limit_wait"] = False
            ev["wait_sec"] = 0
        batch_progress = it.get("_batch_progress")
        if isinstance(batch_progress, dict):
            ev.update(batch_progress)
        pending = it.pop("_pending_resume_fields", None)
        if isinstance(pending, dict) and pending:
            ev.update(pending)
        return ev

    @staticmethod
    def _extract_light_meta_and_thumb(item: dict, root) -> None:
        if root is None:
            return
        try:
            meta = pv.extract_metadata(root)
            passport = fb2_meta.read_title_info(root)
            item["book_title"] = meta.get("title") or passport["title"] or ""
            author = (
                " ".join(
                    p for p in (meta.get("first_name"), meta.get("middle_name"), meta.get("last_name")) if p
                ).strip()
                or passport["author"]
            )
            item["book_author"] = str(item.get("_alias_author_target") or author)
            item["book_series"] = passport["series"]
            item["book_series_no"] = passport["series_no"]
            if item.get("language") in (None, "", "und", "auto"):
                language = root.findtext("./{*}description/{*}title-info/{*}lang", "").strip()
                if language.lower() in ("", "und", "auto"):
                    from itertools import islice
                    sample = " ".join("".join(p.itertext()) for p in islice(bc.iter_editable_paragraphs(root), 40))
                    language = detect_language(sample) if sample.strip() else ""
                item.update(_language_fields({"language": language, "language_override": item.get("language_override")}))
            if not item.get("cover_url"):
                raw_url = bc.extract_cover_data_url(root)
                if raw_url and "," in raw_url:
                    hdr, b64_s = raw_url.split(",", 1)
                    try:
                        img_b = base64.b64decode(b64_s)
                        with Image.open(io.BytesIO(img_b)) as im:
                            im = im.convert("RGB")
                            im.thumbnail((120, 170))
                            buf = io.BytesIO()
                            im.save(buf, format="JPEG", quality=82)
                            thumb_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                            item["cover_url"] = f"data:image/jpeg;base64,{thumb_b64}"
                    except Exception:
                        item["cover_url"] = raw_url
        except Exception:
            pass

    @staticmethod
    def _make_cover_thumb_from_bytes(img_bytes: bytes) -> str:
        if not img_bytes:
            return ""
        try:
            with Image.open(io.BytesIO(img_bytes)) as im:
                im = im.convert("RGB")
                im.thumbnail((120, 170))
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=82)
                thumb_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                return f"data:image/jpeg;base64,{thumb_b64}"
        except Exception:
            return ""

    @staticmethod
    def _probe_fb2_bytes(head: bytes, stem: str = "") -> dict:
        if not head:
            return {"book_title": "", "book_author": "", "encoding": "utf-8"}
        enc = "utf-8"
        if head.startswith(b"\xff\xfe") or head.startswith(b"\xfe\xff"):
            enc = "utf-16"
        elif head.startswith(b"\xef\xbb\xbf"):
            enc = "utf-8-sig"
        else:
            m = re.match(rb'\s*<\?xml[^>]*encoding\s*=\s*["\']([\w.\-]+)["\']', head[:512], re.I)
            if m:
                enc = m.group(1).decode("ascii", "ignore") or "utf-8"
        try:
            text = head.decode(enc, errors="replace")
        except LookupError:
            enc = "utf-8"
            text = head.decode("utf-8", errors="replace")
        end_idx = text.find("</title-info>")
        if end_idx < 0:
            end_idx = text.find("</description>")
        if end_idx < 0:
            end_idx = text.find("<body")
        snippet = text[:end_idx + 20] if end_idx > 0 else text
        title = ""
        author = ""
        m_ti = re.search(r"<title-info\b[^>]*>(.*?)(?:</title-info>|$)", snippet, re.S | re.I)
        ti_src = m_ti.group(1) if m_ti else snippet
        m_bt = re.search(r"<book-title\b[^>]*>(.*?)</book-title>", ti_src, re.S | re.I)
        if m_bt:
            title = _html.unescape(" ".join(re.sub(r"<[^>]+>", " ", m_bt.group(1)).split()))
        m_au = re.search(r"<author\b[^>]*>(.*?)</author>", ti_src, re.S | re.I)
        if m_au:
            au_s = m_au.group(1)
            fn = re.search(r"<first-name\b[^>]*>(.*?)</first-name>", au_s, re.S | re.I)
            ln = re.search(r"<last-name\b[^>]*>(.*?)</last-name>", au_s, re.S | re.I)
            nn = re.search(r"<nickname\b[^>]*>(.*?)</nickname>", au_s, re.S | re.I)
            fn_t = _html.unescape(" ".join(re.sub(r"<[^>]+>", "", fn.group(1)).split())) if fn else ""
            ln_t = _html.unescape(" ".join(re.sub(r"<[^>]+>", "", ln.group(1)).split())) if ln else ""
            nn_t = _html.unescape(" ".join(re.sub(r"<[^>]+>", "", nn.group(1)).split())) if nn else ""
            author = " ".join(p for p in (fn_t, ln_t) if p).strip() or nn_t
        tag = re.search(r"<lang\b[^>]*>([^<]+)</lang>", ti_src, re.I)
        language = tag[1].strip() if tag else ""
        if language.lower() in ("", "und", "auto"):
            sample = " ".join(re.findall(r"<p\b[^>]*>([^<]+)", text[:16384], re.I))
            language = detect_language(sample) if sample.strip() else ""
        seq = re.search(r"<sequence\b([^>]*)>", ti_src, re.I)
        attrs = dict(re.findall(r"""\b(name|number)\s*=\s*["']([^"']*)["']""", seq[1])) if seq else {}
        return {
            "language": language,
            "book_title": title or stem,
            "book_author": author,
            "book_series": _html.unescape(attrs.get("name", "")).strip(),
            "book_series_no": maudit.series_number(attrs.get("number", "")),
            "encoding": enc.replace("utf-8-sig", "utf-8"),
        }

    def _probe_book_light(self, path: Path, ext_kind: str) -> tuple[dict, Exception | None]:
        """Быстрый разбор заголовка книги без полного чтения глав/токенизации."""
        from app.core.formats._staging import win_long_path

        lp = win_long_path(path)
        stem = path.stem[:-4] if path.name.lower().endswith(".fb2.zip") else path.stem
        lang = self._lang()
        try:
            if ext_kind == "fb2":
                with open(lp, "rb") as fh:
                    head = fh.read(65536)
                info = self._probe_fb2_bytes(head, stem=stem)
                info["has_cover_hint"] = b"<binary" in head or b"<coverpage" in head
                return info, None
            if ext_kind == "fb2_zip":
                from app.core.formats.epub_native.archive import check_archive_size
                with zipfile.ZipFile(lp, "r") as zf:
                    check_archive_size(zf)
                    fb2_name = next((n for n in zf.namelist() if n.lower().endswith(".fb2")), "")
                    if not fb2_name:
                        return {"book_title": stem, "book_author": "", "encoding": "utf-8"}, None
                    with zf.open(fb2_name, "r") as mf:
                        head = mf.read(65536)
                info = self._probe_fb2_bytes(head, stem=stem)
                info["has_cover_hint"] = True
                return info, None
            if ext_kind == "epub":
                from contextlib import ExitStack
                from app.core.formats._staging import book_file_lock
                from app.core.formats.epub_native.archive import (
                    EpubArchive,
                    _names_are_unflagged_utf8,
                    check_archive_size,
                )
                from app.core.formats.epub_native.opf import parse_opf
                with book_file_lock(path), ExitStack() as stack:
                    zf = stack.enter_context(zipfile.ZipFile(lp, "r"))
                    if _names_are_unflagged_utf8(zf):
                        zf.close()
                        zf = stack.enter_context(zipfile.ZipFile(lp, "r", metadata_encoding="utf-8"))
                    check_archive_size(zf)
                    arch = EpubArchive(path, zf, "")
                    dup = next((i for i in arch.issues if i.code == "duplicate_member"), None)
                    if dup is not None:
                        from app.core.formats.epub_native.errors import ERROR, ImportIssue, NativeEpubError
                        raise NativeEpubError(ImportIssue("duplicate_member", ERROR, dup.member))
                    arch._check_drm()
                    opf = parse_opf(arch)
                from app.core.formats.epub_native.projection import opf_meta_view
                meta_view = opf_meta_view(opf, fallback_title=stem)
                title = (opf.metadata.title or "").strip() or stem
                author = meta_view["authors"][0] if meta_view["authors"] else ""
                native_on = self._native_epub_enabled()
                enc_label = i18n.tr("epub.native.label", lang) if native_on else "UTF-8 (EPUB)"
                return {
                    "book_title": title,
                    "book_author": author,
                    "language": opf.metadata.language,
                    "book_series": opf.metadata.series,
                    "book_series_no": maudit.series_number(opf.metadata.series_index),
                    "encoding": enc_label,
                    "cover_member": opf.cover_member or "",
                }, None
        except Exception as exc:
            return {"book_title": stem, "book_author": "", "encoding": "—"}, exc
        return {"book_title": stem, "book_author": "", "encoding": "—"}, None

    def _extract_cover_thumb_bg(self, item_id: str, path: Path, ext_kind: str, cover_member: str = "") -> None:
        """Фоновая загрузка обложки без полного разбора книги и без воскрешения удалённых."""
        with self._queue_lock:
            it_cur = self._items_by_id.get(item_id)
            if it_cur is None or it_cur.get("cover_url"):
                return
        thumb_url = ""
        try:
            if ext_kind == "epub" and cover_member:
                from contextlib import ExitStack
                from app.core.formats._staging import book_file_lock, win_long_path
                from app.core.formats.epub_native.archive import _names_are_unflagged_utf8, check_archive_size
                lp_cover = win_long_path(path)
                with book_file_lock(path), ExitStack() as stack:
                    zf = stack.enter_context(zipfile.ZipFile(lp_cover, "r"))
                    if _names_are_unflagged_utf8(zf):
                        zf.close()
                        zf = stack.enter_context(zipfile.ZipFile(lp_cover, "r", metadata_encoding="utf-8"))
                    check_archive_size(zf)
                    cover = zf.read(cover_member) if cover_member in zf.namelist() else b""
                if cover:
                    thumb_url = self._make_cover_thumb_from_bytes(cover)
            elif ext_kind in ("fb2", "fb2_zip"):
                raw = b""
                if ext_kind == "fb2":
                    if path.stat().st_size <= 25 * 1024 * 1024:
                        raw = path.read_bytes()
                else:
                    from app.core.formats.epub_native.archive import check_archive_size
                    with zipfile.ZipFile(path, "r") as zf:
                        check_archive_size(zf)
                        fb2_name = next((n for n in zf.namelist() if n.lower().endswith(".fb2")), "")
                        if fb2_name and zf.getinfo(fb2_name).file_size <= 25 * 1024 * 1024:
                            raw = zf.read(fb2_name)
                if raw:
                    _, _, root = pv.validate_fb2_xml(raw)
                    if root is not None:
                        raw_url = bc.extract_cover_data_url(root)
                        if raw_url and "," in raw_url:
                            _, b64_s = raw_url.split(",", 1)
                            thumb_url = self._make_cover_thumb_from_bytes(base64.b64decode(b64_s)) or raw_url
        except Exception:
            thumb_url = ""
        if not thumb_url:
            return
        with self._queue_lock:
            it = self._items_by_id.get(item_id)
            if it is None or it.get("cover_url"):
                return
            it["cover_url"] = thumb_url
            payload = {
                "type": "queue_item_meta",
                "item_id": item_id,
                "cover_url": thumb_url,
                "book_title": it.get("book_title") or "",
                "book_author": it.get("book_author") or "",
                "book_author_display": lib_store.normalize_author_display(it.get("book_author")),
            }
        self._push_event(payload)

    def _ensure_item_loaded(self, item: dict) -> None:
        if item["current_full_xml"]:
            return
        path = Path(item["path"])
        if path.suffix.lower() == ".epub" and self._item_pipeline_mode(item, for_run=True) == fmt_registry.PIPELINE_NATIVE_EPUB:
            from app.core.formats.epub_native import NativeEpubDocument, NativeEpubError

            try:
                doc = NativeEpubDocument.load(path)
                full_xml = doc.projection_xml()
                item["native_sha256"] = doc.sha256
                item["pipeline_mode"] = fmt_registry.PIPELINE_NATIVE_EPUB
                enc = i18n.tr("epub.native.label", self._lang())
            except NativeEpubError as exc:
                if exc.code in ("not_zip", "drm", "too_big"):
                    raise
                full_xml, enc = FB2Document.load(path).xml_with_encoding()
        else:
            full_xml, enc = FB2Document.load(path).xml_with_encoding()
        item["encoding"] = enc
        item["original_full_xml"] = full_xml
        item["current_full_xml"] = full_xml
        item.pop("_orig_root_cache", None)
        stripped, bin_map = pv.strip_binaries_for_editor(full_xml)
        item["baseline_editor_xml"] = stripped
        item["editor_xml"] = stripped
        item["bin_map"] = bin_map
        _, _, root = pv.validate_fb2_xml(full_xml)
        self._extract_light_meta_and_thumb(item, root)

    def _get_orig_root(self, item: dict, fallback_root=None):
        cached = item.get("_orig_root_cache")
        if cached is not None:
            return cached
        src_xml = item.get("original_full_xml") or item.get("baseline_editor_xml") or ""
        if not src_xml:
            return fallback_root
        _, _, o_root = pv.validate_fb2_xml(src_xml)
        if o_root is not None:
            item["_orig_root_cache"] = o_root
            return o_root
        return fallback_root

    def _build_preview_payload(self, item: dict, *, live_light: bool = False) -> dict:
        self._materialize_pending_xml_decisions(item)
        self._ensure_item_loaded(item)
        full_xml = pv.restore_binaries_from_editor(item["editor_xml"], item["bin_map"])
        ok, msg, root = pv.validate_fb2_xml(full_xml)
        # Бейдж «XML валиден» не должен противоречить итогу проверки структуры FB2 (XSD).
        _stats = item.get("stats") if isinstance(item.get("stats"), dict) else {}
        if ok and (
            (_stats.get("xsd_valid") is False and _stats.get("xsd_errors"))
            or (item.get("status") == "error" and _stats.get("invalid_path"))
        ):
            ok = False
            msg = i18n.tr("state.xml_invalid", self._lang())
        meta = pv.extract_metadata(root)
        self._extract_light_meta_and_thumb(item, root)
        reader_html = bc.render_fb2_html(root)
        orig_root = self._get_orig_root(item, fallback_root=root)
        compare = bc.build_book_compare_html(orig_root, root, live_light=live_light)
        diff_lines, diff_add, diff_del = pv.build_unified_diff(
            item["baseline_editor_xml"],
            item["editor_xml"],
            item["name"],
        )
        structure = bc.FB2RepairEngineV2.build_structure(root) if root is not None else []
        pending_rev = sum(1 for c in item["edits"] if c.get("decision") == "pending")
        decision_counts = self._get_decision_counts(item)
        item_pct = WebBridge._unified_item_pct(item)
        target_s = str(item.get("save_target") or "")
        target_exists = bool(target_s and not self._is_app_service_path(target_s) and Path(target_s).is_file())
        finalized = self._item_finalized(item, file_saved=target_exists)
        unsaved = bool(item.get("_unsaved"))
        passport = self._item_passport(item, root)
        return {
            "ok": True,
            "id": item["id"],
            "name": item["name"],
            "path": item["path"],
            "ext": item["ext"],
            "cover_url": item.get("cover_url") or "",
            "book_title": item.get("book_title") or meta.get("title") or "",
            "book_author": item.get("book_author") or "",
            "book_author_display": lib_store.normalize_author_display(item.get("book_author")),
            "book_proper_nouns": list(item.get("book_proper_nouns") or []),
            "excluded_auto_terms": list(item.get("excluded_auto_terms") or []),
            "pending_review_count": pending_rev,
            "decision_counts": decision_counts,
            "unsaved": unsaved,
            # «Сохранено ✓» — книга финализирована, итоговый файл на месте, правок после нет.
            "saved_current": bool(finalized and target_exists and not unsaved),
            "finalized": finalized,
            "is_draft": bool(item.get("status") == "done" and not finalized),
            "passport": passport,
            "status": item["status"],
            "status_label": item["status_label"],
            "stage_detail": item["stage_detail"],
            "encoding": item["encoding"],
            "resumed": bool(item.get("resumed")),
            "completed_stages": list(item.get("completed_stages") or []),
            "stage_states": dict(item.get("stage_states") or {}),
            "enabled_stages": list(item.get("enabled_stages") or []),
            "resume_pct": item.get("resume_pct"),
            "checkpoint_pct": item_pct,
            "item_pct": item_pct,
            "progress_pct": item_pct,
            "save_target": item["save_target"],
            "out_format": str(item.get("out_format") or ""),
            "can_retry_save": self._can_retry_save(item),
            "editor_xml": item["editor_xml"],
            "reader_html": reader_html,
            "compare_html": compare["html"],
            "compare_changed": compare["changed_count"],
            "compare_is_light": compare["is_light"],
            "metadata": meta,
            "validation": {"ok": ok, "message": msg},
            "diff_lines": diff_lines,
            "diff_added": diff_add,
            "diff_removed": diff_del,
            "structure": structure,
            "edits": list(item["edits"]),
            "stats": item["stats"],
            "run_stats": self._build_book_stats_summary(item),
            "logs": list(item["logs"][-MAX_LOG_ENTRIES:]),
            "log_entries": list(item.get("log_entries", [])[-MAX_LOG_ENTRIES:]),
        }

    def _item_passport(self, item: dict, root) -> dict:
        """Плашка паспорта в шапке ревью: «Автор · Название · Серия · Формат» (по XML книги)."""
        try:
            info = fb2_meta.read_title_info(root) if root is not None else {}
        except Exception:
            info = {}
        author = str(info.get("author") or item.get("book_author") or "").strip()
        if mfix.blank_author(author):
            author = ""
        try:
            fmt = self._item_output_format(item, for_run=item.get("status") == "pending")
        except Exception:
            fmt = fmt_registry.FB2
        return {
            "title": str(info.get("title") or item.get("book_title") or "").strip(),
            "author": author,
            "series": str(info.get("series") or "").strip(),
            "series_no": info.get("series_no"),
            "format": fmt,
            **_language_fields(item),
            "format_label": fmt_registry.output_label(fmt),
            "verified": bool(item.get("metadata_verified")),
        }

    def add_paths(
        self,
        paths: list[str],
        *,
        source: str = "",
        batch_id: str = "",
        precomputed_hashes: dict[str, str] | None = None,
        _already_started: bool = False,
    ) -> dict:
        imp_batch_id = str(batch_id or f"imp_{uuid.uuid4().hex[:10]}")
        raw_input_list = list(paths or [])
        if not _already_started:
            has_dirs = source in ("drop", "folder") and any(
                self._safe_is_dir(p) for p in raw_input_list[:16]
            )
            self._push_event({
                "type": "import_start",
                "batch_id": imp_batch_id,
                "source": source or "files",
                "phase": "scanning" if has_dirs else "importing",
                "total": None if has_dirs else len(raw_input_list),
            })

        added_ids: list[str] = []
        skipped_items: list[dict] = []
        rejected_items: list[dict] = []
        errors: list[dict] = []
        warnings: list[dict] = []
        rejected_names: list[str] = []
        skipped_count = 0
        hash_map = dict(precomputed_hashes or {})

        # Снимок библиотеки для дедупликации по source_path/хэшу.
        lib_paths: set[str] = set()
        lib_hashes: set[str] = set()
        try:
            for entry in self._library.list_entries():
                sp = str(entry.get("source_path") or "")
                if sp:
                    try:
                        lib_paths.add(os.path.normcase(str(Path(sp).resolve())))
                    except OSError:
                        lib_paths.add(os.path.normcase(sp))
                sh = str(entry.get("source_sha256") or "").strip().lower()
                if sh:
                    lib_hashes.add(sh)
        except Exception as exc:
            warnings.append(make_import_issue(
                "warning", "", "", "library_index_unavailable",
                f"Не удалось прочитать индекс библиотеки: {exc}", stage="dedup",
            ))

        # Каталоги разворачиваем только для drop/folder; иначе это rejected is_directory.
        work_paths: list[str] = []
        for raw_p in raw_input_list:
            raw_s = str(raw_p)
            is_dir = self._safe_is_dir(raw_s)
            if is_dir and source in ("drop", "folder"):
                sub_found, sub_issues = self._scan_folder_paths(Path(raw_s), batch_id=imp_batch_id)
                work_paths.extend(sub_found)
                for iss in sub_issues:
                    if iss.get("kind") == "warning":
                        warnings.append(iss)
                    else:
                        errors.append(iss)
                continue
            work_paths.append(raw_s)

        queue_norm_paths: set[str] = set()
        queue_hashes: set[str] = set()
        with self._queue_lock:
            for it in self._queue:
                qp = str(it.get("path") or "")
                if qp:
                    queue_norm_paths.add(os.path.normcase(qp))
                qh = str(it.get("source_sha256") or "").strip().lower()
                if qh:
                    queue_hashes.add(qh)

        total_work = len(work_paths)
        is_multi = total_work > 1
        pending_batch_items: list[dict] = []
        cover_tasks: list[tuple[str, Path, str, str]] = []
        last_emit_ts = time.monotonic()

        if is_multi:
            self._push_event({
                "type": "import_progress",
                "batch_id": imp_batch_id,
                "phase": "importing",
                "processed": 0,
                "total": total_work,
                "added": 0,
            })

        for idx_work, raw_s in enumerate(work_paths, 1):
            name = ""
            try:
                p = Path(raw_s)
                name = p.name or raw_s
                try:
                    resolved_path = p.resolve()
                except OSError as exc:
                    rejected_items.append(make_import_issue(
                        "rejected", raw_s, name, "unreadable",
                        f"Не удалось определить путь: {exc}", stage="validate",
                    ))
                    rejected_names.append(name)
                    continue
                resolved = str(resolved_path)
                try:
                    is_dir = resolved_path.is_dir()
                except OSError:
                    is_dir = False
                if is_dir:
                    rejected_items.append(make_import_issue(
                        "rejected", resolved, name, "is_directory",
                        "Указан каталог вместо файла", stage="validate",
                    ))
                    rejected_names.append(name)
                    continue
                ext_label, ext_kind = _classify_import_path(resolved_path)
                if ext_kind == "unsupported":
                    rejected_items.append(make_import_issue(
                        "rejected", resolved, name, "unsupported_extension",
                        f"Неподдерживаемый формат: {resolved_path.suffix or 'без расширения'}",
                        stage="validate", details={"ext": resolved_path.suffix.lower()},
                    ))
                    rejected_names.append(name)
                    continue
                try:
                    st = resolved_path.stat()
                except PermissionError as exc:
                    rejected_items.append(make_import_issue(
                        "rejected", resolved, name, "locked",
                        f"Нет доступа к файлу: {exc}", stage="validate",
                    ))
                    rejected_names.append(name)
                    continue
                except OSError as exc:
                    rejected_items.append(make_import_issue(
                        "rejected", resolved, name,
                        "not_found" if isinstance(exc, FileNotFoundError) else "unreadable",
                        f"Файл недоступен: {exc}", stage="validate",
                    ))
                    rejected_names.append(name)
                    continue
                if not stat.S_ISREG(st.st_mode):
                    rejected_items.append(make_import_issue(
                        "rejected", resolved, name, "unreadable",
                        "Путь не является обычным файлом", stage="validate",
                    ))
                    rejected_names.append(name)
                    continue
                if st.st_size <= 0:
                    rejected_items.append(make_import_issue(
                        "rejected", resolved, name, "empty_file",
                        "Файл пуст", stage="validate",
                    ))
                    rejected_names.append(name)
                    continue
                if st.st_size > MAX_IMPORT_FILE_BYTES:
                    rejected_items.append(make_import_issue(
                        "rejected", resolved, name, "too_large",
                        f"Файл слишком большой ({st.st_size} байт)",
                        stage="validate",
                        details={"size_bytes": int(st.st_size), "limit_bytes": MAX_IMPORT_FILE_BYTES},
                    ))
                    rejected_names.append(name)
                    continue
                try:
                    with open(resolved_path, "rb") as fh:
                        fh.read(1)
                except PermissionError as exc:
                    rejected_items.append(make_import_issue(
                        "rejected", resolved, name, "locked",
                        f"Файл заблокирован или нет доступа: {exc}", stage="validate",
                    ))
                    rejected_names.append(name)
                    continue
                except OSError as exc:
                    rejected_items.append(make_import_issue(
                        "rejected", resolved, name, "unreadable",
                        f"Не удалось прочитать файл: {exc}", stage="validate",
                    ))
                    rejected_names.append(name)
                    continue
                if ext_kind in ("fb2_zip", "zip", "epub", "docx"):
                    try:
                        is_zip = zipfile.is_zipfile(resolved_path)
                    except OSError:
                        is_zip = False
                    if not is_zip:
                        rejected_items.append(make_import_issue(
                            "rejected", resolved, name, "bad_zip",
                            "Повреждённый ZIP-архив", stage="validate",
                        ))
                        rejected_names.append(name)
                        continue
                source_sha256 = str(hash_map.get(raw_s) or hash_map.get(resolved) or "")
                if not source_sha256 and _is_browser_upload_path(resolved_path):
                    try:
                        source_sha256 = _sha256_file(resolved_path)
                    except OSError as exc:
                        rejected_items.append(make_import_issue(
                            "rejected", resolved, name, "unreadable",
                            f"Не удалось вычислить хэш файла: {exc}", stage="validate",
                        ))
                        rejected_names.append(name)
                        continue
                norm = os.path.normcase(resolved)
                # Быстрая проверка дедупликации без чтения заголовка книги.
                dup_reason = ""
                dup_msg = ""
                dup_det: dict = {}
                with self._queue_lock:
                    if norm in queue_norm_paths:
                        dup_reason, dup_msg = "duplicate_in_queue", "Файл уже в очереди"
                    elif source_sha256 and source_sha256 in queue_hashes:
                        dup_reason, dup_msg = "duplicate_in_queue", "Файл с таким содержимым уже в очереди"
                        dup_det = {"source_sha256": source_sha256}
                    elif norm in lib_paths:
                        dup_reason, dup_msg = "duplicate_in_library", "Книга уже есть в библиотеке"
                    elif source_sha256 and source_sha256 in lib_hashes:
                        dup_reason, dup_msg = "duplicate_in_library", "Книга с таким содержимым уже есть в библиотеке"
                        dup_det = {"source_sha256": source_sha256}
                if dup_reason:
                    skipped_items.append(make_import_issue(
                        "skipped", resolved, name, dup_reason, dup_msg, stage="dedup", details=dup_det,
                    ))
                    skipped_count += 1
                    continue

                # Лёгкое чтение метаданных (без разбора глав и блокировки _queue_lock).
                probe_info, probe_exc = self._probe_book_light(resolved_path, ext_kind)
                if probe_exc is None and str(probe_info.get("language") or "").strip().lower() in ("", "und", "auto", "mul", "zxx"):
                    # Единое определение языка для всех форматов — по ограниченному образцу текста.
                    from app.core.languages.sample import sample_book_language
                    probe_info["language"] = sample_book_language(resolved_path, ext_kind)
                if probe_exc is not None:
                    from app.core.formats.epub_native.errors import NativeEpubError
                    if isinstance(probe_exc, NativeEpubError) and probe_exc.code in ("too_big", "drm", "duplicate_member"):
                        rejected.append(resolved)
                        rejected_items.append(make_import_issue(
                            "rejected", resolved, name, probe_exc.code, str(probe_exc), stage="probe",
                        ))
                        continue

                with self._queue_lock:
                    if norm in queue_norm_paths:
                        skipped_items.append(make_import_issue(
                            "skipped", resolved, name, "duplicate_in_queue",
                            "Файл уже в очереди", stage="dedup",
                        ))
                        skipped_count += 1
                        continue
                    if source_sha256 and source_sha256 in queue_hashes:
                        skipped_items.append(make_import_issue(
                            "skipped", resolved, name, "duplicate_in_queue",
                            "Файл с таким содержимым уже в очереди", stage="dedup",
                            details={"source_sha256": source_sha256},
                        ))
                        skipped_count += 1
                        continue
                    item_id = f"item_{self._next_id}"
                    self._next_id += 1
                    stem = (
                        resolved_path.stem[:-4]
                        if resolved_path.name.lower().endswith(".fb2.zip")
                        else resolved_path.stem
                    )
                    default_fmt = self._default_output_format()
                    if default_fmt == fmt_registry.FB2:
                        default_target = str(
                            resolved_path
                            if resolved_path.suffix.lower() in bc.FB2_EXTS
                            else resolved_path.with_name(f"{stem}_fixed.fb2")
                        )
                    else:
                        default_target = str(resolved_path.with_name(fmt_registry.result_name(stem, default_fmt)))
                    raw_author = str(probe_info.get("book_author") or "")
                    alias_target = ""
                    if raw_author:
                        try:
                            aliases = self._library.author_aliases.aliases()
                            dismissed_pairs = {
                                frozenset(author_merge.alias_key(x) for x in pair)
                                for pair in self._library.author_aliases.dismissed()
                            }
                            resolved_author = author_merge.resolve_alias(raw_author, aliases)
                            pair = frozenset((author_merge.alias_key(raw_author), author_merge.alias_key(resolved_author)))
                            if (
                                resolved_author
                                and resolved_author != raw_author
                                and resolved_author != author_merge.NO_AUTHOR
                                and pair not in dismissed_pairs
                            ):
                                alias_target = resolved_author
                        except Exception:
                            alias_target = ""
                    item = {
                        "id": item_id,
                        "path": resolved,
                        "name": name,
                        "ext": ext_label,
                        "size_bytes": int(st.st_size),
                        "status": "pending",
                        "status_label": msg_catalog.status_label("pending", lang=self._lang()),
                        "stage_detail": "",
                        "encoding": str(probe_info.get("encoding") or "—"),
                        "book_title": str(probe_info.get("book_title") or ""),
                        "book_author": alias_target or raw_author,
                        "book_series": str(probe_info.get("book_series") or ""),
                        **_language_fields(probe_info),
                        "book_series_no": probe_info.get("book_series_no"),
                        "original_full_xml": "",
                        "current_full_xml": "",
                        "baseline_editor_xml": "",
                        "editor_xml": "",
                        "bin_map": {},
                        "save_target": default_target,
                        "output_format": "",
                        "edits": [],
                        "_applied_decisions": {},
                        "_xml_dirty_decisions": False,
                        "logs": [],
                        "log_entries": [],
                        "stats": None,
                        "excluded_auto_terms": [],
                    }
                    if source_sha256:
                        item["source_sha256"] = source_sha256
                    if alias_target:
                        item["_alias_author_target"] = alias_target
                        item["_alias_author_source"] = raw_author
                    self._queue.append(item)
                    self._items_by_id[item_id] = item
                    queue_norm_paths.add(norm)
                    if source_sha256:
                        queue_hashes.add(source_sha256)
                    added_ids.append(item_id)
                    if len(added_ids) == 1 and (not self._running or not self._active_id):
                        self._active_id = item_id
                    if is_multi:
                        pending_batch_items.append(self._serialize_item(item))
                    if ext_kind == "epub" and probe_info.get("cover_member"):
                        cover_tasks.append((item_id, resolved_path, ext_kind, str(probe_info["cover_member"])))
                    elif ext_kind == "fb2_zip" or (ext_kind == "fb2" and probe_info.get("has_cover_hint")):
                        cover_tasks.append((item_id, resolved_path, ext_kind, ""))
                if probe_exc is not None:
                    warnings.append(make_import_issue(
                        "warning", resolved, name,
                        _classify_load_error(probe_exc),
                        f"Не удалось предзагрузить книгу: {probe_exc}", stage="load",
                        details={"item_id": item_id},
                    ))
            except Exception as exc:
                errors.append(make_import_issue(
                    "error", raw_s, name or raw_s, "unexpected_error",
                    str(exc), stage="validate",
                ))
                rejected_names.append(name or raw_s)
            finally:
                if is_multi:
                    now = time.monotonic()
                    if len(pending_batch_items) >= 12 or (now - last_emit_ts >= 0.08 and (pending_batch_items or idx_work == total_work)):
                        if pending_batch_items:
                            self._push_event({
                                "type": "import_batch",
                                "batch_id": imp_batch_id,
                                "items": list(pending_batch_items),
                                "processed": idx_work,
                                "total": total_work,
                                "added": len(added_ids),
                                "active_id": self._active_id,
                            })
                            pending_batch_items.clear()
                        else:
                            self._push_event({
                                "type": "import_progress",
                                "batch_id": imp_batch_id,
                                "phase": "importing",
                                "processed": idx_work,
                                "total": total_work,
                                "added": len(added_ids),
                            })
                        last_emit_ts = now

        if pending_batch_items:
            self._push_event({
                "type": "import_batch",
                "batch_id": imp_batch_id,
                "items": list(pending_batch_items),
                "processed": total_work,
                "total": total_work,
                "added": len(added_ids),
                "active_id": self._active_id,
            })
            pending_batch_items.clear()

        if added_ids and (not self._running or not self._active_id):
            with self._queue_lock:
                self._active_id = added_ids[0]
        result = self._finalize_add_paths(
            added_ids,
            skipped_count,
            rejected_names,
            skipped_items=skipped_items,
            rejected_items=rejected_items,
            errors=errors,
            warnings=warnings,
            batch_id=imp_batch_id,
        )
        # Фоновая загрузка миниатюр для книг, кроме активной (у неё уже загружена в preview).
        active_now = result.get("active_id")
        for cid, cpath, ckind, cmember in cover_tasks:
            if cid == active_now:
                continue
            try:
                self._bg_meta_pool.submit(self._extract_cover_thumb_bg, cid, cpath, ckind, cmember)
            except Exception:
                pass
        if added_ids:
            self._push_event({"type": "queue_dropped", **result})
            self._schedule_queue_audit()
        else:
            self._push_event({"type": "import_done", **result})
        return result

    @staticmethod
    def _safe_is_dir(raw_path: str) -> bool:
        try:
            return Path(str(raw_path)).is_dir()
        except Exception:
            return False

    def _finalize_add_paths(
        self,
        added_ids: list[str],
        skipped: int,
        rejected: list[str],
        *,
        skipped_items: list[dict] | None = None,
        rejected_items: list[dict] | None = None,
        errors: list[dict] | None = None,
        warnings: list[dict] | None = None,
        batch_id: str = "",
    ) -> dict:
        preview = None
        with self._queue_lock:
            active_id = self._active_id
            queue_snapshot = list(self._queue)
        if active_id and active_id in self._items_by_id:
            try:
                preview = self._build_preview_payload(self._items_by_id[active_id])
            except Exception as exc:
                preview = {
                    **msg_catalog.user_error("preview_failed", detail=str(exc), lang=self._lang()),
                    "error": msg_catalog.describe("preview_failed", lang=self._lang())["message"],
                }
        skipped_items = list(skipped_items or [])
        rejected_items = list(rejected_items or [])
        errors = list(errors or [])
        warnings = list(warnings or [])
        out = {
            "ok": True,
            "added": len(added_ids),
            "skipped": skipped,
            "rejected": list(rejected),
            "added_ids": list(added_ids),
            "skipped_items": skipped_items,
            "rejected_items": rejected_items,
            "errors": errors,
            "warnings": warnings,
            "summary": {
                "added": len(added_ids),
                "skipped": skipped,
                "rejected": len(rejected),
                "errors": len(errors),
                "warnings": len(warnings),
            },
            "queue": self._serialize_queue(queue_snapshot),
            "active_id": active_id,
            "preview": preview,
        }
        if batch_id:
            out["batch_id"] = batch_id
        return out

    def _scan_folder_paths(self, folder: Path, *, batch_id: str = "") -> tuple[list[str], list[dict]]:
        """Безопасный обход папки с лимитами по количеству файлов и глубине."""
        found: list[str] = []
        issues: list[dict] = []
        truncated = False
        stack: list[tuple[Path, int]] = [(folder, 0)]
        last_scan_emit = time.monotonic()
        while stack and not truncated:
            cur, depth = stack.pop()
            try:
                with os.scandir(cur) as it:
                    entries = list(it)
            except PermissionError as exc:
                issues.append(make_import_issue(
                    "error", str(cur), cur.name, "permission_denied",
                    f"Нет доступа к папке: {exc}", stage="scan",
                ))
                continue
            except OSError as exc:
                issues.append(make_import_issue(
                    "error", str(cur), cur.name, "unreadable",
                    f"Не удалось прочитать папку: {exc}", stage="scan",
                ))
                continue
            entries.sort(key=lambda e: e.name.lower())
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if depth + 1 <= MAX_FOLDER_SCAN_DEPTH:
                            stack.append((Path(entry.path), depth + 1))
                        else:
                            issues.append(make_import_issue(
                                "warning", entry.path, entry.name, "scan_depth_limit",
                                "Превышена максимальная глубина сканирования", stage="scan",
                            ))
                        continue
                    if entry.is_file(follow_symlinks=False):
                        if len(found) >= MAX_FOLDER_SCAN_FILES:
                            truncated = True
                            break
                        found.append(entry.path)
                        if batch_id and len(found) % 25 == 0 and time.monotonic() - last_scan_emit >= 0.08:
                            self._push_event({
                                "type": "import_progress",
                                "batch_id": batch_id,
                                "phase": "scanning",
                                "found": len(found),
                            })
                            last_scan_emit = time.monotonic()
                except OSError as exc:
                    issues.append(make_import_issue(
                        "error", entry.path, entry.name, "unreadable",
                        str(exc), stage="scan",
                    ))
        if truncated:
            issues.append(make_import_issue(
                "warning", str(folder), folder.name, "scan_limit_reached",
                f"Найдено больше {MAX_FOLDER_SCAN_FILES} файлов — список усечён",
                stage="scan", details={"limit": MAX_FOLDER_SCAN_FILES},
            ))
        found.sort(key=lambda s: s.lower())
        return found, issues

    def pick_files(self) -> dict:
        if self._native_bridge is None:
            return {"ok": False, "cancelled": True}
        res = self._native_bridge.pick_files(lang=self._lang())
        if not res:
            return {"ok": True, "cancelled": True, "added": 0}
        paths = list(res)
        batch_id = f"imp_{uuid.uuid4().hex[:10]}"
        self._push_event({
            "type": "import_start",
            "batch_id": batch_id,
            "source": "picker",
            "phase": "importing",
            "total": len(paths),
        })
        return self.add_paths(paths, source="picker", batch_id=batch_id, _already_started=True)

    def pick_folder(self) -> dict:
        if self._native_bridge is None:
            return {"ok": False, "cancelled": True}
        res = self._native_bridge.pick_folder()
        if not res:
            return {"ok": True, "cancelled": True, "added": 0}
        try:
            folder = Path(res[0])
        except Exception as exc:
            return {
                "ok": False,
                "message": msg_catalog.describe("invalid_path", lang=self._lang())["message"],
                "hint": msg_catalog.describe("invalid_path", lang=self._lang())["hint"],
                "detail": str(exc),
                "error": "invalid_path",
                "added": 0,
            }
        try:
            is_dir = folder.is_dir()
        except OSError as exc:
            return {
                "ok": False,
                "message": msg_catalog.describe("permission_denied", lang=self._lang())["message"],
                "hint": msg_catalog.describe("permission_denied", lang=self._lang())["hint"],
                "detail": str(exc),
                "error": "permission_denied",
                "added": 0,
                "queue": self._serialize_queue(),
                "active_id": self._active_id,
                "preview": None,
            }
        if not is_dir:
            return {
                "ok": False,
                "message": i18n.tr("state.folder_not_found", self._lang()),
                "error": "not_directory",
                "added": 0,
                "queue": self._serialize_queue(),
                "active_id": self._active_id,
                "preview": None,
            }
        batch_id = f"imp_{uuid.uuid4().hex[:10]}"
        self._push_event({
            "type": "import_start",
            "batch_id": batch_id,
            "source": "folder",
            "phase": "scanning",
            "total": None,
        })
        found, scan_issues = self._scan_folder_paths(folder, batch_id=batch_id)
        if not found and scan_issues and all(iss.get("kind") == "error" for iss in scan_issues):
            first = scan_issues[0]
            err_res = {
                "ok": False,
                "batch_id": batch_id,
                "message": first.get("message") or "Не удалось прочитать папку",
                "error": first.get("reason") or "unreadable",
                "added": 0,
                "queue": self._serialize_queue(),
                "active_id": self._active_id,
                "preview": None,
                "added_ids": [],
                "skipped": 0,
                "rejected": [],
                "skipped_items": [],
                "rejected_items": [],
                "errors": list(scan_issues),
                "warnings": [],
                "summary": {
                    "added": 0,
                    "skipped": 0,
                    "rejected": 0,
                    "errors": len(scan_issues),
                    "warnings": 0,
                },
            }
            self._push_event({"type": "import_done", **err_res})
            return err_res
        result = self.add_paths(found, source="folder", batch_id=batch_id, _already_started=True)
        for iss in scan_issues:
            if iss.get("kind") == "warning":
                result["warnings"].append(iss)
            else:
                result["errors"].append(iss)
        result["summary"]["errors"] = len(result["errors"])
        result["summary"]["warnings"] = len(result["warnings"])
        return result

    def remove_item(self, item_id: str) -> dict:
        # Во время обработки нельзя удалить только книгу, которая в работе или ждёт своей очереди
        # в текущем запуске. Готовые, остановленные и книги вне запуска удалять можно.
        existing = self._items_by_id.get(item_id)
        if (
            existing is not None
            and self._is_item_in_current_run(item_id)
            and existing.get("status") in ("running", "pending")
        ):
            return {"ok": False, "message": i18n.tr("state.cannot_remove_running", self._lang())}
        self._cancel_lib_sync_timer(item_id, flush=True)
        with self._queue_lock:
            item = self._items_by_id.pop(item_id, None)
            if item and item in self._queue:
                self._queue.remove(item)
            if self._active_id == item_id:
                self._active_id = self._queue[0]["id"] if self._queue else None
            queue_snapshot = list(self._queue)
            active_id = self._active_id
        if item:
            self._qaudit_invalidate_item(item)
        preview = None
        if active_id and active_id in self._items_by_id:
            try:
                preview = self._build_preview_payload(self._items_by_id[active_id])
            except Exception as exc:
                preview = {
                    **msg_catalog.user_error("preview_failed", detail=str(exc), lang=self._lang()),
                    "error": msg_catalog.describe("preview_failed", lang=self._lang())["message"],
                }
        result = {
            "ok": True,
            "queue": self._serialize_queue(queue_snapshot),
            "active_id": active_id,
            "preview": preview,
        }
        self._push_event({
            "type": "queue_updated",
            "queue": result["queue"],
            "active_id": active_id,
        })
        return result

    def clear_queue(self) -> dict:
        if self._running:
            return {"ok": False, "message": i18n.tr("state.cannot_clear_running", self._lang())}
        self._cancel_all_lib_sync_timers(flush=True)
        with self._queue_lock:
            self._queue.clear()
            self._items_by_id.clear()
            self._active_id = None
        self.cancel_queue_metadata_audit()
        self._push_event({"type": "queue_updated", "queue": [], "active_id": None})
        return {"ok": True, "queue": [], "active_id": None, "preview": None}

    _REVIEW_STREAM_FIELDS = (
        "id", "kind", "group_key", "group_label", "chapter", "reason", "summary", "before", "after",
        "before_html", "after_html", "sentence_before", "sentence_after", "sentence_before_html",
        "sentence_after_html", "context_before", "context_after", "decision", "confidence",
        "revertible", "p_idx", "native_skipped",
    )

    def review_stream_edits(self, item_id: str) -> dict:
        """Лёгкий список правок на проверку для «Режима проверки»: без сборки preview книги
        и без смены активной книги."""
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        fields = self._REVIEW_STREAM_FIELDS
        with self._edits_lock:
            edits = [
                {k: c.get(k) for k in fields}
                for c in item.get("edits") or []
                if c.get("decision") == "pending" and c.get("revertible") and c.get("p_idx") is not None
                and not c.get("native_skipped")
            ]
        return {
            "ok": True, "id": item_id, "edits": edits, "pending_review_count": len(edits),
            "book_title": str(item.get("book_title") or ""),
            "book_author": lib_store.normalize_author_display(item.get("book_author")),
        }

    def select_item(self, item_id: str) -> dict:
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.item_not_in_queue", self._lang())}
        self._active_id = item_id
        try:
            return self._build_preview_payload(item)
        except Exception as exc:
            return msg_catalog.user_error("preview_failed", detail=str(exc))

    # -- живое редактирование XML, метаданных и сохранение ------------------

    def live_edit_xml(self, item_id: str, editor_xml: str) -> dict:
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        blocked = self._processing_block(item_id, "Нельзя менять XML во время обработки книги")
        if blocked:
            return blocked
        if not str(editor_xml or "").strip():
            return {"ok": False, "message": i18n.tr("state.xml_empty", self._lang())}
        self._qaudit_invalidate_item(item)
        self._cancel_lib_sync_timer(item_id)
        self._mark_unsaved(item)
        item["_xml_dirty_decisions"] = False
        item["editor_xml"] = editor_xml
        item["current_full_xml"] = pv.restore_binaries_from_editor(editor_xml, item["bin_map"])
        self._sync_library_if_tracked(item)
        return self._build_preview_payload(item)

    def apply_metadata(self, item_id: str, title: str, first_name: str, last_name: str) -> dict:
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        blocked = self._processing_block(item_id, "Нельзя менять метаданные во время обработки книги")
        if blocked:
            return blocked
        self._ensure_item_loaded(item)
        self._materialize_pending_xml_decisions(item)
        self._qaudit_invalidate_item(item)
        self._mark_unsaved(item)
        updated_editor = pv.apply_metadata_to_xml(item["editor_xml"], title, first_name, last_name)
        item["editor_xml"] = updated_editor
        item["current_full_xml"] = pv.restore_binaries_from_editor(updated_editor, item["bin_map"])
        res = self._build_preview_payload(item)
        self._sync_library_if_tracked(item)
        return res

    def edit_paragraph(self, item_id: str, p_idx: int, new_text: str) -> dict:
        """Живое редактирование одного текстового абзаца прямо в читалке До / После."""
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_edit_running", self._lang()))
        if blocked:
            return blocked
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        self._ensure_item_loaded(item)
        self._materialize_pending_xml_decisions(item)
        full_xml = pv.restore_binaries_from_editor(item["editor_xml"], item["bin_map"])
        ok, msg, root = pv.validate_fb2_xml(full_xml)
        if root is None:
            return {"ok": False, "message": msg}
        paras = bc.iter_editable_paragraphs(root)
        try:
            idx = int(p_idx)
        except (TypeError, ValueError):
            return {"ok": False, "message": i18n.tr("state.para_index_invalid", self._lang())}
        if not (0 <= idx < len(paras)):
            return {"ok": False, "message": i18n.tr("state.para_not_found", self._lang())}

        p_el = paras[idx]
        ctx_map = bc.build_paragraph_context_map(root)
        p_info = ctx_map.get(p_el) or {
            "p_idx": idx,
            "chapter": bc.get_section_title(p_el),
            "context_before": "",
            "context_after": "",
        }
        old_txt = " ".join("".join(p_el.itertext()).split())
        clean_new = re.sub(r"\s+", " ", str(new_text or "")).strip()
        if clean_new == old_txt:
            return {"ok": True, "unchanged": True}

        self._mark_unsaved(item)
        p_el.text = clean_new
        updated_full = etree.tostring(
            root.getroottree(), encoding="utf-8", xml_declaration=True, pretty_print=True
        ).decode("utf-8")
        updated_full = bc.XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', updated_full, count=1)
        stripped, bin_map = pv.strip_binaries_for_editor(updated_full)
        item["editor_xml"] = stripped
        item["bin_map"] = bin_map
        item["current_full_xml"] = updated_full

        b_html, a_html = bc.render_inline_word_diff(old_txt, clean_new)
        item["edits"].append({
            "id": f"ed_{len(item['edits']) + 1}",
            "kind": "manual",
            "summary": "Ручная правка абзаца в книге",
            "before": old_txt,
            "after": clean_new,
            "before_html": b_html,
            "after_html": a_html,
            "search_text": clean_new[:55],
            "chapter": p_info["chapter"],
            "p_idx": idx,
            "context_before": p_info["context_before"],
            "context_after": p_info["context_after"],
            "revertible": True,
            "decision": "accepted",
        })
        res = self._build_preview_payload(item)
        self._sync_library_if_tracked(item)
        return res

    @staticmethod
    def _resolve_paragraph_for_card(paras: list, card: dict, expected_txt: str):
        """Находит целевой <p> по p_idx или ближайшему совпадению текста."""
        raw_expected = str(expected_txt or "").strip()
        norm_expected = " ".join(raw_expected.split())
        raw_idx = card.get("p_idx")
        try:
            hint_idx = int(raw_idx) if raw_idx is not None else -1
        except (TypeError, ValueError):
            hint_idx = -1

        if 0 <= hint_idx < len(paras):
            cur_raw = "".join(paras[hint_idx].itertext()).strip()
            if cur_raw == raw_expected or " ".join(cur_raw.split()) == norm_expected:
                return paras[hint_idx]

        best_idx = None
        best_dist = None
        for idx, p in enumerate(paras):
            cur_raw = "".join(p.itertext()).strip()
            if cur_raw == raw_expected or " ".join(cur_raw.split()) == norm_expected:
                dist = abs(idx - hint_idx) if hint_idx >= 0 else idx
                if best_dist is None or dist < best_dist:
                    best_dist = dist
                    best_idx = idx
        if best_idx is not None:
            card["p_idx"] = best_idx
            return paras[best_idx]
        return None

    @classmethod
    def _apply_card_decision_on_paras(cls, paras: list, card: dict, target_dec: str) -> tuple[bool, bool]:
        """Меняет состояние карточки (pending/accepted/rejected). Возвращает (xml_changed, card_updated)."""
        cur_dec = str(card.get("decision") or "accepted").strip().lower()
        if cur_dec == target_dec:
            return False, False

        need_apply = (cur_dec in ("pending", "rejected")) and (target_dec == "accepted")
        need_revert = (cur_dec == "accepted") and (target_dec in ("rejected", "pending"))

        if not (need_apply or need_revert):
            # Например pending -> rejected или rejected -> pending: XML ещё не менялся
            card["decision"] = target_dec
            return False, True

        span_b = str(card.get("span_before") or "")
        span_a = str(card.get("span_after") or "")
        native_ref = str(card.get("native_ref") or "").strip()
        raw_idx = card.get("p_idx")
        p_el = None
        if native_ref:
            for cand in paras:
                if cand.get("{urn:fb2repair:native}ref") == native_ref:
                    p_el = cand
                    break
        if p_el is None and raw_idx is not None:
            try:
                p_i = int(raw_idx)
                if 0 <= p_i < len(paras):
                    p_el = paras[p_i]
            except (TypeError, ValueError):
                p_el = None

        # 1) Пробуем точечную атомарную замену по span_before/span_after (безопасно при нескольких правках в одном <p>)
        if p_el is not None and span_b and span_a and span_b != span_a:
            cur_txt = "".join(p_el.itertext()).strip()
            needle = span_b if need_apply else span_a
            repl = span_a if need_apply else span_b
            if cur_txt.count(needle) == 1:
                p_el.text = cur_txt.replace(needle, repl, 1)
                card["decision"] = target_dec
                return True, True

        # 2) Запасной вариант по целому абзацу before/after
        expected = str(card.get("before") or "") if need_apply else str(card.get("after") or "")
        target_txt = str(card.get("after") or "") if need_apply else str(card.get("before") or "")
        resolved = cls._resolve_paragraph_for_card(paras, card, expected)
        if resolved is None:
            return False, False
        resolved.text = target_txt.strip()
        card["decision"] = target_dec
        return True, True

    def _commit_root_to_item(self, item: dict, root) -> None:
        updated_full = etree.tostring(
            root.getroottree(), encoding="utf-8", xml_declaration=True, pretty_print=True
        ).decode("utf-8")
        updated_full = bc.XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', updated_full, count=1)
        stripped, bin_map = pv.strip_binaries_for_editor(updated_full)
        item["editor_xml"] = stripped
        item["bin_map"] = bin_map
        item["current_full_xml"] = updated_full

    def _cancel_lib_sync_timer(self, item_id: str, *, flush: bool = False) -> None:
        t = self._lib_sync_timers.pop(item_id, None)
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass
        if flush:
            item = self._items_by_id.get(item_id)
            if item is not None and item.get("_xml_dirty_decisions"):
                try:
                    self._materialize_pending_xml_decisions(item)
                    self._sync_library_if_tracked(item)
                except Exception:
                    pass

    def _cancel_all_lib_sync_timers(self, *, flush: bool = False) -> None:
        ids = list(self._lib_sync_timers.keys())
        for iid in ids:
            self._cancel_lib_sync_timer(iid)
        if flush:
            # Отложенные записи сессии (таймеры и индекс без gzip) тоже сбрасываются: правки
            # черновика должны пережить закрытие окна и установку обновления.
            with _PENDING_SESSION_LOCK:
                pending_eids = set(_PENDING_SESSION_FLUSH.keys())
            for it in list(self._items_by_id.values()):
                if (
                    it.get("_xml_dirty_decisions")
                    or str(it.get("id") or "") in ids
                    or str(it.get("library_id") or "") in pending_eids
                ):
                    if self._is_item_in_current_run(str(it.get("id") or "")):
                        continue
                    try:
                        self._materialize_pending_xml_decisions(it)
                        self._sync_library_if_tracked(it)
                    except Exception:
                        pass

    def _schedule_lib_sync(self, item: dict, delay: float = 1.0) -> None:
        item_id = str(item.get("id") or "")
        if not item_id:
            return
        self._cancel_lib_sync_timer(item_id)

        def _bg():
            try:
                if self._lib_sync_timers.get(item_id) is timer:
                    self._lib_sync_timers.pop(item_id, None)
                if self._is_item_in_current_run(item_id):
                    return
                try:
                    self._materialize_pending_xml_decisions(item)
                    self._sync_library_if_tracked(item)
                except Exception:
                    pass
            finally:
                with self._lib_sync_active_lock:
                    self._lib_sync_active.discard(timer)

        timer = threading.Timer(delay, _bg)
        timer.daemon = True
        with self._lib_sync_active_lock:
            self._lib_sync_active = {t for t in self._lib_sync_active if t.is_alive()}
            self._lib_sync_active.add(timer)
        self._lib_sync_timers[item_id] = timer
        timer.start()

    def flush_background_writes(self, timeout: float | None = 10.0) -> bool:
        """Сбрасывает отложенные записи библиотеки и дожидается уже идущих фоновых записей.

        Отложенные таймеры отменяются, их данные пишутся сразу (как при закрытии окна), а таймер,
        который уже выполняется, дожидается завершения. После возврата ни одна отложенная запись
        ``library.json``/сессии этого сервиса больше не придёт. ``False`` — не дождались за ``timeout``;
        ``timeout=None`` — без ограничения (закрытие окна и установка обновления).
        """
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        self._cancel_all_lib_sync_timers(flush=True)
        with self._lib_sync_active_lock:
            active = list(self._lib_sync_active)
        for t in active:
            if t is threading.current_thread():
                continue
            t.join(None if deadline is None else max(0.0, deadline - time.monotonic()))
        with self._lib_sync_active_lock:
            self._lib_sync_active = {t for t in self._lib_sync_active if t.is_alive()}
            return not self._lib_sync_active

    def _materialize_pending_xml_decisions(self, item: dict) -> bool:
        """Применяет накопленные пакетные решения (pending/accepted/rejected) к XML за 1 проход O(N)."""
        with self._edits_lock:
            applied_map = item.setdefault("_applied_decisions", {})
            edits = item.get("edits") or []
            deltas = []
            for c in edits:
                cid = str(c.get("id") or "")
                if not cid:
                    continue
                target_dec = str(c.get("decision") or "accepted")
                applied_dec = str(applied_map.get(cid, target_dec if not item.get("_xml_dirty_decisions") else "accepted"))
                if c.get("revertible") and c.get("p_idx") is not None and target_dec != applied_dec:
                    deltas.append((c, applied_dec, target_dec))
                elif cid not in applied_map:
                    applied_map[cid] = target_dec

            if not deltas:
                item["_xml_dirty_decisions"] = False
                return False

            self._ensure_item_loaded(item)
            full_xml = pv.restore_binaries_from_editor(item["editor_xml"], item["bin_map"])
            _, _, root = pv.validate_fb2_xml(full_xml)
            if root is None:
                return False

            paras = bc.iter_editable_paragraphs(root)
            changed_xml = False
            for c, applied_dec, target_dec in deltas:
                c["decision"] = applied_dec
                xml_chg, upd = self._apply_card_decision_on_paras(paras, c, target_dec)
                if upd:
                    applied_map[c["id"]] = target_dec
                    if xml_chg:
                        changed_xml = True
                else:
                    c["decision"] = target_dec
                    applied_map[c["id"]] = target_dec

            if changed_xml:
                self._commit_root_to_item(item, root)
            self._bump_edits_version(item)
            item["_xml_dirty_decisions"] = False
            return changed_xml

    @staticmethod
    def _batch_decision_summary(
        item: dict,
        *,
        updated: int,
        prev_decisions: dict[str, str],
        skipped_non_revertible: int = 0,
    ) -> dict:
        counts = WebBridge._get_decision_counts(item)
        return {
            "ok": True,
            "updated": updated,
            "skipped_non_revertible": skipped_non_revertible,
            "prev_decisions": prev_decisions,
            "counts": {
                "total": counts["total"],
                "accepted": counts["accepted"],
                "pending": counts["pending"],
                "rejected": counts["rejected"],
            },
            "xml_dirty": bool(item.get("_xml_dirty_decisions")),
        }

    def accept_edits_batch(self, item_id: str, edit_ids: list[str] | None, decision: str = "accepted") -> dict:
        """Мгновенное пакетное обновление решений в памяти O(N) без пересборки XML на клике."""
        lang = self._lang()
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_change_edits_running", lang))
        if blocked:
            return blocked
        dec = str(decision or "accepted").strip().lower()
        if dec not in ("accepted", "rejected", "pending"):
            return {"ok": False, "message": i18n.tr("state.invalid_action", lang)}
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}

        id_set = set(str(x) for x in (edit_ids or []))
        prev_decisions: dict[str, str] = {}
        updated = 0
        skipped_non_rev = 0
        with self._edits_lock:
            applied_map = item.setdefault("_applied_decisions", {})
            for c in item.get("edits") or []:
                cid = str(c.get("id") or "")
                if not cid or cid not in id_set or c.get("native_skipped"):
                    continue
                cur_dec = str(c.get("decision") or "accepted")
                applied_map.setdefault(cid, cur_dec)
                if cur_dec == dec:
                    continue
                is_rev = bool(c.get("revertible") and c.get("p_idx") is not None)
                if not is_rev and dec == "rejected":
                    skipped_non_rev += 1
                    continue
                prev_decisions[cid] = cur_dec
                c["decision"] = dec
                updated += 1
                if is_rev:
                    item["_xml_dirty_decisions"] = True
            if updated:
                self._bump_edits_version(item)
            res = self._batch_decision_summary(
                item,
                updated=updated,
                prev_decisions=prev_decisions,
                skipped_non_revertible=skipped_non_rev,
            )

        if updated:
            self._mark_unsaved(item)
            # Индекс библиотеки (счётчики) обновляем синхронно, тяжёлую gzip-сессию — отложенно.
            lib_list = self._sync_library_index_if_tracked(item)
            if lib_list is not None:
                res["library"] = lib_list
            self._schedule_lib_sync(item)
        res["pending_review_count"] = int(res.get("counts", {}).get("pending", 0))
        return res

    def accept_category(
        self,
        item_id: str,
        category_key: str,
        decision: str = "accepted",
        pending_only: bool = False,
    ) -> dict:
        """Мгновенно применяет/отклоняет все правки категории или главы (поддержка pending_<key>)."""
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_change_edits_running", self._lang()))
        if blocked:
            return blocked
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        raw_k = str(category_key or "").strip()
        if raw_k.startswith("pending_"):
            base_key = raw_k[len("pending_"):]
            only_pen = True
        else:
            base_key = raw_k
            only_pen = bool(pending_only)

        ids = []
        for c in item.get("edits") or []:
            cid = str(c.get("id") or "")
            if not cid:
                continue
            gkey = str(c.get("group_key") or c.get("kind") or "other")
            if gkey != base_key:
                continue
            if only_pen and c.get("decision") != "pending":
                continue
            ids.append(cid)
        return self.accept_edits_batch(item_id, ids, decision=decision)

    def accept_all_pending(self, item_id: str, filter_kind: str = "all", query: str = "") -> dict:
        """Мгновенно принимает все непринятые правки (либо все в активном фильтре/поиске)."""
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_change_edits_running", self._lang()))
        if blocked:
            return blocked
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}

        fk = str(filter_kind or "all").strip().lower()
        q = str(query or "").strip().lower()
        ids = []
        for c in item.get("edits") or []:
            cid = str(c.get("id") or "")
            if not cid or c.get("decision", "accepted") == "accepted":
                continue
            if fk == "review":
                if c.get("decision") != "pending":
                    continue
            elif fk != "all" and str(c.get("kind") or "") != fk:
                continue
            if q:
                hay = f"{c.get('reason', '')} {c.get('summary', '')} {c.get('before', '')} {c.get('after', '')} {c.get('chapter', '')}".lower()
                if q not in hay:
                    continue
            ids.append(cid)
        return self.accept_edits_batch(item_id, ids, decision="accepted")

    def restore_decisions_batch(self, item_id: str, prev_decisions: dict[str, str] | None) -> dict:
        """Откатывает пачку решений к предыдущим статусам (Undo массового действия)."""
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_change_edits_running", self._lang()))
        if blocked:
            return blocked
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        mapping = prev_decisions if isinstance(prev_decisions, dict) else {}
        if not mapping:
            return self._batch_decision_summary(item, updated=0, prev_decisions={})

        updated = 0
        with self._edits_lock:
            applied_map = item.setdefault("_applied_decisions", {})
            for c in item.get("edits") or []:
                cid = str(c.get("id") or "")
                if cid not in mapping or c.get("native_skipped"):
                    continue
                target = str(mapping[cid] or "").strip().lower()
                if target not in ("accepted", "rejected", "pending"):
                    continue
                cur = str(c.get("decision") or "accepted")
                applied_map.setdefault(cid, cur)
                if cur != target:
                    c["decision"] = target
                    updated += 1
                    if c.get("revertible") and c.get("p_idx") is not None:
                        item["_xml_dirty_decisions"] = True
            if updated:
                self._bump_edits_version(item)
            res = self._batch_decision_summary(item, updated=updated, prev_decisions={})

        if updated:
            self._mark_unsaved(item)
            lib_list = self._sync_library_index_if_tracked(item)
            if lib_list is not None:
                res["library"] = lib_list
            self._schedule_lib_sync(item)
        res["pending_review_count"] = int(res.get("counts", {}).get("pending", 0))
        return res

    def refresh_item_preview(self, item_id: str) -> dict:
        """Материализует отложенные правки в XML и отдаёт обновлённый preview (при входе в текст/XML)."""
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        self._cancel_lib_sync_timer(item_id)
        changed = self._materialize_pending_xml_decisions(item)
        pv_payload = self._build_preview_payload(item)
        out: dict = {"ok": True, "preview": pv_payload, "materialized": changed}
        if changed:
            lib_list = self._sync_library_if_tracked(item)
            if lib_list is not None:
                out["library"] = lib_list
        return out

    def set_edit_decision(
        self, item_id: str, edit_id: str, decision: str, *, light: bool = False
    ) -> dict:
        """Принимает (accepted), отклоняет (rejected) или возвращает (pending) отдельную правку в FB2 XML.

        ``light=True`` пропускает сборку preview (для быстрых одиночных кликов); по умолчанию
        контракт с ``preview`` сохраняется.
        """
        lang = self._lang()
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_change_edits_running", lang))
        if blocked:
            return blocked
        dec = str(decision or "").strip().lower()
        if dec not in ("accepted", "rejected", "pending"):
            return {"ok": False, "message": i18n.tr("state.invalid_action", lang)}
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", lang)}
        card = next((c for c in item["edits"] if c.get("id") == edit_id), None)
        if card is None:
            return {"ok": False, "message": i18n.tr("state.edit_not_found", lang)}
        prev_dec = str(card.get("decision") or "accepted")
        if prev_dec == dec:
            return {"ok": True, "unchanged": True, "updated": 0, "prev_decisions": {}, "card": dict(card)}
        if card.get("native_skipped"):
            return {"ok": False, "message": card["reason"]}

        self._cancel_lib_sync_timer(item_id)
        self._materialize_pending_xml_decisions(item)

        if not (card.get("revertible") and card.get("p_idx") is not None):
            if dec == "rejected":
                return {
                    "ok": False,
                    "revertible": False,
                    "message": i18n.tr("state.structural_not_revertible", lang),
                }
            self._mark_unsaved(item)
            card["decision"] = dec
            item.setdefault("_applied_decisions", {})[card["id"]] = dec
            self._bump_edits_version(item)
            out = {"ok": True, "updated": 1, "prev_decisions": {card["id"]: prev_dec}, "card": dict(card)}
            if not light:
                out["preview"] = self._build_preview_payload(item)
            lib_list = self._sync_library_index_if_tracked(item)
            if lib_list is not None:
                out["library"] = lib_list
            self._schedule_lib_sync(item)
            return out

        self._ensure_item_loaded(item)
        full_xml = pv.restore_binaries_from_editor(item["editor_xml"], item["bin_map"])
        _, msg, root = pv.validate_fb2_xml(full_xml)
        if root is None:
            return {"ok": False, "message": msg}

        paras = bc.iter_editable_paragraphs(root)
        xml_changed, updated = self._apply_card_decision_on_paras(paras, card, dec)
        if not updated:
            return {
                "ok": False,
                "message": i18n.tr("state.para_already_changed", lang),
            }
        self._mark_unsaved(item)
        item.setdefault("_applied_decisions", {})[card["id"]] = dec
        if xml_changed:
            self._commit_root_to_item(item, root)
        self._bump_edits_version(item)
        out = {"ok": True, "updated": 1, "prev_decisions": {card["id"]: prev_dec}, "card": dict(card)}
        if not light:
            out["preview"] = self._build_preview_payload(item)
        lib_list = self._sync_library_index_if_tracked(item)
        if lib_list is not None:
            out["library"] = lib_list
        self._schedule_lib_sync(item)
        return out

    def set_edits_decision_bulk(self, item_id: str, edit_ids: list[str] | None, decision: str) -> dict:
        """Массово применяет или отклоняет список правок за один проход XML."""
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_change_edits_running", self._lang()))
        if blocked:
            return blocked
        dec = str(decision or "").strip().lower()
        if dec not in ("accepted", "rejected", "pending"):
            return {"ok": False, "message": i18n.tr("state.invalid_action", self._lang())}
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}

        self._cancel_lib_sync_timer(item_id)
        self._materialize_pending_xml_decisions(item)

        id_set = set(str(x) for x in (edit_ids or []))
        matches = [c for c in item["edits"] if c.get("id") in id_set and not c.get("native_skipped")]
        if not matches:
            return {"ok": True, "updated": 0, "skipped_non_revertible": 0, "prev_decisions": {}, "preview": self._build_preview_payload(item)}

        need_xml = [
            c for c in matches
            if c.get("revertible") and c.get("p_idx") is not None and c.get("decision", "accepted") != dec
        ]
        updated_cnt = 0
        skipped_non_rev = 0
        prev_decisions: dict[str, str] = {}
        applied_map = item.setdefault("_applied_decisions", {})
        if need_xml:
            self._ensure_item_loaded(item)
            full_xml = pv.restore_binaries_from_editor(item["editor_xml"], item["bin_map"])
            _, msg, root = pv.validate_fb2_xml(full_xml)
            if root is None:
                return {"ok": False, "message": msg}
            paras = bc.iter_editable_paragraphs(root)
            changed_xml = False
            for c in need_xml:
                prev_dec = str(c.get("decision") or "accepted")
                xml_chg, upd = self._apply_card_decision_on_paras(paras, c, dec)
                if upd:
                    updated_cnt += 1
                    prev_decisions[c["id"]] = prev_dec
                    applied_map[c["id"]] = dec
                if xml_chg:
                    changed_xml = True
            if changed_xml:
                self._commit_root_to_item(item, root)

        for c in matches:
            if not (c.get("revertible") and c.get("p_idx") is not None):
                if dec == "accepted":
                    prev_dec = str(c.get("decision") or "accepted")
                    if prev_dec != "accepted":
                        c["decision"] = "accepted"
                        prev_decisions[c["id"]] = prev_dec
                        applied_map[c["id"]] = "accepted"
                        updated_cnt += 1
                else:
                    skipped_non_rev += 1

        if updated_cnt > 0:
            self._mark_unsaved(item)
            self._bump_edits_version(item)
        res_pv = self._build_preview_payload(item)
        lib_list = self._sync_library_index_if_tracked(item)
        if updated_cnt > 0:
            self._schedule_lib_sync(item)
        out = {
            "ok": True,
            "updated": updated_cnt,
            "skipped_non_revertible": skipped_non_rev,
            "prev_decisions": prev_decisions,
            "edits": list(item["edits"]),
            "preview": res_pv,
        }
        if lib_list is not None:
            out["library"] = lib_list
        return out

    def accept_confident_edits(self, item_id: str) -> dict:
        """Принимает все уверенные правки книги (или подтверждает все не отклонённые confident)."""
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        ids = [
            str(c.get("id"))
            for c in item["edits"]
            if c.get("confidence", "confident") == "confident" and c.get("decision") != "accepted"
        ]
        return self.set_edits_decision_bulk(item_id, ids, "accepted")

    def set_group_decision(self, item_id: str, chapter: str, decision: str) -> dict:
        """Массово принимает или отклоняет все откатываемые правки главы за один проход."""
        lang = self._lang()
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_change_edits_running", lang))
        if blocked:
            return blocked
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", lang)}
        grp_name = str(chapter or i18n.tr("state.chapter_general", lang))
        ids = [
            str(c.get("id"))
            for c in item["edits"]
            if (c.get("chapter") or i18n.tr("state.chapter_general", lang)) == grp_name
        ]
        if not ids:
            return {"ok": False, "message": i18n.tr("state.group_not_found", lang)}
        return self.set_edits_decision_bulk(item_id, ids, decision)

    def revert_item_edits(self, item_id: str) -> dict:
        lang = self._lang()
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", lang)}
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_revert_running", lang))
        if blocked:
            return blocked
        self._cancel_lib_sync_timer(item_id)
        changed = item.get("editor_xml") != item.get("baseline_editor_xml")
        if changed:
            self._mark_unsaved(item)
            item["_applied_decisions"] = {}
            item["_xml_dirty_decisions"] = False
            item["editor_xml"] = item["baseline_editor_xml"]
            item["current_full_xml"] = pv.restore_binaries_from_editor(item["editor_xml"], item["bin_map"])
        return self._build_preview_payload(item)

    @staticmethod
    def _open_path_in_explorer(target: Path, *, select_file: bool = True) -> tuple[bool, str]:
        from app.desktop.bridge import NativeBridge

        return NativeBridge.open_path_in_explorer(target, select_file=select_file)

    def _is_app_service_path(self, path_s: str) -> bool:
        """Путь внутри служебной папки библиотеки (work/, baselines/, sessions/) — не файл книги."""
        data_dir = Path(self._library.data_dir)
        try:
            return any(
                lib_store.LibraryStore._is_strictly_within(Path(path_s), data_dir / sub)
                for sub in ("work", "baselines", "sessions")
            )
        except Exception:
            return False

    def _item_finalized(self, item: dict, *, file_saved: bool | None = None, entry_id: str = "") -> bool:
        """Записан ли итоговый файл книги по «Сохранить» (а не только черновик в служебной папке).

        Флаг книги ставит обработка (черновик → ``False``) и сохранение (``True``). Если флага нет
        (книга из старой версии), берётся запись библиотеки; у старых записей без поля —
        «готовый файл существует».
        """
        if "finalized" in item:
            return bool(item.get("finalized"))
        eid = str(entry_id or item.get("library_id") or "")
        if eid:
            try:
                prev = self._library.get_entry(eid)
            except Exception:
                prev = None
            if prev is not None and "finalized" in prev:
                return bool(prev.get("finalized"))
        if item.get("status") != "done":
            return False  # книга очереди до обработки: save_target — лишь будущий путь (часто сам исходник)
        if file_saved is None:
            out_s = str(item.get("save_target") or (item.get("stats") or {}).get("fixed_path") or "")
            file_saved = bool(out_s and not self._is_app_service_path(out_s) and Path(out_s).is_file())
        return bool(file_saved)

    def _prior_final_output(self, item: dict) -> str:
        """Готовый файл книги от прошлого «Сохранить» («» — его нет).

        Флаг ``finalized`` после первой повторной обработки уже ``False``, поэтому прежний файл
        подтверждается и записью библиотеки: её ``output_path`` принадлежит только этой книге.
        Путь очереди до первой обработки (часто сам исходник) готовым файлом не считается.
        """
        cur = str(item.get("save_target") or "")
        if not cur or self._is_app_service_path(cur):
            return ""
        try:
            if not Path(cur).is_file():
                return ""
        except OSError:
            return ""
        if self._item_finalized(item):
            return cur
        eid = str(item.get("library_id") or "")
        if not eid:
            return ""
        try:
            owned = self._library.exclusive_output(eid)
        except Exception:
            return ""
        if owned is None:
            return ""
        same = os.path.normcase(os.path.abspath(str(owned))) == os.path.normcase(os.path.abspath(cur))
        return cur if same else ""

    def _save_item_to_library(
        self, item: dict, *, model: str = "", save_mode: str = "", write_session: bool = True,
        extra_fields: dict | None = None,
    ) -> dict | None:
        src_s = str(item.get("path") or "")
        if not src_s:
            return None
        src = Path(src_s)
        entry_id = str(item.get("library_id") or lib_store.make_entry_id(src))
        item["library_id"] = entry_id

        st = item.get("stats") or {}
        out_path = str(item.get("save_target") or st.get("fixed_path") or "")
        if out_path and self._is_app_service_path(out_path):
            out_path = ""  # рабочая копия черновика — не итоговый файл книги
        file_saved = bool(out_path and Path(out_path).is_file())
        unsaved = bool(item.get("_unsaved"))
        finalized = self._item_finalized(item, file_saved=file_saved, entry_id=entry_id)
        saved_current = bool(finalized and file_saved and not unsaved)
        bak_path = str(item.get("backup_path") or st.get("backup_path") or "")
        book_dir = str(item.get("book_dir") or st.get("book_dir") or (Path(out_path).parent if out_path else ""))
        edits_list = item.get("edits") or []
        counts = WebBridge._get_decision_counts(item)
        accepted_cnt = counts["accepted"]
        pending_cnt = counts["pending"]
        rejected_cnt = counts["rejected"]

        size_bytes = int(item.get("size_bytes") or 0)
        if out_path and Path(out_path).is_file():
            try:
                size_bytes = int(Path(out_path).stat().st_size)
            except OSError:
                pass

        ckpt_pct = bc.get_proofread_checkpoint_pct(src)
        item_pct = WebBridge._unified_item_pct(item)
        status = str(item.get("status") or "done")
        if ckpt_pct is not None and status != "done":
            status = "stopped"

        title = str(item.get("book_title") or st.get("book_title") or "").strip() or src.stem
        author = str(item.get("book_author") or st.get("book_author") or "").strip()
        # Повторное сохранение (в т.ч. после нового прогона) не должно откатывать исправление названия
        prev_entry = None
        try:
            prev_entry = self._library.get_entry(entry_id)
            prev_fix = (prev_entry or {}).get("metadata_fix")
            if isinstance(prev_fix, dict) and prev_fix.get("state") == mfix.STATE_APPLIED:
                orig = prev_fix.get("original") or {}
                applied = prev_fix.get("applied") or {}
                if title == str(orig.get("title") or "") or title == src.stem:
                    title = str(applied.get("title") or title)
                if not author or author == str(orig.get("author") or ""):
                    author = str(applied.get("author") or author)
        except Exception:
            pass
        totals_clean = {
            k: int(st.get(k, 0) or 0)
            for k in (
                "paragraphs_fixed",
                "headings_found",
                "ocr_merged",
                "broken_links_removed",
                "metadata_restored",
                "typography_fixed",
                "text_corrected",
            )
        }
        summary = self._build_book_stats_summary(item) or {}
        eff_save_mode = save_mode or str(summary.get("save_mode") or st.get("save_mode") or item.get("save_mode") or self._settings.get("save_mode", "library"))
        eff_model = model or str(summary.get("model") or st.get("ai_model_used") or item.get("model") or "")
        entry = {
            **_language_fields(item),
            "id": entry_id,
            "source_path": src_s,
            "output_path": out_path,
            "book_dir": book_dir,
            "backup_path": bak_path,
            "title": title,
            "author": author,
            "ext": str(item.get("ext") or "FB2"),
            "out_format": fmt_registry.normalize_output_format(
                item.get("out_format") or st.get("out_format"),
                default=fmt_registry.format_from_output_path(out_path),
            ),
            "work_path": str(item.get("work_path") or st.get("work_path") or ""),
            # Нативный EPUB → EPUB: режим и SHA-256 исходного архива (по ним находят основу при сохранении).
            "pipeline_mode": fmt_registry.normalize_pipeline_mode(
                item.get("pipeline_mode") or st.get("pipeline_mode")
            ),
            "native_sha256": str(item.get("native_sha256") or st.get("native_sha256") or ""),
            "native_overwrite_sha256": str(item.get("native_overwrite_sha256") or ""),
            "size_bytes": size_bytes,
            "cover_url": str(item.get("cover_url") or ""),
            "file_saved": file_saved,
            # Жизненный цикл: «черновик» (обработана, итоговый файл не записан или устарел) →
            # «финализирована» (файл записан по «Сохранить книгу» / «Сохранить все готовые»).
            "finalized": finalized,
            "unsaved": unsaved,
            "saved_current": saved_current,
            "status": status if status in ("done", "stopped", "error") else "done",
            "checkpoint_pct": item_pct,
            "item_pct": item_pct,
            "progress_pct": item_pct,
            "save_mode": eff_save_mode,
            "model": eff_model,
            "used_ai": bool(summary.get("used_ai") or st.get("used_ai") or item.get("used_ai")),
            "provider_id": str(summary.get("provider_id") or ""),
            "provider_label": str(summary.get("provider_label") or ""),
            "proofread_mode": str(summary.get("proofread_mode") or ""),
            "fast_no_think": bool(summary.get("fast_no_think", True)),
            "elapsed_sec": round(float(summary.get("elapsed_sec") or 0.0), 1),
            "finished_at": float(summary.get("finished_at") or time.time()),
            "ai_usage": summary.get("ai_usage") or st.get("ai_usage") or item.get("ai_usage"),
            "excluded_auto_terms": list(item.get("excluded_auto_terms") or []),
            "completed_stages": list(item.get("completed_stages") or []),
            "stage_states": dict(item.get("stage_states") or {}),
            "enabled_stages": list(item.get("enabled_stages") or []),
            "edits_total": len(edits_list),
            "accepted_count": accepted_cnt,
            "pending_review_count": pending_cnt,
            "rejected_count": rejected_cnt,
            "totals": totals_clean,
            "updated_at": time.time(),
        }
        if item.get("work_id") and not (prev_entry or {}).get("work_id"):
            entry["work_id"] = item["work_id"]
        if item.get("_preserve_version_outputs"):
            entry["preserve_version_outputs"] = True
        # При первом сохранении берём серию из текущего XML, а не из имени файла или
        # исходного EPUB. При повторном upsert сохраняет уже отредактированные поля.
        if not prev_entry or ("series" not in prev_entry and "series_no" not in prev_entry):
            root = self._editor_root(item)
            if root is not None:
                entry["series"], entry["series_no"] = self._series_from_xml(root)
            elif "book_series" in item:
                entry.update(series=item["book_series"], series_no=item.get("book_series_no"))
        if extra_fields:
            # Диалог метаданных: поля записи (название, автор, серия, исправление) одной записью индекса
            entry.update(extra_fields)
        session_payload = None
        if write_session:
            session_payload = {
                "edits": edits_list,
                "baseline_editor_xml": str(item.get("baseline_editor_xml") or ""),
                "editor_xml": str(item.get("editor_xml") or ""),
                "stats": {
                    k: v for k, v in st.items()
                    if k not in ("original_xml", "result_xml", "preview_lines")
                },
                "language_profile": item.get("language_profile"),
                "book_proper_nouns": list(item.get("book_proper_nouns") or []),
                "excluded_auto_terms": list(item.get("excluded_auto_terms") or []),
                "completed_stages": list(item.get("completed_stages") or []),
                "stage_states": dict(item.get("stage_states") or {}),
                "enabled_stages": list(item.get("enabled_stages") or []),
                "log_entries": list(item.get("log_entries") or [])[-200:],
            }
        try:
            result = self._library.upsert_entry(entry, session_payload=session_payload)
        except Exception as exc:
            msg = diag.mask_secrets(str(exc))
            _log.warning("Не удалось сохранить книгу в библиотеку (%s): %s", entry_id, msg)
            self._push_event({
                "type": "library_error",
                "item_id": str(item.get("id") or ""),
                "entry_id": entry_id,
                "code": "library_save_failed",
                "message": msg_catalog.describe("library_save_failed", lang=self._lang())["message"],
                "hint": msg_catalog.describe("library_save_failed", lang=self._lang())["hint"],
                "detail": msg,
                "error": msg_catalog.describe("library_save_failed", lang=self._lang())["message"],
            })
            return None
        if write_session:
            with _PENDING_SESSION_LOCK:
                _PENDING_SESSION_FLUSH.pop(entry_id, None)
        self._maybe_auto_merge_authors()
        return result

    def _sync_library_if_tracked(self, item: dict, *, write_session: bool = True) -> list[dict] | None:
        if not (item.get("library_id") or item.get("status") in ("done", "stopped")):
            return None
        self._save_item_to_library(item, write_session=write_session)
        return self._list_library()

    def _sync_library_index_if_tracked(self, item: dict) -> list[dict] | None:
        """Синхронно обновляет только запись индекса (счётчики), без gzip-записи сессии."""
        res = self._sync_library_if_tracked(item, write_session=False)
        if res is not None:
            eid = str(item.get("library_id") or "")
            if eid:
                with _PENDING_SESSION_LOCK:
                    _PENDING_SESSION_FLUSH[eid] = item
        return res

    def _flush_pending_session(self, entry_id: str) -> None:
        """Сбрасывает отложенную gzip-сессию книги перед чтением с диска."""
        eid = str(entry_id or "")
        if not eid:
            return
        with _PENDING_SESSION_LOCK:
            item = _PENDING_SESSION_FLUSH.pop(eid, None)
        if item is None:
            return
        try:
            self._materialize_pending_xml_decisions(item)
            self._save_item_to_library(item, write_session=True)
        except Exception:
            pass

    def _count_author_suggestions(self, entries: list[dict] | None = None) -> int:
        rows = entries if entries is not None else self._list_library()
        return len(self._library.author_overview(rows)["suggestions"])

    def _maybe_auto_merge_authors(self) -> int:
        """При включённой авто-нормализации объединяет только однозначные (не нечёткие) дубли авторов."""
        if not self._settings.get("auto_normalize_authors"):
            return 0
        entries = self._library.list_entries()
        if not entries:
            return 0
        overview = self._library.author_overview(entries)
        suggestions = overview.get("suggestions") or []
        non_fuzzy: list[tuple[str, str]] = []
        src_counts: dict[str, int] = {}
        for s in suggestions:
            src = str(s.get("source") or "").strip()
            into = str(s.get("into") or "").strip()
            if not src or not into or src == "Без автора" or into == "Без автора":
                continue
            # Нечёткие совпадения («Алина» / «Арина», «Джоан» / «Джоанн») только предлагаются пользователю.
            if s.get("fuzzy") or author_merge.is_fuzzy_pair(src, into):
                continue
            skey = author_merge.alias_key(src)
            src_counts[skey] = src_counts.get(skey, 0) + 1
            non_fuzzy.append((src, into))
        merged = 0
        for src, into in non_fuzzy:
            if src_counts.get(author_merge.alias_key(src), 0) > 1:
                continue  # неоднозначные инициалы (например, подходят разным авторам) — только предлагать
            res = self.merge_authors([src], into, mark_verified=False)
            if res.get("ok"):
                merged += int(res.get("merged") or 0)
        return merged

    def link_library_works(self, entry_id: str, peer_id: str) -> dict:
        with self._book_save_lock:
            entries = self._list_library()
            by_id = {e["id"]: e for e in entries}
            source = by_id.get(entry_id, {})
            if peer_id not in source.get("work_candidate_ids", ()):
                return {"ok": False, "code": "invalid_candidate"}
            groups = {source["work_id"], by_id[peer_id]["work_id"]}
            members = {e["id"] for e in entries if e["work_id"] in groups}
            if not self._library.link_works(members, source["work_id"]):
                return {"ok": False, "code": "not_found"}
            return self.get_library()

    def get_library(self) -> dict:
        entries = self._list_library()
        conflict_ids = {
            str(e["format_conflict"].get("conflict_id"))
            for e in entries
            if isinstance(e.get("format_conflict"), dict) and e["format_conflict"].get("conflict_id")
        }
        return {
            "ok": True,
            "library": entries,
            "library_dir": self._settings.get("library_dir", ""),
            "author_suggestions": self._count_author_suggestions(entries),
            "format_conflicts": len(conflict_ids),
        }

    # -- Пакетный аудит паспортов очереди («Приёмка») ---------------------------------

    AUDIT_DEBOUNCE_SEC = 0.8

    def _qaudit_auto_enabled(self) -> bool:
        return bool(self._settings.get("auto_audit_queue_metadata", True)
                    and not os.environ.get("FB2_STUDIO_NO_AUTO_AUDIT"))

    def _schedule_queue_audit(self) -> None:
        """Автозапуск аудита после добавления файлов: debounce, не блокирует обработку."""
        if not self._qaudit_auto_enabled():
            return
        with self._qaudit_lock:
            if self._qaudit_timer is not None:
                self._qaudit_timer.cancel()
            token = object()
            timer = threading.Timer(self.AUDIT_DEBOUNCE_SEC, self._qaudit_autostart, args=(token,))
            timer.daemon = True
            self._qaudit_timer = timer
            self._qaudit_timer_token = token
        timer.start()

    def _qaudit_autostart(self, token: object) -> None:
        with self._qaudit_lock:
            if self._qaudit_timer_token is not token:
                return
            self._qaudit_timer = None
            self._qaudit_timer_token = None
        try:
            self.start_queue_metadata_audit(auto=True)
        except Exception as exc:
            _log.warning("Автозапуск аудита очереди не удался: %s", diag.mask_secrets(str(exc))[:200])

    def _qaudit_candidates(self, only_ids: list[str] | None = None) -> list[dict]:
        """Книги очереди для проверки: не в обработке, паспорт не подтверждён, предложение не применено."""
        with self._qaudit_lock:
            settled = set(self._qaudit["settled"])
        with self._queue_lock:
            items = list(self._queue)
        out = []
        for it in items:
            iid = str(it.get("id") or "")
            if only_ids is not None and iid not in only_ids:
                continue
            if it.get("status") in ("running", "error") or self._is_item_in_current_run(iid):
                continue
            if only_ids is None and (iid in settled or it.get("metadata_verified") or it.get("_pending_passport")):
                continue
            out.append(it)
        return out

    def start_queue_metadata_audit(self, ids: list | None = None, *, auto: bool = False) -> dict:
        """Запускает аудит очереди (новый запуск отменяет устаревший по ``seq``). Ответ — состояние."""
        if auto and not self._qaudit_auto_enabled():
            return self.get_queue_metadata_audit()
        only = [str(x) for x in ids] if isinstance(ids, list) and ids else None
        books = self._qaudit_candidates(only)
        if not books:
            with self._qaudit_lock:
                if not self._qaudit["running"]:
                    self._qaudit.update({"phase": "idle", "done": 0, "total": 0})
            return {"ok": True, **self._qaudit_snapshot()}
        ai = self._meta_ai_settings() if self._settings.get("use_ai", True) else None
        with self._qaudit_lock:
            self._qaudit["seq"] += 1
            seq = self._qaudit["seq"]
            keep = {k: v for k, v in self._qaudit["suggestions"].items()
                    if k not in {str(b.get("id")) for b in books} and k in self._items_by_id
                    and (ai or v["origin"] != maudit.ORIGIN_AI)}
            revisions = {str(b["id"]): b.get("_qaudit_revision", 0) for b in books
                         if only is not None or str(b["id"]) not in self._qaudit["settled"]}
            self._qaudit.update({
                "running": True, "phase": "reading", "done": 0, "total": 0, "suggestions": keep, "conflicts": [],
                "ai_used": bool(ai), "model": (ai or {}).get("model", ""), "error": "", "partial": False,
                "failed_batches": 0,
            })
        threading.Thread(target=self._qaudit_worker, args=(seq, revisions, ai, auto),
                         daemon=True, name="queue-meta-audit").start()
        self._qaudit_emit()
        return {"ok": True, **self._qaudit_snapshot()}

    def cancel_queue_metadata_audit(self) -> None:
        with self._qaudit_lock:
            self._qaudit["seq"] += 1
            for iid in self._qaudit["suggestions"]:
                it = self._items_by_id.get(iid)
                if it is not None:
                    it["_qaudit_revision"] = it.get("_qaudit_revision", 0) + 1
            self._qaudit.update({"running": False, "phase": "idle", "suggestions": {}, "conflicts": [],
                                 "ai_used": False, "model": "", "done": 0, "total": 0,
                                 "partial": False, "failed_batches": 0, "error": ""})
            if self._qaudit_timer is not None:
                self._qaudit_timer.cancel()
                self._qaudit_timer = None
                self._qaudit_timer_token = None
        self._qaudit_emit()

    def _qaudit_invalidate_item(self, item: dict, *, settled: bool = False) -> None:
        iid = str(item["id"])
        with self._qaudit_lock:
            item["_qaudit_revision"] = item.get("_qaudit_revision", 0) + 1
            invalid_conflicts = {c["conflict_id"] for c in self._qaudit["conflicts"] if iid in c["book_ids"]}
            for key, suggestion in list(self._qaudit["suggestions"].items()):
                if key == iid or suggestion.get("conflict_id") in invalid_conflicts:
                    self._qaudit["suggestions"].pop(key, None)
            self._qaudit["conflicts"] = [c for c in self._qaudit["conflicts"] if iid not in c["book_ids"]]
            if settled:
                self._qaudit["settled"].add(iid)
        self._qaudit_emit()

    def _qaudit_item_current(self, iid: str, revisions: dict[str, int]) -> bool:
        item = self._items_by_id.get(iid)
        return bool(item is not None and item.get("_qaudit_revision", 0) == revisions.get(iid)
                    and item.get("status") not in ("running", "error") and not self._is_item_in_current_run(iid))

    def _qaudit_current(self, seq: int) -> bool:
        with self._qaudit_lock:
            return self._qaudit["seq"] == seq

    def _qaudit_snapshot(self) -> dict:
        with self._qaudit_lock:
            st = self._qaudit
            order = {str(it.get("id")): n for n, it in enumerate(self._queue)}
            sugs = [dict(v) for k, v in st["suggestions"].items()
                    if self._qaudit_item_current(k, {k: v["revision"]})]
            alive = set(self._items_by_id)
            conflicts = [dict(c) for c in st["conflicts"] if any(i in alive for i in c.get("book_ids", []))]
            snap = {k: st[k] for k in ("running", "phase", "done", "total", "ai_used", "model", "error",
                                       "partial", "failed_batches")}
            self._qaudit_snapshot_id += 1
            snap["snapshot_id"] = self._qaudit_snapshot_id
        sugs.sort(key=lambda s: order.get(str(s.get("item_id")), 1 << 30))
        snap["suggestions"] = sugs
        snap["conflicts"] = conflicts
        snap["count"] = len(sugs)
        return snap

    def get_queue_metadata_audit(self) -> dict:
        return {"ok": True, **self._qaudit_snapshot()}

    def _qaudit_emit(self) -> None:
        snap = self._qaudit_snapshot()
        self._push_event({"type": "queue_meta_audit", **{k: snap[k] for k in (
            "snapshot_id", "running", "phase", "done", "total", "count", "ai_used", "error", "partial")}})

    def _qaudit_inputs(self, seq: int, item_ids: list[str]) -> list[maudit.AuditBookInput]:
        books: list[maudit.AuditBookInput] = []
        for iid in item_ids:
            if not self._qaudit_current(seq):
                return []
            it = self._items_by_id.get(iid)
            if it is None:
                continue
            # Обработанные книги читаем из памяти: исходный файл может в этот момент переименовываться
            # или перезаписываться при «Сохранить» (на Windows открытый файл блокирует os.replace).
            if it.get("status") != "pending" and it.get("editor_xml"):
                head = maudit.head_from_xml(str(it["editor_xml"]), str(it.get("path") or ""))
            elif it.get("status") == "pending":
                head = maudit.read_book_head(str(it.get("path") or ""))
            else:
                head = {"fmt": Path(str(it.get("path") or "")).suffix.lstrip(".").lower(),
                        "sample": "", "text_head": "", "cover_sha": ""}
            entry_id = it.get("library_id")
            entry = self._library.get_entry(entry_id) if entry_id and it.get("status") != "pending" else None
            passport = self._passport_current(it, entry)
            books.append(maudit.AuditBookInput(
                book_id=iid, **passport,
                fmt=head["fmt"], filename=str(it.get("name") or Path(str(it.get("path") or "")).name),
                sample=head["sample"], text_head=head["text_head"], cover_sha=head["cover_sha"], source="queue",
            ))
        return books

    def _qaudit_library_inputs(self, seq: int, queue_paths: set[str],
                              books: list[maudit.AuditBookInput]) -> tuple[list[maudit.AuditBookInput], list[str]]:
        """Книги библиотеки для детектора дублей и частотный список авторов для подсказки модели."""
        try:
            entries = self._library.list_entries()
        except Exception:
            return [], []
        # Заранее определяем, для каких названий и форматов нужен хеш обложки.
        wanted_covers: set[tuple[str, str]] = set()
        for book in books:
            fmt = book.fmt.strip().lower()
            if not book.cover_sha or fmt not in fmt_registry.OUTPUT_FORMATS:
                continue
            key = maudit.title_key(book.title)
            if len(key) >= 3:
                wanted_covers.update((key, alt) for alt in fmt_registry.OUTPUT_FORMATS if alt != fmt)
        lib: list[maudit.AuditBookInput] = []
        freq: dict[str, int] = {}
        for e in entries:
            author = str(e.get("author") or "")
            shown = lib_store.normalize_author_display(author)
            if shown and shown != author_merge.NO_AUTHOR:
                freq[shown] = freq.get(shown, 0) + 1
            if str(e.get("source_path") or "") in queue_paths:
                continue
            title = str(e.get("title") or "")
            fmt = str(e.get("out_format") or "").strip().lower()
            cover_sha = ""
            if wanted_covers and (maudit.title_key(title), fmt) in wanted_covers:
                if not self._qaudit_current(seq):
                    return [], []
                # Текст библиотечной книги остаётся в локальном кэше.
                cover_sha = str(self._lib_entry_head(e).get("cover_sha") or "")
            lib.append(maudit.AuditBookInput(
                book_id="lib:" + str(e.get("id") or ""), title=title, author=author,
                series=str(e.get("series") or ""), series_no=e.get("series_no"),
                fmt=fmt, filename=Path(str(e.get("source_path") or "")).name,
                cover_sha=cover_sha, source="library",
            ))
        names = [n for n, _c in sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))]
        return lib, names

    def _qaudit_store(self, seq: int, revisions: dict[str, int], sugs: list,
                      conflicts: list | None = None) -> None:
        with self._qaudit_lock:
            if self._qaudit["seq"] != seq:
                return
            if conflicts is not None:
                self._qaudit["conflicts"] = [
                    c.to_dict() for c in conflicts if all(
                        iid.startswith("lib:") or self._qaudit_item_current(iid, revisions) for iid in c.book_ids
                    )
                ]
            conflict_ids = {c["conflict_id"] for c in self._qaudit["conflicts"]}
            for s in sugs:
                if (not self._qaudit_item_current(s.book_id, revisions)
                        or (s.conflict_id and s.conflict_id not in conflict_ids)):
                    continue
                it = self._items_by_id.get(s.book_id) or {}
                self._qaudit["suggestions"][s.book_id] = {
                    **s.to_dict(), "item_id": s.book_id, "revision": revisions[s.book_id],
                    "name": str(it.get("name") or ""),
                }

    def _qaudit_ai_enabled(self, auto: bool) -> bool:
        return bool(self._settings.get("use_ai", True) and (not auto or self._qaudit_auto_enabled()))

    def _qaudit_worker(self, seq: int, revisions: dict[str, int], ai: dict | None, auto: bool) -> None:
        engine = None
        try:
            books = self._qaudit_inputs(seq, [iid for iid in revisions if self._qaudit_item_current(iid, revisions)])
            books = [b for b in books if self._qaudit_item_current(b.book_id, revisions)]
            if not books or not self._qaudit_current(seq):
                return
            q_paths = {str(self._items_by_id.get(b.book_id, {}).get("path") or "") for b in books}
            lib_books, canon = self._qaudit_library_inputs(seq, q_paths, books)
            if not self._qaudit_current(seq):
                return
            local, conflicts = maudit.audit_local(books, lib_books)
            local_by_id = {s.book_id: s for s in local}
            self._qaudit_store(seq, revisions, local, conflicts)
            batches = maudit.chunk_books(books)
            with self._qaudit_lock:
                if self._qaudit["seq"] != seq:
                    return
                self._qaudit.update({"phase": "ai" if ai else "local", "total": len(batches) if ai else 0, "done": 0})
            self._qaudit_emit()
            final: dict[str, maudit.AuditSuggestion | None] = dict(local_by_id)
            if ai:
                engine = bc.FB2RepairEngineV2()
                engine.ui_lang = self._lang()
                engine.reset_usage_tracking(ai["pricing"], model=ai["model"], provider_id=ai["provider_id"])
                engine._usage_sink = self._make_ledger_sink({"book_title": i18n.tr("state.audit_ledger_title", self._lang())})
                client = None
                for batch in batches:
                    if not self._qaudit_current(seq):
                        return
                    if not self._qaudit_ai_enabled(auto):
                        break
                    try:
                        batch = [b for b in batch if self._qaudit_item_current(b.book_id, revisions)]
                        if batch:
                            if client is None:
                                client = engine.make_client(ai["base_url"], api_key=ai["api_key"], timeout=ai["timeout"],
                                                            provider_id=ai["provider_id"])
                            if not self._qaudit_current(seq):
                                return
                            if not self._qaudit_ai_enabled(auto):
                                break
                            found = engine.audit_books_metadata_batch(
                                client, ai["model"], books=batch, canonical_authors=canon,
                                fast_no_think=ai["fast_no_think"],
                            )
                            if not self._qaudit_ai_enabled(auto):
                                break
                            for s in found:
                                final[s.book_id] = maudit.merge_suggestions(local_by_id.get(s.book_id), s)
                    except Exception as exc:
                        _log.warning("Пакетный аудит: запрос к ИИ не удался: %s", diag.mask_secrets(str(exc))[:200])
                        with self._qaudit_lock:
                            if self._qaudit["seq"] == seq:
                                self._qaudit["partial"] = True
                                self._qaudit["failed_batches"] += 1
                                self._qaudit["error"] = diag.mask_secrets(str(exc))[:160] or "ai_failed"
                    self._qaudit_store(seq, revisions, [s for s in final.values() if s is not None])
                    with self._qaudit_lock:
                        if self._qaudit["seq"] == seq:
                            self._qaudit["done"] += 1
                    self._qaudit_emit()
                if not self._qaudit_ai_enabled(auto):
                    with self._qaudit_lock:
                        if self._qaudit["seq"] != seq:
                            return
                        self._qaudit.update(ai_used=False, model="", done=0, total=0, partial=False,
                                            failed_batches=0, error="")
                        for iid in revisions:
                            self._qaudit["suggestions"].pop(iid, None)
                    final = dict(local_by_id)
            # конфликты форматов: только для книг без другого предложения
            for cs in maudit.conflict_suggestions(conflicts, books):
                if final.get(cs.book_id) is None:
                    final[cs.book_id] = cs
            self._qaudit_store(seq, revisions, [s for s in final.values() if s is not None], conflicts)
        except Exception as exc:
            _log.warning("Пакетный аудит очереди завершился ошибкой: %s", diag.mask_secrets(str(exc))[:200])
            with self._qaudit_lock:
                if self._qaudit["seq"] == seq:
                    self._qaudit["error"] = diag.mask_secrets(str(exc))[:160] or "audit_failed"
        finally:
            try:
                if engine is not None:
                    engine._close_active_http_client()
            except Exception:
                pass
            with self._qaudit_lock:
                mine = self._qaudit["seq"] == seq
                if mine:
                    self._qaudit.update({"running": False, "phase": "done"})
            if mine:
                self._qaudit_emit()

    # -- применение паспорта из аудита / «Паспорта пачки» --

    def _passport_current(self, item: dict | None, entry: dict | None) -> dict:
        it = item or {}
        src = entry if entry is not None else {
            key: it.get(f"book_{key}") for key in maudit.PASSPORT_FIELDS
        }
        cur = {key: str(src.get(key) or "") for key in ("title", "author", "series")}
        cur["series_no"] = src.get("series_no")
        pending = it.get("_pending_passport") or {}
        for key in ("title", "series", "series_no"):
            if key in pending:
                cur[key] = pending[key]
        if pending.get("author_parts"):
            cur["author"] = " ".join(p for p in pending["author_parts"] if p)
        return cur

    def _apply_pending_passport(self, item: dict) -> bool:
        """Конец обработки: паспорт, подтверждённый до обработки, ложится на готовую книгу (через SSOT)."""
        pend = item.pop("_pending_passport", None)
        if not isinstance(pend, dict):
            return False
        entry_id = str(item.get("library_id") or "")
        if item.get("status") != "done" or not entry_id:
            item["_pending_passport"] = pend  # обработка не удалась: пригодится при повторе
            return False
        try:
            with self._book_save_lock:
                if self._library.get_entry(entry_id) is None:
                    return False
                res = self._apply_book_metadata_locked(entry_id, pend, verified=True)
        except Exception as exc:
            _log.warning("Не удалось применить паспорт после обработки: %s", diag.mask_secrets(str(exc))[:200])
            item["_pending_passport"] = pend
            return False
        if res.get("ok"):
            item["book_title"] = str(pend.get("title") or item.get("book_title") or "")
            if pend.get("author_parts"):
                item["book_author"] = " ".join(p for p in pend["author_parts"] if p)
            return True
        item["_pending_passport"] = pend
        return False

    def _apply_author_alias_after_run(self, item: dict) -> bool:
        """Применяет правило автоподстановки автора из ``author_aliases.json`` к новой книге."""
        hint = str(item.pop("_alias_author_target", "") or "").strip()
        hint_src = str(item.pop("_alias_author_source", "") or "").strip()
        entry_id = str(item.get("library_id") or "")
        if not entry_id:
            return False
        try:
            aliases = self._library.author_aliases.aliases()
            dismissed_pairs = {
                frozenset(author_merge.alias_key(x) for x in pair)
                for pair in self._library.author_aliases.dismissed()
            }
        except Exception:
            aliases = {}
            dismissed_pairs = set()

        def _is_dismissed(a: str, b: str) -> bool:
            if not a or not b:
                return False
            return frozenset((author_merge.alias_key(a), author_merge.alias_key(b))) in dismissed_pairs

        with self._book_save_lock:
            entry = self._library.get_entry(entry_id)
            if entry is None:
                return False
            cur_author = str(entry.get("author") or "").strip()
            resolved = ""
            if cur_author and cur_author != author_merge.NO_AUTHOR:
                cand = author_merge.resolve_alias(cur_author, aliases)
                if (
                    cand
                    and cand != cur_author
                    and cand != author_merge.NO_AUTHOR
                    and not _is_dismissed(cur_author, cand)
                ):
                    resolved = cand
            if not resolved and hint and hint != cur_author and hint != author_merge.NO_AUTHOR:
                # Подсказка с этапа импорта применяется только если правило до сих пор активно и не отклонено.
                src_check = hint_src or cur_author
                live_target = author_merge.resolve_alias(src_check, aliases) if src_check else ""
                if (
                    live_target
                    and author_merge.alias_key(live_target) == author_merge.alias_key(hint)
                    and live_target != src_check
                    and not _is_dismissed(cur_author, live_target)
                    and not _is_dismissed(src_check, live_target)
                ):
                    resolved = live_target
            if not resolved:
                return False
            if author_merge.alias_key(resolved) == author_merge.alias_key(cur_author) and resolved == cur_author:
                return False
            parts = mfix.split_author(resolved)
            fn, mn, ln = parts
            first = f"{fn} {mn}".strip() if mn else fn
            prop = {
                "title": str(entry.get("title") or ""),
                "first_name": first,
                "last_name": ln,
                "exact": True,
                "author_parts": parts,
                "method": "alias",
                "confidence": 1.0,
            }
            res = self._apply_book_metadata_locked(
                entry_id, prop, verified=bool(entry.get("metadata_verified"))
            )
        if res.get("ok"):
            item["book_author"] = resolved
            return True
        return False

    def _qaudit_apply_row(self, row: dict) -> dict:
        lang = self._lang()
        item_id = str(row.get("item_id") or "")
        item = self._items_by_id.get(item_id) if item_id else None
        if "revision" in row and not self._qaudit_item_current(item_id, {item_id: row["revision"]}):
            return {"item_id": item_id, "ok": False, "code": "stale"}
        entry_id = str(item.get("library_id") or "") if item else str(row.get("entry_id") or "")
        entry = self._library.get_entry(entry_id) if entry_id else None
        if item is None and entry is None:
            return {"item_id": item_id, "ok": False, "code": "not_found",
                    "message": i18n.tr("state.item_not_in_queue", lang)}
        cur = self._passport_current(item, entry)
        raw = {k: row.get(k, cur[k]) for k in ("title", "series")}
        raw.update(author=row.get("author"), series_no=row.get("series_no"))
        vals, errors = mfix.sanitize_user_values(raw, current_author=cur["author"], lang=lang)
        if errors:
            return {"item_id": item_id, "entry_id": entry_id, "ok": False, "code": "invalid", "errors": errors}
        if "series_no" not in row and vals["series"]:
            vals["series_no"] = cur["series_no"]
        author = vals["author"] or ""
        if author in (cur["author"].strip(), lib_store.normalize_author_display(cur["author"])):
            author = ""
        unchanged = (
            vals["title"] == cur["title"].strip()
            and not author
            and vals["series"] == cur["series"].strip()
            and (vals["series_no"] or None) == (cur["series_no"] or None)
        )
        now_ms = int(time.time() * 1000)
        deferred = item is not None and (item.get("status") != "done" or self._is_item_in_current_run(item_id))
        if not deferred and entry is None:
            deferred = True
        mode = "verified" if unchanged else ("deferred" if deferred else "applied")
        if unchanged:
            if item is not None:
                item["metadata_verified"] = True
                item.pop("_meta_proposal", None)
            if entry is not None:
                self._library.patch_entry(entry_id, {"metadata_verified": True, "metadata_verified_at": now_ms})
            return {"item_id": item_id, "entry_id": entry_id, "ok": True, "mode": mode}
        parts = mfix.split_author(author) if author else (item or {}).get("_pending_passport", {}).get("author_parts")
        prop = {"title": vals["title"], "exact": True, "series": vals["series"], "series_no": vals["series_no"],
                "author_parts": parts, "first_name": " ".join(p for p in parts[:2] if p) if parts else "",
                "last_name": parts[2] if parts else "", "method": "audit", "confidence": 1.0}
        if not deferred:
            with self._book_save_lock:
                res = self._apply_book_metadata_locked(entry_id, prop, verified=True)
            if res.get("code") == "processing":
                deferred = True
            elif not res.get("ok"):
                return {"item_id": item_id, "entry_id": entry_id, "ok": False, "code": "apply_failed",
                        "message": str(res.get("message") or "")}
            else:
                mode = "applied"
                if item is not None:
                    item["book_title"] = vals["title"]
                    if author:
                        item["book_author"] = author
                return {"item_id": item_id, "entry_id": entry_id, "ok": True, "mode": mode,
                        "message": str(res.get("message") or "")}
        # книга ещё не обработана: паспорт запоминается и ляжет на готовую книгу после обработки
        item["_pending_passport"] = prop
        item["metadata_verified"] = True
        item["book_title"] = vals["title"]
        if author:
            item["book_author"] = author
        self._push_event({"type": "queue_item_meta", "item_id": item_id, "book_title": item["book_title"],
                          "book_author": item.get("book_author") or "",
                          "book_author_display": lib_store.normalize_author_display(item.get("book_author"))})
        return {"item_id": item_id, "ok": True, "mode": "deferred"}

    def apply_queue_metadata_audit(self, rows: list | None, finalize: bool = False, save_mode: str = "") -> dict:
        """«Применить выбранные» в «Паспорте пачки»: каждая строка — ``{item_id|entry_id, title, author, series, series_no}``.

        Применение — через ``_apply_book_metadata_locked`` (готовые книги) либо отложенно (книга ещё не
        обработана: паспорт ляжет после обработки). Паспорт становится подтверждённым. ``finalize=True`` —
        затем «Сохранить все готовые» (сценарий «Паспорт пачки» из «Сохранить все готовые»).
        """
        results = []
        row_entries = []
        for row in (rows if isinstance(rows, list) else []):
            if not isinstance(row, dict):
                continue
            eid = str(row.get("entry_id") or (self._items_by_id.get(str(row.get("item_id") or "")) or {}).get("library_id") or "")
            entry = self._library.get_entry(eid) if eid else None
            if entry is not None:
                row_entries.append(entry)
        no_room = self._passports_space_precheck(row_entries)
        if no_room is not None:
            return no_room  # ничего не записано
        for row in (rows if isinstance(rows, list) else []):
            if isinstance(row, dict):
                try:
                    with self._book_save_lock:
                        res = self._qaudit_apply_row(row)
                        results.append(res)
                        it = self._items_by_id.get(res.get("item_id"))
                        if res.get("ok") and it is not None:
                            self._qaudit_invalidate_item(it, settled=True)
                except Exception as exc:
                    _log.warning("Паспорт пачки: строка не применена: %s", type(exc).__name__)
                    results.append({"item_id": str(row.get("item_id") or ""), "ok": False, "code": "apply_failed"})
        out = {
            "ok": True, "results": results,
            "applied": sum(1 for r in results if r.get("ok")),
            "failed": sum(1 for r in results if not r.get("ok")),
            "library": self._list_library(), "queue": self._serialize_queue(),
            "audit": self._qaudit_snapshot(),
        }
        if finalize:
            # Пользователь только что подтвердил паспорта этих книг в «Паспорте пачки»: в режиме
            # «всегда» окно «Данные книги» для них не повторяется — один раз, только для этого
            # сохранения и только для строк, которые применились успешно.
            confirmed: set[str] = set()
            for r in results:
                if not r.get("ok"):
                    continue
                for key in ("item_id", "entry_id"):
                    v = str(r.get(key) or "")
                    if v:
                        confirmed.add(v)
            out["finalize"] = self.finalize_all_ready(save_mode, confirmed_ids=confirmed)
        return out

    # -- Слияние авторов ------------------------------------------------------------

    def _authors_reply(self, **extra) -> dict:
        entries = self._list_library()
        overview = self._library.author_overview(entries)
        return {
            "ok": True,
            "library": entries,
            "authors": overview,
            "author_suggestions": len(overview["suggestions"]),
            "author_ai": self._author_ai_snapshot(overview),
            **extra,
        }

    def _author_ai_snapshot(self, overview: dict) -> dict:
        """Состояние проверки ИИ + подсказки, актуальные после уже сделанных слияний (с кэшем на диске)."""
        cur_names = {str(a["name"]).casefold() for a in overview["authors"] if str(a.get("name") or "").strip()}
        names_hash = author_merge.author_names_hash(a["name"] for a in overview["authors"])
        cur_model = str(self._settings.get("model") or "").strip()
        with self._author_ai_lock:
            st = dict(self._author_ai)
            seq = int(st.get("seq") or 0)
            groups = list(st.pop("groups"))
            checked_names = set(st.pop("checked_names", ()) or ())
            model_stale = bool(cur_model and st.get("model") and st["model"] != cur_model)
            names_stale = bool(len(cur_names) < 2 or not checked_names or not (cur_names <= checked_names))
            if st.get("checked") and (names_stale or model_stale):
                st["checked"] = False
                groups = []
                self._author_ai.update({"checked": False, "groups": [], "checked_names": set()})
        if not st.get("running") and not st.get("checked") and not st.get("error") and names_hash and len(cur_names) >= 2:
            cached = self._library.author_ai_cache.get(names_hash, model=cur_model)
            if cached is not None:
                cached_groups = list(cached.get("groups") or [])
                cached_model = str(cached.get("model") or "")
                with self._author_ai_lock:
                    if (
                        int(self._author_ai.get("seq") or 0) == seq
                        and not self._author_ai.get("running")
                        and not self._author_ai.get("checked")
                        and not self._author_ai.get("error")
                    ):
                        groups = cached_groups
                        st["checked"] = True
                        st["model"] = cached_model
                        st["error"] = ""
                        self._author_ai.update({
                            "checked": True,
                            "model": cached_model,
                            "groups": list(groups),
                            "error": "",
                            "checked_names": set(cur_names),
                        })
                    else:
                        st = dict(self._author_ai)
                        groups = list(st.pop("groups"))
                        st.pop("checked_names", None)
        counts = {a["name"]: a["count"] for a in overview["authors"]}
        st.pop("seq", None)
        st["suggestions"] = author_merge.ai_suggestions(
            groups, counts, self._library.author_aliases.aliases(), self._library.author_aliases.dismissed()
        )
        return st

    def start_author_ai_check(self) -> dict:
        """Запускает проверку имён авторов моделью; ответ — состояние, дальше опрос ``get_author_overview``."""
        with self._author_ai_lock:
            already_running = bool(self._author_ai.get("running"))
        if already_running:
            return self._authors_reply()
        ai = self._meta_ai_settings()
        if not ai:
            return {"ok": False, "message": i18n.tr("state.author_check_model", self._lang())}
        entries = self._list_library()
        by_name: dict[str, dict] = {}
        for e in entries:
            name = str(e.get("author_group") or "")
            if not name or name == author_merge.NO_AUTHOR:
                continue
            rec = by_name.setdefault(name, {"count": 0, "titles": []})
            rec["count"] += 1
            title = str(e.get("title") or "").strip()
            if title and len(rec["titles"]) < 2:
                rec["titles"].append(title)
        chunks = author_merge.ai_chunks(by_name)
        if not chunks:
            return {"ok": False, "message": i18n.tr("state.authors_need_two", self._lang())}
        with self._author_ai_lock:
            if self._author_ai.get("running"):
                already_running = True
                seq = 0
            else:
                self._author_ai["seq"] += 1
                seq = self._author_ai["seq"]
                self._author_ai.update({
                    "running": True, "done": 0, "total": len(chunks), "groups": [],
                    "error": "", "model": ai["model"], "checked": False, "checked_names": set(),
                })
        if already_running:
            return self._authors_reply()
        try:
            self._library.author_ai_cache.clear()
        except Exception:
            pass
        threading.Thread(target=self._author_ai_worker, args=(seq, chunks, by_name, ai), daemon=True).start()
        return self._authors_reply()

    def _author_ai_worker(self, seq: int, chunks: list, by_name: dict, ai: dict) -> None:
        error = ""
        engine = None
        found: list[dict] = []
        is_current = False
        try:
            engine = bc.FB2RepairEngineV2()
            engine.reset_usage_tracking(ai["pricing"], model=ai["model"], provider_id=ai["provider_id"])
            engine._usage_sink = self._make_ledger_sink({"book_title": "Проверка авторов через ИИ"})
            client = engine.make_client(
                ai["base_url"], api_key=ai["api_key"], timeout=ai["timeout"], provider_id=ai["provider_id"]
            )
            for names in chunks:
                with self._author_ai_lock:
                    if self._author_ai.get("seq") != seq:
                        return
                id_to_name = {i: n for i, n in enumerate(names, 1)}
                items = [{"id": i, "name": n, "count": by_name[n]["count"], "titles": by_name[n]["titles"]}
                         for i, n in id_to_name.items()]
                raw = engine.compare_authors(client, ai["model"], items=items, fast_no_think=ai["fast_no_think"])
                found.extend(author_merge.parse_ai_groups(raw, id_to_name))
                with self._author_ai_lock:
                    if self._author_ai.get("seq") == seq:
                        self._author_ai["done"] += 1
                        self._author_ai["groups"] = list(found)
        except Exception as exc:
            error = diag.mask_secrets(str(exc))[:200] or "Запрос к модели не удался"
            _log.warning("Проверка авторов через ИИ не удалась: %s", error)
        finally:
            try:
                if engine is not None:
                    engine._close_active_http_client()
            except Exception:
                pass
            with self._author_ai_lock:
                is_current = self._author_ai.get("seq") == seq
                if is_current:
                    self._author_ai.update({
                        "running": False, "error": error, "checked": not error,
                        "groups": list(found),
                        "checked_names": {str(n).casefold() for n in by_name} if not error else set(),
                    })
            if is_current and not error:
                try:
                    self._library.author_ai_cache.save(
                        author_merge.author_names_hash(by_name.keys()), found, model=ai["model"]
                    )
                except Exception:
                    pass

    def get_author_overview(self) -> dict:
        """Окно «Авторы»: подсказки дублей, список авторов, уже сделанные слияния."""
        return self._authors_reply()

    def _entry_matches_author_source(self, entry: dict, source_keys: set[str], source_safe_keys: set[str]) -> bool:
        for raw in (entry.get("author_group"), entry.get("author_display"), entry.get("author")):
            s = str(raw or "").strip()
            if not s or s == author_merge.NO_AUTHOR:
                continue
            if author_merge.alias_key(s) in source_keys:
                return True
            sk = author_merge.safe_key(s)
            if sk and sk in source_safe_keys:
                return True
        return False

    def _clear_stale_queue_alias_hints(self) -> None:
        """Сбрасывает устаревшие подсказки псевдонимов на книгах очереди после отмены или отклонения."""
        try:
            aliases = self._library.author_aliases.aliases()
            dismissed_pairs = {
                frozenset(author_merge.alias_key(x) for x in pair)
                for pair in self._library.author_aliases.dismissed()
            }
        except Exception:
            return
        with self._queue_lock:
            for it in self._items_by_id.values():
                hint = str(it.get("_alias_author_target") or "").strip()
                if not hint:
                    continue
                src = str(it.get("_alias_author_source") or "").strip()
                live = author_merge.resolve_alias(src, aliases) if src else ""
                pair = frozenset((author_merge.alias_key(src), author_merge.alias_key(hint))) if src else frozenset()
                still_valid = bool(
                    src
                    and live
                    and live != src
                    and author_merge.alias_key(live) == author_merge.alias_key(hint)
                    and pair not in dismissed_pairs
                )
                if not still_valid:
                    it.pop("_alias_author_target", None)
                    it.pop("_alias_author_source", None)
                    if it.get("status") == "pending" and src and it.get("book_author") == hint:
                        it["book_author"] = src

    def _entry_author_matches_live(
        self, entry: dict, source_keys: set[str], source_safe_keys: set[str], live_aliases: dict[str, str],
    ) -> bool:
        prev_author = str(entry.get("author") or "").strip()
        author_disp = lib_store.normalize_author_display(prev_author)
        resolved_prev = (
            author_merge.resolve_alias(author_disp, live_aliases)
            if author_disp and author_disp != author_merge.NO_AUTHOR else author_disp
        )
        return self._entry_matches_author_source(
            {"author": prev_author, "author_display": author_disp, "author_group": resolved_prev},
            source_keys, source_safe_keys,
        )

    def _merge_author_candidate_locked(
        self, eid: str, *, target: str, target_key: str, first: str, last: str, parts: tuple,
        source_keys: set[str], source_safe_keys: set[str], live_aliases: dict[str, str],
    ) -> tuple[str, dict | None, str, bool]:
        entry = self._library.get_entry(eid, checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
        if entry is None or not self._entry_author_matches_live(entry, source_keys, source_safe_keys, live_aliases):
            return "skip", None, "", False, {}
        prev_author = str(entry.get("author") or "").strip()
        if prev_author == target or (
            prev_author and author_merge.alias_key(prev_author) == target_key
            and not author_merge._is_oblique_display(prev_author)
        ):
            return "skip", None, "", False, {}
        if self._entry_is_processing(eid, entry):
            return "processing", entry, prev_author, False, {}
        prop = {
            "title": str(entry.get("title") or ""), "first_name": first, "last_name": last,
            "exact": True, "author_parts": parts, "method": "merge", "confidence": 1.0,
        }
        return "ready", entry, prev_author, bool(entry.get("metadata_verified")), prop

    def merge_authors(self, sources: list | None, into: str, *, mark_verified: bool = True,
                      _resume: rec.Intent | None = None) -> dict:
        """Реальное слияние авторов: обновляет паспорта книг через SSOT, хранит батч-историю и правило на будущее.

        Журнал намерений (этап 18): пакет записывается до первой книги, каждая применённая книга
        добавляется в ``done_books``; повтор после обрыва (``_resume``) довершает остальные книги,
        алиасы и историю (батч с тем же id не дублируется). Книги, автора которых пользователь
        успел изменить, в источники не попадают и не перезаписываются.
        """
        gate = self._recovery_gate()
        if gate is not None:
            return gate
        names = [str(s or "").strip() for s in (sources or []) if str(s or "").strip()]
        target = str(into or "").strip()
        if not names or not target:
            return {"ok": False, "message": i18n.tr("state.merge_pick_pair", self._lang())}
        if target == "Без автора" or "Без автора" in names:
            return {"ok": False, "message": i18n.tr("state.merge_no_author", self._lang())}

        source_keys = {author_merge.alias_key(s) for s in names}
        source_safe_keys = {sk for s in names if (sk := author_merge.safe_key(s))}
        target_key = author_merge.alias_key(target)
        parts = mfix.split_author(target)
        fn, mn, ln = parts
        first = f"{fn} {mn}".strip() if mn else fn
        candidate_entries = [
            e for e in self._list_library()
            if e.get("id") and self._entry_matches_author_source(e, source_keys, source_safe_keys)
        ]
        candidate_ids = [str(e["id"]) for e in candidate_entries]
        no_room = self._passports_space_precheck(candidate_entries)
        if no_room is not None:
            return no_room  # ничего не записано: паспорта и файлы прежние
        live_aliases = self._library.author_aliases.aliases()
        batch_books, skipped_processing, failed = [], [], []
        intent = _resume
        if intent is None:
            merge_key = hashlib.sha1(json.dumps([sorted(names), target], ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
            try:
                intent = self._begin_intent(
                    "author_merge", f"merge:{merge_key}",
                    args={"sources": names, "into": target, "mark_verified": bool(mark_verified),
                          "plan": [{"id": str(e["id"]), "author": str(e.get("author") or "")} for e in candidate_entries],
                          "done_books": []},
                )
            except OSError as exc:
                return self._space_error_payload(exc)  # журнал не записан: паспорта и файлы прежние
        prior_books = [dict(b) for b in (intent.args.get("done_books") or [])]
        applied_n = 0

        for eid in candidate_ids:
            with self._book_save_lock:
                # Перечитываем актуальный паспорт под блокировкой, чтобы не перетереть параллельную правку.
                state, entry, prev_author, prev_verified, prop = self._merge_author_candidate_locked(
                    eid, target=target, target_key=target_key, first=first, last=ln, parts=parts,
                    source_keys=source_keys, source_safe_keys=source_safe_keys, live_aliases=live_aliases,
                )
                if state == "skip":
                    continue
                if state == "processing":
                    skipped_processing.append({"id": eid, "title": str(entry.get("title") or "")})
                    continue
                res = self._apply_book_metadata_locked(eid, prop, verified=(True if mark_verified else prev_verified))
            if res.get("code") == "processing":
                skipped_processing.append({"id": eid, "title": str(entry.get("title") or "")})
            elif res.get("ok"):
                done_book = {"entry_id": eid, "prev_author": prev_author, "new_author": target, "prev_verified": prev_verified}
                batch_books.append(done_book)
                intent.append_arg("done_books", done_book)
                durable.crash_point(f"merge.after_book_{applied_n}")
                applied_n += 1
            else:
                failed.append({"id": eid, "title": str(entry.get("title") or ""), "message": str(res.get("message") or "")})

        durable.crash_point("merge.before_alias")
        alias_changed = self._library.author_aliases.merge(names, target)
        all_books = prior_books + [b for b in batch_books if b["entry_id"] not in {p["entry_id"] for p in prior_books}]
        if all_books:
            self._library.author_aliases.record_batch(names, target, all_books, batch_id=intent.op_id)
        self._finish_intent(intent)  # книги, алиасы и история согласованы (о сбоях отдельных книг сообщает ответ)
        batch_books = all_books
        if not alias_changed and not batch_books and not skipped_processing:
            if failed:
                return {
                    **self._authors_reply(merged=0, updated_books=0, skipped_processing=skipped_processing, failed=failed),
                    "ok": False, "message": str(failed[0].get("message") or "Не удалось объединить авторов"),
                }
            return {"ok": False, "message": i18n.tr("state.merge_already", self._lang())}
        return self._authors_reply(
            merged=max(alias_changed, len(batch_books)), updated_books=len(batch_books),
            skipped_processing=skipped_processing, failed=failed,
        )

    def unmerge_author(self, name: str) -> dict:
        """Реальный откат слияния: возвращает паспорта книг по батч-истории (включая цепочки A→B→C)."""
        target_name = str(name or "").strip()
        tkey = author_merge.alias_key(target_name)
        all_history = self._library.author_aliases.batches()
        cur_aliases = self._library.author_aliases.aliases()
        is_source_alias = bool(tkey and tkey in cur_aliases)
        is_target_alias = bool(tkey and any(author_merge.alias_key(v) == tkey for v in cur_aliases.values()))

        # Если отменяют конечную цель C в цепочке A→B→C, снимаем также все входящие в неё правила (A, B).
        if is_target_alias and not is_source_alias:
            target_keys = {tkey} | {k for k, v in cur_aliases.items() if author_merge.alias_key(v) == tkey}
        else:
            target_keys = {tkey} if tkey else set()

        indexed_batches: list[tuple[int, dict]] = []
        for idx, b in enumerate(all_history):
            src_keys = {author_merge.alias_key(s) for s in (b.get("sources") or []) if str(s or "").strip()}
            into_key = author_merge.alias_key(str(b.get("into") or ""))
            if is_source_alias and not is_target_alias:
                matched = bool(src_keys & target_keys)
            else:
                matched = bool((src_keys & target_keys) or (into_key and into_key in target_keys))
            if matched:
                indexed_batches.append((idx, b))

        restored_books = 0
        skipped_processing: list[dict] = []
        skipped_changed: list[dict] = []
        failed: list[dict] = []
        remaining_books: dict[str, list[dict]] = {}
        prune_entries: dict[str, set[str]] = {}
        keep_sources: set[str] = set()
        restored_ids: set[str] = set()
        deferred_ids: set[str] = set()

        for hist_idx, batch in indexed_batches:
            bid = str(batch.get("id") or "")
            batch_sources = [str(s) for s in (batch.get("sources") or []) if str(s).strip()]
            for bk in (batch.get("books") or []):
                eid = str(bk.get("entry_id") or "")
                if not eid:
                    continue
                if eid in restored_ids:
                    # Книга уже откатилась в более раннем (целевом) батче этого же вызова (цепочка A→B→C при отмене C).
                    continue
                if eid in deferred_ids:
                    remaining_books.setdefault(bid, []).append(bk)
                    continue
                # Отслеживаем цепочку последующих слияний для этой книги (A→B→C):
                # если книга дошла до C через последующие батчи, её можно корректно откатить к A.
                expected_author = str(bk.get("new_author") or "").strip()
                downstream_bids: list[str] = []
                for later in all_history[hist_idx + 1:]:
                    lbid = str(later.get("id") or "")
                    for lbk in (later.get("books") or []):
                        if str(lbk.get("entry_id") or "") != eid:
                            continue
                        lprev = str(lbk.get("prev_author") or "").strip()
                        lnew = str(lbk.get("new_author") or "").strip()
                        if expected_author and lprev and author_merge.alias_key(lprev) == author_merge.alias_key(expected_author):
                            expected_author = lnew
                            if lbid:
                                downstream_bids.append(lbid)
                prev_author = str(bk.get("prev_author") or "").strip()
                if prev_author:
                    parts = mfix.split_author(prev_author)
                    fn, mn, ln = parts
                    first = f"{fn} {mn}".strip() if mn else fn
                else:
                    parts = None
                    first, ln = "", ""

                status = ""
                err_msg = ""
                entry_title = ""
                cur_author = ""
                with self._book_save_lock:
                    entry = self._library.get_entry(eid, checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
                    if entry is None:
                        continue
                    entry_title = str(entry.get("title") or "")
                    if self._entry_is_processing(eid, entry):
                        status = "processing"
                    else:
                        cur_author = str(entry.get("author") or "").strip()
                        if (
                            cur_author
                            and expected_author
                            and author_merge.alias_key(cur_author) != author_merge.alias_key(expected_author)
                        ):
                            status = "changed"
                        else:
                            prop = {
                                "title": entry_title,
                                "first_name": first,
                                "last_name": ln,
                                "exact": True,
                                "author_parts": parts,
                                "method": "unmerge",
                                "confidence": 1.0,
                            }
                            res = self._apply_book_metadata_locked(
                                eid, prop, verified=bool(bk.get("prev_verified", False))
                            )
                            if res.get("code") == "processing":
                                status = "processing"
                            elif res.get("ok"):
                                status = "ok"
                            else:
                                status = "failed"
                                err_msg = str(res.get("message") or "")

                if status == "processing":
                    deferred_ids.add(eid)
                    skipped_processing.append({"id": eid, "title": entry_title})
                    remaining_books.setdefault(bid, []).append(bk)
                    if prev_author:
                        keep_sources.add(prev_author)
                    keep_sources.update(batch_sources)
                    if target_name and is_source_alias:
                        keep_sources.add(target_name)
                elif status == "changed":
                    deferred_ids.add(eid)
                    skipped_changed.append({"id": eid, "title": entry_title, "author": cur_author})
                    remaining_books.setdefault(bid, []).append(bk)
                elif status == "ok":
                    restored_ids.add(eid)
                    restored_books += 1
                    for dbid in downstream_bids:
                        prune_entries.setdefault(dbid, set()).add(eid)
                elif status == "failed":
                    deferred_ids.add(eid)
                    failed.append({"id": eid, "title": entry_title, "message": err_msg})
                    remaining_books.setdefault(bid, []).append(bk)
                    if prev_author:
                        keep_sources.add(prev_author)
                    keep_sources.update(batch_sources)
                    if target_name and is_source_alias:
                        keep_sources.add(target_name)

        if indexed_batches or prune_entries:
            self._library.author_aliases.remove_batches(
                [b["id"] for _, b in indexed_batches],
                remaining_books=remaining_books,
                prune_entries=prune_entries,
            )
        removed = self._library.author_aliases.unmerge(target_name, keep_sources=keep_sources)
        if is_source_alias and not is_target_alias and removed:
            old_target = cur_aliases.get(tkey, "")
            old_tkey = author_merge.alias_key(old_target) if old_target else ""
            if old_tkey:
                rem_batches = self._library.author_aliases.batches()
                to_repoint: list[str] = []
                for k, v in cur_aliases.items():
                    if k == tkey or author_merge.alias_key(v) != old_tkey:
                        continue
                    if any(
                        author_merge.alias_key(rb.get("into", "")) == tkey
                        and k in {author_merge.alias_key(s) for s in (rb.get("sources") or []) if str(s or "").strip()}
                        for rb in rem_batches
                    ):
                        to_repoint.append(k)
                if to_repoint:
                    self._library.author_aliases.repoint_aliases(to_repoint, target_name)
        self._clear_stale_queue_alias_hints()
        if not removed and not restored_books and not skipped_processing:
            if failed:
                return {
                    **self._authors_reply(
                        removed=0,
                        restored_books=0,
                        skipped_processing=skipped_processing,
                        skipped_changed=skipped_changed,
                        failed=failed,
                    ),
                    "ok": False,
                    "message": str(failed[0].get("message") or "Не удалось отменить слияние"),
                }
            if skipped_changed:
                return {
                    **self._authors_reply(
                        removed=0,
                        restored_books=0,
                        skipped_processing=skipped_processing,
                        skipped_changed=skipped_changed,
                        failed=failed,
                    ),
                    "ok": False,
                    "message": i18n.tr("state.author_changed_manually", self._lang()),
                }
            return {"ok": False, "message": i18n.tr("state.author_no_merges", self._lang())}
        return self._authors_reply(
            removed=max(removed, restored_books),
            restored_books=restored_books,
            skipped_processing=skipped_processing,
            skipped_changed=skipped_changed,
            failed=failed,
        )

    def dismiss_author_suggestion(self, a: str, b: str) -> dict:
        """«Это разные люди»: пару больше не предлагаем."""
        if not str(a or "").strip() or not str(b or "").strip():
            return {"ok": False, "message": i18n.tr("state.author_pair_missing", self._lang())}
        self._library.author_aliases.dismiss(str(a), str(b))
        self._clear_stale_queue_alias_hints()
        return self._authors_reply()

    # -- Журнал расходов ------------------------------------------------------------

    def _make_ledger_sink(self, item: dict):
        """Приёмник приростов расходов движка: по одной записи журнала на запрос к модели."""
        job_id = uuid.uuid4().hex[:12]
        counter = itertools.count(1)
        ledger = self._ledger

        def sink(ev: dict) -> None:
            path_s = str(item.get("path") or "")
            book_id = str(item.get("library_id") or (lib_store.make_entry_id(Path(path_s)) if path_s else ""))
            title = str(item.get("book_title") or "").strip() or (Path(path_s).stem if path_s else "")
            ledger.append(
                usage_ledger.make_event(
                    event_id=f"{job_id}-{next(counter)}",
                    book_id=book_id,
                    book_title=title,
                    book_sha256=str(item.get("source_sha256") or ""),
                    job_id=job_id,
                    stage=usage_ledger.normalize_stage(str(ev.get("stage_label") or "")),
                    provider=str(ev.get("provider_id") or ""),
                    model=str(ev.get("model") or ""),
                    requests=1,
                    tokens_in=int(ev.get("tokens_in") or 0),
                    tokens_out=int(ev.get("tokens_out") or 0),
                    tokens_cached=int(ev.get("tokens_cached") or 0),
                    cost_usd=ev.get("cost_usd"),
                    cost_exact=bool(ev.get("cost_exact")),
                    estimated=bool(ev.get("estimated")),
                    source=usage_ledger.SOURCE_LOCAL if ev.get("is_local") else usage_ledger.SOURCE_OWN_KEY,
                    app=app_meta.APP_VERSION,
                )
            )

        return sink

    @staticmethod
    def _usage_opts(opts: dict | None) -> dict:
        o = opts if isinstance(opts, dict) else {}
        period = str(o.get("period") or "30d")
        if period not in ("7d", "30d", "all"):
            period = "30d"
        bucket = str(o.get("bucket") or "auto")
        if bucket not in ("auto", "day", "week", "month"):
            bucket = "auto"
        try:
            tz = int(o.get("tz_offset_min"))
        except (TypeError, ValueError):
            tz = usage_ledger.local_tz_offset_minutes()
        tz = max(-14 * 60, min(14 * 60, tz))
        return {"period": period, "bucket": bucket, "tz_offset_min": tz, "book_id": str(o.get("book_id") or "")}

    def get_usage_stats(self, opts: dict | None = None) -> dict:
        """Агрегаты расходов для окна «Расходы» (по дням, книгам, моделям)."""
        o = self._usage_opts(opts)
        try:
            events = self._ledger.read_events()
            data = usage_ledger.aggregate(
                events,
                period=o["period"],
                bucket=o["bucket"],
                tz_offset_min=o["tz_offset_min"],
                book_id=o["book_id"],
            )
        except Exception:
            _log.warning("Не удалось прочитать журнал расходов")
            return {"ok": False, "message": i18n.tr("state.usage_read_failed", self._lang())}
        by_id = {str(e.get("id") or ""): e for e in self._library.list_entries()}
        for row in data["books"]:
            entry = by_id.get(row["book_id"])
            row["edits"] = int(entry.get("accepted_count") or 0) if entry else 0
            row["in_library"] = entry is not None
            if entry and entry.get("title"):
                row["title"] = str(entry.get("title"))
        if o["book_id"]:
            entry = by_id.get(o["book_id"])
            data["book_title"] = str((entry or {}).get("title") or (data["books"][0]["title"] if data["books"] else ""))
        data["ok"] = True
        return data

    def pick_library_dir(self) -> dict:
        if self._native_bridge is None:
            return {"ok": False, "cancelled": True}
        chosen_raw = self._native_bridge.pick_library_dir()
        if not chosen_raw:
            return {"ok": True, "cancelled": True}
        chosen = str(Path(chosen_raw[0])) if isinstance(chosen_raw, (list, tuple)) else str(Path(chosen_raw))
        self._settings = self._store.save({"library_dir": chosen})
        return {"ok": True, "library_dir": chosen, "settings": dict(self._settings)}

    # -- Исправление названий, авторов и серий (этап 3) -----------------------------

    def _passport_space_block(self, entry_id: str, edit_p: Path, export_to: Path | None, out_fmt: str,
                              is_native: bool) -> str:
        """Причина («» — места хватает), по которой паспорт нельзя записать в файл: нужное место на томе.

        Паспорт при этом не теряется: XML и сессия уже обновлены, книга помечается «Не сохранено».
        """
        plan = diskspace.SpacePlan()
        if not self._passport_space_book(plan, entry_id, edit_p, export_to, out_fmt, is_native):
            return ""
        verdict = diskspace.check(plan)
        if verdict.ok:
            return ""
        text = diskspace.verdict_message(verdict, self._lang())
        return text[:1].lower() + text[1:]

    def _passport_space_book(self, plan: diskspace.SpacePlan, entry_id: str, edit_p: Path,
                             export_to: Path | None, out_fmt: str, is_native: bool) -> bool:
        """Добавляет в план запись паспорта одной книги; False — размер файла не прочитать."""
        try:
            size = int(edit_p.stat().st_size)
        except OSError:
            return False
        need = plan.book(entry_id)
        need.add_file(edit_p, size)  # .tmp рядом + замена
        if not is_native:
            need.add_new_file(self._meta_backup_path(entry_id), size)  # копия для отката паспорта
        if export_to is not None:
            need.add_file(export_to, diskspace.result_bytes(size, out_fmt))
        return True

    def _passports_space_precheck(self, entries: list[dict]) -> dict | None:
        """До пакетной записи паспортов (слияние авторов, «Паспорт пачки»): хватит ли места на томах.

        ``None`` — можно начинать (недоступные тома проверит запись каждой книги отдельно).
        """
        plan = diskspace.SpacePlan()
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            if entry.get("status") == "done" and not entry.get("finalized"):
                continue  # черновик: паспорт уходит в сессию и рабочие копии, не в готовый файл
            edit_p, export_to, out_fmt, blocked = self._meta_edit_target(entry)
            if blocked or edit_p is None:
                continue
            is_native = (fmt_registry.normalize_pipeline_mode(entry.get("pipeline_mode"))
                         == fmt_registry.PIPELINE_NATIVE_EPUB)
            self._passport_space_book(plan, str(entry["id"]), edit_p, export_to, out_fmt, is_native)
        verdict = diskspace.check(plan, workers=1)
        if verdict.status == "not_enough":
            return diskspace.verdict_payload(verdict, self._lang())
        return None

    def _meta_backup_path(self, entry_id: str) -> Path:
        return Path(self._library.data_dir) / "meta_backups" / f"{lib_store.sanitize_fs_name(entry_id, 'book')}.fb2"

    def _meta_entry_file(self, entry: dict) -> Path | None:
        work = str(entry.get("work_path") or "")
        if work and Path(work).is_file():
            return Path(work)
        for key in ("output_path", "backup_path", "source_path"):
            p = str(entry.get(key) or "")
            if p and Path(p).is_file() and Path(p).suffix.lower() == ".fb2":
                return Path(p)
        return None

    def _meta_sample(self, entry: dict) -> str:
        """Начало книги для запроса к ИИ: аннотация + первые символы текста (без картинок)."""
        path = self._meta_entry_file(entry)
        if path is None:
            return ""
        try:
            full_xml, _enc = FB2Document.load(path).xml_with_encoding()
            stripped, _bins = pv.strip_binaries_for_editor(full_xml)
            parser = etree.XMLParser(recover=True, resolve_entities=False, huge_tree=True)
            root = etree.fromstring(stripped.encode("utf-8"), parser)
            if root is None:
                return ""
            ann = root.find(f".//{core.F}title-info/{core.F}annotation")
            ann_txt = " ".join("".join(ann.itertext()).split())[:500] if ann is not None else ""
            body = bc.FB2RepairEngineV2._body_sample(root, 1500)
            return (f"Аннотация: {ann_txt}\n\n" if ann_txt else "") + body
        except Exception:
            return ""

    @staticmethod
    def _meta_view(entry: dict) -> dict:
        fix = entry.get("metadata_fix") if isinstance(entry.get("metadata_fix"), dict) else None
        return {
            "id": entry.get("id"),
            "title": str(entry.get("title") or ""),
            "author": str(entry.get("author") or ""),
            "series": str(entry.get("series") or ""),
            "series_no": entry.get("series_no"),
            "state": str((fix or {}).get("state") or ""),
        }

    def _meta_candidates(self, ids: list[str] | None) -> list[dict]:
        entries = self._list_library()
        out = []
        for e in entries:
            eid = str(e.get("id") or "")
            if ids is not None and eid not in ids:
                continue
            if self._running and self._processing_entry_match(eid, str(e.get("source_path") or "")) is not None:
                continue
            fix = e.get("metadata_fix") if isinstance(e.get("metadata_fix"), dict) else None
            if ids is None:
                stem = Path(str(e.get("source_path") or "")).stem
                has_conflict = isinstance(e.get("format_conflict"), dict)
                if not has_conflict and not mfix.is_open_suspect(fix, e.get("title"), e.get("author"), stem, checked_at=e.get("metadata_checked_at") or 0, checked_sig=str(e.get("metadata_checked_sig") or ""), ignored_sig=str(e.get("metadata_ignored_sig") or "")):
                    continue
            out.append(e)
        return out

    def _meta_ai_settings(self) -> dict | None:
        """Параметры ИИ для разовых запросов; ``None``, если модель не настроена."""
        provider_id = self._current_provider_id()
        model = str(self._settings.get("model") or "").strip()
        if not model:
            return None
        base_url = aip.normalize_provider_url(provider_id, self._settings.get("base_url", ""))
        api_key = (self._settings.get("api_key") or "").strip()
        is_local = bool(aip.get_provider_def(provider_id).get("is_local", False) or aip.is_local_url(base_url))
        if not api_key and not is_local:
            return None
        return {
            "provider_id": provider_id,
            "model": model,
            "base_url": base_url,
            "api_key": api_key,
            "timeout": min(float(self._settings.get("timeout", 120)), 120.0),
            "pricing": self._current_pricing(provider_id, model),
            "fast_no_think": bool(self._settings.get("fast_no_think", True)),
        }

    def start_metadata_scan(self, ids: list | None = None) -> dict:
        with self._meta_lock:
            if self._meta_scan.get("running"):
                return {"ok": True, **self._meta_scan_snapshot_unlocked()}
        wanted = [str(x) for x in ids] if isinstance(ids, list) and ids else None
        candidates = self._meta_candidates(wanted)
        ai = self._meta_ai_settings()
        with self._meta_lock:
            self._meta_seq += 1
            seq = self._meta_seq
            self._meta_scan = {
                "running": True, "done": 0, "total": len(candidates), "results": [], "conflicts": [],
                "ai_used": bool(ai), "model": (ai or {}).get("model", ""), "error": "", "seq": seq,
            }
        threading.Thread(target=self._meta_scan_worker, args=(seq, candidates, ai), daemon=True).start()
        return {"ok": True, **self._meta_scan_snapshot()}

    def _meta_scan_snapshot_unlocked(self) -> dict:
        s = dict(self._meta_scan)
        s["results"] = list(s.get("results") or [])
        s["conflicts"] = list(s.get("conflicts") or [])
        s["write_to_file"] = bool(self._settings.get("metadata_write_to_file"))
        return s

    def _meta_scan_snapshot(self) -> dict:
        with self._meta_lock:
            return self._meta_scan_snapshot_unlocked()

    def get_metadata_scan(self) -> dict:
        return {"ok": True, **self._meta_scan_snapshot()}

    # ------------------------------------------------------------------ проверка целостности (этап 17)

    def start_integrity_check(self, ids: list | None = None) -> dict:
        """Запускает фоновую read-only проверку библиотеки (повторный вызов во время работы возвращает текущее состояние)."""
        lang = self._lang()
        wanted = [str(x).strip() for x in ids if str(x).strip()] if isinstance(ids, list) and ids else None
        with self._integrity_lock:
            if self._integrity_state.get("running"):
                return {"ok": True, **lib_integrity.localize_report(self._integrity_state, lang)}
            self._integrity_seq += 1
            seq = self._integrity_seq
            cancel_ev = threading.Event()
            self._integrity_cancel = cancel_ev
            snap = lib_integrity.empty_state(lang)
            snap["running"] = True
            snap["phase"] = "books"
            snap["started_at"] = time.time()
            self._integrity_state = snap
            th = threading.Thread(
                target=self._integrity_worker,
                args=(seq, cancel_ev, wanted),
                daemon=True,
                name=f"integrity-check-{seq}",
            )
            self._integrity_thread = th
        th.start()
        return {"ok": True, **lib_integrity.localize_report(snap, lang)}

    def get_integrity_check(self) -> dict:
        """Возвращает текущий снимок проверки целостности без дискового IO."""
        lang = self._lang()
        with self._integrity_lock:
            snap = dict(self._integrity_state)
        return {"ok": True, **lib_integrity.localize_report(snap, lang)}

    def _integrity_dirs(self) -> tuple[Path, Path | None]:
        lib = self._settings.get("library_dir") or lib_store.get_default_library_output_dir()
        return Path(self._library.data_dir), (Path(lib) if lib else None)

    def integrity_cleanup(self, paths: list | None = None) -> dict:
        """Убирает в корзину лишние файлы, найденные проверкой целостности (после повторной проверки каждого пути)."""
        if self._running:
            return {"ok": False, "message": i18n.tr("state.integrity_busy_processing", self._lang())}
        wanted = [str(x) for x in paths if str(x).strip()] if isinstance(paths, list) else []
        if not wanted:
            return {"ok": False, "message": i18n.tr("state.integrity_no_selection", self._lang())}
        with self._integrity_lock:
            if self._integrity_state.get("running"):
                return {"ok": False, "message": i18n.tr("state.integrity_still_running", self._lang())}
        data_dir, lib_dir = self._integrity_dirs()
        res = lib_integrity_cleanup.cleanup(data_dir, lib_dir, wanted, lang=self._lang())
        _log.info("Уборка по проверке целостности: в корзину %d, пропущено %d, ошибок %d",
                  len(res["moved"]), len(res["skipped"]), len(res["errors"]))
        return {"ok": True, **res}

    def integrity_reveal(self, path: str) -> dict:
        data_dir, lib_dir = self._integrity_dirs()
        target = lib_integrity_cleanup.revealable(data_dir, lib_dir, str(path or ""), self._lang())
        if target is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        ok, msg = self._open_path_in_explorer(target, select_file=True)
        return {"ok": bool(ok), "message": msg}

    def cancel_integrity_check(self) -> dict:
        """Запрашивает отмену активной проверки целостности."""
        lang = self._lang()
        with self._integrity_lock:
            if self._integrity_cancel is not None and self._integrity_state.get("running"):
                self._integrity_cancel.set()
                self._integrity_state = {**self._integrity_state, "cancelling": True}
            snap = dict(self._integrity_state)
        return {"ok": True, **lib_integrity.localize_report(snap, lang)}

    def _integrity_worker(self, seq: int, cancel_event: threading.Event, ids: list[str] | None) -> None:
        started_at = time.time()
        last_emit = 0.0
        library_dir = self._settings.get("library_dir") or lib_store.get_default_library_output_dir()
        data_dir = self._library.data_dir

        def on_progress(snap: dict) -> None:
            nonlocal last_emit
            with self._integrity_lock:
                if self._integrity_seq != seq:
                    return
                updated = dict(snap)
                updated["started_at"] = started_at
                if not updated.get("running"):
                    updated["finished_at"] = time.time()
                self._integrity_state = updated
            now = time.monotonic()
            if updated.get("running") and (now - last_emit >= 0.15 or updated.get("done") == updated.get("total")):
                last_emit = now
                self._push_event({
                    "type": "integrity_progress",
                    "done": int(updated.get("done") or 0),
                    "total": int(updated.get("total") or 0),
                    "phase": str(updated.get("phase") or "books"),
                    "cancelling": bool(updated.get("cancelling")),
                })

        try:
            final = lib_integrity.run_integrity_check(
                data_dir,
                library_dir,
                entry_ids=ids,
                cancel_event=cancel_event,
                on_progress=on_progress,
                lang=self._lang(),
            )
            with self._integrity_lock:
                if self._integrity_seq != seq:
                    return
                final["started_at"] = started_at
                final["finished_at"] = time.time()
                self._integrity_state = final
            summ = final.get("summary") or {}
            _log.info(
                "Проверка целостности завершена (cancelled=%s, total=%s, ok=%s, warn=%s, err=%s, unavail=%s, extras=%s, intents=%s)",
                bool(final.get("cancelled")),
                summ.get("total", 0),
                summ.get("ok", 0),
                summ.get("warning", 0),
                summ.get("error", 0),
                summ.get("unavailable", 0),
                summ.get("extras", 0),
                summ.get("intents", 0),
            )
            self._push_event({
                "type": "integrity_done",
                "cancelled": bool(final.get("cancelled")),
                "summary": dict(summ),
            })
        except Exception as exc:
            _log.warning("Ошибка проверки целостности: %s", exc)
            with self._integrity_lock:
                if self._integrity_seq != seq:
                    return
                cur = dict(self._integrity_state)
                cur["running"] = False
                cur["cancelling"] = False
                cur["phase"] = "error"
                cur["error"] = diag.mask_secrets(f"{type(exc).__name__}: {exc}")
                cur["finished_at"] = time.time()
                self._integrity_state = cur
            self._push_event({"type": "integrity_done", "cancelled": False, "error": cur["error"]})

    @staticmethod
    def _audit_sug_to_meta_result(entry: dict, sug: maudit.AuditSuggestion, *, ai_failed: bool = False) -> dict:
        p = sug.proposed or {}
        title = str(p.get("title") or entry.get("title") or "")
        author = str(p.get("author") or "").strip()
        fn, mn, ln = mfix.split_author(author) if author else ("", "", "")
        first = f"{fn} {mn}".strip() if mn else fn
        series = str(p.get("series") or "").strip()
        series_no = p.get("series_no")
        if sug.origin == maudit.ORIGIN_AI:
            method = "ai"
            auto = float(sug.confidence or 0.0) >= 0.8
        elif sug.origin == maudit.ORIGIN_DUPLICATE:
            method = "duplicate"
            auto = False
        else:
            method = "clean"
            auto = False
        notes = [sug.reason] if sug.reason else []
        return {
            **StudioService._meta_view(entry),
            "kind": sug.kind,
            "origin": sug.origin,
            "reason": sug.reason,
            "conflict_id": sug.conflict_id,
            "proposal": {
                "title": title,
                "first_name": first,
                "last_name": ln,
                "author": author,
                "series": series,
                "series_no": series_no,
                "confidence": round(float(sug.confidence or 0.0), 2),
                "method": method,
                "notes": notes,
            },
            "auto": auto,
            "ai_failed": ai_failed,
        }

    def _meta_scan_worker(self, seq: int, candidates: list[dict], ai: dict | None) -> None:
        error = ""
        engine = None
        client = None
        try:
            try:
                lib_entries = self._library.list_entries()
            except Exception:
                lib_entries = []
            by_eid = {str(e.get("id") or ""): e for e in candidates}
            inputs_by_id: dict[str, maudit.AuditBookInput] = {}
            cand_inputs: list[maudit.AuditBookInput] = []
            local_map: dict[str, maudit.AuditSuggestion] = {}
            lib_author_fallback: dict[str, dict] = {}

            for entry in candidates:
                with self._meta_lock:
                    if self._meta_scan.get("seq") != seq:
                        return
                eid = str(entry.get("id") or "")
                title = str(entry.get("title") or "")
                author = str(entry.get("author") or "")
                series = str(entry.get("series") or "")
                stem = Path(str(entry.get("source_path") or "")).stem
                head = self._lib_entry_head(entry)
                sample = str(head.get("sample") or "") or (self._meta_sample(entry) if ai else "")
                fmt = str(entry.get("out_format") or head.get("fmt") or "").lower()
                inp = maudit.AuditBookInput(
                    book_id=eid,
                    title=title,
                    author=author,
                    series=series,
                    series_no=entry.get("series_no"),
                    fmt=fmt,
                    filename=Path(str(entry.get("source_path") or entry.get("output_path") or "")).name,
                    sample=sample,
                    text_head=str(head.get("text_head") or ""),
                    cover_sha=str(head.get("cover_sha") or ""),
                    source="library",
                )
                inputs_by_id[eid] = inp
                cand_inputs.append(inp)
                loc = maudit.local_suggestion(inp)
                if loc is not None:
                    local_map[eid] = loc
                library_author = self._find_library_author_match(author)
                if not library_author and (mfix.blank_author(author) or mfix.has_oblique_author(author)):
                    library_author = mfix.find_library_author_for_book(
                        lib_entries, title=title, series=series, stem=stem, exclude_id=eid
                    )
                if library_author:
                    prop = mfix.build_proposal(
                        current_title=title, current_author=author, stem=stem, ai=None,
                        library_author=library_author, web_author="",
                    )
                    if prop is not None:
                        lib_author_fallback[eid] = {
                            **self._meta_view(entry),
                            "kind": maudit.KIND_AUTHOR_VARIANT,
                            "origin": maudit.ORIGIN_LOCAL,
                            "reason": "Автор найден в библиотеке",
                            "conflict_id": "",
                            "proposal": {
                                "title": prop.title, "first_name": prop.first_name, "last_name": prop.last_name,
                                "author": prop.author, "series": prop.series, "series_no": prop.series_no,
                                "confidence": round(prop.confidence, 2), "method": prop.method, "notes": prop.notes,
                            },
                            "auto": mfix.is_auto_applicable(prop),
                            "ai_failed": False,
                        }

            # Конфликты форматов по всей библиотеке (для кандидатов)
            all_lib_conflicts = self._library_format_conflicts(lib_entries) if lib_entries else []
            cand_id_set = set(by_eid)
            relevant_conflicts = [c for c in all_lib_conflicts if any(bid in cand_id_set for bid in c.book_ids)]
            all_lib_inputs: list[maudit.AuditBookInput] = list(cand_inputs)
            for e in lib_entries:
                eid = str(e.get("id") or "")
                if eid in inputs_by_id:
                    continue
                if not any(eid in c.book_ids for c in relevant_conflicts):
                    continue
                all_lib_inputs.append(maudit.AuditBookInput(
                    book_id=eid,
                    title=str(e.get("title") or ""),
                    author=str(e.get("author") or ""),
                    series=str(e.get("series") or ""),
                    series_no=e.get("series_no"),
                    fmt=str(e.get("out_format") or "").lower(),
                    filename=Path(str(e.get("source_path") or "")).name,
                    source="library",
                ))
            conflict_sugs = {
                s.book_id: s
                for s in maudit.conflict_suggestions(relevant_conflicts, all_lib_inputs, sources=("library",))
                if s.book_id in cand_id_set
            }

            ai_map: dict[str, maudit.AuditSuggestion] = {}
            ai_failed_ids: set[str] = set()
            if ai and cand_inputs:
                canon_authors = maudit.canonical_author_list(
                    [str(e.get("author_group") or e.get("author") or "") for e in lib_entries]
                )
                try:
                    engine = bc.FB2RepairEngineV2()
                    engine.reset_usage_tracking(ai["pricing"], model=ai["model"], provider_id=ai["provider_id"])
                    client = engine.make_client(
                        ai["base_url"], api_key=ai["api_key"], timeout=ai["timeout"], provider_id=ai["provider_id"]
                    )
                    for batch in maudit.chunk_books(cand_inputs):
                        with self._meta_lock:
                            if self._meta_scan.get("seq") != seq:
                                return
                        first_e = by_eid.get(batch[0].book_id, {})
                        engine._usage_sink = self._make_ledger_sink({
                            "library_id": batch[0].book_id,
                            "book_title": f"Паспорта книг ({len(batch)})" if len(batch) > 1 else str(first_e.get("title") or ""),
                            "path": str(first_e.get("source_path") or ""),
                        })
                        try:
                            sugs, _usage = engine.audit_books_metadata_batch(
                                client, ai["model"], batch, canonical_authors=canon_authors,
                                fast_no_think=ai["fast_no_think"],
                            )
                            for s in sugs:
                                ai_map[s.book_id] = s
                        except Exception as exc:
                            for b in batch:
                                ai_failed_ids.add(b.book_id)
                            _log.warning("Пакетный аудит библиотеки не удался: %s", diag.mask_secrets(str(exc))[:200])
                except Exception as exc:
                    for b in cand_inputs:
                        ai_failed_ids.add(b.book_id)
                    _log.warning("Инициализация ИИ для аудита библиотеки не удалась: %s", diag.mask_secrets(str(exc))[:200])

            results: list[dict] = []
            for entry in candidates:
                with self._meta_lock:
                    if self._meta_scan.get("seq") != seq:
                        return
                eid = str(entry.get("id") or "")
                merged = maudit.merge_suggestions(local_map.get(eid), ai_map.get(eid))
                if merged is None and eid in conflict_sugs:
                    merged = conflict_sugs[eid]
                if merged is not None:
                    results.append(self._audit_sug_to_meta_result(entry, merged, ai_failed=eid in ai_failed_ids))
                elif eid in lib_author_fallback:
                    res_row = dict(lib_author_fallback[eid])
                    res_row["ai_failed"] = eid in ai_failed_ids
                    results.append(res_row)
                else:
                    author = str(entry.get("author") or "")
                    title = str(entry.get("title") or "")
                    stem = Path(str(entry.get("source_path") or "")).stem
                    can_fix_author = (
                        mfix.blank_author(author) or mfix.is_abbreviated_author(author) or mfix.has_oblique_author(author)
                    )
                    web_prop = None
                    if can_fix_author:
                        effective_title = mfix.clean_title(title or stem).title
                        llm_web = None
                        if (
                            ai and engine is not None and client is not None
                            and ai["provider_id"] == "openrouter"
                            and self._settings.get("metadata_web_ai", True)
                        ):
                            def llm_web(t, a, _e=engine, _c=client, _m=ai["model"], _f=Path(str(entry.get("source_path") or "")).name):
                                data, sources = _e.find_author_via_web(_c, _m, title=t, author=a, filename=_f)
                                return mfix.author_confirmed_by_sources(data, sources)[0]
                        web_author, _web_src = mfix.resolve_author_via_web(
                            effective_title, author, stem, llm_web=llm_web
                        )
                        if web_author:
                            web_prop = mfix.build_proposal(
                                current_title=title, current_author=author, stem=stem, ai=None,
                                library_author="", web_author=web_author,
                            )
                    if web_prop is not None:
                        results.append({
                            **self._meta_view(entry),
                            "kind": maudit.KIND_MISSING_AUTHOR if mfix.blank_author(author) else maudit.KIND_AUTHOR_VARIANT,
                            "origin": maudit.ORIGIN_LOCAL,
                            "reason": "Автор найден в интернете",
                            "conflict_id": "",
                            "proposal": {
                                "title": web_prop.title, "first_name": web_prop.first_name, "last_name": web_prop.last_name,
                                "author": web_prop.author, "series": web_prop.series, "series_no": web_prop.series_no,
                                "confidence": round(web_prop.confidence, 2), "method": web_prop.method, "notes": web_prop.notes,
                            },
                            "auto": mfix.is_auto_applicable(web_prop),
                            "ai_failed": eid in ai_failed_ids,
                        })
                    else:
                        prev_fix = entry.get("metadata_fix")
                        if isinstance(prev_fix, dict) and prev_fix.get("state") == mfix.STATE_APPLIED:
                            try:
                                self._library.patch_entry(
                                    eid, {"metadata_fix": {**prev_fix, "author_checked_at": int(time.time() * 1000)}}
                                )
                            except Exception:
                                pass
                        if eid not in ai_failed_ids:
                            try:
                                self._library.patch_entry(eid, {
                                    "metadata_checked_sig": mfix.check_signature(title, author),
                                    "metadata_checked_at": int(time.time() * 1000)
                                })
                            except Exception:
                                pass
                with self._meta_lock:
                    if self._meta_scan.get("seq") == seq:
                        self._meta_scan["done"] += 1

            with self._meta_lock:
                if self._meta_scan.get("seq") == seq:
                    self._meta_scan["results"] = results
                    self._meta_scan["conflicts"] = [c.to_dict() for c in relevant_conflicts]
        except Exception as exc:
            error = diag.mask_secrets(str(exc))[:200]
            _log.warning("Сбой поиска исправлений метаданных: %s", error)
        finally:
            try:
                if engine is not None:
                    engine._close_active_http_client()
            except Exception:
                pass
            with self._meta_lock:
                if self._meta_scan.get("seq") == seq:
                    self._meta_scan["running"] = False
                    self._meta_scan["error"] = error

    def _patch_xml_title_info(self, xml_text: str, *, donor_root=None, **kw) -> str | None:
        """Правит title-info в XML-строке (сессия/редактор); ``None``, если разобрать не удалось.

        ``donor_root``: вместо правки по значениям пересадить ``title-info`` из копии (точный откат).
        """
        try:
            parser = etree.XMLParser(recover=False, resolve_entities=False, huge_tree=True)
            root = etree.fromstring(xml_text.encode("utf-8"), parser)
            if donor_root is not None:
                fb2_meta.transplant_title_info(root, donor_root)
            elif kw.pop("exact", False):
                # Ручная правка: значения выставляются ровно как введены.
                from app.core.formats.epub_native.projection import ATTR_SIG

                fb2_meta.set_title_info(
                    root, title=str(kw.get("title") or ""), author=kw.get("author_parts"),
                    series=str(kw.get("series") or ""), series_no=kw.get("series_no"),
                )
                # В проекции EPUB допустимы ноль и дробные позиции. FB2 считает 0
                # пустым номером и округляет дроби до шести значащих цифр.
                number = kw.get("series_no")
                if root.get(ATTR_SIG) and kw.get("series") and (number == 0 or isinstance(number, float)):
                    seq = root.find(f".//{core.F}title-info/{core.F}sequence")
                    if seq is not None:
                        seq.set("number", str(number))
            else:
                fb2_meta.apply_title_info(root, **kw)
            return etree.tostring(root.getroottree(), encoding="utf-8", xml_declaration=True).decode("utf-8")
        except Exception:
            return None

    def _sync_fix_to_session(self, entry_id: str, *, title: str, first_name: str, last_name: str,
                             series: str, series_no, overwrite: bool, patch_xml: bool = True,
                             mark_unsaved: bool = False, donor_root=None, exact: bool = False,
                             author_parts: tuple | None = None) -> dict | None:
        """Подмена метаданных в сохранённой сессии и открытой книге; возвращает новую сессию или None.

        ``patch_xml=False`` (запись в файл выключена): меняется только показ названия/автора, XML книги
        и сессии не трогаются — иначе следующее «Сохранить» неожиданно записало бы исправление в файл.
        ``mark_unsaved``: XML изменён, а файл нет — книга помечается «Не сохранено».
        """
        kw = dict(title=title, first_name=first_name, last_name=last_name, series=series,
                  series_no=series_no, overwrite=overwrite)
        if exact:
            kw = dict(exact=True, title=title, author_parts=author_parts, series=series, series_no=series_no)
        for it in self._items_by_id.values():
            if it.get("library_id") != entry_id:
                continue
            if self._is_item_in_current_run(it["id"]):
                continue
            if patch_xml:
                patched = (
                    self._patch_xml_title_info(str(it.get("editor_xml") or ""), donor_root=donor_root, **kw)
                    if it.get("editor_xml") else None
                )
                if patched:
                    it["editor_xml"] = patched
                    try:
                        it["current_full_xml"] = pv.restore_binaries_from_editor(patched, it.get("bin_map") or {})
                    except Exception:
                        pass
                    if mark_unsaved:
                        self._mark_unsaved(it)
            it["book_title"] = title
            a = f"{first_name} {last_name}".strip()
            if a or overwrite:
                it["book_author"] = a
        if not patch_xml:
            return None
        sess = self._library.load_session(entry_id)
        if not sess or not str(sess.get("editor_xml") or "").strip():
            entry = self._library.get_entry(entry_id)
            work_s = str((entry or {}).get("work_path") or "")
            if work_s and Path(work_s).is_file():
                try:
                    raw_work = Path(work_s).read_text(encoding="utf-8")
                    stripped_w, _ = pv.strip_binaries_for_editor(raw_work)
                    sess = dict(sess or {})
                    sess["editor_xml"] = stripped_w
                except Exception:
                    return None
            else:
                return None
        patched = self._patch_xml_title_info(str(sess["editor_xml"]), donor_root=donor_root, **kw)
        if not patched:
            return None
        sess = dict(sess)
        sess["editor_xml"] = patched
        if mark_unsaved:
            sess["unsaved"] = True
        return sess

    def _meta_edit_target(self, entry: dict) -> tuple[Path | None, Path | None, str, str]:
        """Куда писать метаданные готовой книги: (файл для правки, файл для переэкспорта, формат, причина отказа).

        FB2-книга правится на месте. Для EPUB/AZW3 правится рабочий FB2, а итоговый файл
        пересобирается из него. Нативный EPUB правится на месте: меняется только ``content.opf``
        (``write_metadata_only_epub``), поэтому первым элементом возвращается сам EPUB.
        """
        out_s = str(entry.get("output_path") or "")
        fmt = fmt_registry.normalize_output_format(
            entry.get("out_format"), default=fmt_registry.format_from_output_path(out_s)
        )
        if not out_s or not Path(out_s).is_file():
            return None, None, fmt, "готового файла нет"
        if fmt_registry.normalize_pipeline_mode(entry.get("pipeline_mode")) == fmt_registry.PIPELINE_NATIVE_EPUB:
            if Path(out_s).suffix.lower() != ".epub":
                return None, None, fmt, "файл не EPUB"
            return Path(out_s), None, fmt_registry.EPUB, ""
        if fmt == fmt_registry.FB2:
            if Path(out_s).suffix.lower() != ".fb2":
                return None, None, fmt, "файл не FB2"
            return Path(out_s), None, fmt, ""
        work = str(entry.get("work_path") or "")
        if not work or not Path(work).is_file():
            return None, None, fmt, "нет рабочей копии книги"
        if not fmt_output.is_available(fmt):
            return None, None, fmt, f"формат {fmt_registry.output_label(fmt)} пока не поддерживается"
        return Path(work), Path(out_s), fmt, ""

    @staticmethod
    def _library_folder_names(root, *, title: str = "", author: str = "") -> tuple[str, str]:
        """(название, автор) для папки ``<Автор>/<Название>`` — одно правило для сохранения и переноса.

        Берётся первый автор ``title-info`` (имя + фамилия, без отчества) и ``book-title``;
        если в XML пусто — переданные значения паспорта.
        """
        meta_cur = pv.extract_metadata(root) if root is not None else {}
        cur_title = str(meta_cur.get("title") or title or "").strip()
        cur_author = " ".join(
            p for p in (meta_cur.get("first_name"), meta_cur.get("last_name")) if p
        ).strip() or str(author or "")
        return cur_title, cur_author

    def _entry_is_processing(self, entry_id: str, entry: dict | None = None) -> bool:
        """Книга входит в текущий запуск обработки (``_run_item_ids``): паспорт менять нельзя."""
        src = str((entry or {}).get("source_path") or "")
        return bool(self._running and self._processing_entry_match(entry_id, src) is not None)

    def _relocate_book_for_passport_locked(self, entry: dict, root, *, title: str, author: str) -> tuple[dict, str]:
        """Папка книги в библиотеке следует паспорту: ``<library_dir>/<Автор>/<Название>/``.

        Переносится только книга, сохранённая в режиме «Библиотека», чья папка лежит внутри
        текущей ``library_dir`` и чей готовый файл существует. Имена считаются так же, как при
        сохранении (``_library_folder_names``), поэтому следующее «Сохранить» попадёт в ту же папку.
        Открытые книги очереди получают новые пути. Возвращает (поля записи библиотеки, примечание);
        при ошибке переноса поля пустые, а файлы остаются на старом месте.
        """
        entry_id = str(entry.get("id") or "")
        out_s = str(entry.get("output_path") or "")
        if str(entry.get("save_mode") or "library") != "library" or not out_s or not Path(out_s).is_file():
            return {}, ""
        lib_root = Path(self._settings.get("library_dir") or lib_store.get_default_library_output_dir())
        book_dir = Path(str(entry.get("book_dir") or Path(out_s).parent))
        if not lib_store.LibraryStore._is_strictly_within(book_dir, lib_root):
            return {}, ""
        src_s = str(entry.get("source_path") or "")
        if os.path.normcase(os.path.abspath(Path(out_s).parent)) != os.path.normcase(os.path.abspath(book_dir)):
            return {}, ""  # файл лежит не в своей папке книги (сохранён «рядом» и т.п.)
        if src_s and lib_store.LibraryStore._is_strictly_within(src_s, book_dir):
            return {}, ""  # исходник пользователя в этой папке: папку не трогаем
        fallback_author = str(author or "")
        if root is None and fallback_author:
            fn, _mn, ln = mfix.split_author(fallback_author)
            fallback_author = " ".join(p for p in (fn, ln) if p) or fallback_author
        f_title, f_author = self._library_folder_names(root, title=title, author=fallback_author)
        fmt = fmt_registry.normalize_output_format(
            entry.get("out_format"), default=fmt_registry.format_from_output_path(out_s)
        )
        src = Path(str(entry.get("source_path") or out_s))
        try:
            owned = self._library.exclusive_output(entry_id)
            if owned != Path(out_s):
                return {}, i18n.tr("meta.relocate_failed", self._lang())
            new_dir, _o, _b = lib_store.resolve_library_book_paths(
                lib_root, author=f_author, title=f_title, source_path=src, ext=fmt_registry.output_ext(fmt),
                owned_output=owned,
            )
        except (OSError, ValueError):
            return {}, i18n.tr("meta.relocate_failed", self._lang())
        if os.path.normcase(os.path.abspath(new_dir)) == os.path.normcase(os.path.abspath(book_dir)) \
                and new_dir.name == book_dir.name:
            return {}, ""
        protected = [str(entry.get("source_path") or "")]
        try:
            for e in self._library.list_entries():
                if str(e.get("id") or "") == entry_id:
                    continue
                protected.extend(str(e.get(k) or "") for k in ("source_path", "output_path", "backup_path"))
        except Exception:
            return {}, i18n.tr("meta.relocate_failed", self._lang())
        old_out, old_bak = out_s, str(entry.get("backup_path") or "")
        rel = lib_store.relocate_book_dir(
            lib_root, book_dir, new_dir, output_path=old_out, backup_path=old_bak,
            out_format=fmt, protected_paths=protected,
            on_plan=lambda plan: self._begin_relocate_intent(entry_id, plan),
        )
        if not rel["ok"] or not rel["moved"]:
            self._close_reloc_intent()  # ничего не перенесено (или всё возвращено назад): восстанавливать нечего
        if not rel["ok"]:
            _log.warning("Папка книги не перенесена (%s): %s", rel.get("code"), diag.mask_secrets(str(rel.get("message")))[:200])
            return {}, i18n.tr("meta.relocate_failed", self._lang())
        if not rel["moved"]:
            return {}, ""
        new_out, new_bak, new_dir_s = rel["output_path"], rel["backup_path"], rel["book_dir"]

        def remap(value):
            v = str(value or "")
            if not v:
                return value
            nv = os.path.normcase(os.path.abspath(v))
            if old_out and nv == os.path.normcase(os.path.abspath(old_out)):
                return new_out
            if old_bak and nv == os.path.normcase(os.path.abspath(old_bak)):
                return new_bak
            if nv == os.path.normcase(os.path.abspath(str(book_dir))):
                return new_dir_s
            return value

        for it in self._items_by_id.values():
            if it.get("library_id") != entry_id:
                continue
            for key in ("save_target", "book_dir", "backup_path"):
                if it.get(key):
                    it[key] = remap(it[key])
            st = it.get("stats")
            if isinstance(st, dict):
                for key in ("fixed_path", "book_dir", "backup_path"):
                    if st.get(key):
                        st[key] = remap(st[key])
        return {"book_dir": new_dir_s, "output_path": new_out, "backup_path": new_bak}, ""

    @staticmethod
    def _sync_session_paths(sess: dict | None, moved: dict) -> dict | None:
        if not sess or not moved:
            return sess
        st = sess.get("stats")
        if not isinstance(st, dict):
            return sess
        new_st = dict(st)
        if "output_path" in moved:
            new_st["fixed_path"] = moved["output_path"]
        if "book_dir" in moved:
            new_st["book_dir"] = moved["book_dir"]
        if "backup_path" in moved:
            new_st["backup_path"] = moved["backup_path"]
        return {**sess, "stats": new_st}

    def _patch_work_copies_title_info(self, entry_id: str, kw: dict) -> None:
        """Рабочая копия ``work/<id>.fb2`` и черновик ``.draft.fb2`` получают тот же паспорт."""
        work = self._library.work_copy_path(entry_id)
        for p in (work, fmt_output.draft_projection_path(work)):
            try:
                if not p.is_file() or p.is_symlink():
                    continue
                patched = self._patch_xml_title_info(p.read_text(encoding="utf-8"), **dict(kw))
                if patched:
                    fbs._atomic_write_bytes(p, patched.encode("utf-8"))
            except (OSError, UnicodeError) as exc:
                _log.warning("Рабочая копия книги не обновлена: %s", type(exc).__name__)

    @staticmethod
    def _trusted_native_source_sha(record: dict, path: Path) -> str:
        """Резервная копия подтверждает основу проекции, но не право перезаписать источник."""
        from app.core.formats.epub_native import file_sha256

        current = file_sha256(path)
        return current if current in (record.get("native_sha256"), record.get("native_overwrite_sha256")) else ""

    def _write_native_meta_locked(self, entry: dict, out_p: Path, *, title: str, authors: list[str] | None,
                                  series: str | None, series_no) -> dict:
        """Паспорт в готовый нативный EPUB (только OPF). Основа для будущих сохранений не теряется."""
        from app.core.formats.epub_native import write_metadata_only_epub
        from app.core.formats.epub_native.document import backup_original, find_baseline

        lang = self._lang()
        res = {"ok": False, "changed": False, "message": "", "sha256_before": "", "sha256_after": "", "fields": {}}
        native_sha = str(entry.get("native_sha256") or "")
        src_s = str(entry.get("source_path") or "")
        try:
            same_as_source = bool(src_s) and out_p.resolve() == Path(src_s).resolve()
            expected = self._trusted_native_source_sha(entry, out_p) if same_as_source else ""
        except (OSError, RuntimeError):
            res["message"] = i18n.tr("epub.native.changed", lang)
            return res
        if same_as_source and (not expected or not native_sha):
            res["message"] = i18n.tr("epub.native.changed", lang)
            return res
        if native_sha:
            cands = [entry.get("backup_path"), src_s, src_s + ".bak" if src_s else None,
                     self._library.baseline_path(entry["id"])]
            cands = [c for c in cands if c and (not same_as_source or Path(str(c)).resolve() != out_p.resolve())]
            if find_baseline(cands, native_sha) is None:
                # Исходный EPUB, кроме самого результата, нигде не лежит: сначала копия .bak.
                try:
                    if same_as_source and expected == native_sha:
                        res["fields"]["backup_path"] = str(backup_original(out_p, native_sha))
                    else:
                        res["message"] = i18n.tr("epub.native.baseline_missing", lang)
                        return res
                except OSError:
                    res["message"] = i18n.tr("epub.native.baseline_missing", lang)
                    return res
        w = write_metadata_only_epub(out_p, title=title, authors=authors, series=series, series_no=series_no,
                                     expected_sha256=expected, lang=lang)
        res.update(ok=bool(w["ok"]), changed=bool(w["changed"]), message=str(w.get("message") or ""),
                   sha256_before=w["sha256_before"], sha256_after=w["sha256_after"])
        if w["ok"] and w["changed"] and same_as_source:
            res["fields"]["native_overwrite_sha256"] = w["sha256_after"]
            for it in self._items_by_id.values():
                if it.get("library_id") == entry.get("id"):
                    it["native_overwrite_sha256"] = w["sha256_after"]
        if w["ok"] and res["fields"].get("backup_path"):
            for it in self._items_by_id.values():
                if it.get("library_id") == entry.get("id"):
                    it["backup_path"] = res["fields"]["backup_path"]
        return res

    def _apply_one_metadata_fix(self, entry_id: str, prop: dict) -> dict:
        with self._book_save_lock:
            return self._apply_one_metadata_fix_locked(entry_id, prop)

    def _apply_one_metadata_fix_locked(self, entry_id: str, prop: dict) -> dict:
        """Совместимость: исправление из «Исправить названия» и ручная правка — через паспорт книги."""
        return self._apply_book_metadata_locked(entry_id, prop)

    @staticmethod
    def _series_from_xml(root) -> tuple[str, int | float | None]:
        from app.core.formats.epub_native.projection import ATTR_SIG, root_meta_view

        if root.get(ATTR_SIG):
            name, number = root_meta_view(root)["series"]
            return name, maudit.series_number(number)
        info = fb2_meta.read_title_info(root)
        return info["series"], info["series_no"]

    def _series_for_author_change(self, entry: dict, edit_path: Path | None) -> tuple[str, int | float | None]:
        """В старом индексе может не хватать любого из двух полей. Читаем пару целиком,
        без подстановки из исходника, где могла остаться уже удалённая пользователем серия.
        """
        def file_series(path: Path):
            try:
                return self._series_from_xml(fbs._parse_xml_bytes(path.read_bytes()))
            except (OSError, ValueError, etree.XMLSyntaxError):
                return None

        if edit_path is not None:
            if edit_path.suffix.lower() == ".epub":
                meta, err = self._probe_book_light(edit_path, "epub")
                if err is None:
                    return meta["book_series"], meta["book_series_no"]
            else:
                pair = file_series(edit_path)
                if pair is not None:
                    return pair

        # Черновик или несохранённые правки важнее прежнего готового файла.
        eid = entry["id"]
        for item in list(self._items_by_id.values()):
            if item.get("library_id") == eid:
                root = self._editor_root(item)
                if root is not None:
                    return self._series_from_xml(root)
        session = self._library.load_session(eid)
        if not self._library.session_supersedes_draft(eid, session):
            pair = file_series(self._library.draft_copy_path(eid))
            if pair is not None:
                return pair
        root = self._editor_root(session or {})
        if root is not None:
            return self._series_from_xml(root)
        work = Path(entry["work_path"]) if entry.get("work_path") else self._library.work_copy_path(eid)
        return file_series(work) or (str(entry.get("series") or ""), entry.get("series_no"))

    @staticmethod
    def _json_safe_prop(prop: dict) -> dict:
        out = {}
        for k, v in dict(prop or {}).items():
            out[str(k)] = list(v) if isinstance(v, (tuple, set)) else v
        return out

    def _apply_book_metadata_locked(self, entry_id: str, prop: dict, *, verified: bool = True,
                                    book_saved: bool = False) -> dict:
        """Паспорт книги под журналом намерений (этап 18): намерение пишется до первой записи файла,
        закрывается после записи индекса; повтор после обрыва безопасен (метаданные в файле уже совпадают).

        Саму запись выполняет ``_apply_book_metadata_core`` (описание цепочки — там).
        """
        gate = self._recovery_gate()
        if gate is not None:
            return {"id": entry_id, **gate}
        entry = self._library.get_entry(entry_id)
        if entry is None:
            return self._apply_book_metadata_core(entry_id, prop, verified=verified, book_saved=book_saved)
        out_s = str(entry.get("output_path") or "")
        fmt = fmt_registry.normalize_output_format(entry.get("out_format"),
                                                   default=fmt_registry.format_from_output_path(out_s))
        native = fmt_registry.normalize_pipeline_mode(entry.get("pipeline_mode")) == fmt_registry.PIPELINE_NATIVE_EPUB
        work = self._library.work_copy_path(entry_id)
        targets = [(out_s, "output")] if out_s else []
        if native or fmt != fmt_registry.FB2:
            targets.append((work, "work"))
        args = {"prop": self._json_safe_prop(prop), "verified": bool(verified), "book_saved": bool(book_saved),
                "output_path": out_s, "out_format": fmt, "work_path": str(work) if (native or fmt != fmt_registry.FB2) else "",
                "native": native, "derive_output": bool(not native and fmt != fmt_registry.FB2)}
        try:
            intent = self._begin_intent("passport", entry_id, targets=targets, args=args)
        except OSError as exc:
            # Журнал не записан — файл книги не тронут.
            return {"id": entry_id, **(diskspace.exception_payload(exc, out_s or None, self._lang())
                                       or {"ok": False, "message": i18n.tr("state.save_failed", self._lang())})}
        keep_open = False
        try:
            with self._watch_intent(intent, targets):
                res = self._apply_book_metadata_core(entry_id, prop, verified=verified, book_saved=book_saved)
                intent.applied()
                return res
        except BaseException:
            keep_open = True
            self._abandon_intent_if_untouched(intent)
            raise
        finally:
            if not keep_open:
                self._finish_intent(intent)

    def _apply_book_metadata_core(self, entry_id: str, prop: dict, *, verified: bool = True,
                                  book_saved: bool = False) -> dict:
        """Единственный путь записи паспорта книги (название, автор, серия, номер). Под ``_book_save_lock``.

        ``prop``: ``title``, ``first_name``, ``last_name``, ``series``, ``series_no``, ``method``,
        ``confidence``; ``exact=True`` + ``author_parts=(имя, отчество, фамилия) | None`` — значения
        выставляются ровно как введены (пустая серия убирает серию, отсутствие обоих ключей
        при смене автора сохраняет серию и номер); без ``exact``
        действуют мягкие правила автоисправления (``fb2_meta.apply_title_info``).

        Цепочка (книга из текущего запуска обработки не правится — ``code="processing"``):
        1. открытые книги очереди: ``editor_xml``/``current_full_xml``, ``book_title``/``book_author``,
           ``metadata_verified``; кэш предложения ``_meta_proposal`` сбрасывается;
        2. ``sessions/<id>.json.gz`` и рабочие копии ``work/<id>.fb2`` / ``.draft.fb2``;
        3. готовый файл книги: FB2 — ``write_metadata_only``; EPUB/AZW3 через FB2 — рабочий FB2 +
           пересборка; нативный EPUB — ``write_metadata_only_epub`` (только OPF). Если записать нельзя
           (несохранённые правки, обработка не завершена, файла нет, ошибка), XML уже обновлён и
           книга помечается «Не сохранено» — паспорт попадёт в файл при обычном «Сохранить»;
           затем папка книги в библиотеке переносится под новые автора/название;
        4. запись ``library.json``: поля паспорта, ``metadata_fix`` (для отката), ``metadata_verified``.

        ``verified``: паспорт подтверждён действием пользователя (``metadata_verified_at`` = сейчас).
        ``book_saved``: вызывающий уже записал книгу целиком с этим паспортом (окно «Данные книги»
        при сохранении) — шаги 2–3 выполнены им; здесь — перенос папки, подтверждение и сброс кэша.

        Возвращает ``{"id", "ok", "file_written", "message", "relocated"}``.
        """
        lang = self._lang()
        entry = self._library.get_entry(entry_id, checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
        if entry is None:
            return {"id": entry_id, "ok": False, "message": i18n.tr("state.book_not_in_library", lang)}
        if self._entry_is_processing(entry_id, entry):
            return {"id": entry_id, "ok": False, "code": "processing", "message": i18n.tr("meta.processing", lang)}
        now_ms = int(time.time() * 1000)
        title = str(prop.get("title") or "").strip() or str(entry.get("title") or "")
        first = str(prop.get("first_name") or "").strip()
        last = str(prop.get("last_name") or "").strip()
        series = str(prop.get("series") or "").strip()
        series_no = prop.get("series_no") if series else None
        exact = bool(prop.get("exact"))
        author_parts = prop.get("author_parts") if exact else None
        new_author = f"{first} {last}".strip() or str(entry.get("author") or "")
        verify_fields = {"metadata_verified": bool(verified),
                         "metadata_verified_at": now_ms if verified else None}

        def touch_items(root_holder: list) -> None:
            for it in list(self._items_by_id.values()):
                if it.get("library_id") != entry_id:
                    continue
                it.pop("_meta_proposal", None)
                it["metadata_verified"] = bool(verified)
                self._qaudit_invalidate_item(it, settled=verified)
                if not root_holder and it.get("editor_xml"):
                    root_holder.append(self._editor_root(it))

        if book_saved:
            holder: list = []
            touch_items(holder)
            root = holder[0] if holder else None
            moved, note = self._relocate_book_for_passport_locked(entry, root, title=title, author=new_author)
            sess_moved = self._sync_session_paths(self._library.load_session(entry_id), moved) if moved else None
            self._library.patch_entry(entry_id, {**verify_fields, **moved}, session_payload=sess_moved)
            self._close_reloc_intent()
            return {"id": entry_id, "ok": True, "file_written": True, "message": note, "relocated": bool(moved)}

        edit_p, export_to, out_fmt, blocked = self._meta_edit_target(entry)
        if not blocked and self._library.exclusive_output(entry_id) != (export_to or edit_p):
            blocked = "файл используется другой книгой"
        if not blocked and entry.get("unsaved"):
            blocked = "в книге есть несохранённые правки"
        elif not blocked and (entry.get("has_checkpoint") or entry.get("status") == "stopped"):
            blocked = "обработка книги не завершена"
        draft_entry = entry.get("status") == "done" and not entry.get("finalized")
        keep_series = exact and "series" not in prop and "series_no" not in prop
        if keep_series:
            series, series_no = self._series_for_author_change(entry, None if blocked or draft_entry else edit_p)
            entry = {**entry, "series": series, "series_no": series_no}

        prev_fix = entry.get("metadata_fix") if isinstance(entry.get("metadata_fix"), dict) else None
        if prev_fix and prev_fix.get("state") == mfix.STATE_APPLIED:
            original = dict(prev_fix.get("original") or {})  # оригинал пишется один раз
        else:
            original = {
                "title": str(entry.get("title") or ""), "author": str(entry.get("author") or ""),
                "series": str(entry.get("series") or ""), "series_no": entry.get("series_no"),
            }

        file_written = False
        work_updated = False
        note = ""
        sha_before = sha_after = ""
        extra_fields: dict = {}
        is_native = fmt_registry.normalize_pipeline_mode(entry.get("pipeline_mode")) == fmt_registry.PIPELINE_NATIVE_EPUB
        if not blocked and not draft_entry and edit_p is not None:
            blocked = self._passport_space_block(entry_id, edit_p, export_to, out_fmt, is_native)
        # Черновик (этап 2): итогового файла по последней обработке ещё нет — паспорт уходит в
        # XML, сессию и рабочие копии, а в файл попадёт при «Сохранить книгу». Это не ошибка.
        if draft_entry:
            blocked = ""
        elif blocked:
            note = i18n.tr("meta.not_written", lang, reason=blocked)
        elif is_native:
            cur_author = str(entry.get("author") or "")
            if exact:
                authors = [" ".join(p for p in author_parts if p)] if author_parts else None
                n_series, n_no = (None, None) if keep_series else (series, series_no)
            else:
                proposed = f"{first} {last}".strip()
                has_named = lib_store.normalize_author_display(cur_author) != "Без автора"
                authors = ([proposed] if proposed and (not has_named or mfix.author_matches_existing(cur_author, proposed))
                           else None)
                n_series = series or None
                n_no = series_no
                if n_series and n_no in (None, "") and n_series == str(entry.get("series") or ""):
                    n_no = entry.get("series_no")
            w = self._write_native_meta_locked(entry, edit_p, title=title, authors=authors,
                                               series=n_series, series_no=n_no)
            if w["ok"]:
                file_written = bool(w["changed"])
                sha_before, sha_after = w["sha256_before"], w["sha256_after"]
                extra_fields.update(w["fields"])
            else:
                note = i18n.tr("meta.not_written", lang, reason=w["message"])
        else:
            snapshot = edit_p.read_bytes() if export_to is not None else None
            w = fb2_meta.write_metadata_only(
                edit_p, backup_path=self._meta_backup_path(entry_id), title=title,
                first_name=first, last_name=last, series=series, series_no=series_no,
                exact=exact, author=author_parts,
            )
            if w["ok"]:
                file_written = bool(w["changed"])
                work_updated = export_to is not None
                sha_before, sha_after = w["sha256_before"], w["sha256_after"]
                if file_written and export_to is not None:
                    exp = fmt_output.convert_file(edit_p, export_to, out_fmt, fallback_title=title)
                    if not exp.ok:
                        # рабочая копия и готовый файл должны оставаться согласованными
                        if snapshot is not None:
                            try:
                                fbs._atomic_write_bytes(edit_p, snapshot)
                            except OSError as exc:
                                _log.warning("Не удалось откатить рабочую копию после сбоя конвертации: %s", type(exc).__name__)
                        file_written = False
                        work_updated = snapshot is not None
                        sha_before = sha_after = ""
                        reason = str(exp.message or "").strip() or str(out_fmt)
                        note = i18n.tr("meta.not_written", lang, reason=reason)
            else:
                note = i18n.tr("meta.not_written", lang, reason=str(w["message"]))

        # 1–2: открытые книги, сохранённая сессия и рабочие копии получают тот же паспорт. Если файл
        # не записан, книга помечается «Не сохранено» — паспорт попадёт в файл при обычном «Сохранить».
        kw = dict(title=title, first_name=first, last_name=last, series=series, series_no=series_no, overwrite=False)
        if exact:
            kw = dict(exact=True, title=title, author_parts=author_parts, series=series, series_no=series_no)
        sess = self._sync_fix_to_session(
            entry_id, title=title, first_name=first, last_name=last, series=series,
            series_no=series_no, overwrite=False, patch_xml=True, mark_unsaved=not file_written and bool(blocked or note),
            exact=exact, author_parts=author_parts,
        )
        if not work_updated:
            self._patch_work_copies_title_info(entry_id, kw)
        holder: list = []
        touch_items(holder)
        root = holder[0] if holder else None
        if root is None and sess and sess.get("editor_xml"):
            try:
                root = fbs.parse_xml_text(str(sess["editor_xml"]))
            except Exception:
                root = None

        # 3 (окончание): папка книги следует паспорту
        moved, move_note = self._relocate_book_for_passport_locked(
            {**entry, **extra_fields}, root, title=title, author=new_author,
        )
        if moved:
            sess = self._sync_session_paths(sess or self._library.load_session(entry_id), moved)
        if move_note:
            note = f"{note} · {move_note}" if note else move_note

        # 4: запись библиотеки
        record = mfix.make_fix_record(
            original=original,
            applied={"title": title, "author": new_author, "series": series, "series_no": series_no},
            method=str(prop.get("method") or "clean"), confidence=float(prop.get("confidence") or 0.0),
            applied_at_ms=now_ms, file_written=file_written,
            sha256_before=sha_before or str((prev_fix or {}).get("sha256_before") or ""),
            sha256_after=sha_after,
        )
        record["session_patched"] = True
        fields = {"title": title, "author": new_author, "series": series, "series_no": series_no,
                  "metadata_fix": record, **verify_fields, **extra_fields, **moved}
        if not file_written and sess is not None and (blocked or note):
            fields["unsaved"] = True
        out_now = str(fields.get("output_path") or entry.get("output_path") or "")
        if file_written and out_now:
            try:
                fields["size_bytes"] = int(Path(out_now).stat().st_size)
                # Файл переписан: отпечаток (хеш, размер) обновляется вместе с записью индекса.
                fields["output_sha256"] = durable.sha256_file(out_now)
                fields["output_size"] = fields["size_bytes"]
            except OSError:
                fields["output_sha256"] = ""
        self._library.patch_entry(entry_id, fields, session_payload=sess)
        self._close_reloc_intent()
        return {"id": entry_id, "ok": True, "file_written": file_written, "message": note,
                "relocated": bool(moved)}

    def apply_metadata_fixes(self, ids: list | None = None, overrides: dict | None = None) -> dict:
        """Применяет найденные последним поиском исправления (по умолчанию все)."""
        with self._meta_lock:
            results = {str(r["id"]): r for r in (self._meta_scan.get("results") or [])}
            running = bool(self._meta_scan.get("running"))
        wanted = [str(x) for x in ids] if isinstance(ids, list) and ids else list(results)
        done = []
        for eid in wanted:
            r = results.get(eid)
            if r is None:
                continue
            prop = dict(r["proposal"])
            if isinstance(overrides, dict) and isinstance(overrides.get(eid), dict):
                ov = overrides[eid]
                if "title" in ov and str(ov.get("title") or "").strip():
                    prop["title"] = str(ov.get("title") or "").strip()
                if "author" in ov:
                    auth_s = str(ov.get("author") or "").strip()
                    prop["author"] = auth_s
                    fn, mn, ln = mfix.split_author(auth_s)
                    prop["first_name"] = f"{fn} {mn}".strip() if mn else fn
                    prop["last_name"] = ln
                if "series" in ov:
                    prop["series"] = str(ov.get("series") or "").strip()
                if "series_no" in ov:
                    prop["series_no"] = str(ov.get("series_no") or "").strip()
            done.append(self._apply_one_metadata_fix(eid, prop))
        ok_ids = {d["id"] for d in done if d.get("ok")}
        with self._meta_lock:
            self._meta_scan["results"] = [r for r in (self._meta_scan.get("results") or []) if str(r["id"]) not in ok_ids]
        lib_entries = self._list_library()
        return {
            "ok": True, "applied": done, "applied_count": len(ok_ids), "scan_running": running,
            "library": lib_entries,
            "author_suggestions": self._count_author_suggestions(lib_entries),
        }

    def dismiss_metadata_check(self, entry_id: str) -> dict:
        """«Оставить как есть»: книга больше не считается требующей паспорта, пока название и автор не изменятся."""
        eid = str(entry_id or "")
        entry = self._library.get_entry(eid)
        if entry is None:
            return {"ok": False, "message": i18n.tr("state.book_not_in_library", self._lang())}
        self._library.patch_entry(eid, {
            "metadata_ignored_sig": mfix.check_signature(entry.get("title"), entry.get("author")),
        })
        with self._meta_lock:
            self._meta_scan["results"] = [r for r in (self._meta_scan.get("results") or []) if str(r["id"]) != eid]
        lib_entries = self._list_library()
        return {"ok": True, "library": lib_entries, "author_suggestions": self._count_author_suggestions(lib_entries)}

    def revert_metadata_fix(self, entry_id: str) -> dict:
        with self._book_save_lock:
            return self._revert_metadata_fix_locked(entry_id)

    def _revert_metadata_fix_locked(self, entry_id: str) -> dict:
        entry = self._library.get_entry(entry_id, checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
        if entry is None:
            return {"ok": False, "message": i18n.tr("state.book_not_in_library", self._lang())}
        fix = entry.get("metadata_fix") if isinstance(entry.get("metadata_fix"), dict) else None
        if not fix or fix.get("state") != mfix.STATE_APPLIED:
            return {"ok": False, "message": i18n.tr("state.no_fix_to_revert", self._lang())}
        if self._running and self._processing_entry_match(entry_id, str(entry.get("source_path") or "")) is not None:
            return {"ok": False, "message": i18n.tr("meta.processing", self._lang())}
        orig = dict(fix.get("original") or {})
        o_title_hint = str(orig.get("title") or "")
        note = ""
        bk_path = self._meta_backup_path(entry_id)
        donor = None
        is_native = fmt_registry.normalize_pipeline_mode(entry.get("pipeline_mode")) == fmt_registry.PIPELINE_NATIVE_EPUB
        if fix.get("file_written") and is_native:
            # Нативный EPUB пересобирается из исходника при обычном «Сохранить»: исходный OPF
            # вернётся в файл именно тогда (книга помечается «Не сохранено»).
            note = i18n.tr("epub.native.meta_blocked", self._lang()).capitalize()
            if bk_path.is_file():
                try:
                    donor = fbs._parse_xml_bytes(bk_path.read_bytes())
                except Exception:
                    donor = None
        elif fix.get("file_written"):
            edit_p, export_to, out_fmt, blocked = self._meta_edit_target(entry)
            if not blocked and self._library.exclusive_output(entry_id) != (export_to or edit_p):
                edit_p, blocked = None, "файл используется другой книгой"
            if edit_p is None:
                note = "Готового файла нет" if blocked == "готового файла нет" else blocked.capitalize()
            else:
                snapshot = edit_p.read_bytes() if export_to is not None else None
                # Побайтовый откат — только если книга не менялась после записи и копия с тем же текстом.
                ok, msg = fb2_meta.restore_from_backup(
                    edit_p, bk_path, expect_sha256=str(fix.get("sha256_after") or ""),
                    require_same_content=True,
                )
                if not ok:
                    if bk_path.is_file():
                        # Книгу с тех пор обработали или сохранили с правками: возвращаем только
                        # title-info из копии, текст книги остаётся новым.
                        ok2, msg2 = fb2_meta.restore_title_info_from(edit_p, bk_path)
                        if not ok2:
                            note = msg2
                    else:
                        note = msg
                if not note and export_to is not None:
                    exp = fmt_output.convert_file(edit_p, export_to, out_fmt, fallback_title=o_title_hint)
                    if not exp.ok:
                        if snapshot is not None:
                            try:
                                fbs._atomic_write_bytes(edit_p, snapshot)
                            except OSError as exc:
                                _log.warning("Не удалось откатить рабочую копию после сбоя конвертации: %s", type(exc).__name__)
                        note = str(exp.message or "").strip() or i18n.tr("meta.not_written", self._lang(), reason=str(out_fmt))
            if bk_path.is_file():
                try:
                    donor = fbs._parse_xml_bytes(bk_path.read_bytes())
                except Exception:
                    donor = None
        o_title = str(orig.get("title") or "")
        o_author = str(orig.get("author") or "")
        if o_author:
            fn, mn, ln = mfix.split_author(o_author)
            o_first = f"{fn} {mn}".strip() if mn else fn
            o_last = ln
            o_parts = (fn, mn, ln)
        else:
            o_first, o_last, o_parts = "", "", None
        use_exact = bool(donor is None and o_parts is not None)
        o_series = str(orig.get("series") or "")
        # Если готовый файл не откатился (нативный EPUB, сбой конвертации, блокировка/ошибка записи),
        # сессия и индекс получают исходный паспорт с пометкой «Не сохранено», чтобы файл не расходился скрыто.
        pending_file_write = bool(note and fix.get("file_written"))
        sess = self._sync_fix_to_session(
            entry_id, title=o_title, first_name=o_first, last_name=o_last, series=o_series,
            mark_unsaved=pending_file_write,
            series_no=orig.get("series_no"), overwrite=True,
            patch_xml=bool(fix.get("session_patched", True)), donor_root=donor,
            exact=use_exact, author_parts=(o_parts if use_exact else None),
        )
        if fix.get("session_patched", True) and (is_native or not fix.get("file_written")):
            # Аварийный снимок и рабочая копия получили паспорт вместе с сессией — и откатываются
            # вместе с ней, иначе Retry или открытие после перезапуска вернули бы исправление.
            work_kw = dict(
                title=o_title, first_name=o_first, last_name=o_last, series=o_series,
                series_no=orig.get("series_no"), overwrite=True, donor_root=donor,
            )
            if use_exact:
                work_kw["exact"] = True
                work_kw["author_parts"] = o_parts
            self._patch_work_copies_title_info(entry_id, work_kw)
        # Исходные данные не подтверждены пользователем: окно «Данные книги» снова спросит о них.
        root = None
        for it in self._items_by_id.values():
            if it.get("library_id") != entry_id:
                continue
            it.pop("_meta_proposal", None)
            it["metadata_verified"] = False
            if root is None and it.get("editor_xml"):
                root = self._editor_root(it)
        if root is None and sess and sess.get("editor_xml"):
            try:
                root = fbs.parse_xml_text(str(sess["editor_xml"]))
            except Exception:
                root = None
        moved, move_note = self._relocate_book_for_passport_locked(entry, root, title=o_title, author=o_author)
        if moved:
            sess = self._sync_session_paths(sess or self._library.load_session(entry_id), moved)
        new_fix = dict(fix)
        new_fix["state"] = mfix.STATE_REVERTED
        new_fix["file_written"] = False if not note else fix.get("file_written")
        fields = {"title": o_title, "author": o_author, "series": o_series, "series_no": orig.get("series_no"),
                  "metadata_fix": new_fix, "metadata_verified": False, "metadata_verified_at": None, **moved}
        if pending_file_write:
            fields["unsaved"] = True
            if isinstance(sess, dict):
                sess = {**sess, "unsaved": True}
        out_now = str(fields.get("output_path") or entry.get("output_path") or "")
        if fix.get("file_written") and not note and out_now:
            try:
                fields["size_bytes"] = int(Path(out_now).stat().st_size)
                fields["output_sha256"] = durable.sha256_file(out_now)  # файл переписан откатом
                fields["output_size"] = fields["size_bytes"]
            except OSError:
                fields["output_sha256"] = ""
        self._library.patch_entry(entry_id, fields, session_payload=sess)
        self._close_reloc_intent()
        if move_note:
            note = f"{note} · {move_note}" if note else move_note
        return {"ok": True, "message": note, "library": self._list_library()}

    def edit_library_book_metadata(self, entry_id: str, values: dict | None) -> dict:
        """Ручная правка названия, автора, серии и номера книги из библиотеки.

        Идёт тем же путём, что и исправление данных (запись ``metadata_fix``, учёт настройки
        «писать в файл», откат через «Вернуть исходные название и автора»), но значения
        выставляются ровно как введены.
        """
        entry = self._library.get_entry(entry_id, checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
        if entry is None:
            return {"ok": False, "code": "not_found", "message": i18n.tr("state.book_not_in_library", self._lang())}
        cur_author = str(entry.get("author") or "")
        vals, errors = mfix.sanitize_user_values(values, current_author=cur_author, lang=self._lang())
        if vals is None:
            return {"ok": False, "code": "invalid_values", "errors": errors, "message": i18n.tr("meta.err.check_fields", self._lang())}
        norm = mfix.clean_user_text
        cur_no = entry.get("series_no")
        author_changed = bool(vals["author"]) and vals["author"] != norm(cur_author)[0]
        unchanged = (
            vals["title"] == norm(entry.get("title"))[0]
            and not author_changed
            and vals["series"] == norm(entry.get("series"))[0]
            and str(vals["series_no"] or "") == str(cur_no or "")
        )
        if unchanged:
            # Пользователь просмотрел и оставил данные как есть — паспорт подтверждён.
            with self._book_save_lock:
                if not self._entry_is_processing(entry_id, entry):
                    self._library.patch_entry(entry_id, {"metadata_verified": True,
                                                         "metadata_verified_at": int(time.time() * 1000)})
                    for it in self._items_by_id.values():
                        if it.get("library_id") == entry_id:
                            it["metadata_verified"] = True
            return {"ok": True, "changed": False, "message": i18n.tr("state.meta_unchanged", self._lang()),
                    "library": self._list_library()}
        first = last = ""
        author_parts = None
        if author_changed:
            fn, mn, ln = mfix.split_author(vals["author"])
            first = f"{fn} {mn}".strip() if mn else fn
            last = ln
            author_parts = (fn, mn, ln)
        prop = {
            "title": vals["title"], "first_name": first, "last_name": last, "series": vals["series"],
            "series_no": vals["series_no"], "method": "user", "confidence": 1.0,
            "exact": True, "author_parts": author_parts,
        }
        res = self._apply_one_metadata_fix(entry_id, prop)
        if not res.get("ok"):
            return {"ok": False, "code": "failed", "message": str(res.get("message") or "Не удалось сохранить")}
        lib_entries = self._list_library()
        return {**res, "changed": True, "library": lib_entries,
                "author_suggestions": self._count_author_suggestions(lib_entries)}

    def open_library_root(self) -> dict:
        root = Path(self._settings.get("library_dir") or lib_store.get_default_library_output_dir())
        try:
            root.mkdir(parents=True, exist_ok=True)
            _, folder = self._open_path_in_explorer(root, select_file=False)
            return {"ok": True, "folder": folder}
        except Exception as exc:
            return msg_catalog.user_error("open_file_failed", detail=str(exc))

    def open_library_book_folder(self, entry_id: str) -> dict:
        entry = self._library.get_entry(entry_id)
        if entry is None:
            return {"ok": False, "message": i18n.tr("state.book_not_in_library_deleted", self._lang())}
        out_p = Path(entry["output_path"]) if entry.get("output_path") else None
        if out_p and out_p.is_file():
            try:
                _, folder = self._open_path_in_explorer(out_p, select_file=True)
                return {"ok": True, "folder": folder}
            except Exception as exc:
                return msg_catalog.user_error("open_file_failed", detail=str(exc))
        for cand in (
            Path(entry["book_dir"]) if entry.get("book_dir") else None,
            Path(entry["backup_path"]).parent if entry.get("backup_path") else None,
            Path(entry["source_path"]).parent if entry.get("source_path") else None,
        ):
            if cand is not None and cand.is_dir():
                try:
                    _, folder = self._open_path_in_explorer(cand, select_file=False)
                    return {"ok": True, "folder": folder}
                except Exception as exc:
                    return msg_catalog.user_error("open_file_failed", detail=str(exc))
        return {"ok": False, "message": i18n.tr("state.book_dir_missing", self._lang())}

    def open_library_book_file(self, entry_id: str) -> dict:
        entry = self._library.get_entry(entry_id)
        if entry is None:
            return {"ok": False, "message": i18n.tr("state.book_not_in_library_deleted", self._lang())}
        for cand in (
            Path(entry["output_path"]) if entry.get("output_path") else None,
            Path(entry["source_path"]) if entry.get("source_path") else None,
            Path(entry["backup_path"]) if entry.get("backup_path") else None,
        ):
            if cand is not None and cand.is_file():
                try:
                    if os.name == "nt":
                        self._native_open_file(cand)
                    return {"ok": True, "path": str(cand)}
                except Exception as exc:
                    return msg_catalog.user_error("open_file_failed", detail=str(exc))
        return {"ok": False, "message": i18n.tr("state.book_file_missing", self._lang())}

    def open_from_library(self, entry_id: str, review_only: bool = False) -> dict:
        if self._running and not review_only:
            return {"ok": False, "message": i18n.tr("state.wait_processing_finish", self._lang())}
        entry = self._library.get_entry(entry_id, checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
        if entry is None:
            return {"ok": False, "message": i18n.tr("state.book_not_in_library_deleted", self._lang())}

        src_s = str(entry.get("source_path") or "")
        out_s = str(entry.get("output_path") or "")
        bak_s = str(entry.get("backup_path") or "")
        existing = next(
            (
                it for it in self._items_by_id.values()
                if it.get("library_id") == entry_id or (not it.get("library_id") and src_s and it.get("path") == src_s)
            ),
            None,
        )
        if existing is not None:
            if review_only and self._is_item_in_current_run(existing["id"]):
                return {"ok": False, "message": i18n.tr("state.book_busy_return", self._lang())}
            if not review_only:
                self._active_id = existing["id"]
            pv_payload = self._build_preview_payload(existing)
            return {
                "ok": True,
                "queue": self._serialize_queue(),
                "active_id": self._active_id,
                "preview": pv_payload,
                "entry": entry,
                "review_item": self._serialize_item(existing),
                "review_only": bool(review_only),
                "open_mode": "resume" if existing.get("status") == "stopped" else "review",
            }

        work_s = str(entry.get("work_path") or "")
        draft_p = fmt_output.draft_projection_path(Path(work_s)) if work_s else None
        has_draft = bool(draft_p and draft_p.is_file())
        native_entry = (
            fmt_registry.normalize_pipeline_mode(entry.get("pipeline_mode")) == fmt_registry.PIPELINE_NATIVE_EPUB
        )
        native_no_work = native_entry and not ((work_s and Path(work_s).is_file()) or has_draft)
        if native_no_work and not (entry.get("has_checkpoint") or entry.get("status") == "stopped"):
            # Готовый EPUB нельзя читать как FB2: правки ушли бы в чужие абзацы
            return {"ok": False, "message": i18n.tr("epub.native.work_missing", self._lang())}
        work_cand = Path(work_s) if work_s else None
        use_draft_first = False
        if native_entry and has_draft:
            if not (work_cand and work_cand.is_file()):
                use_draft_first = True
            else:
                try:
                    use_draft_first = draft_p.stat().st_mtime_ns >= work_cand.stat().st_mtime_ns
                except OSError:
                    use_draft_first = True
        cands = (draft_p, work_cand) if use_draft_first else (work_cand, draft_p)
        load_p = None
        for cand in (
            *cands,
            Path(out_s) if out_s else None,
            Path(bak_s) if bak_s else None,
            Path(src_s) if src_s else None,
        ):
            # AZW3 пока не читается как вход — берём следующий источник (резервную копию/исходник)
            if cand is not None and cand.is_file() and cand.suffix.lower() != ".azw3":
                load_p = cand
                break
        if load_p is None:
            return {"ok": False, "message": i18n.tr("state.book_files_gone", self._lang())}

        self._flush_pending_session(entry_id)
        sess = self._library.load_session(entry_id) or {}
        if native_no_work:
            # Остановленная нативная книга: рабочей копии ещё нет, показываем разбор исходного EPUB.
            from app.core.formats.epub_native import NativeEpubDocument, find_baseline

            base_p = find_baseline([bak_s, src_s, src_s + ".bak" if src_s else None,
                                    self._library.baseline_path(entry_id)],
                                   str(entry.get("native_sha256") or ""))
            if base_p is None:
                return {"ok": False, "message": i18n.tr("epub.native.baseline_missing", self._lang())}
            full_xml, enc = NativeEpubDocument.load(base_p).projection_xml(), "utf-8"
        elif native_entry:
            full_xml, enc = load_p.read_text(encoding="utf-8"), "utf-8"
        else:
            full_xml, enc = FB2Document.load(load_p).xml_with_encoding()
        disk_stripped, bin_map = pv.strip_binaries_for_editor(full_xml)

        sess_editor_xml = str(sess.get("editor_xml") or "")
        if native_entry:
            from app.core.formats.epub_native.projection import ATTR_SIG, make_sig
            from app.core.formats.epub_native.writer import _parse_projection

            def matches_projection(xml):
                try:
                    return _parse_projection(xml).get(ATTR_SIG) == make_sig(entry["native_sha256"])
                except (KeyError, ValueError, etree.XMLSyntaxError):
                    return False

            if not matches_projection(full_xml):
                return {"ok": False, "message": i18n.tr("epub.issue.projection_stale", self._lang())}
            if sess_editor_xml and not matches_projection(sess_editor_xml):
                sess_editor_xml = ""
        # Аварийный снимок .draft.fb2 новее подтверждённой копии, но сессию берём, если она
        # записана уже после снимка (живая правка XML, решения по карточкам, откат паспорта):
        # иначе текст черновика молча откатился бы к снимку обработки.
        sess_over_draft = bool(
            use_draft_first and sess_editor_xml.strip()
            and self._library.session_supersedes_draft(entry_id, {**sess, "editor_xml": sess_editor_xml})
        )
        if sess_editor_xml.strip() and (not use_draft_first or sess_over_draft):
            editor_xml = sess_editor_xml
            try:
                cur_full_xml = pv.restore_binaries_from_editor(editor_xml, bin_map)
            except Exception:
                editor_xml = disk_stripped
                cur_full_xml = full_xml
        else:
            editor_xml = disk_stripped
            cur_full_xml = full_xml

        baseline_xml = str(sess.get("baseline_editor_xml") or "")
        if native_entry and not matches_projection(baseline_xml):
            baseline_xml = ""
        if not baseline_xml.strip():
            orig_cand = next(
                (
                    p for p in (
                        Path(bak_s) if bak_s else None,
                        Path(src_s) if src_s else None,
                    )
                    if p is not None and p.is_file() and p != load_p
                ),
                None,
            )
            if orig_cand is not None:
                try:
                    if fmt_registry.normalize_pipeline_mode(entry.get("pipeline_mode")) == fmt_registry.PIPELINE_NATIVE_EPUB:
                        from app.core.formats.epub_native import NativeEpubDocument

                        o_full = NativeEpubDocument.load(orig_cand).projection_xml()
                    else:
                        o_full, _ = FB2Document.load(orig_cand).xml_with_encoding()
                    baseline_xml, _ = pv.strip_binaries_for_editor(o_full)
                except Exception:
                    baseline_xml = disk_stripped
            else:
                baseline_xml = disk_stripped

        src_path_obj = Path(src_s or str(load_p))
        has_ckpt = bool(
            src_path_obj.is_file()
            and bc.has_proofread_checkpoint(
                src_path_obj,
                pipeline_mode=str(entry.get("pipeline_mode") or "") or None,
                source_sha256=str(entry.get("native_sha256") or "") or None,
            )
        )
        if has_ckpt or entry.get("status") == "stopped":
            st_code = "stopped"
            st_label = msg_catalog.status_label("stopped", lang=self._lang())
            open_mode = "resume"
        else:
            st_code = "done"
            st_label = msg_catalog.status_label("done", lang=self._lang())
            open_mode = "review"

        try:
            size_path = next((Path(p) for p in (src_s, out_s) if p and Path(p).is_file()), load_p)
            size_b = int(size_path.stat().st_size)
        except OSError:
            size_b = int(entry.get("size_bytes") or 0)

        raw_stats = sess.get("stats")
        sess_stats = dict(raw_stats) if isinstance(raw_stats, dict) else {}
        if not sess_stats:
            ent_totals = dict(entry.get("totals") or {})
            for k in (
                "paragraphs_fixed",
                "headings_found",
                "ocr_merged",
                "broken_links_removed",
                "metadata_restored",
                "typography_fixed",
                "text_corrected",
            ):
                sess_stats[k] = int(ent_totals.get(k, 0) or 0)
        # used_ai известен, если записан в сессии или в записи библиотеки; иначе None.
        used_ai_known = "used_ai" in sess_stats or "used_ai" in entry
        sess_stats.setdefault("used_ai", bool(entry.get("used_ai")))
        sess_stats.setdefault("ai_model_used", str(entry.get("model") or ""))
        sess_stats.setdefault("ai_provider_id", str(entry.get("provider_id") or ""))
        sess_stats.setdefault("proofread_mode", str(entry.get("proofread_mode") or ""))
        sess_stats.setdefault("fast_no_think", bool(entry.get("fast_no_think", True)))
        save_target = out_s or ("" if self._is_app_service_path(str(load_p)) else str(load_p))
        book_dir_s = str(entry.get("book_dir") or (
            "" if self._is_app_service_path(str(load_p)) else str(load_p.parent)
        ))
        if save_target:
            sess_stats["fixed_path"] = save_target
        else:
            sess_stats.pop("fixed_path", None)
        if book_dir_s:
            sess_stats["book_dir"] = book_dir_s
        else:
            sess_stats.pop("book_dir", None)
        if bak_s:
            sess_stats["backup_path"] = bak_s
        else:
            sess_stats.pop("backup_path", None)
        if entry.get("save_mode"):
            sess_stats["save_mode"] = str(entry["save_mode"])
        else:
            sess_stats.setdefault("save_mode", "")
        if entry.get("out_format"):
            sess_stats["out_format"] = str(entry["out_format"])
        if work_s:
            sess_stats["work_path"] = work_s
        else:
            sess_stats.pop("work_path", None)
        sess_stats.setdefault("elapsed_sec", float(entry.get("elapsed_sec") or 0.0))
        sess_stats.setdefault("finished_at", float(entry.get("finished_at") or entry.get("updated_at") or 0.0))
        if not sess_stats.get("ai_usage") and entry.get("ai_usage"):
            sess_stats["ai_usage"] = dict(entry["ai_usage"])

        item_id = f"item_{self._next_id}"
        self._next_id += 1
        profile = _item_profile(entry)
        item_pct = WebBridge._normalize_pct_value(entry.get("checkpoint_pct")) or 0
        item = {
            "id": item_id,
            "library_id": entry_id,
            **_language_fields(entry),
            "work_id": entry.get("work_id"),
            "_preserve_version_outputs": bool(entry.get("preserve_version_outputs")),
            "path": src_s or str(load_p),
            "name": src_path_obj.name,
            "ext": str(entry.get("ext") or (src_path_obj.suffix.lstrip(".") or "FB2").upper()[:5]),
            "out_format": fmt_registry.EPUB if native_entry else str(entry.get("out_format") or ""),
            "work_path": work_s,
            "pipeline_mode": fmt_registry.normalize_pipeline_mode(entry.get("pipeline_mode")),
            "native_sha256": str(entry.get("native_sha256") or ""),
            "native_overwrite_sha256": str(entry.get("native_overwrite_sha256") or ""),
            "size_bytes": size_b,
            "status": st_code,
            "status_label": st_label,
            "stage_detail": (
                i18n.tr("state.draft_ready", self._lang())
                if st_code == "done" and not entry.get("finalized")
                else (
                    i18n.tr("state.saved_arrow", self._lang(), name=Path(out_s).name)
                    if out_s and Path(out_s).is_file() else ""
                )
            ),
            "encoding": enc,
            "last_pct": item_pct,
            "overall_pct": float(item_pct),
            "original_full_xml": "",
            "current_full_xml": cur_full_xml,
            "baseline_editor_xml": baseline_xml,
            "editor_xml": editor_xml,
            "bin_map": bin_map,
            # Черновик открыт из служебной копии (work/): это не итоговый файл книги.
            "save_target": save_target,
            "book_dir": book_dir_s,
            "finalized": bool(entry.get("finalized")),
            "backup_path": bak_s,
            "book_title": str(entry.get("title") or ""),
            "book_author": str(entry.get("author") or ""),
            "cover_url": str(entry.get("cover_url") or ""),
            "used_ai": bool(sess_stats.get("used_ai")) if used_ai_known else None,
            "model": str(sess_stats.get("ai_model_used") or entry.get("model") or ""),
            "ai_provider_id": str(sess_stats.get("ai_provider_id") or entry.get("provider_id") or ""),
            "proofread_mode": str(sess_stats.get("proofread_mode") or entry.get("proofread_mode") or ""),
            "fast_no_think": bool(sess_stats.get("fast_no_think", True)),
            "save_mode": str(sess_stats.get("save_mode") or entry.get("save_mode") or ""),
            "elapsed_sec": float(sess_stats.get("elapsed_sec") or 0.0),
            "finished_at": float(sess_stats.get("finished_at") or 0.0),
            "ai_usage": sess_stats.get("ai_usage"),
            "completed_stages": list(
                sess.get("completed_stages") or entry.get("completed_stages") or []
            ),
            "stage_states": dict(
                sess.get("stage_states") or entry.get("stage_states") or {}
            ),
            "enabled_stages": list(
                sess.get("enabled_stages") or entry.get("enabled_stages") or []
            ),
            "edits": list(sess.get("edits") or []),
            "_applied_decisions": {
                str(c.get("id")): str(c.get("decision") or "accepted")
                for c in (sess.get("edits") or [])
                if isinstance(c, dict) and c.get("id")
            },
            "_xml_dirty_decisions": False,
            "_unsaved": bool(entry.get("unsaved") or sess.get("unsaved")),
            "logs": [],
            "log_entries": list(sess.get("log_entries") or []),
            "book_proper_nouns": profile.filter_auto_names(
                list(sess.get("book_proper_nouns") or []) if sess.get("language_profile") == entry.get("language_profile") else [],
                sess.get("excluded_auto_terms") or entry.get("excluded_auto_terms") or [],
            ),
            "excluded_auto_terms": profile.normalize_excluded_terms(
                list(sess.get("excluded_auto_terms") or entry.get("excluded_auto_terms") or [])
            ),
            "stats": sess_stats,
        }
        self._items_by_id[item_id] = item
        if review_only:
            item["_detached_review"] = True
        else:
            self._queue.append(item)
            self._active_id = item_id
        pv_payload = self._build_preview_payload(item)
        return {
            "ok": True,
            "queue": self._serialize_queue(),
            "active_id": self._active_id,
            "preview": pv_payload,
            "entry": entry,
            "review_item": self._serialize_item(item),
            "review_only": bool(review_only),
            "open_mode": open_mode,
        }

    @staticmethod
    def _parse_output_format_choice(fmt) -> tuple[bool, str]:
        """(верно ли значение, формат); пустое значение или «default» — «как в настройках»."""
        raw = str(fmt or "").strip().lower().lstrip(".")
        if raw in ("", "default"):
            return True, ""
        if raw in fmt_registry.OUTPUT_FORMATS:
            return True, raw
        return False, ""

    def set_item_language(self, item_id: str, choice: str) -> dict:
        lang = self._lang()
        if choice not in ("", "ru", "en", "generic"):
            return {"ok": False, "message": i18n.tr("state.invalid_action", lang)}
        with self._book_save_lock, self._queue_lock:
            item = self._items_by_id.get(item_id)
            if not item:
                return {"ok": False, "message": i18n.tr("state.file_not_found", lang)}
            if self._is_item_in_current_run(item_id) or item.get("status") == "running":
                return {"ok": False, "message": i18n.tr("state.cannot_change_edits_running", lang)}
            fields = _language_fields({"language": item.get("language"), "language_override": choice})
            if item.get("library_id"):
                self._library.patch_entry(item["library_id"], fields)
            if item.get("language_profile") != fields["language_profile"]:
                item["book_proper_nouns"] = []
                self._invalidate_checkpoint_cache(item)
            item.update(fields)
        return {"ok": True, "queue": self._serialize_queue(), "active_id": self._active_id}

    def set_item_output_format(self, item_id: str, fmt) -> dict:
        """Формат результата одной книги очереди (пусто — как в настройках)."""
        return self.set_queue_output_format([item_id], fmt)

    def set_queue_output_format(self, ids, fmt) -> dict:
        """Формат результата для нескольких книг очереди сразу."""
        ok, chosen = self._parse_output_format_choice(fmt)
        if not ok:
            return {"ok": False, "code": "bad_format", "message": i18n.tr("state.unknown_format", self._lang())}
        if chosen and not fmt_output.is_available(chosen):
            return {"ok": False, "code": "unavailable",
                    "message": i18n.tr("state.format_unsupported", self._lang(), format=fmt_registry.output_label(chosen))}
        wanted = [str(x) for x in ids] if isinstance(ids, (list, tuple)) else [str(ids or "")]
        changed: list[str] = []
        skipped: list[str] = []
        for iid in wanted:
            it = self._items_by_id.get(iid)
            if it is None:
                continue
            if self._is_item_in_current_run(iid) and self._running:
                skipped.append(iid)
                continue
            it["output_format"] = chosen
            self._refresh_pending_epub_mode(it, self._lang())
            changed.append(iid)
        return {
            "ok": True, "format": chosen, "changed": changed, "skipped": skipped,
            "queue": self._serialize_queue(), "active_id": self._active_id,
        }

    def pick_export_folder(self) -> dict:
        """Диалог без изменения папки библиотеки и без импорта книг."""
        paths = self._native_bridge.pick_folder() if self._native_bridge else None
        if not paths:
            return {"ok": True, "cancelled": True}
        return {"ok": True, "folder": str(paths[0] if isinstance(paths, (list, tuple)) else paths)}

    def export_library_copy(self, entry_id: str, fmt: str, destination: str, *, managed: bool = False) -> dict:
        """Экспорт из готового файла в библиотеку или по указанному пользователем пути."""
        lang = self._lang()

        def fail(code):
            return {"ok": False, "code": code, "message": i18n.tr("copy." + code, lang)}

        if not managed and not destination.strip():
            return {"ok": False, "cancelled": True}
        with self._book_save_lock:
            entry = self._library.get_entry(entry_id, checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
            if not entry:
                return {"ok": False, "code": "not_found", "message": i18n.tr("state.book_not_in_library_deleted", lang)}
            if (entry.get("status") != "done" or not entry["finalized"] or entry.get("unsaved")
                    or entry["has_checkpoint"] or self._entry_is_processing(entry_id, entry)):
                return fail("not_ready")
            if not entry["output_exists"] or self._is_app_service_path(entry["output_path"]):
                return fail("missing")
            source = Path(entry["output_path"])
            src = fmt_registry.source_format_of(source)
            if (src != entry["out_format"] or fmt not in fmt_output.copy_formats(src)
                    or (entry["pipeline_mode"] == fmt_registry.PIPELINE_NATIVE_EPUB and src != fmt_registry.EPUB)):
                return fail("format")
            try:
                if managed:
                    return self._add_library_format_locked(entry, source, fmt)
                target = Path(destination.strip())
                reserved = os.path.isreserved(target) if hasattr(os.path, "isreserved") else target.is_reserved()
                if (not target.is_absolute() or target.suffix.lower() != fmt_registry.output_ext(fmt)
                        or not target.parent.is_dir() or reserved
                        or (os.name == "nt" and ":" in str(target)[len(target.drive):])):
                    return fail("destination")
                target = target.parent.resolve(strict=True) / target.name
                if target.is_relative_to(Path(self._library.data_dir).resolve()):
                    return fail("destination")
                try:
                    size = int(source.stat().st_size)
                except OSError:
                    size = 0
                plan = diskspace.SpacePlan()
                diskspace.plan_book_write(plan, target=target, size=size, fmt=fmt,
                                          target_size=size * 3 if src == fmt_registry.EPUB else None)
                with diskspace.reserve(plan) as hold:
                    if not hold.ok:
                        return diskspace.verdict_payload(hold.verdict, lang)
                    result = fmt_output.export_final_copy(source, target, lang=lang)
            except FileExistsError:
                return fail("exists")
            except PermissionError:
                return fail("permission")
            except Exception as exc:
                if diskspace.error_kind(exc):
                    return self._space_error_payload(exc, destination)
                _log.warning("Экспорт копии: %s", type(exc).__name__)
                return fail("failed")
            if not result.ok:
                if result.error_kind:
                    return diskspace.kind_payload(result.error_kind, target, lang)
                return {"ok": False, "code": "failed", "message": result.message}
            return {"ok": True, "path": str(target), "format": fmt, "warnings": list(result.warnings)}

    def _add_library_format_locked(self, entry: dict, source: Path, fmt: str) -> dict:
        """Копия получает собственные файл, рабочий FB2 и историю редактора."""
        import shutil

        root = Path(self._settings.get("library_dir") or lib_store.get_default_library_output_dir())
        book_dir, target, _ = lib_store.resolve_library_book_paths(
            root, author=entry.get("author") or "", title=entry.get("title") or source.stem,
            source_path=source, ext=fmt_registry.output_ext(fmt), create=True,
        )
        new_id = "lib_" + uuid.uuid4().hex
        work = self._library.work_copy_path(new_id)
        created = []
        try:
            # Рабочая копия на томе данных и новый файл с .part на томе библиотеки — до первой записи.
            try:
                src_size = int(source.stat().st_size)
            except OSError:
                src_size = 0
            plan = diskspace.SpacePlan()
            diskspace.plan_book_write(
                plan, target=target, size=src_size, fmt=fmt,
                target_size=src_size * 3 if source.suffix.lower() == ".epub" else None,  # EPUB → FB2 распаковывается
                work=work if fmt != fmt_registry.FB2 else None, label=str(entry.get("title") or ""),
            )
            with diskspace.reserve(plan) as hold:
                if not hold.ok:
                    return diskspace.verdict_payload(hold.verdict, self._lang())
                return self._add_library_format_write_locked(entry, source, fmt, new_id, work, target, book_dir, created)
        except OSError as exc:
            if diskspace.error_kind(exc):
                return self._space_error_payload(exc, str(target))
            raise
        finally:
            for path in reversed(created):
                path.unlink(missing_ok=True)
            try:
                book_dir.rmdir()  # только пустая папка после неудавшегося экспорта
            except OSError:
                pass

    def _add_library_format_write_locked(self, entry: dict, source: Path, fmt: str, new_id: str, work: Path,
                                         target: Path, book_dir: Path, created: list) -> dict:
        gate = self._recovery_gate()
        if gate is not None:
            return gate
        passport = {k: entry[k] for k in ("title", "author", "series", "series_no", "cover_url",
                    "metadata_verified", "metadata_verified_at") if k in entry}
        record = {
            **passport, "id": new_id, "work_id": entry.get("work_id") or entry["id"],
            "source_path": str(target), "output_path": str(target), "book_dir": str(book_dir),
            "status": "done", "finalized": True, "save_mode": "library", "out_format": fmt,
            "work_path": str(work) if fmt != fmt_registry.FB2 else "",
        }
        targets = [(work, "work"), (target, "output")]
        try:
            # Намерение — до первой записи: рабочая копия и файл в библиотеке без записи индекса
            # после обрыва либо доводятся до записи (файл готов), либо убираются (не готов).
            intent = self._begin_intent("add_format", new_id, targets=targets,
                                        args={"new_id": new_id, "book_dir": str(book_dir), "entry": record})
        except OSError as exc:
            return self._space_error_payload(exc, str(target))
        keep_open = False
        try:
            with self._watch_intent(intent, targets):
                if fmt != fmt_registry.FB2:
                    # В этом направлении источником экспорта всегда служит готовый FB2.
                    work.parent.mkdir(parents=True, exist_ok=True)
                    created.append(work)
                    durable.copy_verified(source, work, track=True)
                    durable.crash_point("addformat.after_work")
                result = fmt_output.export_final_copy(work if created else source, target, lang=self._lang())
                if not result.ok:
                    if result.error_kind:
                        return diskspace.kind_payload(result.error_kind, target, self._lang())
                    return {"ok": False, "code": "failed", "message": result.message}
                created.append(target)
                durable.crash_point("addformat.after_target")
                intent.applied()
                self._library.upsert_entry({**record, "size_bytes": target.stat().st_size})
                created.clear()
            return {"ok": True, "entry_id": new_id, "path": str(target), "format": fmt,
                    "warnings": list(result.warnings)}
        except BaseException:
            keep_open = True
            self._abandon_intent_if_untouched(intent)
            raise
        finally:
            if not keep_open:
                self._finish_intent(intent)

    def convert_library_entry(self, entry_id: str, fmt: str) -> dict:
        """Пересобирает готовую книгу библиотеки в другом формате (без ИИ и без новой обработки).

        Новый файл ложится в ту же папку книги, прежний результат (если это не исходник)
        удаляется; рабочий FB2 остаётся основой для следующих конвертаций и правок.
        """
        target_fmt = fmt_registry.normalize_output_format(fmt, default="")
        if str(fmt or "").strip().lower().lstrip(".") != target_fmt:
            return {"ok": False, "code": "bad_format", "message": i18n.tr("state.unknown_format", self._lang())}
        if not fmt_output.is_available(target_fmt):
            return {"ok": False, "code": "unavailable",
                    "message": i18n.tr("state.format_unsupported", self._lang(), format=fmt_registry.output_label(target_fmt))}
        entry = self._library.get_entry(entry_id, checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
        if entry is None:
            return {"ok": False, "code": "not_found", "message": i18n.tr("state.book_not_in_library_deleted", self._lang())}
        if self._running and self._processing_entry_match(entry_id, str(entry.get("source_path") or "")) is not None:
            return {"ok": False, "code": "processing", "message": i18n.tr("meta.processing", self._lang())}
        if entry.get("unsaved"):
            return {"ok": False, "code": "unsaved", "message": i18n.tr("state.save_edits_first", self._lang())}
        if entry.get("has_checkpoint") or entry.get("status") == "stopped":
            return {"ok": False, "code": "unfinished", "message": i18n.tr("state.finish_processing_first", self._lang())}
        if fmt_registry.normalize_pipeline_mode(entry.get("pipeline_mode")) == fmt_registry.PIPELINE_NATIVE_EPUB:
            return {"ok": False, "code": "native_epub",
                    "message": i18n.tr("epub.native.convert_blocked", self._lang())}
        with self._book_save_lock:
            out_s = str(entry.get("output_path") or "")
            out_p = Path(out_s) if out_s else None
            if out_p is None or not out_p.is_file():
                return {"ok": False, "code": "no_file", "message": i18n.tr("state.output_file_missing", self._lang())}
            cur_fmt = fmt_registry.normalize_output_format(
                entry.get("out_format"), default=fmt_registry.format_from_output_path(out_p)
            )
            if cur_fmt == target_fmt:
                return {"ok": True, "changed": False, "library": self._list_library()}
            new_out = out_p.with_suffix(fmt_registry.output_ext(target_fmt))
            if os.path.lexists(new_out):
                return {"ok": False, "code": "exists", "message": i18n.tr("copy.exists", self._lang())}
            work_p = self._library.work_copy_path(entry_id)
            try:
                size = int((work_p if work_p.is_file() else out_p).stat().st_size)
            except OSError:
                size = 0
            plan = diskspace.SpacePlan()
            need = plan.book(entry_id)
            need.add_file(new_out, diskspace.result_bytes(size, target_fmt))  # старый файл освободится только после
            if not work_p.is_file():
                need.add_file(work_p, size)
            verdict = diskspace.check(plan)
            if not verdict.ok:
                return diskspace.verdict_payload(verdict, self._lang())
            gate = self._recovery_gate()
            if gate is not None:
                return gate
            work_final = "" if target_fmt == fmt_registry.FB2 else str(work_p)
            targets = [(new_out, "output"), (work_p, "work")]
            try:
                intent = self._begin_intent("convert", entry_id, targets=targets, args={
                    "output_path": str(new_out), "out_format": target_fmt, "work_path": work_final,
                    "old_output": str(out_p), "derive_output": False,
                    "patch": {"output_path": str(new_out), "out_format": target_fmt, "work_path": work_final,
                              "file_saved": True, "saved_current": True},
                })
            except OSError as exc:
                return self._space_error_payload(exc, str(new_out))  # журнал не записан: файлы не тронуты
            keep_open = False
            try:
                with self._watch_intent(intent, targets):
                    if not work_p.is_file():
                        if cur_fmt == fmt_registry.FB2 and out_p.suffix.lower() == ".fb2":
                            fbs._atomic_write_bytes(work_p, out_p.read_bytes())
                        else:
                            return {"ok": False, "code": "no_work_copy",
                                    "message": i18n.tr("state.work_copy_missing_open", self._lang())}
                    title = str(entry.get("title") or "")
                    if target_fmt == fmt_registry.FB2:
                        try:
                            xml_text, _enc = FB2Document.load(work_p).xml_with_encoding()
                        except Exception:
                            return {"ok": False, "code": "read_failed", "message": i18n.tr("state.work_copy_unreadable", self._lang())}
                        res = fbs.write_fb2_file(xml_text, new_out, fallback_title=title)
                        if not res.ok:
                            if res.error_kind:
                                return diskspace.kind_payload(res.error_kind, new_out, self._lang())
                            return {"ok": False, "code": "write_failed", "message": res.message or "Не удалось записать FB2"}
                    else:
                        exp = fmt_output.convert_file(work_p, new_out, target_fmt, fallback_title=title)
                        if not exp.ok:
                            if exp.error_kind:
                                return diskspace.kind_payload(exp.error_kind, new_out, self._lang())
                            return {"ok": False, "code": "export_failed",
                                    "message": exp.message or "Не удалось собрать книгу в новом формате"}
                    intent.applied()
                    # прежний результат убираем, но исходник пользователя не трогаем
                    try:
                        src_s = str(entry.get("source_path") or "")
                        same_as_source = bool(src_s) and Path(src_s).resolve() == out_p.resolve()
                        if (out_p.resolve() != new_out.resolve() and not same_as_source
                                and self._library.exclusive_output(entry_id) == out_p):
                            out_p.unlink(missing_ok=True)
                    except OSError:
                        pass
                    durable.crash_point("convert.after_unlink")
                    if target_fmt == fmt_registry.FB2:
                        self._library._remove_work_copy(entry_id)
                    try:
                        size = int(new_out.stat().st_size)
                    except OSError:
                        size = int(entry.get("size_bytes") or 0)
                    fields = {
                        "output_path": str(new_out),
                        "out_format": target_fmt,
                        "work_path": work_final,
                        "size_bytes": size,
                        "file_saved": True,
                        "saved_current": True,
                    }
                    out_f = next((f for f in intent.files if f.get("role") == "output" and f.get("after_sha")), None)
                    fields.update(output_sha256=str(out_f["after_sha"]) if out_f else "", output_size=size)
                    self._library.patch_entry(entry_id, fields)
            except BaseException:
                keep_open = True
                self._abandon_intent_if_untouched(intent)
                raise
            finally:
                if not keep_open:
                    self._finish_intent(intent)
            for it in self._items_by_id.values():
                if it.get("library_id") == entry_id:
                    it["save_target"] = str(new_out)
                    it["out_format"] = target_fmt
                    it["work_path"] = fields["work_path"]
                    st = it.get("stats")
                    if isinstance(st, dict):
                        st["fixed_path"] = str(new_out)
                        st["out_format"] = target_fmt
                        st["work_path"] = fields["work_path"]
            return {"ok": True, "changed": True, "path": str(new_out), "format": target_fmt,
                    "library": self._list_library()}

    def remove_library_entry(self, entry_id: str, delete_files: bool = False) -> dict:
        entry = self._library.get_entry(entry_id, checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
        if entry is not None and self._processing_entry_match(
            entry_id, str(entry.get("source_path") or "")
        ) is not None:
            return {
                "ok": False,
                "message": i18n.tr("state.cannot_remove_lib_running", self._lang()),
            }
        with _PENDING_SESSION_LOCK:
            _PENDING_SESSION_FLUSH.pop(str(entry_id or ""), None)
        lib_root = Path(self._settings.get("library_dir") or lib_store.get_default_library_output_dir())
        res = self._library.delete_entry(
            entry_id,
            delete_files=bool(delete_files),
            library_dir=lib_root,
        )
        if delete_files and entry is not None and entry.get("source_path"):
            try:
                bc.clear_proofread_checkpoint(Path(str(entry["source_path"])))
            except Exception:
                pass
        for it in self._items_by_id.values():
            if it.get("library_id") == entry_id:
                it.pop("library_id", None)
        return {
            "ok": True,
            "removed": bool(res.get("removed")),
            "delete_files": bool(delete_files),
            "deleted_files": res.get("deleted_files", []),
            "deleted_dirs": res.get("deleted_dirs", []),
            "errors": res.get("errors", []),
            "library": self._list_library(),
        }

    def clear_library(self, delete_files: bool = False) -> dict:
        if self._running:
            return {
                "ok": False,
                "message": i18n.tr("state.cannot_clear_lib_running", self._lang()),
            }
        with _PENDING_SESSION_LOCK:
            _PENDING_SESSION_FLUSH.clear()
        lib_root = Path(self._settings.get("library_dir") or lib_store.get_default_library_output_dir())
        if delete_files:
            for entry in self._library.list_entries():
                src_s = str(entry.get("source_path") or "").strip()
                if src_s:
                    try:
                        bc.clear_proofread_checkpoint(Path(src_s))
                    except Exception:
                        pass
        res = self._library.clear_library(
            delete_files=bool(delete_files),
            library_dir=lib_root,
        )
        with self._author_ai_lock:
            self._author_ai["seq"] += 1
            self._author_ai.update({
                "running": False,
                "done": 0,
                "total": 0,
                "groups": [],
                "error": "",
                "model": "",
                "checked": False,
                "checked_names": set(),
            })
        try:
            self._library.author_ai_cache.clear()
        except Exception:
            pass
        for it in self._items_by_id.values():
            it.pop("library_id", None)
        return {
            "ok": True,
            "removed_count": int(res.get("removed_count", 0)),
            "delete_files": bool(delete_files),
            "deleted_files": res.get("deleted_files", []),
            "deleted_dirs": res.get("deleted_dirs", []),
            "errors": res.get("errors", []),
            "library_dir": str(lib_root),
            "library": self._list_library(),
        }

    def save_item_edits(
        self, item_id: str, editor_xml: str | None = None, save_mode: str = "sidecar", dismiss_token: str = ""
    ) -> dict:
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        blocked = self._processing_block(item_id, "Нельзя сохранить книгу во время её обработки")
        if blocked:
            return blocked
        with self._book_save_lock:
            out = self._save_item_edits_locked(item, item_id, editor_xml, save_mode)
            if out.get("ok") and dismiss_token:
                prop = item.get("_meta_proposal")
                if isinstance(prop, dict) and prop.get("token") == str(dismiss_token):
                    # «Сохранить без изменений»: пользователь видел данные и оставил их —
                    # в режиме «пока не подтверждена» книга больше не спрашивает.
                    prop["state"] = "dismissed"
                    item["_meta_review_resolved"] = True
                    item["metadata_verified"] = True
                    entry_id = str(item.get("library_id") or "")
                    if entry_id and self._library.get_entry(entry_id) is not None:
                        self._library.patch_entry(entry_id, {"metadata_verified": True,
                                                             "metadata_verified_at": int(time.time() * 1000)})
            return out

    def retry_item_save(self, item_id: str) -> dict:
        """Повторно сохраняет книгу из готовой рабочей FB2-копии (после ошибки экспорта)."""
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "code": "not_found", "message": i18n.tr("state.file_not_found", self._lang())}
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_save_running", self._lang()))
        if blocked:
            return blocked
        with self._book_save_lock:
            work_s = str(item.get("work_path") or (item.get("stats") or {}).get("work_path") or "")
            work_p = Path(work_s) if work_s else self._item_work_path(item)
            draft_p = fmt_output.draft_projection_path(work_p)
            if not work_p.is_file() and not draft_p.is_file():
                return {
                    "ok": False,
                    "code": "no_work_copy",
                    "message": i18n.tr("state.work_copy_missing", self._lang()),
                }
            try:
                if self._item_pipeline_mode(item) == fmt_registry.PIPELINE_NATIVE_EPUB:
                    xml_text = ""
                    if item.get("current_full_xml") and str(item.get("editor_xml") or "").strip():
                        # Текст книги в памяти — самый новый: в нём живые правки XML и решения по
                        # карточкам после снимка обработки (result_xml) и аварийного снимка.
                        self._materialize_pending_xml_decisions(item)
                        xml_text = pv.restore_binaries_from_editor(item["editor_xml"], item.get("bin_map") or {})
                    xml_text = xml_text or (item.get("stats") or {}).get("result_xml") or (
                        draft_p.read_text(encoding="utf-8") if draft_p.is_file() else work_p.read_text(encoding="utf-8")
                    )
                else:
                    xml_text, _enc = FB2Document.load(work_p).xml_with_encoding()
            except Exception:
                return {
                    "ok": False,
                    "code": "read_failed",
                    "message": i18n.tr("state.work_copy_unreadable", self._lang()),
                }
            ok, msg, root = pv.validate_fb2_xml(xml_text)
            if not ok:
                return {"ok": False, "message": msg}
            save_mode = str(item.get("save_mode") or self._settings.get("save_mode") or "library")
            if save_mode != "overwrite" and item.get("save_target"):
                try:
                    if Path(str(item["save_target"])).resolve() == Path(str(item["path"])).resolve():
                        item["save_target"] = ""
                except OSError:
                    pass
            try:
                target = self._resolve_save_target(item, save_mode, root, defer_backup=True)
            except (OSError, ValueError) as exc:
                if isinstance(exc, OSError) and diskspace.error_kind(exc):
                    return self._space_error_payload(exc, str(item.get("path") or ""))
                return {"ok": False, "code": "write_failed", "message": i18n.tr("state.save_failed", self._lang())}
            stem = self._item_stem(item)
            fallback_title = str(item.get("book_title") or stem)
            hold = diskspace.reserve(self._save_space_plan(item, target, xml_text))
            try:
                if not hold.ok:
                    item.pop("_deferred_backup", None)
                    return diskspace.verdict_payload(hold.verdict, self._lang())
                try:
                    self._flush_deferred_backup(item)
                except (OSError, ValueError) as exc:
                    if isinstance(exc, OSError) and diskspace.error_kind(exc):
                        return self._space_error_payload(exc, str(item.get("path") or ""))
                    return {"ok": False, "code": "write_failed", "message": i18n.tr("state.save_failed", self._lang())}
                save_result = self._write_item_book(
                    item, xml_text, target, fallback_title=fallback_title,
                )
            finally:
                hold.release()
            if not save_result.ok:
                err_msg = save_result.message or item.get("stage_detail") or i18n.tr("state.save_failed", self._lang())
                item["stage_detail"] = err_msg
                item["export_failed"] = bool(save_result.valid and (work_p.is_file() or draft_p.is_file()))
                if isinstance(item.get("stats"), dict):
                    st = item["stats"]
                    st["error"] = err_msg
                    st["xsd_valid"] = bool(save_result.valid)
                    st["xsd_errors"] = list(save_result.errors)
                    st["export_failed"] = item["export_failed"]
                    err_head = list(save_result.errors)[:5]
                    err_label = "Ошибки XSD: " if not save_result.valid else "Ошибки экспорта: "
                    st["error_detail"] = diag.mask_secrets(
                        (err_label + " | ".join(err_head)) if err_head else ""
                    )
                self._sync_session_after_native_save_failure(item)
                return {
                    **self._save_failure_payload(save_result),
                    "queue": self._serialize_queue(),
                    "active_id": self._active_id,
                }
            fmt_built = self._item_output_format(item)
            saved_target = save_result.path or target
            item["status"] = "done"
            item["status_label"] = msg_catalog.status_label("done", lang=self._lang())
            item["export_failed"] = False
            item["error_detail"] = ""
            item["stage_detail"] = i18n.tr("state.saved_arrow", self._lang(), name=saved_target.name)
            if isinstance(item.get("stats"), dict):
                st = item["stats"]
                st["status"] = "done"
                st["export_failed"] = False
                st["error"] = ""
                st["error_detail"] = ""
                st["out_format"] = fmt_built
                st["work_path"] = "" if fmt_built == fmt_registry.FB2 else str(self._item_work_path(item))
            if fmt_built == fmt_registry.FB2 and work_p.is_file():
                try:
                    if work_p.resolve() != saved_target.resolve():
                        work_p.unlink(missing_ok=True)
                except OSError:
                    pass
            skipped_list = getattr(save_result, "_native_skipped", None) or []
            if skipped_list:
                self._apply_native_skipped_to_item(item, skipped_list)
                item["stage_detail"] += " · " + i18n.tr("epub.native.skipped_summary", self._lang(), n=len(skipped_list))
            out = self._commit_saved_item(item, save_result, target, xml_text, save_mode=save_mode)
            out["queue"] = self._serialize_queue()
            out["active_id"] = self._active_id
            out["format"] = fmt_built
            return out

    # -- Черновик → финализация (этап 2) ------------------------------------------------

    def resolve_pending_edits(self, item_id: str, action: str) -> dict:
        """Разбирает все оставшиеся спорные правки одним решением перед сохранением книги.

        ``accept`` — «Принять оставшиеся (N) и сохранить»; ``reject`` — «Сохранить без них»:
        спорная правка ещё не внесена в текст (там оригинал), поэтому отклонение XML не меняет.
        """
        act = str(action or "").strip().lower()
        if act == "accept":
            return self.accept_all_pending(item_id, "review")
        if act != "reject":
            return {"ok": False, "code": "bad_action", "message": i18n.tr("state.invalid_action", self._lang())}
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_change_edits_running", self._lang()))
        if blocked:
            return blocked
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        self._cancel_lib_sync_timer(item_id)
        self._materialize_pending_xml_decisions(item)
        prev: dict[str, str] = {}
        with self._edits_lock:
            applied_map = item.setdefault("_applied_decisions", {})
            for c in item.get("edits") or []:
                cid = str(c.get("id") or "")
                if cid and c.get("decision") == "pending":
                    c["decision"] = "rejected"
                    applied_map[cid] = "rejected"
                    prev[cid] = "pending"
            if prev:
                self._bump_edits_version(item)
        if prev:
            self._mark_unsaved(item)
        res_pv = self._build_preview_payload(item)
        lib_list = self._sync_library_index_if_tracked(item)
        if prev:
            self._schedule_lib_sync(item)
        out = {"ok": True, "updated": len(prev), "prev_decisions": prev,
               "edits": list(item["edits"]), "preview": res_pv}
        if lib_list is not None:
            out["library"] = lib_list
        return out

    def _finalize_save_mode(self, item: dict, save_mode: str = "") -> str:
        return str(save_mode or item.get("save_mode") or self._settings.get("save_mode") or "library")

    def finalize_item(self, item_id: str, pending_action: str = "", save_mode: str = "") -> dict:
        """«Сохранить книгу»: черновик записывается в итоговый файл (папка — по актуальному паспорту).

        Если остались спорные правки, без ``pending_action`` (``accept`` | ``reject``) ничего не
        пишется: ответ ``code="pending_review"`` с их числом — интерфейс спрашивает пользователя.
        Окно «Данные книги» сюда не входит: его показывает интерфейс до вызова (как и раньше).
        """
        lang = self._lang()
        item_id = str(item_id or "")
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "code": "not_found", "message": i18n.tr("state.file_not_found", lang)}
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_save_running", lang))
        if blocked:
            return {**blocked, "code": "processing"}
        if item.get("status") != "done":
            return {"ok": False, "code": "not_ready", "message": i18n.tr("state.finalize_not_ready", lang)}
        pending = self._get_decision_counts(item)["pending"]
        if pending > 0:
            act = str(pending_action or "").strip().lower()
            if act not in ("accept", "reject"):
                return {"ok": False, "code": "pending_review", "pending": pending,
                        "message": i18n.tr("state.finalize_pending", lang, n=pending)}
            res = self.resolve_pending_edits(item_id, act)
            if not res.get("ok"):
                return res
        with self._book_save_lock:
            out = self._save_item_edits_locked(item, item_id, None, self._finalize_save_mode(item, save_mode))
        out["finalized"] = bool(out.get("ok"))
        return out

    @staticmethod
    def _size_hint(*paths) -> int:
        """Наибольший размер из существующих файлов (оценка объёма книги без её загрузки)."""
        best = 0
        for p in paths:
            try:
                if p and Path(str(p)).is_file():
                    best = max(best, int(Path(str(p)).stat().st_size))
            except OSError:
                continue
        return best

    def _finalize_space_precheck(self, items: list[dict], entries: list[dict], seen_entries: set[str],
                                 save_mode: str) -> dict | None:
        """Оценка места для «Сохранить все готовые» до записи: ``None`` — хватает (или оценить нечего).

        Пакет идёт по одной книге, поэтому временные файлы считаются по самой тяжёлой, а готовые
        файлы, рабочие копии и сессии всех книг накапливаются. Недоступные тома здесь не
        останавливают пакет: книга на таком томе получит отказ при собственной записи.
        """
        lib_root = Path(self._settings.get("library_dir") or lib_store.get_default_library_output_dir())
        plan = diskspace.SpacePlan()

        def add(entry_id: str, label: str, src_dir: Path, mode: str, fmt: str, native: bool, size: int,
                src_size: int, work: Path) -> None:
            if size <= 0:
                return
            fmt = fmt_registry.normalize_output_format(fmt, default=fmt_registry.FB2)
            folder = lib_root if mode == "library" else src_dir
            diskspace.plan_book_write(
                plan, target=folder / (lib_store.sanitize_fs_name(entry_id, "book") + fmt_registry.output_ext(fmt)),
                size=size, fmt=fmt, native_epub=native and fmt == fmt_registry.EPUB,
                target_size=max(size, src_size) if native else None,
                work=work if (native or fmt != fmt_registry.FB2) else None,
                session_path=self._library.sessions_dir / f"{entry_id}.json.gz", session_size=size // 2, label=label,
            )

        for it in items:
            src = Path(str(it.get("path") or ""))
            eid = self._item_entry_id(it)
            work = self._item_work_path(it)
            size = self._size_hint(work, src, work.with_name(work.stem + ".draft.fb2")) or int(it.get("size_bytes") or 0)
            add(eid, str(it.get("name") or ""), src.parent, self._finalize_save_mode(it, save_mode),
                self._item_output_format(it), self._item_pipeline_mode(it) == fmt_registry.PIPELINE_NATIVE_EPUB,
                size, self._size_hint(src), work)
        for e in entries:
            eid = str(e.get("id") or "")
            if (not eid or eid in seen_entries or e.get("status") != "done" or e.get("has_checkpoint")
                    or (e.get("finalized") and not e.get("unsaved")) or int(e.get("pending_review_count") or 0) > 0):
                continue
            work = self._library.work_copy_path(eid)
            draft = self._library.draft_copy_path(eid)
            size = self._size_hint(work, draft, e.get("output_path"), e.get("source_path")) or int(e.get("size_bytes") or 0)
            src_dir = Path(str(e.get("source_path") or e.get("output_path") or lib_root)).parent
            add(eid, str(e.get("title") or ""), src_dir, str(e.get("save_mode") or save_mode or "library"),
                str(e.get("out_format") or ""),
                fmt_registry.normalize_pipeline_mode(e.get("pipeline_mode")) == fmt_registry.PIPELINE_NATIVE_EPUB,
                size, self._size_hint(e.get("source_path")), work)
        verdict = diskspace.check(plan, workers=1)
        if verdict.status == "not_enough":
            return diskspace.verdict_payload(verdict, self._lang())
        return None

    def _finalize_candidate_reason(self, item: dict) -> str:
        """Почему книгу нельзя сохранить пакетом («» — можно)."""
        if item.get("status") != "done":
            return "not_ready"
        if self._is_item_in_current_run(str(item.get("id") or "")):
            return "processing"
        if self._get_decision_counts(item)["pending"] > 0:
            return "pending_review"
        return ""

    def finalize_all_ready(self, save_mode: str = "", *, confirmed_ids: set[str] | None = None,
                           only_ids: set[str] | None = None) -> dict:
        """«Сохранить все готовые»: финализирует черновики очереди и библиотеки без спорных правок.

        Пропускаются книги со спорными правками (``pending_review``), с данными книги, которые
        по настройке нужно показать пользователю (``needs_metadata``), и книги в обработке —
        их пользователь сохраняет по одной. Книги библиотеки, которые не открыты, ненадолго
        загружаются из черновика и после сохранения закрываются.

        ``confirmed_ids`` — ID книг очереди и записей библиотеки, чей паспорт пользователь только что
        подтвердил («Паспорт пачки» → ``apply_queue_metadata_audit(finalize=True)``): для них проверка
        данных книги в этом вызове не повторяется (в том числе в режиме «всегда»).

        ``only_ids`` — ограничить пакет книгами очереди с этими ID (записи библиотеки вне очереди
        тогда не открываются): так работает «Принять уверенные и сохранить» по выбранным книгам.
        """
        lang = self._lang()
        confirmed = {str(x) for x in (confirmed_ids or ()) if str(x or "")}
        only = None if only_ids is None else {str(x) for x in only_ids if str(x or "")}
        results: list[dict] = []
        needs_passport: list[dict] = []
        seen_entries: set[str] = set()
        candidates: list[tuple[dict, bool]] = []
        for it in list(self._items_by_id.values()):
            if it.get("library_id"):
                seen_entries.add(str(it["library_id"]))
            if only is not None and str(it.get("id") or "") not in only:
                continue
            if it.get("status") == "done" and (not self._item_finalized(it) or it.get("_unsaved")):
                candidates.append((it, False))
        try:
            entries = [] if only is not None else self._library.list_entries(
                checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
        except Exception:
            entries = []
        # До первой записи и до открытия черновиков: хватит ли места на каждом томе для всей пачки.
        no_room = self._finalize_space_precheck([c for c, _ in candidates], entries, seen_entries, save_mode)
        if no_room is not None:
            return {**no_room, "saved": 0, "skipped": 0, "failed": 0, "needs_review": 0, "needs_passport": [],
                    "results": [], "queue": self._serialize_queue(), "active_id": self._active_id}
        for e in entries:
            eid = str(e.get("id") or "")
            if not eid or eid in seen_entries:
                continue
            if e.get("status") != "done" or e.get("has_checkpoint"):
                continue
            if e.get("finalized") and not e.get("unsaved"):
                continue
            if int(e.get("pending_review_count") or 0) > 0:
                results.append({"entry_id": eid, "title": str(e.get("title") or ""), "ok": False,
                                "code": "pending_review"})
                continue
            if self._running and self._processing_entry_match(eid, str(e.get("source_path") or "")) is not None:
                continue
            opened = self.open_from_library(eid, review_only=True)
            item = None
            if opened.get("ok"):
                rid = str((opened.get("review_item") or {}).get("id") or "")
                item = self._items_by_id.get(rid)
            if item is None:
                results.append({"entry_id": eid, "title": str(e.get("title") or ""), "ok": False,
                                "code": "open_failed", "message": str(opened.get("message") or "")})
                continue
            candidates.append((item, True))

        saved = 0
        for item, temp_open in candidates:
            iid = str(item.get("id") or "")
            row = {"item_id": iid, "entry_id": str(item.get("library_id") or ""),
                   "title": str(item.get("book_title") or item.get("name") or "")}
            try:
                reason = self._finalize_candidate_reason(item)
                just_confirmed = bool(confirmed) and (
                    iid in confirmed or str(item.get("library_id") or "") in confirmed
                )
                if not reason and not just_confirmed:
                    prop = self.get_metadata_proposal(iid)
                    if prop.get("ok") and prop.get("needs_review"):
                        reason = "needs_metadata"
                        needs_passport.append(self._passport_row_from_proposal(item, prop))
                if reason:
                    results.append({**row, "ok": False, "code": reason})
                    continue
                with self._book_save_lock:
                    out = self._save_item_edits_locked(item, iid, None, self._finalize_save_mode(item, save_mode))
                if out.get("ok"):
                    saved += 1
                    results.append({**row, "ok": True, "path": str(out.get("path") or "")})
                else:
                    results.append({**row, "ok": False, "code": "save_failed",
                                    "message": str(out.get("message") or ""),
                                    **({"reason": out["code"]} if out.get("code") in ("no_space", "volume_unavailable") else {})})
            except Exception as exc:
                _log.warning("Пакетное сохранение книги не удалось: %s", type(exc).__name__)
                if diskspace.error_kind(exc):
                    pay = self._space_error_payload(exc)
                    results.append({**row, "ok": False, "code": "save_failed", "reason": pay["code"],
                                    "message": pay["message"]})
                    continue
                results.append({**row, "ok": False, "code": "save_failed",
                                "message": i18n.tr("state.save_failed", lang)})
            finally:
                if temp_open and iid and iid != self._active_id and iid not in {q.get("id") for q in self._queue}:
                    self._items_by_id.pop(iid, None)

        skipped = [r for r in results if not r.get("ok") and r.get("code") != "save_failed"]
        failed = [r for r in results if r.get("code") == "save_failed"]
        out = {
            "ok": True,
            "saved": saved,
            "skipped": len(skipped),
            "failed": len(failed),
            "needs_review": sum(1 for r in skipped if r.get("code") in ("pending_review", "needs_metadata")),
            # Книги с неподтверждённым паспортом: интерфейс открывает «Паспорт пачки» и затем зовёт
            # POST /api/queue/metadata-audit/apply с finalize=true (книги сохраняются после подтверждения).
            "needs_passport": needs_passport,
            "results": results,
            "message": i18n.tr("state.finalize_all_done", lang, n=saved),
            "queue": self._serialize_queue(),
            "active_id": self._active_id,
            "library": self._list_library(),
        }
        active = self._items_by_id.get(str(self._active_id or ""))
        if active is not None and active.get("status") == "done":
            try:
                out["preview"] = self._build_preview_payload(active)
            except Exception:
                pass
        return out

    @staticmethod
    def _batch_risk_reason(item: dict) -> str:
        """Почему книгу нельзя сохранять пакетом без явного подтверждения («» — можно).

        Поля статуса ИИ вводятся отдельно, поэтому читаем только через ``get`` с безопасными
        значениями: ``ai_degraded`` (ИИ отключился), ``proofread_unverified`` (частичная вычитка),
        ``ai_status`` / ``stats.ai_status`` в «error|partial|failed|degraded|disabled».
        """
        st = item.get("stats") if isinstance(item.get("stats"), dict) else {}
        ai_status = str(item.get("ai_status") or st.get("ai_status") or "").strip().lower()
        if item.get("ai_degraded") or st.get("ai_degraded") or ai_status in ("error", "failed", "degraded", "disabled"):
            return "ai_failed"
        try:
            unverified = int(item.get("proofread_unverified") or st.get("proofread_unverified_paragraphs") or 0)
        except (TypeError, ValueError):
            unverified = 0
        if unverified > 0 or ai_status == "partial" or st.get("proofread_partial"):
            return "ai_partial"
        return ""

    def _batch_target_items(self, item_ids: list[str] | None) -> list[dict]:
        """Книги очереди для пакетного действия: все или выбранные, в порядке очереди."""
        wanted = None if item_ids is None else {str(x) for x in item_ids if str(x or "")}
        out: list[dict] = []
        for q in list(self._queue):
            iid = str(q.get("id") or "")
            if not iid or (wanted is not None and iid not in wanted):
                continue
            item = self._items_by_id.get(iid)
            if item is not None:
                out.append(item)
        return out

    @staticmethod
    def _batch_confident_ids(item: dict) -> list[str]:
        """Уверенные правки, ещё не решённые (``pending``). Отклонённые пользователем не трогаем."""
        return [
            str(c.get("id")) for c in item.get("edits") or []
            if c.get("id") and not c.get("native_skipped")
            and c.get("confidence", "confident") == "confident" and c.get("decision") == "pending"
        ]

    def batch_review_plan(self, item_ids: list[str] | None = None) -> dict:
        """Сводка для подтверждения массового действия; ничего не меняет."""
        books: list[dict] = []
        for item in self._batch_target_items(item_ids):
            iid = str(item.get("id") or "")
            row = {"item_id": iid, "title": str(item.get("book_title") or item.get("name") or ""),
                   "confident": 0, "review": 0, "risk": "", "skip": ""}
            if item.get("status") != "done":
                row["skip"] = "not_ready"
            elif self._is_item_in_current_run(iid):
                row["skip"] = "processing"
            else:
                conf = self._batch_confident_ids(item)
                pend = self._get_decision_counts(item)["pending"]
                row.update(confident=len(conf), review=max(0, pend - len(conf)),
                           risk=self._batch_risk_reason(item),
                           saved=bool(self._item_finalized(item) and not item.get("_unsaved")))
                if row["saved"] and not conf:
                    row["skip"] = "already_saved"
            books.append(row)
        active = [b for b in books if not b["skip"]]
        return {
            "ok": True, "books": books,
            "total": len(books), "actionable": len(active),
            "confident": sum(b["confident"] for b in active),
            "ready": sum(1 for b in active if b["review"] == 0 and not b["risk"]),
            "needs_review": sum(1 for b in active if b["review"] > 0),
            "risky": sum(1 for b in active if b["risk"]),
        }

    def batch_accept_confident(self, item_ids: list[str] | None = None, *, save: bool = False,
                               confirm_risky_ids: list[str] | None = None, save_mode: str = "") -> dict:
        """Пакетно: принять уверенные правки выбранных книг и (``save``) сохранить готовые.

        Спорные правки («Проверьте») не принимаются никогда: книга с ними остаётся на проверку и не
        сохраняется. Книги с ИИ-сбоем / частичной вычиткой сохраняются только если их ID есть в
        ``confirm_risky_ids``. Принятие идёт через ``accept_edits_batch`` — журнал и отмена прежние.
        """
        lang = self._lang()
        risky_ok = {str(x) for x in (confirm_risky_ids or ()) if str(x or "")}
        rows: list[dict] = []
        accepted_total = 0
        to_save: set[str] = set()
        for item in self._batch_target_items(item_ids):
            iid = str(item.get("id") or "")
            row = {"item_id": iid, "title": str(item.get("book_title") or item.get("name") or ""),
                   "accepted": 0, "remaining_review": 0, "code": "", "ok": True}
            rows.append(row)
            if item.get("status") != "done":
                row.update(ok=False, code="not_ready")
                continue
            if self._is_item_in_current_run(iid):
                row.update(ok=False, code="processing")
                continue
            conf = self._batch_confident_ids(item)
            if conf:
                res = self.accept_edits_batch(iid, conf, "accepted")
                if not res.get("ok"):
                    row.update(ok=False, code="accept_failed", message=str(res.get("message") or ""))
                    continue
                row["accepted"] = int(res.get("updated") or 0)
                accepted_total += row["accepted"]
            row["remaining_review"] = self._get_decision_counts(item)["pending"]
            if row["remaining_review"] > 0:
                row.update(ok=False, code="pending_review")
                continue
            risk = self._batch_risk_reason(item)
            if save and risk and iid not in risky_ok:
                row.update(ok=False, code=risk)
                continue
            if save:
                to_save.add(iid)
        out: dict = {"ok": True, "accepted": accepted_total, "saved": 0, "failed": 0,
                     "needs_passport": [], "no_space": None}
        if save and to_save:
            fin = self.finalize_all_ready(save_mode, only_ids=to_save)
            if fin.get("code") in ("no_space", "volume_unavailable") or fin.get("ok") is False:
                out["no_space"] = {k: fin.get(k) for k in ("code", "message") if fin.get(k)}
                for row in rows:
                    if row["item_id"] in to_save:
                        row.update(ok=False, code="save_failed", reason=str(fin.get("code") or ""))
            else:
                by_id = {str(r.get("item_id") or ""): r for r in fin.get("results") or []}
                for row in rows:
                    r = by_id.get(row["item_id"])
                    if row["item_id"] not in to_save:
                        continue
                    if r is None:
                        row.update(ok=False, code="save_failed")
                    elif r.get("ok"):
                        row["saved"] = True
                    else:
                        row.update(ok=False, code=str(r.get("code") or "save_failed"),
                                   **({"reason": r["reason"]} if r.get("reason") else {}))
                out["needs_passport"] = fin.get("needs_passport") or []
        out["saved"] = sum(1 for r in rows if r.get("saved"))
        out["failed"] = sum(1 for r in rows if r.get("code") == "save_failed")
        out["needs_review"] = sum(1 for r in rows if r.get("code") in ("pending_review", "needs_metadata"))
        out["needs_confirm"] = sum(1 for r in rows if r.get("code") in ("ai_failed", "ai_partial"))
        out["skipped"] = sum(1 for r in rows if not r["ok"] and r.get("code") not in ("save_failed",))
        out["books"] = rows
        out["message"] = i18n.tr("state.batch_review_done", lang, accepted=accepted_total, saved=out["saved"])
        out["queue"] = self._serialize_queue()
        out["active_id"] = self._active_id
        out["library"] = self._list_library()
        active = self._items_by_id.get(str(self._active_id or ""))
        if active is not None and active.get("status") == "done":
            try:
                out["preview"] = self._build_preview_payload(active)
            except Exception:
                pass
        return out

    def _passport_row_from_proposal(self, item: dict, prop: dict) -> dict:
        """Строка «Паспорта пачки» для книги, которой нужна проверка метаданных (ответ ``get_metadata_proposal``)."""
        f = prop.get("fields") if isinstance(prop.get("fields"), dict) else {}

        def cur(key):
            return (f.get(key) or {}).get("current")

        def new(key):
            return (f.get(key) or {}).get("proposed")

        with self._qaudit_lock:
            sug = self._qaudit["suggestions"].get(str(item.get("id") or ""))
        return {
            "item_id": str(item.get("id") or ""), "entry_id": str(item.get("library_id") or ""),
            "name": str(item.get("name") or ""), "reason": str(prop.get("reason") or ""),
            "kind": str((sug or {}).get("kind") or ""),
            "note": str((sug or {}).get("reason") or ""),
            "current": {k: cur(k) for k in ("title", "author", "series", "series_no")},
            "proposed": {k: new(k) for k in ("title", "author", "series", "series_no")},
        }

    def _default_output_format(self) -> str:
        """Формат готовых книг из настроек (недоступный формат откатывается на FB2)."""
        return fmt_output.effective_format(self._settings.get("output_format"))

    def _item_output_format(self, item: dict, *, for_run: bool = False) -> str:
        """Формат, в котором книгу сохраняют.

        ``for_run`` — новый прогон: выбор книги или формат по умолчанию. Для ручного
        сохранения готовой книги берётся формат, в котором она уже собрана.
        """
        chosen = str(item.get("output_format") or "")
        if for_run:
            # Глобальный «Формат очереди» действует и на EPUB-вход; ручной выбор книги важнее.
            # EPUB → EPUB идёт нативно (resolve_pipeline_mode), EPUB → FB2 — через конвертацию.
            return fmt_output.effective_format(chosen or self._settings.get("output_format"))
        if self._item_pipeline_mode(item) == fmt_registry.PIPELINE_NATIVE_EPUB:
            return fmt_registry.EPUB
        built = str(item.get("out_format") or "")
        return fmt_output.effective_format(built or chosen or self._settings.get("output_format"))

    def _native_epub_enabled(self) -> bool:
        return bool(self._settings.get("epub_native", True))

    def _item_pipeline_mode(self, item: dict, *, for_run: bool = False) -> str:
        """``native_epub`` (правки прямо в EPUB) или ``fb2_pipeline`` (через рабочий FB2).

        Для нового прогона режим выбирается по источнику, формату результата и настройке;
        для готовой книги берётся режим, в котором она была обработана (Resume и сохранение
        не меняют контур за спиной у пользователя).
        """
        if for_run:
            return fmt_registry.resolve_pipeline_mode(
                str(item.get("path") or ""),
                self._item_output_format(item, for_run=True),
                native_enabled=self._native_epub_enabled(),
            )
        return fmt_registry.normalize_pipeline_mode(item.get("pipeline_mode"))

    def _native_baseline_path(self, item: dict) -> Path | None:
        """Исходный EPUB книги: сам источник или резервная копия — тот, чей SHA-256 совпал."""
        from app.core.formats.epub_native import find_baseline

        source = str(item.get("path") or "")
        entry_id = str(item.get("library_id") or (lib_store.make_entry_id(Path(source)) if source else ""))
        app_copy = self._library.baseline_path(entry_id) if entry_id else None
        # Последним — эталон черновика в служебной папке приложения (baselines/<id>.epub).
        return find_baseline([item.get("backup_path"), source, source + ".bak" if source else None, app_copy],
                             str(item.get("native_sha256") or ""))

    def _item_work_path(self, item: dict) -> Path:
        """Рабочая FB2-копия книги (для EPUB/AZW3)."""
        src = Path(str(item.get("path") or ""))
        entry_id = str(item.get("library_id") or lib_store.make_entry_id(src))
        return self._library.work_copy_path(entry_id)

    def _write_item_book(self, item: dict, xml_data, target: Path, *, fallback_title: str = ""):
        """Запись книги в формат книги (FB2 проверяется XSD; для EPUB/AZW3 — через рабочую копию)."""
        fmt = self._item_output_format(item)
        if self._item_pipeline_mode(item) == fmt_registry.PIPELINE_NATIVE_EPUB and fmt == fmt_registry.EPUB:
            from app.core.formats.epub_native.document import backup_original

            baseline = self._native_baseline_path(item)
            expected_target_sha = ""
            msg = i18n.tr("epub.native.baseline_missing", self._lang())
            try:
                src = Path(item["path"])
                if baseline is not None and target.resolve() == src.resolve():
                    expected_target_sha = self._trusted_native_source_sha(item, src)
                    if not expected_target_sha:
                        msg = i18n.tr("epub.native.changed", self._lang())
                        baseline = None
                    elif expected_target_sha == item.get("native_sha256"):
                        baseline = backup_original(src, expected_target_sha)
                        item["backup_path"] = str(baseline)
            except OSError:
                baseline = None
            if baseline is None:
                return fbs.Fb2SaveResult(
                    ok=False, valid=True, path=None, target_path=target, errors=(msg,), message=msg,
                )
            save_result, _native = fmt_output.write_native_book(
                xml_data, target, baseline=baseline, work_path=self._item_work_path(item),
                fallback_title=fallback_title, lang=self._lang(),
                expected_target_sha=expected_target_sha, allow_skipped=bool(item.get("export_failed")),
            )
            if _native.skipped:
                save_result._native_skipped = [
                    self._format_native_skip_item(
                        {
                            "ref": s.ref,
                            "chapter": s.chapter,
                            "reason": s.reason,
                            "before": s.before,
                            "after": s.after,
                        },
                        self._lang(),
                    )
                    for s in _native.skipped
                ]
            if _native.metadata_written:
                save_result._native_metadata_written = tuple(_native.metadata_written)
            if _native.output_sha256:
                save_result._native_output_sha256 = _native.output_sha256
            if save_result.ok and expected_target_sha:
                item["native_overwrite_sha256"] = _native.output_sha256
            return save_result
        return fmt_output.write_book(
            xml_data, target, fmt=fmt,
            work_path=self._item_work_path(item) if fmt != fmt_registry.FB2 else None,
            fallback_title=fallback_title,
        )

    def _flush_deferred_backup(self, item: dict) -> None:
        """Копия исходника, отложенная до проверки места (``_resolve_save_target(defer_backup=True)``)."""
        pending = item.pop("_deferred_backup", None)
        if not pending:
            return
        created_bak = lib_store.ensure_source_backup(Path(pending[0]), Path(pending[1]))
        if created_bak is not None:
            item["backup_path"] = str(created_bak)

    def _resolve_save_target(self, item: dict, save_mode: str, root, *, pin_in_place: bool = False,
                             defer_backup: bool = False) -> Path:
        """Куда писать книгу; в режиме библиотеки создаёт папку и копию исходника (как раньше).

        ``pin_in_place`` (диалог метаданных): если книга уже лежит в библиотеке, путь не
        пересчитывается по новому названию/автору — файл переписывается на месте.
        ``defer_backup``: копию исходника не делать сейчас, а запомнить в ``item["_deferred_backup"]``,
        чтобы сначала проверить свободное место (``_flush_deferred_backup`` выполнит копирование).
        """
        item.pop("_deferred_backup", None)
        src = Path(item["path"])
        stem = src.stem[:-4] if src.name.lower().endswith(".fb2.zip") else src.stem
        fmt = self._item_output_format(item)
        ext = fmt_registry.output_ext(fmt)
        if save_mode == "library":
            lib_root = Path(self._settings.get("library_dir") or lib_store.get_default_library_output_dir())
            entry_id = str(item.get("library_id") or lib_store.make_entry_id(src))
            entry = self._library.get_entry(entry_id)
            owned = None
            if (entry and entry.get("save_mode", "library") == "library"
                    and Path(entry.get("source_path") or "") == src):
                owned = self._library.exclusive_output(entry_id)
                if owned and (owned == src or not owned.is_file()
                              or not self._library._is_strictly_within(owned.parent, lib_root)):
                    owned = None
            cur_title, cur_author = self._library_folder_names(
                root, title=str(item.get("book_title") or ""), author=str(item.get("book_author") or ""),
            )
            book_dir, target, bak_p = lib_store.resolve_library_book_paths(
                lib_root, author=cur_author, title=cur_title, source_path=src, ext=ext,
                owned_output=owned, pin_in_place=pin_in_place, create=True,
            )
            if bool(self._settings.get("backup_source", True)):
                original = self._native_baseline_path(item) if self._item_pipeline_mode(item) == fmt_registry.PIPELINE_NATIVE_EPUB else src
                if original and defer_backup:
                    item["_deferred_backup"] = (str(original), str(bak_p))
                elif original:
                    created_bak = lib_store.ensure_source_backup(original, bak_p)
                    if created_bak is not None:
                        item["backup_path"] = str(created_bak)
            item["book_dir"] = str(book_dir)
        elif item.get("_preserve_version_outputs"):
            owned = self._library.exclusive_output(str(item.get("library_id") or ""))
            if owned and owned != src and owned.suffix.lower() == ext and owned.is_file():
                return owned
            # A first save outside the library must also avoid an occupied sidecar name.
            target = src.with_name(fmt_registry.result_name(stem, fmt))
            for number in range(2, 10002):
                if not os.path.lexists(target):
                    break
                target = src.with_name(fmt_registry.result_name(stem, fmt)).with_stem(
                    f"{Path(fmt_registry.result_name(stem, fmt)).stem} ({number})"
                )
            else:
                raise FileExistsError(target)
        elif save_mode == "overwrite" and (
            (fmt == fmt_registry.FB2 and src.suffix.lower() in bc.FB2_EXTS)
            or (fmt != fmt_registry.FB2 and fmt_registry.can_overwrite_source(src, fmt))
        ):
            target = src
        else:
            adjacent = src.with_name(fmt_registry.result_name(stem, fmt))
            target = adjacent if self._item_pipeline_mode(item) == fmt_registry.PIPELINE_NATIVE_EPUB else Path(item["save_target"] or adjacent)
            if target.suffix.lower() != ext:
                target = src.with_name(fmt_registry.result_name(stem, fmt))
            target.parent.mkdir(parents=True, exist_ok=True)
        return target

    @staticmethod
    def _format_native_skip_item(skip: dict, lang: str = "ru") -> dict:
        code = str(skip.get("reason") or "other")
        known = {"protected", "crosses_markup", "merge_unsafe", "removed"}
        key = f"epub.native.skip.{code if code in known else 'other'}"
        out = dict(skip)
        out["reason_text"] = i18n.tr(key, lang)
        return out

    def _apply_native_skipped_to_item(self, item: dict, skipped: list[dict]) -> int:
        if not skipped:
            return 0
        lang = self._lang()
        formatted = [self._format_native_skip_item(s, lang) for s in skipped if isinstance(s, dict)]
        by_ref = {str(s.get("ref") or ""): s for s in formatted if s.get("ref")}
        by_index = {s["p_idx"]: s for s in formatted if s.get("p_idx") is not None}
        changed = 0
        with self._edits_lock:
            for card in item.get("edits") or []:
                skip = None
                cref = str(card.get("native_ref") or "")
                if cref and cref in by_ref:
                    skip = by_ref[cref]
                elif card.get("native_merged_refs"):
                    for mref in card["native_merged_refs"]:
                        if mref in by_ref:
                            skip = by_ref[mref]
                            break
                if skip is None and not cref and card.get("p_idx") is not None:
                    skip = by_index.get(card.get("p_idx"))
                if skip and card.get("decision") in ("accepted", "pending"):
                    reason_text = str(skip.get("reason_text") or i18n.tr("epub.native.skipped_summary", lang, n=1))
                    card.update(
                        decision="rejected",
                        revertible=False,
                        native_skipped=skip,
                        reason=reason_text,
                        summary=reason_text,
                    )
                    item.setdefault("_applied_decisions", {})[card["id"]] = "rejected"
                    changed += 1
            if changed:
                self._bump_edits_version(item)
        return changed

    def revert_unmappable_edits(self, item_id: str) -> dict:
        """Откатывает только непереносимые в EPUB правки, сохраняя остальные ручные изменения."""
        lang = self._lang()
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", lang)}
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_revert_running", lang))
        if blocked:
            return blocked
        if self._item_pipeline_mode(item) != fmt_registry.PIPELINE_NATIVE_EPUB:
            return {"ok": True, "reverted": 0, "preview": self._build_preview_payload(item)}
        from app.core.formats.epub_native import EpubArchive, parse_opf, reconcile, revert_skipped
        from app.core.formats.epub_native.document import projection_to_xml
        from app.core.formats.epub_native.writer import _parse_projection

        baseline = self._native_baseline_path(item)
        if baseline is None:
            return {"ok": False, "message": i18n.tr("epub.native.baseline_missing", lang)}
        self._ensure_item_loaded(item)
        full_xml = pv.restore_binaries_from_editor(item["editor_xml"], item["bin_map"])
        root = _parse_projection(full_xml)
        with EpubArchive.open(baseline) as arch:
            opf = parse_opf(arch)
            rec = reconcile(arch, opf, root, fallback_title=str(item.get("book_title") or ""))
        if not rec.skipped:
            return {"ok": True, "reverted": 0, "preview": self._build_preview_payload(item)}
        reverted = revert_skipped(root, list(rec.skipped))
        new_full_xml = projection_to_xml(root.getroottree())
        stripped, bin_map = pv.strip_binaries_for_editor(new_full_xml)
        item["editor_xml"] = stripped
        item["current_full_xml"] = new_full_xml
        item["bin_map"] = bin_map
        item["_xml_dirty_decisions"] = False
        skipped_dicts = [
            {"ref": s.ref, "chapter": s.chapter, "reason": s.reason, "before": s.before, "after": s.after}
            for s in rec.skipped
        ]
        self._apply_native_skipped_to_item(item, skipped_dicts)
        self._mark_unsaved(item)
        return {
            "ok": True,
            "reverted": reverted,
            "preview": self._build_preview_payload(item),
        }

    def _save_failure_payload(self, save_result) -> dict:
        out = {
            "ok": False,
            "message": save_result.message,
            "path": str(save_result.path) if save_result.path else None,
            "invalid_path": str(save_result.path) if save_result.path else None,
            "report_path": str(save_result.report_path) if save_result.report_path else None,
            "xsd_errors": list(save_result.errors),
            "xsd_valid": bool(save_result.valid),
        }
        kind = str(getattr(save_result, "error_kind", "") or "")
        if kind:
            # Нет места или том пропал: временные файлы убраны, прежние файлы и исходник целы.
            out.update(diskspace.kind_payload(kind, save_result.target_path, self._lang()))
        ns = getattr(save_result, "_native_skipped", None)
        if ns:
            out["native_skipped"] = list(ns)
        return out

    def _commit_saved_item(self, item: dict, save_result, target: Path, full_xml: str,
                           *, save_mode: str, library_extra: dict | None = None) -> dict:
        """Общая часть успешного сохранения: состояние книги, чекпоинт, предпросмотр, библиотека."""
        src = Path(item["path"])
        saved_target = save_result.path or target
        saved_xml = save_result.xml_text or full_xml
        if item.get("status") != "stopped" and self._item_pipeline_mode(item) != fmt_registry.PIPELINE_NATIVE_EPUB:
            bc.clear_proofread_checkpoint(src, pipeline_mode=self._item_pipeline_mode(item))
        self._invalidate_checkpoint_cache(item)
        item["save_target"] = str(saved_target)
        item["save_mode"] = save_mode
        item["book_dir"] = str(saved_target.parent)
        fmt_built = self._item_output_format(item)
        item["out_format"] = fmt_built
        item["work_path"] = str(self._item_work_path(item)) if fmt_built != fmt_registry.FB2 else ""
        item["current_full_xml"] = saved_xml
        stripped_saved, saved_bin_map = pv.strip_binaries_for_editor(saved_xml)
        item["editor_xml"] = stripped_saved
        item["bin_map"] = saved_bin_map
        if self._item_pipeline_mode(item) != fmt_registry.PIPELINE_NATIVE_EPUB:
            item["baseline_editor_xml"] = stripped_saved
        item["_unsaved"] = False
        item["_xml_dirty_decisions"] = False
        # Книга записана целиком в итоговый файл — это и есть финализация черновика.
        item["finalized"] = True
        if isinstance(item.get("stats"), dict):
            item["stats"]["xsd_valid"] = True
            item["stats"]["xsd_fixed"] = bool(save_result.fixed)
            item["stats"]["xsd_errors"] = []
            item["stats"]["fixed_path"] = str(saved_target)
            item["stats"]["save_mode"] = save_mode
            item["stats"]["book_dir"] = item["book_dir"]
            item["stats"]["draft"] = False
            if fmt_built == fmt_registry.FB2:
                item["stats"]["work_path"] = ""
        if fmt_built == fmt_registry.FB2 and self._item_pipeline_mode(item) != fmt_registry.PIPELINE_NATIVE_EPUB:
            # Рабочая копия черновика FB2 больше не нужна: итоговый FB2 и есть книга.
            work_p = self._item_work_path(item)
            try:
                if work_p.is_file() and work_p.resolve() != Path(saved_target).resolve():
                    work_p.unlink(missing_ok=True)
            except OSError:
                pass
        payload = self._build_preview_payload(item)
        lib_list = None
        if item.get("library_id") or item.get("status") in ("done", "stopped"):
            self._save_item_to_library(item, write_session=True, extra_fields=library_extra)
            lib_list = self._list_library()
        out = {
            "ok": True,
            "path": str(saved_target),
            "message": save_result.message or i18n.tr("state.saved_to", self._lang(), name=saved_target.name),
            "preview": payload,
            "xsd_valid": True,
            "xsd_fixed": bool(save_result.fixed),
        }
        if lib_list is not None:
            out["library"] = lib_list
        return out

    def _relocate_before_finalize_locked(self, item: dict, root) -> bool:
        """Перед записью в библиотеку: папка уже сохранённой книги переезжает под актуальный паспорт.

        Иначе повторное «Сохранить» после смены автора/названия (новая обработка, правка XML)
        положило бы новый файл в новую папку, а прежний остался бы в старой. Перенос — тот же,
        что у правки паспорта (``_relocate_book_for_passport_locked``): без файла, вне библиотеки,
        при коллизии или блокировке ничего не двигается, и файл просто пишется по паспорту.
        """
        entry_id = str(item.get("library_id") or "")
        if not entry_id:
            return False
        try:
            entry = self._library.get_entry(entry_id)
        except Exception:
            entry = None
        if entry is None:
            return False
        try:
            moved, _note = self._relocate_book_for_passport_locked(
                entry, root, title=str(item.get("book_title") or ""), author=str(item.get("book_author") or ""),
            )
        except Exception as exc:
            _log.warning("Перенос папки перед сохранением не удался: %s", type(exc).__name__)
            return False
        if moved:
            sess_moved = self._sync_session_paths(self._library.load_session(entry_id), moved)
            self._library.patch_entry(entry_id, moved, session_payload=sess_moved)
            self._close_reloc_intent()
        return bool(moved)

    def _index_matches_saved(self, entry_id: str, target: Path) -> bool:
        """Запись библиотеки уже указывает на только что записанный готовый файл."""
        try:
            entry = self._library.get_entry(entry_id)
        except Exception:
            return False
        return bool(entry and entry.get("output_path")
                    and rec.norm_path(entry["output_path"]) == rec.norm_path(target) and entry.get("finalized"))

    def _finalize_targets(self, item: dict, target: Path) -> list[tuple[Path, str]]:
        """Файлы, которые заменит «Сохранить»: результат, рабочая копия и (нативный EPUB) черновик."""
        fmt = self._item_output_format(item)
        native = self._item_pipeline_mode(item) == fmt_registry.PIPELINE_NATIVE_EPUB and fmt == fmt_registry.EPUB
        targets: list[tuple[Path, str]] = [(target, "output")]
        if native or fmt != fmt_registry.FB2:
            work = self._item_work_path(item)
            targets.append((work, "work"))
            if native:
                targets.append((fmt_output.draft_projection_path(work), "draft"))
        return targets

    def _finalize_intent_args(self, item: dict, target: Path) -> dict:
        fmt = self._item_output_format(item)
        native = self._item_pipeline_mode(item) == fmt_registry.PIPELINE_NATIVE_EPUB and fmt == fmt_registry.EPUB
        work = self._item_work_path(item) if (native or fmt != fmt_registry.FB2) else None
        patch = {"output_path": str(target), "book_dir": str(target.parent), "out_format": fmt, "finalized": True,
                 "unsaved": False, "file_saved": True, "saved_current": True}
        if work is not None:
            patch["work_path"] = str(work)
        return {"output_path": str(target), "out_format": fmt, "work_path": str(work) if work else "",
                "native": native, "derive_output": bool(work is not None and not native), "patch": patch}

    def _save_item_edits_locked(self, item: dict, item_id: str, editor_xml: str | None, save_mode: str) -> dict:
        gate = self._recovery_gate()
        if gate is not None:
            return gate
        self._cancel_lib_sync_timer(item_id)
        explicit_xml = editor_xml is not None and bool(str(editor_xml).strip())
        if not explicit_xml:
            # Пустое значение (ленивый редактор скрытой вкладки) — не правка:
            # сохраняем актуальный XML книги в памяти.
            self._materialize_pending_xml_decisions(item)
        self._ensure_item_loaded(item)
        candidate_xml = str(editor_xml) if explicit_xml else item["editor_xml"]
        full_xml = pv.restore_binaries_from_editor(candidate_xml, item["bin_map"])
        ok, msg, root = pv.validate_fb2_xml(full_xml)
        if not ok:
            return {"ok": False, "message": msg}
        if explicit_xml:
            item["editor_xml"] = candidate_xml
            item["_xml_dirty_decisions"] = False
            self._mark_unsaved(item)

        src = Path(item["path"])
        stem = src.stem[:-4] if src.name.lower().endswith(".fb2.zip") else src.stem
        moved = save_mode == "library" and self._relocate_before_finalize_locked(item, root)
        try:
            target = self._resolve_save_target(item, save_mode, root, pin_in_place=moved, defer_backup=True)
        except (OSError, ValueError) as exc:
            if isinstance(exc, OSError) and diskspace.error_kind(exc):
                return self._space_error_payload(exc, str(item.get("path") or ""))
            return {"ok": False, "code": "write_failed", "message": i18n.tr("state.save_failed", self._lang())}
        # Повторная проверка места прямо перед записью (после пакетной оценки прошло время).
        with diskspace.reserve(self._save_space_plan(item, target, full_xml)) as hold:
            if not hold.ok:
                item.pop("_deferred_backup", None)
                self._sync_session_after_native_save_failure(item)
                return diskspace.verdict_payload(hold.verdict, self._lang())
            try:
                self._flush_deferred_backup(item)
            except (OSError, ValueError) as exc:
                if isinstance(exc, OSError) and diskspace.error_kind(exc):
                    return self._space_error_payload(exc, str(item.get("path") or ""))
                return {"ok": False, "code": "write_failed", "message": i18n.tr("state.save_failed", self._lang())}
            targets = self._finalize_targets(item, target)
            try:
                intent = self._begin_intent("finalize", self._item_entry_id(item), targets=targets,
                                            args=self._finalize_intent_args(item, target))
            except OSError as exc:
                # Намерение не записано — ни один файл книги не тронут.
                item.pop("_deferred_backup", None)
                return self._space_error_payload(exc, str(target))
            keep_open = False
            try:
                with self._watch_intent(intent, targets):
                    save_result = self._write_item_book(
                        item, full_xml, target, fallback_title=str(item.get("book_title") or stem),
                    )
                    if not save_result.ok:
                        self._sync_session_after_native_save_failure(item)
                        return self._save_failure_payload(save_result)
                    intent.applied()
                    out_f = next((f for f in intent.files if f.get("role") == "output" and f.get("after_sha")), None)
                    fingerprint = ({"output_sha256": out_f["after_sha"], "output_size": int(out_f.get("size") or 0)}
                                   if out_f else None)
                    try:
                        result = self._commit_saved_item(item, save_result, target, full_xml, save_mode=save_mode,
                                                         library_extra=fingerprint)
                    except OSError as exc:
                        if not diskspace.error_kind(exc):
                            raise
                        # Файл книги уже записан целиком; не вышло обновить запись библиотеки.
                        # Книга остаётся «Не сохранено»: повторное сохранение безопасно и завершит запись;
                        # намерение остаётся и согласует индекс при следующем запуске.
                        keep_open = True
                        item["_unsaved"] = True
                        return {**self._space_error_payload(exc, str(target)), "file_saved": True, "path": str(target)}
                    durable.crash_point("finalize.after_index")
                    if (item.get("library_id") or item.get("status") in ("done", "stopped")) \
                            and not self._index_matches_saved(self._item_entry_id(item), target):
                        keep_open = True  # запись библиотеки не обновилась: согласует восстановление
                    return result
            except BaseException:
                keep_open = True
                self._abandon_intent_if_untouched(intent)
                raise
            finally:
                if not keep_open:
                    self._finish_intent(intent)

    def _space_error_payload(self, exc: BaseException, path: str = "") -> dict:
        """Ответ API по реальной ошибке записи (нет места / том недоступен)."""
        return (diskspace.exception_payload(exc, path or None, self._lang())
                or {"ok": False, "code": "write_failed", "message": i18n.tr("state.save_failed", self._lang())})

    def _save_space_plan(self, item: dict, target: Path, full_xml: str) -> diskspace.SpacePlan:
        """Что запишет «Сохранить»: результат, рабочая копия, сессия — по томам, каждый путь один раз."""
        fmt = self._item_output_format(item)
        native = self._item_pipeline_mode(item) == fmt_registry.PIPELINE_NATIVE_EPUB and fmt == fmt_registry.EPUB
        size = len(full_xml.encode("utf-8"))
        target_size = None
        if native:
            try:
                target_size = max(int(Path(item["path"]).stat().st_size), int(target.stat().st_size), size)
            except (OSError, KeyError):
                target_size = size
        plan = diskspace.SpacePlan()
        backup = item.get("_deferred_backup")  # (исходник, куда копировать) — копия ещё не сделана
        diskspace.plan_book_write(
            plan, target=target, size=size, fmt=fmt, native_epub=native, target_size=target_size,
            backup=backup[1] if backup else None, backup_size=self._size_hint(backup[0]) if backup else 0,
            work=self._item_work_path(item) if (native or fmt != fmt_registry.FB2) else None,
            session_path=self._library.sessions_dir / f"{self._item_entry_id(item)}.json.gz",
            session_size=size // 2, label=str(item.get("name") or ""),
        )
        return plan

    @staticmethod
    def _item_entry_id(item: dict) -> str:
        return str(item.get("library_id") or lib_store.make_entry_id(Path(str(item.get("path") or ""))))

    def _sync_session_after_native_save_failure(self, item: dict) -> None:
        """Неудачное «Сохранить» нативного EPUB могло обновить аварийный снимок ``.draft.fb2``.

        Сессия пишется заново из того же состояния книги (XML + карточки): её метка снимка
        совпадает с новым ``.draft.fb2``, и после перезапуска открывается согласованная пара,
        а Retry по-прежнему находит снимок на диске.
        """
        if self._item_pipeline_mode(item) != fmt_registry.PIPELINE_NATIVE_EPUB or not item.get("library_id"):
            return
        try:
            self._sync_library_if_tracked(item)
        except Exception as exc:
            _log.warning("Сессия черновика после ошибки сохранения не записана: %s", type(exc).__name__)

    # -- Диалог метаданных по кнопке «Сохранить» (этап F) -----------------------------

    @staticmethod
    def _item_stem(item: dict) -> str:
        src = Path(str(item.get("path") or ""))
        return src.stem[:-4] if src.name.lower().endswith(".fb2.zip") else src.stem

    @staticmethod
    def _item_ai_meta_fields(item: dict) -> set[str]:
        """Какие поля пайплайн заполнил ответом ИИ без проверки (этап «Метаданные»)."""
        out: set[str] = set()
        for c in item.get("edits") or []:
            if not isinstance(c, dict) or c.get("kind") != "metadata":
                continue
            summary = str(c.get("summary") or "")
            if summary.startswith(("Восстановлено название", "Restored title")):
                out.add("title")
            elif summary.startswith(("Восстановлен автор", "Restored author")):
                out.add("author")
        return out

    def _meta_review_state_block(self, item: dict) -> str:
        """Пустая строка — диалог допустим; иначе причина, по которой «Сохранить» идёт без него."""
        if str(item.get("status") or "") != "done":
            return "not_done"
        try:
            if bc.has_proofread_checkpoint(
                Path(str(item.get("path") or "")),
                pipeline_mode=self._item_pipeline_mode(item),
                source_sha256=str(item.get("native_sha256") or item.get("source_sha256") or "") or None,
            ):
                return "checkpoint"
        except Exception:
            return "checkpoint"
        return ""

    @staticmethod
    def _editor_root(item: dict):
        try:
            return fbs.parse_xml_text(str(item.get("editor_xml") or ""))
        except Exception:
            return None

    def _meta_sample_from_root(self, root) -> str:
        if root is None:
            return ""
        try:
            ann = root.find(f".//{core.F}title-info/{core.F}annotation")
            ann_txt = " ".join("".join(ann.itertext()).split())[:500] if ann is not None else ""
            body = bc.FB2RepairEngineV2._body_sample(root, 1500)
            return (f"Аннотация: {ann_txt}\n\n" if ann_txt else "") + body
        except Exception:
            return ""

    def _find_library_author_match(self, current_author: str) -> str:
        """Если автор сокращён инициалами («Грошев Н.Г.»), ищет однозначное полное имя в библиотеке."""
        cur_str = str(current_author or "").strip()
        if not cur_str or cur_str == author_merge.NO_AUTHOR:
            return ""
        is_abbr_fn = getattr(mfix, "is_abbreviated_author", None)
        if callable(is_abbr_fn):
            if not is_abbr_fn(cur_str):
                return ""
        else:
            words = author_merge.parse_name(cur_str)
            if not words or not any(len(w) == 1 for w in words):
                return ""
        cur_cands = author_merge._candidates(cur_str)
        if not cur_cands:
            return ""

        try:
            aliases = self._library.author_aliases.aliases()
        except Exception:
            aliases = {}
        raw_names: list[str] = []
        try:
            for entry in self._library.list_entries():
                a = str(entry.get("author") or "").strip()
                if a:
                    raw_names.append(a)
        except Exception:
            pass
        for target_name in aliases.values():
            t = str(target_name or "").strip()
            if t:
                raw_names.append(t)

        matches: dict[str, str] = {}
        for raw_name in raw_names:
            cand = author_merge.resolve_alias(raw_name, aliases)
            if not cand or cand == author_merge.NO_AUTHOR:
                continue
            s_key = author_merge.safe_key(cand)
            if s_key is None:
                continue
            if author_merge.names_conflict(cur_str, cand):
                continue
            cand_cands = author_merge._candidates(cand)
            if any(
                sa == sb and ia == ib and fb
                for (sa, ia, _fa) in cur_cands
                for (sb, ib, fb) in cand_cands
            ):
                matches.setdefault(s_key, cand)
        if len(matches) == 1:
            return next(iter(matches.values()))
        return ""

    def _build_meta_proposal(self, item: dict, root, *, ai_res: dict | None = None, ai_used: bool = False,
                             ai_failed: bool = False, model: str = "") -> dict:
        """Строит и запоминает на книге серверное предложение (клиент его не присылает)."""
        cur = fb2_meta.read_title_info(root)
        stem = self._item_stem(item)
        lib_author = self._find_library_author_match(cur["author"])
        if not lib_author and (mfix.blank_author(cur["author"]) or mfix.has_oblique_author(cur["author"])):
            try:
                lib_entries = self._library.list_entries()
            except Exception:
                lib_entries = []
            lib_author = mfix.find_library_author_for_book(
                lib_entries, title=cur["title"], series=str(cur.get("series") or ""), stem=stem,
                exclude_id=str(item.get("library_id") or ""),
            )
        web_author = ""
        can_fix_author = (
            mfix.blank_author(cur["author"]) or mfix.is_abbreviated_author(cur["author"])
            or mfix.has_oblique_author(cur["author"])
        )
        if can_fix_author and not lib_author and not (ai_res and ai_res.get("last_name")):
            effective_title = (ai_res or {}).get("title") or mfix.clean_title(cur["title"] or stem).title
            web_author, _web_src = mfix.resolve_author_via_web(effective_title, cur["author"], stem)
        build_kwargs: dict = {
            "current_title": cur["title"],
            "current_author": cur["author"],
            "stem": stem,
            "ai": ai_res,
        }
        try:
            sig = inspect.signature(mfix.build_proposal).parameters
            if "library_author" in sig:
                build_kwargs["library_author"] = lib_author
            if "web_author" in sig:
                build_kwargs["web_author"] = web_author
        except (TypeError, ValueError):
            pass
        prop = mfix.build_proposal(**build_kwargs)
        state = {
            "token": "mp_" + uuid.uuid4().hex[:16],
            "built_at": time.time(),
            "state": "open",
            "proposal": None,
            "sources": {},
            "method": "",
            "confidence": 0.0,
            "notes": [],
            "ai_used": bool(ai_used),
            "ai_failed": bool(ai_failed),
            "model": str(model or ""),
        }
        if prop is not None:
            state.update(
                proposal={"title": prop.title, "author": prop.author, "series": prop.series,
                          "series_no": prop.series_no},
                sources=dict(prop.sources),
                method=prop.method,
                confidence=round(float(prop.confidence or 0.0), 2),
                notes=list(prop.notes),
            )
        item["_meta_proposal"] = state
        return state

    def _prepare_meta_proposal_ai(self, item: dict, ai: dict) -> None:
        """Конец пайплайна: запрос к ИИ только для книг, которым нужна проверка названия/автора."""
        root = self._editor_root(item)
        if root is None:
            return
        cur = fb2_meta.read_title_info(root)
        stem = self._item_stem(item)
        if not (mfix.is_suspect(cur["title"], cur["author"], stem) or self._item_ai_meta_fields(item)):
            return
        engine = None
        ai_res = None
        failed = False
        try:
            engine = bc.FB2RepairEngineV2(usage_sink=self._make_ledger_sink(item))
            engine.ui_lang = self._lang()
            engine.reset_usage_tracking(ai["pricing"], model=ai["model"], provider_id=ai["provider_id"])
            client = engine.make_client(
                ai["base_url"], api_key=ai["api_key"], timeout=ai["timeout"], provider_id=ai["provider_id"]
            )
            sample = self._meta_sample_from_root(root)
            raw = engine.suggest_book_metadata(
                client, ai["model"], filename=Path(str(item.get("path") or "")).name,
                title=cur["title"], author=cur["author"], sample=sample, fast_no_think=ai["fast_no_think"],
            )
            ai_res = mfix.validate_ai_result(raw, sample=sample, filename_text=stem + " " + cur["title"])
        except Exception as exc:
            failed = True
            _log.warning("Запрос метаданных к ИИ не удался: %s", diag.mask_secrets(str(exc))[:200])
        finally:
            try:
                if engine is not None:
                    engine._close_active_http_client()
            except Exception:
                pass
        self._build_meta_proposal(item, root, ai_res=ai_res, ai_used=True, ai_failed=failed, model=ai["model"])

    def _meta_review_mode(self) -> str:
        """Режим окна «Данные книги»: ``unverified`` | ``always`` | ``off`` (см. настройки v3)."""
        return app_meta.normalize_metadata_review_mode(self._settings.get("metadata_review_on_save"))

    def _item_metadata_verified(self, item: dict) -> bool:
        """Паспорт книги подтверждён пользователем (флаг книги или запись библиотеки)."""
        if item.get("metadata_verified"):
            return True
        entry_id = str(item.get("library_id") or "")
        if not entry_id:
            return False
        try:
            entry = self._library.get_entry(entry_id)
        except Exception:
            return False
        return bool(entry and entry.get("metadata_verified"))

    def get_metadata_proposal(self, item_id: str, force: bool = False) -> dict:
        """Нужен ли диалог метаданных для «Сохранить» и что в нём показать.

        Режимы (``metadata_review_on_save``): ``off`` — не спрашивать; ``unverified`` — спрашивать,
        пока паспорт книги не подтверждён (окно открывается, только если есть что проверить);
        ``always`` — окно при каждом сохранении готовой книги, даже без предложений.
        ``force`` — пользователь сам открыл «Данные книги» (плашка паспорта): как ``always``.
        """
        item_id = str(item_id or "")
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "code": "not_found", "message": i18n.tr("state.item_not_in_queue", self._lang())}
        blocked = self._processing_block(item_id, "Нельзя сохранить книгу во время её обработки")
        if blocked:
            return {**blocked, "code": "processing"}
        real_setting = self._meta_review_mode()
        setting = "always" if force else real_setting
        base = {"ok": True, "item_id": item_id, "setting": real_setting, "needs_review": False}
        if setting == "off":
            return {**base, "reason": "off"}
        reason = self._meta_review_state_block(item)
        if reason:
            return {**base, "reason": reason}
        if setting != "always":
            # «Пока не подтверждена»: один раз на книгу (и не повторно в этой сессии после «Сохранить без изменений»)
            if item.get("_meta_review_resolved"):
                return {**base, "reason": "resolved"}
            if self._item_metadata_verified(item):
                return {**base, "reason": "verified"}
        with self._book_save_lock:
            self._materialize_pending_xml_decisions(item)
            self._ensure_item_loaded(item)
            root = self._editor_root(item)
            if root is None:
                return {**base, "reason": "invalid_xml"}
            cur = fb2_meta.read_title_info(root)
            state = item.get("_meta_proposal")
            if not isinstance(state, dict):
                # После перезапуска или открытия из библиотеки: только локальная очистка, без ИИ
                state = self._build_meta_proposal(item, root)
            proposal = state.get("proposal") if isinstance(state.get("proposal"), dict) else None
            sources = dict(state.get("sources") or {})
            if proposal is not None and not any(
                (proposal.get(k) not in (None, "") and proposal.get(k) != cur.get(k))
                for k in ("title", "author", "series", "series_no")
            ):
                proposal = None  # уже совпадает с книгой
            ai_fields = self._item_ai_meta_fields(item)
            stem = self._item_stem(item)
            mprop = None
            if proposal is not None:
                author_parts = str(proposal.get("author") or "").split(None, 1)
                p_first = author_parts[0] if len(author_parts) >= 1 else ""
                p_last = author_parts[1] if len(author_parts) >= 2 else ""
                mprop = mfix.Proposal(
                    title=str(proposal.get("title") or ""),
                    first_name=p_first,
                    last_name=p_last,
                    series=str(proposal.get("series") or ""),
                    series_no=proposal.get("series_no"),
                )
            need, why = mfix.needs_review(
                {"title": cur["title"], "author": cur["author"]}, mprop, stem, ai_meta_edits=bool(ai_fields),
                mode=setting,
            )
            if not need:
                return {**base, "reason": "none"}
            fields = {}
            shown = dict(cur)
            if mfix.blank_author(cur["author"]):
                shown["author"] = ""  # заглушка Unknown Unknown показывается как «без автора»
            for key in ("title", "author", "series", "series_no"):
                prop_v = proposal.get(key) if proposal else None
                has_prop = prop_v not in (None, "") and prop_v != cur.get(key)
                fields[key] = {
                    "current": shown.get(key),
                    "proposed": prop_v if has_prop else shown.get(key),
                    "changed": bool(has_prop),
                    "source": (sources.get("series" if key == "series_no" else key)
                               or ("filename" if key == "series_no" else "ai")) if has_prop else "",
                    "current_source": "pipeline_ai" if key in ai_fields else "",
                }
            target = Path(str(item.get("save_target") or ""))
            return {
                **base,
                "needs_review": True,
                "reason": why,
                "token": state["token"],
                "fields": fields,
                "ai": {"used": bool(state.get("ai_used")), "failed": bool(state.get("ai_failed")),
                       "model": str(state.get("model") or "")},
                "method": str(state.get("method") or ""),
                "confidence": float(state.get("confidence") or 0.0),
                "notes": list(state.get("notes") or []),
                "target": {"file_name": target.name if str(item.get("save_target") or "") else "",
                           "exists": bool(str(item.get("save_target") or "") and target.is_file())},
                "writes_file": True,
            }

    def _passport_confirmed_after_save_locked(self, item: dict, out: dict, *, title: str, author: str) -> None:
        """После сохранения книги из окна «Данные книги»: паспорт подтверждён, папка — по паспорту.

        Книга уже записана целиком (``_commit_saved_item``), поэтому шаги записи файла и сессии
        пропускаются (``_apply_book_metadata_locked(book_saved=True)``). Если папка книги
        переехала, ответ получает новые путь, предпросмотр и библиотеку.
        """
        item["metadata_verified"] = True
        item.pop("_meta_proposal", None)
        entry_id = str(item.get("library_id") or "")
        if not entry_id or self._library.get_entry(entry_id) is None:
            return
        res = self._apply_book_metadata_locked(entry_id, {"title": title, "author": author}, verified=True,
                                               book_saved=True)
        if res.get("relocated"):
            out["path"] = str(item.get("save_target") or out.get("path") or "")
            out["preview"] = self._build_preview_payload(item)
            out["library"] = self._list_library()
        if res.get("message"):
            out["relocate_message"] = str(res["message"])

    def confirm_metadata_and_save(self, item_id: str, token: str = "", values: dict | None = None,
                                  save_mode: str = "sidecar") -> dict:
        """«Подтвердить и сохранить»: значения пользователя в title-info и обычное сохранение одной записью.

        Состояние книги меняется только после успешной атомарной записи файла; тело книги и binary
        сверяются по c14n до и после. Копия для отката — «Сохранить без изменений» этого же момента.
        """
        item_id = str(item_id or "")
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "code": "not_found", "message": i18n.tr("state.file_not_found", self._lang())}
        blocked = self._processing_block(item_id, "Нельзя сохранить книгу во время её обработки")
        if blocked:
            return {**blocked, "code": "processing"}
        with self._book_save_lock:
            return self._confirm_metadata_and_save_locked(item_id, token, values, save_mode)

    def update_item_passport(self, item_id: str, values: dict | None = None) -> dict:
        """Режим «только правка» для плашки паспорта в шапке ревью (без финализации книги)."""
        lang = self._lang()
        item_id = str(item_id or "")
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "code": "not_found", "message": i18n.tr("state.item_not_in_queue", lang)}
        blocked = self._processing_block(item_id, i18n.tr("state.cannot_edit_running", lang))
        if blocked:
            return {**blocked, "code": "processing"}
        with self._book_save_lock:
            self._cancel_lib_sync_timer(item_id)
            self._materialize_pending_xml_decisions(item)
            self._ensure_item_loaded(item)
            root0 = self._editor_root(item)
            entry_id = str(item.get("library_id") or "")
            entry = self._library.get_entry(entry_id) if entry_id else None
            if root0 is not None:
                cur = fb2_meta.read_title_info(root0)
            else:
                cur = self._passport_current(item, entry)
            vals, errors = mfix.sanitize_user_values(values, current_author=cur.get("author") or "", lang=lang)
            if errors or vals is None:
                return {"ok": False, "code": "invalid_values", "errors": errors, "message": i18n.tr("meta.err.check_fields", lang)}
            norm = mfix.clean_user_text
            author_changed = bool(vals["author"]) and vals["author"] != norm(cur.get("author"))[0]
            unchanged = (
                vals["title"] == norm(cur.get("title"))[0]
                and not author_changed
                and vals["series"] == norm(cur.get("series"))[0]
                and str(vals["series_no"] or "") == str(cur.get("series_no") or "")
            )
            now_ms = int(time.time() * 1000)
            if entry is not None:
                if unchanged:
                    self._qaudit_invalidate_item(item, settled=True)
                    self._library.patch_entry(entry_id, {"metadata_verified": True, "metadata_verified_at": now_ms})
                    item["metadata_verified"] = True
                    item["_meta_review_resolved"] = True
                    item.pop("_meta_proposal", None)
                    return {
                        "ok": True,
                        "changed": False,
                        "message": i18n.tr("state.passport_updated", lang),
                        "preview": self._build_preview_payload(item),
                        "queue": self._serialize_queue(),
                        "library": self._list_library(),
                    }
                eff_author = vals["author"] or str(cur.get("author") or "").strip()
                parts = mfix.split_author(eff_author) if eff_author else None
                fn, mn, ln = parts if parts else ("", "", "")
                first = f"{fn} {mn}".strip() if mn else fn
                prop = {
                    "title": vals["title"],
                    "first_name": first,
                    "last_name": ln,
                    "series": vals["series"],
                    "series_no": vals["series_no"],
                    "exact": True,
                    "author_parts": parts,
                    "method": "user",
                    "confidence": 1.0,
                }
                res = self._apply_book_metadata_locked(entry_id, prop, verified=True)
                if not res.get("ok"):
                    return res
                item["_meta_review_resolved"] = True
                return {
                    "ok": True,
                    "changed": True,
                    "file_written": bool(res.get("file_written")),
                    "relocated": bool(res.get("relocated")),
                    "message": str(res.get("message") or i18n.tr("state.passport_updated", lang)),
                    "preview": self._build_preview_payload(item),
                    "queue": self._serialize_queue(),
                    "library": self._list_library(),
                }
            # Книга в очереди без записи в библиотеке: правим XML в памяти
            self._qaudit_invalidate_item(item, settled=True)
            if root0 is not None:
                eff_author = vals["author"] or str(cur.get("author") or "").strip()
                parts = mfix.split_author(eff_author) if eff_author else None
                root1 = copy.deepcopy(root0)
                fb2_meta.set_title_info(
                    root1, title=vals["title"], author=parts, series=vals["series"], series_no=vals["series_no"],
                )
                patched = fbs._serialize_root(root1)
                item["editor_xml"] = patched
                try:
                    item["current_full_xml"] = pv.restore_binaries_from_editor(patched, item.get("bin_map") or {})
                except Exception:
                    pass
            item["book_title"] = vals["title"]
            if vals["author"]:
                item["book_author"] = vals["author"]
            item["metadata_verified"] = True
            item["_meta_review_resolved"] = True
            item.pop("_meta_proposal", None)
            return {
                "ok": True,
                "changed": not unchanged,
                "message": i18n.tr("state.passport_updated", lang),
                "preview": self._build_preview_payload(item),
                "queue": self._serialize_queue(),
                "library": self._list_library(),
            }

    def _confirm_metadata_and_save_locked(self, item_id: str, token: str = "", values: dict | None = None,
                                          save_mode: str = "sidecar") -> dict:
            item = self._items_by_id.get(item_id)
            state = item.get("_meta_proposal") if item is not None else None
            if not isinstance(state, dict) or not token or str(token) != str(state.get("token") or ""):
                return {"ok": False, "code": "stale_proposal",
                        "message": i18n.tr("state.meta_changed_reopen", self._lang())}
            reason = self._meta_review_state_block(item)
            if reason:
                return {"ok": False, "code": reason, "message": i18n.tr("state.processing_not_finished", self._lang())}
            self._cancel_lib_sync_timer(item_id)
            self._materialize_pending_xml_decisions(item)
            self._ensure_item_loaded(item)
            editor0 = str(item.get("editor_xml") or "")
            bin_map = dict(item.get("bin_map") or {})
            root0 = self._editor_root(item)
            if root0 is None:
                return {"ok": False, "code": "invalid_xml", "message": i18n.tr("state.xml_parse_cancelled", self._lang())}
            cur = fb2_meta.read_title_info(root0)
            vals, errors = mfix.sanitize_user_values(values, current_author=cur["author"], lang=self._lang())
            if errors:
                return {"ok": False, "code": "invalid_values", "errors": errors, "message": i18n.tr("meta.err.check_fields", self._lang())}
            author_parts = None
            if vals["author"] and vals["author"] != cur["author"]:
                author_parts = mfix.split_author(vals["author"])
            root1 = copy.deepcopy(root0)
            try:
                changed = fb2_meta.set_title_info(
                    root1, title=vals["title"], author=author_parts, series=vals["series"],
                    series_no=vals["series_no"],
                )
            except ValueError as exc:
                return {"ok": False, "code": "no_title_info", "message": str(exc)}
            if fb2_meta.content_digest(root0) != fb2_meta.content_digest(root1):
                return {"ok": False, "code": "content_changed",
                        "message": i18n.tr("state.meta_would_touch_text", self._lang())}
            if not changed:
                out = self._save_item_edits_locked(item, item_id, None, save_mode)
                if out.get("ok"):
                    state["state"] = "confirmed"
                    item["_meta_review_resolved"] = True
                    self._passport_confirmed_after_save_locked(item, out, title=vals["title"],
                                                               author=vals["author"] or cur["author"])
                out["metadata"] = {"applied": False, "changed": False, "file_written": False}
                return out

            full0 = pv.restore_binaries_from_editor(editor0, bin_map)
            full1 = pv.restore_binaries_from_editor(fbs._serialize_root(root1), bin_map)
            if self._item_pipeline_mode(item) == fmt_registry.PIPELINE_NATIVE_EPUB:
                # Слепок нативного EPUB — не FB2 для XSD; его целостность проверяет сборка EPUB.
                # Обе стороны сериализуются одинаково, иначе сверка текста видит разницу в пробелах между тегами.
                valid0, text0, _e0 = True, pv.restore_binaries_from_editor(fbs._serialize_root(root0), bin_map), ()
                valid1, text1, errors1 = True, full1, ()
            else:
                valid0, text0, _e0, _f0, _a0 = fbs.validate_or_fix_xml(full0, fallback_title=cur["title"])
                valid1, text1, errors1, _f1, _a1 = fbs.validate_or_fix_xml(full1, fallback_title=vals["title"])
            if not valid1:
                return {"ok": False, "code": "xsd_invalid",
                        "message": i18n.tr("state.meta_fb2_invalid", self._lang()),
                        "xsd_errors": list(errors1)[:20], "xsd_valid": False}
            try:
                d0 = fb2_meta.content_digest(fbs.parse_xml_text(text0))
                d1 = fb2_meta.content_digest(fbs.parse_xml_text(text1))
            except Exception:
                d0, d1 = "a", "b"
            if d0 != d1:
                return {"ok": False, "code": "content_changed",
                        "message": i18n.tr("state.structure_check_diverges", self._lang())}

            src = Path(item["path"])
            entry_id = str(item.get("library_id") or lib_store.make_entry_id(src))
            backup_path = self._meta_backup_path(entry_id)
            try:
                old_backup = backup_path.read_bytes() if backup_path.is_file() else None
            except OSError:
                old_backup = None
            bk = fb2_meta.ensure_revert_backup(backup_path, text0.encode("utf-8"))
            if not bk["ok"]:
                _log.warning("Не удалось подготовить копию для отката метаданных")
                return {"ok": False, "code": "backup_failed",
                        "message": i18n.tr("state.backup_copy_failed", self._lang())}

            def _rollback_backup() -> None:
                try:
                    if old_backup is None:
                        backup_path.unlink(missing_ok=True)
                    elif not bk["kept"]:
                        fbs._atomic_write_bytes(backup_path, old_backup)
                except OSError:
                    pass

            try:
                target = self._resolve_save_target(item, save_mode, root1, pin_in_place=True, defer_backup=True)
                with diskspace.reserve(self._save_space_plan(item, target, full1)) as hold:
                    if hold.ok:
                        self._flush_deferred_backup(item)
                        save_result = self._write_item_book(item, full1, target, fallback_title=vals["title"])
            except Exception as exc:
                _rollback_backup()
                _log.warning("Сохранение с метаданными не удалось: %s", type(exc).__name__)
                if diskspace.error_kind(exc):
                    return self._space_error_payload(exc)
                return {"ok": False, "code": "write_failed", "message": i18n.tr("state.book_write_failed", self._lang())}
            if not hold.ok:
                _rollback_backup()
                return diskspace.verdict_payload(hold.verdict, self._lang())
            if not save_result.ok:
                _rollback_backup()
                failure = self._save_failure_payload(save_result)
                return failure if failure.get("code") in ("no_space", "volume_unavailable") else {**failure, "code": "write_failed"}

            is_native = self._item_pipeline_mode(item) == fmt_registry.PIPELINE_NATIVE_EPUB
            saved_path = Path(save_result.path or target)
            if not is_native and self._item_output_format(item) != fmt_registry.FB2:
                saved_path = self._item_work_path(item)  # откат метаданных работает по рабочему FB2
            try:
                sha_after = fb2_meta.file_sha256(saved_path)
            except OSError:
                sha_after = ""
            meta_written = tuple(getattr(save_result, "_native_metadata_written", ()) or ())
            file_written = True
            if is_native:
                file_written = False
                try:
                    from app.core.formats.epub_native import EpubArchive, parse_opf
                    from app.core.formats.epub_native.opf import _fmt_index
                    with EpubArchive.open(saved_path) as _arch:
                        _opf = parse_opf(_arch)
                    ok_title = not vals["title"] or _opf.metadata.title == vals["title"]
                    exp_ser = str(vals["series"] or "")
                    exp_no = _fmt_index(str(vals["series_no"] or "")) if exp_ser and vals["series_no"] not in (None, "") else ""
                    ok_series = (_opf.metadata.series == exp_ser) and (_fmt_index(_opf.metadata.series_index) == exp_no)
                    file_written = bool(ok_title and ok_series)
                except Exception:
                    file_written = False
            prev_entry = self._library.get_entry(entry_id)
            prev_fix = (prev_entry or {}).get("metadata_fix")
            if isinstance(prev_fix, dict) and prev_fix.get("state") == mfix.STATE_APPLIED:
                original = dict(prev_fix.get("original") or {})  # первый оригинал
            else:
                base_meta = bk["original"] if isinstance(bk.get("original"), dict) else cur
                original = {"title": str(base_meta.get("title") or ""), "author": str(base_meta.get("author") or ""),
                            "series": str(base_meta.get("series") or ""), "series_no": base_meta.get("series_no")}
            new_author = vals["author"] or cur["author"]
            record = mfix.make_fix_record(
                original=original,
                applied={"title": vals["title"], "author": new_author, "series": vals["series"],
                         "series_no": vals["series_no"]},
                method="user", confidence=1.0, applied_at_ms=int(time.time() * 1000), file_written=file_written,
                sha256_before=str(bk.get("sha256") or ""), sha256_after=sha_after,
            )
            record["session_patched"] = True
            record["proposal_method"] = str(state.get("method") or "")
            out = self._commit_saved_item(
                item, save_result, target, full1, save_mode=save_mode,
                library_extra={"title": vals["title"], "author": new_author, "series": vals["series"],
                               "series_no": vals["series_no"], "metadata_fix": record},
            )
            state["state"] = "confirmed"
            item["_meta_review_resolved"] = True
            self._passport_confirmed_after_save_locked(item, out, title=vals["title"], author=new_author)
            out["metadata"] = {
                "applied": True,
                "changed": True,
                "file_written": file_written,
                "metadata_written": list(meta_written),
            }
            return out

    def discard_item_checkpoint(self, item_id: str) -> dict:
        """Удаляет сохранённый прогресс книги («Начать заново»)."""
        item = self._items_by_id.get(str(item_id or ""))
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        blocked = self._processing_block(item_id, "Нельзя сбросить прогресс во время обработки книги")
        if blocked:
            return blocked
        bc.clear_proofread_checkpoint(
            Path(item["path"]),
            pipeline_mode=self._item_pipeline_mode(item),
            source_sha256=str(item.get("native_sha256") or item.get("source_sha256") or "") or None,
        )
        self._invalidate_checkpoint_cache(item)
        return {
            "ok": True,
            "queue": self._serialize_queue(),
            "active_id": self._active_id,
        }

    # Совместимое имя для фронтенда и тестов.
    clear_item_checkpoint = discard_item_checkpoint

    @staticmethod
    def _mark_unsaved(item: dict) -> None:
        item["_unsaved"] = True

    def _item_text_stats(self, item: dict) -> tuple[int, int]:
        self._ensure_item_loaded(item)
        key = hash(item.get("editor_xml") or "")
        cached = item.get("_text_stats")
        if cached and cached[0] == key:
            return int(cached[1]), int(cached[2])
        full_xml = pv.restore_binaries_from_editor(item["editor_xml"], item["bin_map"])
        _, _, root = pv.validate_fb2_xml(full_xml)
        n_paras = 0
        n_chars = 0
        if root is not None:
            for p in bc.iter_editable_paragraphs(root):
                txt = " ".join("".join(p.itertext()).split())
                if txt:
                    n_paras += 1
                    n_chars += len(txt)
        item["_text_stats"] = (key, n_paras, n_chars)
        return n_paras, n_chars

    @staticmethod
    def _books_count_label_ru(count: int, lang: str = "ru") -> str:
        return i18n.books_count_label(count, lang)

    def get_cost_estimate(self, options: dict | None = None) -> dict:
        """Ориентировочная смета книг очереди к обработке и модели до запуска.

        Учитывает только книги, которые реально пойдут в обработку (та же логика
        выбора, что в start_processing), и тариф выбранного хоста OpenRouter.
        """
        opts = dict(options or {})
        pid = self._current_provider_id()
        model = str(self._settings.get("model") or "").strip()
        use_ai = bool(opts.get("use_ai", self._settings.get("use_ai", True)))
        ai_stages = any(bool(opts.get(k)) for k in ("ai_metadata", "ai_headings", "ai_ocr", "ai_proofread"))
        if not use_ai or not ai_stages:
            mode = "offline"
        elif opts.get("ai_proofread"):
            pr_mode = str(opts.get("proofread_mode") or self._settings.get("proofread_mode") or "smart")
            mode = "full" if pr_mode == "full" else "fast"
        else:
            mode = "light"

        pricing = self._current_pricing(pid, model)
        base_url = aip.normalize_provider_url(pid, str(self._settings.get("base_url") or ""))
        raw_char_budget = int(self._settings.get("batch_char_budget", 0) or 0)
        char_budget = raw_char_budget if raw_char_budget > 0 else None
        raw_max_paras = int(self._settings.get("batch_size", 0) or 0)
        max_paragraphs = raw_max_paras if raw_max_paras > 0 else None
        ai_ocr_on = bool(opts.get("ai_ocr", True))
        ai_headings_on = bool(opts.get("ai_headings", True))
        ai_metadata_on = bool(opts.get("ai_metadata", True))
        estimate_kwargs = {
            "provider_id": pid,
            "model": model,
            "base_url": base_url,
            "char_budget": char_budget,
            "max_paragraphs": max_paragraphs,
            "ocr_pairs": 0 if not ai_ocr_on else None,
            "heading_candidates": 0 if not ai_headings_on else None,
            "metadata_items": 1 if ai_metadata_on else 0,
        }

        queue_items = list(self._queue)
        all_done = bool(queue_items) and all(self._is_item_completed(it) for it in queue_items)
        selected = self._select_pending_items(opts)
        to_process = [] if all_done else [it for it in selected if not self._is_item_completed(it)]
        if mode != "offline" and to_process:
            pricing = self._pricing_for_provider(pid, model, fallback=pricing)

        batch_size = int(self._settings.get("batch_size", 25) or 25)
        fast_no_think = bool(self._settings.get("fast_no_think", True))
        lang = self._lang()
        if not self._connection_state.get("connected") and self._connection_state.get("kind") == "idle":
            self._connection_state["message"] = i18n.tr("state.conn_not_checked", lang)
        per_book: list[dict] = []
        for it in to_process:
            try:
                paras, n_chars = self._item_text_stats(it)
            except Exception:
                paras, n_chars = 0, 0
            per_book.append(aip.estimate_run_cost(
                paragraphs=paras,
                chars=n_chars,
                mode=mode,
                batch_size=batch_size,
                fast_no_think=fast_no_think,
                pricing=pricing,
                lang=lang,
                **estimate_kwargs,
            ))

        if len(per_book) == 1:
            est = dict(per_book[0])
            one_text = str(est.get("text") or "")
            one_label = self._books_count_label_ru(1, lang)
            if lang == "en":
                if one_text.startswith("Estimate:"):
                    est["text"] = one_text.replace("Estimate:", f"Estimate ({one_label}):", 1)
                elif one_text.startswith(("Free, no AI", "Free · local", "Free by provider rate")):
                    est["text"] = f"{one_text} · {one_label}"
            else:
                if one_text.startswith("Оценка:"):
                    est["text"] = one_text.replace("Оценка:", f"Оценка ({one_label}):", 1)
                elif one_text.startswith("Бесплатно, без ИИ"):
                    est["text"] = f"{one_text} · {one_label}"
                elif one_text.startswith("Бесплатно · локально"):
                    est["text"] = f"{one_text} · {one_label}"
                elif one_text.startswith("Бесплатно по тарифу провайдера"):
                    est["text"] = f"{one_text} · {one_label}"
        elif len(per_book) > 1:
            total_portions = sum(int(e.get("portions") or 0) for e in per_book)
            total_ai = any(bool(e.get("ai")) for e in per_book)
            total_free = all(bool(e.get("free")) for e in per_book)
            warnings = [str(e.get("warning") or "") for e in per_book if e.get("warning")]
            warning = warnings[0] if warnings else ""
            est = {
                "mode": mode,
                "ai": total_ai,
                "free": total_free,
                "portions": total_portions,
                "paragraphs_selected": sum(int(e.get("paragraphs_selected") or 0) for e in per_book),
                "input_tokens": sum(int(e.get("input_tokens") or 0) for e in per_book),
                "output_tokens": sum(int(e.get("output_tokens") or 0) for e in per_book),
                "cost_low": round(sum(float(e.get("cost_low") or 0.0) for e in per_book), 4),
                "cost_high": round(sum(float(e.get("cost_high") or 0.0) for e in per_book), 4),
                "cost_mid": round(sum(float(e.get("cost_mid") or 0.0) for e in per_book), 4),
                "expensive": any(bool(e.get("expensive")) for e in per_book),
                "warning": warning,
            }
            count = len(per_book)
            count_lbl = self._books_count_label_ru(count, lang)
            in_rate = pricing.get("input_per_1m") if isinstance(pricing, dict) else None
            out_rate = pricing.get("output_per_1m") if isinstance(pricing, dict) else None
            if mode == "offline" or not total_ai:
                est["text"] = (
                    f"Free, no AI · {count_lbl}" if lang == "en"
                    else f"Бесплатно, без ИИ · {count_lbl}"
                )
            elif total_free:
                if isinstance(pricing, dict) and pricing.get("is_local"):
                    est["text"] = (
                        f"Free · local · ~{total_portions} batches · {count_lbl}"
                        if lang == "en"
                        else f"Бесплатно · локально · ~{total_portions} порций · {count_lbl}"
                    )
                else:
                    est["text"] = (
                        f"Free by provider rate · ~{total_portions} batches · {count_lbl}"
                        if lang == "en"
                        else f"Бесплатно по тарифу провайдера · ~{total_portions} порций · {count_lbl}"
                    )
            elif not isinstance(in_rate, (int, float)) or not isinstance(out_rate, (int, float)):
                est["text"] = (
                    f"Estimate ({count_lbl}): rate unknown · ~{total_portions} batches"
                    if lang == "en"
                    else f"Оценка ({count_lbl}): тариф неизвестен · ~{total_portions} порций"
                )
            else:
                lo_txt = aip._fmt_usd(est["cost_low"])
                hi_txt = aip._fmt_usd(est["cost_high"])
                rng = lo_txt if lo_txt == hi_txt else f"{lo_txt}–{hi_txt}"
                est["text"] = (
                    f"Estimate ({count_lbl}): ~{rng} · ~{total_portions} batches"
                    if lang == "en"
                    else f"Оценка ({count_lbl}): ~{rng} · ~{total_portions} порций"
                )
        else:
            est = aip.estimate_run_cost(
                paragraphs=0,
                chars=0,
                mode=mode,
                batch_size=batch_size,
                fast_no_think=fast_no_think,
                pricing=pricing,
                lang=lang,
                **estimate_kwargs,
            )

        total_portions = int(est.get("portions") or 0)
        if mode != "offline" and not model:
            est["text"] = (
                "Select a model to see an estimate"
                if lang == "en"
                else "Выберите модель, чтобы увидеть оценку"
            )
            est["needs_model"] = True
        if not to_process and mode != "offline" and not all_done:
            est["text"] = (
                "Add a book to see an estimate"
                if lang == "en"
                else "Добавьте книгу, чтобы увидеть оценку"
            )
        if all_done:
            est.update({
                "portions": 0,
                "total_portions": 0,
                "paragraphs_selected": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cost_low": 0.0,
                "cost_high": 0.0,
                "cost_mid": 0.0,
                "expensive": False,
                "warning": "",
                "text": (
                    "All books in the queue are already processed"
                    if lang == "en"
                    else "Все книги в очереди уже обработаны"
                ),
            })
            total_portions = 0
        est.update({
            "ok": True,
            "has_book": bool(to_process),
            "use_ai": use_ai,
            "provider_id": pid,
            "provider_label": aip.get_provider_def(pid).get("title") or pid,
            "model": model,
            "pricing": pricing,
            "estimate_book_count": len(to_process),
            "books_to_process": len(to_process),
            "estimate_all_done": bool(all_done),
            "total_portions": total_portions,
            "portions_total": total_portions,
        })
        est["free_tier"] = self._free_tier_notice(
            est, pid=pid, model=model, base_url=base_url, pricing=pricing,
            mode=mode, books=len(to_process), lang=lang,
        )
        ft = est["free_tier"]
        if ft and ft.get("large"):
            # Без блокировки запуска: оценка времени при лимитах и совет показываются в строке предупреждения.
            note = ft["text"] + (f". {ft['advice']}" if ft.get("advice") else "")
            est["warning"] = f"{est['warning']} {note}".strip() if est.get("warning") else note
        return est

    @staticmethod
    def _free_tier_notice(est: dict, *, pid: str, model: str, base_url: str, pricing, mode: str,
                          books: int, lang: str) -> dict | None:
        """Предупреждение до запуска на бесплатной модели: ≈ время при лимитах и совет (запуск не блокируется)."""
        portions = int(est.get("portions") or 0)
        if mode == "offline" or not model or portions <= 0 or not est.get("ai") or est.get("estimate_all_done"):
            return None
        info = rc.detect_tier(pid, model, base_url, pricing)
        if info["tier"] != rc.TIER_FREE:
            return None
        minutes = rc.estimate_free_tier_minutes(portions)
        large = portions >= 30 or minutes >= 10
        return {
            "tier": info["tier"],
            "source": info["source"],
            "minutes": minutes,
            "portions": portions,
            "books": int(books),
            "large": bool(large),
            "sequential": True,
            "text": i18n.tr("state.free_tier_eta", lang, minutes=minutes),
            "advice": i18n.tr("state.free_tier_advice", lang) if (large and books > 1) else (
                i18n.tr("state.free_tier_advice_one", lang) if large else ""
            ),
        }

    def open_logs_folder(self) -> dict:
        folder = diag.get_logs_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            diag.setup_file_logging(folder)
            _, opened = self._open_path_in_explorer(folder, select_file=False)
            return {"ok": True, "folder": opened}
        except Exception as exc:
            return msg_catalog.user_error("open_file_failed", detail=str(exc))

    def get_system_info(self) -> dict:
        pid = self._current_provider_id()
        text = diag.build_system_info(
            app_version=APP_VERSION,
            provider_label=aip.get_provider_def(pid).get("title") or pid,
            model=str(self._settings.get("model") or ""),
        )
        return {"ok": True, "text": text}

    _EXTERNAL_HOSTS = ("openrouter.ai", "aistudio.google.com", "github.com", "platform.openai.com")

    def open_external_url(self, url: str) -> dict:
        raw = str(url or "").strip()
        host = (urllib.parse.urlsplit(raw).hostname or "").lower()
        if urllib.parse.urlsplit(raw).scheme != "https" or not any(
            host == h or host.endswith("." + h) for h in self._EXTERNAL_HOSTS
        ):
            return {"ok": False, "message": i18n.tr("state.link_blocked", self._lang())}
        try:
            webbrowser.open(raw)
            return {"ok": True}
        except Exception as exc:
            return msg_catalog.user_error("open_file_failed", detail=str(exc))

    def open_item_folder(self, item_id: str) -> dict:
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False}
        st = item.get("stats") if isinstance(item.get("stats"), dict) else {}
        invalid_path = str(st.get("invalid_path") or "").strip()
        if item.get("status") == "error" and invalid_path and Path(invalid_path).exists():
            target = Path(invalid_path)
        else:
            target = Path(item.get("save_target") or item["path"])
        try:
            _, folder = self._open_path_in_explorer(target, select_file=True)
            return {"ok": True, "folder": folder}
        except Exception as exc:
            return msg_catalog.user_error("open_file_failed", detail=str(exc))

    def open_item_file(self, item_id: str) -> dict:
        """Открывает итоговую (или исходную) книгу системной программой по умолчанию."""
        item = self._items_by_id.get(item_id)
        if item is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        target = Path(item.get("save_target") or item["path"])
        if not target.is_file():
            target = Path(item["path"])
        if not target.is_file():
            return {"ok": False, "message": i18n.tr("state.book_not_saved_yet", self._lang())}
        try:
            if os.name == "nt":
                self._native_open_file(target)
            return {"ok": True, "path": str(target)}
        except Exception as exc:
            return msg_catalog.user_error("open_file_failed", detail=str(exc))

    # -- Pre-flight проверка и запуск обработки -----------------------------

    def preflight_check(self, options: dict | None = None) -> dict:
        lang = self._lang()
        if not self._connection_state.get("connected") and self._connection_state.get("kind") == "idle":
            self._connection_state["message"] = i18n.tr("state.conn_not_checked", lang)
        if not self._queue:
            return {
                "ok": False,
                "ready": False,
                "reason": "empty",
                "title": i18n.tr("state.queue_empty_title", lang),
                "message": (
                    "Add at least one book (drop it into the window or click Files)."
                    if lang == "en"
                    else "Добавьте хотя бы одну книгу (перетащите в окно или нажмите «Файлы»)."
                ),
            }

        opts = options or {}
        use_ai = bool(opts.get("use_ai", self._settings.get("use_ai", True)))
        if not use_ai:
            return {"ok": True, "ready": True, "mode": "lxml"}

        model = (self._settings.get("model") or "").strip()
        pid = self._current_provider_id()
        pdef = aip.localize_provider_def(aip.get_provider_def(pid), lang)
        api_key = (self._settings.get("api_key") or "").strip()
        if pdef.get("requires_key") and not api_key:
            return {
                "ok": True,
                "ready": False,
                "reason": "auth",
                "title": (
                    f"API key missing ({pdef['title']})"
                    if lang == "en"
                    else f"Не указан API-ключ ({pdef['title']})"
                ),
                "message": (
                    f"An API key is required for {pdef['title']}. Open Settings → Connection, paste your key, and click Test."
                    if lang == "en"
                    else f"Для работы через «{pdef['title']}» нужен API-ключ. Откройте «Настройки → Подключение», вставьте ключ и нажмите «Проверить»."
                ),
            }
        if not model:
            return {
                "ok": True,
                "ready": False,
                "reason": "no_model",
                "title": ("AI model not selected" if lang == "en" else "Модель ИИ не выбрана"),
                "message": (
                    "AI processing is enabled, but no model is selected. Open Settings and click Test connection, or run Typography only (no AI)."
                    if lang == "en"
                    else "Обработка с ИИ включена, но модель не выбрана. Откройте настройки ИИ и нажмите «Проверить подключение», или запустите «Только типографика» без ИИ."
                ),
            }

        if not self._connection_state.get("connected"):
            probe = self.test_connection(timeout=5.0, provider_id=pid)
            if not probe.get("ok"):
                kind = probe.get("kind", "offline")
                title = (
                    ("API key error" if lang == "en" else "Ошибка API-ключа")
                    if kind == "auth"
                    else ("AI server not responding" if lang == "en" else "Сервер ИИ не отвечает")
                )
                return {
                    "ok": True,
                    "ready": False,
                    "reason": kind,
                    "title": title,
                    "message": (
                        f"{probe.get('message', 'Server unavailable' if lang == 'en' else 'Сервер недоступен')}. "
                        + (
                            "Open AI settings to check the address and key, or run Typography only."
                            if lang == "en"
                            else "Откройте настройки ИИ, чтобы проверить адрес и ключ, либо запустите «Только типографика»."
                        )
                    ),
                }
        return {"ok": True, "ready": True, "mode": "ai", "model": self._settings.get("model", "")}

    @staticmethod
    def _item_ai_outcome(it: dict) -> dict | None:
        """Итоговый статус ИИ для завершённой книги (из прогона или из сохранённой статистики)."""
        oc = it.get("ai_outcome")
        if isinstance(oc, dict) and oc.get("state"):
            return oc
        st = it.get("stats")
        if it.get("status") in ("done", "error") and isinstance(st, dict) and st:
            if isinstance(st.get("ai_outcome"), dict) and st["ai_outcome"].get("state"):
                return st["ai_outcome"]
            return compute_ai_outcome({**st, "status": it.get("status")})
        return None

    def _reapply_retry_decisions(self, item: dict) -> None:
        """После повтора с ИИ возвращает прежние решения пользователя (принято/отклонено) по ключу правки."""
        snap = item.pop("_retry_decisions", None)
        if not snap:
            return
        changed = False
        with self._edits_lock:
            for c in item.get("edits") or []:
                if not isinstance(c, dict):
                    continue
                dec = snap.get(self._edit_stable_key(c))
                if dec and dec != (c.get("decision") or "accepted"):
                    c["decision"] = dec
                    changed = True
                    if c.get("revertible") and c.get("p_idx") is not None:
                        item["_xml_dirty_decisions"] = True
            if changed:
                self._bump_edits_version(item)

    def retry_ai(self, options: dict | None = None) -> dict:
        """«Повторить с ИИ»: повторно запускает ИИ-вычитку у книг, обработанных не полностью.

        Книги с сохранённым чекпоинтом продолжаются с места обрыва (resume), остальные
        обрабатываются заново; прежние решения по правкам возвращаются по ключу правки.
        Без ``item_ids`` берутся все недообработанные книги очереди.
        """
        opts = dict(options or {})
        raw_ids = opts.get("item_ids")
        if isinstance(raw_ids, list):
            candidates = [self._items_by_id[str(i)] for i in raw_ids if str(i) in self._items_by_id]
        else:
            candidates = list(self._queue)
        with self._retry_lock:
            queued_ids = set(self._retry_queue)
            with self._update_lock:
                in_run = set(self._run_item_ids)
            eligible: list[dict] = []
            already: list[str] = []
            for it in candidates:
                iid = str(it.get("id") or "")
                oc = self._item_ai_outcome(it)
                if it.get("status") != "done" or not (oc and oc.get("can_retry_ai")):
                    continue
                if iid in queued_ids:
                    already.append(iid)
                elif iid not in in_run and iid not in self._active_run_ids:
                    eligible.append(it)
            if not eligible and not already:
                return {"ok": False, "message": i18n.tr("state.retry_ai_none", self._lang())}
            for it in eligible:
                it["_retry_decisions"] = {
                    self._edit_stable_key(c): str(c.get("decision") or "accepted")
                    for c in (it.get("edits") or [])
                    if isinstance(c, dict)
                }
            ids = [str(it["id"]) for it in eligible]
            if self._running:
                # Один раннер: новые повторы ждут своей очереди и стартуют после текущего запуска.
                self._retry_queue.extend(ids)
                self._push_retry_queue_event()
                return {"ok": True, "queued": ids, "already_queued": already, "retried": []}
        if not eligible:
            return {"ok": True, "queued": [], "already_queued": already, "retried": []}
        res = self._start_retry_batch(eligible)
        if res.get("ok"):
            res = {**res, "retried": ids, "queued": [], "already_queued": already}
        return res

    def _start_retry_batch(self, items: list[dict]) -> dict:
        res = self.start_processing({
            "item_ids": [str(it["id"]) for it in items],
            "checkpoint_action": "resume",
            "use_ai": True,
            "ai_proofread": True,
        })
        if not res.get("ok"):
            for it in items:
                it.pop("_retry_decisions", None)
        return res

    def _push_retry_queue_event(self, *, cancelled: str = "") -> None:
        with self._retry_lock:
            ids = list(self._retry_queue)
        for it in self._items_by_id.values():
            it["_retry_queued"] = str(it.get("id") or "") in ids
        self._push_event({"type": "retry_queue", "ids": ids, "cancelled": cancelled})

    def cancel_retry_ai(self, options: dict | None = None) -> dict:
        """Убирает книги из очереди повторов (без ``item_ids`` — все)."""
        raw = (options or {}).get("item_ids")
        with self._retry_lock:
            drop = set(self._retry_queue) if not isinstance(raw, list) else {str(i) for i in raw}
            removed = [i for i in self._retry_queue if i in drop]
            self._retry_queue = [i for i in self._retry_queue if i not in drop]
        for iid in removed:
            it = self._items_by_id.get(iid)
            if it:
                it.pop("_retry_decisions", None)
        if removed:
            self._push_retry_queue_event(cancelled="user")
        return {"ok": True, "removed": removed}

    def _drain_retry_queue(self) -> None:
        """После завершения запуска стартует следующий пакет повторов (если очередь не пуста)."""
        with self._retry_lock:
            if self._running:
                return
            ids = list(dict.fromkeys(self._retry_queue))
            self._retry_queue = []
        items = []
        for iid in ids:
            it = self._items_by_id.get(iid)
            oc = self._item_ai_outcome(it) if it else None
            if it and it.get("status") == "done" and oc and oc.get("can_retry_ai"):
                items.append(it)
            elif it:
                it.pop("_retry_decisions", None)
        self._push_retry_queue_event()
        if not items:
            return
        res = self._start_retry_batch(items)
        if not res.get("ok"):
            self._push_event({"type": "retry_queue", "ids": [], "failed": str(res.get("message") or "")})

    def _prepare_item_for_run(self, it: dict, *, checkpoint_action: str = "resume") -> None:
        self._qaudit_invalidate_item(it)
        keep_resume_state = (
            checkpoint_action == "resume"
            and bool(it.get("edits"))
            # Cards from a previous language must not survive a profile switch.
            and ((it.get("stats") or {}).get("language_profile") or "ru") == (it.get("language_profile") or "ru")
            and (
                it.get("status") == "stopped"
                or bc.has_proofread_checkpoint(
                    Path(it["path"]),
                    pipeline_mode=self._item_pipeline_mode(it),
                    source_sha256=str(it.get("native_sha256") or it.get("source_sha256") or "") or None,
                )
            )
        )
        self._invalidate_checkpoint_cache(it)
        it["status"] = "pending"
        it["status_label"] = msg_catalog.status_label("pending", lang=self._lang())
        it["stage_detail"] = ""
        it["resumed"] = False
        it["resume_info"] = None
        it["resume_pct"] = None
        it["current_batch"] = None
        it["stage_states"] = {}
        it["enabled_stages"] = []
        it.pop("_pending_resume_fields", None)
        it["_pushed_edit_keys"] = set()
        if keep_resume_state:
            # Продолжение: сохраняем накопленные правки и счётчики до прихода resume_info/checkpoint.
            it["completed_stages"] = canonical_stage_order(it.get("completed_stages") or [])
            it["overall_pct"] = float(it.get("overall_pct") or it.get("last_pct") or 0.0)
            it["_edit_keys"] = {
                self._edit_stable_key(c): idx
                for idx, c in enumerate(it.get("edits") or [])
                if isinstance(c, dict)
            }
        else:
            it["last_pct"] = 0
            it["overall_pct"] = 0.0
            it["edits"] = []
            self._bump_edits_version(it)
            it["_applied_decisions"] = {}
            it["_xml_dirty_decisions"] = False
            it["completed_stages"] = []
            it["_edit_keys"] = {}
            it["stats"] = None
            it["ai_usage"] = None
        it["logs"] = []
        it["log_entries"] = []
        it.pop("_orig_root_cache", None)
        # Новый прогон: предложение метаданных и отметка «уже спрашивали» строятся заново
        it.pop("_meta_proposal", None)
        it.pop("_meta_review_resolved", None)

    def enqueue_items(self, item_ids: list[str] | None = None, source_choices: dict | None = None) -> dict:
        """Добавляет книги в текущий активный запуск обработки (на лету)."""
        enqueued: list[str] = []
        with self._book_save_lock:
            if not self._running:
                return {"ok": False, "message": i18n.tr("state.processing_not_running", self._lang()), "enqueued": [], "total": 0}
            if self._stop_event.is_set():
                return {"ok": False, "message": i18n.tr("state.stopping_in_progress", self._lang()), "enqueued": [], "total": self._run_total}
            with self._queue_lock:
                if item_ids is not None:
                    candidates = [
                        self._items_by_id[str(iid)]
                        for iid in item_ids
                        if str(iid) in self._items_by_id
                    ]
                else:
                    candidates = [
                        it for it in self._queue
                        if it.get("status") == "pending"
                    ]

                with self._update_lock:
                    running_ids = set(self._run_item_ids)
                candidates = [it for it in candidates if it.get("id") not in running_ids]
                running = [it for it in self._queue if it.get("id") in running_ids]
                candidates, prompt = choose_sources(candidates, lambda it: self._item_output_format(it, for_run=True),
                                                    source_choices, running=running)
                if prompt:
                    return prompt

                for it in candidates:
                    iid = str(it.get("id") or "")
                    if not iid:
                        continue
                    with self._update_lock:
                        already_in_run = iid in self._run_item_ids
                    if already_in_run or iid in self._active_run_ids or it.get("status") == "running":
                        continue
                    if self._run_checkpoint_action == "restart":
                        bc.clear_proofread_checkpoint(
                            Path(it["path"]),
                            pipeline_mode=self._item_pipeline_mode(it),
                            source_sha256=str(it.get("native_sha256") or it.get("source_sha256") or "") or None,
                        )
                        self._invalidate_checkpoint_cache(it)
                    self._prepare_item_for_run(it, checkpoint_action=self._run_checkpoint_action)
                    self._run_queue_ids.append(iid)
                    with self._update_lock:
                        self._run_item_ids.add(iid)
                    with self._run_state_lock:
                        self._run_item_fracs[iid] = 0.0
                    self._run_total += 1
                    enqueued.append(iid)

                total_now = self._run_total
                if enqueued:
                    self._run_cond.notify_all()
                queue_snap = self._serialize_queue()
                active_id = self._active_id

        if enqueued:
            self._push_event({
                "type": "queue_updated",
                "queue": queue_snap,
                "active_id": active_id,
                "total": total_now,
                "enqueued": enqueued,
            })
        return {"ok": True, "enqueued": enqueued, "total": total_now, "queue": queue_snap}

    def _run_space_precheck(self, pending: list[dict], save_mode: str, workers: int) -> dict | None:
        """Место на томах до запуска обработки: результат, рабочие копии, резервы и временные файлы.

        Временные файлы считаются по ``workers`` самым тяжёлым книгам одновременно, готовые и
        рабочие — по всем. Недоступный том не останавливает пакет (книга на нём получит отказ при записи).
        """
        plan = diskspace.SpacePlan()
        for it in pending:
            src = Path(str(it.get("path") or ""))
            src_size = self._size_hint(src) or int(it.get("size_bytes") or 0)
            if src_size <= 0:
                continue
            native = self._item_pipeline_mode(it, for_run=True) == fmt_registry.PIPELINE_NATIVE_EPUB
            fmt = fmt_output.effective_format(
                fmt_registry.EPUB if native else self._item_output_format(it, for_run=True))
            # EPUB/DOCX/ZIP распаковываются в FB2 заметно больше исходника.
            expand = 3 if src.suffix.lower() in (".epub", ".docx", ".zip") else 1
            size = src_size * expand
            eid = self._item_entry_id(it)
            work = self._library.work_copy_path(eid)
            draft_run = save_mode == "library"
            if draft_run:
                need = diskspace.plan_book_write(
                    plan, target=None, size=size, fmt=fmt, native_epub=native, force_work=True, work=work,
                    baseline=self._library.baseline_path(eid) if native else None, baseline_size=src_size,
                    label=src.name,
                )
                if native:
                    need.add(work, src_size, temp=True)  # пробная сборка EPUB при черновике
                continue
            target = src.parent / (lib_store.sanitize_fs_name(eid, "book") + fmt_registry.output_ext(fmt))
            bak = src.with_name(src.name + ".bak") if save_mode == "overwrite" else None
            diskspace.plan_book_write(
                plan, target=target, size=size, fmt=fmt, native_epub=native,
                target_size=max(src_size, size) if native else None,
                work=work if (native or fmt != fmt_registry.FB2) else None,
                backup=bak, backup_size=src_size if bak else 0, label=src.name,
            )
        verdict = diskspace.check(plan, workers=workers)
        if verdict.status == "not_enough":
            return diskspace.verdict_payload(verdict, self._lang())
        return None

    def _smart_order(self, pending: list[dict]) -> list[dict]:
        """Порядок обработки на лимитированном тарифе: сначала начатые (resume), затем мелкие книги.

        Начатые книги дообрабатываются первыми, чтобы не оставлять хвосты и не терять чекпоинты при
        суточном лимите; мелкие раньше крупных — первые готовые результаты приходят быстрее, а
        исчерпание квоты ударяет по самым длинным книгам. Сортировка устойчивая: книги одного ранга
        сохраняют порядок очереди пользователя. Платные и локальные модели порядок не меняют.
        """
        def _rank(it: dict) -> tuple[int, int]:
            try:
                started = it.get("status") == "stopped" or bc.has_proofread_checkpoint(
                    Path(it["path"]),
                    pipeline_mode=self._item_pipeline_mode(it),
                    source_sha256=str(it.get("native_sha256") or it.get("source_sha256") or "") or None,
                )
            except Exception:
                started = False
            try:
                size = self._size_hint(Path(str(it.get("path") or ""))) or int(it.get("size_bytes") or 0)
            except Exception:
                size = 0
            return (0 if started else 1, int(size or 0))

        return sorted(pending, key=_rank)

    def start_processing(self, options: dict | None = None, force_lxml: bool = False) -> dict:
        if self._running:
            return {"ok": False, "message": i18n.tr("state.processing_already_running", self._lang())}
        if not self._queue:
            return {"ok": False, "message": i18n.tr("state.queue_empty_title", self._lang())}

        opts = options or {}
        use_ai = bool(opts.get("use_ai", self._settings.get("use_ai", True))) and (not force_lxml)
        raw_save_mode = str(opts.get("save_mode", self._settings.get("save_mode", "library")) or "library").strip().lower()
        save_mode = raw_save_mode if raw_save_mode in ("library", "sidecar", "overwrite") else "library"
        library_dir = opts.get("library_dir", self._settings.get("library_dir"))
        backup_source = bool(opts.get("backup_source", self._settings.get("backup_source", True)))
        flags = {
            "fix_encoding": bool(opts.get("fix_encoding", True)),
            "fix_structure": bool(opts.get("fix_structure", True)),
            "fix_typography": bool(opts.get("fix_typography", True)),
            "ai_metadata": bool(opts.get("ai_metadata", True)),
            "ai_headings": bool(opts.get("ai_headings", True)),
            "ai_ocr": bool(opts.get("ai_ocr", True)),
            "ai_proofread": bool(opts.get("ai_proofread", False)),
        }
        provider_id = self._current_provider_id()
        base_url = aip.normalize_provider_url(provider_id, self._settings.get("base_url", ""))
        api_key = (self._settings.get("api_key") or "").strip()
        model = (self._settings.get("model") or "").strip() if use_ai else ""
        model_pricing = self._current_pricing(provider_id, model)
        timeout = float(self._settings.get("timeout", 120))
        batch_size = int(self._settings.get("batch_size", 25))
        fast_no_think = bool(opts.get("fast_no_think", self._settings.get("fast_no_think", True)))
        raw_pr_mode = str(opts.get("proofread_mode", self._settings.get("proofread_mode", "smart")) or "smart").lower()
        proofread_mode = "full" if raw_pr_mode == "full" else "smart"
        verify_review_edits = bool(opts.get("verify_review_edits", self._settings.get("verify_review_edits", True)))
        ai_arbiter_enabled = bool(opts.get("ai_arbiter_enabled", self._settings.get("ai_arbiter_enabled", True)))
        # 0 = Авто («умная очередь» сама подбирает под тариф), иначе явный выбор пользователя.
        try:
            ai_concurrency = max(0, min(4, int(opts.get("ai_concurrency", self._settings.get("ai_concurrency", 0)) or 0)))
        except (TypeError, ValueError):
            ai_concurrency = 0
        try:
            books_setting = max(0, min(3, int(opts.get("max_parallel_books", self._settings.get("max_parallel_books", 0)) or 0)))
        except (TypeError, ValueError):
            books_setting = 0
        max_parallel_books = max(1, books_setting)  # уточняется планом запуска ниже
        custom_dictionary = list(opts.get("custom_dictionary", self._settings.get("custom_dictionary", [])) or [])
        checkpoint_action = str(opts.get("checkpoint_action") or "resume").strip().lower()
        if checkpoint_action not in {"resume", "restart"}:
            checkpoint_action = "resume"

        enabled_stages = {"encoding", "save"}
        if flags["fix_structure"] or flags["fix_typography"]:
            enabled_stages.add("structure")
        if use_ai and model:
            if flags["ai_metadata"]:
                enabled_stages.add("metadata")
            if flags["ai_headings"]:
                enabled_stages.add("headings")
            if flags["ai_ocr"]:
                enabled_stages.add("ocr")
            if flags["ai_proofread"]:
                enabled_stages.add("proofread")

        # Согласуем старт обработки с записью паспорта (_book_save_lock): ни одна правка
        # метаданных/слияние не может пересечься с запуском обработки тех же книг.
        with self._book_save_lock:
            if self._running:
                return {"ok": False, "message": i18n.tr("state.processing_already_running", self._lang())}
            pending = self._select_pending_items(opts)
            if not pending:
                return {"ok": False, "message": i18n.tr("state.no_books_selected", self._lang())}
            pending, prompt = choose_sources(pending, lambda it: self._item_output_format(it, for_run=True),
                                             opts.get("source_choices"))
            if prompt:
                return prompt
            # «Умная очередь»: тариф → параллельность запросов и книг, единый регулятор на весь запуск.
            ai_active = bool(use_ai and model)
            run_plan = rc.resolve_run_plan(
                provider_id, model, base_url, model_pricing,
                requests_setting=ai_concurrency, books_setting=books_setting,
                books_total=len(pending),
            )
            max_parallel_books = run_plan.books if ai_active else max(1, books_setting or 1)
            regulator = (
                rc.RunRegulator(run_plan, stop_event=self._stop_event, provider_id=provider_id, model=model)
                if ai_active else None
            )
            if ai_active and run_plan.limited:
                pending = self._smart_order(pending)
            no_room = self._run_space_precheck(pending, save_mode, max_parallel_books)
            if no_room is not None:
                return no_room  # обработка не запускалась: очередь, чекпоинты и файлы не тронуты
            self._run_regulator = regulator
            total = len(pending)
            with self._queue_lock:
                self._run_queue_ids = [str(it.get("id") or "") for it in pending if it.get("id")]
                self._active_run_ids = set()
                self._run_item_id = self._run_queue_ids[0] if self._run_queue_ids else None
                self._run_total = total
                self._run_checkpoint_action = checkpoint_action
            with self._run_state_lock:
                self._run_item_fracs = {iid: 0.0 for iid in self._run_queue_ids}
            with self._update_lock:
                self._run_item_ids = set(self._run_queue_ids)
            if checkpoint_action == "restart":
                for it in pending:
                    bc.clear_proofread_checkpoint(
                        Path(it["path"]),
                        pipeline_mode=self._item_pipeline_mode(it),
                        source_sha256=str(it.get("native_sha256") or it.get("source_sha256") or "") or None,
                    )
                    self._invalidate_checkpoint_cache(it)
            self._running = True
            self._stop_event.clear()
            self._run_started_at = time.monotonic()
            expecting_ai_batches = bool(
                use_ai and model and (flags["ai_headings"] or flags["ai_ocr"] or flags["ai_proofread"])
            )
            self._eta.reset(expecting_ai_batches=expecting_ai_batches)

            for it in pending:
                self._prepare_item_for_run(it, checkpoint_action=checkpoint_action)

        self._clear_coalesced_events()
        self._push_event({
            "type": "run_start",
            "total": total,
            "use_ai": bool(use_ai and model),
            "provider_id": provider_id,
            "model": model,
            "pricing": model_pricing,
            "max_parallel_books": max_parallel_books,
            "plan": run_plan.as_dict() if regulator is not None else None,
            "run_order": [str(it.get("id") or "") for it in pending],
            "enabled_stages": canonical_stage_order(enabled_stages),
            "queue": self._serialize_queue(),
        })

        def worker():
            totals = {
                "paragraphs_fixed": 0,
                "headings_found": 0,
                "ocr_merged": 0,
                "broken_links_removed": 0,
                "metadata_restored": 0,
                "typography_fixed": 0,
                "text_corrected": 0,
            }
            run_usage = bc.FB2RepairEngineV2._empty_usage_totals(
                model_pricing, model=model, provider_id=provider_id
            )
            used_ai_any = False
            degraded_reason = None
            last_overall_frac = 0.0
            last_active_item = None
            run_outcomes: list[dict] = []
            run_ai_outcomes: list[dict] = []
            run_para_counts = [0, 0]  # [абзацев без проверки, абзацев в вычитке] за запуск (для подсказки смены модели)

            def _run_one(item: dict, idx: int) -> None:
                nonlocal last_overall_frac, last_active_item, used_ai_any, degraded_reason
                item_degraded = False
                try:
                    with self._run_state_lock:
                        last_active_item = item
                        total_now = max(self._run_total, 1)
                    item["status"] = "running"
                    item["status_label"] = msg_catalog.status_label("running", lang=self._lang())
                    item["stage_detail"] = i18n.tr("state.preparing", self._lang())
                    item["export_failed"] = False
                    item["_pushed_edit_keys"] = set()
                    item.setdefault("_edit_keys", {})
                    with self._queue_lock:
                        if not self._active_id or (
                            max_parallel_books == 1 and self._active_id not in self._active_run_ids
                        ):
                            self._active_id = item["id"]
                        active_ids_snap = sorted(self._active_run_ids)
                    self._push_event({
                        "type": "file_start",
                        "item": self._serialize_item(item),
                        "index": idx,
                        "total": total_now,
                        "active_run_ids": active_ids_snap,
                        "enabled_stages": canonical_stage_order(enabled_stages),
                    })

                    def on_log(msg: str, it=item):
                        self._append_item_log(it, msg)
                        self._push_event({"type": "log", "item_id": it["id"], "message": msg})

                    def on_progress(frac: float, it=item):
                        nonlocal last_overall_frac
                        book_frac = max(0.0, min(1.0, frac))
                        with self._run_state_lock:
                            self._run_item_fracs[it["id"]] = book_frac
                            total_cur = max(self._run_total, len(self._run_item_fracs), 1)
                            overall = max(0.0, min(1.0, sum(self._run_item_fracs.values()) / total_cur))
                            last_overall_frac = overall
                            eta_sec, eta_text = self._eta.estimate(overall, lang=self._lang())
                        it["last_pct"] = int(round(book_frac * 100))
                        it["overall_pct"] = round(book_frac * 100.0, 1)
                        elapsed = int(max(0, time.monotonic() - self._run_started_at))
                        with self._queue_lock:
                            active_ids = sorted(self._active_run_ids)
                        self._push_event(
                            self._make_progress_event(
                                it, book_frac, elapsed, eta_sec, eta_text,
                                active_run_ids=active_ids, run_frac=overall,
                            )
                        )

                    def on_preview(stage: str, xml_text: str, st: dict, highlight_text: str = "", it=item):
                        # Во время активной вычитки НЕ строим и НЕ пушим полный preview (XML/HTML/diff/base64),
                        # иначе рендерер WebView2 перегружается на каждом батче. Финальный preview соберётся на file_done.
                        it["current_full_xml"] = xml_text
                        if st.get("original_xml") and not it["original_full_xml"]:
                            it["original_full_xml"] = st["original_xml"]
                            it.pop("_orig_root_cache", None)
                        it["stage_detail"] = stage

                    def on_event(ev: dict, it=item):
                        nonlocal degraded_reason, item_degraded
                        etype = ev.get("type")
                        if etype == "book_language":
                            it.update(language=ev["language"], language_profile=ev["language_profile"])
                        if etype == "resume_info":
                            info = self._normalize_resume_event(ev)
                            completed_ordered = canonical_stage_order(info.get("completed_stages") or [])
                            info["completed_stages"] = completed_ordered
                            it["resume_info"] = info
                            it["resumed"] = bool(info.get("resumed"))
                            it["completed_stages"] = list(completed_ordered)
                            resume_stage_states = {
                                str(s): "done" for s in completed_ordered
                            }
                            resume_enabled = info.get("enabled_stages") or []
                            if resume_enabled:
                                enabled_ordered = canonical_stage_order(resume_enabled)
                                it["enabled_stages"] = list(enabled_ordered)
                                for s in CANONICAL_STAGE_ORDER:
                                    if s not in enabled_ordered and s not in resume_stage_states:
                                        resume_stage_states[s] = "skipped"
                            it["stage_states"] = resume_stage_states
                            it["completed_batches"] = info.get("completed_batches", 0)
                            it["total_batches"] = info.get("total_batches", 0)
                            it["current_batch"] = info.get("current_batch")
                            it["chunk_index"] = info.get("chunk_index", 0)
                            it["resume_pct"] = float(info.get("pct") or 0.0)
                            it["last_pct"] = int(round(float(info.get("pct") or 0.0)))
                            it["overall_pct"] = round(float(info.get("pct") or 0.0), 1)
                            usage = info.get("usage") if isinstance(info.get("usage"), dict) else {}
                            if usage:
                                it["ai_usage"] = dict(usage)
                            if info.get("cost_usd") is not None:
                                it["cost_usd"] = info.get("cost_usd")
                            if info.get("auto_dictionary") and not it.get("book_proper_nouns"):
                                it["book_proper_nouns"] = list(info.get("auto_dictionary") or [])
                            # Восстанавливаем накопленные правки в состоянии книги без дублей.
                            keys_map = it.setdefault("_edit_keys", {})
                            pushed_keys = it.setdefault("_pushed_edit_keys", set())
                            edits_list = it.setdefault("edits", [])
                            for rec in (info.get("edits") or []):
                                if not isinstance(rec, dict):
                                    continue
                                key = self._edit_stable_key(rec)
                                if key in keys_map:
                                    idx_card = keys_map[key]
                                    card = edits_list[idx_card] if 0 <= idx_card < len(edits_list) else None
                                else:
                                    card = None
                                if card is None:
                                    card = self._make_edit_card(rec, f"ed_{len(edits_list) + 1}", lang=self._lang())
                                    edits_list.append(card)
                                    keys_map[key] = len(edits_list) - 1
                                    it.setdefault("_applied_decisions", {})[card["id"]] = card["decision"]
                                    self._bump_edits_version(it)
                                if key in pushed_keys:
                                    continue
                                pushed_keys.add(key)
                                self._push_event({"type": "edit", "item_id": it["id"], "card": card})
                            it["_pending_resume_fields"] = {
                                "item_id": it["id"],
                                "resumed": True,
                                "completed_stages": list(completed_ordered),
                                "stage_states": dict(resume_stage_states),
                                "completed_batches": info.get("completed_batches", 0),
                                "total_batches": info.get("total_batches", 0),
                                "current_batch": info.get("current_batch"),
                                "batch_index": info.get("current_batch"),
                                "chunk_index": info.get("chunk_index", 0),
                                "resume_pct": info.get("pct", 0.0),
                                "edits": [dict(c) for c in edits_list],
                                "edits_count": len(edits_list),
                                "pending_review_count": WebBridge._get_decision_counts(it)["pending"],
                                "usage": dict(usage) if isinstance(usage, dict) else {},
                                "cost_usd": info.get("cost_usd"),
                                "auto_dictionary": list(info.get("auto_dictionary") or []),
                                "source_sha256": info.get("source_sha256", ""),
                                "preprocess_fingerprint": info.get("preprocess_fingerprint", ""),
                                "snapshot_path": info.get("snapshot_path", ""),
                            }
                            return
                        if etype == "stage":
                            sid = str(ev.get("stage_id") or "")
                            st_state = str(ev.get("state") or "")
                            if sid and st_state in ("active", "done", "skipped", "partial"):
                                it.setdefault("stage_states", {})[sid] = st_state
                            if sid and st_state == "done":
                                it["completed_stages"] = canonical_stage_order(
                                    list(it.get("completed_stages") or []) + [sid]
                                )
                            self._push_event({"item_id": it["id"], **ev})
                            return
                        if etype == "batch_done":
                            normalized = self._normalize_batch_event(ev, it["id"], lang=self._lang())
                            it["_batch_progress"] = {
                                k: normalized.get(k)
                                for k in ("items_done", "items_in_batch", "items_total", "item_unit", "scope_label")
                            }
                            with self._run_state_lock:
                                self._eta.record_batch(
                                    ev.get("duration", 1.0),
                                    int(ev.get("batch_idx", 1)),
                                    int(ev.get("batch_total", 1)),
                                    stage_id=str(ev.get("stage_id") or ""),
                                )
                                frac_snap = last_overall_frac
                                eta_sec, eta_text = self._eta.estimate(frac_snap, lang=self._lang())
                            self._push_event(normalized)
                            elapsed = int(max(0, time.monotonic() - self._run_started_at))
                            with self._queue_lock:
                                active_ids = sorted(self._active_run_ids)
                            self._push_event(
                                self._make_progress_event(
                                    it, min(1.0, max(0.0, float(it.get("overall_pct") or 0.0) / 100.0)), elapsed,
                                    eta_sec, eta_text, active_run_ids=active_ids, run_frac=frac_snap
                                )
                            )
                            return
                        if etype == "edit":
                            key = self._edit_stable_key(ev)
                            keys_map = it.setdefault("_edit_keys", {})
                            pushed_keys = it.setdefault("_pushed_edit_keys", set())
                            edits_list = it.setdefault("edits", [])
                            if key in keys_map:
                                idx_card = keys_map[key]
                                card = edits_list[idx_card] if 0 <= idx_card < len(edits_list) else None
                            else:
                                card = None
                            if card is None:
                                card = self._make_edit_card(ev, f"ed_{len(edits_list) + 1}", lang=self._lang())
                                edits_list.append(card)
                                keys_map[key] = len(edits_list) - 1
                                it.setdefault("_applied_decisions", {})[card["id"]] = card["decision"]
                                self._bump_edits_version(it)
                            if key in pushed_keys:
                                return
                            pushed_keys.add(key)
                            self._push_event({"type": "edit", "item_id": it["id"], "card": card})
                            return
                        if etype == "batch":
                            normalized = self._normalize_batch_event(ev, it["id"], lang=self._lang())
                            it["_batch_progress"] = {
                                k: normalized.get(k)
                                for k in ("items_done", "items_in_batch", "items_total", "item_unit", "scope_label")
                            }
                            with self._run_state_lock:
                                self._eta.start_batch(
                                    str(ev.get("stage_id") or ""),
                                    int(ev.get("batch_idx", 1)),
                                    int(ev.get("batch_total", 1)),
                                )
                                frac_snap = last_overall_frac
                                eta_sec, eta_text = self._eta.estimate(frac_snap, lang=self._lang())
                            it["stage_detail"] = i18n.tr(
                                "state.batch_progress", self._lang(),
                                stage=ev.get("stage_label", ""), idx=ev.get("batch_idx"), total=ev.get("batch_total"),
                            )
                            self._push_event(normalized)
                            elapsed = int(max(0, time.monotonic() - self._run_started_at))
                            with self._queue_lock:
                                active_ids = sorted(self._active_run_ids)
                            self._push_event(
                                self._make_progress_event(
                                    it, min(1.0, max(0.0, float(it.get("overall_pct") or 0.0) / 100.0)), elapsed,
                                    eta_sec, eta_text, active_run_ids=active_ids, run_frac=frac_snap
                                )
                            )
                            return
                        if etype == "stats":
                            st_d = ev.get("stats") or {}
                            it["stats"] = st_d
                            with self._run_state_lock:
                                live_totals = {
                                    k: totals[k] + int(st_d.get(k, 0) or 0)
                                    for k in totals
                                }
                            item_stats = {
                                "guard_rejected": int(st_d.get("guard_rejected", 0) or 0),
                                "review_pending": int(st_d.get("review_pending", 0) or 0),
                                "text_corrected": int(st_d.get("text_corrected", 0) or 0),
                                "typography_fixed": int(st_d.get("typography_fixed", 0) or 0),
                            }
                            self._push_event({
                                "type": "stats",
                                "item_id": it["id"],
                                "status": it["status"],
                                "pending_review_count": WebBridge._get_decision_counts(it)["pending"],
                                "totals": live_totals,
                                "item_stats": item_stats,
                            })
                            return
                        if etype == "usage":
                            u_snap = {k: v for k, v in ev.items() if k != "type"}
                            it["ai_usage"] = u_snap
                            self._push_event({"type": "usage", "item_id": it["id"], **u_snap})
                            return
                        if etype == "book_dictionary":
                            it["book_proper_nouns"] = list(ev.get("names") or [])
                            return
                        if etype == "log_entry":
                            entry = {
                                "level": str(ev.get("level") or "info"),
                                "text": str(ev.get("text") or ""),
                                "detail": str(ev.get("detail") or ""),
                            }
                            self._append_item_log_entry(it, entry)
                            self._push_event({"type": "log_entry", "item_id": it["id"], "entry": entry})
                            return
                        if etype == "rate_limit_wait":
                            sec = max(0.0, float(ev.get("wait_sec") or 0.0))
                            it["rate_limit_wait"] = (
                                {"sec": sec, "until_ts": ev.get("until_ts"), "kind": ev.get("kind") or "rate_limit"}
                                if sec > 0 else None
                            )
                            with self._run_state_lock:
                                self._eta.note_wait(sec, key=str(it["id"]))
                                frac_snap = last_overall_frac
                                eta_sec, eta_text = self._eta.estimate(frac_snap, lang=self._lang())
                            self._push_event({
                                "type": "rate_limit_wait",
                                "item_id": it["id"],
                                "wait_sec": sec,
                                "until_ts": ev.get("until_ts") or 0,
                                "kind": ev.get("kind") or "",
                                "limit": ev.get("limit"),
                            })
                            elapsed = int(max(0, time.monotonic() - self._run_started_at))
                            with self._queue_lock:
                                active_ids = sorted(self._active_run_ids)
                            self._push_event(
                                self._make_progress_event(
                                    it, frac_snap, elapsed, eta_sec, eta_text, active_run_ids=active_ids
                                )
                            )
                            return
                        if etype == "ai_degraded":
                            item_degraded = True
                            with self._run_state_lock:
                                degraded_reason = ev.get("message") or "ИИ отключился"
                            it["rate_limit_wait"] = None
                            self._eta.clear_wait(str(it["id"]))
                            self._push_event({"type": "ai_degraded", "item_id": it["id"], **ev})
                            return
                        self._push_event({"item_id": it["id"], **ev})

                    engine = bc.FB2RepairEngineV2(
                        on_log=on_log,
                        on_progress=on_progress,
                        stop_event=self._stop_event,
                        on_preview=on_preview,
                        on_event=on_event,
                        usage_sink=self._make_ledger_sink(item),
                        **({"language_profile": _item_profile(item)} if item.get("language_override") else {}),
                    )
                    engine.ui_lang = self._lang()
                    if regulator is not None and hasattr(engine, "attach_run_regulator"):
                        engine.attach_run_regulator(regulator)
                    # «Библиотека»: обработка даёт черновик в служебной папке приложения, а в
                    # «Документы\FB2 Repair Library» книга попадает только по «Сохранить книгу».
                    draft_run = save_mode == "library"
                    prior_output = self._prior_final_output(item) if draft_run else ""
                    try:
                        stats = engine.process_file(
                            item["path"],
                            use_ai=use_ai,
                            base_url=base_url,
                            api_key=api_key,
                            model=model,
                            save_mode=save_mode,
                            timeout=timeout,
                            batch_size=batch_size,
                            fast_no_think=fast_no_think,
                            proofread_mode=proofread_mode,
                            verify_review_edits=verify_review_edits,
                            ai_arbiter_enabled=ai_arbiter_enabled,
                            concurrency=max(1, ai_concurrency),
                            ai_concurrency=ai_concurrency,
                            custom_dictionary=custom_dictionary,
                            excluded_auto_terms=list(item.get("excluded_auto_terms") or []),
                            excluded_auto_terms_provider=lambda it=item: list(it.get("excluded_auto_terms") or []),
                            library_dir=library_dir,
                            backup_source=backup_source,
                            provider_id=provider_id,
                            model_pricing=model_pricing,
                            checkpoint_action=checkpoint_action,
                            openrouter_provider=str(self._settings.get("openrouter_provider") or ""),
                            openrouter_allow_fallbacks=bool(self._settings.get("openrouter_allow_fallbacks", False)),
                            output_format=self._item_output_format(item, for_run=True),
                            work_dir=str(self._library.work_dir),
                            pipeline_mode=self._item_pipeline_mode(item, for_run=True),
                            write_output=not draft_run,
                            preserve_version_outputs=bool(item.get("_preserve_version_outputs")),
                            **flags,
                        )
                    except Exception as exc:
                        _log.warning("Ошибка обработки книги: %s", diag.mask_secrets(str(exc)))
                        space_pay = self._space_error_payload(exc) if diskspace.error_kind(exc) else None
                        stats = {
                            "status": "error",
                            "error": space_pay["message"] if space_pay else msg_catalog.full_text("internal", lang=self._lang()),
                            "error_detail": diag.mask_secrets(f"{type(exc).__name__}: {exc}"),
                            "paragraphs_fixed": 0,
                            "headings_found": 0,
                            "ocr_merged": 0,
                            "broken_links_removed": 0,
                            "metadata_restored": 0,
                            "fixed_path": None,
                            "used_ai": False,
                        }

                    stats.setdefault("elapsed_sec", round(max(0.0, time.monotonic() - self._run_started_at), 1))
                    stats.setdefault("finished_at", time.time())
                    stats.setdefault("save_mode", save_mode)
                    stats.setdefault("fast_no_think", bool(fast_no_think))
                    if stats.get("used_ai"):
                        stats.setdefault("ai_provider_id", provider_id)
                        stats.setdefault("ai_model_used", model)
                    item["stats"] = stats
                    if stats.get("language_profile"):
                        item.update(language=stats.get("language", item.get("language")), language_profile=stats["language_profile"])
                    stats_resume = stats.get("resume")
                    if isinstance(stats_resume, dict) and stats_resume:
                        info = self._normalize_resume_event(
                            {"type": "resume_info", "resumed": True, **stats_resume}
                        )
                        item["resume_info"] = info
                        item["resumed"] = True
                        item["completed_stages"] = canonical_stage_order(info.get("completed_stages") or [])
                        item["resume_pct"] = info.get("pct")
                        item["overall_pct"] = round(float(info.get("pct") or 0.0), 1)
                        item["current_batch"] = info.get("current_batch")
                    item["used_ai"] = bool(stats.get("used_ai"))
                    item["proofread_unverified"] = int(stats.get("proofread_unverified_paragraphs") or 0)
                    item["ai_degraded"] = bool(stats.get("ai_degraded"))
                    item["model"] = str(stats.get("ai_model_used") or "")
                    item["ai_provider_id"] = str(stats.get("ai_provider_id") or "")
                    item["proofread_mode"] = str(stats.get("proofread_mode") or "")
                    item["fast_no_think"] = bool(stats.get("fast_no_think", fast_no_think))
                    item["save_mode"] = str(stats.get("save_mode") or save_mode)
                    item["elapsed_sec"] = float(stats.get("elapsed_sec") or 0.0)
                    item["finished_at"] = float(stats.get("finished_at") or time.time())
                    if stats.get("encoding_in"):
                        item["encoding"] = stats["encoding_in"]
                    if stats.get("work_path"):
                        item["work_path"] = str(stats.get("work_path") or "")
                    item["export_failed"] = bool(stats.get("export_failed"))
                    if stats.get("fixed_path"):
                        item["save_target"] = stats["fixed_path"]
                        if stats.get("out_format"):
                            item["out_format"] = str(stats["out_format"])
                    if stats.get("book_dir"):
                        item["book_dir"] = stats["book_dir"]
                    if stats.get("backup_path"):
                        item["backup_path"] = stats["backup_path"]
                    item["pipeline_mode"] = fmt_registry.normalize_pipeline_mode(stats.get("pipeline_mode"))
                    if item["pipeline_mode"] == fmt_registry.PIPELINE_NATIVE_EPUB:
                        item["out_format"] = fmt_registry.EPUB
                        item["native_overwrite_sha256"] = str(stats.get("native_overwrite_sha256") or "")
                    if stats.get("native_sha256"):
                        item["native_sha256"] = str(stats["native_sha256"])
                        item["native_sig"] = str(stats.get("native_sig") or "")
                    if stats.get("book_title"):
                        item["book_title"] = stats["book_title"]
                    if stats.get("book_author"):
                        item["book_author"] = stats["book_author"]
                    if stats.get("result_xml"):
                        item["current_full_xml"] = stats["result_xml"]
                        if stats.get("original_xml"):
                            item["original_full_xml"] = stats["original_xml"]
                            item.pop("_orig_root_cache", None)
                            b_strip, _ = pv.strip_binaries_for_editor(stats["original_xml"])
                            item["baseline_editor_xml"] = b_strip
                        stripped, bin_map = pv.strip_binaries_for_editor(stats["result_xml"])
                        item["editor_xml"] = stripped
                        item["bin_map"] = bin_map
                    elif item.get("current_full_xml"):
                        if item.get("original_full_xml") and not item.get("baseline_editor_xml"):
                            try:
                                b_strip, _ = pv.strip_binaries_for_editor(item["original_full_xml"])
                                item["baseline_editor_xml"] = b_strip
                            except Exception:
                                pass
                        try:
                            stripped, bin_map = pv.strip_binaries_for_editor(item["current_full_xml"])
                            item["editor_xml"] = stripped
                            item["bin_map"] = bin_map
                        except Exception:
                            pass

                    st_val = stats.get("status")
                    is_draft = bool(stats.get("draft"))
                    item["status"] = st_val if st_val in ("done", "error", "stopped") else "error"
                    outcome = (
                        stats["ai_outcome"]
                        if isinstance(stats.get("ai_outcome"), dict)
                        else compute_ai_outcome(stats, requested_ai=bool(use_ai and model))
                    )
                    stats["ai_outcome"] = outcome
                    item["ai_outcome"] = dict(outcome)
                    item["stage_states"] = final_stage_states(
                        item.get("stage_states"), outcome, status=item["status"]
                    )
                    if item["status"] == "done" and outcome["state"] in RETRYABLE_AI_STATES:
                        item["completed_stages"] = [
                            s for s in (item.get("completed_stages") or []) if s != "proofread"
                        ]
                    self._reapply_retry_decisions(item)
                    if is_draft:
                        # Черновик: текст книги лежит в work/ + sessions/ (%APPDATA%), итогового
                        # файла по новой обработке ещё нет. Прежний финализированный файл (повторная
                        # обработка) остаётся на месте и в записи библиотеки, но уже не «сохранено».
                        # Повторная обработка без «Сохранить» (и не одна подряд) прежний файл не
                        # забывает: он определяется по записи библиотеки, а не по флагу finalized.
                        if prior_output and Path(prior_output).is_file():
                            item["save_target"] = prior_output
                        else:
                            item["save_target"] = ""
                        item["finalized"] = False
                        item["_unsaved"] = item["status"] == "done"
                    else:
                        item["_unsaved"] = False
                        if item["status"] == "done" and stats.get("fixed_path"):
                            item["finalized"] = True
                    item["status_label"] = msg_catalog.status_label(item["status"], lang=self._lang())
                    if is_draft and item["status"] == "done":
                        item["stage_detail"] = i18n.tr("state.draft_ready", self._lang())
                    else:
                        item["stage_detail"] = (
                            i18n.tr("state.saved_arrow", self._lang(), name=Path(stats["fixed_path"]).name)
                            if stats.get("fixed_path")
                            else (stats.get("error") or item["status_label"])
                        )
                    if st_val == "done" and stats.get("native_skipped"):
                        skipped = stats["native_skipped"]
                        item["stage_detail"] += " · " + i18n.tr("epub.native.skipped_summary", self._lang(), n=len(skipped))
                        self._apply_native_skipped_to_item(item, skipped)
                    if stats.get("error_detail"):
                        item["error_detail"] = diag.mask_secrets(str(stats.get("error_detail") or ""))

                    st_u = stats.get("ai_usage")
                    if isinstance(st_u, dict):
                        item["ai_usage"] = dict(st_u)

                    with self._run_state_lock:
                        if stats.get("used_ai"):
                            used_ai_any = True
                        if item["status"] == "done":
                            self._run_item_fracs[item["id"]] = 1.0
                        total_cur = max(self._run_total, len(self._run_item_fracs), 1)
                        last_overall_frac = max(
                            last_overall_frac,
                            min(1.0, sum(self._run_item_fracs.values()) / total_cur),
                        )
                        for k in totals:
                            totals[k] += int(stats.get(k, 0) or 0)
                        run_outcomes.append({
                            "id": str(item.get("id") or ""),
                            "name": str(item.get("name") or Path(str(item.get("path") or "")).name),
                            "status": item["status"],
                            "message": str(item.get("stage_detail") or ""),
                        })
                        if item["status"] == "done" and isinstance(item.get("ai_outcome"), dict):
                            run_ai_outcomes.append({**item["ai_outcome"], "id": str(item.get("id") or "")})
                            st_run = item.get("stats") if isinstance(item.get("stats"), dict) else {}
                            run_para_counts[0] += int(st_run.get("proofread_unverified_paragraphs") or 0)
                            run_para_counts[1] += int(st_run.get("proofread_total_paragraphs") or 0)
                        if isinstance(st_u, dict):
                            run_usage["prompt_tokens"] += int(st_u.get("prompt_tokens") or 0)
                            run_usage["completion_tokens"] += int(st_u.get("completion_tokens") or 0)
                            run_usage["cached_tokens"] += int(st_u.get("cached_tokens") or 0)
                            run_usage["reasoning_tokens"] += int(st_u.get("reasoning_tokens") or 0)
                            run_usage["total_tokens"] = run_usage["prompt_tokens"] + run_usage["completion_tokens"]
                            run_usage["requests"] += int(st_u.get("requests") or 0)
                            if st_u.get("estimated"):
                                run_usage["estimated"] = True
                            st_cost = st_u.get("cost_usd")
                            if st_cost is not None:
                                try:
                                    run_usage["cost_usd"] = round(
                                        float(run_usage.get("cost_usd") or 0.0) + float(st_cost),
                                        6,
                                    )
                                except (TypeError, ValueError):
                                    st_cost = None
                            if st_cost is None:
                                fallback_cost = aip.calculate_cost_usd(
                                    int(st_u.get("prompt_tokens") or 0),
                                    int(st_u.get("completion_tokens") or 0),
                                    model_pricing,
                                    cached_tokens=int(st_u.get("cached_tokens") or 0),
                                )
                                if fallback_cost is not None:
                                    run_usage["cost_usd"] = round(
                                        float(run_usage.get("cost_usd") or 0.0) + float(fallback_cost),
                                        6,
                                    )
                        totals_snap = dict(totals)

                    try:
                        final_preview = self._build_preview_payload(item)
                    except Exception:
                        final_preview = None

                    if item["status"] in ("done", "stopped"):
                        try:
                            with self._book_save_lock:
                                self._save_item_to_library(
                                    item,
                                    model=str(stats.get("ai_model_used") or model or ""),
                                    save_mode=save_mode,
                                )
                        except Exception as exc:
                            msg = diag.mask_secrets(str(exc))
                            _log.warning("Ошибка сохранения книги в библиотеку: %s", msg)
                            self._push_event({
                                "type": "library_error",
                                "item_id": str(item.get("id") or ""),
                                "entry_id": str(item.get("library_id") or ""),
                                "code": "library_save_failed",
                                "message": msg_catalog.describe("library_save_failed", lang=self._lang())["message"],
                                "hint": msg_catalog.describe("library_save_failed", lang=self._lang())["hint"],
                                "detail": msg,
                                "error": msg_catalog.describe("library_save_failed", lang=self._lang())["message"],
                            })

                    # Предложение метаданных для диалога «Сохранить» (сам диалог не открывается):
                    # запрос к ИИ только при включённом этапе «Метаданные» и только для подозрительных книг.
                    if (
                        item["status"] == "done"
                        and "metadata" in enabled_stages
                        and stats.get("used_ai")
                        and not item_degraded
                        and not self._stop_event.is_set()
                    ):
                        try:
                            self._prepare_meta_proposal_ai(item, {
                                "provider_id": provider_id, "model": model, "base_url": base_url,
                                "api_key": api_key, "timeout": min(float(timeout), 60.0),
                                "pricing": model_pricing, "fast_no_think": bool(fast_no_think),
                            })
                        except Exception:
                            _log.warning("Не удалось подготовить предложение метаданных")

                    self._invalidate_checkpoint_cache(item)
                    with self._update_lock:
                        self._run_item_ids.discard(item["id"])
                    with self._queue_lock:
                        self._active_run_ids.discard(item["id"])
                        if self._run_item_id == item["id"]:
                            self._run_item_id = next(iter(sorted(self._active_run_ids)), None)
                        active_ids_after = sorted(self._active_run_ids)
                        self._run_cond.notify_all()
                    if item.get("_pending_passport") and item["status"] == "done":
                        # паспорт, подтверждённый в «Паспорте пачки» до обработки (этап 3)
                        if self._apply_pending_passport(item):
                            try:
                                final_preview = self._build_preview_payload(item)
                            except Exception:
                                pass
                    elif item["status"] == "done":
                        if self._apply_author_alias_after_run(item):
                            try:
                                final_preview = self._build_preview_payload(item)
                            except Exception:
                                pass
                    serialized_item = self._serialize_item(item)
                    self._push_event({
                        "type": "file_done",
                        "item": serialized_item,
                        "item_pct": serialized_item.get("item_pct", 0),
                        "totals": totals_snap,
                        "ai_usage": item.get("ai_usage"),
                        "active_run_ids": active_ids_after,
                        "preview": final_preview,
                        "library": self._list_library(),
                    })
                except Exception as exc:
                    _log.warning("Внутренняя ошибка воркера книги: %s", diag.mask_secrets(str(exc)))
                finally:
                    item["rate_limit_wait"] = None
                    self._eta.clear_wait(str(item["id"]))
                    with self._update_lock:
                        self._run_item_ids.discard(item["id"])
                    with self._queue_lock:
                        self._active_run_ids.discard(item["id"])
                        if self._run_item_id == item["id"]:
                            self._run_item_id = next(iter(sorted(self._active_run_ids)), None)
                        self._run_cond.notify_all()

            active_threads: dict[str, threading.Thread] = {}
            next_idx = 0
            last_eff_books = None
            while True:
                to_launch: list[tuple[dict, int]] = []
                with self._queue_lock:
                    for iid in list(active_threads):
                        if not active_threads[iid].is_alive():
                            active_threads.pop(iid, None)
                    if not self._stop_event.is_set():
                        # После 429 регулятор сужает число книг в работе до одной (новые не стартуют,
                        # пока идущие не освободят место); при долгом успехе лимит возвращается.
                        # Значение пользователя — потолок: эффективное число книг никогда его не превышает.
                        allowed_books = max(1, min(
                            max_parallel_books,
                            regulator.book_slots if regulator is not None else max_parallel_books,
                        ))
                        while len(active_threads) + len(to_launch) < allowed_books and self._run_queue_ids:
                            next_id = self._run_queue_ids.pop(0)
                            it_obj = self._items_by_id.get(next_id)
                            if it_obj is None:
                                continue
                            self._active_run_ids.add(next_id)
                            if not self._run_item_id or self._run_item_id not in self._active_run_ids:
                                self._run_item_id = next_id
                            to_launch.append((it_obj, next_idx))
                            next_idx += 1
                    if not to_launch and not active_threads and (self._stop_event.is_set() or not self._run_queue_ids):
                        break
                    if not to_launch:
                        self._run_cond.wait(timeout=0.5)
                    eff_now = max(1, min(
                        max_parallel_books,
                        regulator.book_slots if regulator is not None else max_parallel_books,
                    ))
                if eff_now != last_eff_books:
                    last_eff_books = eff_now
                    self._push_event({
                        "type": "parallel_books", "set": books_setting, "ceiling": max_parallel_books,
                        "effective": eff_now,
                        "reason": "rate_limit" if (regulator is not None and eff_now < max_parallel_books
                                                   and regulator.rate_limit_hits) else "",
                    })
                for it_obj, item_idx in to_launch:
                    t = threading.Thread(target=_run_one, args=(it_obj, item_idx), daemon=True)
                    with self._queue_lock:
                        active_threads[it_obj["id"]] = t
                    t.start()

            stopped = self._stop_event.is_set()
            elapsed = int(max(0, time.monotonic() - self._run_started_at))
            self._running = False
            with self._queue_lock:
                self._run_queue_ids.clear()
                self._active_run_ids.clear()
                self._run_item_id = None
            with self._update_lock:
                self._run_item_ids.clear()
            queue_pct = int(round(last_overall_frac * 100))
            current_item_pct = (
                WebBridge._unified_item_pct(last_active_item)
                if isinstance(last_active_item, dict)
                else 0
            )
            exhausted = regulator.exhausted if regulator is not None else None
            quota_payload = None
            if exhausted:
                q_code = "ai_degraded_credits" if exhausted.get("kind") == rc.KIND_CREDITS else "ai_degraded_quota"
                quota_payload = {
                    "kind": exhausted.get("kind"),
                    "reset_in": exhausted.get("reset_in"),
                    "reset_at_ts": exhausted.get("reset_at_ts"),
                    "message": msg_catalog.full_text(q_code, lang=self._lang()),
                }
            rate_snapshot = regulator.snapshot() if regulator is not None else None
            self._run_regulator = None
            model_suggestion = None
            if regulator is not None and not stopped:
                try:
                    model_suggestion = self._build_model_switch_suggestion(
                        provider_id, model, run_ai_outcomes,
                        {
                            "quota_exhausted": bool(exhausted),
                            "rate_limit_hits": int((rate_snapshot or {}).get("rate_limit_hits") or 0),
                            "unverified_paragraphs": run_para_counts[0],
                            "total_paragraphs": run_para_counts[1],
                        },
                    )
                except Exception as exc:
                    _log.warning("Подсказка смены модели не построена: %s", diag.mask_secrets(str(exc)))
            if model_suggestion:
                self._last_model_suggestion = model_suggestion
                self._push_event({"type": "suggest_model_switch", **model_suggestion})
            run_done_event = {
                "type": "run_done",
                "suggest_model_switch": model_suggestion,
                "ai_quota_exhausted": bool(exhausted),
                "quota": quota_payload,
                "rate_limit": rate_snapshot,
                "stopped": stopped,
                "pct": queue_pct,
                "queue_pct": queue_pct,
                "item_pct": current_item_pct,
                "item_id": (
                    str(last_active_item.get("id") or "")
                    if isinstance(last_active_item, dict)
                    else ""
                ),
                "used_ai": used_ai_any,
                "provider_id": provider_id,
                "model": model if used_ai_any else "",
                "requested_ai": bool(use_ai),
                "degraded_reason": degraded_reason,
                "ai_outcome": worst_outcome(run_ai_outcomes),
                "retry_ai_ids": [o["id"] for o in run_ai_outcomes if o.get("can_retry_ai")],
                "totals": dict(totals),
                "ai_usage": dict(run_usage),
                "elapsed_sec": elapsed,
                "books_total": len(run_outcomes),
                "books_done": sum(1 for o in run_outcomes if o["status"] == "done"),
                "books_failed": sum(1 for o in run_outcomes if o["status"] == "error"),
                "failed_items": [o for o in run_outcomes if o["status"] == "error"][:20],
                "library": self._list_library(),
            }
            self._push_event(run_done_event)
            self._notify_run_done(run_done_event)
            if stopped:
                self._clear_retry_queue("stopped")
            elif exhausted:
                # Суточный лимит/кредиты: немедленные повторы бессмысленны. Книги из очереди повторов
                # переносим в отложенный повтор на время сброса лимита (пользователь может отменить).
                with self._retry_lock:
                    queued, self._retry_queue = list(dict.fromkeys(self._retry_queue)), []
                if queued:
                    self._push_retry_queue_event()
                    self._schedule_retry_later(queued, at_ts=exhausted.get("reset_at_ts"))
            else:
                threading.Thread(target=self._drain_retry_queue, daemon=True).start()

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True}

    # --- Подсказка «Сменить модель» ------------------------------------------------

    def _build_model_switch_suggestion(self, provider_id: str, model: str, outcomes: list[dict],
                                       signals: dict) -> dict | None:
        """Подсказка о смене модели (только предложение, модель не меняется без согласия пользователя)."""
        if not model_switch.detect_switch_reason(signals):
            return None
        retry_ids = [str(o["id"]) for o in outcomes if o.get("can_retry_ai")]
        portions = 0
        for iid in retry_ids:
            it = self._items_by_id.get(iid)
            if not it:
                continue
            try:
                _, n_chars = self._item_text_stats(it)
            except Exception:
                n_chars = 0
            portions += max(1, -(-int(n_chars) // 8000))
        sug = model_switch.suggest_model_switch(
            current_model=model, provider_id=provider_id,
            catalog=self._current_provider_models_meta(provider_id),
            portions=portions, signals=signals,
        )
        if sug:
            sug["item_ids"] = retry_ids
            for iid in retry_ids:
                it = self._items_by_id.get(iid)
                if it is not None:
                    it["_suggest_model_switch"] = sug
        return sug

    def switch_model_and_retry(self, options: dict | None = None) -> dict:
        """«Сменить и повторить»: по явному согласию пользователя меняет модель и повторяет ИИ-вычитку.

        Допустима только модель из последней подсказки либо из каталога текущего провайдера.
        """
        opts = dict(options or {})
        target = str(opts.get("model") or "").strip()
        if not target:
            return {"ok": False, "message": i18n.tr("state.switch_model_none", self._lang())}
        pid = self._current_provider_id()
        known = {str(c.get("model")) for c in ((self._last_model_suggestion or {}).get("candidates") or [])}
        known |= {str(m.get("id")) for m in self._current_provider_models_meta(pid)}
        if target not in known:
            return {"ok": False, "message": i18n.tr("state.switch_model_unknown", self._lang())}
        self.save_settings({"model": target})
        ids = opts.get("item_ids") or (self._last_model_suggestion or {}).get("item_ids") or None
        for iid in (ids or []):
            it = self._items_by_id.get(str(iid))
            if it is not None:
                it.pop("_suggest_model_switch", None)
        res = self.retry_ai({"item_ids": list(ids)} if ids else {})
        return {**res, "model": target}

    # --- Отложенный повтор после суточного лимита ---------------------------------

    def _schedule_retry_later(self, ids: list[str], *, at_ts: float | None = None, delay_sec: float | None = None) -> dict:
        """Планирует «Повторить с ИИ» на потом (по умолчанию — после сброса суточного лимита, 00:00 UTC)."""
        now = time.time()
        if at_ts is None:
            delay = delay_sec if delay_sec is not None else rc.seconds_until_daily_reset()
            at_ts = now + max(0.0, float(delay))
        delay = max(0.0, float(at_ts) - now)
        with self._retry_lock:
            prev = self._retry_later
            if prev and prev.get("timer"):
                prev["timer"].cancel()
            merged = list(dict.fromkeys(([] if not prev else list(prev.get("ids") or [])) + [str(i) for i in ids]))
            timer = threading.Timer(delay, self._fire_retry_later)
            timer.daemon = True
            self._retry_later = {"ids": merged, "at_ts": float(at_ts), "timer": timer}
            timer.start()
        self._push_event({"type": "retry_later", "ids": merged, "at_ts": float(at_ts), "delay_sec": round(delay, 1)})
        return {"ok": True, "ids": merged, "at_ts": float(at_ts), "delay_sec": round(delay, 1)}

    def _fire_retry_later(self) -> None:
        with self._retry_lock:
            state, self._retry_later = self._retry_later, None
        if not state:
            return
        self._push_event({"type": "retry_later", "ids": [], "at_ts": 0, "fired": True})
        try:
            self.retry_ai({"item_ids": list(state.get("ids") or [])})
        except Exception as exc:
            _log.warning("Отложенный повтор ИИ не запущен: %s", diag.mask_secrets(str(exc)))

    def retry_ai_later(self, options: dict | None = None) -> dict:
        """Автопродолжение: повторить вычитку позже (``at_ts`` / ``delay_sec`` либо после сброса суточного лимита)."""
        opts = dict(options or {})
        raw_ids = opts.get("item_ids")
        if isinstance(raw_ids, list):
            candidates = [self._items_by_id[str(i)] for i in raw_ids if str(i) in self._items_by_id]
        else:
            candidates = list(self._queue)
        ids = [
            str(it["id"]) for it in candidates
            if it.get("status") == "done" and (self._item_ai_outcome(it) or {}).get("can_retry_ai")
        ]
        if not ids:
            return {"ok": False, "message": i18n.tr("state.retry_later_none", self._lang())}
        at_ts = opts.get("at_ts")
        delay_sec = opts.get("delay_sec")
        res = self._schedule_retry_later(
            ids,
            at_ts=float(at_ts) if at_ts not in (None, "") else None,
            delay_sec=float(delay_sec) if delay_sec not in (None, "") else None,
        )
        return {**res, "message": i18n.tr("state.retry_later_set", self._lang())}

    def cancel_retry_ai_later(self, options: dict | None = None) -> dict:
        with self._retry_lock:
            state, self._retry_later = self._retry_later, None
        if state and state.get("timer"):
            state["timer"].cancel()
        if state:
            self._push_event({"type": "retry_later", "ids": [], "at_ts": 0, "cancelled": True})
        return {"ok": True, "removed": list((state or {}).get("ids") or [])}

    def _clear_retry_queue(self, reason: str) -> None:
        with self._retry_lock:
            ids, self._retry_queue = list(self._retry_queue), []
        for iid in ids:
            it = self._items_by_id.get(iid)
            if it:
                it.pop("_retry_decisions", None)
        if ids:
            self._push_retry_queue_event(cancelled=reason)

    def stop_processing(self) -> dict:
        if self._running:
            self._clear_retry_queue("stopped")
            self._stop_event.set()
            with self._queue_lock:
                self._run_cond.notify_all()
            return {"ok": True}
        return {"ok": False}


# Совместимые имена
StudioService = WebBridge
__all__ = ["WebBridge", "StudioService", "MAX_LOG_ENTRIES", "STREAM_COALESCE_INTERVAL_SEC", "COALESCED_EVENT_TYPES"]
