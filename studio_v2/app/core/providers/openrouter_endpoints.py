# -*- coding: utf-8 -*-
"""Эндпоинты (провайдеры-хосты) модели OpenRouter с ценами и кэшированием.

Модуль чистый (только stdlib + catalog.py): не делает сетевых вызовов при
импорте, все запросы выполняются по явному вызову
``fetch_openrouter_endpoints()``.
"""

from __future__ import annotations

import copy
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone

from ..messages import describe as _describe_message
from .catalog import ProviderHTTPError, _http_get_json, extra_headers_for_provider

# Базовый URL OpenRouter API (совпадает с PROVIDER_DEFS["openrouter"]["default_url"]).
OPENROUTER_API_BASE = "https://openrouter.ai/api/v1"

# Кэш эндпоинтов в памяти: TTL 5 минут.
OPENROUTER_ENDPOINTS_CACHE_TTL_SEC = 300.0

# Семантика OpenRouter /models/{author}/{slug}/endpoints: поля pricing.prompt,
# pricing.completion, pricing.input_cache_read отдаются в USD за ОДИН токен
# (обычно строками, например "0.000003"). Умножаем на 1_000_000, чтобы получить
# USD за 1M токенов — в том же формате, что input_per_1m/output_per_1m в catalog.py.
OPENROUTER_PRICING_PER_1M_MULTIPLIER = 1_000_000.0

OPENROUTER_ENDPOINTS_TIMEOUT_SEC = 15.0

SUFFIX_FREE = "free"
SUPPORTED_MODEL_SUFFIXES = ("free", "floor", "nitro")

_CACHE_LOCK = threading.Lock()
_ENDPOINTS_CACHE: dict[str, dict] = {}


class OpenRouterEndpointsError(Exception):
    """Ошибка загрузки эндпоинтов модели OpenRouter с HTTP-статусом для маршрута.

    ``code`` — код каталога сообщений (``app.core.messages``); ``message`` и
    ``hint`` — человеческий текст из каталога; ``detail`` — технический текст
    (исключение, HTTP-статус). Технический текст в ``message`` не попадает.
    """

    def __init__(self, detail: str = "", status_code: int = 502, *, code: str = "openrouter_endpoints_failed"):
        described = _describe_message(code)
        self.code = described["code"]
        self.message = described["message"]
        self.hint = described["hint"]
        self.detail = str(detail or "")
        super().__init__(self.detail or self.message)
        self.status_code = int(status_code)


@dataclass(frozen=True)
class ParsedModelId:
    """Разобранный id модели OpenRouter: author/slug[:suffix]."""

    author: str
    base_slug: str
    suffix: str
    raw_slug: str

    @property
    def has_suffix(self) -> bool:
        return bool(self.suffix)

    @property
    def normalized(self) -> str:
        """Нормализованный id модели (нижний регистр, для ключа кэша и ответа)."""
        return f"{self.author}/{self.raw_slug}"

    @property
    def base_model(self) -> str:
        """Id модели без суффикса :free/:floor/:nitro."""
        return f"{self.author}/{self.base_slug}"

    @property
    def lookup_slug(self) -> str:
        """Slug для первого запроса (с суффиксом, если он есть)."""
        return self.raw_slug

    @property
    def fallback_slug(self) -> str:
        """Slug для повторного запроса после 404 (без суффикса)."""
        return self.base_slug


def parse_openrouter_model_id(model_id: str) -> ParsedModelId:
    """Разбирает ``author/slug[:suffix]``; при ошибке бросает OpenRouterEndpointsError(400)."""
    raw = str(model_id or "").strip().strip("/")
    if not raw or "/" not in raw:
        raise OpenRouterEndpointsError(
            f"Некорректный id модели: {raw!r}, ожидается author/slug",
            status_code=400,
            code="openrouter_bad_model_id",
        )
    author_raw, slug_part = raw.split("/", 1)
    author = author_raw.strip().lower()
    slug_full = slug_part.strip().lower()
    if not author or not slug_full:
        raise OpenRouterEndpointsError(
            "Некорректный id модели: пустой author или slug",
            status_code=400,
            code="openrouter_bad_model_id",
        )
    base_slug = slug_full
    suffix = ""
    if ":" in slug_full:
        head, tail = slug_full.rsplit(":", 1)
        if head and tail:
            base_slug = head
            suffix = tail
    return ParsedModelId(author=author, base_slug=base_slug, suffix=suffix, raw_slug=slug_full)


def _encode_path_segment(segment: str) -> str:
    # Двоеточие оставляем литералом (валидный pchar в пути), остальное кодируем.
    return urllib.parse.quote(str(segment or ""), safe=":-._~")


def build_endpoints_url(author: str, slug: str, base_url: str = OPENROUTER_API_BASE) -> str:
    """Собирает URL ``.../models/{author}/{slug}/endpoints`` с корректным кодированием."""
    base = str(base_url or OPENROUTER_API_BASE).rstrip("/")
    return f"{base}/models/{_encode_path_segment(author)}/{_encode_path_segment(slug)}/endpoints"


def resolve_openrouter_api_key(api_key: str = "") -> str:
    """Берёт ключ из аргумента, иначе из окружения OPENROUTER_API_KEY."""
    key = str(api_key or "").strip()
    if key:
        return key
    return str(os.environ.get("OPENROUTER_API_KEY") or "").strip()


def _to_per_1m_from_token_price(raw_val) -> float | None:
    """Переводит цену OpenRouter (USD за токен) в USD за 1M токенов.

    Безопасно обрабатывает None/пустые строки/строковые числа/отрицательные значения.
    """
    if raw_val is None or raw_val == "" or isinstance(raw_val, bool):
        return None
    try:
        value = float(raw_val)
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    return round(value * OPENROUTER_PRICING_PER_1M_MULTIPLIER, 6)


def _to_optional_float(raw_val) -> float | None:
    if raw_val is None or raw_val == "" or isinstance(raw_val, bool):
        return None
    try:
        value = float(raw_val)
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    return value


def _to_optional_positive_int(raw_val) -> int | None:
    if raw_val is None or raw_val == "" or isinstance(raw_val, bool):
        return None
    try:
        value = int(float(raw_val))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _slugify_provider(name: str) -> str:
    return re.sub(r"\s+", "-", str(name or "").strip().lower())


def _normalize_endpoint(row: dict) -> dict | None:
    """Преобразует один элемент data.endpoints[] в предсказуемую структуру."""
    if not isinstance(row, dict):
        return None

    provider_name = str(
        row.get("provider_name") or row.get("name") or row.get("provider") or ""
    ).strip()
    tag = str(row.get("tag") or "").strip().lower()
    if not tag:
        tag = _slugify_provider(provider_name)
    if not provider_name:
        provider_name = tag or "unknown"
    if not tag:
        tag = "unknown"

    pricing_raw = row.get("pricing") if isinstance(row.get("pricing"), dict) else {}
    prompt = _to_per_1m_from_token_price(pricing_raw.get("prompt"))
    completion = _to_per_1m_from_token_price(pricing_raw.get("completion"))
    cache_read_raw = pricing_raw.get("input_cache_read", pricing_raw.get("cache_read"))
    cache_read = _to_per_1m_from_token_price(cache_read_raw)

    is_free = bool(
        prompt is not None
        and completion is not None
        and prompt == 0.0
        and completion == 0.0
    )

    quantization = row.get("quantization")
    quantization = str(quantization).strip() if quantization not in (None, "") else None

    throughput = _to_optional_float(row.get("throughput_last_30m", row.get("throughput")))
    latency = _to_optional_float(row.get("latency_last_30m", row.get("latency")))

    return {
        "tag": tag,
        "provider_name": provider_name,
        "pricing": {
            "prompt_per_1m": prompt,
            "completion_per_1m": completion,
            "cache_read_per_1m": cache_read,
        },
        "is_free": is_free,
        "quantization": quantization,
        "context_length": _to_optional_positive_int(row.get("context_length")),
        "throughput": throughput,
        "latency": latency,
    }


def _endpoint_sort_key(ep: dict) -> tuple:
    """Бесплатные первыми, затем по цене выхода, затем по цене входа (дешёвые → дорогие)."""
    pricing = ep.get("pricing") if isinstance(ep.get("pricing"), dict) else {}
    comp = pricing.get("completion_per_1m")
    prom = pricing.get("prompt_per_1m")
    return (
        0 if ep.get("is_free") else 1,
        float(comp) if isinstance(comp, (int, float)) else math.inf,
        float(prom) if isinstance(prom, (int, float)) else math.inf,
        str(ep.get("provider_name") or "").lower(),
        str(ep.get("tag") or "").lower(),
    )


def _extract_endpoint_rows(payload) -> list:
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict):
            for key in ("endpoints", "providers"):
                rows = data.get(key)
                if isinstance(rows, list):
                    return rows
            return []
        if isinstance(data, list):
            return data
        rows = payload.get("endpoints")
        if isinstance(rows, list):
            return rows
        return []
    if isinstance(payload, list):
        return payload
    return []


def normalize_endpoints_payload(payload, *, free_only: bool = False) -> list[dict]:
    """Извлекает и нормализует endpoints из ответа OpenRouter, сортирует по цене."""
    result: list[dict] = []
    for row in _extract_endpoint_rows(payload):
        endpoint = _normalize_endpoint(row)
        if endpoint is None:
            continue
        if free_only and not endpoint.get("is_free"):
            continue
        result.append(endpoint)
    result.sort(key=_endpoint_sort_key)
    return result


def clear_openrouter_endpoints_cache() -> None:
    """Очищает кэш эндпоинтов (для принудительного обновления/тестов)."""
    with _CACHE_LOCK:
        _ENDPOINTS_CACHE.clear()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cache_get(key: str) -> dict | None:
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _ENDPOINTS_CACHE.get(key)
        if not entry:
            return None
        if (now - float(entry.get("cached_monotonic") or 0.0)) > OPENROUTER_ENDPOINTS_CACHE_TTL_SEC:
            _ENDPOINTS_CACHE.pop(key, None)
            return None
        return copy.deepcopy(entry.get("payload") or {})


def _cache_put(key: str, payload: dict) -> None:
    with _CACHE_LOCK:
        _ENDPOINTS_CACHE[key] = {
            "payload": copy.deepcopy(payload),
            "cached_monotonic": time.monotonic(),
        }


def _map_http_error(exc: ProviderHTTPError, parsed: ParsedModelId) -> OpenRouterEndpointsError:
    if exc.status_code == 404:
        return OpenRouterEndpointsError(
            f"Модель «{parsed.normalized}» не найдена (HTTP 404): {exc}",
            status_code=404,
            code="openrouter_model_not_found",
        )
    if exc.status_code in (401, 403):
        return OpenRouterEndpointsError(
            f"OpenRouter отклонил запрос (HTTP {exc.status_code}): {exc}",
            status_code=502,
            code="openrouter_auth",
        )
    return OpenRouterEndpointsError(
        f"Ошибка OpenRouter (HTTP {exc.status_code}): {exc}",
        status_code=502,
        code="openrouter_endpoints_failed",
    )


def _request_endpoints_payload(
    parsed: ParsedModelId,
    slug: str,
    api_key: str,
    timeout: float,
):
    url = build_endpoints_url(parsed.author, slug)
    headers = dict(extra_headers_for_provider("openrouter", OPENROUTER_API_BASE))
    eff_key = resolve_openrouter_api_key(api_key)
    if eff_key:
        headers["Authorization"] = f"Bearer {eff_key}"
    return _http_get_json(url, headers=headers, timeout=timeout)


def fetch_openrouter_endpoints(
    model_id: str,
    *,
    api_key: str = "",
    force_refresh: bool = False,
    timeout: float = OPENROUTER_ENDPOINTS_TIMEOUT_SEC,
) -> dict:
    """Возвращает провайдеров-хостов модели OpenRouter с ценами в USD за 1M токенов.

    Структура результата::

        {
          "model": "author/slug[:suffix]",
          "base_model": "author/slug",
          "resolved_model": "author/slug" | "author/slug:suffix",
          "endpoints": [
            {
              "tag": str,
              "provider_name": str,
              "pricing": {
                  "prompt_per_1m": float | None,
                  "completion_per_1m": float | None,
                  "cache_read_per_1m": float | None
              },
              "is_free": bool,
              "quantization": str | None,
              "context_length": int | None,
              "throughput": float | None,
              "latency": float | None
            }, ...
          ],
          "fetched_at": "YYYY-MM-DDTHH:MM:SSZ",
          "cached": bool
        }

    Кэш в памяти на 300 секунд по нормализованному model id; ``force_refresh=True``
    игнорирует кэш. Ошибки поднимаются как OpenRouterEndpointsError со status_code.
    """
    parsed = parse_openrouter_model_id(model_id)
    cache_key = parsed.normalized

    if not force_refresh:
        cached_payload = _cache_get(cache_key)
        if cached_payload:
            cached_payload["cached"] = True
            return cached_payload

    eff_timeout = max(2.0, float(timeout or OPENROUTER_ENDPOINTS_TIMEOUT_SEC))
    free_only = parsed.suffix == SUFFIX_FREE

    slugs_to_try = [parsed.lookup_slug]
    if parsed.has_suffix and parsed.fallback_slug and parsed.fallback_slug != parsed.lookup_slug:
        slugs_to_try.append(parsed.fallback_slug)

    payload = None
    used_slug = parsed.lookup_slug
    last_error: OpenRouterEndpointsError | None = None

    for idx, slug in enumerate(slugs_to_try):
        try:
            payload = _request_endpoints_payload(parsed, slug, api_key, eff_timeout)
            used_slug = slug
            last_error = None
            break
        except ProviderHTTPError as exc:
            # Суффикс (:free/:floor/:nitro) мог не поддерживаться — пробуем без него.
            if exc.status_code == 404 and idx < len(slugs_to_try) - 1:
                continue
            last_error = _map_http_error(exc, parsed)
            break
        except TimeoutError as exc:
            last_error = OpenRouterEndpointsError(
                f"Таймаут запроса к OpenRouter: {exc}", status_code=504, code="openrouter_timeout",
            )
            break
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError):
                last_error = OpenRouterEndpointsError(
                    f"Таймаут запроса к OpenRouter: {reason}", status_code=504, code="openrouter_timeout",
                )
            else:
                last_error = OpenRouterEndpointsError(
                    f"Не удалось подключиться к OpenRouter: {reason}",
                    status_code=502,
                    code="openrouter_unreachable",
                )
            break
        except OSError as exc:
            last_error = OpenRouterEndpointsError(
                f"Сетевая ошибка при запросе к OpenRouter: {exc}",
                status_code=502,
                code="openrouter_unreachable",
            )
            break
        except OpenRouterEndpointsError:
            raise
        except Exception as exc:
            last_error = OpenRouterEndpointsError(
                f"Ошибка обработки ответа OpenRouter: {type(exc).__name__}: {exc}",
                status_code=502,
                code="openrouter_endpoints_failed",
            )
            break

    if last_error is not None or payload is None:
        raise last_error or OpenRouterEndpointsError(
            "Не удалось получить эндпоинты модели", status_code=502
        )

    endpoints = normalize_endpoints_payload(payload, free_only=free_only)
    result = {
        "model": parsed.normalized,
        "base_model": parsed.base_model,
        "resolved_model": f"{parsed.author}/{used_slug}",
        "endpoints": endpoints,
        "fetched_at": _utc_now_iso(),
        "cached": False,
    }
    _cache_put(cache_key, result)
    return result
