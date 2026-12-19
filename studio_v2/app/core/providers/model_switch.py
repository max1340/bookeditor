# -*- coding: utf-8 -*-
"""Подсказка «Сменить модель»: когда модель часто отказывает и кого предложить взамен.

Чистая функция без побочных эффектов. Модель никогда не меняется молча: результат — только
предложение (причина + 1–2 кандидата с ценой), решение принимает пользователь кнопкой.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

__all__ = [
    "RATE_LIMIT_HITS_THRESHOLD",
    "INVALID_RATIO_THRESHOLD",
    "EST_INPUT_TOKENS_PER_PORTION",
    "EST_OUTPUT_TOKENS_PER_PORTION",
    "detect_switch_reason",
    "estimate_batch_cost",
    "suggest_model_switch",
]

RATE_LIMIT_HITS_THRESHOLD = 3     # столько 429 за запуск — «модель часто отказывает»
INVALID_RATIO_THRESHOLD = 0.30    # доля абзацев без проверки из-за невалидных ответов
MIN_PARAGRAPHS_FOR_RATIO = 20     # на меньшей выборке доле не верим
EST_INPUT_TOKENS_PER_PORTION = 2500
EST_OUTPUT_TOKENS_PER_PORTION = 2500
MIN_FREE_CONTEXT = 8000
MIN_PAID_CONTEXT = 16000


def detect_switch_reason(signals: Mapping[str, Any] | None) -> str:
    """``quota`` | ``rate_limit`` | ``invalid_responses`` | ``""`` по сигналам запуска.

    ``signals``: ``quota_exhausted`` (bool), ``rate_limit_hits`` (int), ``unverified_paragraphs``,
    ``total_paragraphs``.
    """
    sig = dict(signals or {})
    if sig.get("quota_exhausted"):
        return "quota"
    if int(sig.get("rate_limit_hits") or 0) >= RATE_LIMIT_HITS_THRESHOLD:
        return "rate_limit"
    total = int(sig.get("total_paragraphs") or 0)
    bad = int(sig.get("unverified_paragraphs") or 0)
    if total >= MIN_PARAGRAPHS_FOR_RATIO and bad / total > INVALID_RATIO_THRESHOLD:
        return "invalid_responses"
    return ""


def _price(item: Mapping[str, Any], key: str) -> Optional[float]:
    v = item.get(key)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _is_free(item: Mapping[str, Any]) -> bool:
    mid = str(item.get("id") or "").lower()
    if mid.endswith(":free"):
        return True
    pin, pout = _price(item, "input_per_1m"), _price(item, "output_per_1m")
    return pin == 0.0 and pout == 0.0 and str(item.get("price_source") or "") != "local"


def estimate_batch_cost(item: Mapping[str, Any], portions: int) -> Optional[float]:
    """Ориентировочная стоимость пачки в USD (None — цена неизвестна)."""
    pin, pout = _price(item, "input_per_1m"), _price(item, "output_per_1m")
    if pin is None or pout is None:
        return None
    n = max(0, int(portions or 0))
    return round(n * (EST_INPUT_TOKENS_PER_PORTION * pin + EST_OUTPUT_TOKENS_PER_PORTION * pout) / 1_000_000.0, 4)


def suggest_model_switch(
    *,
    current_model: str,
    provider_id: str,
    catalog: Iterable[Mapping[str, Any]],
    portions: int = 0,
    signals: Mapping[str, Any] | None = None,
    max_candidates: int = 2,
) -> dict | None:
    """Подсказка о смене модели или ``None``.

    Кандидаты: (1) другая бесплатная модель того же провайдера, (2) самая дешёвая платная с известной
    ценой (с оценкой стоимости пачки). У OpenRouter суточный лимит общий для всех бесплатных моделей,
    поэтому при ``quota`` бесплатный кандидат не предлагается. Для локальных моделей подсказки нет.
    """
    pid = str(provider_id or "").strip().lower()
    cur = str(current_model or "").strip()
    reason = detect_switch_reason(signals)
    if not reason or not cur or pid in ("local", ""):
        return None
    items = [dict(i) for i in (catalog or []) if isinstance(i, Mapping) and str(i.get("id") or "").strip()
             and not i.get("is_local")]
    items = [i for i in items if i["id"] != cur]

    candidates: list[dict] = []
    skip_free = reason == "quota" and pid == "openrouter"
    if not skip_free:
        free = [
            i for i in items
            if _is_free(i) and (not i.get("context_length") or int(i["context_length"]) >= MIN_FREE_CONTEXT)
        ]
        free.sort(key=lambda i: (-(int(i.get("context_length") or 0)), str(i["id"])))
        if free:
            f = free[0]
            candidates.append({"model": f["id"], "name": f.get("name") or f["id"], "provider_id": pid,
                               "free": True, "cost_usd": 0.0})
    paid = []
    for i in items:
        if _is_free(i) or str(i.get("price_source") or "unknown") == "unknown":
            continue
        cost = estimate_batch_cost(i, portions)
        pin, pout = _price(i, "input_per_1m"), _price(i, "output_per_1m")
        if cost is None or not (pin or pout):
            continue
        if i.get("context_length") and int(i["context_length"]) < MIN_PAID_CONTEXT:
            continue
        paid.append((pin + pout, str(i["id"]), i, cost))
    paid.sort(key=lambda t: (t[0], t[1]))
    if paid:
        _, _, p, cost = paid[0]
        candidates.append({"model": p["id"], "name": p.get("name") or p["id"], "provider_id": pid,
                           "free": False, "cost_usd": cost})
    candidates = candidates[: max(1, int(max_candidates))]
    if not candidates:
        return None
    return {"reason": reason, "current_model": cur, "provider_id": pid, "portions": int(portions or 0),
            "candidates": candidates}
