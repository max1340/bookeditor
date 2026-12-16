# -*- coding: utf-8 -*-
"""Провайдеры ИИ, загрузка каталогов моделей и расчёт стоимости обработки."""

from __future__ import annotations

import ipaddress
import json
import math
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from ..i18n import normalize_lang, tr

PROVIDER_ORDER = ("local", "openrouter", "google", "custom")

PROVIDER_DEFS: dict[str, dict] = {
    "local": {
        "id": "local",
        "label": "Локальный",
        "title": "Локальный сервер",
        "default_url": "http://127.0.0.1:1337/v1",
        "is_local": True,
        "requires_key": False,
        "key_placeholder": "Ключ (если включён в Atomic Chat / LM Studio)",
        "key_hint": "Для локального запуска ключ обычно не нужен (бесплатно).",
        "description": "LM Studio, Ollama, Atomic Chat на вашем ПК",
    },
    "openrouter": {
        "id": "openrouter",
        "label": "OpenRouter",
        "title": "OpenRouter",
        "default_url": "https://openrouter.ai/api/v1",
        "is_local": False,
        "requires_key": True,
        "key_placeholder": "sk-or-v1-…",
        "key_hint": "Ключ API с openrouter.ai/keys. Цены подтягиваются автоматически.",
        "description": "Единый ключ для Qwen, DeepSeek, Claude и др.",
    },
    "google": {
        "id": "google",
        "label": "Google Gemini",
        "title": "Google Gemini API",
        "default_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "is_local": False,
        "requires_key": True,
        "key_placeholder": "AIza…",
        "key_hint": "Ключ из Google AI Studio (aistudio.google.com/apikey).",
        "description": "Прямой API Google AI Studio",
    },
    "custom": {
        "id": "custom",
        "label": "Свой API",
        "title": "Свой OpenAI-совместимый API",
        "default_url": "https://api.openai.com/v1",
        "is_local": False,
        "requires_key": False,
        "key_placeholder": "sk-…",
        "key_hint": "Любой OpenAI-совместимый endpoint (OpenAI, DeepSeek, Groq, Together и др.).",
        "description": "Любой OpenAI-совместимый сервер",
    },
}

# Упорядочено от более специфичных суффиксов (-lite, -mini, -nano) к общим.
# Тарифы в USD за 1 миллион токенов: (pattern, input_per_1m, output_per_1m).
KNOWN_MODEL_PRICING: tuple[tuple[str, float, float], ...] = (
    ("gemini-3.8-flash", 0.75, 3.75),
    ("gemini-3.6-flash", 0.75, 3.75),
    ("gemini-3.5-flash-lite", 0.30, 2.50),
    ("gemini-3-flash", 0.50, 3.00),
    ("gemini-2.5-flash-lite", 0.10, 0.40),
    ("gemini-2.5-flash", 0.30, 2.50),
    ("gemini-2.5-pro", 1.25, 10.00),
    ("gemini-2.0-flash-lite", 0.075, 0.30),
    ("gemini-2.0-flash", 0.10, 0.40),
    ("gemini-1.5-flash-8b", 0.0375, 0.15),
    ("gemini-1.5-flash", 0.075, 0.30),
    ("gemini-1.5-pro", 1.25, 5.00),
    ("gpt-4.1-nano", 0.10, 0.40),
    ("gpt-4.1-mini", 0.40, 1.60),
    ("gpt-4.1", 2.00, 8.00),
    ("gpt-4o-mini", 0.15, 0.60),
    ("gpt-4o", 2.50, 10.00),
    ("o4-mini", 1.10, 4.40),
    ("o3-mini", 1.10, 4.40),
    ("claude-sonnet-4", 3.00, 15.00),
    ("claude-3.7-sonnet", 3.00, 15.00),
    ("claude-3.5-sonnet", 3.00, 15.00),
    ("claude-3.5-haiku", 0.80, 4.00),
    ("deepseek-reasoner", 0.55, 2.19),
    ("deepseek-r1", 0.55, 2.19),
    ("deepseek-chat", 0.27, 1.10),
    ("deepseek-v3", 0.27, 1.10),
    ("qwen3-235b", 0.20, 0.80),
    ("qwen-2.5-72b", 0.35, 0.40),
)

_PRIORITY_PREFIXES = (
    "gemini-3",
    "gemini-2.5",
    "google/gemini-3",
    "google/gemini-2.5",
    "google/gemini-2.0",
    "anthropic/claude-sonnet",
    "openai/gpt-4.1",
    "openai/gpt-4o",
    "deepseek/",
)


class ProviderHTTPError(Exception):
    """HTTP-ошибка провайдера с атрибутом status_code для единой классификации."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = int(status_code)


def list_provider_defs() -> list[dict]:
    return [dict(PROVIDER_DEFS[pid]) for pid in PROVIDER_ORDER]


def localize_provider_def(pdef: dict, lang: str = "ru") -> dict:
    """Return a copy of provider definition with UI strings localized to ``lang``."""
    out = dict(pdef)
    clean = normalize_lang(lang)
    if clean == "ru":
        return out
    pid = str(out.get("id") or "local").strip().lower()
    for field in ("label", "title", "key_placeholder", "key_hint", "description"):
        key = f"provider.{pid}.{field}"
        translated = tr(key, clean)
        if translated != key:
            out[field] = translated
    return out


def get_provider_defs_localized(lang: str = "ru") -> list[dict]:
    """List provider definitions localized to ``lang``."""
    return [localize_provider_def(PROVIDER_DEFS[pid], lang) for pid in PROVIDER_ORDER]


def get_provider_def(provider_id: str) -> dict:
    pid = str(provider_id or "").strip().lower()
    return dict(PROVIDER_DEFS.get(pid) or PROVIDER_DEFS["local"])


def default_providers_config() -> dict[str, dict]:
    return {
        pid: {
            "base_url": PROVIDER_DEFS[pid]["default_url"],
            "api_key": "",
            "model": "",
            "models_cache": [],
        }
        for pid in PROVIDER_ORDER
    }


def is_local_url(url: str) -> bool:
    raw = (url or "").strip()
    if not raw:
        return True
    if "://" not in raw:
        raw = "http://" + raw
    try:
        host = (urlsplit(raw).hostname or "").strip().lower()
    except Exception:
        return False
    if not host or host in ("localhost", "0.0.0.0", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_loopback or ip.is_private or ip.is_link_local)
    except ValueError:
        return host.endswith(".local")


def infer_provider_from_url(url: str) -> str:
    raw = (url or "").strip().lower()
    if not raw:
        return "local"
    if "openrouter.ai" in raw:
        return "openrouter"
    if "generativelanguage.googleapis.com" in raw:
        return "google"
    if is_local_url(raw):
        return "local"
    return "custom"


def normalize_provider_url(provider_id: str, url: str = "") -> str:
    pid = str(provider_id or "").strip().lower()
    pdef = PROVIDER_DEFS.get(pid) or PROVIDER_DEFS["local"]
    raw = (url or "").strip()
    if not raw:
        return pdef["default_url"]

    if "://" not in raw:
        scheme = "http://" if (pid == "local" or is_local_url(raw)) else "https://"
        raw = scheme + raw.lstrip("/")

    parts = urlsplit(raw)
    host_low = (parts.hostname or "").lower()
    path = (parts.path or "").rstrip("/")

    if (pid == "openrouter" or "openrouter.ai" in host_low) and path in ("", "/v1"):
        path = "/api/v1"
    elif (pid == "google" or "generativelanguage.googleapis.com" in host_low) and path in (
        "",
        "/v1",
        "/v1beta",
        "/openai",
    ):
        path = "/v1beta/openai"
    elif not path:
        path = "/v1"

    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def extra_headers_for_provider(provider_id: str, base_url: str = "") -> dict[str, str]:
    pid = str(provider_id or "").strip().lower()
    if pid == "openrouter" or "openrouter.ai" in (base_url or "").lower():
        return {
            "HTTP-Referer": "https://fb2repair.studio",
            "X-Title": "FB2 Repair Studio",
        }
    return {}


def _to_per_1m(raw_val) -> float | None:
    if raw_val is None or raw_val == "":
        return None
    try:
        v = float(raw_val)
    except (TypeError, ValueError):
        return None
    if v < 0:
        return None
    return round(v * 1_000_000.0, 6)


def make_catalog_item(
    model_id: str,
    *,
    name: str = "",
    input_per_1m: float | None = None,
    output_per_1m: float | None = None,
    context_length: int | None = None,
    price_source: str = "unknown",
    is_local: bool = False,
) -> dict:
    mid = str(model_id or "").strip()
    ctx = None
    if context_length is not None:
        try:
            c_int = int(context_length)
            if c_int > 0:
                ctx = c_int
        except (TypeError, ValueError):
            ctx = None
    return {
        "id": mid,
        "name": str(name or "").strip() or mid,
        "input_per_1m": float(input_per_1m) if isinstance(input_per_1m, (int, float)) else None,
        "output_per_1m": float(output_per_1m) if isinstance(output_per_1m, (int, float)) else None,
        "context_length": ctx,
        "price_source": str(price_source or ("local" if is_local else "unknown")),
        "is_local": bool(is_local),
    }


def sanitize_models_cache(raw_items, *, is_local: bool = False, limit: int = 500) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    if not isinstance(raw_items, list):
        return out
    for it in raw_items:
        if isinstance(it, str):
            mid = it.strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            out.append(
                make_catalog_item(
                    mid,
                    input_per_1m=0.0 if is_local else None,
                    output_per_1m=0.0 if is_local else None,
                    price_source="local" if is_local else "unknown",
                    is_local=is_local,
                )
            )
        elif isinstance(it, dict):
            mid = str(it.get("id") or "").strip()
            if not mid or mid in seen:
                continue
            seen.add(mid)
            out.append(
                make_catalog_item(
                    mid,
                    name=str(it.get("name") or mid),
                    input_per_1m=it.get("input_per_1m"),
                    output_per_1m=it.get("output_per_1m"),
                    context_length=it.get("context_length"),
                    price_source=str(it.get("price_source") or ("local" if is_local else "unknown")),
                    is_local=bool(it.get("is_local", is_local)),
                )
            )
        if len(out) >= limit:
            break
    return out


def resolve_model_pricing(
    provider_id: str,
    model_id: str,
    base_url: str = "",
    catalog_item: dict | None = None,
) -> dict:
    pid = str(provider_id or "").strip().lower()
    local_flag = pid == "local" or (not pid and is_local_url(base_url)) or (pid == "custom" and is_local_url(base_url))
    if local_flag:
        return {
            "input_per_1m": 0.0,
            "output_per_1m": 0.0,
            "is_local": True,
            "price_source": "local",
        }

    if isinstance(catalog_item, dict):
        ci_in = catalog_item.get("input_per_1m")
        ci_out = catalog_item.get("output_per_1m")
        if isinstance(ci_in, (int, float)) and isinstance(ci_out, (int, float)):
            return {
                "input_per_1m": float(ci_in),
                "output_per_1m": float(ci_out),
                "is_local": False,
                "price_source": str(catalog_item.get("price_source") or "api"),
            }

    low = str(model_id or "").strip().lower()
    if low.endswith(":free"):
        return {
            "input_per_1m": 0.0,
            "output_per_1m": 0.0,
            "is_local": False,
            "price_source": "catalog",
        }

    tail = low.split("/", 1)[-1]
    if tail.startswith("models/"):
        tail = tail[7:]
    tail = tail.split(":", 1)[0]

    for pat, in_rate, out_rate in KNOWN_MODEL_PRICING:
        if pat in tail or pat in low:
            return {
                "input_per_1m": float(in_rate),
                "output_per_1m": float(out_rate),
                "is_local": False,
                "price_source": "catalog",
            }

    return {
        "input_per_1m": None,
        "output_per_1m": None,
        "is_local": False,
        "price_source": "unknown",
    }


# ---------------------------------------------------------------------------
# Выбор провайдера-хоста OpenRouter и тарифа под него
# ---------------------------------------------------------------------------

def build_openrouter_provider_payload(
    provider_tag: str | None,
    allow_fallbacks: bool = False,
) -> dict | None:
    """Собирает поле ``provider`` для тела запроса к OpenRouter.

    - пустой/None ``provider_tag`` → ``None`` (ограничение не передаётся);
    - конкретный провайдер, без фолбэков → ``{"only": [tag], "allow_fallbacks": False}``;
    - конкретный провайдер, с фолбэками → ``{"order": [tag], "allow_fallbacks": True}``.
    """
    tag = str(provider_tag or "").strip()
    if not tag:
        return None
    if allow_fallbacks:
        return {"order": [tag], "allow_fallbacks": True}
    return {"only": [tag], "allow_fallbacks": False}


def apply_openrouter_provider_payload(
    payload: dict | None,
    provider_tag: str | None,
    allow_fallbacks: bool = False,
) -> dict:
    """Возвращает копию тела запроса с добавленным полем ``provider``.

    Если ограничение не нужно (пустой ``provider_tag``), исходный payload
    возвращается без поля ``provider`` и без изменения других ключей.
    """
    out = dict(payload) if isinstance(payload, dict) else {}
    provider = build_openrouter_provider_payload(provider_tag, allow_fallbacks)
    if provider is not None:
        out["provider"] = provider
    return out


def _openrouter_default_pricing(model_id: str, fallback_pricing: dict | None = None) -> dict:
    """Базовый прайс OpenRouter: переданный fallback либо каталог/шаблоны."""
    if isinstance(fallback_pricing, dict):
        has_rates = isinstance(fallback_pricing.get("input_per_1m"), (int, float)) or isinstance(
            fallback_pricing.get("output_per_1m"), (int, float)
        )
        if has_rates or fallback_pricing.get("price_source"):
            return dict(fallback_pricing)
    return resolve_model_pricing("openrouter", model_id)


def resolve_openrouter_model_pricing(
    model_id: str,
    provider_tag: str = "",
    *,
    api_key: str = "",
    force_refresh: bool = False,
    fallback_pricing: dict | None = None,
) -> dict:
    """Выбирает тариф модели с учётом выбранного провайдера-хоста OpenRouter.

    Единицы сохраняются как в catalog.py: USD за 1 миллион токенов
    (``input_per_1m``, ``output_per_1m``, а также ``cache_read_per_1m``).
    Цены в ``fetch_openrouter_endpoints`` уже приведены к per-1M, поэтому
    дополнительное умножение не выполняется.

    - ``provider_tag`` пустой или endpoint с таким тегом не найден → дефолтный
      прайс модели (``fallback_pricing`` либо каталог/шаблоны, как раньше);
    - ошибки сети/API не пробрасываются, а приводят к fallback на дефолт.
    """
    tag = str(provider_tag or "").strip().lower()
    if not tag:
        return _openrouter_default_pricing(model_id, fallback_pricing)

    try:
        # Ленивый импорт: openrouter_endpoints импортирует catalog.py.
        from .openrouter_endpoints import fetch_openrouter_endpoints

        data = fetch_openrouter_endpoints(
            model_id,
            api_key=api_key,
            force_refresh=force_refresh,
        )
    except Exception:
        return _openrouter_default_pricing(model_id, fallback_pricing)

    endpoints = data.get("endpoints") if isinstance(data, dict) else None
    if not isinstance(endpoints, list):
        return _openrouter_default_pricing(model_id, fallback_pricing)

    match = None
    for ep in endpoints:
        if isinstance(ep, dict) and str(ep.get("tag") or "").strip().lower() == tag:
            match = ep
            break
    if match is None:
        return _openrouter_default_pricing(model_id, fallback_pricing)

    pricing = match.get("pricing") if isinstance(match.get("pricing"), dict) else {}
    prompt = pricing.get("prompt_per_1m")
    completion = pricing.get("completion_per_1m")
    if prompt is None and completion is None:
        return _openrouter_default_pricing(model_id, fallback_pricing)

    return {
        "input_per_1m": float(prompt) if isinstance(prompt, (int, float)) else None,
        "output_per_1m": float(completion) if isinstance(completion, (int, float)) else None,
        "cache_read_per_1m": (
            float(pricing["cache_read_per_1m"])
            if isinstance(pricing.get("cache_read_per_1m"), (int, float))
            else None
        ),
        "is_local": False,
        "price_source": "openrouter_endpoint",
        "provider_tag": match.get("tag") or tag,
        "provider_name": str(match.get("provider_name") or ""),
    }


def strip_recommended(items, provider_id: str = "") -> list[dict]:
    """Копирует каталог и убирает метки «рекомендуемых» (rec_*) из старых кэшей настроек.

    Рекомендованные модели больше не ведутся: модели меняются каждую неделю,
    список закреплённых пользователь собирает сам.
    """
    copies = [dict(it) for it in (items or []) if isinstance(it, dict) and it.get("id")]
    for it in copies:
        it.pop("rec_key", None)
        it.pop("rec_label", None)
        it.pop("rec_order", None)
    return copies


ESTIMATE_CHARS_PER_TOKEN = 3.5
ESTIMATE_SYSTEM_TOKENS = 700
ESTIMATE_BATCH_OUTPUT_TOKENS = 40
ESTIMATE_EDIT_OUTPUT_RATIO = 0.12
ESTIMATE_REASONING_OUTPUT_MULT = 4.0
ESTIMATE_VERIFY_HIGH = 1.25
ESTIMATE_SHARE: dict[str, tuple[float, float]] = {
    "fast": (0.30, 0.35),
    "full": (1.0, 1.0),
    "light": (0.05, 0.10),
}
EXPENSIVE_INPUT_RATE = 0.50
EXPENSIVE_BOOK_USD = 0.25
EXPENSIVE_WARNING_TEXT = (
    "Выбрана дорогая модель — книга выйдет примерно в ${mid:.2f}. "
    "Для обычной вычитки обычно достаточно моделей за $0.01–$0.04."
)


def _fmt_usd(value: float) -> str:
    if value < 0.01:
        return f"${value:.3f}"
    return f"${value:.2f}"


# ---------------------------------------------------------------------------
# Политика производительности провайдера (символьный бюджет, абзацы, параллельность)
# ---------------------------------------------------------------------------

PERFORMANCE_POLICY_SPECS: dict[str, dict[str, int]] = {
    "local": {"char_budget": 3000, "max_paragraphs": 60, "default_concurrency": 1, "hard_cap": 2},
    "free": {"char_budget": 8000, "max_paragraphs": 110, "default_concurrency": 2, "hard_cap": 3},
    "paid": {"char_budget": 8000, "max_paragraphs": 110, "default_concurrency": 8, "hard_cap": 16},
}
_LOCAL_PROVIDER_ALIASES = {
    "local",
    "ollama",
    "lmstudio",
    "lm-studio",
    "lm studio",
    "atomic",
    "atomic chat",
    "localai",
}
MIN_CUSTOM_CHAR_BUDGET = 200
MAX_CUSTOM_CHAR_BUDGET = 200000
MAX_CUSTOM_PARAGRAPHS = 1000


@dataclass(frozen=True)
class ProviderPerformancePolicy:
    """Лимиты одного запроса и параллельность для типа провайдера."""

    kind: str
    char_budget: int
    max_paragraphs: int
    default_concurrency: int
    hard_cap: int

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "char_budget": self.char_budget,
            "max_paragraphs": self.max_paragraphs,
            "default_concurrency": self.default_concurrency,
            "hard_cap": self.hard_cap,
        }

    def __getitem__(self, key: str):
        return getattr(self, key)

    def get(self, key: str, default=None):
        return getattr(self, key, default)


def _is_local_provider_id(provider_id: str) -> bool:
    pid = str(provider_id or "").strip().lower()
    if not pid:
        return False
    if pid in _LOCAL_PROVIDER_ALIASES:
        return True
    return any(tok in pid for tok in ("ollama", "lmstudio", "lm-studio", "lm studio"))


def resolve_provider_performance_policy(
    provider_id: str | None = None,
    model: str | None = None,
    *,
    base_url: str | None = None,
    is_free: bool | None = None,
    custom_concurrency: int | None = None,
    custom_char_budget: int | None = None,
    custom_max_paragraphs: int | None = None,
) -> ProviderPerformancePolicy:
    """Определяет политику производительности по провайдеру/модели/URL.

    - локальный/loopback/LAN URL (LM Studio, Ollama, localhost, 192.168.*, 10.*,
      172.16-31.*, *.local) → ``local``: 3000/60/1/2;
    - модель с суффиксом ``:free`` или ``is_free=True`` → ``free``: 8000/110/2/3;
    - остальные облачные (OpenRouter, Google Gemini, свой API, неизвестные) →
      ``paid``: 8000/110/8/16.
    """
    pid = str(provider_id or "").strip().lower()
    raw_url = str(base_url or "").strip()
    model_low = str(model or "").strip().lower()

    is_local = _is_local_provider_id(pid)
    if not is_local and raw_url:
        is_local = is_local_url(raw_url)

    if is_local:
        kind = "local"
    elif is_free is True or model_low.endswith(":free"):
        kind = "free"
    else:
        kind = "paid"

    spec = PERFORMANCE_POLICY_SPECS[kind]
    char_budget = int(spec["char_budget"])
    max_paragraphs = int(spec["max_paragraphs"])
    concurrency = int(spec["default_concurrency"])
    hard_cap = int(spec["hard_cap"])

    if custom_char_budget is not None:
        try:
            v = int(custom_char_budget)
        except (TypeError, ValueError):
            v = 0
        if v > 0:
            char_budget = max(MIN_CUSTOM_CHAR_BUDGET, min(MAX_CUSTOM_CHAR_BUDGET, v))

    if custom_max_paragraphs is not None:
        try:
            v = int(custom_max_paragraphs)
        except (TypeError, ValueError):
            v = 0
        if v > 0:
            max_paragraphs = max(1, min(MAX_CUSTOM_PARAGRAPHS, v))

    if custom_concurrency is not None:
        try:
            v = int(custom_concurrency)
        except (TypeError, ValueError):
            v = 0
        if v > 0:
            concurrency = max(1, min(hard_cap, v))

    return ProviderPerformancePolicy(
        kind=kind,
        char_budget=char_budget,
        max_paragraphs=max_paragraphs,
        default_concurrency=concurrency,
        hard_cap=hard_cap,
    )


ESTIMATE_OCR_WINDOW_CHARS = 200
ESTIMATE_OCR_PAIRS_PER_REQUEST = 80
ESTIMATE_HEADINGS_PER_REQUEST = 80
ESTIMATE_VERIFY_PER_REQUEST = 40
ESTIMATE_ARBITER_PER_REQUEST = 45
ESTIMATE_STAGE_KEYS = ("ocr", "headings", "metadata", "proofread", "verify", "arbiter")


def _zero_portions_by_stage() -> dict[str, int]:
    return {key: 0 for key in ESTIMATE_STAGE_KEYS}


def _ceil_requests(count: float, per_request: int) -> int:
    if count <= 0 or per_request <= 0:
        return 0
    return int(math.ceil(float(count) / float(per_request)))


def _combined_batch_count(
    chars_value: float,
    paragraphs_value: int,
    char_budget: int,
    max_paragraphs: int,
) -> int:
    by_chars = _ceil_requests(chars_value, max(1, int(char_budget)))
    by_paras = _ceil_requests(paragraphs_value, max(1, int(max_paragraphs)))
    return max(by_chars, by_paras, 1)


def estimate_run_cost(
    *,
    paragraphs: int,
    chars: int,
    mode: str,
    batch_size: int | None = None,
    fast_no_think: bool = True,
    pricing: dict | None = None,
    provider_id: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    is_free: bool | None = None,
    char_budget: int | None = None,
    max_paragraphs: int | None = None,
    ocr_pairs: int | None = None,
    heading_candidates: int | None = None,
    metadata_items: int | None = None,
    verify_paragraphs: int | None = None,
    arbiter_paragraphs: int | None = None,
    lang: str = "ru",
) -> dict:
    """Ориентировочная смета книги до запуска. mode: offline | fast | full | light.

    Оценка по символам и абзацам: в «быстрой» починке ИИ смотрит примерно 30–35% абзацев
    (фильтр отбирает подозрительные), в «полной» — все абзацы плюс вторая проверка спорных.
    Число батчей: ``max(ceil(chars / char_budget), ceil(paragraphs / max_paragraphs), 1)``.
    """
    mode_clean = str(mode or "").strip().lower()
    paras = max(0, int(paragraphs or 0))
    n_chars = max(0, int(chars or 0))
    pr = dict(pricing or {})
    base = {
        "mode": mode_clean,
        "ai": False,
        "free": True,
        "portions": 0,
        "portions_by_stage": _zero_portions_by_stage(),
        "paragraphs_selected": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cost_low": 0.0,
        "cost_high": 0.0,
        "cost_mid": 0.0,
        "expensive": False,
        "warning": "",
    }
    clean_lang = normalize_lang(lang)
    if mode_clean not in ESTIMATE_SHARE or paras == 0:
        base["text"] = (
            "Free, no AI · runs offline"
            if clean_lang == "en"
            else "Бесплатно, без ИИ · работает офлайн"
        )
        return base

    # При отсутствии явного provider/model выводим тип из прайса (обратная совместимость).
    eff_provider = provider_id
    eff_model = model
    eff_base = base_url
    eff_free = is_free
    if pr.get("is_local"):
        if not eff_provider and not eff_base:
            eff_provider = "local"
    elif eff_free is None and not eff_provider and not eff_model:
        in_r = pr.get("input_per_1m")
        out_r = pr.get("output_per_1m")
        if (
            isinstance(in_r, (int, float))
            and isinstance(out_r, (int, float))
            and float(in_r) == 0
            and float(out_r) == 0
        ):
            eff_free = True

    policy_max_paragraphs = max_paragraphs
    if policy_max_paragraphs is None and batch_size is not None:
        try:
            bs = int(batch_size)
        except (TypeError, ValueError):
            bs = 25
        if bs > 0:
            policy_max_paragraphs = max(5, min(60, bs))

    policy = resolve_provider_performance_policy(
        eff_provider,
        eff_model,
        base_url=eff_base,
        is_free=eff_free,
        custom_char_budget=char_budget,
        custom_max_paragraphs=policy_max_paragraphs,
    )
    eff_char_budget = policy.char_budget
    eff_max_paragraphs = policy.max_paragraphs

    share_lo, share_hi = ESTIMATE_SHARE[mode_clean]

    def _side(share: float) -> dict:
        sel_paras = max(1, round(paras * share))
        sel_chars = n_chars * share
        avg_chars = sel_chars / max(1, sel_paras)

        stages = _zero_portions_by_stage()
        input_tokens = 0.0
        output_tokens = 0.0
        cached_system_tokens = 0.0

        def _add_stage(name: str, requests: int, text_in_tok: float, out_tok: float) -> None:
            nonlocal input_tokens, output_tokens, cached_system_tokens
            req = int(max(0, requests))
            stages[name] = req
            if req <= 0:
                return
            system_tok = req * float(ESTIMATE_SYSTEM_TOKENS)
            input_tokens += float(text_in_tok) + system_tok
            # Первый запрос этапа тарифицируется полностью, остальные system-префиксы кэшируются.
            cached_system_tokens += max(0, req - 1) * float(ESTIMATE_SYSTEM_TOKENS)
            output_tokens += float(out_tok)

        # proofread: основной этап вычитки.
        proof_batches = _combined_batch_count(
            sel_chars, sel_paras, eff_char_budget, eff_max_paragraphs
        )
        body_tok = sel_chars / ESTIMATE_CHARS_PER_TOKEN
        _add_stage(
            "proofread",
            proof_batches,
            body_tok,
            body_tok * ESTIMATE_EDIT_OUTPUT_RATIO + proof_batches * ESTIMATE_BATCH_OUTPUT_TOKENS,
        )

        # ocr: только спорные пары, окна по 200 символов, 80 пар на запрос.
        if ocr_pairs is not None:
            pairs = max(0, int(ocr_pairs))
        else:
            pairs = min(_ceil_requests(sel_chars, ESTIMATE_OCR_WINDOW_CHARS), sel_paras)
        ocr_req = _ceil_requests(pairs, ESTIMATE_OCR_PAIRS_PER_REQUEST)
        ocr_text_tok = pairs * ESTIMATE_OCR_WINDOW_CHARS / ESTIMATE_CHARS_PER_TOKEN
        _add_stage(
            "ocr",
            ocr_req,
            ocr_text_tok,
            ocr_req * ESTIMATE_BATCH_OUTPUT_TOKENS + pairs * 5.0,
        )

        # headings: только неформальные кандидаты, 80 на запрос.
        if heading_candidates is not None:
            heads = max(0, int(heading_candidates))
        else:
            heads = int(math.ceil(sel_paras * 0.10)) if sel_paras >= 10 else 0
        head_req = _ceil_requests(heads, ESTIMATE_HEADINGS_PER_REQUEST)
        head_text_tok = heads * avg_chars / ESTIMATE_CHARS_PER_TOKEN
        _add_stage(
            "headings",
            head_req,
            head_text_tok,
            head_req * ESTIMATE_BATCH_OUTPUT_TOKENS + heads * 3.0,
        )

        # metadata: 0 или 1 запрос.
        if metadata_items is not None:
            meta_req = 1 if int(metadata_items) > 0 else 0
        else:
            meta_req = 1
        _add_stage(
            "metadata",
            meta_req,
            500.0 if meta_req else 0.0,
            200.0 if meta_req else 0.0,
        )

        # verify: двойная проверка спорных, пакеты по 40.
        if verify_paragraphs is not None:
            verify_p = max(0, int(verify_paragraphs))
        elif mode_clean == "full":
            verify_p = int(math.ceil(sel_paras * 0.25))
        else:
            verify_p = 0
        verify_req = _ceil_requests(verify_p, ESTIMATE_VERIFY_PER_REQUEST)
        verify_text_tok = verify_p * avg_chars / ESTIMATE_CHARS_PER_TOKEN
        _add_stage(
            "verify",
            verify_req,
            verify_text_tok,
            verify_text_tok * ESTIMATE_EDIT_OUTPUT_RATIO + verify_req * ESTIMATE_BATCH_OUTPUT_TOKENS,
        )

        # arbiter: разрешение споров, пакеты по 45.
        if arbiter_paragraphs is not None:
            arb_p = max(0, int(arbiter_paragraphs))
        elif mode_clean == "full" and verify_p > 0:
            arb_p = int(math.ceil(verify_p * 0.5))
        else:
            arb_p = 0
        arb_req = _ceil_requests(arb_p, ESTIMATE_ARBITER_PER_REQUEST)
        arb_text_tok = arb_p * avg_chars / ESTIMATE_CHARS_PER_TOKEN
        _add_stage(
            "arbiter",
            arb_req,
            arb_text_tok,
            arb_text_tok * ESTIMATE_EDIT_OUTPUT_RATIO + arb_req * ESTIMATE_BATCH_OUTPUT_TOKENS,
        )

        if not fast_no_think:
            output_tokens *= ESTIMATE_REASONING_OUTPUT_MULT

        return {
            "paragraphs": sel_paras,
            "batches": sum(stages.values()),
            "stages": stages,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cached_system_tokens": cached_system_tokens,
        }

    lo = _side(share_lo)
    hi = _side(share_hi)
    portions_by_stage = {
        key: int((lo["stages"][key] + hi["stages"][key] + 1) // 2)
        for key in ESTIMATE_STAGE_KEYS
    }
    mid_batches = sum(portions_by_stage.values())
    mid_paras = int((lo["paragraphs"] + hi["paragraphs"]) // 2)
    base.update({
        "ai": True,
        "free": False,
        "portions": mid_batches,
        "portions_by_stage": portions_by_stage,
        "paragraphs_selected": mid_paras,
        "input_tokens": int(round((lo["input_tokens"] + hi["input_tokens"]) / 2)),
        "output_tokens": int(round((lo["output_tokens"] + hi["output_tokens"]) / 2)),
    })

    if pr.get("is_local"):
        base.update({
            "free": True,
            "text": (
                f"Free · local · ~{mid_batches} batches"
                if clean_lang == "en"
                else f"Бесплатно · локально · ~{mid_batches} порций"
            ),
            "cost_low": 0.0,
            "cost_high": 0.0,
            "cost_mid": 0.0,
        })
        return base

    in_rate = pr.get("input_per_1m")
    out_rate = pr.get("output_per_1m")
    if not isinstance(in_rate, (int, float)) or not isinstance(out_rate, (int, float)):
        base.update({
            "free": False,
            "text": (
                f"Estimate: rate unknown · ~{mid_batches} batches"
                if clean_lang == "en"
                else f"Оценка: тариф неизвестен · ~{mid_batches} порций"
            ),
        })
        return base

    if float(in_rate) == 0 and float(out_rate) == 0:
        base.update({
            "free": True,
            "text": (
                f"Free by provider rate · ~{mid_batches} batches"
                if clean_lang == "en"
                else f"Бесплатно по тарифу провайдера · ~{mid_batches} порций"
            ),
        })
        return base

    exact_cache_rate = pr.get("cache_read_per_1m")
    if isinstance(exact_cache_rate, (int, float)):
        cache_rate = float(exact_cache_rate)
    else:
        cache_rate = float(in_rate) * 0.1

    def _usd(in_tok: float, out_tok: float, cached_tok: float) -> float:
        cached = min(max(0.0, float(cached_tok)), max(0.0, float(in_tok)))
        billable_in = max(0.0, float(in_tok) - cached)
        return (
            billable_in * float(in_rate)
            + cached * cache_rate
            + float(out_tok) * float(out_rate)
        ) / 1_000_000.0

    cost_low = round(_usd(lo["input_tokens"], lo["output_tokens"], lo["cached_system_tokens"]), 4)
    cost_high = round(_usd(hi["input_tokens"], hi["output_tokens"], hi["cached_system_tokens"]), 4)
    cost_mid = round((cost_low + cost_high) / 2, 4)
    lo_txt = _fmt_usd(cost_low)
    hi_txt = _fmt_usd(cost_high)
    rng = lo_txt if lo_txt == hi_txt else f"{lo_txt}–{hi_txt}"
    expensive = float(in_rate) >= EXPENSIVE_INPUT_RATE or cost_mid > EXPENSIVE_BOOK_USD
    warn_txt = ""
    if expensive:
        warn_txt = (
            f"Expensive model: ~${cost_mid:.2f} for the whole book. Use “Fast” or a cheaper model."
            if clean_lang == "en"
            else EXPENSIVE_WARNING_TEXT.format(mid=cost_mid)
        )
    base.update({
        "free": False,
        "cost_low": cost_low,
        "cost_high": cost_high,
        "cost_mid": cost_mid,
        "expensive": expensive,
        "text": (
            f"Estimate: ~{rng} · ~{mid_batches} batches"
            if clean_lang == "en"
            else f"Оценка: ~{rng} · ~{mid_batches} порций"
        ),
        "warning": warn_txt,
    })
    return base


def _http_get_json(url: str, headers: dict[str, str] | None = None, timeout: float = 15.0) -> dict | list:
    req = urllib.request.Request(url, method="GET")
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", "FB2RepairStudio/2")
    for k, v in (headers or {}).items():
        if v:
            req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=max(2.0, float(timeout or 15.0))) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        body_msg = ""
        try:
            err_raw = exc.read().decode("utf-8", errors="replace")
            parsed_err = json.loads(err_raw)
            if isinstance(parsed_err, dict):
                err_obj = parsed_err.get("error")
                if isinstance(err_obj, dict) and err_obj.get("message"):
                    body_msg = str(err_obj["message"])
                elif parsed_err.get("message"):
                    body_msg = str(parsed_err["message"])
        except Exception:
            pass
        msg = f"HTTP {exc.code}: {body_msg or exc.reason}"
        raise ProviderHTTPError(exc.code, msg) from exc


def _parse_models_payload(payload, provider_id: str, base_url: str) -> list[dict]:
    items: list[dict] = []
    local_flag = provider_id == "local" or (is_local_url(base_url) and provider_id in ("", "local", "custom"))

    raw_list = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            raw_list = payload["data"]
        elif isinstance(payload.get("models"), list):
            raw_list = payload["models"]
    elif isinstance(payload, list):
        raw_list = payload

    seen: set[str] = set()
    for row in raw_list:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("id") or row.get("name") or "").strip()
        if not mid:
            continue
        if mid.startswith("models/"):
            mid = mid[7:]
        methods = row.get("supportedGenerationMethods")
        if isinstance(methods, list) and methods and "generateContent" not in methods:
            continue
        if mid in seen:
            continue
        seen.add(mid)

        display_name = str(row.get("name") or row.get("displayName") or mid).strip()
        if display_name.startswith("models/"):
            display_name = display_name[7:]

        ctx_len = row.get("context_length") or row.get("inputTokenLimit")
        if not ctx_len and isinstance(row.get("top_provider"), dict):
            ctx_len = row["top_provider"].get("context_length")

        pricing_obj = row.get("pricing") if isinstance(row.get("pricing"), dict) else {}
        api_in = _to_per_1m(pricing_obj.get("prompt"))
        api_out = _to_per_1m(pricing_obj.get("completion"))
        if api_in is not None and api_out is not None:
            resolved = {
                "input_per_1m": api_in,
                "output_per_1m": api_out,
                "is_local": False,
                "price_source": "api",
            }
        else:
            resolved = resolve_model_pricing(provider_id, mid, base_url=base_url)

        items.append(
            make_catalog_item(
                mid,
                name=display_name,
                input_per_1m=resolved["input_per_1m"],
                output_per_1m=resolved["output_per_1m"],
                context_length=ctx_len,
                price_source=resolved["price_source"],
                is_local=resolved["is_local"] or local_flag,
            )
        )

    def _sort_key(it: dict) -> tuple[int, str]:
        if local_flag:
            return (0, it["id"].lower())
        low = it["id"].lower()
        for idx, pref in enumerate(_PRIORITY_PREFIXES):
            if low.startswith(pref):
                return (idx, low)
        return (len(_PRIORITY_PREFIXES) + 1, low)

    items.sort(key=_sort_key)
    return strip_recommended(items, provider_id)


def fetch_provider_models(
    provider_id: str,
    base_url: str = "",
    api_key: str = "",
    timeout: float = 15.0,
) -> list[dict]:
    """Запрашивает список моделей по API провайдера с метаданными и ценами."""
    pid = str(provider_id or "").strip().lower() or infer_provider_from_url(base_url)
    eff_url = normalize_provider_url(pid, base_url).rstrip("/")
    eff_key = (api_key or "").strip()

    headers = dict(extra_headers_for_provider(pid, eff_url))
    if eff_key:
        headers["Authorization"] = f"Bearer {eff_key}"

    last_exc: Exception | None = None
    try:
        payload = _http_get_json(f"{eff_url}/models", headers=headers, timeout=timeout)
        items = _parse_models_payload(payload, pid, eff_url)
        if items:
            return items
    except ProviderHTTPError as exc:
        if pid != "google" or exc.status_code in (401, 403):
            raise
        last_exc = exc
    except Exception as exc:
        if pid != "google":
            raise
        last_exc = exc

    if pid == "google" and "generativelanguage.googleapis.com" in eff_url and eff_key:
        native_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={urllib.parse.quote(eff_key, safe='')}"
        payload = _http_get_json(native_url, headers={"Accept": "application/json"}, timeout=timeout)
        return _parse_models_payload(payload, pid, eff_url)

    if last_exc is not None:
        raise last_exc
    return []


def calculate_cost_usd(
    prompt_tokens: int,
    completion_tokens: int,
    pricing: dict | None,
    cached_tokens: int = 0,
) -> float | None:
    """Считает стоимость в USD по числу входных/кэшированных/выходных токенов."""
    if not isinstance(pricing, dict):
        return None
    if pricing.get("is_local"):
        return 0.0
    in_rate = pricing.get("input_per_1m")
    out_rate = pricing.get("output_per_1m")
    if in_rate is None or out_rate is None:
        return None
    pt = max(0, int(prompt_tokens or 0))
    ct = max(0, int(completion_tokens or 0))
    c_tok = max(0, min(pt, int(cached_tokens or 0)))
    billable_in = max(0, pt - c_tok)
    exact_cache_rate = pricing.get("cache_read_per_1m")
    if isinstance(exact_cache_rate, (int, float)):
        cache_rate = float(exact_cache_rate)
    else:
        # Fallback: кэшированный ввод обычно стоит 10% от обычного тарифа.
        cache_rate = float(in_rate) * 0.1
    cost = ((billable_in * float(in_rate)) + (c_tok * cache_rate) + (ct * float(out_rate))) / 1_000_000.0
    return round(cost, 6)


def format_cost_usd(cost_usd: float | None, is_local: bool = False) -> str:
    """Форматирует стоимость в стиле OpenCode ($0.0142, $0.24, <$0.0001)."""
    if is_local:
        return "$0.00 (локально)"
    if cost_usd is None:
        return "тариф неизвестен"
    val = float(cost_usd)
    if val <= 0.0:
        return "$0.00"
    if val < 0.0001:
        return "<$0.0001"
    if val < 0.01:
        return f"${val:.4f}"
    if val < 0.10:
        return f"${val:.3f}"
    return f"${val:.2f}"


# ---------------------------------------------------------------------------
# Адаптивное управление рассуждениями (fast_no_think) и кэш сессии
# ---------------------------------------------------------------------------

_QWEN3_RE = re.compile(r"qwen[-_/\s]?3(?:\.\d+)?", re.IGNORECASE)
_REASONING_CACHE_LOCK = threading.Lock()
_REASONING_PROFILE_CACHE: dict[tuple[str, str, bool], int] = {}
_FORCED_MAX_TOKENS_CACHE: dict[tuple[str, str], int] = {}

# Минимальный разумный лимит max_tokens для JSON-ответа (proofread/verify/arbiter)
# в fast-режиме. Страхует от обрезания ответа при отключённых рассуждениях.
FAST_REASONING_MIN_MAX_TOKENS = 2048


def ensure_fast_max_tokens(
    value: int | None,
    *,
    minimum: int = FAST_REASONING_MIN_MAX_TOKENS,
) -> int:
    """Возвращает max_tokens не ниже разумного минимума для fast-режима."""
    try:
        v = int(value) if value is not None else 0
    except (TypeError, ValueError):
        v = 0
    return max(v, int(minimum))


def is_qwen3_model(model: str) -> bool:
    """Проверяет, относится ли модель к семейству Qwen 3 / 3.5 / 3.6 / 3.7."""
    return bool(_QWEN3_RE.search(str(model or "")))


def detect_reasoning_provider_kind(base_url: str, provider_id: str = "") -> str:
    """Определяет провайдера для выбора API-параметров управления рассуждениями."""
    low_url = str(base_url or "").strip().lower()
    pid = str(provider_id or "").strip().lower()
    if "openrouter.ai" in low_url or pid == "openrouter":
        return "openrouter"
    if "generativelanguage.googleapis.com" in low_url or pid == "google":
        return "google"
    if "api.openai.com" in low_url or pid == "openai":
        return "openai"
    if pid == "local" or is_local_url(low_url):
        return "local"
    return "custom"


def build_reasoning_fallback_chain(
    base_url: str,
    model: str = "",
    *,
    fast_no_think: bool = True,
    provider_id: str = "",
) -> list[dict]:
    """Возвращает упорядоченную цепочку профилей от строгого к мягкому фолбэку при HTTP 400."""
    kind = detect_reasoning_provider_kind(base_url, provider_id=provider_id)
    qwen_suffix = "\n/no_think" if (fast_no_think and kind == "local" and is_qwen3_model(model)) else ""

    if fast_no_think:
        if kind == "openrouter":
            # Первый профиль реально отключает рассуждения на стороне OpenRouter
            # (exclude: true лишь скрывает reasoning из ответа). Остальные —
            # совместимые фолбэки для моделей, не принимающих enabled: false.
            return [
                {"id": "or_disabled", "call_kwargs": {"extra_body": {"reasoning": {"enabled": False, "exclude": True}}}, "append_system_suffix": ""},
                {"id": "or_none", "call_kwargs": {"extra_body": {"reasoning": {"effort": "none", "exclude": True}}}, "append_system_suffix": ""},
                {"id": "or_minimal", "call_kwargs": {"extra_body": {"reasoning": {"effort": "minimal", "exclude": True}}}, "append_system_suffix": ""},
                {"id": "or_low", "call_kwargs": {"extra_body": {"reasoning": {"effort": "low", "exclude": True}}}, "append_system_suffix": ""},
                {"id": "none", "call_kwargs": {}, "append_system_suffix": ""},
            ]
        if kind == "google":
            return [
                {"id": "effort_none", "call_kwargs": {"reasoning_effort": "none"}, "append_system_suffix": ""},
                {"id": "google_budget_0", "call_kwargs": {"extra_body": {"google": {"thinking_config": {"thinking_budget": 0}}}}, "append_system_suffix": ""},
                {"id": "effort_minimal", "call_kwargs": {"reasoning_effort": "minimal"}, "append_system_suffix": ""},
                {"id": "effort_low", "call_kwargs": {"reasoning_effort": "low"}, "append_system_suffix": ""},
                {"id": "none", "call_kwargs": {}, "append_system_suffix": ""},
            ]
        if kind == "local":
            return [
                {"id": "local_ctk_false", "call_kwargs": {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}, "append_system_suffix": qwen_suffix},
                {"id": "effort_none", "call_kwargs": {"reasoning_effort": "none"}, "append_system_suffix": qwen_suffix},
                {"id": "effort_minimal", "call_kwargs": {"reasoning_effort": "minimal"}, "append_system_suffix": qwen_suffix},
                {"id": "effort_low", "call_kwargs": {"reasoning_effort": "low"}, "append_system_suffix": qwen_suffix},
                {"id": "none", "call_kwargs": {}, "append_system_suffix": qwen_suffix},
            ]
        # openai и custom OpenAI-совместимые серверы
        return [
            {"id": "effort_none", "call_kwargs": {"reasoning_effort": "none"}, "append_system_suffix": ""},
            {"id": "effort_minimal", "call_kwargs": {"reasoning_effort": "minimal"}, "append_system_suffix": ""},
            {"id": "effort_low", "call_kwargs": {"reasoning_effort": "low"}, "append_system_suffix": ""},
            {"id": "none", "call_kwargs": {}, "append_system_suffix": ""},
        ]

    # fast_no_think = False -> явное включение рассуждений
    if kind == "openrouter":
        return [
            {"id": "or_medium", "call_kwargs": {"extra_body": {"reasoning": {"enabled": True, "effort": "medium", "exclude": False}}}, "append_system_suffix": ""},
            {"id": "or_low", "call_kwargs": {"extra_body": {"reasoning": {"enabled": True, "effort": "low", "exclude": False}}}, "append_system_suffix": ""},
            {"id": "none", "call_kwargs": {}, "append_system_suffix": ""},
        ]
    if kind == "local":
        return [
            {"id": "local_ctk_true", "call_kwargs": {"extra_body": {"chat_template_kwargs": {"enable_thinking": True}}}, "append_system_suffix": ""},
            {"id": "none", "call_kwargs": {}, "append_system_suffix": ""},
        ]
    return [
        {"id": "effort_medium", "call_kwargs": {"reasoning_effort": "medium"}, "append_system_suffix": ""},
        {"id": "effort_low", "call_kwargs": {"reasoning_effort": "low"}, "append_system_suffix": ""},
        {"id": "none", "call_kwargs": {}, "append_system_suffix": ""},
    ]


def _reasoning_cache_pair(base_url: str, model: str) -> tuple[str, str]:
    u = str(base_url or "").strip().rstrip("/").lower()
    m = str(model or "").strip().lower()
    return (u, m)


def get_cached_reasoning_profile_idx(base_url: str, model: str, fast_no_think: bool) -> int:
    key = (*_reasoning_cache_pair(base_url, model), bool(fast_no_think))
    with _REASONING_CACHE_LOCK:
        return int(_REASONING_PROFILE_CACHE.get(key, 0))


def set_cached_reasoning_profile_idx(base_url: str, model: str, fast_no_think: bool, idx: int) -> None:
    key = (*_reasoning_cache_pair(base_url, model), bool(fast_no_think))
    with _REASONING_CACHE_LOCK:
        _REASONING_PROFILE_CACHE[key] = max(0, int(idx))


def get_cached_forced_max_tokens(base_url: str, model: str) -> int | None:
    key = _reasoning_cache_pair(base_url, model)
    with _REASONING_CACHE_LOCK:
        val = _FORCED_MAX_TOKENS_CACHE.get(key)
        return int(val) if val else None


def set_cached_forced_max_tokens(base_url: str, model: str, max_tokens: int) -> None:
    key = _reasoning_cache_pair(base_url, model)
    with _REASONING_CACHE_LOCK:
        prev = int(_FORCED_MAX_TOKENS_CACHE.get(key) or 0)
        _FORCED_MAX_TOKENS_CACHE[key] = max(prev, int(max_tokens))


def clear_reasoning_caches() -> None:
    """Очищает кэш профилей рассуждений и увеличенного max_tokens (для тестов)."""
    with _REASONING_CACHE_LOCK:
        _REASONING_PROFILE_CACHE.clear()
        _FORCED_MAX_TOKENS_CACHE.clear()
