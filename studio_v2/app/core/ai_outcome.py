"""Единый честный итоговый статус книги по результатам обработки (чистая функция, без UI).

Состояния:

* ``done`` — всё, что просили, выполнено (ИИ не запрашивался либо отработал целиком);
* ``done_no_ai`` — ИИ запрашивался, но был недоступен/ограничен: ни одной порции не вычитано;
* ``partial`` — вычитка прошла не полностью (часть абзацев не проверена);
* ``error`` — обработка завершилась ошибкой.

``reason`` уточняет причину: ``rate_limit`` | ``quota`` (суточный лимит/кредиты) | ``offline`` | ``auth`` |
``invalid_response`` | ``""``.
Состояния ``done_no_ai`` и ``partial`` можно повторить кнопкой «Повторить с ИИ» (``can_retry_ai``).
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

DONE = "done"
DONE_NO_AI = "done_no_ai"
PARTIAL = "partial"
ERROR = "error"

STATES = (DONE, DONE_NO_AI, PARTIAL, ERROR)
RETRYABLE_STATES = (DONE_NO_AI, PARTIAL)

# Насколько состояние «хуже» — для сводки по нескольким книгам.
_SEVERITY = {DONE: 0, DONE_NO_AI: 1, PARTIAL: 2, ERROR: 3}


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def compute_ai_outcome(stats: Mapping[str, Any] | None, *, requested_ai: bool | None = None) -> dict:
    """Возвращает ``{state, reason, unverified, can_retry_ai}`` из ``stats`` движка.

    ``requested_ai`` — запрашивал ли пользователь ИИ-этапы. Если не задан, выводится из stats
    (``ai_requested``, иначе по признакам ИИ в статистике). При ``reason == "quota"``
    (суточный лимит/нехватка кредитов) добавляется ``quota`` — ``{kind, reset_in, reset_at_ts}``.
    """
    out = _compute_ai_outcome(stats, requested_ai=requested_ai)
    quota = (stats or {}).get("ai_quota")
    if out.get("reason") == "quota" and isinstance(quota, Mapping):
        out["quota"] = dict(quota)
    return out


def _compute_ai_outcome(stats: Mapping[str, Any] | None, *, requested_ai: bool | None = None) -> dict:
    st = dict(stats or {})
    unverified = _int(st.get("proofread_unverified_paragraphs"))
    batches_ok = _int(st.get("proofread_batches_ok"))
    degraded = bool(st.get("ai_degraded"))
    incomplete = bool(st.get("proofread_incomplete"))
    used_ai = bool(st.get("used_ai"))
    failure = str(st.get("ai_failure") or "")
    status = str(st.get("status") or "")

    if status == "error":
        return {"state": ERROR, "reason": failure, "unverified": unverified, "can_retry_ai": False}

    if requested_ai is None:
        requested_ai = bool(st.get("ai_requested")) or used_ai or degraded or incomplete

    if not requested_ai:
        return {"state": DONE, "reason": "", "unverified": 0, "can_retry_ai": False}

    if degraded or incomplete:
        reason = failure or "offline"
        if batches_ok == 0:
            # Ни одной порции не вычитано: честно «без ИИ», даже если сервер на миг отвечал.
            return {"state": DONE_NO_AI, "reason": reason, "unverified": 0, "can_retry_ai": True}
        return {"state": PARTIAL, "reason": reason, "unverified": unverified, "can_retry_ai": True}

    if unverified > 0:
        return {"state": PARTIAL, "reason": "invalid_response", "unverified": unverified, "can_retry_ai": True}

    if not used_ai:
        return {"state": DONE_NO_AI, "reason": failure, "unverified": 0, "can_retry_ai": True}

    return {"state": DONE, "reason": "", "unverified": 0, "can_retry_ai": False}


def worst_outcome(outcomes: Iterable[Mapping[str, Any] | None]) -> dict:
    """Самый тяжёлый исход из набора (для сводки по запуску)."""
    best: dict | None = None
    for oc in outcomes:
        if not oc:
            continue
        if best is None or _SEVERITY.get(str(oc.get("state")), 0) > _SEVERITY.get(str(best.get("state")), 0):
            best = dict(oc)
    return best or {"state": DONE, "reason": "", "unverified": 0, "can_retry_ai": False}


def final_stage_states(states: Mapping[str, str] | None, outcome: Mapping[str, Any], *, status: str) -> dict:
    """Нормализует состояния этапов для завершённой книги.

    Висящее «active» не бывает у завершённой книги; «Вычитка» при неполном исходе — ``partial``
    (прервана/вычитана частично) либо ``skipped`` (ИИ недоступен с самого начала).
    """
    out = dict(states or {})
    state = str(outcome.get("state") or DONE)
    for sid, st in list(out.items()):
        if st != "active":
            continue
        if status != "done":
            out[sid] = "skipped"
        elif sid == "proofread" and state in RETRYABLE_STATES:
            out[sid] = "skipped" if state == DONE_NO_AI else "partial"
        else:
            out[sid] = "done"
    if status == "done" and state == PARTIAL and out.get("proofread") in ("done", "active"):
        out["proofread"] = "partial"
    if status == "done" and state == DONE_NO_AI and out.get("proofread") == "done":
        out["proofread"] = "skipped"
    return out
