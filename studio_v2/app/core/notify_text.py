# -*- coding: utf-8 -*-
"""Текст системного уведомления о завершении обработки (чистые функции, без UI/ОС)."""
from __future__ import annotations

from typing import Any, Mapping

from . import i18n

_REASON_KEYS = {
    "rate_limit": "notify.limit",
    "auth": "notify.auth",
}


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _books(n: int, lang: str) -> str:
    if i18n.normalize_lang(lang) == "en":
        return i18n.plural_en(n, "book", "books")
    return i18n.plural_ru(n, "книга", "книги", "книг")


def build_run_summary(event: Mapping[str, Any], lang: str = "ru") -> tuple[str, str] | None:
    """Возвращает ``(заголовок, текст)`` по событию ``run_done`` либо ``None``, если сообщать нечего.

    Книги считаются «готово», если обработаны без замечаний ИИ, «на проверке» — если вычитка
    ИИ неполная (``retry_ai_ids``), «с ошибкой» — ``books_failed``. Если из-за лимита/недоступности
    ИИ остались невычитанные книги, сводка говорит о причине (приоритетнее общего итога).
    """
    total = _int(event.get("books_total"))
    if total <= 0:
        return None
    failed = _int(event.get("books_failed"))
    done = _int(event.get("books_done"))
    review = min(len(event.get("retry_ai_ids") or []), done)
    ok = max(0, done - review)
    stopped = bool(event.get("stopped"))

    outcome = event.get("ai_outcome") or {}
    reason = str(outcome.get("reason") or "") if isinstance(outcome, Mapping) else ""
    state = str(outcome.get("state") or "") if isinstance(outcome, Mapping) else ""
    if review and state in ("done_no_ai", "partial"):
        key = _REASON_KEYS.get(reason, "notify.offline")
        return (
            i18n.tr("notify.title.problem", lang),
            i18n.tr(key, lang, n=review, books=_books(review, lang)),
        )

    parts: list[str] = []
    if ok:
        parts.append(i18n.tr("notify.part.done", lang, n=ok))
    if review:
        parts.append(i18n.tr("notify.part.review", lang, n=review))
    if failed:
        parts.append(i18n.tr("notify.part.failed", lang, n=failed))
    head = i18n.tr("notify.processed", lang, n=total, books=_books(total, lang))
    body = f"{head}: {', '.join(parts)}" if parts else head
    title = i18n.tr("notify.title.stopped" if stopped else "notify.title.done", lang)
    return title, body
