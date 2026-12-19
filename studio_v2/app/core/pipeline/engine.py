# -*- coding: utf-8 -*-
"""Пайплайн Studio v2: движок поверх чистого FB2-движка (core.formats.fb2)."""

from __future__ import annotations

import base64
import concurrent.futures
import copy
import difflib
import email.utils
import hashlib
import html
import io
import json
import os
import posixpath
import re
import shutil
import sys
import tempfile
import textwrap
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from ..formats._staging import new_part, discard_part, publish_adjacent_version
from urllib.parse import unquote

from lxml import etree
from lxml import html as lxml_html
from PIL import Image

from .. import diagnostics
from .. import diskspace
from .. import library as lib_store
from .. import messages as msg_catalog
from ..i18n import tr
from ..config import (
    DEFAULT_BASE_URL,
    DEFAULT_SETTINGS_V2,
    SERVER_PRESETS,
    SettingsStoreV2,
    get_checkpoints_dir,
    get_user_settings_path,
)
from ..formats import fb2 as core
from ..formats import preview as pv
from ..formats import output as fmt_output
from ..formats import registry as fmt_registry
from ..formats import xsd as fbs
from ..formats.fb2 import (
    ALL_EXTS,
    F,
    FB2_EXTS,
    IMPORT_EXTS,
    L_HREF,
    NS_FB2,
    NS_XLINK,
    XML_DECL_RE,
    _CONTENT_BLOCK_TAGS,
    _NON_EDITABLE_P_ANCESTORS,
    _PROOFREAD_SKIP_ANCESTORS,
    _PROTECTED_ANCESTORS,
    _SEC_HEADER_TAGS,
    _STRUCTURAL_HEADING_RE,
    _TOKEN_RE,
    _TYPOGRAPHY_SKIP_ANCESTORS,
    _epub_to_fb2_v2,
    _is_protected_paragraph,
    _local_name,
    build_book_compare_html,
    build_paragraph_context_map,
    convert_to_fb2_v2,
    extract_cover_data_url,
    get_section_title,
    iter_editable_paragraphs,
    load_file_as_fb2_xml_v2,
    normalize_fb2_sections,
    render_fb2_html,
    render_inline_word_diff,
)
from ..languages.base import detect_body_language, get_language_profile
from ..languages import common
from ..providers import catalog as aip
from ..providers import rate_control as rctl
from ..providers.http_runtime import (
    AdaptiveRequestGate,
    create_pooled_httpx_client,
)
from ..ai_outcome import compute_ai_outcome
from .checkpoints import (
    _CHECKPOINT_SHA_CACHE,
    _checkpoint_payload_matches,
    _file_sha256,
    _iter_checkpoint_payloads,
    _legacy_checkpoint_sig,
    _newest_checkpoint,
    accumulate_checkpoint_usage,
    append_checkpoint_edits,
    clear_proofread_checkpoint,
    cleanup_stale_checkpoints,
    compute_overall_progress,
    get_proofread_checkpoint_info,
    get_proofread_checkpoint_path,
    get_proofread_checkpoint_pct,
    has_proofread_checkpoint,
    load_checkpoint_snapshot,
    load_proofread_checkpoint,
    load_resume_checkpoint,
    make_checkpoint_preset_sig,
    make_checkpoint_sig,
    mark_checkpoint_stage_completed,
    save_checkpoint_snapshot,
    save_proofread_checkpoint,
    update_checkpoint_auto_dictionary,
    update_checkpoint_batches,
    update_checkpoint_progress,
    validate_checkpoint_resume,
)
from . import hard_wrap as hw
from .eta import ETATracker, format_eta_ru


# ---------------------------------------------------------------------------
# Расширенный движок (добавляет timeout, batch_size и карточки Было → Стало)
# ---------------------------------------------------------------------------

# Порядок «предварительных» этапов пайплайна (до ИИ-вычитки).
_PRELIM_STAGE_ORDER = ("encoding", "structure", "ocr", "headings", "metadata")
_CHECKPOINT_SNAPSHOT_STAGE = "preprocess"

# Локальный предфильтр и пакетная проверка кандидатов в заголовки.
HEADING_CANDIDATE_MAX_LEN = 140
HEADING_CONTEXT_CHARS = 70
HEADING_BATCH_SIZE = 80
HEADING_BATCH_MIN = 60
HEADING_BATCH_MAX = 100
_HEADING_SKIP_ANCESTORS = {
    "title",
    "annotation",
    "epigraph",
    "cite",
    "note",
    "footnote",
    "description",
    "subtitle_author",
}
_FORMAL_ORDINAL_RE = re.compile(
    r"^(?:перв|втор|трет|четв[её]рт|пят|шест|седьм|восьм|девят|десят|"
    r"одиннадцат|двенадцат|тринадцат|четырнадцат|пятнадцат|шестнадцат|"
    r"семнадцат|восемнадцат|девятнадцат|двадцат|тридцат|сороков|пятидесят|"
    r"сот|последн|предпоследн|нулев)\w*$",
    re.IGNORECASE,
)


class HeadingCandidate:
    """Кандидат в заголовки: абзац, текст, контекст и признак начала раздела.

    Поддерживает как атрибуты (``c.text``), так и обращение по ключу/индексу
    и распаковку ``el, txt = c`` для совместимости с прежним контрактом.
    """

    __slots__ = ("el", "text", "before", "after", "section_start")

    def __init__(self, el, text: str, before: str = "", after: str = "", section_start: bool = False):
        self.el = el
        self.text = text
        self.before = before
        self.after = after
        self.section_start = bool(section_start)

    def __iter__(self):
        yield self.el
        yield self.text

    def __len__(self) -> int:
        return 2

    def __getitem__(self, key):
        if isinstance(key, str):
            if key in self.__slots__:
                return getattr(self, key)
            raise KeyError(key)
        if key == 0:
            return self.el
        if key == 1:
            return self.text
        raise IndexError(key)

    def get(self, key: str, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __repr__(self) -> str:
        return f"HeadingCandidate(text={self.text!r}, section_start={self.section_start})"
_PREPROCESS_ALGORITHM_VERSION = 2
_HARD_WRAP_RULES_VERSION = 3
# Счётчики статистики, которые сохраняются как «сделано препроцессингом»
# и восстанавливаются при Resume без повторного прогона этапов.
_PRELIM_STATS_KEYS = (
    "paragraphs_fixed",
    "headings_found",
    "ocr_merged",
    "broken_links_removed",
    "empty_removed",
    "metadata_restored",
    "typography_fixed",
    "text_corrected",
    "guard_rejected",
    "review_pending",
)


def make_preprocess_fingerprint(
    *,
    fix_encoding: bool = True,
    fix_structure: bool = True,
    fix_typography: bool = True,
    ai_metadata: bool = True,
    ai_headings: bool = True,
    ai_ocr: bool = True,
    proofread_mode: str = "smart",
    batch_size: int = 25,
    fast_no_think: bool = True,
    use_ai: bool = True,
    model: str = "",
    pipeline_mode: str = fmt_registry.PIPELINE_FB2,
) -> str:
    """Детерминированный отпечаток настроек, влияющих на предварительные этапы.

    Используется для инвалидации Resume при смене режима/флагов препроцессинга.
    Нативный EPUB → EPUB добавляет ключ ``pipeline_mode``: отпечатки прежних режимов
    остаются прежними, а чекпоинт нативного контура не подхватывается конвертацией.
    """
    mode = "full" if str(proofread_mode or "smart").lower() == "full" else "smart"
    pre_ai = bool(use_ai and (ai_metadata or ai_headings or ai_ocr))
    payload = {
        "schema": 2,
        "algorithm_version": _PREPROCESS_ALGORITHM_VERSION,
        "hard_wrap_rules": {
            "version": _HARD_WRAP_RULES_VERSION,
            "join_window_chars": hw.JOIN_WINDOW_CHARS,
            "ai_batch_size": hw.AI_BATCH_SIZE,
            "min_eligible_paragraphs": hw.MIN_ELIGIBLE_PARAGRAPHS,
            "median_min": hw.MEDIAN_MIN,
            "median_max": hw.MEDIAN_MAX,
            "short_band_min": hw.SHORT_BAND_MIN,
            "short_band_max": hw.SHORT_BAND_MAX,
            "short_band_ratio_min": hw.SHORT_BAND_RATIO_MIN,
            "unterminated_ratio_min": hw.UNTERMINATED_RATIO_MIN,
        },
        "reasoning_policy": {
            "fast_no_think": bool(fast_no_think),
            "mode": "no_think" if fast_no_think else "thinking",
        },
        "fix_encoding": bool(fix_encoding),
        "fix_structure": bool(fix_structure),
        "fix_typography": bool(fix_typography),
        "ai_metadata": bool(ai_metadata),
        "ai_headings": bool(ai_headings),
        "ai_ocr": bool(ai_ocr),
        "proofread_mode": mode,
        "batch_size": max(10, min(60, int(batch_size or 25))),
        "use_ai": bool(use_ai),
        "model": str(model or "").strip() if pre_ai else "",
    }
    if fmt_registry.normalize_pipeline_mode(pipeline_mode) == fmt_registry.PIPELINE_NATIVE_EPUB:
        payload["pipeline_mode"] = fmt_registry.PIPELINE_NATIVE_EPUB
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return "pre2:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

class _LLMRunawayError(ValueError):
    """Внутреннее исключение при зацикливании или превышении лимита генерации ответа ИИ."""


class _LLMLengthTruncatedError(ValueError):
    """Внутреннее исключение при обрыве ответа по max_tokens (finish_reason == 'length')."""


class _ReasoningIgnoredError(ValueError):
    """Провайдер вернул рассуждения, несмотря на отключающий их профиль."""


def _has_repetition_loop(text: str) -> bool:
    """True, если хвост генерации зациклился на повторяющихся фрагментах или пустом шуме."""
    if not text:
        return False
    n = len(text)
    if n >= 200 and not text[-180:].strip():
        return True
    if n >= 240:
        tail_win = text[-720:]
        anchor = tail_win[-24:]
        if len(anchor.strip()) >= 12:
            wlen = len(tail_win)
            pos2 = wlen - 24
            search_end = pos2
            while search_end > 0:
                pos1 = tail_win.rfind(anchor, 0, search_end)
                if pos1 < 0:
                    break
                period = pos2 - pos1
                if period > 240:
                    break
                if period >= 24 and wlen >= period * 3:
                    unit = tail_win[-period:]
                    if unit.strip() and tail_win[-period * 3:] == unit * 3:
                        return True
                search_end = pos1
    if n >= 320:
        tail_win = text[-640:]
        lines = [ln.strip() for ln in tail_win.splitlines() if len(ln.strip()) >= 24]
        if len(lines) >= 4:
            from collections import Counter as _LoopCounter
            _, cnt = _LoopCounter(lines).most_common(1)[0]
            if cnt >= 4:
                return True
    return False


_NETWORK_RETRY_DELAYS = (2.0, 5.0, 15.0)
# Лимиты провайдера (HTTP 429, особенно бесплатные модели) сбрасываются за минуту-две:
# ждём дольше и пробуем чаще, прежде чем объявить ИИ недоступным.
_RATE_LIMIT_RETRY_DELAYS = (5.0, 15.0, 30.0, 60.0, 90.0)
_TRANSIENT_HTTP_STATUSES = {429, 500, 502, 503}

# Пакетные лимиты этапов двойной проверки и арбитража.
VERIFY_EDIT_BATCH_SIZE = 40
ARBITER_BATCH_SIZE = 45

# Стартовый effort рассуждений по этапам при включённом fast_no_think.
# В быстром режиме UI обещает «Рассуждения: Отключены», поэтому все этапы,
# включая вычитку и арбитра, стартуют с первого disabled-профиля цепочки.
_STAGE_REASONING_EFFORT = {
    "ocr": "none",
    "headings": "none",
    "metadata": "none",
    "verify": "none",
    "proofread": "none",
    "arbiter": "none",
}


def _paragraph_item_text(item) -> str:
    """Извлекает текст абзаца из строки, объекта с ``text`` или кортежа (el, txt, info)."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        val = item.get("text")
        return str(val) if val is not None else ""
    if isinstance(item, (tuple, list)):
        if len(item) >= 2 and isinstance(item[1], str):
            return item[1]
        if item and isinstance(item[0], str):
            return item[0]
        return ""
    val = getattr(item, "text", None)
    return str(val) if val is not None else ""


def pack_paragraphs_by_budget(items, *, char_budget: int, max_paragraphs: int) -> list[list]:
    """Жадно упаковывает абзацы в батчи по бюджету символов и лимиту абзацев.

    Сохраняет исходный порядок, не создаёт пустых батчей; слишком длинный
    элемент образует отдельный батч и не обрезается.
    """
    try:
        budget = int(char_budget)
    except (TypeError, ValueError):
        budget = 0
    if budget <= 0:
        budget = 8000
    try:
        max_paras = int(max_paragraphs)
    except (TypeError, ValueError):
        max_paras = 0
    if max_paras <= 0:
        max_paras = 110

    batches: list[list] = []
    current: list = []
    current_chars = 0
    for item in items or []:
        text = _paragraph_item_text(item)
        t_len = len(text)
        if current and (
            len(current) >= max_paras
            or current_chars + 1 + t_len > budget
        ):
            batches.append(current)
            current = []
            current_chars = 0
        if current:
            current_chars += 1 + t_len
        else:
            current_chars = t_len
        current.append(item)
    if current:
        batches.append(current)
    return batches


def canonical_auto_dictionary_terms(names) -> list[str]:
    """Канонически сериализует автословарь: нормализация пробелов, дедуп, сортировка."""
    seen: set[str] = set()
    terms: list[str] = []
    for raw in names or []:
        term = " ".join(str(raw or "").split()).strip()
        if not term:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
    terms.sort(key=lambda s: (s.casefold(), s))
    return terms


def build_auto_dictionary_system_block(names, profile=None) -> str:
    """Стабильный system-блок автословаря книги (побайтово одинаковый на этап)."""
    terms = canonical_auto_dictionary_terms(names)
    if not terms:
        return ""
    return (profile or get_language_profile("ru")).dictionary_header + ", ".join(terms)


def _reasoning_profile_effort(prof: dict | None) -> str:
    """Возвращает effort профиля рассуждений (none/minimal/low/medium) либо ''."""
    if not isinstance(prof, dict):
        return ""
    ck = prof.get("call_kwargs") or {}
    if not isinstance(ck, dict):
        return ""
    eb = ck.get("extra_body") or {}
    if isinstance(eb, dict):
        reason = eb.get("reasoning")
        if isinstance(reason, dict) and reason.get("effort"):
            return str(reason.get("effort")).strip().lower()
    if ck.get("reasoning_effort"):
        return str(ck.get("reasoning_effort")).strip().lower()
    return ""


def _reasoning_profile_disables(prof: dict | None) -> bool:
    """True, если профиль явно отключает рассуждения на стороне провайдера."""
    if not isinstance(prof, dict):
        return False
    ck = prof.get("call_kwargs") or {}
    if not isinstance(ck, dict):
        return False
    eb = ck.get("extra_body") or {}
    if isinstance(eb, dict):
        reason = eb.get("reasoning")
        if isinstance(reason, dict):
            if reason.get("enabled") is False:
                return True
            if str(reason.get("effort") or "").strip().lower() == "none":
                return True
        google = eb.get("google")
        if isinstance(google, dict):
            tcfg = google.get("thinking_config")
            if isinstance(tcfg, dict) and tcfg.get("thinking_budget") in (0, "0"):
                return True
        ctk = eb.get("chat_template_kwargs")
        if isinstance(ctk, dict) and ctk.get("enable_thinking") is False:
            return True
    if str(ck.get("reasoning_effort") or "").strip().lower() == "none":
        return True
    return False


def _response_has_think_tag(text: str | None) -> bool:
    low = str(text or "").lower()
    return any(tag in low for tag in ("<think>", "<|thought|>", "<thought>"))


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    type_name = type(exc).__name__.lower()
    if "timeout" in type_name or "timedout" in type_name:
        return True
    low = str(exc or "").lower()
    return "timed out" in low or "timeout" in low


def _http_status_code(exc: BaseException) -> int | None:
    for obj in (
        exc,
        getattr(exc, "response", None),
        getattr(exc, "request", None),
        getattr(getattr(exc, "response", None), "request", None),
    ):
        if obj is None:
            continue
        for attr in ("status_code", "status", "code"):
            try:
                value = getattr(obj, attr, None)
            except Exception:
                continue
            if isinstance(value, int) and 100 <= value <= 599:
                return value
    return None


def _header_value(headers, name: str) -> str | None:
    if headers is None:
        return None
    try:
        value = headers.get(name)  # type: ignore[attr-defined]
        if value is not None:
            return str(value)
    except Exception:
        pass
    try:
        items = headers.items()  # type: ignore[attr-defined]
    except Exception:
        return None
    try:
        for key, value in items:
            if str(key).lower() == name.lower():
                return str(value)
    except Exception:
        return None
    return None


def retry_after_seconds(exc: BaseException, *, now: datetime | None = None) -> float | None:
    """Извлекает Retry-After (секунды или HTTP-date) из исключения либо его ответа."""
    headers = None
    for obj in (exc, getattr(exc, "response", None), getattr(exc, "request", None)):
        if obj is None:
            continue
        headers = getattr(obj, "headers", None)
        value = _header_value(headers, "Retry-After")
        if value:
            break
    else:
        value = None
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except Exception:
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return max(0.0, (parsed - current).total_seconds())


def is_transient_network_error(exc: BaseException) -> bool:
    """Временные сетевые/серверные ошибки, которые безопасно повторять."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if _http_status_code(exc) in _TRANSIENT_HTTP_STATUSES:
        return True
    type_name = type(exc).__name__.lower()
    module_name = type(exc).__module__.lower()
    markers = (
        "timeout", "timedout", "connecterror", "connectionerror", "networkerror",
        "readerror", "writeerror", "remoteprotocolerror", "servererror", "apiconnectionerror",
        "ratelimit", "rate_limit", "toomanyrequests",
    )
    return any(marker in type_name or marker in module_name for marker in markers)


def network_retry_delay(exc: BaseException, attempt_index: int) -> float:
    """Пауза перед повтором: Retry-After провайдера либо 2с -> 5с -> 15с."""
    retry_after = retry_after_seconds(exc)
    if retry_after is not None:
        return min(retry_after, 600.0)
    delays = _RATE_LIMIT_RETRY_DELAYS if _http_status_code(exc) == 429 else _NETWORK_RETRY_DELAYS
    idx = max(0, min(int(attempt_index or 0), len(delays) - 1))
    return float(delays[idx])


def network_retry_budget(exc: BaseException) -> int:
    """Сколько раз повторять запрос после этой временной ошибки (для 429 — больше)."""
    if _http_status_code(exc) == 429:
        return len(_RATE_LIMIT_RETRY_DELAYS)
    return len(_NETWORK_RETRY_DELAYS)


class FB2RepairEngineV2(core.FB2RepairEngine):
    """Надстройка над FB2RepairEngine: no-think, json_schema, устойчивый парсинг и учёт токенов/стоимости."""

    def __init__(self, *args, language_profile=None, usage_sink=None, ui_lang: str = "ru", **kwargs):
        super().__init__(*args, **kwargs)
        self._profile_override = language_profile
        self._book_language = ""
        self._language_profile = language_profile or get_language_profile("ru")
        self._ui_lang: str = "en" if str(ui_lang or "").strip().lower().startswith("en") else "ru"
        # Необязательный приёмник приростов расходов (журнал расходов); вызывается на каждый запрос к модели.
        self._usage_sink = usage_sink
        self._no_think_supported: bool = True
        self._no_think_mode: str = "both"  # id текущего профиля рассуждений (или legacy none)
        self._json_schema_supported: bool = True
        self._stream_usage_supported: bool = True
        self._active_base_url: str = ""
        self._active_provider_id: str = ""
        self._openrouter_provider_tag: str = ""
        self._openrouter_allow_fallbacks: bool = False
        self._exact_cost_usd: float | None = None
        self._accumulated_cost_usd: float | None = 0.0
        self._cost_requests_exact: int = 0
        self._cost_requests_catalog: int = 0
        self._usage_lock = threading.Lock()
        self._active_pricing: dict = aip.resolve_model_pricing("local", "", base_url="")
        self._usage_totals: dict = self._empty_usage_totals(self._active_pricing)
        # Рантайм ускорения: пул httpx, политика, адаптивный гейт и кэш профилей этапов.
        self._active_http_client = None
        self._request_gate: AdaptiveRequestGate | None = None
        # Общий регулятор запуска («умная очередь»): один на все книги, иначе None (гейт на книгу).
        self._shared_gate: rctl.RunRegulator | None = None
        self._runtime_policy = None
        self._effective_concurrency: int = 1
        self._reasoning_stage_cache: dict[tuple, int] = {}
        self._reasoning_stage_lock = threading.Lock()
        self._init_checkpoint_runtime()

    # -- Resume / чекпоинты v4 -------------------------------------------------

    def _ui_t(self, ru_text: str, en_text: str) -> str:
        return en_text if getattr(self, "_ui_lang", "ru") == "en" else ru_text

    def _init_checkpoint_runtime(self) -> None:
        """Сбрасывает внутреннее состояние Resume/чекпоинтов перед запуском."""
        self._checkpoint_runtime_active: bool = False
        self._progress_floor: float | None = None
        self._emitted_edit_keys: set = set()
        self._offline_edits: list[dict] = []
        self._offline_edit_keys: set = set()
        self._collect_offline_edits: bool = False
        self._resume_snapshot_restored: bool = False
        self._resume_usage_merged: bool = False
        self._prelim_stats_snapshot: dict | None = None
        self._resume_info: dict | None = None

    def _sync_progress_floor(self, frac: float) -> None:
        """Поднимает нижнюю границу прогресса, не позволяя проценту откатываться."""
        try:
            value = max(0.0, min(1.0, float(frac)))
        except (TypeError, ValueError):
            return
        floor = getattr(self, "_progress_floor", None)
        if floor is None or value > floor:
            self._progress_floor = value

    @staticmethod
    def _enabled_stages_for_run(
        *,
        fix_structure: bool,
        ai_ocr: bool,
        ai_headings: bool,
        ai_metadata: bool,
        ai_proofread: bool,
    ) -> list[str]:
        """Возвращает этапы, запланированные к выполнению в текущем прогоне."""
        stages = ["encoding"]
        if fix_structure:
            stages.append("structure")
        if ai_ocr:
            stages.append("ocr")
        if ai_headings:
            stages.append("headings")
        if ai_metadata:
            stages.append("metadata")
        if ai_proofread:
            stages.append("proofread")
        stages.append("save")
        return stages

    @staticmethod
    def _normalize_edit_records(value) -> list[dict]:
        """Приводит список правок (dict/EditItem) к списку словарей без ``type``."""
        if value is None:
            return []
        if isinstance(value, dict):
            items = [value]
        elif isinstance(value, (list, tuple)):
            items = list(value)
        else:
            return []
        out: list[dict] = []
        for item in items:
            if isinstance(item, dict):
                rec = dict(item)
            else:
                to_dict = getattr(item, "to_dict", None)
                if not callable(to_dict):
                    continue
                try:
                    rec = dict(to_dict())
                except Exception:
                    continue
            rec.pop("type", None)
            out.append(rec)
        return out

    @staticmethod
    def _edit_key_from_payload(payload: dict) -> tuple:
        """Стабильный ключ дедупликации правки: вид, абзац/позиция, до/после."""
        kind = str(payload.get("kind") or "")
        p_idx = payload.get("p_idx")
        if p_idx is not None:
            try:
                p_norm: object = int(p_idx)
            except (TypeError, ValueError):
                p_norm = str(p_idx)
            span_b = payload.get("span_before")
            span_a = payload.get("span_after")
            if span_b in (None, ""):
                span_b = payload.get("before") or ""
            if span_a in (None, ""):
                span_a = payload.get("after") or ""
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
            str(payload.get("chapter") or "")[:120],
            str(payload.get("before") or "")[:240],
            str(payload.get("after") or "")[:240],
            str(payload.get("search_text") or "")[:120],
        )

    def _remember_offline_edit(self, payload: dict) -> None:
        rec = {k: v for k, v in payload.items() if k != "type"}
        key = self._edit_key_from_payload(rec)
        keys = getattr(self, "_offline_edit_keys", None)
        if keys is None:
            self._offline_edit_keys = keys = set()
            self._offline_edits = []
        if key in keys:
            return
        keys.add(key)
        self._offline_edits.append(copy.deepcopy(rec))

    def _merge_offline_records_from_checkpoint(self, ckpt: dict | None) -> None:
        if not isinstance(ckpt, dict):
            return
        for rec in self._normalize_edit_records(ckpt.get("offline_edits")):
            self._remember_offline_edit(rec)

    def _load_offline_edits_from_checkpoint(self, ckpt: dict | None) -> None:
        self._offline_edits = []
        self._offline_edit_keys = set()
        self._merge_offline_records_from_checkpoint(ckpt)

    @staticmethod
    def _purge_source_checkpoints(
        path: Path,
        checkpoint_dir: Path | None = None,
        *,
        pipeline_mode: str | None = None,
    ) -> None:
        """Удаляет устаревшие чекпоинты того же исходника (например, после смены файла)."""
        try:
            from .checkpoints import _normalize_checkpoint_pipeline_mode

            base_dir = Path(checkpoint_dir) if checkpoint_dir is not None else get_checkpoints_dir()
            target = str(Path(path).resolve())
            for cp, data in list(_iter_checkpoint_payloads(base_dir)):
                if pipeline_mode is not None:
                    if _normalize_checkpoint_pipeline_mode(data.get("pipeline_mode")) != _normalize_checkpoint_pipeline_mode(pipeline_mode):
                        continue
                sp = str(data.get("source_path") or "").strip()
                if not sp:
                    continue
                try:
                    sp_resolved = str(Path(sp).resolve())
                except Exception:
                    continue
                if sp_resolved != target:
                    continue
                try:
                    if cp.is_file():
                        cp.unlink()
                except OSError:
                    pass
                try:
                    for side in cp.parent.glob(f"{cp.stem}.snapshot.*"):
                        try:
                            if side.is_file():
                                side.unlink()
                        except OSError:
                            pass
                except OSError:
                    pass
        except Exception:
            pass

    def _replay_offline_edits(self, records: list[dict] | None = None) -> None:
        for rec in (records if records is not None else self._offline_edits):
            if not isinstance(rec, dict):
                continue
            payload = dict(rec)
            payload.pop("type", None)
            payload["type"] = "edit"
            self._emit_event(payload)

    def _emit_event(self, payload: dict):
        """Перехватывает edit-события: дедупликация и накопление офлайн-правок."""
        if isinstance(payload, dict):
            try:
                if payload.get("type") == "edit":
                    key = self._edit_key_from_payload(payload)
                    emitted = getattr(self, "_emitted_edit_keys", None)
                    if emitted is None:
                        self._emitted_edit_keys = emitted = set()
                    if key in emitted:
                        return
                    emitted.add(key)
                    if getattr(self, "_collect_offline_edits", False):
                        self._remember_offline_edit(payload)
            except Exception:
                pass
        super()._emit_event(payload)

    def _progress(self, frac: float):
        """Гарантирует монотонный прогресс в рамках одного запуска движка."""
        try:
            value = max(0.0, min(1.0, float(frac)))
        except (TypeError, ValueError):
            return
        floor = getattr(self, "_progress_floor", None)
        if floor is not None and value < floor:
            value = floor
        self._progress_floor = value
        super()._progress(value)

    def _serialize_tree_with_binaries(self, tree) -> str:
        """Сериализует дерево в XML, временно возвращая вынесенные <binary>."""
        holders = list(getattr(self, "_bin_holders", []) or [])
        attached: list[tuple] = []
        for b, parent in holders:
            try:
                if b.getparent() is None:
                    parent.append(b)
                    attached.append((b, parent))
            except Exception:
                continue
        try:
            xml_text = etree.tostring(
                tree, encoding="utf-8", xml_declaration=True, pretty_print=True
            ).decode("utf-8")
        finally:
            for b, parent in attached:
                try:
                    if b.getparent() is parent:
                        parent.remove(b)
                except Exception:
                    pass
        xml_text = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', xml_text, count=1)
        if not xml_text.startswith("<?xml"):
            xml_text = '<?xml version="1.0" encoding="utf-8"?>\n' + xml_text
        return xml_text

    @staticmethod
    def _parse_snapshot_tree(xml_text: str | bytes | None):
        if not xml_text:
            return None
        try:
            raw = xml_text.encode("utf-8") if isinstance(xml_text, str) else bytes(xml_text)
            parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
            root = etree.parse(io.BytesIO(raw), parser).getroot()
            if root is None:
                return None
            return root.getroottree()
        except Exception:
            return None

    def _build_resume_info(self, ckpt: dict) -> dict:
        if not isinstance(ckpt, dict):
            return {}
        completed_stages = [str(s) for s in (ckpt.get("completed_stages") or []) if str(s)]
        try:
            done = max(0, int(ckpt.get("completed_batches") or 0))
        except (TypeError, ValueError):
            done = 0
        try:
            total = max(0, int(ckpt.get("total_batches") or 0))
        except (TypeError, ValueError):
            total = 0

        enabled_stages = [
            str(s) for s in (ckpt.get("enabled_stages") or []) if str(s)
        ]
        current_stage = str(ckpt.get("current_stage") or "").strip()
        if not current_stage and total > 0:
            current_stage = "proofread"
        try:
            stage_fraction = float(ckpt.get("stage_fraction") or 0.0)
        except (TypeError, ValueError):
            stage_fraction = 0.0
        if stage_fraction != stage_fraction:  # NaN
            stage_fraction = 0.0
        stage_fraction = max(0.0, min(1.0, stage_fraction))

        def _valid_pct(value) -> float | None:
            if value is None or isinstance(value, bool):
                return None
            try:
                pct = float(value)
            except (TypeError, ValueError):
                return None
            if pct != pct or pct < 0.0 or pct > 100.0:
                return None
            return pct

        pct_val = _valid_pct(ckpt.get("overall_pct"))
        if pct_val is None:
            pct_val = _valid_pct(ckpt.get("pct"))
        if pct_val is None:
            pct_val = compute_overall_progress(
                completed_stages,
                enabled_stages=enabled_stages or None,
                current_stage=current_stage or None,
                stage_fraction=stage_fraction,
                proofread_done=done,
                proofread_total=total,
            )
        usage = ckpt.get("usage") if isinstance(ckpt.get("usage"), dict) else {}
        if not usage and isinstance(ckpt.get("ai_usage"), dict):
            usage = ckpt.get("ai_usage") or {}
        offline_edits = self._normalize_edit_records(ckpt.get("offline_edits"))
        current_batch = None
        if total > 0 and done < total:
            current_batch = done + 1
        elif total > 0:
            current_batch = done
        try:
            chunk_index = int(ckpt.get("chunk_index") or done or 0)
        except (TypeError, ValueError):
            chunk_index = done
        return {
            "completed_stages": completed_stages,
            "enabled_stages": enabled_stages,
            "pct": round(float(pct_val), 1),
            "completed_batches": done,
            "total_batches": total,
            "current_batch": current_batch,
            "chunk_index": chunk_index,
            "offline_edits": copy.deepcopy(offline_edits),
            "edits": copy.deepcopy(offline_edits),
            "auto_dictionary": list(ckpt.get("auto_dictionary") or ckpt.get("book_proper_nouns") or []),
            "usage": copy.deepcopy(usage),
            "cost_usd": (
                usage.get("cost_usd")
                if usage.get("cost_usd") is not None
                else ckpt.get("cost_usd")
            ),
            "source_sha256": str(ckpt.get("source_sha256") or ""),
            "preprocess_fingerprint": str(
                ckpt.get("preprocess_fingerprint") or ckpt.get("settings_fingerprint") or ""
            ),
            "snapshot_path": str(ckpt.get("snapshot_path") or ""),
        }

    @staticmethod
    def _empty_usage_totals(pricing: dict | None = None, *, model: str = "", provider_id: str = "") -> dict:
        pr = pricing if isinstance(pricing, dict) else aip.resolve_model_pricing("local", "", base_url="")
        is_loc = bool(pr.get("is_local"))
        has_rates = pr.get("input_per_1m") is not None and pr.get("output_per_1m") is not None
        return {
            "provider_id": provider_id or ("local" if is_loc else "custom"),
            "model": model,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cached_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
            "estimated": False,
            "is_local": is_loc,
            "input_per_1m": pr.get("input_per_1m"),
            "output_per_1m": pr.get("output_per_1m"),
            "price_source": pr.get("price_source", "unknown"),
            "cost_source": "local" if is_loc else ("catalog" if has_rates else "estimate"),
            "cost_usd": 0.0 if is_loc else (0.0 if has_rates else None),
        }

    def reset_usage_tracking(self, pricing: dict | None = None, *, model: str = "", provider_id: str = "") -> None:
        pr = pricing if isinstance(pricing, dict) else aip.resolve_model_pricing(provider_id, model)
        with self._usage_lock:
            self._active_pricing = dict(pr)
            self._usage_totals = self._empty_usage_totals(pr, model=model, provider_id=provider_id)
            self._exact_cost_usd = None
            self._accumulated_cost_usd = self._usage_totals.get("cost_usd")
            self._cost_requests_exact = 0
            self._cost_requests_catalog = 0

    def get_usage_snapshot(self) -> dict:
        with self._usage_lock:
            return dict(self._usage_totals)

    def _merge_usage_snapshot(self, saved: dict | None) -> None:
        """Добавляет уже оплаченные токены и стоимость из чекпоинта к текущему учёту запуска."""
        if not isinstance(saved, dict):
            return
        with self._usage_lock:
            totals = self._usage_totals
            saved_pt = saved_ct = saved_cached = saved_reqs = 0
            for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "reasoning_tokens", "requests"):
                try:
                    inc = max(0, int(saved.get(key) or 0))
                except (TypeError, ValueError):
                    continue
                totals[key] = int(totals.get(key) or 0) + inc
                if key == "prompt_tokens":
                    saved_pt = inc
                elif key == "completion_tokens":
                    saved_ct = inc
                elif key == "cached_tokens":
                    saved_cached = inc
                elif key == "requests":
                    saved_reqs = inc
            totals["total_tokens"] = int(totals.get("prompt_tokens") or 0) + int(totals.get("completion_tokens") or 0)
            if saved.get("estimated"):
                totals["estimated"] = True

            raw_saved_cost = saved.get("cost_usd")
            saved_cost: float | None = None
            if isinstance(raw_saved_cost, (int, float)) and not isinstance(raw_saved_cost, bool):
                try:
                    val = float(raw_saved_cost)
                    if val >= 0.0:
                        saved_cost = val
                except (TypeError, ValueError):
                    saved_cost = None
            if saved_cost is None:
                saved_cost = aip.calculate_cost_usd(
                    saved_pt,
                    saved_ct,
                    self._active_pricing,
                    cached_tokens=saved_cached,
                )

            if saved_cost is not None:
                cur_acc = getattr(self, "_accumulated_cost_usd", None)
                if cur_acc is None:
                    prev_u = totals.get("cost_usd")
                    cur_acc = (
                        float(prev_u)
                        if isinstance(prev_u, (int, float)) and not isinstance(prev_u, bool)
                        else 0.0
                    )
                self._accumulated_cost_usd = float(cur_acc) + float(saved_cost)
                totals["cost_usd"] = round(self._accumulated_cost_usd, 6)
            else:
                totals["cost_usd"] = aip.calculate_cost_usd(
                    totals["prompt_tokens"],
                    totals["completion_tokens"],
                    self._active_pricing,
                    cached_tokens=int(totals.get("cached_tokens") or 0),
                )

            saved_src = str(saved.get("cost_source") or "").strip().lower()
            if saved_src == "api_billing":
                self._cost_requests_exact = int(getattr(self, "_cost_requests_exact", 0)) + max(1, saved_reqs)
                if saved_cost is not None:
                    self._exact_cost_usd = float(self._exact_cost_usd or 0.0) + float(saved_cost)
                totals["cost_source"] = "api_billing"
            elif totals.get("is_local"):
                totals["cost_source"] = "local"
            elif totals.get("cost_usd") is not None:
                self._cost_requests_catalog = int(getattr(self, "_cost_requests_catalog", 0)) + max(1, saved_reqs)
                totals["cost_source"] = "catalog"
            else:
                totals["cost_source"] = "estimate"
            snap = dict(totals)
        self._emit_event({"type": "usage", **snap})

    def _rate_wait_total(self, delay_sec: float, gate=None) -> float:
        """Сколько секунд реально ждать лимита: своя пауза либо общий backoff регулятора (что дольше)."""
        hint = 0.0
        if gate is not None:
            try:
                hint = float(gate.wait_hint() if hasattr(gate, "wait_hint") else gate.wait_time())
            except Exception:
                hint = 0.0
        return max(float(delay_sec or 0.0), hint)

    def _wait_network_retry(self, delay_sec: float, *, announce: float = 0.0) -> None:
        """Прерываемо ждёт между сетевыми повторами через stop_event движка.

        ``announce`` > 0 — ждём из-за лимита провайдера: UI получает ``rate_limit_wait`` с секундами
        до продолжения (по окончании ожидание снимается).
        """
        deadline = time.monotonic() + max(0.0, float(delay_sec or 0.0))
        stop_event = getattr(self, "stop_event", None) or getattr(self, "_stop_event", None)
        if announce > 0:
            self._emit_rate_wait(announce, "rate_limit")
        try:
            while True:
                self._check_stop()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                if stop_event is not None and hasattr(stop_event, "wait"):
                    if stop_event.wait(min(0.05, remaining)):
                        self._check_stop()
                else:
                    time.sleep(min(0.05, remaining))
        finally:
            if announce > 0:
                self._emit_rate_wait(0)

    @staticmethod
    def _extract_usage_counts(usage_obj) -> tuple[int, int, int, int]:
        if usage_obj is None:
            return 0, 0, 0, 0
        if isinstance(usage_obj, dict):
            pt = int(usage_obj.get("prompt_tokens") or 0)
            ct = int(usage_obj.get("completion_tokens") or 0)
            det = usage_obj.get("prompt_tokens_details") or {}
            cached = int((det.get("cached_tokens") if isinstance(det, dict) else 0) or usage_obj.get("cached_tokens") or 0)
            cdet = usage_obj.get("completion_tokens_details") or {}
            reasoning = int(
                (cdet.get("reasoning_tokens") if isinstance(cdet, dict) else 0)
                or usage_obj.get("reasoning_tokens")
                or 0
            )
            return pt, ct, cached, reasoning
        pt = int(getattr(usage_obj, "prompt_tokens", 0) or 0)
        ct = int(getattr(usage_obj, "completion_tokens", 0) or 0)
        det = getattr(usage_obj, "prompt_tokens_details", None)
        if isinstance(det, dict):
            cached = int(det.get("cached_tokens") or 0)
        elif det is not None:
            cached = int(getattr(det, "cached_tokens", 0) or 0)
        else:
            cached = int(getattr(usage_obj, "cached_tokens", 0) or 0)
        cdet = getattr(usage_obj, "completion_tokens_details", None)
        if isinstance(cdet, dict):
            reasoning = int(cdet.get("reasoning_tokens") or 0)
        elif cdet is not None:
            reasoning = int(getattr(cdet, "reasoning_tokens", 0) or 0)
        else:
            reasoning = int(getattr(usage_obj, "reasoning_tokens", 0) or 0)
        return pt, ct, cached, reasoning

    @staticmethod
    def _extract_usage_cost(usage_obj) -> float | None:
        """Извлекает точную стоимость запроса из ``usage.cost`` (OpenRouter), если она есть."""
        if usage_obj is None:
            return None
        if isinstance(usage_obj, dict):
            raw = usage_obj.get("cost")
        else:
            raw = getattr(usage_obj, "cost", None)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        if value < 0:
            return None
        return value

    def _record_usage(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        cached_tokens: int = 0,
        reasoning_tokens: int = 0,
        *,
        estimated: bool = False,
        stage_label: str = "",
        api_cost_usd: float | None = None,
    ) -> None:
        r_tok = max(0, int(reasoning_tokens or 0))
        pt_inc = max(0, int(prompt_tokens or 0))
        ct_inc = max(0, int(completion_tokens or 0))
        ca_inc = max(0, int(cached_tokens or 0))
        sink_event: dict | None = None
        sink = getattr(self, "_usage_sink", None)
        with self._usage_lock:
            u = self._usage_totals
            # Прирост именно этого запроса (не итог): после Resume итоги содержат токены чекпоинта.
            if api_cost_usd is not None:
                inc_cost: float | None = float(api_cost_usd)
            else:
                inc_cost = aip.calculate_cost_usd(
                    pt_inc,
                    ct_inc,
                    self._active_pricing,
                    cached_tokens=ca_inc,
                )
            if sink is not None:
                sink_event = {
                    "stage_label": stage_label,
                    "provider_id": str(u.get("provider_id") or ""),
                    "model": str(u.get("model") or ""),
                    "is_local": bool(u.get("is_local")),
                    "tokens_in": pt_inc,
                    "tokens_out": ct_inc,
                    "tokens_cached": ca_inc,
                    "reasoning_tokens": r_tok,
                    "cost_usd": inc_cost,
                    "cost_exact": api_cost_usd is not None,
                    "estimated": bool(estimated),
                }
            u["requests"] = int(u.get("requests", 0)) + 1
            u["prompt_tokens"] = int(u.get("prompt_tokens", 0)) + pt_inc
            u["completion_tokens"] = int(u.get("completion_tokens", 0)) + ct_inc
            u["cached_tokens"] = int(u.get("cached_tokens", 0)) + ca_inc
            u["reasoning_tokens"] = int(u.get("reasoning_tokens", 0)) + r_tok
            u["total_tokens"] = u["prompt_tokens"] + u["completion_tokens"]
            if estimated:
                u["estimated"] = True
            if inc_cost is not None:
                cur_acc = getattr(self, "_accumulated_cost_usd", None)
                if cur_acc is None:
                    prev_u = u.get("cost_usd")
                    cur_acc = (
                        float(prev_u)
                        if isinstance(prev_u, (int, float)) and not isinstance(prev_u, bool)
                        else 0.0
                    )
                self._accumulated_cost_usd = float(cur_acc) + float(inc_cost)
                u["cost_usd"] = round(self._accumulated_cost_usd, 6)
            if api_cost_usd is not None:
                self._exact_cost_usd = float(self._exact_cost_usd or 0.0) + float(api_cost_usd)
                self._cost_requests_exact = int(getattr(self, "_cost_requests_exact", 0)) + 1
                u["cost_source"] = "api_billing"
            else:
                if inc_cost is not None:
                    self._cost_requests_catalog = int(getattr(self, "_cost_requests_catalog", 0)) + 1
                if u.get("is_local"):
                    u["cost_source"] = "local"
                elif inc_cost is not None:
                    u["cost_source"] = "catalog"
                else:
                    u["cost_source"] = "estimate"
            snap = dict(u)
        if sink_event is not None:
            try:
                sink(sink_event)
            except Exception:
                pass  # учёт расходов не должен ронять обработку
        self._emit_event({"type": "usage", **snap})
        if r_tok > 0:
            prefix = f"[{stage_label}] " if stage_label else ""
            self.info(
                f"{prefix}Токены рассуждений: {r_tok}",
                detail=f"Всего токенов рассуждений по книге: {snap['reasoning_tokens']}",
            )

    def _log(self, level: str, msg: str, detail: str = ""):
        human_msg, tech_detail = common.humanize_log_message(level, msg, detail)
        human_msg = diagnostics.mask_secrets(human_msg)
        tech_detail = diagnostics.mask_secrets(tech_detail)
        try:
            log_fn = getattr(core.log, level, core.log.info)
            if level in ("error", "warning") and tech_detail and tech_detail != human_msg:
                log_fn(f"{human_msg} | {tech_detail}")
            else:
                log_fn(human_msg)
        except Exception:
            pass
        try:
            self._on_log(f"[{level.upper()}] {human_msg}")
        except Exception:
            pass
        self._emit_event({
            "type": "log_entry",
            "level": "warning" if level == "warning" else ("error" if level == "error" else "info"),
            "text": human_msg,
            "detail": tech_detail,
        })

    def info(self, msg, detail: str = ""):
        self._log("info", msg, detail=detail)

    def warn(self, msg, detail: str = ""):
        self._log("warning", msg, detail=detail)

    def error(self, msg, detail: str = ""):
        self._log("error", msg, detail=detail)

    def _resolve_stage_policy(
        self,
        model: str = "",
        *,
        base_url: str = "",
        provider_id: str = "",
        char_budget: int = 0,
        max_paragraphs: int = 0,
        batch_size: int = 0,
        ai_concurrency: int = 0,
        concurrency: int = 0,
    ):
        """Политика производительности по провайдеру с учётом пользовательских лимитов."""
        eff_url = str(base_url or self._active_base_url or "").strip()
        eff_pid = (
            str(provider_id or self._active_provider_id or "").strip().lower()
            or aip.infer_provider_from_url(eff_url)
        )
        custom_mp = 0
        try:
            mp = int(max_paragraphs or 0)
            bs = int(batch_size or 0)
            custom_mp = mp if mp > 0 else (bs if bs > 0 else 0)
        except (TypeError, ValueError):
            custom_mp = 0
        if custom_mp > 0:
            custom_mp = max(1, min(120, custom_mp))
        try:
            cb = int(char_budget or 0)
        except (TypeError, ValueError):
            cb = 0
        try:
            ac = int(ai_concurrency or 0)
            lc = int(concurrency or 0)
        except (TypeError, ValueError):
            ac = lc = 0
        explicit_conc = 0
        if ac > 0:
            explicit_conc = ac
        elif lc > 1:
            explicit_conc = lc
        return aip.resolve_provider_performance_policy(
            eff_pid,
            model,
            base_url=eff_url,
            custom_concurrency=explicit_conc if explicit_conc > 0 else None,
            custom_char_budget=cb if cb > 0 else None,
            custom_max_paragraphs=custom_mp if custom_mp > 0 else None,
        )

    def _configure_runtime(
        self,
        model: str = "",
        *,
        base_url: str = "",
        provider_id: str = "",
        char_budget: int = 0,
        max_paragraphs: int = 0,
        batch_size: int = 0,
        ai_concurrency: int = 0,
        concurrency: int = 0,
    ):
        """Настраивает политику и адаптивный гейт запросов на прогон/этап."""
        policy = self._resolve_stage_policy(
            model,
            base_url=base_url,
            provider_id=provider_id,
            char_budget=char_budget,
            max_paragraphs=max_paragraphs,
            batch_size=batch_size,
            ai_concurrency=ai_concurrency,
            concurrency=concurrency,
        )
        self._runtime_policy = policy
        shared = self._shared_gate
        if shared is not None:
            # Один регулятор на весь запуск: параллельность и паузы общие для всех книг.
            self._effective_concurrency = max(1, int(shared.worker_hint))
            self._request_gate = shared
            return policy
        self._effective_concurrency = max(
            1, min(int(policy.default_concurrency or 1), int(policy.hard_cap or 1))
        )
        stop_event = getattr(self, "stop_event", None) or getattr(self, "_stop_event", None)
        self._request_gate = AdaptiveRequestGate(
            initial_limit=self._effective_concurrency,
            hard_cap=policy.hard_cap,
            stop_event=stop_event,
            retry_delays=_RATE_LIMIT_RETRY_DELAYS,
        )
        return policy

    def attach_run_regulator(self, regulator: "rctl.RunRegulator | None") -> None:
        """Подключает общий регулятор запуска (вызывать до ``process_file``)."""
        self._shared_gate = regulator
        if regulator is not None:
            self._request_gate = regulator
            self._effective_concurrency = max(1, int(regulator.worker_hint))

    def _mark_proofread_interrupted(self, ai_proofread: bool) -> None:
        """Вычитка не дошла до конца: этап — «частично»/«пропущен», а не «активный»; чекпоинт сохраняется."""
        if not ai_proofread:
            return
        self._proofread_incomplete = True
        ok = int(getattr(self, "_proofread_ok_batches", 0) or 0)
        self._emit_event({
            "type": "stage", "stage_id": "proofread",
            "state": "partial" if ok > 0 else "skipped",
        })

    def _emit_rate_wait(self, wait_sec: float, kind: str = "rate_limit") -> None:
        """Сообщает UI об ожидании лимита: вместо «замороженного» процента — секунды до продолжения.

        ``wait_sec == 0`` снимает ожидание. Поле ``until_ts`` — абсолютное время (epoch, секунды).
        """
        sec = max(0.0, float(wait_sec or 0.0))
        gate = self._request_gate
        ev = {
            "type": "rate_limit_wait",
            "wait_sec": round(sec, 1),
            "until_ts": (time.time() + sec) if sec > 0 else 0,
            "kind": kind if sec > 0 else "",
        }
        if gate is not None:
            ev["limit"] = gate.limit
        self._emit_event(ev)

    def _acquire_request_slot(self, gate: AdaptiveRequestGate) -> None:
        """Берёт слот общего регулятора; при исчерпанной квоте не ждёт, а останавливает ИИ-этап."""
        self._raise_if_quota_exhausted(gate)
        hint = gate.wait_hint() if hasattr(gate, "wait_hint") else gate.wait_time()
        announced = hint >= 2.0
        if announced:
            kind = gate.wait_kind() if hasattr(gate, "wait_kind") else "rate_limit"
            self._emit_rate_wait(hint, kind or "rate_limit")
        try:
            ok = gate.acquire(timeout=None)
        finally:
            if announced:
                self._emit_rate_wait(0)
        if not ok:
            self._raise_if_quota_exhausted(gate)
            self._check_stop()
            raise core.StopRequested()

    def _emit_quota_degraded(self, exc: "core.QuotaExhausted") -> None:
        """Событие ``ai_degraded`` для суточного лимита/нехватки кредитов (с понятным текстом и временем сброса)."""
        kind = str(getattr(exc, "kind", "") or "daily")
        reset_in = getattr(exc, "reset_in", None)
        code = "ai_degraded_credits" if kind == rctl.KIND_CREDITS else "ai_degraded_quota"
        self._quota_info = {
            "kind": kind,
            "reset_in": reset_in,
            "reset_at_ts": (time.time() + float(reset_in)) if reset_in is not None else None,
        }
        self._emit_event({
            "type": "ai_degraded",
            "reason": "quota",
            "code": code,
            "quota_kind": kind,
            "reset_in": reset_in,
            "reset_at_ts": (time.time() + float(reset_in)) if reset_in is not None else None,
            "message": msg_catalog.full_text(code, lang=self._ui_lang),
            "detail": diagnostics.mask_secrets(str(exc)),
        })

    def _raise_if_quota_exhausted(self, gate) -> None:
        info = getattr(gate, "exhausted", None)
        if info:
            self._ai_failure_kind = "quota"
            raise core.QuotaExhausted(
                str(info.get("message") or "quota exhausted"),
                kind=str(info.get("kind") or "daily"),
                reset_in=info.get("reset_in"),
            )

    def _report_gate_rate_limit(self, gate, exc: BaseException) -> None:
        """Передаёт регулятору 429/402 с классификацией (минутный/суточный/кредиты) и заголовками."""
        if gate is None:
            return
        info = rctl.classify_rate_limit(exc)
        if isinstance(gate, rctl.RunRegulator) and info is not None:
            gate.report_rate_limit(
                retry_after=info.retry_after if info.retry_after is not None else info.reset_in,
                kind=info.kind,
                headers=None,
                message=info.message,
            )
        elif _http_status_code(exc) == 429:
            gate.report_rate_limit(retry_after=retry_after_seconds(exc))

    def _quota_from_exception(self, exc: BaseException, gate=None) -> "core.QuotaExhausted | None":
        """Если ответ — суточный лимит/нехватка кредитов, возвращает исключение для остановки ИИ."""
        if isinstance(exc, core.QuotaExhausted):
            self._ai_failure_kind = "quota"
            return exc
        info = rctl.classify_rate_limit(exc)
        if info is None or not info.exhausting:
            return None
        self._ai_failure_kind = "quota"
        reset = info.wait_hint
        if reset is None and info.kind == rctl.KIND_DAILY:
            reset = rctl.seconds_until_daily_reset()
        if gate is not None and isinstance(gate, rctl.RunRegulator) and not gate.exhausted:
            gate.report_rate_limit(
                retry_after=info.retry_after if info.retry_after is not None else info.reset_in,
                kind=info.kind,
                message=info.message,
            )
        return core.QuotaExhausted(info.message or str(exc), kind=info.kind, reset_in=reset)

    def _note_transient_ai_error(self, exc: BaseException) -> None:
        """Запоминает последнюю временную ошибку ИИ: 429 отличаем от обрыва связи."""
        if _http_status_code(exc) == 429:
            self._ai_failure_kind = "rate_limit"
            self._rate_limit_hits = int(getattr(self, "_rate_limit_hits", 0) or 0) + 1
        else:
            self._ai_failure_kind = "offline"

    def _ensure_request_gate(self, base_url: str, provider_id: str, model: str):
        """Лениво создаёт гейт, если _ask_llm вызван вне полного прогона."""
        if self._request_gate is not None:
            return self._request_gate
        if self._shared_gate is not None:
            self._request_gate = self._shared_gate
            return self._request_gate
        policy = self._resolve_stage_policy(
            model,
            base_url=base_url,
            provider_id=provider_id,
        )
        self._runtime_policy = policy
        self._effective_concurrency = max(
            1, min(int(policy.default_concurrency or 1), int(policy.hard_cap or 1))
        )
        stop_event = getattr(self, "stop_event", None) or getattr(self, "_stop_event", None)
        self._request_gate = AdaptiveRequestGate(
            initial_limit=self._effective_concurrency,
            hard_cap=policy.hard_cap,
            stop_event=stop_event,
            retry_delays=_RATE_LIMIT_RETRY_DELAYS,
        )
        return self._request_gate

    def _close_active_http_client(self) -> None:
        http_client = self._active_http_client
        self._active_http_client = None
        if http_client is not None:
            try:
                http_client.close()
            except Exception:
                pass

    def close(self) -> None:
        """Закрывает общий пул HTTP-соединений движка."""
        self._close_active_http_client()

    def make_client(self, base_url: str, api_key: str = "", timeout: float = 120.0, provider_id: str = ""):
        pid = str(provider_id or "").strip().lower() or aip.infer_provider_from_url(base_url)
        url = aip.normalize_provider_url(pid, base_url)
        key = (api_key or "").strip() or "not-needed"
        headers = aip.extra_headers_for_provider(pid, url)
        timeout_val = float(timeout or 120.0)
        http_client = create_pooled_httpx_client(
            read_timeout=timeout_val,
            connect_timeout=min(10.0, timeout_val),
        )
        kwargs = {
            "base_url": url,
            "api_key": key,
            "timeout": timeout,
            "max_retries": 0,
            "http_client": http_client,
        }
        if headers:
            kwargs["default_headers"] = headers
        self._active_base_url = url
        self._active_provider_id = pid
        self._close_active_http_client()
        self._active_http_client = http_client
        try:
            return core.OpenAI(**kwargs)
        except Exception:
            self._close_active_http_client()
            raise

    def _ask_llm(
        self,
        client,
        model: str,
        system: str,
        user: str,
        stage_label: str = "",
        *,
        no_think: bool = False,
        stage_effort: str | None = None,
        json_schema: dict | None = None,
        temperature: float = 0.1,
        max_attempts: int = 3,
        max_tokens: int | None = None,
        detect_loops: bool = True,
        wall_timeout: float | None = None,
    ) -> dict | None:
        """Запрос к модели со стримингом, адаптивным reasoning-профилем, json_schema и защитой от обрезания."""
        client_url_raw = str(getattr(client, "base_url", "") or "").strip()
        active_url = str(getattr(self, "_active_base_url", "") or "").strip()
        eff_base_url = client_url_raw or active_url
        if client_url_raw and active_url and client_url_raw.rstrip("/").lower() != active_url.rstrip("/").lower():
            eff_pid = aip.infer_provider_from_url(client_url_raw)
        else:
            eff_pid = str(getattr(self, "_active_provider_id", "") or "").strip() or aip.infer_provider_from_url(eff_base_url)
        is_openrouter = (
            eff_pid == "openrouter" or aip.detect_reasoning_provider_kind(eff_base_url, eff_pid) == "openrouter"
        )

        chain = aip.build_reasoning_fallback_chain(
            eff_base_url, model, fast_no_think=bool(no_think), provider_id=eff_pid
        )
        # Быстрый режим всегда стартует с первого disabled-профиля цепочки.
        stage_key = "base"
        initial_idx = 0
        cache_key = (
            str(eff_base_url or "").strip().rstrip("/").lower(),
            str(model or "").strip().lower(),
            bool(no_think),
            stage_key,
        )
        if not getattr(self, "_no_think_supported", True) and no_think:
            prof_idx = len(chain) - 1
        else:
            with self._reasoning_stage_lock:
                if cache_key in self._reasoning_stage_cache:
                    cached_idx = int(self._reasoning_stage_cache[cache_key])
                elif stage_key == "base":
                    cached_idx = int(
                        aip.get_cached_reasoning_profile_idx(eff_base_url, model, bool(no_think))
                    )
                else:
                    cached_idx = initial_idx
            prof_idx = max(initial_idx, min(max(0, cached_idx), len(chain) - 1))

        def _remember_profile(idx: int) -> None:
            with self._reasoning_stage_lock:
                self._reasoning_stage_cache[cache_key] = int(idx)
            if stage_key == "base":
                aip.set_cached_reasoning_profile_idx(eff_base_url, model, bool(no_think), int(idx))

        gate = self._ensure_request_gate(eff_base_url, eff_pid, model)

        if not no_think:
            base_mt = int(max_tokens) if (max_tokens is not None and int(max_tokens) > 0) else 2048
            cur_max_tokens: int | None = max(2048, min(4096, base_mt))
        else:
            base_mt = int(max_tokens) if (max_tokens is not None and int(max_tokens) > 0) else 0
            cached_mt = int(aip.get_cached_forced_max_tokens(eff_base_url, model) or 0)
            combined_mt = max(base_mt, cached_mt)
            # В fast-режиме не занижаем max_tokens: JSON-ответ не должен обрезаться.
            cur_max_tokens = aip.ensure_fast_max_tokens(combined_mt if combined_mt > 0 else None)

        use_schema = bool(json_schema is not None and getattr(self, "_json_schema_supported", True))
        # Ожидаемый ключ списка из схемы: голый массив/одиночный элемент не должен терять правки.
        _array_keys = [
            k for k, v in ((json_schema or {}).get("properties") or {}).items()
            if isinstance(v, dict) and v.get("type") == "array"
        ]
        _expected_array_key = _array_keys[0] if len(_array_keys) == 1 else None
        schema_kwargs = (
            {
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "fb2_studio_response", "strict": True, "schema": json_schema},
                }
            }
            if use_schema
            else {}
        )

        def _build_messages_for_profile(prof: dict) -> list[dict]:
            sys_txt = str(system or "")
            suf = str(prof.get("append_system_suffix") or "").strip()
            if suf and not sys_txt.rstrip().endswith(suf):
                sys_txt = f"{sys_txt.rstrip()}\n{suf}" if sys_txt.strip() else suf
            return [
                {"role": "system", "content": sys_txt},
                {"role": "user", "content": user},
            ]

        last_retry_ev: dict | None = None
        reasoning_ignored_seen: set[int] = set()
        reasoning_exhausted_warned = False

        def _current_profile() -> dict:
            return chain[max(0, min(int(prof_idx), len(chain) - 1))]

        def _emit_retry(
            reason_code: str,
            *,
            attempt: int,
            max_attempts: int,
            detail: str,
            http_status: int | None = None,
            finish_reason: str | None = None,
            extra: dict | None = None,
        ) -> dict:
            nonlocal last_retry_ev
            prof_now = _current_profile()
            ev = {
                "type": "ai_phase",
                "phase": "retry",
                "stage": stage_label,
                "attempt": int(attempt),
                "max_attempts": int(max_attempts),
                "detail": detail,
                "reason_code": str(reason_code or ""),
                "http_status": http_status,
                "finish_reason": finish_reason,
                "provider_tag": str(getattr(self, "_openrouter_provider_tag", "") or ""),
                "reasoning_profile": str(prof_now.get("id", "") or ""),
            }
            if extra:
                ev.update(extra)
            last_retry_ev = ev
            self._emit_event(ev)
            return ev

        def _should_switch_profile_for_reasoning() -> bool:
            idx = max(0, min(int(prof_idx), len(chain) - 1))
            return (
                _reasoning_profile_disables(chain[idx])
                and idx < len(chain) - 1
                and idx not in reasoning_ignored_seen
            )

        def _create_with_fallback(stream_flag: bool, cur_temp: float):
            nonlocal prof_idx, schema_kwargs
            network_retries = 0
            max_tries = max(len(chain) + 4 + len(_RATE_LIMIT_RETRY_DELAYS), 10)
            for _ in range(max_tries):
                prof = chain[min(prof_idx, len(chain) - 1)]
                call_kw = {
                    "model": model,
                    "temperature": float(cur_temp),
                    "messages": _build_messages_for_profile(prof),
                }
                if stream_flag:
                    call_kw["stream"] = True
                    if getattr(self, "_stream_usage_supported", True):
                        call_kw["stream_options"] = {"include_usage": True}
                if cur_max_tokens is not None and int(cur_max_tokens) > 0:
                    mt_val = int(cur_max_tokens)
                    if no_think:
                        mt_val = aip.ensure_fast_max_tokens(mt_val)
                    call_kw["max_tokens"] = mt_val
                prof_kw = prof.get("call_kwargs")
                if isinstance(prof_kw, dict) and prof_kw:
                    for k_p, v_p in prof_kw.items():
                        call_kw[k_p] = copy.deepcopy(v_p)
                if is_openrouter and self._openrouter_provider_tag:
                    extra_body = call_kw.get("extra_body")
                    body_dict = dict(extra_body) if isinstance(extra_body, dict) else {}
                    call_kw["extra_body"] = aip.apply_openrouter_provider_payload(
                        body_dict,
                        self._openrouter_provider_tag,
                        self._openrouter_allow_fallbacks,
                    )
                if schema_kwargs:
                    call_kw.update(schema_kwargs)
                gate_acquired = False
                if gate is not None:
                    self._acquire_request_slot(gate)
                    gate_acquired = True
                try:
                    try:
                        resp_obj = client.chat.completions.create(**call_kw)
                    except Exception as exc_gate:
                        if gate is not None and _http_status_code(exc_gate) in (429, 402):
                            self._report_gate_rate_limit(gate, exc_gate)
                        raise
                    finally:
                        if gate_acquired:
                            gate.release()
                    if gate is not None:
                        gate.report_success()
                        if isinstance(gate, rctl.RunRegulator):
                            gate.report_headers(
                                getattr(getattr(resp_obj, "response", None), "headers", None)
                            )
                    _remember_profile(prof_idx)
                    self._no_think_mode = prof.get("id", "none")
                    return resp_obj
                except Exception as exc:
                    kind, msg = core.classify_api_error(exc)
                    if kind == "auth":
                        raise core.AuthFailed(msg) from exc
                    quota_exc = self._quota_from_exception(exc, gate)
                    if quota_exc is not None:
                        raise quota_exc from exc
                    if is_transient_network_error(exc):
                        self._note_transient_ai_error(exc)
                        if network_retries >= network_retry_budget(exc):
                            raise core.ServerUnavailable(str(exc)) from exc
                        delay_sec = network_retry_delay(exc, network_retries)
                        status_code = _http_status_code(exc)
                        network_retries += 1
                        is_rate = status_code == 429
                        is_timeout = _is_timeout_error(exc)
                        if is_rate:
                            detail_txt = (
                                f"Лимит запросов провайдера (HTTP 429) — пауза {delay_sec:g} с"
                                + (f", параллельность {gate.limit}" if gate is not None else "")
                                + "…"
                            )
                        elif is_timeout:
                            detail_txt = (
                                f"Таймаут ответа ИИ — повтор через {delay_sec:g} с…"
                            )
                        else:
                            detail_txt = (
                                "Временная ошибка сети"
                                + (f" (HTTP {status_code})" if status_code else "")
                                + f" — повтор через {delay_sec:g} с…"
                            )
                        retry_extra = {}
                        if is_rate:
                            retry_extra["delay"] = delay_sec
                            if gate is not None:
                                retry_extra["limit"] = gate.limit
                        wait_total = self._rate_wait_total(delay_sec, gate) if is_rate else 0.0
                        if wait_total > 0:
                            retry_extra.update(
                                rate_limit_wait=True,
                                wait_sec=round(wait_total, 1),
                                until_ts=time.time() + wait_total,
                            )
                        _emit_retry(
                            "timeout" if is_timeout else "http_error",
                            attempt=network_retries,
                            max_attempts=network_retry_budget(exc) + 1,
                            detail=detail_txt,
                            http_status=status_code,
                            extra=retry_extra,
                        )
                        self.warn(
                            "Временный сбой связи с ИИ — повторяю запрос",
                            detail=f"{stage_label}: {type(exc).__name__}, HTTP {status_code or '-'}, пауза {delay_sec:g} с",
                        )
                        self._wait_network_retry(delay_sec, announce=wait_total if is_rate else 0.0)
                        continue
                    if kind == "connection":
                        raise core.ServerUnavailable(str(exc)) from exc
                    err_l = str(exc).lower()
                    status_code = getattr(exc, "status_code", None) or getattr(
                        getattr(exc, "response", None), "status_code", None
                    )
                    is_bad_req = (
                        status_code in (400, 422)
                        or isinstance(exc, TypeError)
                        or any(
                            tok in err_l
                            for tok in (
                                "400", "422", "bad request", "unrecognized",
                                "unknown", "unexpected", "unsupported", "invalid", "not permitted",
                            )
                        )
                    )
                    mentions_schema = any(
                        tok in err_l for tok in ("response_format", "json_schema", "structured")
                    )
                    mentions_reasoning = any(
                        tok in err_l
                        for tok in (
                            "reasoning", "reasoning_effort", "chat_template_kwargs",
                            "enable_thinking", "thinking_config", "thinking_budget",
                            "exclude", "effort", "extra_body", "thinking",
                        )
                    )
                    dropped = False
                    if (
                        stream_flag
                        and getattr(self, "_stream_usage_supported", True)
                        and (
                            (isinstance(exc, TypeError) and "stream_options" in err_l)
                            or any(tok in err_l for tok in ("stream_options", "include_usage"))
                            or ("extra inputs are not permitted" in err_l and prof_idx >= (len(chain) - 1))
                        )
                    ):
                        self._stream_usage_supported = False
                        dropped = True
                    if (
                        not dropped
                        and schema_kwargs
                        and (
                            (isinstance(exc, TypeError) and ("response_format" in err_l or not mentions_reasoning))
                            or (mentions_schema and not mentions_reasoning)
                        )
                    ):
                        self._json_schema_supported = False
                        schema_kwargs = {}
                        dropped = True
                    if (
                        not dropped
                        and prof_idx < (len(chain) - 1)
                        and (is_bad_req or mentions_reasoning)
                    ):
                        prev_id = prof.get("id", "")
                        prof_idx += 1
                        next_prof = chain[prof_idx]
                        next_id = next_prof.get("id", "")
                        _remember_profile(prof_idx)
                        self._no_think_mode = next_id
                        if next_id == "none" and no_think:
                            self._no_think_supported = False
                        self.warn(
                            f"Модель не приняла параметр рассуждений ({prev_id}) — пробую {next_id}",
                            detail=f"{stage_label}: {type(exc).__name__}: {exc}",
                        )
                        dropped = True
                    if (
                        not dropped
                        and schema_kwargs
                        and is_bad_req
                        and prof_idx >= (len(chain) - 1)
                    ):
                        self._json_schema_supported = False
                        schema_kwargs = {}
                        dropped = True
                    if dropped:
                        network_retries = 0
                        continue
                    raise
            raise RuntimeError("Не удалось выполнить запрос к ИИ")

        client_timeout = getattr(client, "timeout", 120.0)
        try:
            timeout_s = float(getattr(client_timeout, "read", client_timeout) or 120.0)
        except Exception:
            timeout_s = 120.0
        wall_limit = (
            float(wall_timeout)
            if wall_timeout is not None
            else (min(max(75.0, timeout_s), 180.0) if no_think else max(150.0, timeout_s * 1.5))
        )
        est_prompt_tokens = max(1, (len(system or "") + len(user or "")) // 4)

        attempts_n = max(1, int(max_attempts or 3))
        cur_temp = float(temperature)
        attempt_idx = 0
        trunc_boosts = 0
        transport_retries = 0
        while attempt_idx < attempts_n:
            attempt = attempt_idx + 1
            self._check_stop()
            hard_tok_limit = (
                (int(cur_max_tokens) + 160)
                if (cur_max_tokens is not None and int(cur_max_tokens) > 0)
                else None
            )
            resp = None
            finish_reason = None
            try:
                t0 = time.perf_counter()
                t_first_tok: float | None = None
                chunks_n = 0
                usage_prompt = 0
                usage_tokens = 0
                usage_cached = 0
                usage_reasoning = 0
                usage_cost: float | None = None
                content_parts: list[str] = []
                reason_parts: list[str] = []
                last_emit = 0.0
                thinking = False
                in_think_tag = False

                if last_retry_ev is None:
                    # Generic prefill отправляем только для первого запроса;
                    # на повторе сохраняем подробную причину фазы retry до первого токена.
                    self._emit_event({
                        "type": "ai_phase",
                        "phase": "prefill",
                        "stage": stage_label,
                        "attempt": attempt,
                        "max_attempts": attempts_n,
                        "detail": "Отправляю фрагмент в ИИ…",
                    })

                try:
                    resp = _create_with_fallback(True, cur_temp)
                except (core.StopRequested, core.AuthFailed, core.ServerUnavailable):
                    raise
                except Exception:
                    resp = _create_with_fallback(False, cur_temp)

                prof_now = _current_profile()
                prof_id_now = str(prof_now.get("id", "") or "")
                prof_disables = _reasoning_profile_disables(prof_now)

                if hasattr(resp, "choices"):
                    content = ""
                    msg_reason = None
                    if getattr(resp, "choices", None):
                        ch_ns = resp.choices[0]
                        msg_ns = getattr(ch_ns, "message", None)
                        content = (getattr(msg_ns, "content", None) if msg_ns is not None else None) or ""
                        msg_reason = (
                            getattr(msg_ns, "reasoning_content", None)
                            or getattr(msg_ns, "reasoning", None)
                            if msg_ns is not None
                            else None
                        )
                        finish_reason = getattr(ch_ns, "finish_reason", None)
                    u_p, u_c, u_cached, u_reason = self._extract_usage_counts(getattr(resp, "usage", None))
                    api_cost = self._extract_usage_cost(getattr(resp, "usage", None))
                    dt = max(time.perf_counter() - t0, 0.001)
                    tok_est = u_c or (max(1, len(content) // 4) if content else 0)
                    if tok_est:
                        self._emit_event({
                            "type": "stream",
                            "phase": "generating",
                            "tokens": tok_est,
                            "tok_per_sec": round(tok_est / dt, 1),
                            "elapsed": round(dt, 1),
                            "thinking": False,
                            "stage": stage_label,
                        })
                    self._record_usage(
                        u_p or est_prompt_tokens,
                        tok_est,
                        u_cached,
                        u_reason,
                        estimated=(u_p == 0 or u_c == 0),
                        stage_label=stage_label,
                        api_cost_usd=api_cost,
                    )
                    if prof_disables and (msg_reason or u_reason > 0 or _response_has_think_tag(content)):
                        if _should_switch_profile_for_reasoning():
                            raise _ReasoningIgnoredError(
                                f"Ответ содержит рассуждения при отключённом профиле {prof_id_now}"
                            )
                        if not reasoning_exhausted_warned:
                            reasoning_exhausted_warned = True
                            self.warn(
                                "Провайдер игнорирует отключение рассуждений — цепочка профилей исчерпана",
                                detail=f"{stage_label}: профиль {prof_id_now}, finish_reason={finish_reason}, reasoning_tokens={u_reason}",
                            )
                    if prof_disables and not content and finish_reason != "length":
                        self.warn(
                            "Пустой ответ ИИ при отключённых рассуждениях",
                            detail=(
                                f"{stage_label}: профиль {prof_id_now}, finish_reason={finish_reason}, "
                                f"max_tokens={cur_max_tokens}, reasoning_tokens={u_reason}"
                            ),
                        )
                    if finish_reason == "length" and (cur_max_tokens is None or int(cur_max_tokens) < 4096) and trunc_boosts < 2:
                        raise _LLMLengthTruncatedError("Ответ модели обрезан по лимиту длины (finish_reason=length)")
                    try:
                        return common.repair_and_parse_json(content, array_key=_expected_array_key)
                    except (json.JSONDecodeError, ValueError) as exc_p:
                        if finish_reason == "length":
                            raise _LLMLengthTruncatedError("Ответ модели обрезан по лимиту длины") from exc_p
                        raise

                for chunk in resp:
                    self._check_stop()
                    u_obj = getattr(chunk, "usage", None)
                    if u_obj is None and isinstance(chunk, dict):
                        u_obj = chunk.get("usage")
                    if u_obj is not None:
                        u_p, u_c, u_cached, u_reason = self._extract_usage_counts(u_obj)
                        if u_p > 0:
                            usage_prompt = u_p
                        if u_c > 0:
                            usage_tokens = u_c
                        if u_cached > 0:
                            usage_cached = u_cached
                        if u_reason > 0:
                            usage_reasoning = u_reason
                        u_cost = self._extract_usage_cost(u_obj)
                        if u_cost is not None:
                            usage_cost = u_cost

                    choices = getattr(chunk, "choices", None)
                    if choices is None and isinstance(chunk, dict):
                        choices = chunk.get("choices")
                    if not choices:
                        continue
                    ch0 = choices[0]
                    fr = ch0.get("finish_reason") if isinstance(ch0, dict) else getattr(ch0, "finish_reason", None)
                    if fr:
                        finish_reason = fr
                    delta = getattr(ch0, "delta", None)
                    if delta is None and isinstance(ch0, dict):
                        delta = ch0.get("delta")
                    if delta is None:
                        continue

                    if isinstance(delta, dict):
                        rc = delta.get("reasoning_content") or delta.get("reasoning")
                        cc = delta.get("content")
                    else:
                        rc = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                        cc = getattr(delta, "content", None)
                    if prof_disables and (
                        rc or (cc and _response_has_think_tag(cc))
                    ):
                        if _should_switch_profile_for_reasoning():
                            raise _ReasoningIgnoredError(
                                f"Поток содержит рассуждения при отключённом профиле {prof_id_now}"
                            )
                        if not reasoning_exhausted_warned:
                            reasoning_exhausted_warned = True
                            self.warn(
                                "Провайдер игнорирует отключение рассуждений — цепочка профилей исчерпана",
                                detail=f"{stage_label}: профиль {prof_id_now}, finish_reason={finish_reason}",
                            )
                    if rc:
                        if t_first_tok is None:
                            t_first_tok = time.perf_counter()
                        chunks_n += 1
                        reason_parts.append(str(rc))
                        thinking = True
                    if cc:
                        if t_first_tok is None:
                            t_first_tok = time.perf_counter()
                        chunks_n += 1
                        content_parts.append(cc)
                        c_low = cc.lower()
                        if any(tag in c_low for tag in ("<think>", "<|thought|>", "<thought>")):
                            in_think_tag = True
                        if any(tag in c_low for tag in ("</think>", "</|thought|>", "</thought>", "<|end_of_thought|>")):
                            in_think_tag = False
                        thinking = in_think_tag
                    if rc or cc:
                        # Первый токен успешно вышел из фазы retry.
                        last_retry_ev = None

                    now = time.perf_counter()
                    toks_cur = usage_tokens or chunks_n
                    if hard_tok_limit is not None and toks_cur > hard_tok_limit:
                        if (thinking or reason_parts) and (cur_max_tokens is None or int(cur_max_tokens) < 4096):
                            raise _LLMLengthTruncatedError(
                                f"Модель ушла в рассуждения и превысила лимит токенов ({toks_cur})"
                            )
                        raise _LLMRunawayError(f"Превышен лимит токенов ответа ({toks_cur})")
                    if (now - t0) > wall_limit:
                        raise _LLMRunawayError(f"Превышено время ответа потока ({int(now - t0)} с)")
                    if detect_loops and chunks_n >= 16 and chunks_n % 12 == 0:
                        if _has_repetition_loop("".join(content_parts[-72:])) or (
                            reason_parts and _has_repetition_loop("".join(reason_parts[-72:]))
                        ):
                            raise _LLMRunawayError("Обнаружено зацикливание генерации")

                    if chunks_n and (now - last_emit) >= 0.15:
                        last_emit = now
                        dt = max(now - t0, 0.001)
                        gen_dt = (
                            max(now - t_first_tok, 0.05)
                            if (t_first_tok is not None and chunks_n >= 2)
                            else max(dt, 0.05)
                        )
                        self._emit_event({
                            "type": "stream",
                            "phase": "thinking" if thinking else "generating",
                            "tokens": toks_cur,
                            "tok_per_sec": round(toks_cur / gen_dt, 1),
                            "elapsed": round(dt, 1),
                            "thinking": thinking,
                            "stage": stage_label,
                        })

                full_content = "".join(content_parts)
                full_reason = "".join(reason_parts)
                now = time.perf_counter()
                dt = max(now - t0, 0.001)
                gen_dt = (
                    max(now - t_first_tok, 0.05)
                    if (t_first_tok is not None and chunks_n >= 2)
                    else max(dt, 0.05)
                )
                toks = usage_tokens or chunks_n or (max(1, len(full_content) // 4) if full_content else 0)
                if toks:
                    self._emit_event({
                        "type": "stream",
                        "phase": "generating",
                        "tokens": toks,
                        "tok_per_sec": round(toks / gen_dt, 1),
                        "elapsed": round(dt, 1),
                        "thinking": False,
                        "stage": stage_label,
                    })
                self._record_usage(
                    usage_prompt or est_prompt_tokens,
                    toks,
                    usage_cached,
                    usage_reasoning,
                    estimated=(usage_prompt == 0 or usage_tokens == 0),
                    stage_label=stage_label,
                    api_cost_usd=usage_cost,
                )
                if prof_disables and (
                    full_reason
                    or usage_reasoning > 0
                    or _response_has_think_tag(full_content)
                ):
                    if _should_switch_profile_for_reasoning():
                        raise _ReasoningIgnoredError(
                            f"Ответ содержит рассуждения при отключённом профиле {prof_id_now}"
                        )
                    if not reasoning_exhausted_warned:
                        reasoning_exhausted_warned = True
                        self.warn(
                            "Провайдер игнорирует отключение рассуждений — цепочка профилей исчерпана",
                            detail=(
                                f"{stage_label}: профиль {prof_id_now}, finish_reason={finish_reason}, "
                                f"reasoning_tokens={usage_reasoning}"
                            ),
                        )
                if prof_disables and not full_content and finish_reason != "length":
                    self.warn(
                        "Пустой ответ ИИ при отключённых рассуждениях",
                        detail=(
                            f"{stage_label}: профиль {prof_id_now}, finish_reason={finish_reason}, "
                            f"max_tokens={cur_max_tokens}, reasoning_tokens={usage_reasoning}"
                        ),
                    )
                if finish_reason == "length" and (cur_max_tokens is None or int(cur_max_tokens) < 4096) and trunc_boosts < 2:
                    raise _LLMLengthTruncatedError("Ответ модели обрезан по лимиту длины (finish_reason=length)")
                try:
                    return common.repair_and_parse_json(full_content, array_key=_expected_array_key)
                except (json.JSONDecodeError, ValueError) as exc_p:
                    if finish_reason == "length":
                        raise _LLMLengthTruncatedError("Ответ модели обрезан по лимиту длины") from exc_p
                    raise
            except (core.StopRequested, core.ServerUnavailable, core.AuthFailed):
                raise
            except _ReasoningIgnoredError as e:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                cur_idx = max(0, min(int(prof_idx), len(chain) - 1))
                cur_prof = chain[cur_idx]
                cur_id = str(cur_prof.get("id", "") or "")
                if cur_idx < len(chain) - 1 and cur_idx not in reasoning_ignored_seen:
                    reasoning_ignored_seen.add(cur_idx)
                    next_idx = cur_idx + 1
                    next_prof = chain[next_idx]
                    next_id = str(next_prof.get("id", "") or "")
                    prof_idx = next_idx
                    _remember_profile(prof_idx)
                    self._no_think_mode = next_id
                    to_default = next_idx == len(chain) - 1 and next_id == "none"
                    detail_txt = (
                        f"Провайдер игнорирует отключение рассуждений ({cur_id}) — "
                        f"перехожу к профилю по умолчанию ({next_id})…"
                        if to_default
                        else f"Провайдер игнорирует отключение рассуждений ({cur_id}) — "
                        f"перехожу к профилю {next_id}…"
                    )
                    _emit_retry(
                        "reasoning_ignored",
                        attempt=attempt,
                        max_attempts=attempts_n,
                        detail=detail_txt,
                        finish_reason=finish_reason,
                        extra={
                            "reasoning_profile": cur_id,
                            "from_profile": cur_id,
                            "to_profile": next_id,
                        },
                    )
                    self.warn(
                        "Провайдер игнорирует отключение рассуждений — переключаю профиль",
                        detail=f"{stage_label}: {cur_id} → {next_id}; {e}",
                    )
                    continue
                # Цепочка исчерпана: ограниченный переход не зацикливаем.
                if not reasoning_exhausted_warned:
                    reasoning_exhausted_warned = True
                    self.warn(
                        "Провайдер игнорирует отключение рассуждений — цепочка профилей исчерпана",
                        detail=f"{stage_label}: профиль {cur_id}, продолжаю без переключения; {e}",
                    )
                attempt_idx += 1
                _emit_retry(
                    "reasoning_ignored",
                    attempt=attempt,
                    max_attempts=attempts_n,
                    detail=(
                        "Цепочка профилей рассуждений исчерпана — "
                        f"продолжаю ограниченный default-запрос ({attempt}/{attempts_n})…"
                    ),
                    finish_reason=finish_reason,
                    extra={
                        "reasoning_profile": cur_id,
                        "from_profile": cur_id,
                        "to_profile": cur_id,
                    },
                )
                continue
            except _LLMLengthTruncatedError as e:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                cur_prof_id = str(_current_profile().get("id", "") or "")
                cur_mt_val = int(cur_max_tokens or 0)
                if cur_mt_val < 4096 and trunc_boosts < 2:
                    new_mt = min(4096, max(2048, cur_mt_val * 2 if cur_mt_val > 0 else 2048))
                    cur_max_tokens = new_mt
                    aip.set_cached_forced_max_tokens(eff_base_url, model, new_mt)
                    wall_limit = max(wall_limit, 150.0)
                    trunc_boosts += 1
                    _emit_retry(
                        "length",
                        attempt=attempt,
                        max_attempts=attempts_n,
                        detail=(
                            "Лимит токенов: модель рассуждает (finish_reason=length) — "
                            f"поднимаю max_tokens до {new_mt}…"
                        ),
                        finish_reason="length",
                        extra={"max_tokens": new_mt},
                    )
                    self.warn(
                        f"Модель потратила лимит токенов на рассуждения — увеличиваю max_tokens до {new_mt} и повторяю запрос",
                        detail=f"{stage_label}: {e}; профиль={cur_prof_id}, finish_reason=length",
                    )
                    continue
                attempt_idx += 1
                cur_temp = min(0.25, max(cur_temp, float(temperature)) + 0.15)
                _emit_retry(
                    "length",
                    attempt=attempt,
                    max_attempts=attempts_n,
                    detail=(
                        "Обрыв ответа по лимиту токенов (finish_reason=length), "
                        f"повтор ({attempt}/{attempts_n})…"
                    ),
                    finish_reason="length",
                )
                self.warn(
                    f"Ответ модели обрезан по лимиту длины — повторяю запрос ({attempt} из {attempts_n})",
                    detail=f"{stage_label}: {e}; профиль={cur_prof_id}, finish_reason=length, max_tokens={cur_max_tokens}",
                )
            except _LLMRunawayError as e:
                attempt_idx += 1
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                cur_temp = min(0.25, max(cur_temp, float(temperature)) + 0.15)
                _emit_retry(
                    "length" if "лимит" in str(e).lower() else "runaway",
                    attempt=attempt,
                    max_attempts=attempts_n,
                    detail=(
                        "Прерываю длинный/зацикленный ответ, "
                        f"повтор ({attempt}/{attempts_n})…"
                    ),
                    finish_reason=finish_reason,
                )
                self.warn(
                    f"Модель зациклилась или превысила лимит — повторяю запрос ({attempt} из {attempts_n})",
                    detail=f"{stage_label}: {e}",
                )
            except (json.JSONDecodeError, ValueError) as e:
                attempt_idx += 1
                cur_temp = min(0.25, max(cur_temp, float(temperature)) + 0.15)
                _emit_retry(
                    "json_parse",
                    attempt=attempt,
                    max_attempts=attempts_n,
                    detail=(
                        f"Ответ ИИ оборван или некорректный JSON ({type(e).__name__}), "
                        f"повтор ({attempt}/{attempts_n})…"
                    ),
                    finish_reason=finish_reason,
                )
                self.warn(
                    f"ИИ ответил некорректно, повторяю запрос ({attempt} из {attempts_n})",
                    detail=f"{stage_label}: {type(e).__name__}: {e}",
                )
            except Exception as e:
                if isinstance(e, core.ServerUnavailable):
                    raise
                quota_exc = self._quota_from_exception(e, self._request_gate)
                if quota_exc is not None:
                    raise quota_exc from e
                if is_transient_network_error(e):
                    self._note_transient_ai_error(e)
                    if transport_retries >= network_retry_budget(e):
                        raise core.ServerUnavailable(str(e)) from e
                    delay_sec = network_retry_delay(e, transport_retries)
                    status_code = _http_status_code(e)
                    transport_retries += 1
                    is_rate = status_code == 429
                    is_timeout = _is_timeout_error(e)
                    if is_rate and self._request_gate is not None:
                        self._report_gate_rate_limit(self._request_gate, e)
                    if is_rate:
                        _lim = (
                            f", параллельность {self._request_gate.limit}"
                            if self._request_gate is not None
                            else ""
                        )
                        _detail = (
                            f"Лимит запросов провайдера (HTTP 429) — пауза {delay_sec:g} с"
                            f"{_lim}…"
                        )
                    elif is_timeout:
                        _detail = (
                            f"Таймаут ответа ИИ — повтор через {delay_sec:g} с…"
                        )
                    else:
                        _detail = (
                            "Связь с ИИ прервалась"
                            + (f" (HTTP {status_code})" if status_code else "")
                            + f" — повтор через {delay_sec:g} с…"
                        )
                    _extra = {}
                    _wait_total = 0.0
                    if is_rate:
                        _extra["delay"] = delay_sec
                        if self._request_gate is not None:
                            _extra["limit"] = self._request_gate.limit
                        _wait_total = self._rate_wait_total(delay_sec, self._request_gate)
                        _extra.update(
                            rate_limit_wait=True,
                            wait_sec=round(_wait_total, 1),
                            until_ts=time.time() + _wait_total,
                        )
                    _emit_retry(
                        "timeout" if is_timeout else "http_error",
                        attempt=transport_retries,
                        max_attempts=network_retry_budget(e) + 1,
                        detail=_detail,
                        http_status=status_code,
                        finish_reason=finish_reason,
                        extra=_extra,
                    )
                    self.warn(
                        "Связь с ИИ прервалась — повторяю запрос",
                        detail=f"{stage_label}: {type(e).__name__}, HTTP {status_code or '-'}, пауза {delay_sec:g} с",
                    )
                    self._wait_network_retry(delay_sec, announce=_wait_total)
                    continue
                attempt_idx += 1
                kind, msg = core.classify_api_error(e)
                if kind == "auth":
                    raise core.AuthFailed(msg) from e
                if kind == "connection":
                    raise core.ServerUnavailable(str(e)) from e
                status_code = _http_status_code(e)
                is_timeout = _is_timeout_error(e)
                _emit_retry(
                    "timeout" if is_timeout else "http_error",
                    attempt=attempt,
                    max_attempts=attempts_n,
                    detail=(
                        (
                            "Таймаут ответа модели"
                            if is_timeout
                            else "Ошибка ответа модели"
                            + (f" (HTTP {status_code})" if status_code else "")
                        )
                        + f", повтор ({attempt}/{attempts_n})…"
                    ),
                    http_status=status_code,
                    finish_reason=finish_reason,
                )
                self.warn(
                    f"Ошибка ответа модели, повторяю ({attempt} из {attempts_n})",
                    detail=f"{stage_label}: {type(e).__name__}: {e}",
                )
        return None

    @staticmethod
    def _normalize_heading_text(el) -> str:
        return " ".join("".join(el.itertext()).split()).strip()

    @classmethod
    def _heading_context_for(cls, p_el) -> tuple[str, str, bool]:
        """Возвращает (текст_до, текст_после, начало_раздела), каждый контекст ≤ 70 символов."""

        def _neighbor_text(node, *, reverse: bool) -> str:
            cur = node
            while cur is not None:
                if _local_name(cur.tag) in _SEC_HEADER_TAGS:
                    cur = cur.getprevious() if reverse else cur.getnext()
                    continue
                txt = cls._normalize_heading_text(cur)
                if not txt:
                    cur = cur.getprevious() if reverse else cur.getnext()
                    continue
                return txt
            return ""

        prev_txt = _neighbor_text(p_el.getprevious(), reverse=True)
        next_txt = _neighbor_text(p_el.getnext(), reverse=False)
        section_start = not prev_txt
        before = prev_txt[-HEADING_CONTEXT_CHARS:] if prev_txt else ""
        after = next_txt[:HEADING_CONTEXT_CHARS] if next_txt else ""
        return before, after, section_start

    def collect_heading_candidates(self, root) -> list:
        """Локальный предфильтр кандидатов в заголовки с контекстом (≤140 символов кандидата)."""
        cands = []
        for body in root.iter(f"{F}body"):
            if _local_name(body.tag) != "body":
                continue
            if (body.get("name") or "").strip().lower() == "notes":
                continue
            for p in body.iter(f"{F}p"):
                # Только текстовые абзацы без вложенных элементов.
                if list(p):
                    continue
                anc_names = {_local_name(a.tag) for a in p.iterancestors()}
                if anc_names & _HEADING_SKIP_ANCESTORS:
                    continue
                txt = self._normalize_heading_text(p)
                if not txt or len(txt) > HEADING_CANDIDATE_MAX_LEN:
                    continue
                if txt[-1] in ",;:-–—…":
                    continue
                # Диалоги с начальным тире, цитаты и очевидные продолжения реплик.
                if txt.startswith(("—", "–", "-", "−", "«", '"', "„", "…", "...")):
                    continue
                if txt[0].islower():
                    continue
                if re.search(r"\[\d+\]$", txt):
                    continue
                if txt[-1] in "?…":
                    continue
                if txt.endswith(".") and not _STRUCTURAL_HEADING_RE.match(txt):
                    if not (txt.isupper() and any(ch.isalpha() for ch in txt)):
                        continue
                before, after, section_start = self._heading_context_for(p)
                cands.append(HeadingCandidate(p, txt, before, after, section_start))
        return cands

    @staticmethod
    def _formal_heading_text_core(text: str) -> bool:
        """True, если строка сама по себе — очевидный формальный заголовок."""
        s = (text or "").strip()
        if not s:
            return False
        m = _STRUCTURAL_HEADING_RE.match(s)
        if not m:
            return False
        if s[-1] in "?…":
            return False
        matched = m.group(0).strip()
        if matched[:1].isdigit() or re.match(r"^[IVXLC]{1,6}[.)]$", matched, re.IGNORECASE):
            return True
        rem = s[m.end():].strip()
        if not rem:
            # Отдельное «Пролог», «Эпилог», «Глава», «Часть» и т.п.
            return True
        first = rem[0]
        if first.isdigit() or first.isupper() or first in ".:—–-)" or first in "\"'«":
            return True
        first_token = re.split(r"[\s.:—–-]", rem, maxsplit=1)[0]
        return bool(_FORMAL_ORDINAL_RE.match(first_token))

    def _is_formal_heading(self, cand: HeadingCandidate) -> bool:
        if not self._formal_heading_text_core(cand.text):
            return False
        # Проверка, что это не фрагмент середины предложения.
        if not cand.section_start and cand.before:
            prev = cand.before.rstrip()
            if prev:
                last = prev[-1]
                if (last.islower() or last in ",;:—–-(") and not self._formal_heading_text_core(prev):
                    return False
        return True

    @staticmethod
    def _ensure_heading_sections_valid(root) -> int:
        """Секция только с <title> невалидна по XSD: вкладываем цепочки заголовков."""
        def _title_only(sec) -> bool:
            children = [c for c in sec if isinstance(c.tag, str)]
            return bool(children) and all(_local_name(c.tag) == "title" for c in children)

        fixed = 0
        # Идём с конца: заголовок без текста вкладывает следующий собрат-раздел внутрь себя.
        while True:
            changed = False
            for sec in reversed([el for el in root.iter() if _local_name(el.tag) == "section"]):
                if not _title_only(sec):
                    continue
                parent = sec.getparent()
                if parent is None:
                    continue
                nxt = sec.getnext()
                while nxt is not None and _local_name(nxt.tag) != "section":
                    nxt = nxt.getnext()
                if nxt is not None and nxt.getparent() is parent:
                    parent.remove(nxt)
                    sec.append(nxt)
                    fixed += 1
                    changed = True
            if not changed:
                break
        # Одинокий завершающий заголовок без текста: пустой блок сохраняет валидность XSD.
        for sec in list(root.iter(f"{F}section")):
            if _title_only(sec):
                etree.SubElement(sec, f"{F}empty-line")
                fixed += 1
        return fixed

    def apply_headings(self, root, confirmed_ps: list) -> int:
        made = super().apply_headings(root, confirmed_ps)
        if made:
            normalize_fb2_sections(root)
            self._ensure_heading_sections_valid(root)
        return made

    def _heading_context_info(self, p_el) -> tuple[bool, str]:
        """Возвращает (первый_в_секции, текстовая_подсказка_контекста)."""
        before, _after, section_start = self._heading_context_for(p_el)
        if section_start:
            return True, "[НАЧАЛО РАЗДЕЛА]"
        tail = before[-40:]
        prefix = "…" if len(before) >= 40 else ""
        return False, f"[после: «{prefix}{tail}»]"

    def _apply_heading_items(
        self,
        root,
        items: list,
        *,
        apply_live: bool,
        tree,
        stats: dict | None,
        label: str,
        last_txt: str = "",
    ) -> int:
        if not (apply_live and items):
            return 0
        made = self.apply_headings(root, [c.el for c in items])
        if stats is not None:
            stats["headings_found"] += len(items)
            stats["paragraphs_fixed"] += made
            self._emit_event({"type": "stats", "stats": dict(stats)})
        for c in items:
            txt = c.text
            self._emit_event({
                "type": "edit",
                "kind": "heading",
                "summary": f"Оформлена глава «{txt[:60]}»",
                "before": f"Обычный абзац: {txt}",
                "after": f"Заголовок главы: {txt}",
                "search_text": txt,
                "chapter": txt[:80] or "Главы",
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        if tree is not None and stats is not None:
            self._emit_preview(
                f"В работе: главы ({label})",
                tree,
                stats,
                highlight_text=last_txt or (items[-1].text if items else ""),
            )
        return made

    def detect_headings(
        self,
        root,
        client,
        model,
        *,
        apply_live: bool = False,
        tree=None,
        stats: dict | None = None,
        progress_range: tuple[float, float] | None = None,
        batch_size: int = 25,
        fast_no_think: bool = True,
    ) -> list:
        cands = self.collect_heading_candidates(root)
        if not cands:
            return []

        formal_items = []
        ai_items = []
        seen_el = set()
        for c in cands:
            if c.el in seen_el:
                continue
            seen_el.add(c.el)
            if self._is_formal_heading(c):
                formal_items.append(c)
            else:
                ai_items.append(c)

        confirmed = []
        if formal_items:
            for c in formal_items:
                if c.el not in confirmed:
                    confirmed.append(c.el)
            self._apply_heading_items(
                root,
                formal_items,
                apply_live=apply_live,
                tree=tree,
                stats=stats,
                label="формальные",
            )

        # Нет кандидатов для ИИ (или ИИ недоступен) — запрос к ИИ не выполняем.
        if not ai_items or client is None:
            if progress_range is not None:
                self._progress(progress_range[1])
            return confirmed

        system = (
            "Ты — строгий литературный редактор структуры книги. Среди кандидатов выбери ТОЛЬКО "
            "настоящие структурные заголовки глав, частей, книг, прологов, эпилогов, примечаний и подглав.\n"
            "ЗАПРЕЩЕНО выбирать обычные предложения текста, авторские реплики, мысли или эмоциональные восклицания посреди повествования "
            "(например, «Кстати!», «Настоящий сталкер.», «Триумфальный поиск артефактов начинался!» — это НЕ заголовки).\n"
            "Учитывай text, before (текст до, до 70 символов), after (текст после, до 70 символов) и section_start.\n"
            'Ответь СТРОГО JSON: {"heading_ids": ["candidate_id", ...]}. Без другого текста.'
        )
        bs = HEADING_BATCH_SIZE
        total_batches = (len(ai_items) + bs - 1) // bs

        for b_idx, start in enumerate(range(0, len(ai_items), bs), start=1):
            self._check_stop()
            batch = ai_items[start:start + bs]
            batch_ids = {str(start + j): c for j, c in enumerate(batch)}
            self._emit_event({
                "type": "batch",
                "stage_id": "headings",
                "stage_label": self._ui_t("Поиск глав", "Finding chapters"),
                "batch_idx": b_idx,
                "batch_total": total_batches,
                "detail": f"Анализ {len(batch)} абзацев…",
            })
            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * ((b_idx - 1) / max(total_batches, 1)))

            t_b = time.perf_counter()
            payload = {
                "candidates": [
                    {
                        "candidate_id": cid,
                        "text": c.text,
                        "before": c.before,
                        "after": c.after,
                        "section_start": bool(c.section_start),
                    }
                    for cid, c in batch_ids.items()
                ]
            }
            data = self._ask_llm(
                client,
                model,
                system,
                json.dumps(payload, ensure_ascii=False),
                stage_label=self._ui_t(f"Главы ({b_idx}/{total_batches})", f"Chapters ({b_idx}/{total_batches})"),
                no_think=fast_no_think,
                stage_effort=_STAGE_REASONING_EFFORT["headings"],
                max_tokens=1024 if fast_no_think else 3072,
            )
            b_dur = time.perf_counter() - t_b
            self._emit_event({
                "type": "batch_done",
                "stage_id": "headings",
                "batch_idx": b_idx,
                "batch_total": total_batches,
                "duration": b_dur,
            })

            if not data:
                continue
            chosen = []
            if "heading_ids" in data:
                raw_ids = data.get("heading_ids") or []
                if isinstance(raw_ids, (str, int, float)):
                    raw_ids = [raw_ids]
                if isinstance(raw_ids, (list, tuple, set)):
                    for raw_id in raw_ids:
                        c = batch_ids.get(str(raw_id))
                        if c is None:
                            # Неизвестный candidate_id игнорируется.
                            continue
                        chosen.append(c)
            elif "heading_indices" in data:
                # Временная обратная совместимость со старым форматом ответа.
                try:
                    idxs = [int(i) for i in (data.get("heading_indices") or [])]
                except (TypeError, ValueError):
                    self.warn("Модель вернула некорректные heading_indices — батч пропущен")
                    continue
                for i in idxs:
                    if 0 <= i < len(batch):
                        chosen.append(batch[i])
            else:
                continue

            batch_confirmed = []
            for c in chosen:
                # Пост-фильтр: отбрасываем восклицания и точки посреди раздела без структурного префикса
                if not _STRUCTURAL_HEADING_RE.match(c.text):
                    if (c.text.endswith("!") or c.text.endswith(".")) and not c.section_start:
                        continue
                if c.el in confirmed:
                    continue
                confirmed.append(c.el)
                batch_confirmed.append(c)

            if apply_live and batch_confirmed:
                self._apply_heading_items(
                    root,
                    batch_confirmed,
                    apply_live=True,
                    tree=tree,
                    stats=stats,
                    label=f"{b_idx}/{total_batches}",
                    last_txt=batch_confirmed[-1].text,
                )

            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * (b_idx / max(total_batches, 1)))
        return confirmed

    def _collect_wrap_paragraphs(self, root) -> tuple[list[dict], list]:
        """Собирает текстовые <p> книги в документном порядке с привязкой к XML."""
        paras: list[dict] = []
        elements: list = []
        for el in root.iter():
            if _local_name(el.tag) != "p":
                continue
            el_ancestors = tuple(_local_name(a.tag) for a in el.iterancestors())
            body_name = ""
            for anc in el.iterancestors():
                if _local_name(anc.tag) == "body":
                    body_name = (anc.get("name") or "").strip().lower()
                    break
            parent = el.getparent()
            paras.append({
                "index": len(paras),
                "text": "".join(el.itertext()).strip(),
                "chapter": get_section_title(el),
                "parent_id": str(id(parent)) if parent is not None else "",
                "ancestors": el_ancestors,
                "body_name": body_name,
                "has_nested_elements": bool(len(el)),
                "tag": _local_name(el.tag),
                "is_title": "title" in el_ancestors,
                "is_list_item": "li" in el_ancestors,
                "is_footnote": any(t in {"note", "footnote"} for t in el_ancestors),
                "is_dialog": False,
            })
            elements.append(el)
        return paras, elements

    def merge_ocr_pairs(
        self,
        root,
        client,
        model,
        *,
        apply_live: bool = False,
        tree=None,
        stats: dict | None = None,
        progress_range: tuple[float, float] | None = None,
        batch_size: int = 25,
        fast_no_think: bool = True,
    ) -> int:
        """Гибридная склейка переносов: детерминированная ступень A + ИИ по спорным стыкам."""
        if not self._language_profile.allow_proofread:
            return 0
        paras, elements = self._collect_wrap_paragraphs(root)
        if not paras:
            if progress_range is not None:
                self._progress(progress_range[1])
            return 0

        hw_stats = hw.analyze_hard_wrap(paras)
        plan = hw.plan_hard_wrap(paras, stats=hw_stats, profile=self._language_profile)
        skipped_total = (
            plan.skipped_protected
            + plan.skipped_empty
            + plan.skipped_keep_hyphen
            + plan.skipped_unknown_word
            + plan.skipped_not_wrap
        )
        self.info(
            "Переносы: "
            f"hard-wrap={'да' if hw_stats.is_hard_wrap else 'нет'}, "
            f"детерминированных={len(plan.deterministic_decisions)}, "
            f"спорных={len(plan.ambiguous_pairs)}, пропущено={skipped_total}",
            detail=f"Причина: {hw_stats.reason or '—'}",
        )

        p0 = p1 = None
        if progress_range is not None:
            p0, p1 = progress_range
            self._progress(p0)

        owner = list(range(len(elements)))

        def _merge_elements(a_idx: int, b_idx: int, join: str) -> str:
            if not (0 <= a_idx < len(owner) and 0 <= b_idx < len(owner)):
                return ""
            la, lb = owner[a_idx], owner[b_idx]
            if la == lb:
                return ""
            left_el, right_el = elements[la], elements[lb]
            pa, pb = left_el.getparent(), right_el.getparent()
            if pa is None or pb is None or pa is not pb:
                return ""
            if len(left_el) or len(right_el):
                return ""
            if getattr(self, "_native_mode", False):
                # Нативный EPUB: склеить можно только блоки, привязанные к исходным файлам.
                from ..formats.epub_native.projection import ATTR_MERGED, ATTR_REF

                l_ref, r_ref = left_el.get(ATTR_REF), right_el.get(ATTR_REF)
                if not l_ref or not r_ref:
                    return ""
                chain = [x for x in (left_el.get(ATTR_MERGED) or "").split(",") if x]
                chain.append(r_ref)
                chain.extend(x for x in (right_el.get(ATTR_MERGED) or "").split(",") if x)
                left_el.set(ATTR_MERGED, ",".join(chain))
            merged_text = hw.merge_texts(left_el.text or "", right_el.text or "", join)
            left_el.text = merged_text
            pb.remove(right_el)
            for i, cur in enumerate(owner):
                if cur == lb:
                    owner[i] = la
            return merged_text

        def _emit_merge_card(pair, decision) -> None:
            card = hw.build_merge_card(pair, decision, hard_wrap=hw_stats.is_hard_wrap, profile=self._language_profile)
            if isinstance(card, dict):
                payload = dict(card)
                extra = dict(payload.get("extra") or {})
            else:
                payload = dict(card.to_dict())
                extra = dict(getattr(card, "extra", {}) or {})
            before = str(payload.get("before") or "")
            after = str(payload.get("after") or "")
            span_b = str(payload.get("span_before") or "")
            span_a = str(payload.get("span_after") or "")
            snippets = pv.build_centered_edit_snippets(
                before, after, span_before=span_b, span_after=span_a, radius=40
            )
            extra.update({
                "pair_id": pair.pair_id,
                "merge_source": decision.source,
                "hard_wrap": bool(hw_stats.is_hard_wrap),
            })
            l_ref = ""
            m_refs: list[str] = []
            if getattr(self, "_native_mode", False) and 0 <= pair.a_idx < len(owner):
                from ..formats.epub_native.projection import ATTR_MERGED, ATTR_REF

                target_el = elements[owner[pair.a_idx]]
                l_ref = target_el.get(ATTR_REF) or ""
                m_refs = [x for x in (target_el.get(ATTR_MERGED) or "").split(",") if x]
            payload.update({
                "type": "edit",
                "kind": "ocr",
                "group_key": "ocr_wrap",
                "decision": "accepted",
                "confidence": "confident",
                "before": before,
                "after": after,
                "span_before": span_b,
                "span_after": span_a,
                "p_idx": None,
                "native_ref": l_ref,
                "native_merged_refs": m_refs,
                "revertible": False,
                "chapter": pair.chapter,
                "summary": payload.get("summary") or "Склейка переносов",
                "search_text": after[:55],
                "sentence_before": snippets["sentence_before"],
                "sentence_after": snippets["sentence_after"],
                "sentence_before_html": snippets["sentence_before_html"],
                "sentence_after_html": snippets["sentence_after_html"],
                "before_html": snippets["before_html"],
                "after_html": snippets["after_html"],
                "context_before": "",
                "context_after": "",
                "extra": extra,
            })
            self._emit_event(payload)

        merged_total = 0
        last_snippet = ""

        # Ступень A — детерминированные склейки (0 запросов ИИ).
        if plan.deterministic_decisions:
            det_scanned = hw.apply_merge_decisions_reverse(
                paras, plan.deterministic_pairs, plan.deterministic_decisions
            )
            pair_by_id = {p.pair_id: p for p in plan.deterministic_pairs}
            decision_by_id = {d.pair_id: d for d in plan.deterministic_decisions}
            for applied in det_scanned:
                self._check_stop()
                pair = pair_by_id.get(applied.pair_id)
                decision = decision_by_id.get(applied.pair_id)
                if pair is None or decision is None:
                    continue
                actual = _merge_elements(pair.a_idx, pair.b_idx, decision.join)
                if not actual:
                    continue
                merged_total += 1
                last_snippet = actual
                _emit_merge_card(pair, decision)

        # Ступень B — ИИ только по спорным стыкам.
        ai_decisions: list = []
        if plan.ambiguous_pairs and client is not None and str(model or "").strip():
            batches = hw.build_ai_batches(plan.ambiguous_pairs, batch_size=hw.AI_BATCH_SIZE)
            total_batches = len(batches)
            system = self._language_profile.wrap_system_prompt()
            id_map = hw.build_ai_id_map(plan.ambiguous_pairs)
            for b_idx, batch in enumerate(batches, start=1):
                self._check_stop()
                batch_ids = [
                    item[0]
                    for item in batch.get("pairs", [])
                    if isinstance(item, (list, tuple)) and item
                ]
                batch_pairs = [id_map[aid] for aid in batch_ids if aid in id_map]
                if not batch_pairs:
                    continue
                self._emit_event({
                    "type": "batch",
                    "stage_id": "ocr",
                    "stage_label": self._ui_t("Склейка переносов", "Line-break merge"),
                    "batch_idx": b_idx,
                    "batch_total": total_batches,
                    "detail": f"Проверка {len(batch_pairs)} спорных стыков…",
                })
                if p0 is not None and p1 is not None:
                    self._progress(p0 + (p1 - p0) * ((b_idx - 1) / max(total_batches, 1)))
                t_b = time.perf_counter()
                data = self._ask_llm(
                    client,
                    model,
                    system,
                    json.dumps(batch, ensure_ascii=False),
                    stage_label=self._ui_t(f"Переносы ({b_idx}/{total_batches})", f"Line breaks ({b_idx}/{total_batches})"),
                    no_think=fast_no_think,
                    stage_effort=_STAGE_REASONING_EFFORT["ocr"],
                    max_tokens=1024 if fast_no_think else 3072,
                )
                b_dur = time.perf_counter() - t_b
                self._emit_event({
                    "type": "batch_done",
                    "stage_id": "ocr",
                    "batch_idx": b_idx,
                    "batch_total": total_batches,
                    "duration": b_dur,
                })
                if data is not None:
                    ai_decisions.extend(hw.parse_ai_response(data, batch_pairs, profile=self._language_profile))
                if p0 is not None and p1 is not None:
                    self._progress(p0 + (p1 - p0) * (b_idx / max(total_batches, 1)))

        if ai_decisions:
            applied_ai = hw.apply_merge_decisions_reverse(
                paras, plan.ambiguous_pairs, ai_decisions
            )
            pair_by_id = {p.pair_id: p for p in plan.ambiguous_pairs}
            decision_by_id = {
                d.pair_id: d
                for d in ai_decisions
                if d.action == "merge" and d.join in hw.SUPPORTED_JOINS
            }
            for applied in applied_ai:
                self._check_stop()
                pair = pair_by_id.get(applied.pair_id)
                decision = decision_by_id.get(applied.pair_id)
                if pair is None or decision is None:
                    continue
                actual = _merge_elements(pair.a_idx, pair.b_idx, decision.join)
                if not actual:
                    continue
                merged_total += 1
                last_snippet = actual
                _emit_merge_card(pair, decision)

        if merged_total:
            if stats is not None:
                stats["ocr_merged"] = int(stats.get("ocr_merged") or 0) + merged_total
                self._emit_event({"type": "stats", "stats": dict(stats)})
            if tree is not None and stats is not None and last_snippet:
                self._emit_preview(
                    "В работе: переносы",
                    tree,
                    stats,
                    highlight_text=last_snippet,
                )
            self.info(f"Склеено переносов строк: {merged_total}")

        if p0 is not None and p1 is not None:
            self._progress(p1)
        return merged_total

    def fix_broken_links(self, root) -> int:
        ids = {el.get("id") for el in root.iter() if el.get("id")}
        removed = 0
        for a in list(root.iter(f"{F}a")):
            href = a.get(L_HREF) or ""
            if not href.startswith("#"):
                continue
            target = href[1:]
            if target and target in ids:
                continue
            chapter = get_section_title(a)
            inner_text = "".join(a.itertext())
            parent = a.getparent()
            if parent is None:
                continue
            idx = parent.index(a)
            tail_txt = core._tail_str(a.tail)
            parent.remove(a)
            merged = inner_text + tail_txt
            if idx > 0:
                prev = parent[idx - 1]
                prev.tail = (core._tail_str(prev.tail) or "") + merged
            else:
                parent.text = (parent.text or "") + merged
            removed += 1
            snippet = inner_text.strip()[:70] or "(пустая ссылка)"
            self.info(f"Битая ссылка {href or '(пусто)'} заменена текстом: «{snippet}»")
            self._emit_event({
                "type": "edit",
                "kind": "link",
                "summary": f"Удалена битая ссылка {href or '(пусто)'}",
                "before": f"Битая ссылка ({href or '#'}): {snippet}",
                "after": f"Обычный текст: {snippet}",
                "search_text": snippet,
                "chapter": chapter,
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        return removed

    def suggest_book_metadata(
        self,
        client,
        model: str,
        *,
        filename: str,
        title: str,
        author: str,
        sample: str,
        fast_no_think: bool = True,
    ) -> dict | None:
        """Просит модель определить название, автора и серию по имени файла и началу текста.

        Возвращает сырой JSON-ответ; проверка на выдумывание — ``metadata_fix.validate_ai_result``.
        """
        system = (
            "Ты помогаешь исправить метаданные электронной книги. Тебе дают имя файла, текущие "
            "метаданные и начало текста. Определи настоящее название книги, автора и серию. "
            "Используй ТОЛЬКО то, что есть в имени файла или тексте: ничего не выдумывай и не "
            "угадывай по памяти. Если не уверен, верни пустую строку для поля. "
            "Название пиши на языке текста (не транслитом), без номеров файлов, приписок вроде "
            "«-spcs_me» и технических хвостов диапазонов глав или страниц вроде «. 1-157», "
            "«(1-157)», «гл. 1-157». "
            "Имя (first_name) и фамилию (last_name) автора ВСЕГДА указывай строго в именительном "
            "падеже (например, «Николай» и «Грошев», а НЕ «Николая Грошева» или «Николая Грошев»), "
            "даже если в тексте автор упомянут в косвенном падеже («книга Николая Грошева»). "
            "Если текущий автор записан с инициалами (например, «Грошев Н.Г.»), а в тексте есть "
            "его полное имя, раскрой инициалы в именительном падеже. "
            "Ответь СТРОГО JSON-объектом вида "
            '{"title": "...", "first_name": "...", "last_name": "...", "series": "...", '
            '"series_no": 0, "confidence": 0.0}, где confidence от 0 до 1. Без другого текста.'
        )
        user = (
            f"Имя файла: {filename}\n"
            f"Текущее название: {title or '(пусто)'}\n"
            f"Текущий автор: {author or '(пусто)'}\n\n"
            f"Начало текста:\n{sample or '(текст недоступен)'}"
        )
        return self._ask_llm(
            client,
            model,
            system,
            user,
            stage_label=self._ui_t("Метаданные", "Metadata"),
            no_think=fast_no_think,
            stage_effort=_STAGE_REASONING_EFFORT["metadata"],
            max_tokens=1024 if fast_no_think else 3072,
        )

    def find_author_via_web(
        self,
        client,
        model: str,
        *,
        title: str,
        author: str = "",
        filename: str = "",
        max_results: int = 5,
    ) -> tuple[dict | None, list[dict]]:
        """Спрашивает модель об авторе книги с живым веб-поиском OpenRouter (плагин ``web``).

        Возвращает ``(ответ_модели, источники)``: источники — страницы, которые поиск подложил в
        запрос (``[{"title", "snippet", "url"}]``). Автора принимает только проверка
        ``metadata_fix.author_confirmed_by_sources``: модель может ошибиться, страницы — нет.
        """
        system = (
            "Ты помогаешь определить автора электронной книги. Найди в интернете, кто написал книгу "
            "с указанным названием, и опирайся ТОЛЬКО на найденные страницы: не угадывай по памяти. "
            "Если страницы называют разных авторов или книга не находится, верни пустые строки. "
            "Имя (first_name) и фамилию (last_name) пиши строго в именительном падеже, полным именем, "
            "без инициалов, если полное имя есть на страницах. Ответь СТРОГО JSON-объектом вида "
            '{"first_name": "...", "last_name": "...", "confidence": 0.0, "source_url": "..."}, '
            "где confidence от 0 до 1. Без другого текста."
        )
        user = (
            f"Название книги: {title}\n"
            f"Текущий автор в метаданных: {author or '(не указан)'}\n"
            f"Имя файла: {filename or '(неизвестно)'}"
        )
        resp = client.chat.completions.create(
            model=model,
            temperature=0.0,
            max_tokens=2048,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            extra_body={"plugins": [{"id": "web", "max_results": int(max_results)}]},
        )
        choices = getattr(resp, "choices", None) or []
        msg = getattr(choices[0], "message", None) if choices else None
        content = (getattr(msg, "content", None) if msg is not None else None) or ""
        u_p, u_c, u_cached, u_reason = self._extract_usage_counts(getattr(resp, "usage", None))
        self._record_usage(
            u_p or max(1, (len(system) + len(user)) // 4),
            u_c or max(1, len(content) // 4),
            u_cached,
            u_reason,
            estimated=(u_p == 0 or u_c == 0),
            stage_label=self._ui_t("Поиск автора", "Finding author"),
            api_cost_usd=self._extract_usage_cost(getattr(resp, "usage", None)),
        )
        sources: list[dict] = []
        for ann in (getattr(msg, "annotations", None) if msg is not None else None) or []:
            cit = ann.get("url_citation") if isinstance(ann, dict) else getattr(ann, "url_citation", None)
            if cit is None:
                continue
            get = (lambda k: cit.get(k)) if isinstance(cit, dict) else (lambda k: getattr(cit, k, None))
            sources.append(
                {
                    "title": str(get("title") or ""),
                    "snippet": str(get("content") or "")[:1500],
                    "url": str(get("url") or ""),
                }
            )
        try:
            data = common.repair_and_parse_json(content)
        except (json.JSONDecodeError, ValueError):
            data = None
        return (data if isinstance(data, dict) else None), sources

    def compare_authors(
        self,
        client,
        model: str,
        *,
        items: list[dict],
        fast_no_think: bool = True,
    ) -> dict | None:
        """Просит модель найти в списке имена одного и того же человека.

        ``items`` — ``[{"id": 1, "name": "...", "count": 3, "titles": ["..."]}]``. Модель отвечает
        номерами, а не именами: выдуманное имя в ответ попасть не может. Проверка ответа —
        ``author_merge.parse_ai_groups``.
        """
        system = (
            "Ты наводишь порядок в библиотеке электронных книг. Тебе дают пронумерованный список имён "
            "авторов так, как они записаны в метаданных, с числом книг и примерами названий. "
            "Найди имена, которые почти наверняка обозначают ОДНОГО человека: другой порядок слов, "
            "разные падежи одного имени («Николай Грошев», «Николая Грошев», «Николая Грошева», «Жюль Верн» и «Жюля Верна»), "
            "инициалы вместо имени («Грошев Н.Г.» и «Николай Грошев»), краткая или уменьшительная форма "
            "имени, транслитерация («Stephen King» и «Стивен Кинг»), опечатка в имени или фамилии. "
            "НЕ объединяй однофамильцев с разными именами, родственников, соавторов, псевдонимы и "
            "настоящие имена, разных людей с похожими именами. Не опирайся на догадки о писателях: "
            "нужно основание в самих данных (фамилия плюс совпадающее имя или инициал, правдоподобные "
            "названия книг). Сомневаешься — не объединяй. Ответь СТРОГО JSON-объектом вида "
            '{"groups": [{"ids": [1, 5], "confidence": 0.9, "reason": "коротко, почему"}]}, '
            "где ids — номера из списка (минимум два), confidence от 0 до 1. "
            'Если таких имён нет, верни {"groups": []}. Без другого текста.'
        )
        lines = []
        for it in items:
            titles = "; ".join(str(t)[:60] for t in (it.get("titles") or [])[:2])
            tail = f" — {titles}" if titles else ""
            lines.append(f"{int(it['id'])}. {it['name']} ({int(it.get('count') or 0)} кн.){tail}")
        user = "Авторы:\n" + "\n".join(lines)
        return self._ask_llm(
            client,
            model,
            system,
            user,
            stage_label=self._ui_t("Метаданные", "Metadata"),
            no_think=fast_no_think,
            stage_effort=_STAGE_REASONING_EFFORT["metadata"],
            max_tokens=2048 if fast_no_think else 4096,
        )

    def audit_books_metadata_batch(
        self,
        client,
        model: str,
        *,
        books,
        canonical_authors=(),
        fast_no_think: bool = True,
    ) -> list:
        """Один запрос к модели на пачку (до ``metadata_audit.BATCH_SIZE`` книг): проверка названий и авторов.

        ``books`` — ``list[AuditBookInput]``; ``canonical_authors`` — авторы библиотеки, под которых
        модель подгоняет варианты написания. Возвращает проверенные ``AuditSuggestion``
        (``metadata_audit.parse_ai_response``); расходы пишутся приёмником ``usage_sink`` движка
        (в журнал расходов, этап «Метаданные»). Ошибка запроса — исключение для вызывающего.
        """
        from app.core import metadata_audit as audit

        batch = list(books)
        if not batch:
            return []
        system, user = audit.build_prompt(batch, canonical_authors)
        raw = self._ask_llm(
            client,
            model,
            system,
            user,
            stage_label=self._ui_t("Метаданные", "Metadata"),
            no_think=fast_no_think,
            stage_effort=_STAGE_REASONING_EFFORT["metadata"],
            max_tokens=(1500 if fast_no_think else 4096) + 120 * len(batch),
        )
        return audit.parse_ai_response(raw, batch, canonical_authors)

    def restore_metadata(self, root, client, model, *, fast_no_think: bool = True) -> int:
        ti = root.find(f".//{F}title-info")
        if ti is None:
            return 0
        bt = ti.find(f"{F}book-title")
        authors = ti.findall(f"{F}author")
        has_author = any(
            (
                (a.findtext(f"{F}first-name") or "").strip()
                or (a.findtext(f"{F}last-name") or "").strip()
                or (a.findtext(f"{F}nickname") or "").strip()
            )
            for a in authors
        )
        need_title = bt is None or not (bt.text or "").strip()
        if not need_title and has_author:
            return 0
        sample = self._body_sample(root, 1500)
        system = (
            "Ты заполняешь метаданные электронной книги FictionBook 2.0. "
            "Имя (first_name) и фамилию (last_name) автора ВСЕГДА указывай строго в именительном "
            "падеже (например, «Николай» и «Грошев», а НЕ «Николая Грошева»), даже если в тексте "
            "автор упомянут в косвенном падеже. Название очищай от технических хвостов вроде "
            "«-spcs_me» и диапазонов глав («. 1-157», «гл. 1-157»). "
            'Ответь СТРОГО JSON-объектом вида {"title": "...", '
            '"first_name": "...", "last_name": "...", "annotation": "..."}. '
            "Без какого-либо другого текста."
        )
        user = (
            f"Фрагмент начала книги:\n{sample}"
            if sample
            else "Метаданные пусты, фрагмент недоступен. Верни пустые строки: выдумывать значения нельзя."
        )
        data = self._ask_llm(
            client,
            model,
            system,
            user,
            stage_label=self._ui_t("Метаданные", "Metadata"),
            no_think=fast_no_think,
            stage_effort=_STAGE_REASONING_EFFORT["metadata"],
            max_tokens=1024 if fast_no_think else 3072,
        )
        if not data:
            return 0
        fixed = 0
        title = str(data.get("title") or "").strip()
        if need_title and title:
            if bt is None:
                bt = etree.SubElement(ti, f"{F}book-title")
            bt.text = title
            fixed += 1
            self._emit_event({
                "type": "edit",
                "kind": "metadata",
                "summary": f"Восстановлено название «{title[:60]}»",
                "before": "Название книги: (не заполнено)",
                "after": f"Название книги: {title}",
                "search_text": title,
                "chapter": "Метаданные",
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        first = str(data.get("first_name") or "").strip()
        last = str(data.get("last_name") or "").strip()
        if first or last:
            from app.core import metadata_fix as _mfix
            first, last = _mfix.normalize_author_nominative(first, last)
        if not has_author and (first or last):
            a = authors[0] if authors else etree.SubElement(ti, f"{F}author")
            fn, ln = a.find(f"{F}first-name"), a.find(f"{F}last-name")
            if first:
                if fn is None:
                    fn = etree.Element(f"{F}first-name")
                    a.insert(0, fn)
                fn.text = first
            if last:
                if ln is None:
                    ln = etree.SubElement(a, f"{F}last-name")
                ln.text = last
            fixed += 1
            author_s = f"{first} {last}".strip()
            self._emit_event({
                "type": "edit",
                "kind": "metadata",
                "summary": f"Восстановлен автор: {author_s}",
                "before": "Автор книги: (не указан)",
                "after": f"Автор книги: {author_s}",
                "search_text": author_s,
                "chapter": "Метаданные",
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        ann = ti.find(f"{F}annotation")
        ann_text = str(data.get("annotation") or "").strip()
        if ann_text and (ann is None or not "".join(ann.itertext()).strip()):
            if ann is None:
                ann = etree.Element(f"{F}annotation")
                after_ann = {
                    "keywords", "date", "coverpage", "lang",
                    "src-lang", "translator", "sequence",
                }
                insert_at = len(ti)
                for idx_c, ch in enumerate(ti):
                    if _local_name(ch.tag) in after_ann:
                        insert_at = idx_c
                        break
                ti.insert(insert_at, ann)
            for c in list(ann):
                ann.remove(c)
            p_el = etree.SubElement(ann, f"{F}p")
            p_el.text = ann_text[:600]
            fixed += 1
            self._emit_event({
                "type": "edit",
                "kind": "metadata",
                "summary": "Добавлена аннотация книги",
                "before": "Аннотация: (отсутствует)",
                "after": ann_text[:180],
                "search_text": ann_text[:50],
                "chapter": "Метаданные",
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        if fixed:
            self.info(f"ИИ восстановил поля метаданных: {fixed}")
        return fixed

    # -- Типографика и ИИ-корректура текста ----------------------------------

    def fix_typography_pass(self, root, stats: dict | None = None) -> int:
        """Безопасная очистка типографики и пробелов в абзацах <body>."""
        fixed = 0
        sample_cards: list[dict] = []
        ctx_map = build_paragraph_context_map(root)
        _svc_idx = common.service_paragraph_indices([(q.text or "") for q in ctx_map])
        for _pos, (p, info) in enumerate(ctx_map.items()):
            if _pos in _svc_idx:
                continue
            if any(_local_name(a.tag) in _TYPOGRAPHY_SKIP_ANCESTORS for a in p.iterancestors()):
                continue
            if any(
                _local_name(a.tag) == "body" and (a.get("name") or "").strip().lower() == "notes"
                for a in p.iterancestors()
            ):
                continue
            old_txt = p.text or ""
            if not old_txt.strip():
                continue
            new_txt = self._language_profile.typography_rules(old_txt)
            if new_txt and new_txt != old_txt:
                p.text = new_txt
                fixed += 1
                if len(sample_cards) < 250:
                    g_key, g_lbl, t_reason = self._language_profile.classify_typography_change(old_txt, new_txt)
                    b_html, a_html = render_inline_word_diff(old_txt, new_txt)
                    sent_b, sent_a = common.extract_changed_sentence(old_txt, new_txt)
                    sb_html, sa_html = render_inline_word_diff(sent_b, sent_a)
                    sample_cards.append({
                        "type": "edit",
                        "kind": "typography",
                        "category": self._language_profile.typography_category,
                        "reason": t_reason,
                        "group_key": g_key,
                        "group_label": g_lbl,
                        "confidence": "confident",
                        "decision": "accepted",
                        "summary": t_reason,
                        "before": old_txt,
                        "after": new_txt,
                        "span_before": old_txt,
                        "span_after": new_txt,
                        "before_html": b_html,
                        "after_html": a_html,
                        "sentence_before": sent_b,
                        "sentence_after": sent_a,
                        "sentence_before_html": sb_html,
                        "sentence_after_html": sa_html,
                        "search_text": new_txt[:55],
                        "chapter": info["chapter"],
                        "p_idx": info["p_idx"],
                        "native_ref": info.get("native_ref") or "",
                        "context_before": info["context_before"],
                        "context_after": info["context_after"],
                        "revertible": True,
                    })
        for card in sample_cards:
            self._emit_event(card)
        if fixed > len(sample_cards):
            self._emit_event({
                "type": "edit",
                "kind": "typography",
                "summary": f"Массовая типографика: исправлено ещё {fixed - len(sample_cards)} абзацев",
                "before": f"Всего обработано абзацев с лишними пробелами/переносами/кавычками: {fixed}",
                "after": f"Нормализована типографика в {fixed} абзацах",
                "search_text": "",
                "chapter": "Типографика (массово)",
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        if fixed:
            if stats is not None:
                stats["typography_fixed"] = stats.get("typography_fixed", 0) + fixed
                stats["paragraphs_fixed"] = stats.get("paragraphs_fixed", 0) + fixed
            self.info(f"Типографика: очищено абзацев ({fixed})")
        return fixed

    def _ask_proofread_batch_with_split(
        self,
        client,
        model: str,
        system: str,
        sub_batch: list[tuple[etree._Element, str, dict]],
        *,
        stage_label: str,
        no_think: bool,
        protected_names: list[str] | None = None,
    ) -> list[dict]:
        """Запрашивает правки для батча с дедуплицированным контекстом и json_schema."""
        parts: list[str] = []
        profile = self._language_profile
        parts.append(profile.batch_header)
        batch_p_indices = [info.get("p_idx") for _, _, info in sub_batch]
        for i, (_, txt, info) in enumerate(sub_batch):
            cur_p_idx = info.get("p_idx")
            prev_in_batch = (
                i > 0
                and cur_p_idx is not None
                and batch_p_indices[i - 1] is not None
                and int(batch_p_indices[i - 1]) == int(cur_p_idx) - 1
            )
            next_in_batch = (
                i + 1 < len(sub_batch)
                and cur_p_idx is not None
                and batch_p_indices[i + 1] is not None
                and int(batch_p_indices[i + 1]) == int(cur_p_idx) + 1
            )
            ctx_bits: list[str] = []
            if not prev_in_batch:
                ctx_b = str(info.get("context_before") or "").strip()[:90]
                if ctx_b:
                    ctx_bits.append(profile.context_part(ctx_b, before=True))
            if not next_in_batch:
                ctx_a = str(info.get("context_after") or "").strip()[:90]
                if ctx_a:
                    ctx_bits.append(profile.context_part(ctx_a, before=False))
            if ctx_bits:
                parts.append(f"[{profile.context_label.lower()} #{i}: {'; '.join(ctx_bits)}]")
            parts.append(f"{i}|{txt}")
        user_prompt = "\n".join(parts)

        pr_max_tokens = (
            max(512, min(1600, len(sub_batch) * 75 + 256))
            if no_think
            else max(2048, min(4096, len(sub_batch) * 150 + 1024))
        )
        data = self._ask_llm(
            client,
            model,
            system,
            user_prompt,
            stage_label=stage_label,
            no_think=no_think,
            stage_effort=_STAGE_REASONING_EFFORT["proofread"],
            json_schema=self._language_profile.PROOFREAD_JSON_SCHEMA,
            temperature=0.0,
            max_attempts=2,
            max_tokens=pr_max_tokens,
        )
        # Ответ без списка правок — непригодный: не считаем абзацы проверенными, а дробим/повторяем.
        if data is None or not isinstance(data.get("edits"), list):
            if len(sub_batch) > 1:
                mid = len(sub_batch) // 2
                self._emit_event({
                    "type": "ai_phase",
                    "phase": "split",
                    "stage": stage_label,
                    "detail": f"Дроблю порцию ({len(sub_batch)} → {mid} абз.)…",
                })
                self.info(
                    f"Уменьшаю размер фрагмента для ИИ ({len(sub_batch)} → {mid})",
                    detail=f"{stage_label}: дробление батча из-за некорректного ответа",
                )
                left = self._ask_proofread_batch_with_split(
                    client, model, system, sub_batch[:mid],
                    stage_label=stage_label, no_think=no_think, protected_names=protected_names,
                )
                right = self._ask_proofread_batch_with_split(
                    client, model, system, sub_batch[mid:],
                    stage_label=stage_label, no_think=no_think, protected_names=protected_names,
                )
                return left + right
            self.warn(
                "Один абзац пропущен из-за некорректного ответа ИИ",
                detail=f"{stage_label}: пропущен абзац p_idx={sub_batch[0][2].get('p_idx')}",
            )
            self._proofread_unverified_paragraphs = getattr(self, "_proofread_unverified_paragraphs", 0) + 1
            return []

        raw_edits = data["edits"]
        self._proofread_ok_batches = getattr(self, "_proofread_ok_batches", 0) + 1

        grouped: dict[int, list[dict]] = {}
        for item in raw_edits:
            if not isinstance(item, dict):
                continue
            try:
                pid = int(item.get("paragraph_id"))
            except (TypeError, ValueError):
                continue
            if 0 <= pid < len(sub_batch):
                grouped.setdefault(pid, []).append(item)
        return [
            {"local_idx": pid, "item": sub_batch[pid], "edits": ed_list}
            for pid, ed_list in sorted(grouped.items())
        ]

    def _verify_review_edit_with_llm(
        self,
        client,
        model: str,
        paragraph: str,
        edit: dict,
        *,
        no_think: bool = True,
    ) -> bool:
        """Вторая проверка сомнительной правки в режиме «Полная»: допустима ли правка (да/нет)."""
        system = self._language_profile.verify_system_prompt()
        user = self._language_profile.verify_user_prompt(paragraph, edit)
        self._emit_event({
            "type": "ai_phase",
            "phase": "verify",
            "stage": "Проверка правки",
            "detail": "Перепроверяю спорную правку…",
        })
        res = self._ask_llm(
            client,
            model,
            system,
            user,
            stage_label=self._ui_t("Проверка правки", "Verify edit"),
            no_think=no_think,
            stage_effort=_STAGE_REASONING_EFFORT["verify"],
            json_schema=self._language_profile.PROOFREAD_VERIFY_JSON_SCHEMA,
            temperature=0.0,
            max_attempts=2,
            max_tokens=256 if no_think else 1024,
        )
        # Отсутствующий/некорректный ответ не должен автоматически принимать спорную правку.
        if not isinstance(res, dict) or "allow" not in res:
            return False
        return bool(res.get("allow"))

    def _verify_review_edits_batch_with_llm(
        self,
        client,
        model: str,
        items: list[tuple[str, dict]],
        *,
        no_think: bool = True,
        batch_size: int = VERIFY_EDIT_BATCH_SIZE,
    ) -> list[bool]:
        """Пакетная (по 40) проверка спорных правок; невалидный пакет — поэлементный фолбэк."""
        if not items:
            return []
        if client is None:
            return [False] * len(items)
        if len(items) == 1:
            para, ed = items[0]
            return [self._verify_review_edit_with_llm(client, model, para, ed, no_think=no_think)]

        chunk_sz = max(1, int(batch_size or VERIFY_EDIT_BATCH_SIZE))
        system = self._language_profile.verify_batch_system_prompt()

        def _verify_chunk(chunk_items: list[tuple[str, dict]]) -> list[bool]:
            rows: list[str] = []
            for idx, (para, ed) in enumerate(chunk_items):
                sp_b = str(ed.get("before") or "")
                sp_a = str(ed.get("after") or "")
                prop = para.replace(sp_b, sp_a, 1) if sp_b and para.count(sp_b) == 1 else para
                sent_b = common.extract_changed_sentence(para, prop, sp_b, sp_a)[0][:240]
                rows.append(
                    f"{idx}|({ed.get('category', '')}) «{sp_b}» → «{sp_a}» | {self._language_profile.context_label}: {sent_b}"
                )
            self._emit_event({
                "type": "ai_phase",
                "phase": "verify",
                "stage": f"Проверка правок ({len(chunk_items)})",
                "detail": f"Перепроверяю спорные правки ({len(chunk_items)})…",
            })
            res = self._ask_llm(
                client,
                model,
                system,
                "\n".join(rows),
                stage_label=self._ui_t(f"Проверка правок ({len(chunk_items)})", f"Verify edits ({len(chunk_items)})"),
                no_think=no_think,
                stage_effort=_STAGE_REASONING_EFFORT["verify"],
                json_schema=self._language_profile.PROOFREAD_VERIFY_BATCH_JSON_SCHEMA,
                temperature=0.0,
                max_attempts=2,
                max_tokens=(
                    max(256, min(1200, len(chunk_items) * 80 + 128))
                    if no_think
                    else 2048
                ),
            )
            decisions = [False] * len(chunk_items)
            known_ids: set[int] = set()
            if isinstance(res, dict) and isinstance(res.get("results"), list):
                for row in res["results"]:
                    if not isinstance(row, dict):
                        continue
                    try:
                        rid = int(row.get("id"))
                    except (TypeError, ValueError):
                        continue
                    if 0 <= rid < len(chunk_items) and "allow" in row:
                        decisions[rid] = bool(row.get("allow"))
                        known_ids.add(rid)
            # Отсутствующие/некорректные элементы пакета — фолбэк по одной правке
            # (невалидный ответ фолбэка трактуется как отказ, не как принятие).
            if len(known_ids) < len(chunk_items):
                for i, (para, ed) in enumerate(chunk_items):
                    if i in known_ids:
                        continue
                    decisions[i] = bool(
                        self._verify_review_edit_with_llm(
                            client, model, para, ed, no_think=no_think
                        )
                    )
            return decisions

        chunks = [items[i:i + chunk_sz] for i in range(0, len(items), chunk_sz)]
        worker_count = max(1, int(getattr(self, "_effective_concurrency", 1) or 1))
        chunk_results: list[list[bool]] = []
        if len(chunks) == 1 or worker_count <= 1:
            for chunk in chunks:
                self._check_stop()
                chunk_results.append(_verify_chunk(chunk))
        else:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(len(chunks), worker_count)
            ) as pool:
                futs = [pool.submit(_verify_chunk, chunk) for chunk in chunks]
                try:
                    chunk_results = [fut.result() for fut in futs]
                except Exception:
                    for fut in futs:
                        fut.cancel()
                    raise
        out: list[bool] = []
        for part in chunk_results:
            out.extend(part)
        return out

    @staticmethod
    def _build_arbiter_context(para: str, before: str, radius: int = 75) -> str:
        pos = para.find(before)
        if pos < 0:
            return para[: (2 * radius) + len(before)]
        left = max(0, pos - radius)
        right = min(len(para), pos + len(before) + radius)
        frag = para[left:right]
        if left > 0:
            frag = "… " + frag
        if right < len(para):
            frag = frag + " …"
        return frag

    def _arbitrate_pending_edits_with_llm(
        self,
        client,
        model: str,
        items: list[dict],
        *,
        batch_size: int = 45,
        no_think: bool = True,
    ) -> list[tuple[str, str]]:
        """Пакетный ИИ-арбитр для спорных правок: возвращает список (decision, reason)."""
        if not items or client is None:
            return [("review", str(it.get("reason") or "")) for it in (items or [])]

        chunk_sz = max(10, min(50, int(batch_size or ARBITER_BATCH_SIZE)))
        system = self._language_profile.arbiter_system_prompt()
        out: list[tuple[str, str]] = [("review", str(it.get("reason") or "")) for it in items]
        total = len(items)
        chunk_descs = [
            (start, items[start:min(total, start + chunk_sz)])
            for start in range(0, total, chunk_sz)
        ]

        def _run_arbiter_chunk(desc):
            start, chunk = desc
            end = start + len(chunk)
            rows: list[str] = []
            for local_id, it in enumerate(chunk):
                ctx = self._build_arbiter_context(
                    str(it.get("base_para") or ""),
                    str(it.get("span_b") or ""),
                    radius=75,
                )
                rows.append(
                    f"{local_id}|[{it.get('category', '')}] «{it.get('span_b', '')}» → «{it.get('span_a', '')}» | {self._language_profile.context_label}: {ctx}"
                )
            self._emit_event({
                "type": "ai_phase",
                "phase": "verify",
                "stage": f"ИИ-арбитр ({start + 1}–{end}/{total})",
                "detail": f"ИИ-арбитр разбирает спорные правки ({start + 1}–{end} из {total})…",
            })
            res = self._ask_llm(
                client,
                model,
                system,
                "\n".join(rows),
                stage_label=self._ui_t(f"ИИ-арбитр ({start + 1}–{end}/{total})", f"AI arbiter ({start + 1}–{end}/{total})"),
                no_think=bool(no_think),
                stage_effort=_STAGE_REASONING_EFFORT["arbiter"],
                json_schema=self._language_profile.PROOFREAD_ARBITER_JSON_SCHEMA,
                temperature=0.0,
                max_attempts=2,
                max_tokens=max(512, min(2400, len(chunk) * 32 + 160)),
            )
            return start, common.parse_arbiter_response(res, len(chunk))

        worker_count = max(1, int(getattr(self, "_effective_concurrency", 1) or 1))
        parsed_chunks: list[tuple[int, dict]] = []
        if len(chunk_descs) == 1 or worker_count <= 1:
            for desc in chunk_descs:
                self._check_stop()
                parsed_chunks.append(_run_arbiter_chunk(desc))
        else:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(len(chunk_descs), worker_count)
            ) as pool:
                futs = [pool.submit(_run_arbiter_chunk, desc) for desc in chunk_descs]
                try:
                    parsed_chunks = [fut.result() for fut in futs]
                except Exception:
                    for fut in futs:
                        fut.cancel()
                    raise
        for start, parsed in parsed_chunks:
            chunk = items[start:min(total, start + chunk_sz)]
            for local_id, (dec, arb_reason) in parsed.items():
                if 0 <= local_id < len(chunk):
                    fallback_r = str(chunk[local_id].get("reason") or "")
                    out[start + local_id] = (dec, arb_reason or fallback_r)

        return out

    def proofread_text(
        self,
        root,
        client,
        model,
        *,
        apply_live: bool = True,
        tree=None,
        stats: dict | None = None,
        progress_range: tuple[float, float] | None = None,
        batch_size: int = 0,
        batch_char_budget: int = 0,
        max_paragraphs: int = 0,
        ai_concurrency: int = 0,
        proofread_mode: str = "smart",
        fast_no_think: bool = True,
        source_path: Path | None = None,
        checkpoint_dir: Path | None = None,
        user_dictionary: list[str] | None = None,
        excluded_auto_terms: list[str] | None = None,
        excluded_auto_terms_provider=None,
        verify_review_edits: bool = True,
        ai_arbiter_enabled: bool = True,
        arbiter_threshold: int = 15,
        concurrency: int = 1,
        preprocess_fingerprint: str | None = None,
        preliminary_stages: list[str] | None = None,
        preset_sig_override: str | None = None,
        resume_snapshot_restored: bool | None = None,
        enabled_stages: list[str] | None = None,
        clear_checkpoint_on_done: bool = True,
    ) -> int:
        """Побатчевая ИИ-корректура: офлайн-проход, редкие OOV, пакетная 2-я проверка и чекпоинты."""
        if not self._language_profile.allow_proofread:
            return 0
        mode = "full" if str(proofread_mode or "smart").lower() == "full" else "smart"
        self._proofread_checkpoint_payload = None
        client_base_url = str(getattr(client, "base_url", "") or "").strip() if client is not None else ""
        self._configure_runtime(
            model,
            base_url=client_base_url or self._active_base_url,
            provider_id=self._active_provider_id,
            char_budget=batch_char_budget,
            max_paragraphs=max_paragraphs,
            batch_size=batch_size,
            ai_concurrency=ai_concurrency,
            concurrency=concurrency,
        )
        workers = max(1, int(self._effective_concurrency or 1))
        preset_sig = preset_sig_override or make_checkpoint_preset_sig(
            mode,
            batch_size,
            custom_dictionary=user_dictionary,
            verify_review_edits=verify_review_edits,
            ai_arbiter_enabled=ai_arbiter_enabled,
            arbiter_threshold=arbiter_threshold,
            concurrency=workers,
        )
        if not preset_sig_override:
            preset_sig = self._profile_signature(preset_sig)
        if not getattr(self, "_checkpoint_runtime_active", False):
            self._init_checkpoint_runtime()
            self._checkpoint_runtime_active = True
        if resume_snapshot_restored is not None:
            self._resume_snapshot_restored = bool(resume_snapshot_restored)
        self._collect_offline_edits = True
        ctx_map = build_paragraph_context_map(root)
        all_cands: list[tuple[etree._Element, str, dict]] = []
        _svc_idx = common.service_paragraph_indices([(q.text or "") for q in ctx_map])
        for _pos, (p, info) in enumerate(ctx_map.items()):
            if _pos in _svc_idx:
                continue
            in_notes = any(
                _local_name(a.tag) == "body" and (a.get("name") or "").strip().lower() == "notes"
                for a in p.iterancestors()
            )
            if in_notes:
                continue
            if any(_local_name(a.tag) in _PROOFREAD_SKIP_ANCESTORS for a in p.iterancestors()):
                continue
            txt = (p.text or "").strip()
            if self._language_profile.protected_text(txt):
                continue
            if len(txt) >= 8:
                all_cands.append((p, txt, info))
        if not all_cands:
            self._collect_offline_edits = False
            return 0

        _base_excluded = self._language_profile.normalize_excluded_terms(excluded_auto_terms)

        def _current_excluded_terms() -> list[str]:
            if callable(excluded_auto_terms_provider):
                try:
                    return self._language_profile.normalize_excluded_terms(excluded_auto_terms_provider())
                except Exception:
                    pass
            return list(_base_excluded)

        raw_protected_forms, raw_book_proper_nouns = self._language_profile.vocab_terms(
            [t for _, t, _ in all_cands],
            user_terms=user_dictionary,
        )
        ckpt = (
            load_proofread_checkpoint(
                source_path,
                mode,
                checkpoint_dir=checkpoint_dir,
                preset_sig=preset_sig,
                preprocess_fingerprint=preprocess_fingerprint,
            )
            if source_path is not None
            else None
        )
        if ckpt and ckpt.get("language_profile", "ru") != self._language_profile.code:
            ckpt = None
        if isinstance(ckpt, dict):
            saved_auto_names = [
                str(x).strip()
                for x in (ckpt.get("auto_dictionary") or ckpt.get("book_proper_nouns") or [])
                if str(x or "").strip()
            ]
            if saved_auto_names:
                raw_book_proper_nouns = list(dict.fromkeys(saved_auto_names))
            if not getattr(self, "_resume_usage_merged", False):
                self._merge_usage_snapshot(ckpt.get("usage") or ckpt.get("ai_usage"))
                self._resume_usage_merged = True
            self._merge_offline_records_from_checkpoint(ckpt)
        applied_excluded_keys = {
            self._language_profile.normalize_term_key(x) for x in _current_excluded_terms()
        }
        protected_forms, book_proper_nouns = self._language_profile.apply_excluded_auto_terms(
            raw_protected_forms,
            raw_book_proper_nouns,
            _current_excluded_terms(),
            user_terms=user_dictionary,
        )
        if stats is not None:
            stats["book_proper_nouns"] = book_proper_nouns
        self._emit_event({"type": "book_dictionary", "names": book_proper_nouns})

        def _refresh_auto_dictionary_filter() -> None:
            nonlocal protected_forms, book_proper_nouns, applied_excluded_keys
            cur = _current_excluded_terms()
            cur_keys = {self._language_profile.normalize_term_key(x) for x in cur}
            if cur_keys == applied_excluded_keys:
                return
            protected_forms, book_proper_nouns = self._language_profile.apply_excluded_auto_terms(
                raw_protected_forms,
                raw_book_proper_nouns,
                cur,
                user_terms=user_dictionary,
            )
            applied_excluded_keys = cur_keys
            if stats is not None:
                stats["book_proper_nouns"] = book_proper_nouns
            self._emit_event({"type": "book_dictionary", "names": book_proper_nouns})

        is_legacy_ckpt = bool(
            ckpt
            and not ckpt.get("offline_prepass_done")
            and 0 < int(ckpt.get("completed_batches", 0)) < max(1, int(ckpt.get("total_batches", 1)))
        )
        skip_offline_prepass = bool(
            getattr(self, "_resume_snapshot_restored", False)
            and isinstance(ckpt, dict)
            and ckpt.get("offline_prepass_done")
        )

        total_fixed = 0

        def _emit_proofread_card(
            *,
            el_info: dict,
            b_para: str,
            a_para: str,
            span_b: str,
            span_a: str,
            category: str,
            reason: str,
            confidence: str,
            decision: str,
        ) -> None:
            b_html, a_html = render_inline_word_diff(b_para, a_para)
            sb, sa = common.extract_changed_sentence(b_para, a_para, span_b, span_a)
            sb_h, sa_h = render_inline_word_diff(sb, sa)
            reason = self._language_profile.edit_reason(reason, category)
            g_key, g_lbl = self._language_profile.group_for_edit(category, reason, span_b, span_a)
            self._emit_event({
                "type": "edit",
                "kind": "proofread",
                "category": category,
                "confidence": confidence,
                "decision": decision,
                "reason": reason,
                "summary": reason,
                "group_key": g_key,
                "group_label": g_lbl,
                "before": b_para,
                "after": a_para,
                "span_before": span_b,
                "span_after": span_a,
                "before_html": b_html,
                "after_html": a_html,
                "sentence_before": sb,
                "sentence_after": sa,
                "sentence_before_html": sb_h,
                "sentence_after_html": sa_h,
                "search_text": a_para[:55],
                "chapter": el_info["chapter"],
                "p_idx": el_info["p_idx"],
                "native_ref": el_info.get("native_ref") or "",
                "context_before": el_info["context_before"],
                "context_after": el_info["context_after"],
                "revertible": True,
            })

        # 1) Мгновенный офлайн-проход для 100%-однозначных склеек («из за → из-за» и др.)
        if not is_legacy_ckpt and not skip_offline_prepass:
            offline_fixed = 0
            last_off_txt = ""
            for idx, (el, txt, info) in enumerate(all_cands):
                off_edits = self._language_profile.find_offline_confident_edits(txt, protected_forms)
                if not off_edits:
                    continue
                cur_txt = txt
                para_changed = False
                for ed in off_edits:
                    sp_b = str(ed.get("before") or "")
                    sp_a = str(ed.get("after") or "")
                    if not sp_b or cur_txt.count(sp_b) != 1 or sp_b == sp_a:
                        continue
                    next_txt = cur_txt.replace(sp_b, sp_a, 1)
                    reason_s = str(ed.get("reason") or "Слитно или через дефис")
                    el.text = next_txt
                    para_changed = True
                    _emit_proofread_card(
                        el_info=info,
                        b_para=cur_txt,
                        a_para=next_txt,
                        span_b=sp_b,
                        span_a=sp_a,
                        category=str(ed.get("category") or self._language_profile.spacing_category),
                        reason=reason_s,
                        confidence="confident",
                        decision="accepted",
                    )
                    cur_txt = next_txt
                if para_changed and cur_txt != txt:
                    all_cands[idx] = (el, cur_txt, info)
                    offline_fixed += 1
                    total_fixed += 1
                    last_off_txt = cur_txt
            if offline_fixed:
                if stats is not None:
                    stats["text_corrected"] = stats.get("text_corrected", 0) + offline_fixed
                    stats["paragraphs_fixed"] = stats.get("paragraphs_fixed", 0) + offline_fixed
                    self._emit_event({"type": "stats", "stats": dict(stats)})
                if apply_live and tree is not None and stats is not None and last_off_txt:
                    self._emit_preview(
                        "В работе: быстрая очистка слов",
                        tree,
                        stats,
                        highlight_text=last_off_txt,
                    )
                self.info(f"Быстрый офлайн-проход: исправлено абзацев ({offline_fixed})")

        if mode == "smart":
            rare_oov = self._language_profile.rare_oov_words([t for _, t, _ in all_cands], protected_forms)
            cands = [
                item
                for item in all_cands
                if self._language_profile.is_suspicious_paragraph(item[1], rare_oov_words=rare_oov)
            ]
            self.info(f"Умный фильтр корректуры: отобрано {len(cands)} из {len(all_cands)} абзацев")
            if not cands:
                self._collect_offline_edits = False
                self._checkpoint_runtime_active = False
                if source_path is not None and clear_checkpoint_on_done:
                    clear_proofread_checkpoint(
                        source_path,
                        checkpoint_dir=checkpoint_dir,
                        preset_sig=preset_sig,
                        pipeline_mode=getattr(self, "_ckpt_pipeline_mode", None),
                    )
                return total_fixed
        else:
            cands = all_cands

        policy_now = self._runtime_policy or self._resolve_stage_policy(model)
        batches: list[list[tuple[etree._Element, str, dict]]] = pack_paragraphs_by_budget(
            cands,
            char_budget=int(policy_now.char_budget or 0),
            max_paragraphs=int(policy_now.max_paragraphs or 0),
        )

        system = self._language_profile.proofread_system_prompt()
        # Автословарь фиксируется снимком на этап и попадает в единый system-префикс
        # (побайтово одинаковый для всех батчей); live-фильтры/guard работают отдельно.
        auto_dict_block = build_auto_dictionary_system_block(book_proper_nouns, self._language_profile)
        if auto_dict_block:
            system = f"{system.rstrip()}\n\n{auto_dict_block}"

        total_batches = len(batches)
        total_paras = sum(len(b) for b in batches)
        self._proofread_total_paragraphs = int(getattr(self, "_proofread_total_paragraphs", 0) or 0) + total_paras
        paras_before_batch: dict[int, int] = {}
        _acc_p = 0
        for _bi, _b in enumerate(batches, 1):
            paras_before_batch[_bi] = _acc_p
            _acc_p += len(_b)

        completed_batches = 0
        applied_map: dict[str, dict] = {}
        pending_records: list[dict] = []
        deferred_pending: list[dict] = []
        cands_by_p_idx = {info["p_idx"]: (el, txt, info) for el, txt, info in all_cands}
        stages_to_mark = list(preliminary_stages or [])
        if not stages_to_mark and isinstance(ckpt, dict):
            stages_to_mark = [str(s) for s in (ckpt.get("completed_stages") or []) if str(s)]
        eff_enabled_stages = list(enabled_stages or [])
        if not eff_enabled_stages and isinstance(ckpt, dict):
            eff_enabled_stages = [
                str(s) for s in (ckpt.get("enabled_stages") or []) if str(s)
            ]
        eff_enabled_stages = eff_enabled_stages or None

        def _overall_progress_for(completed: int) -> float:
            done_now = (
                max(0, min(int(completed), int(total_batches)))
                if total_batches > 0
                else 0
            )
            frac_now = (done_now / total_batches) if total_batches > 0 else 0.0
            return compute_overall_progress(
                stages_to_mark,
                enabled_stages=eff_enabled_stages,
                current_stage="proofread",
                stage_fraction=frac_now,
                proofread_done=done_now,
                proofread_total=total_batches,
            )

        def _save_proofread_ckpt(completed: int) -> None:
            if source_path is None:
                return
            done_now = (
                max(0, min(int(completed), int(total_batches)))
                if total_batches > 0
                else 0
            )
            cur_frac = (done_now / total_batches) if total_batches > 0 else 0.0
            overall_pct = _overall_progress_for(done_now)
            self._sync_progress_floor(overall_pct / 100.0)
            usage_snap = self.get_usage_snapshot()
            extra = {
                **self._language_fields(),
                "offline_prepass_done": True,
                "applied": copy.deepcopy(applied_map),
                "pending": copy.deepcopy(pending_records),
                "completed_batch_indexes": list(range(1, int(completed) + 1)),
                "source_path": str(source_path),
            }
            if self._prelim_stats_snapshot is not None:
                extra["prelim_stats"] = copy.deepcopy(self._prelim_stats_snapshot)
            data = update_checkpoint_progress(
                source_path,
                checkpoint_dir,
                preset_sig=preset_sig,
                mode=mode,
                preprocess_fingerprint=preprocess_fingerprint,
                completed_stages=stages_to_mark,
                set_edits=copy.deepcopy(self._offline_edits),
                auto_dictionary=list(book_proper_nouns or []),
                replace_auto_dictionary=False,
                set_usage=copy.deepcopy(usage_snap),
                completed_batches=int(completed),
                total_batches=total_batches,
                batch_index=int(completed) if int(completed) > 0 else None,
                chunk_index=int(completed),
                overall_pct=overall_pct,
                enabled_stages=eff_enabled_stages,
                current_stage="proofread",
                stage_fraction=cur_frac,
                extra=extra,
            )
            if isinstance(data, dict):
                self._proofread_checkpoint_payload = copy.deepcopy(data)

        def _save_boundary_checkpoint() -> None:
            """Снапшот и накопленные офлайн-данные до старта первой порции ИИ."""
            if source_path is None:
                return
            resumed_done = 0
            if isinstance(ckpt, dict) and total_batches > 0:
                try:
                    ck_total = int(ckpt.get("total_batches") or 0)
                    ck_done = max(0, int(ckpt.get("completed_batches") or 0))
                except (TypeError, ValueError):
                    ck_total, ck_done = 0, 0
                if ck_total == total_batches:
                    resumed_done = min(ck_done, total_batches)
            overall_pct = _overall_progress_for(resumed_done)
            self._sync_progress_floor(overall_pct / 100.0)
            extra = {
                **self._language_fields(),
                "offline_prepass_done": True,
                "source_path": str(source_path),
            }
            if self._prelim_stats_snapshot is not None:
                extra["prelim_stats"] = copy.deepcopy(self._prelim_stats_snapshot)
            data = update_checkpoint_progress(
                source_path,
                checkpoint_dir,
                preset_sig=preset_sig,
                mode=mode,
                preprocess_fingerprint=preprocess_fingerprint,
                completed_stages=stages_to_mark,
                set_edits=copy.deepcopy(self._offline_edits),
                auto_dictionary=list(book_proper_nouns or []),
                replace_auto_dictionary=False,
                set_usage=copy.deepcopy(self.get_usage_snapshot()),
                total_batches=total_batches,
                overall_pct=overall_pct,
                enabled_stages=eff_enabled_stages,
                current_stage="proofread",
                stage_fraction=(resumed_done / total_batches) if total_batches > 0 else 0.0,
                extra=extra,
            )
            try:
                xml_text = self._serialize_tree_with_binaries(root.getroottree())
                save_checkpoint_snapshot(
                    source_path,
                    _CHECKPOINT_SNAPSHOT_STAGE,
                    xml_text,
                    checkpoint_dir=checkpoint_dir,
                    preset_sig=preset_sig,
                    update_metadata=True,
                )
            except Exception:
                pass
            if isinstance(data, dict):
                self._proofread_checkpoint_payload = copy.deepcopy(data)

        def _batch_chapter(b_list) -> str:
            for _, _, _inf in b_list:
                ch = str(_inf.get("chapter") or "").strip()
                if ch and ch != "Общее":
                    return ch
            for _, _, _inf in b_list:
                ch = str(_inf.get("chapter") or "").strip()
                if ch:
                    return ch
            return ""

        if stats is not None:
            self._prelim_stats_snapshot = {
                k: int(stats.get(k, 0) or 0) for k in _PRELIM_STATS_KEYS
            }
        _save_boundary_checkpoint()
        self._collect_offline_edits = False

        if (
            ckpt
            and int(ckpt.get("total_batches", 0)) == total_batches
            and 0 < int(ckpt.get("completed_batches", 0)) <= total_batches
        ):
            completed_batches = int(ckpt["completed_batches"])
            if not getattr(self, "_resume_usage_merged", False):
                self._merge_usage_snapshot(ckpt.get("usage") or ckpt.get("ai_usage"))
                self._resume_usage_merged = True
            saved_applied = ckpt.get("applied") or {}
            cands_by_text: dict[str, list[tuple[int, etree._Element, str, dict]]] = {}
            for el_c, txt_c, info_c in all_cands:
                cands_by_text.setdefault(txt_c, []).append((int(info_c["p_idx"]), el_c, txt_c, info_c))
            used_restored_p_idx: set[int] = set()
            restored_cnt = 0
            missed_cnt = 0
            for p_idx_str, rec in saved_applied.items():
                try:
                    p_idx_i = int(p_idx_str)
                except (TypeError, ValueError):
                    continue
                if not isinstance(rec, dict):
                    continue
                b_txt = str(rec.get("before") or "")
                a_txt = str(rec.get("after") or "")
                if not b_txt or not a_txt or a_txt == b_txt:
                    continue
                chosen = None
                direct = cands_by_p_idx.get(p_idx_i)
                if direct and p_idx_i not in used_restored_p_idx and direct[1] == b_txt:
                    chosen = direct
                else:
                    # Fallback при сдвиге p_idx: ищем ближайший неиспользованный абзац с точным текстом before.
                    text_matches = [
                        cand for cand in (cands_by_text.get(b_txt) or [])
                        if cand[0] not in used_restored_p_idx
                    ]
                    if text_matches:
                        best = min(text_matches, key=lambda item: abs(item[0] - p_idx_i))
                        chosen = (best[1], best[2], best[3])
                if chosen is None:
                    missed_cnt += 1
                    continue
                el, _cur_txt, info = chosen
                actual_p_idx = int(info["p_idx"])
                used_restored_p_idx.add(actual_p_idx)
                el.text = a_txt
                applied_map[str(actual_p_idx)] = dict(rec)
                restored_cnt += 1
                total_fixed += 1
                saved_spans = rec.get("edits") if isinstance(rec.get("edits"), list) else []
                emitted_multi = False
                if saved_spans:
                    step_txt = b_txt
                    step_cards: list[tuple[str, str, str, str, str, str]] = []
                    all_spans_ok = True
                    for sp in saved_spans:
                        if not isinstance(sp, dict):
                            all_spans_ok = False
                            break
                        sp_b = str(sp.get("span_before") or "")
                        sp_a = str(sp.get("span_after") or "")
                        if not sp_b or step_txt.count(sp_b) != 1 or sp_b == sp_a:
                            all_spans_ok = False
                            break
                        nxt_step = step_txt.replace(sp_b, sp_a, 1)
                        step_cards.append((
                            step_txt,
                            nxt_step,
                            sp_b,
                            sp_a,
                            str(sp.get("category") or rec.get("category") or self._language_profile.punctuation_category),
                            str(sp.get("reason") or rec.get("reason") or "Корректура"),
                        ))
                        step_txt = nxt_step
                    if all_spans_ok and step_txt == a_txt and step_cards:
                        for b_s, a_s, sb_s, sa_s, cat_s, rsn_s in step_cards:
                            _emit_proofread_card(
                                el_info=info,
                                b_para=b_s,
                                a_para=a_s,
                                span_b=sb_s,
                                span_a=sa_s,
                                category=cat_s,
                                reason=rsn_s,
                                confidence="confident",
                                decision="accepted",
                            )
                        emitted_multi = True
                if not emitted_multi:
                    _emit_proofread_card(
                        el_info=info,
                        b_para=b_txt,
                        a_para=a_txt,
                        span_b=str(rec.get("span_before") or b_txt),
                        span_a=str(rec.get("span_after") or a_txt),
                        category=str(rec.get("category") or self._language_profile.punctuation_category),
                        reason=str(rec.get("reason") or "Корректура"),
                        confidence="confident",
                        decision="accepted",
                    )
            if missed_cnt > 0:
                self.warn(
                    f"При продолжении не удалось восстановить часть правок: {missed_cnt} из {len(saved_applied)}",
                    detail="Текст некоторых абзацев изменился по сравнению с чекпоинтом",
                )
            saved_pending = ckpt.get("pending") or []
            if isinstance(saved_pending, list):
                for rec in saved_pending:
                    if not isinstance(rec, dict):
                        continue
                    try:
                        p_idx_i = int(rec.get("p_idx"))
                    except (TypeError, ValueError):
                        continue
                    sp_b = str(rec.get("span_before") or "")
                    sp_a = str(rec.get("span_after") or "")
                    if not sp_b or not sp_a:
                        continue
                    target = cands_by_p_idx.get(p_idx_i)
                    matched_pending = None
                    if target is not None:
                        el_p, _, info_p = target
                        cur_para_p = " ".join((el_p.text or "").split()).strip()
                        if cur_para_p.count(sp_b) == 1:
                            matched_pending = (el_p, cur_para_p, info_p)
                    if matched_pending is None:
                        # Fallback-поиск ближайшего абзаца с точным совпадением before или span_before.
                        rec_before = str(rec.get("before") or "")
                        if rec_before and rec_before in cands_by_text:
                            best_p = min(cands_by_text[rec_before], key=lambda item: abs(item[0] - p_idx_i))
                            cur_para_p = " ".join((best_p[1].text or "").split()).strip()
                            if cur_para_p.count(sp_b) == 1:
                                matched_pending = (best_p[1], cur_para_p, best_p[3])
                    if matched_pending is None:
                        continue
                    el, cur_para, info = matched_pending
                    rec_out = dict(rec)
                    rec_out["p_idx"] = info["p_idx"]
                    pending_records.append(rec_out)
                    prop_para = cur_para.replace(sp_b, sp_a, 1)
                    _emit_proofread_card(
                        el_info=info,
                        b_para=cur_para,
                        a_para=prop_para,
                        span_b=sp_b,
                        span_a=sp_a,
                        category=str(rec.get("category") or self._language_profile.punctuation_category),
                        reason=str(rec.get("reason") or "Проверьте правку"),
                        confidence="review",
                        decision="pending",
                    )
                    if stats is not None:
                        stats["review_pending"] = stats.get("review_pending", 0) + 1
            if stats is not None and (restored_cnt or pending_records):
                stats["text_corrected"] = stats.get("text_corrected", 0) + restored_cnt
                stats["paragraphs_fixed"] = stats.get("paragraphs_fixed", 0) + restored_cnt
                self._emit_event({"type": "stats", "stats": dict(stats)})
            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * (completed_batches / max(total_batches, 1)))
            if completed_batches >= total_batches:
                self.info(
                    f"Корректура уже завершена ({completed_batches} из {total_batches}), "
                    f"восстановлено правок: {restored_cnt}"
                )
            else:
                self.info(
                    f"Продолжение корректуры с шага {completed_batches + 1} из {total_batches} "
                    f"(восстановлено правок: {restored_cnt})"
                )

        b_cursor = completed_batches + 1
        warmed_up = False  # первый реальный батч этапа — последовательно, до запуска пула
        while b_cursor <= total_batches:
            _refresh_auto_dictionary_filter()
            step = 1 if (workers > 1 and not warmed_up) else workers
            chunk_ids = list(range(b_cursor, min(total_batches + 1, b_cursor + step)))
            b_cursor += len(chunk_ids)
            self._check_stop()

            if len(chunk_ids) == 1:
                b0 = chunk_ids[0]
                batch0 = batches[b0 - 1]
                self._emit_event({
                    "type": "batch",
                    "stage_id": "proofread",
                    "stage_label": self._ui_t("Корректура текста", "Proofreading"),
                    "batch_idx": b0,
                    "batch_total": total_batches,
                    "paragraphs_done": paras_before_batch.get(b0, 0),
                    "paragraphs_in_batch": len(batch0),
                    "paragraphs_total": total_paras,
                    "chapter": _batch_chapter(batch0),
                    "detail": f"Вычитка {len(batch0)} абзацев…",
                })
                if progress_range is not None:
                    p0, p1 = progress_range
                    self._progress(p0 + (p1 - p0) * ((b0 - 1) / max(total_batches, 1)))
                t_b = time.perf_counter()
                parsed_by_bid = {
                    b0: self._ask_proofread_batch_with_split(
                        client,
                        model,
                        system,
                        batch0,
                        stage_label=self._ui_t(f"Корректура ({b0}/{total_batches})", f"Proofreading ({b0}/{total_batches})"),
                        no_think=fast_no_think,
                        protected_names=book_proper_nouns,
                    )
                }
                self._emit_event({
                    "type": "batch_done",
                    "stage_id": "proofread",
                    "batch_idx": b0,
                    "batch_total": total_batches,
                    "paragraphs_done": paras_before_batch.get(b0, 0) + len(batch0),
                    "paragraphs_total": total_paras,
                    "duration": time.perf_counter() - t_b,
                })
            else:
                chunk_paras = sum(len(batches[i - 1]) for i in chunk_ids)
                self._emit_event({
                    "type": "batch",
                    "stage_id": "proofread",
                    "stage_label": self._ui_t("Корректура текста", "Proofreading"),
                    "batch_idx": chunk_ids[0],
                    "batch_total": total_batches,
                    "paragraphs_done": paras_before_batch.get(chunk_ids[0], 0),
                    "paragraphs_in_batch": chunk_paras,
                    "paragraphs_total": total_paras,
                    "chapter": _batch_chapter(batches[chunk_ids[0] - 1]),
                    "detail": f"Параллельная вычитка ({chunk_ids[0]}–{chunk_ids[-1]} из {total_batches})…",
                })
                if progress_range is not None:
                    p0, p1 = progress_range
                    self._progress(p0 + (p1 - p0) * ((chunk_ids[0] - 1) / max(total_batches, 1)))
                t_chunk = time.perf_counter()
                parsed_by_bid = {}
                with concurrent.futures.ThreadPoolExecutor(max_workers=len(chunk_ids)) as pool:
                    futs = {
                        b_i: pool.submit(
                            self._ask_proofread_batch_with_split,
                            client,
                            model,
                            system,
                            batches[b_i - 1],
                            stage_label=self._ui_t(f"Корректура ({b_i}/{total_batches})", f"Proofreading ({b_i}/{total_batches})"),
                            no_think=fast_no_think,
                            protected_names=book_proper_nouns,
                        )
                        for b_i in chunk_ids
                    }
                    try:
                        for b_i in chunk_ids:
                            parsed_by_bid[b_i] = futs[b_i].result()
                    except Exception:
                        for fut in futs.values():
                            fut.cancel()
                        raise
                avg_dur = max(0.05, (time.perf_counter() - t_chunk) / len(chunk_ids))
                for b_i in chunk_ids:
                    self._emit_event({
                        "type": "batch_done",
                        "stage_id": "proofread",
                        "batch_idx": b_i,
                        "batch_total": total_batches,
                        "paragraphs_done": paras_before_batch.get(b_i, 0) + len(batches[b_i - 1]),
                        "paragraphs_total": total_paras,
                        "duration": avg_dur,
                    })

            for b_idx in chunk_ids:
                guard_before = int(stats.get("guard_rejected", 0) or 0) if stats is not None else 0
                parsed_groups = parsed_by_bid.get(b_idx) or []
                prepared_groups: list[dict] = []
                batch_verify_items: list[tuple[int, int, str, dict]] = []

                for grp in parsed_groups:
                    el, orig_txt, info = grp["item"]
                    base_para = " ".join((el.text or orig_txt).split()).strip()
                    guarded_edits, rejected_guard = self._language_profile.filter_paragraph_edits(
                        base_para, grp["edits"], protected_forms
                    )
                    if rejected_guard and stats is not None:
                        stats["guard_rejected"] = stats.get("guard_rejected", 0) + len(rejected_guard)
                    if not guarded_edits:
                        continue
                    confident_list: list[dict] = []
                    raw_review_list: list[dict] = []
                    for ed in guarded_edits:
                        if self._language_profile.classify_edit_confidence(base_para, ed, protected_forms=protected_forms) == "confident":
                            confident_list.append(ed)
                        else:
                            r_idx = len(raw_review_list)
                            raw_review_list.append(ed)
                            batch_verify_items.append((len(prepared_groups), r_idx, base_para, ed))
                    prepared_groups.append({
                        "el": el,
                        "info": info,
                        "base_para": base_para,
                        "confident": confident_list,
                        "raw_review": raw_review_list,
                        "rejected_review": set(),
                    })

                if mode == "full" and verify_review_edits and batch_verify_items:
                    decisions = self._verify_review_edits_batch_with_llm(
                        client,
                        model,
                        [(bp, ed) for _, _, bp, ed in batch_verify_items],
                        no_think=fast_no_think,
                    )
                    for (pg_idx, r_idx, _, _), allowed in zip(batch_verify_items, decisions):
                        if not allowed:
                            prepared_groups[pg_idx]["rejected_review"].add(r_idx)
                            if stats is not None:
                                stats["second_check_rejected"] = stats.get("second_check_rejected", 0) + 1

                batch_applied = 0
                last_fixed_txt = ""
                batch_emitted_any = False
                for pg_item in prepared_groups:
                    el = pg_item["el"]
                    info = pg_item["info"]
                    base_para = pg_item["base_para"]
                    cur_txt = base_para
                    para_changed_confident = False
                    last_reason_conf = ""
                    last_span_b_conf = ""
                    last_span_a_conf = ""
                    last_cat_conf = self._language_profile.punctuation_category
                    para_spans_conf: list[dict] = []
                    for ed in pg_item["confident"]:
                        sp_b = str(ed.get("before") or "")
                        sp_a = str(ed.get("after") or "")
                        if not sp_b or cur_txt.count(sp_b) != 1 or sp_b == sp_a:
                            continue
                        next_txt = cur_txt.replace(sp_b, sp_a, 1)
                        cat_c = str(ed.get("category") or self._language_profile.punctuation_category)
                        reason_s = str(ed.get("reason") or "").strip() or str(ed.get("category") or "Корректура").capitalize()
                        el.text = next_txt
                        para_changed_confident = True
                        last_reason_conf = reason_s
                        last_span_b_conf = sp_b
                        last_span_a_conf = sp_a
                        last_cat_conf = cat_c
                        para_spans_conf.append({
                            "span_before": sp_b,
                            "span_after": sp_a,
                            "category": cat_c,
                            "reason": reason_s,
                        })
                        batch_emitted_any = True
                        _emit_proofread_card(
                            el_info=info,
                            b_para=cur_txt,
                            a_para=next_txt,
                            span_b=sp_b,
                            span_a=sp_a,
                            category=cat_c,
                            reason=reason_s,
                            confidence="confident",
                            decision="accepted",
                        )
                        cur_txt = next_txt

                    if para_changed_confident and cur_txt != base_para:
                        batch_applied += 1
                        total_fixed += 1
                        last_fixed_txt = cur_txt
                        p_key = str(info["p_idx"])
                        prev_rec = applied_map.get(p_key)
                        orig_before = (
                            str(prev_rec.get("before") or base_para)
                            if isinstance(prev_rec, dict)
                            else base_para
                        )
                        prev_spans = (
                            list(prev_rec.get("edits") or [])
                            if isinstance(prev_rec, dict) and isinstance(prev_rec.get("edits"), list)
                            else []
                        )
                        applied_map[p_key] = {
                            "before": orig_before,
                            "after": cur_txt,
                            "span_before": last_span_b_conf or orig_before,
                            "span_after": last_span_a_conf or cur_txt,
                            "category": last_cat_conf,
                            "reason": last_reason_conf or "Корректура",
                            "edits": prev_spans + para_spans_conf,
                        }

                    for r_idx, ed in enumerate(pg_item["raw_review"]):
                        if r_idx in pg_item["rejected_review"]:
                            continue
                        sp_b = str(ed.get("before") or "")
                        sp_a = str(ed.get("after") or "")
                        if not sp_b or cur_txt.count(sp_b) != 1 or sp_b == sp_a:
                            continue
                        prop_txt = cur_txt.replace(sp_b, sp_a, 1)
                        reason_s = str(ed.get("reason") or "").strip() or "Проверьте правку"
                        cat_s = str(ed.get("category") or self._language_profile.typo_category)
                        pending_records.append({
                            "p_idx": info["p_idx"],
                            "before": cur_txt,
                            "span_before": sp_b,
                            "span_after": sp_a,
                            "category": cat_s,
                            "reason": reason_s,
                        })
                        if bool(ai_arbiter_enabled) and client is not None:
                            deferred_pending.append({
                                "el": el,
                                "info": info,
                                "base_para": cur_txt,
                                "span_b": sp_b,
                                "span_a": sp_a,
                                "category": cat_s,
                                "reason": reason_s,
                            })
                        else:
                            batch_emitted_any = True
                            if stats is not None:
                                stats["review_pending"] = stats.get("review_pending", 0) + 1
                            _emit_proofread_card(
                                el_info=info,
                                b_para=cur_txt,
                                a_para=prop_txt,
                                span_b=sp_b,
                                span_a=sp_a,
                                category=cat_s,
                                reason=reason_s,
                                confidence="review",
                                decision="pending",
                            )

                if source_path is not None:
                    _save_proofread_ckpt(b_idx)

                guard_delta = (int(stats.get("guard_rejected", 0) or 0) - guard_before) if stats is not None else 0
                if batch_applied or batch_emitted_any or guard_delta > 0:
                    if stats is not None:
                        stats["text_corrected"] = stats.get("text_corrected", 0) + batch_applied
                        stats["paragraphs_fixed"] = stats.get("paragraphs_fixed", 0) + batch_applied
                        self._emit_event({"type": "stats", "stats": dict(stats)})
                    if apply_live and tree is not None and stats is not None and last_fixed_txt:
                        self._emit_preview(
                            f"В работе: корректура ({b_idx}/{total_batches})",
                            tree,
                            stats,
                            highlight_text=last_fixed_txt,
                        )

                if progress_range is not None:
                    p0, p1 = progress_range
                    self._progress(p0 + (p1 - p0) * (b_idx / max(total_batches, 1)))

            if not warmed_up:
                warmed_up = True

        if deferred_pending:
            # Финальный чекпоинт должен содержать только ещё не решённые правки,
            # а не все исходные pending-записи до арбитража.
            if bool(ai_arbiter_enabled) and client is not None:
                pending_records = []
            thresh = max(0, int(arbiter_threshold or 0))
            if bool(ai_arbiter_enabled) and client is not None and len(deferred_pending) > thresh:
                decisions = self._arbitrate_pending_edits_with_llm(
                    client,
                    model,
                    deferred_pending,
                    batch_size=45,
                    no_think=True,
                )
            else:
                decisions = [("review", str(it.get("reason") or "")) for it in deferred_pending]

            arb_acc = 0
            arb_rej = 0
            arb_rev = 0
            last_arb_txt = ""
            for dp, (dec, arb_reason) in zip(deferred_pending, decisions):
                el = dp["el"]
                info = dp["info"]
                sp_b = dp["span_b"]
                sp_a = dp["span_a"]
                cat_s = dp["category"]
                reason_s = str(arb_reason or dp["reason"] or "Проверьте правку")
                cur_para = " ".join((el.text or "").split()).strip()
                if dec == "accept" and sp_b and cur_para.count(sp_b) == 1 and sp_b != sp_a:
                    next_txt = cur_para.replace(sp_b, sp_a, 1)
                    el.text = next_txt
                    p_key = str(info["p_idx"])
                    prev_rec = applied_map.get(p_key)
                    orig_before = (
                        str(prev_rec.get("before") or cur_para)
                        if isinstance(prev_rec, dict)
                        else cur_para
                    )
                    prev_spans = (
                        list(prev_rec.get("edits") or [])
                        if isinstance(prev_rec, dict) and isinstance(prev_rec.get("edits"), list)
                        else []
                    )
                    prev_spans.append({
                        "span_before": sp_b,
                        "span_after": sp_a,
                        "category": cat_s,
                        "reason": reason_s,
                    })
                    applied_map[p_key] = {
                        "before": orig_before,
                        "after": next_txt,
                        "span_before": sp_b,
                        "span_after": sp_a,
                        "category": cat_s,
                        "reason": reason_s,
                        "edits": prev_spans,
                    }
                    arb_acc += 1
                    total_fixed += 1
                    last_arb_txt = next_txt
                    if stats is not None:
                        stats["text_corrected"] = stats.get("text_corrected", 0) + 1
                        stats["paragraphs_fixed"] = stats.get("paragraphs_fixed", 0) + 1
                        stats["arbiter_accepted"] = stats.get("arbiter_accepted", 0) + 1
                    _emit_proofread_card(
                        el_info=info,
                        b_para=cur_para,
                        a_para=next_txt,
                        span_b=sp_b,
                        span_a=sp_a,
                        category=cat_s,
                        reason=reason_s,
                        confidence="confident",
                        decision="accepted",
                    )
                elif dec == "reject":
                    arb_rej += 1
                    if stats is not None:
                        stats["arbiter_rejected"] = stats.get("arbiter_rejected", 0) + 1
                else:
                    if not sp_b or cur_para.count(sp_b) != 1 or sp_b == sp_a:
                        continue
                    prop_txt = cur_para.replace(sp_b, sp_a, 1)
                    arb_rev += 1
                    pending_records.append({
                        "p_idx": info["p_idx"],
                        "before": cur_para,
                        "span_before": sp_b,
                        "span_after": sp_a,
                        "category": cat_s,
                        "reason": reason_s,
                    })
                    if stats is not None:
                        stats["review_pending"] = stats.get("review_pending", 0) + 1
                    _emit_proofread_card(
                        el_info=info,
                        b_para=cur_para,
                        a_para=prop_txt,
                        span_b=sp_b,
                        span_a=sp_a,
                        category=cat_s,
                        reason=reason_s,
                        confidence="review",
                        decision="pending",
                    )

            if len(deferred_pending) > thresh and bool(ai_arbiter_enabled) and client is not None:
                self.info(
                    f"ИИ-арбитр разобрал спорных правок: {len(deferred_pending)} "
                    f"(принято: {arb_acc}, отклонено: {arb_rej}, осталось: {arb_rev})"
                )
            if stats is not None and (arb_acc or arb_rej or arb_rev):
                self._emit_event({"type": "stats", "stats": dict(stats)})
            if apply_live and tree is not None and stats is not None and last_arb_txt:
                self._emit_preview("В работе: ИИ-арбитр", tree, stats, highlight_text=last_arb_txt)

        self._collect_offline_edits = False
        self._checkpoint_runtime_active = False
        if source_path is not None:
            # Сохраняем финальный чекпоинт (включая решения арбитра).
            # При вызове из _run_pipeline (clear_checkpoint_on_done=False) чекпоинт и его
            # XML-снапшот удаляются только после успешной записи итогового FB2.
            _save_proofread_ckpt(total_batches)
            if clear_checkpoint_on_done:
                clear_proofread_checkpoint(
                    source_path,
                    checkpoint_dir=checkpoint_dir,
                    preset_sig=preset_sig,
                    pipeline_mode=getattr(self, "_ckpt_pipeline_mode", None),
                )
        if total_fixed:
            self.info(f"ИИ-корректура: автоматически исправлено абзацев ({total_fixed})")
        if stats is not None and stats.get("review_pending", 0):
            self.info(f"Требуют проверки пользователем: {stats['review_pending']}")
        _unver = int(getattr(self, "_proofread_unverified_paragraphs", 0) or 0)
        if _unver:
            self.warn(
                self._ui_t(
                    f"Не вычитано ИИ: абзацев — {_unver} (некорректный ответ модели). Текст оставлен без изменений.",
                    f"Not proofread by AI: {_unver} paragraph(s) (invalid model response). Text left unchanged.",
                )
            )
        return total_fixed

    def deterministic_pass(self, root, stats: dict, *, progress_range: tuple[float, float] | None = (0.02, 0.30)):
        """Детерминированная очистка структуры с настраиваемым диапазоном прогресса."""
        p0, p1 = progress_range or (0.02, 0.30)
        self._check_stop()
        stats["paragraphs_fixed"] += self.unwrap_nested_p(root)
        self._progress(p0 + (p1 - p0) * 0.45)
        stats["paragraphs_fixed"] += self.wrap_orphan_text(root)
        self._check_stop()
        stats["paragraphs_fixed"] += self.split_paragraphs(root)
        self._progress(p0 + (p1 - p0) * 0.80)
        stats["empty_removed"] = self.remove_empty_paragraphs(root)
        stats["paragraphs_fixed"] += stats["empty_removed"]
        stats["paragraphs_fixed"] += self.collapse_empty_lines(root)
        self._check_stop()
        stats["broken_links_removed"] = self.fix_broken_links(root)
        stats["paragraphs_fixed"] += self.fix_footnotes(root)
        if progress_range is not None:
            self._progress(p1)

    def _run_pipeline(
        self,
        path: Path,
        tree,
        source_enc: str,
        *,
        fix_encoding,
        fix_structure,
        fix_typography=True,
        ai_metadata,
        ai_headings,
        ai_ocr,
        ai_proofread=False,
        use_ai,
        base_url,
        api_key="",
        model,
        save_mode,
        timeout: float = 120.0,
        batch_size: int = 0,
        batch_char_budget: int = 0,
        max_paragraphs: int = 0,
        ai_concurrency: int = 0,
        fast_no_think: bool = True,
        proofread_mode: str = "smart",
        checkpoint_dir: Path | None = None,
        custom_dictionary: list[str] | None = None,
        excluded_auto_terms: list[str] | None = None,
        excluded_auto_terms_provider=None,
        verify_review_edits: bool = True,
        ai_arbiter_enabled: bool = True,
        concurrency: int = 1,
        library_dir: Path | str | None = None,
        backup_source: bool = True,
        provider_id: str = "",
        model_pricing: dict | None = None,
        checkpoint_action: str = "resume",
        resume_ckpt: dict | None = None,
        resume_skip_stages: list[str] | None = None,
        snapshot_restored: bool = False,
        preprocess_fingerprint: str = "",
        preset_sig: str | None = None,
        openrouter_provider: str = "",
        openrouter_allow_fallbacks: bool = False,
        output_format: str = "fb2",
        work_dir: Path | str | None = None,
        pipeline_mode: str = fmt_registry.PIPELINE_FB2,
        native_info: dict | None = None,
        write_output: bool = True,
        preserve_version_outputs: bool = False,
    ) -> dict:
        native = fmt_registry.normalize_pipeline_mode(pipeline_mode) == fmt_registry.PIPELINE_NATIVE_EPUB
        # Черновик (``write_output=False``): книга проверяется и сохраняется только в служебной
        # папке приложения (work/, baselines/), итоговый файл пишет финализация («Сохранить»).
        draft = not bool(write_output)
        staged_version = None
        space_holds: list = []  # закреплённое за книгой место (diskspace.reserve), снимается в finally
        space_fail = None
        native_info = native_info if (native and isinstance(native_info, dict)) else {}
        self._native_mode = native
        eff_pid = str(provider_id or "").strip().lower() or aip.infer_provider_from_url(base_url)
        self._active_base_url = str(base_url or "").strip()
        self._active_provider_id = eff_pid
        self._configure_runtime(
            model,
            base_url=self._active_base_url,
            provider_id=eff_pid,
            char_budget=batch_char_budget,
            max_paragraphs=max_paragraphs,
            batch_size=batch_size,
            ai_concurrency=ai_concurrency,
            concurrency=concurrency,
        )
        is_openrouter = (
            eff_pid == "openrouter"
            or aip.detect_reasoning_provider_kind(base_url, eff_pid) == "openrouter"
        )
        or_tag = str(openrouter_provider or "").strip() if is_openrouter else ""
        self._openrouter_provider_tag = or_tag
        self._openrouter_allow_fallbacks = bool(openrouter_allow_fallbacks)
        if is_openrouter and or_tag:
            base_fallback = model_pricing if isinstance(model_pricing, dict) else None
            try:
                eff_pricing = aip.resolve_openrouter_model_pricing(
                    model,
                    or_tag,
                    api_key=api_key,
                    fallback_pricing=base_fallback,
                )
            except Exception:
                eff_pricing = (
                    base_fallback
                    if isinstance(base_fallback, dict)
                    else aip.resolve_model_pricing(eff_pid, model, base_url=base_url)
                )
        else:
            eff_pricing = (
                model_pricing
                if isinstance(model_pricing, dict)
                else aip.resolve_model_pricing(eff_pid, model, base_url=base_url)
            )
        self.reset_usage_tracking(eff_pricing, model=model, provider_id=eff_pid)
        t_pipeline_start = time.monotonic()
        mode_norm = "full" if str(proofread_mode or "smart").lower() == "full" else "smart"
        if not preprocess_fingerprint:
            preprocess_fingerprint = make_preprocess_fingerprint(
                fix_encoding=bool(fix_encoding),
                fix_structure=bool(fix_structure),
                fix_typography=bool(fix_typography),
                ai_metadata=bool(ai_metadata),
                ai_headings=bool(ai_headings),
                ai_ocr=bool(ai_ocr),
                proofread_mode=mode_norm,
                batch_size=batch_size,
                fast_no_think=bool(fast_no_think),
                use_ai=bool(use_ai),
                model=model,
                pipeline_mode=fmt_registry.PIPELINE_NATIVE_EPUB if native else fmt_registry.PIPELINE_FB2,
            )
        if not preset_sig:
            preset_sig = make_checkpoint_preset_sig(
                mode_norm,
                batch_size,
                custom_dictionary=custom_dictionary,
                verify_review_edits=verify_review_edits,
                ai_arbiter_enabled=ai_arbiter_enabled,
                concurrency=max(1, min(4, int(concurrency or 1))),
            )

        stats = {
            **self._language_fields(),
            "path": str(path),
            "name": path.name,
            "status": "running",
            "error": None,
            "error_stage": None,
            "encoding_in": source_enc,
            "paragraphs_fixed": 0,
            "headings_found": 0,
            "ocr_merged": 0,
            "broken_links_removed": 0,
            "empty_removed": 0,
            "metadata_restored": 0,
            "typography_fixed": 0,
            "text_corrected": 0,
            "fixed_path": None,
            "invalid_path": None,
            "xsd_report_path": None,
            "xsd_errors": [],
            "xsd_actions": [],
            "import_warnings": [],
            "xsd_valid": False,
            "xsd_fixed": False,
            "book_dir": None,
            "backup_path": None,
            "book_title": "",
            "book_author": "",
            "converted_from": None,
            "pipeline_mode": fmt_registry.PIPELINE_NATIVE_EPUB if native else fmt_registry.PIPELINE_FB2,
            "tree": [],
            "preview_lines": [],
            "original_xml": "",
            "result_xml": "",
            "used_ai": False,
            "ai_model_used": "",
            "ai_provider_id": eff_pid,
            "proofread_mode": str(proofread_mode or ""),
            "fast_no_think": bool(fast_no_think),
            "save_mode": str(save_mode or ""),
            "elapsed_sec": 0.0,
            "finished_at": 0.0,
            "ai_usage": self.get_usage_snapshot(),
        }
        if native:
            stats["native_sha256"] = str(native_info.get("sha") or "")
            stats["native_sig"] = str(native_info.get("sig") or "")
            stats["out_format"] = fmt_registry.EPUB
        if not getattr(self, "_checkpoint_runtime_active", False):
            self._init_checkpoint_runtime()
        self._checkpoint_runtime_active = True
        self._collect_offline_edits = True
        self._resume_snapshot_restored = bool(snapshot_restored)
        resume_skip = set(resume_skip_stages or [])
        completed_prelim_stages: list[str] = []
        if snapshot_restored:
            for _st in _PRELIM_STAGE_ORDER:
                if _st in resume_skip:
                    completed_prelim_stages.append(_st)
        initial_frac = 0.02
        if isinstance(resume_ckpt, dict) and resume_ckpt:
            if not getattr(self, "_resume_usage_merged", False):
                self._merge_usage_snapshot(resume_ckpt.get("usage") or resume_ckpt.get("ai_usage"))
                self._resume_usage_merged = True
            self._resume_info = self._build_resume_info(resume_ckpt)
            if native and isinstance(self._resume_info, dict):
                self._resume_info["pipeline_mode"] = fmt_registry.PIPELINE_NATIVE_EPUB
            stats["resume"] = copy.deepcopy(self._resume_info)
            stats["ai_usage"] = self.get_usage_snapshot()
            ps = resume_ckpt.get("prelim_stats")
            # Восстанавливаем счётчики предварительных этапов только если снапшот реально
            # загружен (иначе препроцессинг прогонится заново и счётчики удвоятся).
            if snapshot_restored and isinstance(ps, dict):
                for _k in _PRELIM_STATS_KEYS:
                    if _k in ps:
                        try:
                            stats[_k] = int(ps[_k] or 0)
                        except (TypeError, ValueError):
                            pass
                self._prelim_stats_snapshot = {
                    k: int(stats.get(k, 0) or 0) for k in _PRELIM_STATS_KEYS
                }
            try:
                initial_frac = max(
                    0.02, min(0.99, float(self._resume_info.get("pct") or 0.0) / 100.0)
                )
            except (TypeError, ValueError):
                initial_frac = 0.02
            self._load_offline_edits_from_checkpoint(resume_ckpt)

        enabled_stages = self._enabled_stages_for_run(
            fix_structure=bool(fix_structure or fix_typography),
            ai_ocr=bool(ai_ocr),
            ai_headings=bool(ai_headings),
            ai_metadata=bool(ai_metadata),
            ai_proofread=bool(ai_proofread),
        )
        stats["enabled_stages"] = list(enabled_stages)

        def _save_prelim_checkpoint(stage_id: str) -> None:
            if stage_id not in completed_prelim_stages:
                completed_prelim_stages.append(stage_id)
            if path is None or not preset_sig:
                return
            next_stage = ""
            for _candidate in enabled_stages:
                if _candidate in completed_prelim_stages:
                    continue
                next_stage = _candidate
                break
            overall_pct = compute_overall_progress(
                completed_prelim_stages,
                enabled_stages=enabled_stages,
                current_stage=next_stage or None,
                stage_fraction=0.0,
            )
            self._sync_progress_floor(overall_pct / 100.0)
            prelim_stats = {k: int(stats.get(k, 0) or 0) for k in _PRELIM_STATS_KEYS}
            self._prelim_stats_snapshot = copy.deepcopy(prelim_stats)
            extra = {
                **self._language_fields(),
                "offline_prepass_done": False,
                "source_path": str(path),
                "encoding_in": str(stats.get("encoding_in") or source_enc or ""),
                "prelim_stats": copy.deepcopy(prelim_stats),
            }
            if native:
                extra["pipeline_mode"] = fmt_registry.PIPELINE_NATIVE_EPUB
                extra["native_sig"] = str(native_info.get("sig") or "")
            try:
                update_checkpoint_progress(
                    path,
                    checkpoint_dir,
                    preset_sig=preset_sig,
                    mode=mode_norm,
                    preprocess_fingerprint=preprocess_fingerprint or None,
                    completed_stage=stage_id,
                    set_edits=copy.deepcopy(self._offline_edits),
                    set_usage=copy.deepcopy(self.get_usage_snapshot()),
                    overall_pct=overall_pct,
                    enabled_stages=enabled_stages,
                    current_stage=next_stage,
                    stage_fraction=0.0,
                    extra=extra,
                )
            except Exception:
                pass
            try:
                xml_text = self._serialize_tree_with_binaries(tree)
                save_checkpoint_snapshot(
                    path,
                    _CHECKPOINT_SNAPSHOT_STAGE,
                    xml_text,
                    checkpoint_dir=checkpoint_dir,
                    preset_sig=preset_sig,
                    update_metadata=True,
                )
            except Exception:
                pass

        if ai_proofread:
            _ocr_range = (0.06, 0.12)
            _headings_range = (0.12, 0.16)
            _metadata_end = 0.18
            _proof_range = (0.18, 0.98)
            _save_start = 0.98
        else:
            _ocr_range = (0.30, 0.60)
            _headings_range = (0.60, 0.80)
            _metadata_end = 0.90
            _proof_range = None
            _save_start = 0.90

        self.server_ok = None
        self._proofread_ok_batches = 0
        self._proofread_unverified_paragraphs = 0
        self._proofread_incomplete = False
        self._ai_failure_kind = ""
        self._rate_limit_hits = 0
        self.auth_error = False
        try:
            if self._resume_info:
                self._emit_event({
                    "type": "resume_info",
                    "resumed": True,
                    **copy.deepcopy(self._resume_info),
                })
                self._replay_offline_edits(self._offline_edits)
            self._progress(initial_frac)
            root = tree.getroot()
            if "encoding" in resume_skip:
                self._emit_event({
                    "type": "stage",
                    "stage_id": "encoding",
                    "state": "done",
                    "resumed": True,
                    "detail": source_enc,
                })
            else:
                self._emit_event({"type": "stage", "stage_id": "encoding", "state": "active", "detail": source_enc})
                if self._on_preview and not snapshot_restored:
                    try:
                        orig_xml = etree.tostring(
                            tree, encoding="utf-8", xml_declaration=True, pretty_print=True
                        ).decode("utf-8")
                        stats["original_xml"] = XML_DECL_RE.sub(
                            '<?xml version="1.0" encoding="utf-8"?>', orig_xml, count=1
                        )
                    except Exception:
                        pass
                if not snapshot_restored:
                    self.extract_binaries(root)
                self._emit_event({"type": "stage", "stage_id": "encoding", "state": "done"})
                _save_prelim_checkpoint("encoding")
            self._progress(0.02 if ai_proofread else 0.05)

            if "structure" in resume_skip:
                self._emit_event({
                    "type": "stage",
                    "stage_id": "structure",
                    "state": "done",
                    "resumed": True,
                })
            elif fix_structure or fix_typography:
                self._emit_event({
                    "type": "stage", "stage_id": "structure", "state": "active",
                    **({"detail": tr("epub.native.stage_structure", self._ui_lang)} if native else {}),
                })
                if fix_structure and not native:
                    self.deterministic_pass(
                        root,
                        stats,
                        progress_range=(0.02, 0.052) if ai_proofread else (0.05, 0.28),
                    )
                    normalize_fb2_sections(root)
                    if stats["paragraphs_fixed"] > 0:
                        self._emit_event({
                            "type": "edit",
                            "kind": "structure",
                            "summary": f"Очищена структура: исправлено блоков ({stats['paragraphs_fixed']})",
                            "before": "Вложенные абзацы, разрывы <br/>, пустые строки или сноски без <p>",
                            "after": f"Нормализована разметка: {stats['paragraphs_fixed']} исправлений",
                            "search_text": "",
                            "chapter": "Структура",
                            "p_idx": None,
                            "context_before": "",
                            "context_after": "",
                            "revertible": False,
                        })
                if fix_typography:
                    self.fix_typography_pass(root, stats)
                self._emit_event({"type": "stats", "stats": dict(stats)})
                self._emit_preview("В работе: очистка структуры и типографики", tree, stats)
                self._emit_event({"type": "stage", "stage_id": "structure", "state": "done"})
                _save_prelim_checkpoint("structure")
            else:
                self._emit_event({"type": "stage", "stage_id": "structure", "state": "skipped"})
            self._progress(0.06 if ai_proofread else 0.30)

            client = None
            ai_alive = bool(use_ai and model.strip())
            if use_ai and not ai_alive:
                self.warn("ИИ включён, но модель не выбрана — работаю в режиме базовой очистки")
            if ai_alive:
                try:
                    client = self.make_client(base_url, api_key=api_key, timeout=timeout, provider_id=eff_pid)
                    if self._shared_gate is not None:
                        # Квота уже исчерпана другой книгой этого запуска: не тратим запросы, сразу «без ИИ».
                        self._raise_if_quota_exhausted(self._shared_gate)
                    try:
                        models = self.list_models(client)
                    except Exception as lm_exc:
                        lm_kind, _ = core.classify_api_error(lm_exc)
                        if lm_kind in ("auth", "connection"):
                            raise
                        if eff_pid in ("google", "openrouter", "custom"):
                            try:
                                cat = aip.fetch_provider_models(eff_pid, base_url, api_key, timeout=min(float(timeout or 15.0), 15.0))
                                models = [c["id"] for c in cat if c.get("id")]
                            except Exception as fb_exc:
                                fb_kind, _ = core.classify_api_error(fb_exc)
                                if fb_kind in ("auth", "connection"):
                                    raise
                                models = []
                        else:
                            raise
                    self.server_ok = True
                    stats["used_ai"] = True
                    stats["ai_model_used"] = model
                    if models and model not in models:
                        self.warn(f"Модели '{model}' нет в списке сервера — пробую как есть")
                except core.StopRequested:
                    raise
                except Exception as e:
                    ai_alive = False
                    self.server_ok = False
                    kind, msg = core.classify_api_error(e)
                    quota_exc = None if kind == "auth" else self._quota_from_exception(e, self._request_gate)
                    self._ai_failure_kind = (
                        "auth" if kind == "auth"
                        else "quota" if quota_exc is not None
                        else "rate_limit" if (kind == "rate_limit" or _http_status_code(e) == 429)
                        else "offline"
                    )
                    self._proofread_incomplete = bool(ai_proofread)
                    if kind == "auth":
                        self.auth_error = True
                        self.error(f"{msg} Продолжаю без ИИ.")
                        self._emit_event({"type": "ai_degraded", "reason": "auth", "message": msg})
                    elif quota_exc is not None:
                        self._emit_quota_degraded(quota_exc)
                    else:
                        self.warn(f"Сервер ИИ не отвечает, продолжаю без ИИ. Причина: {e}")
                        self._emit_event({"type": "ai_degraded", "reason": "offline", "message": msg})

            if ai_alive and client is not None:
                try:
                    if ai_ocr:
                        if "ocr" in resume_skip:
                            self._emit_event({
                                "type": "stage", "stage_id": "ocr",
                                "state": "done", "resumed": True,
                            })
                        else:
                            self._emit_event({"type": "stage", "stage_id": "ocr", "state": "active"})
                            self.merge_ocr_pairs(
                                root,
                                client,
                                model,
                                apply_live=True,
                                tree=tree,
                                stats=stats,
                                progress_range=_ocr_range,
                                batch_size=batch_size,
                                fast_no_think=fast_no_think,
                            )
                            self._emit_event({"type": "stage", "stage_id": "ocr", "state": "done"})
                            _save_prelim_checkpoint("ocr")
                    else:
                        self._emit_event({"type": "stage", "stage_id": "ocr", "state": "skipped"})
                    self._progress(_ocr_range[1])

                    if native:
                        self._emit_event({
                            "type": "stage", "stage_id": "headings", "state": "skipped",
                            "detail": tr("epub.native.stage_headings", self._ui_lang),
                        })
                    elif ai_headings:
                        if "headings" in resume_skip:
                            self._emit_event({
                                "type": "stage", "stage_id": "headings",
                                "state": "done", "resumed": True,
                            })
                        else:
                            self._emit_event({"type": "stage", "stage_id": "headings", "state": "active"})
                            self.detect_headings(
                                root,
                                client,
                                model,
                                apply_live=True,
                                tree=tree,
                                stats=stats,
                                progress_range=_headings_range,
                                batch_size=batch_size,
                                fast_no_think=fast_no_think,
                            )
                            self._emit_event({"type": "stage", "stage_id": "headings", "state": "done"})
                            _save_prelim_checkpoint("headings")
                    else:
                        self._emit_event({"type": "stage", "stage_id": "headings", "state": "skipped"})
                    self._progress(_headings_range[1])

                    if ai_metadata:
                        if "metadata" in resume_skip:
                            self._emit_event({
                                "type": "stage", "stage_id": "metadata",
                                "state": "done", "resumed": True,
                            })
                        else:
                            self._emit_event({"type": "stage", "stage_id": "metadata", "state": "active"})
                            stats["metadata_restored"] += self.restore_metadata(root, client, model, fast_no_think=fast_no_think)
                            self._emit_event({"type": "stats", "stats": dict(stats)})
                            self._emit_preview("В работе: метаданные", tree, stats)
                            self._emit_event({"type": "stage", "stage_id": "metadata", "state": "done"})
                            _save_prelim_checkpoint("metadata")
                    else:
                        self._emit_event({"type": "stage", "stage_id": "metadata", "state": "skipped"})
                    self._progress(_metadata_end)

                    if ai_proofread:
                        self._emit_event({"type": "stage", "stage_id": "proofread", "state": "active"})
                        self.proofread_text(
                            root,
                            client,
                            model,
                            apply_live=True,
                            tree=tree,
                            stats=stats,
                            progress_range=_proof_range,
                            batch_size=batch_size,
                            batch_char_budget=batch_char_budget,
                            max_paragraphs=max_paragraphs,
                            ai_concurrency=ai_concurrency,
                            proofread_mode=proofread_mode,
                            fast_no_think=fast_no_think,
                            source_path=path,
                            checkpoint_dir=checkpoint_dir,
                            user_dictionary=custom_dictionary,
                            excluded_auto_terms=excluded_auto_terms,
                            excluded_auto_terms_provider=excluded_auto_terms_provider,
                            verify_review_edits=verify_review_edits,
                            ai_arbiter_enabled=ai_arbiter_enabled,
                            concurrency=concurrency,
                            preprocess_fingerprint=preprocess_fingerprint,
                            preliminary_stages=list(completed_prelim_stages),
                            preset_sig_override=preset_sig,
                            resume_snapshot_restored=bool(snapshot_restored),
                            enabled_stages=list(enabled_stages),
                            clear_checkpoint_on_done=False,
                        )
                        _final_ckpt = getattr(self, "_proofread_checkpoint_payload", None)
                        if isinstance(_final_ckpt, dict) and _final_ckpt:
                            save_proofread_checkpoint(
                                path,
                                copy.deepcopy(_final_ckpt),
                                checkpoint_dir=checkpoint_dir,
                                preset_sig=str(_final_ckpt.get("preset_sig") or "") or None,
                            )
                        self._emit_event({"type": "stage", "stage_id": "proofread", "state": "done"})
                    else:
                        self._emit_event({"type": "stage", "stage_id": "proofread", "state": "skipped"})
                    self._progress(0.98 if ai_proofread else 0.90)
                except core.AuthFailed as e:
                    self.server_ok = False
                    self.auth_error = True
                    self._ai_failure_kind = "auth"
                    self.error(f"{e} — завершаю в режиме lxml")
                    self._emit_event({"type": "ai_degraded", "reason": "auth", "message": str(e)})
                    self._mark_proofread_interrupted(ai_proofread)
                except core.QuotaExhausted as e:
                    self.server_ok = False
                    self._ai_failure_kind = "quota"
                    self.warn(f"Лимит/квота ИИ исчерпаны — завершаю в режиме lxml ({e})")
                    self._emit_quota_degraded(e)
                    self._mark_proofread_interrupted(ai_proofread)
                except core.ServerUnavailable as e:
                    self.server_ok = False
                    rate_limited = self._ai_failure_kind == "rate_limit"
                    if not self._ai_failure_kind:
                        self._ai_failure_kind = "offline"
                    self.warn(f"Связь с ИИ потеряна — завершаю в режиме lxml ({e})")
                    code = "ai_degraded_rate_limit" if rate_limited else "ai_degraded_timeout"
                    self._emit_event({
                        "type": "ai_degraded",
                        "reason": "rate_limit" if rate_limited else "offline",
                        "code": code,
                        "message": msg_catalog.full_text(code, lang=self._ui_lang),
                        "detail": diagnostics.mask_secrets(str(e)),
                    })
                    self._mark_proofread_interrupted(ai_proofread)
            else:
                for sid in ("ocr", "headings", "metadata", "proofread"):
                    if sid == "headings" and native:
                        self._emit_event({
                            "type": "stage", "stage_id": "headings", "state": "skipped",
                            "detail": tr("epub.native.stage_headings", self._ui_lang),
                        })
                        self._progress(_headings_range[1])
                        continue
                    if sid == "headings" and ai_headings:
                        # Офлайн-режим: формальные заголовки определяются детерминированно, без ИИ.
                        self._emit_event({"type": "stage", "stage_id": "headings", "state": "active"})
                        self.detect_headings(
                            root,
                            None,
                            "",
                            apply_live=True,
                            tree=tree,
                            stats=stats,
                            progress_range=_headings_range,
                        )
                        self._emit_event({"type": "stage", "stage_id": "headings", "state": "done"})
                        self._progress(_headings_range[1])
                        continue
                    self._emit_event({"type": "stage", "stage_id": sid, "state": "skipped"})
                    if sid == "ocr":
                        self._progress(_ocr_range[1])
                    elif sid == "headings":
                        self._progress(_headings_range[1])
                    elif sid == "metadata":
                        self._progress(_metadata_end)
                self._progress(0.98 if ai_proofread else 0.90)

            self._progress(_save_start)
            self._emit_event({"type": "stage", "stage_id": "save", "state": "active"})
            if not native:
                normalize_fb2_sections(root)
            self.restore_binaries()
            xml_text = etree.tostring(
                tree, encoding="utf-8", xml_declaration=True, pretty_print=not native
            ).decode("utf-8")
            xml_text = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', xml_text, count=1)
            if not xml_text.startswith("<?xml"):
                xml_text = '<?xml version="1.0" encoding="utf-8"?>\n' + xml_text
            meta_final = pv.extract_metadata(root)
            final_title = str(meta_final.get("title") or "").strip()
            final_author = " ".join(
                p for p in (meta_final.get("first_name"), meta_final.get("last_name")) if p
            ).strip()
            stats["book_title"] = final_title
            stats["book_author"] = final_author

            suffix = path.suffix.lower()
            stem = path.stem[:-4] if path.name.lower().endswith(".fb2.zip") else path.stem
            requested_fmt = (
                fmt_registry.EPUB if native else fmt_registry.normalize_output_format(output_format)
            )
            out_fmt = fmt_output.effective_format(requested_fmt)
            if out_fmt != requested_fmt:
                self.warn(
                    f"Формат {fmt_registry.output_label(requested_fmt)} пока недоступен — "
                    "сохраняю в FB2"
                )
            work_path: Path | None = None
            wdir = Path(work_dir) if work_dir else lib_store.get_library_data_dir() / "work"
            if out_fmt != fmt_registry.FB2 or draft:
                work_path = wdir / f"{lib_store.sanitize_fs_name(lib_store.make_entry_id(path), 'book')}.fb2"
            def gate(target, backup=None):
                """Место на каждом томе до первой записи (этап 16); отказ — как неудачное сохранение."""
                return self._space_gate(
                    space_holds, path=path, xml_text=xml_text, out_fmt=out_fmt, native=native, draft=draft,
                    out_path=target, work_path=work_path, backup=backup, data_dir=wdir.parent,
                )

            if draft:
                # Черновик: в папку библиотеки / рядом с исходником ничего не пишем.
                out_path = path.with_name(fmt_registry.result_name(stem, out_fmt))
                stats["book_dir"] = ""
                space_fail = gate(None)
            elif save_mode == "library":
                lib_root = Path(library_dir) if library_dir else lib_store.get_default_library_output_dir()
                book_dir, out_path, bak_path = lib_store.resolve_library_book_paths(
                    lib_root,
                    author=final_author,
                    title=final_title,
                    source_path=path,
                    ext=fmt_registry.output_ext(out_fmt),
                    create=True,
                )
                space_fail = gate(out_path, bak_path if backup_source else None)
                if backup_source and space_fail is None:
                    created_bak = lib_store.ensure_source_backup(path, bak_path)
                    if created_bak is not None:
                        stats["backup_path"] = str(created_bak)
                stats["book_dir"] = str(book_dir)
            elif preserve_version_outputs:
                version_target = path.with_name(fmt_registry.result_name(stem, out_fmt))
                space_fail = gate(version_target)
                staged_version = new_part(version_target)
                out_path = staged_version
                stats["book_dir"] = str(path.parent)
            elif save_mode == "overwrite":
                if (suffix in FB2_EXTS and out_fmt == fmt_registry.FB2) or (
                    out_fmt != fmt_registry.FB2 and fmt_registry.can_overwrite_source(path, out_fmt)
                ):
                    bak = path.with_name(path.name + ".bak")
                    space_fail = gate(path, bak)
                    if space_fail is not None:
                        pass
                    elif native:
                        from ..formats.epub_native.document import backup_original

                        bak = backup_original(path, stats["native_sha256"])
                        stats["backup_path"] = str(bak)
                    else:
                        lib_store.copy_file_clean(path, bak)
                        stats["backup_path"] = str(bak)
                    out_path = path
                else:
                    label = fmt_registry.output_label(out_fmt)
                    self.warn(
                        f"Источник нельзя заменить результатом {label} — "
                        f"сохраняю рядом как .{fmt_registry.output_ext(out_fmt).lstrip('.')}"
                    )
                    out_path = path.with_name(fmt_registry.result_name(stem, out_fmt))
                    space_fail = gate(out_path)
                stats["book_dir"] = str(out_path.parent)
            else:
                out_path = path.with_name(fmt_registry.result_name(stem, out_fmt))
                stats["book_dir"] = str(out_path.parent)
                space_fail = gate(out_path)

            stats["out_format"] = out_fmt
            stats["work_path"] = str(work_path) if work_path is not None else ""
            stats["draft"] = bool(draft)
            if space_fail is not None:
                save_result = space_fail  # ничего не записано: исходник, чекпоинт и прежние файлы целы
            elif draft and native:
                save_result, native_res = self._save_native_draft(
                    path, xml_text, root, stats, native_info,
                    work_path=work_path, data_dir=wdir.parent, fallback_title=final_title or stem,
                )
                stats["native_sha256"] = str(native_info.get("sha") or "")
                stats["native_sig"] = str(native_info.get("sig") or "")
            elif draft:
                # FB2 — рабочий формат: проверенная XSD копия ложится в work/, итоговый
                # FB2/EPUB/AZW3 соберёт из неё финализация.
                save_result = fbs.write_fb2_file(xml_text, work_path, fallback_title=final_title or stem)
            elif native:
                from ..formats.epub_native import find_baseline

                baseline_candidates = [
                    Path(stats["backup_path"]) if stats.get("backup_path") else None,
                    path,
                ] if (save_mode == "overwrite" and out_path == path) else [
                    path,
                    Path(stats["backup_path"]) if stats.get("backup_path") else None,
                ]
                baseline = find_baseline(baseline_candidates, str(native_info.get("sha") or ""))
                if baseline is None:
                    _msg = tr("epub.native.baseline_missing", self._ui_lang)
                    if not work_path.exists():
                        fmt_output.save_projection(work_path, xml_text)
                    save_result = fbs.Fb2SaveResult(
                        ok=False, valid=True, path=None, target_path=out_path,
                        errors=(_msg,), message=_msg,
                    )
                else:
                    save_result, native_res = fmt_output.write_native_book(
                        xml_text,
                        out_path,
                        baseline=baseline,
                        work_path=work_path,
                        fallback_title=final_title or stem,
                        lang=self._ui_lang,
                        expected_target_sha=stats["native_sha256"] if out_path == path else "",
                    )
                    if native_res.ok and out_path == path:
                        stats["native_overwrite_sha256"] = native_res.output_sha256
                    stats["native_changed"] = int(native_res.changed_blocks)
                    stats["native_merged"] = int(native_res.merged_blocks)
                    indices = {}
                    if native_res.skipped:
                        from ..formats.epub_native.projection import ATTR_REF
                        indices = {p.get(ATTR_REF): i for i, p in enumerate(iter_editable_paragraphs(root))}
                    stats["native_skipped"] = [
                        {
                            "ref": s.ref,
                            "chapter": s.chapter,
                            "reason": s.reason,
                            "before": s.before,
                            "after": s.after,
                            "p_idx": indices.get(s.ref),
                        }
                        for s in native_res.skipped
                    ]
                    for _w in native_res.warnings:
                        self.warn(_w)
                stats["native_sha256"] = str(native_info.get("sha") or "")
                stats["native_sig"] = str(native_info.get("sig") or "")
            else:
                save_result = fmt_output.write_book(
                    xml_text,
                    out_path,
                    fmt=out_fmt,
                    work_path=work_path,
                    fallback_title=final_title or stem,
                )
            if staged_version is not None and save_result.ok:
                actual_staged = Path(save_result.path or staged_version)
                if actual_staged != staged_version:
                    discard_part(staged_version)
                    staged_version = actual_staged
                out_path = publish_adjacent_version(staged_version, version_target)
                staged_version = None
                save_result.path = save_result.target_path = out_path
            xml_text = save_result.xml_text or xml_text
            try:
                final_root = fbs.parse_xml_text(xml_text)
            except Exception:
                final_root = root
            if not final_title:
                meta_after = pv.extract_metadata(final_root)
                final_title = str(meta_after.get("title") or "").strip()
                if final_title:
                    stats["book_title"] = final_title
            stats["tree"] = self.build_structure(final_root)
            stats["preview_lines"] = xml_text.splitlines()[:150]
            stats["result_xml"] = xml_text
            stats["xsd_valid"] = bool(save_result.valid)
            stats["xsd_fixed"] = bool(save_result.fixed)
            stats["xsd_errors"] = list(save_result.errors)
            stats["xsd_actions"] = list(getattr(save_result, "actions", []) or [])
            if save_result.ok:
                stats["fixed_path"] = None if draft else str(save_result.path or out_path)
                stats["invalid_path"] = None
                stats["xsd_report_path"] = None
                stats["export_failed"] = False
                if not getattr(self, "_proofread_incomplete", False):
                    # Недовычитанную книгу чекпоинт не стираем: «Повторить с ИИ» продолжит
                    # с места обрыва, не теряя принятых решений.
                    clear_proofread_checkpoint(
                        path,
                        checkpoint_dir=checkpoint_dir,
                        preset_sig=preset_sig,
                        pipeline_mode=pipeline_mode,
                    )
                self._emit_event({"type": "stage", "stage_id": "save", "state": "done"})
                self._progress(1.0)
                stats["status"] = "done"
                self._emit_preview("Готово", tree, stats)
                usage_final = self.get_usage_snapshot()
                stats["ai_usage"] = usage_final
                if int(usage_final.get("reasoning_tokens") or 0) > 0:
                    self.info(
                        f"Итого по книге: токены рассуждений — {int(usage_final['reasoning_tokens'])} (ответа: {int(usage_final.get('completion_tokens') or 0)})",
                        detail=f"Промпт: {int(usage_final.get('prompt_tokens') or 0)}, кэш: {int(usage_final.get('cached_tokens') or 0)}",
                    )
                if draft:
                    self.info(tr("engine.draft_ready", self._ui_lang))
                else:
                    self.info(f"Файл обработан → {(save_result.path or out_path).name}")
            else:
                if save_result.error_kind and save_result is not space_fail:
                    # Реальная нехватка места посреди записи (гонка): временные файлы убраны, прежние целы.
                    save_result.message = diskspace.kind_payload(
                        save_result.error_kind, save_result.target_path or out_path, self._ui_lang,
                    )["message"]
                if save_result.error_kind:
                    stats["error_code"] = "no_space" if save_result.error_kind == "no_space" else "volume_unavailable"
                stats["fixed_path"] = None
                stats["invalid_path"] = str(save_result.path) if save_result.path else None
                stats["xsd_report_path"] = str(save_result.report_path) if save_result.report_path else None
                stats["export_failed"] = bool(
                    save_result.valid
                    and out_fmt != fmt_registry.FB2
                    and work_path is not None
                    and (
                        Path(work_path).is_file()
                        or fmt_output.draft_projection_path(work_path).is_file()
                    )
                )
                stats["status"] = "error"
                stats["error"] = save_result.message
                err_head = list(save_result.errors)[:5]
                report_name = save_result.report_path.name if save_result.report_path else ""
                detail_parts: list[str] = []
                err_label = "Ошибки XSD: " if not save_result.valid else "Ошибки экспорта: "
                if err_head:
                    detail_parts.append(err_label + " | ".join(err_head))
                if report_name:
                    detail_parts.append(f"подробный отчёт: {report_name}")
                stats["error_detail"] = "; ".join(detail_parts)
                self.error(
                    save_result.message,
                    detail=(
                        err_label + " | ".join(err_head)
                        + (f"; отчёт: {save_result.report_path}" if save_result.report_path else "")
                    ),
                )
                self._emit_preview("Требуется проверка структуры", tree, stats)
        except core.StopRequested:
            stats["status"] = "stopped"
            if native:
                stats["result_xml"] = self._serialize_tree_with_binaries(tree)
            self.warn("Обработка остановлена по запросу пользователя")
        except Exception as e:
            stats["status"] = "error"
            kind = diskspace.error_kind(e)
            if kind:
                # Нет места / пропал том: книга не потеряна, исходник и чекпоинт целы — можно повторить.
                pay = diskspace.kind_payload(kind, stats.get("book_dir") or path, self._ui_lang)
                stats["error"] = pay["message"]
                stats["error_code"] = pay["code"]
            else:
                stats["error"] = msg_catalog.full_text("internal")
            stats["error_detail"] = diagnostics.mask_secrets(f"{type(e).__name__}: {e}")
            self.error(f"Ошибка при обработке {path.name}: {stats['error_detail']}")
        finally:
            for _hold in space_holds:
                _hold.release()
            discard_part(staged_version)
            self._collect_offline_edits = False
            self._checkpoint_runtime_active = False
            self.close()
            stats["ai_usage"] = self.get_usage_snapshot()
            # Честный статус ИИ: подключение к серверу ≠ вычитка. Если провайдер отказал
            # (429, обрыв), ни одна порция не проверена и нет ни одного учтённого ответа —
            # книга не считается обработанной ИИ.
            stats["proofread_batches_ok"] = int(getattr(self, "_proofread_ok_batches", 0) or 0)
            stats["proofread_unverified_paragraphs"] = int(
                getattr(self, "_proofread_unverified_paragraphs", 0) or 0
            )
            stats["ai_degraded"] = bool(self.server_ok is False)
            stats["proofread_total_paragraphs"] = int(getattr(self, "_proofread_total_paragraphs", 0) or 0)
            stats["proofread_incomplete"] = bool(getattr(self, "_proofread_incomplete", False))
            stats["ai_requested"] = bool(use_ai and str(model or "").strip())
            stats["rate_limit_hits"] = int(getattr(self, "_rate_limit_hits", 0) or 0)
            stats["ai_failure"] = (
                str(getattr(self, "_ai_failure_kind", "") or "")
                if (stats["ai_degraded"] or stats["proofread_incomplete"]) else ""
            )
            if stats["ai_failure"] == "quota" and getattr(self, "_quota_info", None):
                stats["ai_quota"] = dict(self._quota_info)
            if (
                stats.get("used_ai")
                and self.server_ok is False
                and stats["proofread_batches_ok"] == 0
                and int((stats["ai_usage"] or {}).get("requests") or 0) == 0
            ):
                stats["used_ai"] = False
            stats["elapsed_sec"] = round(max(0.0, time.monotonic() - t_pipeline_start), 1)
            stats["finished_at"] = time.time()
            stats["ai_provider_id"] = eff_pid if stats.get("used_ai") else ""
            stats["proofread_mode"] = str(proofread_mode or "") if (ai_proofread and stats.get("used_ai")) else ""
            stats["fast_no_think"] = bool(fast_no_think)
            stats["save_mode"] = str(save_mode or "")
            stats["ai_outcome"] = compute_ai_outcome(stats)
            if getattr(self, "_bin_holders", None):
                try:
                    self.restore_binaries()
                except Exception:
                    pass
        return stats

    def _space_gate(self, holds: list, *, path: Path, xml_text: str, out_fmt: str, native: bool, draft: bool,
                    out_path: Path | None, work_path: Path | None, backup: Path | None, data_dir: Path | None):
        """Место перед записью книги (этап 16): том результата, рабочей копии и резерва — каждый один раз.

        Возвращает ``None`` (место закреплено в ``holds``) или готовый отказ ``Fb2SaveResult``:
        ничего не записано, исходник и прежние файлы целы.
        """
        data = len(xml_text.encode("utf-8"))
        try:
            src_size = int(path.stat().st_size)
        except OSError:
            src_size = 0
        plan = diskspace.SpacePlan()
        baseline = None
        if draft and native and data_dir is not None:
            baseline = lib_store.native_baseline_path(data_dir, lib_store.make_entry_id(path))
        need = diskspace.plan_book_write(
            plan, target=out_path, size=data, fmt=out_fmt, native_epub=native,
            target_size=max(src_size, data) if native else None, force_work=draft,
            work=work_path, backup=backup, backup_size=src_size if backup else 0,
            baseline=baseline, baseline_size=src_size, label=path.name,
        )
        if draft and native and work_path is not None:
            need.add(work_path, src_size, temp=True)  # пробная сборка EPUB рядом с черновиком
        hold = diskspace.reserve(plan, workers=1)
        if hold.ok:
            holds.append(hold)
            return None
        verdict = hold.verdict
        message = diskspace.verdict_message(verdict, self._ui_lang)
        kind = "unavailable" if verdict.status == "unavailable" else "no_space"
        return fbs.Fb2SaveResult(
            ok=False, valid=True, path=None, target_path=out_path or work_path or path,
            errors=(message,), message=message, error_kind=kind,
        )

    def _save_native_draft(self, path: Path, xml_text: str, root, stats: dict, native_info: dict, *,
                           work_path: Path, data_dir: Path, fallback_title: str):
        """Черновик нативного EPUB: эталон исходника в ``baselines/`` + пробная сборка (dry-run).

        Непереносимые правки попадают в ``stats["native_skipped"]`` уже сейчас (в ревью), а не
        сюрпризом при «Сохранить». Итоговый EPUB не создаётся.
        """
        from ..formats.epub_native import find_baseline

        sha = str(native_info.get("sha") or "")
        app_baseline = lib_store.native_baseline_path(data_dir, lib_store.make_entry_id(path))
        kept = fmt_output.ensure_native_baseline(path, sha, app_baseline)
        if kept is not None:
            stats["baseline_path"] = str(kept)
        baseline = find_baseline([kept, path, path.with_name(path.name + ".bak")], sha)
        if baseline is None:
            _msg = tr("epub.native.baseline_missing", self._ui_lang)
            fmt_output.save_projection(fmt_output.draft_projection_path(work_path), xml_text)
            return fbs.Fb2SaveResult(
                ok=False, valid=True, path=None, target_path=None, errors=(_msg,), message=_msg,
            ), None
        save_result, native_res = fmt_output.draft_native_book(
            xml_text, baseline=baseline, work_path=work_path,
            fallback_title=fallback_title, lang=self._ui_lang,
        )
        stats["native_changed"] = int(native_res.changed_blocks)
        stats["native_merged"] = int(native_res.merged_blocks)
        indices = {}
        if native_res.skipped:
            from ..formats.epub_native.projection import ATTR_REF
            indices = {p.get(ATTR_REF): i for i, p in enumerate(iter_editable_paragraphs(root))}
        stats["native_skipped"] = [
            {
                "ref": s.ref,
                "chapter": s.chapter,
                "reason": s.reason,
                "before": s.before,
                "after": s.after,
                "p_idx": indices.get(s.ref),
            }
            for s in native_res.skipped
        ]
        for _w in native_res.warnings:
            self.warn(_w)
        return save_result, native_res

    def _native_load_error(self, path: Path, exc: Exception, issue_texts: list[str]) -> dict:
        """Результат для EPUB, который не удалось открыть в нативном режиме (DRM, не архив…)."""
        detail = "; ".join(issue_texts) if issue_texts else diagnostics.mask_secrets(
            f"{type(exc).__name__}: {exc}"
        )
        return {
            "path": str(path),
            "name": path.name,
            "status": "error",
            "error": issue_texts[0] if issue_texts else msg_catalog.full_text("load_failed"),
            "error_detail": detail,
            "error_stage": "load",
            "encoding_in": "",
            "converted_from": None,
            "pipeline_mode": fmt_registry.PIPELINE_NATIVE_EPUB,
            "paragraphs_fixed": 0,
            "headings_found": 0,
            "ocr_merged": 0,
            "broken_links_removed": 0,
            "empty_removed": 0,
            "metadata_restored": 0,
            "typography_fixed": 0,
            "text_corrected": 0,
            "fixed_path": None,
            "backup_path": None,
            "invalid_path": None,
            "xsd_report_path": None,
            "tree": [],
            "preview_lines": [],
            "original_xml": "",
            "result_xml": "",
            "used_ai": False,
            "ai_model_used": "",
            "import_warnings": list(issue_texts),
            "xsd_valid": False,
            "xsd_fixed": False,
            "xsd_errors": [],
            "xsd_actions": [],
        }

    def _select_book_language(self, root):
        lang = root.findtext("./{*}description/{*}title-info/{*}lang") or ""
        lang = lang.strip().lower().replace("_", "-").split("-")[0]
        if lang in ("", "und", "auto"):
            lang = detect_body_language(root)
        self._book_language = lang
        self._language_profile = self._profile_override or get_language_profile(lang)
        self._emit_event({"type": "book_language", **self._language_fields()})

    def _language_fields(self):
        return {"language": self._book_language or self._language_profile.code,
                "language_profile": self._language_profile.code}

    def _profile_signature(self, signature):
        # Legacy checkpoints were exclusively Russian.
        code = self._language_profile.code
        if code == "ru":
            return signature
        return hashlib.sha256(f"{code}:{signature}".encode()).hexdigest()

    def process_file(
        self,
        path,
        *,
        fix_encoding: bool = True,
        fix_structure: bool = True,
        fix_typography: bool = True,
        ai_metadata: bool = True,
        ai_headings: bool = True,
        ai_ocr: bool = True,
        ai_proofread: bool = False,
        use_ai: bool = False,
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        save_mode: str = "sidecar",
        timeout: float = 120.0,
        batch_size: int = 0,
        batch_char_budget: int = 0,
        max_paragraphs: int = 0,
        ai_concurrency: int = 0,
        fast_no_think: bool = True,
        proofread_mode: str = "smart",
        checkpoint_dir: Path | None = None,
        custom_dictionary: list[str] | None = None,
        excluded_auto_terms: list[str] | None = None,
        excluded_auto_terms_provider=None,
        verify_review_edits: bool = True,
        ai_arbiter_enabled: bool = True,
        concurrency: int = 1,
        library_dir: Path | str | None = None,
        backup_source: bool = True,
        provider_id: str = "",
        model_pricing: dict | None = None,
        checkpoint_action: str = "resume",
        openrouter_provider: str = "",
        openrouter_allow_fallbacks: bool = False,
        output_format: str = "fb2",
        work_dir: Path | str | None = None,
        pipeline_mode: str = fmt_registry.PIPELINE_FB2,
        write_output: bool = True,
        preserve_version_outputs: bool = False,
    ) -> dict:
        """Обрабатывает книгу.

        ``write_output=False`` — черновик: XSD-проверка (или пробная сборка нативного EPUB),
        рабочая копия ``work/<id>.fb2`` (``.draft.fb2`` для нативного EPUB) и эталон исходника в
        ``baselines/`` — только в служебной папке приложения; итоговый файл и папка книги в
        библиотеке не создаются (``stats["draft"] = True``, ``fixed_path = None``).
        """
        path = Path(path)
        suffix = path.suffix.lower()
        if suffix not in ALL_EXTS:
            raise ValueError(f"Неподдерживаемый формат «{suffix or 'без расширения'}»")
        # Нативный контур возможен только для EPUB; всё остальное идёт прежним путём.
        native = (
            fmt_registry.normalize_pipeline_mode(pipeline_mode) == fmt_registry.PIPELINE_NATIVE_EPUB
            and suffix == ".epub"
        )
        native_doc = None
        native_info: dict = {}
        native_fallback_note = ""
        if native:
            from ..formats.epub_native import NativeEpubDocument, NativeEpubError

            try:
                native_doc = NativeEpubDocument.load(path)
                native_info = {"sig": native_doc.sig, "sha": native_doc.sha256}
            except core.StopRequested:
                raise
            except NativeEpubError as e:
                texts = [i.text(self._ui_lang) for i in e.issues]
                if e.code in ("not_zip", "drm", "too_big"):
                    return self._native_load_error(path, e, texts)
                # Необычный архив: пробуем прежний путь через конвертацию в FB2.
                native, native_fallback_note = False, (texts[0] if texts else "")
            except Exception:
                native, native_fallback_note = False, tr("epub.native.fallback", self._ui_lang)
        pipeline_mode = fmt_registry.PIPELINE_NATIVE_EPUB if native else fmt_registry.PIPELINE_FB2
        self._ckpt_pipeline_mode = pipeline_mode

        import_warnings: list[str] = []
        if native_fallback_note:
            import_warnings.append(native_fallback_note)
        if native:
            import_warnings = [i.text(self._ui_lang) for i in native_doc.issues]
        if native:
            tree = native_doc.projection.tree
            source_enc = tr("epub.native.label", self._ui_lang)
        elif suffix in FB2_EXTS:
            try:
                tree, source_enc = self.load_and_clean(path, fix_encoding=fix_encoding)
            except core.StopRequested:
                raise
            except Exception as e:
                return {
                    "path": str(path),
                    "name": path.name,
                    "status": "error",
                    "error": msg_catalog.full_text("load_failed"),
                    "error_detail": diagnostics.mask_secrets(f"{type(e).__name__}: {e}"),
                    "error_stage": "load",
                    "encoding_in": "",
                    "converted_from": None,
                    "paragraphs_fixed": 0,
                    "headings_found": 0,
                    "ocr_merged": 0,
                    "broken_links_removed": 0,
                    "empty_removed": 0,
                    "metadata_restored": 0,
                    "typography_fixed": 0,
                    "text_corrected": 0,
                    "fixed_path": None,
                    "backup_path": None,
                    "invalid_path": None,
                    "xsd_report_path": None,
                    "tree": [],
                    "preview_lines": [],
                    "original_xml": "",
                    "result_xml": "",
                    "used_ai": False,
                    "ai_model_used": "",
                    "import_warnings": [],
                    "xsd_valid": False,
                    "xsd_fixed": False,
                    "xsd_errors": [],
                    "xsd_actions": [],
                }
        else:
            try:
                raw = path.read_bytes()
                if suffix == ".epub":
                    fb2_text = _epub_to_fb2_v2(
                        raw,
                        fallback_title=path.stem,
                        warnings=import_warnings,
                    )
                else:
                    fb2_text = convert_to_fb2_v2(raw, path.name)
                parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
                root = etree.parse(core.io.BytesIO(fb2_text.encode("utf-8")), parser).getroot()
                if root is None:
                    raise ValueError(f"Не удалось сконвертировать {path.name} в FB2")
                tree, source_enc = root.getroottree(), "(импорт)"
            except core.StopRequested:
                raise
            except Exception as e:
                return {
                    "path": str(path),
                    "name": path.name,
                    "status": "error",
                    "error": msg_catalog.full_text("load_failed"),
                    "error_detail": diagnostics.mask_secrets(f"{type(e).__name__}: {e}"),
                    "error_stage": "convert",
                    "encoding_in": "",
                    "converted_from": suffix,
                    "paragraphs_fixed": 0,
                    "headings_found": 0,
                    "ocr_merged": 0,
                    "broken_links_removed": 0,
                    "empty_removed": 0,
                    "metadata_restored": 0,
                    "typography_fixed": 0,
                    "text_corrected": 0,
                    "fixed_path": None,
                    "backup_path": None,
                    "invalid_path": None,
                    "xsd_report_path": None,
                    "tree": [],
                    "preview_lines": [],
                    "original_xml": "",
                    "result_xml": "",
                    "used_ai": False,
                    "ai_model_used": "",
                    "import_warnings": list(import_warnings),
                    "xsd_valid": False,
                    "xsd_fixed": False,
                    "xsd_errors": [],
                    "xsd_actions": [],
                }

        self._select_book_language(tree.getroot())
        if not self._language_profile.allow_proofread:
            ai_ocr = ai_headings = ai_proofread = False
            use_ai = bool(use_ai and ai_metadata)

        mode_norm = "full" if str(proofread_mode or "smart").lower() == "full" else "smart"
        workers = max(1, min(4, int(concurrency or 1)))
        preprocess_fingerprint = make_preprocess_fingerprint(
            fix_encoding=bool(fix_encoding),
            fix_structure=bool(fix_structure),
            fix_typography=bool(fix_typography),
            ai_metadata=bool(ai_metadata),
            ai_headings=bool(ai_headings),
            ai_ocr=bool(ai_ocr),
            proofread_mode=mode_norm,
            batch_size=batch_size,
            fast_no_think=bool(fast_no_think),
            use_ai=bool(use_ai),
            model=model,
            pipeline_mode=pipeline_mode,
        )
        preset_sig = make_checkpoint_preset_sig(
            mode_norm,
            batch_size,
            custom_dictionary=custom_dictionary,
            verify_review_edits=verify_review_edits,
            ai_arbiter_enabled=ai_arbiter_enabled,
            concurrency=workers,
        )
        preset_sig = self._profile_signature(preset_sig)
        legacy_preset_sig = preset_sig
        if suffix == ".epub":
            # Два режима EPUB используют независимые ключи чекпоинтов.
            preset_sig = hashlib.sha256(f"{pipeline_mode}:{preset_sig}".encode()).hexdigest()
        self._init_checkpoint_runtime()

        resume_ckpt = None
        restored_tree = None
        restored_enc = ""
        if str(checkpoint_action or "resume").strip().lower() == "restart":
            try:
                clear_proofread_checkpoint(path, checkpoint_dir, pipeline_mode=pipeline_mode)
            except Exception:
                pass
            self._purge_source_checkpoints(path, checkpoint_dir, pipeline_mode=pipeline_mode)
            resume_ckpt = None
        else:
            try:
                resume_ckpt = load_resume_checkpoint(
                    path,
                    checkpoint_dir,
                    mode=mode_norm,
                    preset_sig=preset_sig,
                    preprocess_fingerprint=preprocess_fingerprint,
                    pipeline_mode=pipeline_mode,
                )
                if resume_ckpt is None and suffix == ".epub" and native:
                    legacy_ckpt = load_resume_checkpoint(
                        path,
                        checkpoint_dir,
                        mode=mode_norm,
                        preset_sig=legacy_preset_sig,
                        preprocess_fingerprint=preprocess_fingerprint,
                        pipeline_mode=pipeline_mode,
                    )
                    if (
                        isinstance(legacy_ckpt, dict)
                        and str(legacy_ckpt.get("native_sig") or "") == native_info["sig"]
                    ):
                        snap_legacy = None
                        if "encoding" in [str(s) for s in (legacy_ckpt.get("completed_stages") or []) if str(s)]:
                            snap_legacy = load_checkpoint_snapshot(
                                path, None, checkpoint_dir, preset_sig=legacy_preset_sig, as_text=True
                            )
                        migrated = dict(legacy_ckpt)
                        migrated["preset_sig"] = preset_sig
                        if snap_legacy:
                            save_checkpoint_snapshot(path, snap_legacy, checkpoint_dir, preset_sig=preset_sig)
                        save_proofread_checkpoint(path, migrated, checkpoint_dir, preset_sig=preset_sig)
                        clear_proofread_checkpoint(
                            path, checkpoint_dir, preset_sig=legacy_preset_sig, pipeline_mode=pipeline_mode
                        )
                        resume_ckpt = migrated
            except Exception:
                resume_ckpt = None
            if resume_ckpt and resume_ckpt.get("language_profile", "ru") != self._language_profile.code:
                resume_ckpt = None
            if resume_ckpt is not None:
                try:
                    ckpt_stages = [
                        str(s) for s in (resume_ckpt.get("completed_stages") or []) if str(s)
                    ]
                    if "encoding" in ckpt_stages:
                        snap_text = load_checkpoint_snapshot(
                            path,
                            None,
                            checkpoint_dir,
                            preset_sig=str(resume_ckpt.get("preset_sig") or preset_sig) or preset_sig,
                            as_text=True,
                        )
                        parsed = self._parse_snapshot_tree(snap_text)
                        if parsed is not None:
                            restored_tree = parsed
                            restored_enc = str(
                                resume_ckpt.get("encoding_in")
                                or resume_ckpt.get("source_enc")
                                or "UTF-8"
                            )
                except Exception:
                    restored_tree = None
                    restored_enc = ""

        if native and isinstance(resume_ckpt, dict):
            # Честный Resume: продолжаем только если исходный EPUB и разбор книги те же.
            if str(resume_ckpt.get("native_sig") or "") != native_info["sig"]:
                try:
                    clear_proofread_checkpoint(
                        path, checkpoint_dir, preset_sig=preset_sig, pipeline_mode=pipeline_mode
                    )
                except Exception:
                    pass
                resume_ckpt, restored_tree, restored_enc = None, None, ""

        if restored_tree is not None:
            tree, source_enc = restored_tree, restored_enc
        resume_skip_stages = (
            [str(s) for s in (resume_ckpt.get("completed_stages") or []) if str(s)]
            if (restored_tree is not None and isinstance(resume_ckpt, dict))
            else []
        )

        stats = self._run_pipeline(
            path,
            tree,
            source_enc,
            fix_encoding=fix_encoding,
            fix_structure=fix_structure,
            fix_typography=fix_typography,
            ai_metadata=ai_metadata,
            ai_headings=ai_headings,
            ai_ocr=ai_ocr,
            ai_proofread=ai_proofread,
            use_ai=use_ai,
            base_url=base_url,
            api_key=api_key,
            model=model,
            save_mode=save_mode,
            timeout=timeout,
            batch_size=batch_size,
            batch_char_budget=batch_char_budget,
            max_paragraphs=max_paragraphs,
            ai_concurrency=ai_concurrency,
            fast_no_think=fast_no_think,
            proofread_mode=proofread_mode,
            checkpoint_dir=checkpoint_dir,
            custom_dictionary=custom_dictionary,
            excluded_auto_terms=excluded_auto_terms,
            excluded_auto_terms_provider=excluded_auto_terms_provider,
            verify_review_edits=verify_review_edits,
            ai_arbiter_enabled=ai_arbiter_enabled,
            concurrency=concurrency,
            library_dir=library_dir,
            backup_source=backup_source,
            provider_id=provider_id,
            model_pricing=model_pricing,
            checkpoint_action=checkpoint_action,
            openrouter_provider=openrouter_provider,
            openrouter_allow_fallbacks=openrouter_allow_fallbacks,
            resume_ckpt=resume_ckpt,
            resume_skip_stages=resume_skip_stages,
            snapshot_restored=restored_tree is not None,
            preprocess_fingerprint=preprocess_fingerprint,
            preset_sig=preset_sig,
            output_format=output_format,
            work_dir=work_dir,
            pipeline_mode=pipeline_mode,
            native_info=native_info,
            write_output=write_output,
            preserve_version_outputs=preserve_version_outputs,
        )
        if native:
            stats["converted_from"] = None
            stats["import_warnings"] = list(import_warnings)
        elif suffix not in FB2_EXTS:
            stats["converted_from"] = suffix
            stats["import_warnings"] = list(import_warnings)
        else:
            stats.setdefault("converted_from", None)
            stats.setdefault("import_warnings", [])
        return stats
