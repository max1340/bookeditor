# -*- coding: utf-8 -*-
"""«Умная очередь»: тариф, классификация лимитов и единый регулятор запросов на весь запуск.

Чистый Python (без GUI/server/HTTP-клиентов). Модуль отвечает за четыре вещи:

* :func:`resolve_run_plan` — определяет тариф (``free`` / ``paid`` / ``local``) по модели, цене,
  провайдеру и памяти о недавних 429 и выдаёт стартовую параллельность запросов и книг;
* :func:`classify_rate_limit` — отличает минутный лимит (пауза и повтор) от суточного /
  исчерпанного (дневная квота free-модели, «insufficient credits»), разбирает ``Retry-After``
  и заголовки ``X-RateLimit-*``;
* :class:`RunRegulator` — один потокобезопасный регулятор на весь запуск (все книги): AIMD по
  параллельности запросов, интервал между запросами, учёт ``Retry-After``/заголовков, флаг
  «квота исчерпана» и динамический потолок параллельности книг;
* :func:`estimate_free_tier_minutes` — честная оценка длительности пачки на free-тарифе.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from .catalog import resolve_provider_performance_policy
from .http_runtime import AdaptiveRequestGate

__all__ = [
    "TIER_FREE",
    "TIER_PAID",
    "TIER_LOCAL",
    "KIND_MINUTE",
    "KIND_DAILY",
    "KIND_CREDITS",
    "RunPlan",
    "RateLimitInfo",
    "RunRegulator",
    "detect_tier",
    "resolve_run_plan",
    "classify_rate_limit",
    "parse_rate_headers",
    "note_limited",
    "recently_limited",
    "clear_limited_memory",
    "seconds_until_daily_reset",
    "estimate_free_tier_minutes",
    "FREE_TIER_SECONDS_PER_PORTION",
]

TIER_FREE = "free"
TIER_PAID = "paid"
TIER_LOCAL = "local"

KIND_MINUTE = "minute"
KIND_DAILY = "daily"
KIND_CREDITS = "credits"
EXHAUSTING_KINDS = (KIND_DAILY, KIND_CREDITS)

# Ориентир для оценки пачки на бесплатной модели: ответ ~10–12 с + пауза между запросами.
FREE_TIER_SECONDS_PER_PORTION = 15.0
# Retry-After дольше этого порога — не «минутный» лимит, а исчерпанная квота.
LONG_RESET_THRESHOLD_SEC = 900.0
# Сколько помним, что модель/провайдер уже отвечал 429 (следующий запуск начинает осторожно).
LIMITED_MEMORY_SEC = 30 * 60

_DAILY_MARKERS = (
    "per day", "per-day", "perday", "requests per day", "tokens per day",
    "daily limit", "daily quota", "daily rate", "free-models-per-day",
    "generaterequestsperday", "rpd", "tpd",
)
_CREDITS_MARKERS = (
    "insufficient credits", "insufficient_credits", "insufficient_quota", "insufficient quota",
    "exceeded your current quota", "payment required", "out of credits", "no credits",
    "add credits", "credit balance", "billing hard limit",
)


# ---------------------------------------------------------------------------
# Заголовки и классификация лимитов
# ---------------------------------------------------------------------------

def _headers_of(obj: Any):
    for src in (obj, getattr(obj, "response", None), getattr(obj, "request", None)):
        if src is None:
            continue
        headers = getattr(src, "headers", None)
        if headers is not None:
            return headers
    return None


def _get_header(headers: Any, name: str) -> Optional[str]:
    if headers is None:
        return None
    try:
        value = headers.get(name)
        if value is not None:
            return str(value)
    except Exception:
        pass
    try:
        for key, value in headers.items():
            if str(key).lower() == name.lower():
                return str(value)
    except Exception:
        return None
    return None


_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h|d)")


def _parse_duration(text: str) -> Optional[float]:
    """«1s», «6m0s», «20ms», «1h2m» → секунды."""
    parts = _DURATION_PART.findall(text.strip().lower())
    if not parts or "".join(a + b for a, b in parts) != text.strip().lower():
        return None
    scale = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
    return sum(float(a) * scale[b] for a, b in parts)


def _parse_reset(value: Optional[str], now_ts: float) -> Optional[float]:
    """Сброс лимита → секунды до него: epoch (мс/с), относительное число или длительность."""
    if not value:
        return None
    raw = str(value).strip()
    try:
        num = float(raw)
    except ValueError:
        return _parse_duration(raw)
    if num > 1e11:  # epoch в миллисекундах (OpenRouter)
        return max(0.0, num / 1000.0 - now_ts)
    if num > 1e9:  # epoch в секундах
        return max(0.0, num - now_ts)
    return max(0.0, num)


def _parse_retry_after(value: Optional[str], now_ts: float) -> Optional[float]:
    if not value:
        return None
    raw = value.strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        parsed = parsedate_to_datetime(raw)
    except Exception:
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return max(0.0, parsed.timestamp() - now_ts)


def _to_int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(float(str(value).strip()))
    except ValueError:
        return None


def parse_rate_headers(headers: Any, *, now_ts: Optional[float] = None) -> dict:
    """Разбирает ``Retry-After`` и ``X-RateLimit-*`` (OpenRouter/OpenAI/Groq-стиль).

    Возвращает ``{retry_after, limit, remaining, reset_in}``; отсутствующие значения — ``None``.
    """
    now_ts = time.time() if now_ts is None else now_ts
    retry_after = None
    ms = _get_header(headers, "retry-after-ms")
    if ms:
        try:
            retry_after = max(0.0, float(ms) / 1000.0)
        except ValueError:
            retry_after = None
    if retry_after is None:
        retry_after = _parse_retry_after(_get_header(headers, "retry-after"), now_ts)
    limit = remaining = None
    reset_in = None
    for key in ("x-ratelimit-limit", "x-ratelimit-limit-requests"):
        limit = _to_int(_get_header(headers, key))
        if limit is not None:
            break
    for key in ("x-ratelimit-remaining", "x-ratelimit-remaining-requests"):
        remaining = _to_int(_get_header(headers, key))
        if remaining is not None:
            break
    for key in ("x-ratelimit-reset", "x-ratelimit-reset-requests"):
        reset_in = _parse_reset(_get_header(headers, key), now_ts)
        if reset_in is not None:
            break
    return {"retry_after": retry_after, "limit": limit, "remaining": remaining, "reset_in": reset_in}


@dataclass(frozen=True)
class RateLimitInfo:
    """Результат разбора ответа провайдера с лимитом/квотой."""

    kind: str            # minute | daily | credits
    retry_after: Optional[float]
    reset_in: Optional[float]
    message: str = ""

    @property
    def exhausting(self) -> bool:
        return self.kind in EXHAUSTING_KINDS

    @property
    def wait_hint(self) -> Optional[float]:
        for v in (self.retry_after, self.reset_in):
            if v is not None:
                return v
        return None


def _status_of(exc: BaseException) -> Optional[int]:
    for obj in (exc, getattr(exc, "response", None)):
        if obj is None:
            continue
        for attr in ("status_code", "status", "code"):
            value = getattr(obj, attr, None)
            if isinstance(value, int) and 100 <= value <= 599:
                return value
    return None


def classify_rate_limit(
    exc: BaseException | None = None,
    *,
    status: Optional[int] = None,
    message: str = "",
    headers: Any = None,
    now_ts: Optional[float] = None,
) -> Optional[RateLimitInfo]:
    """Отличает минутный лимит (пауза и повтор) от суточного/исчерпанного.

    Возвращает ``None``, если ответ не похож на лимит/квоту (не 429 и не 402).
    ``daily`` — суточный лимит free-модели или очень длинный сброс; ``credits`` — нет кредитов/квоты.
    """
    if exc is not None:
        status = status if status is not None else _status_of(exc)
        headers = headers if headers is not None else _headers_of(exc)
        parts = [str(exc)]
        body = getattr(exc, "body", None)
        if body is not None:
            parts.append(str(body))
        resp_text = getattr(getattr(exc, "response", None), "text", None)
        if isinstance(resp_text, str):
            parts.append(resp_text)
        message = " ".join(parts + [message])
    text = str(message or "").lower()
    if status not in (429, 402):
        return None

    hdr = parse_rate_headers(headers, now_ts=now_ts)
    retry_after, reset_in = hdr["retry_after"], hdr["reset_in"]
    wait = retry_after if retry_after is not None else reset_in

    kind = KIND_MINUTE
    if status == 402 or any(m in text for m in _CREDITS_MARKERS):
        kind = KIND_CREDITS
    elif any(m in text for m in _DAILY_MARKERS):
        kind = KIND_DAILY
    elif wait is not None and wait > LONG_RESET_THRESHOLD_SEC:
        kind = KIND_DAILY
    elif hdr["remaining"] == 0 and reset_in is not None and reset_in > LONG_RESET_THRESHOLD_SEC:
        kind = KIND_DAILY
    return RateLimitInfo(kind=kind, retry_after=retry_after, reset_in=reset_in, message=str(message or "")[:300])


def seconds_until_daily_reset(*, now: Optional[datetime] = None) -> float:
    """Секунд до ближайшей полуночи UTC (у большинства free-тарифов суточный счётчик сбрасывается тогда)."""
    cur = now or datetime.now(timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=timezone.utc)
    nxt = (cur + timedelta(days=1)).replace(hour=0, minute=0, second=5, microsecond=0)
    return max(0.0, (nxt - cur).total_seconds())


# ---------------------------------------------------------------------------
# Тариф и память о недавних лимитах
# ---------------------------------------------------------------------------

_LIMITED_LOCK = threading.Lock()
_LIMITED_AT: dict[tuple[str, str], float] = {}


def _memory_key(provider_id: str, model: str) -> tuple[str, str]:
    return (str(provider_id or "").strip().lower(), str(model or "").strip().lower())


def note_limited(provider_id: str, model: str, *, clock=time.time) -> None:
    with _LIMITED_LOCK:
        _LIMITED_AT[_memory_key(provider_id, model)] = float(clock())


def recently_limited(provider_id: str, model: str, *, window: float = LIMITED_MEMORY_SEC, clock=time.time) -> bool:
    with _LIMITED_LOCK:
        ts = _LIMITED_AT.get(_memory_key(provider_id, model))
    return ts is not None and float(clock()) - ts <= window


def clear_limited_memory() -> None:
    with _LIMITED_LOCK:
        _LIMITED_AT.clear()


def _pricing_is_free(pricing: Optional[dict]) -> bool:
    if not isinstance(pricing, dict) or pricing.get("is_local"):
        return False
    pin, pout = pricing.get("input_per_1m"), pricing.get("output_per_1m")
    return (
        isinstance(pin, (int, float)) and isinstance(pout, (int, float))
        and float(pin) == 0.0 and float(pout) == 0.0
    )


def detect_tier(
    provider_id: str = "",
    model: str = "",
    base_url: str = "",
    pricing: Optional[dict] = None,
    *,
    dynamic_limited: bool = False,
) -> dict:
    """Определяет тариф и причину: ``{tier, source}``.

    Источники: ``local`` (loopback/LAN/провайдер ``local``), ``model_suffix`` (``:free``),
    ``zero_price`` (цена 0 в каталоге/ответе API), ``recent_429`` (недавние 429 для модели),
    ``catalog`` (платный по умолчанию).
    """
    policy = resolve_provider_performance_policy(provider_id, model, base_url=base_url)
    if policy.kind == TIER_LOCAL:
        return {"tier": TIER_LOCAL, "source": "local"}
    if str(model or "").strip().lower().endswith(":free"):
        return {"tier": TIER_FREE, "source": "model_suffix"}
    if _pricing_is_free(pricing):
        return {"tier": TIER_FREE, "source": "zero_price"}
    if dynamic_limited or recently_limited(provider_id, model):
        return {"tier": TIER_FREE, "source": "recent_429"}
    return {"tier": TIER_PAID, "source": "catalog"}


@dataclass(frozen=True)
class RunPlan:
    """Стартовые параметры запуска: параллельность запросов и книг, интервал, источник решения."""

    tier: str
    source: str
    requests: int          # стартовая параллельность запросов
    requests_cap: int      # потолок AIMD (после 429 снижается)
    books: int             # сколько книг одновременно
    books_cap: int
    interval_step: float   # шаг роста паузы между запросами после 429
    explicit_requests: bool
    explicit_books: bool

    @property
    def limited(self) -> bool:
        return self.tier == TIER_FREE

    def as_dict(self) -> dict:
        return {
            "tier": self.tier, "source": self.source, "requests": self.requests,
            "requests_cap": self.requests_cap, "books": self.books, "books_cap": self.books_cap,
            "explicit_requests": self.explicit_requests, "explicit_books": self.explicit_books,
        }


def _int_or_zero(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def resolve_run_plan(
    provider_id: str = "",
    model: str = "",
    base_url: str = "",
    pricing: Optional[dict] = None,
    *,
    requests_setting: Any = 0,
    books_setting: Any = 0,
    books_total: int = 1,
    dynamic_limited: bool = False,
) -> RunPlan:
    """План запуска. ``requests_setting``/``books_setting``: 0 = Авто, иначе явное значение пользователя.

    Авто: free — 1 книга и 1 запрос (потолок роста 2); платный — как раньше (8 запросов, потолок 16)
    и до 2 книг; локальный — 1 книга. Явное значение пользователя всегда уважается (в пределах потолков).
    """
    info = detect_tier(provider_id, model, base_url, pricing, dynamic_limited=dynamic_limited)
    tier = info["tier"]
    policy = resolve_provider_performance_policy(provider_id, model, base_url=base_url, is_free=(tier == TIER_FREE) or None)
    explicit_req = _int_or_zero(requests_setting)
    explicit_books = _int_or_zero(books_setting)

    if tier == TIER_FREE:
        requests, cap, step = 1, min(2, max(1, policy.hard_cap)), 3.0
        auto_books = 1
    elif tier == TIER_LOCAL:
        requests, cap, step = policy.default_concurrency, policy.hard_cap, 0.0
        auto_books = 1
    else:
        requests, cap, step = policy.default_concurrency, policy.hard_cap, 1.0
        auto_books = 2

    if explicit_req > 0:
        requests = max(1, min(explicit_req, policy.hard_cap))
        cap = requests  # явная настройка: AIMD только снижает и возвращает до выбранного значения
    total = max(1, int(books_total or 1))
    if explicit_books > 0:
        books = max(1, min(3, explicit_books))
    else:
        books = max(1, min(3, auto_books))
    books = min(books, total)
    books_cap = books
    return RunPlan(
        tier=tier, source=info["source"], requests=requests, requests_cap=cap, books=books,
        books_cap=books_cap, interval_step=step, explicit_requests=explicit_req > 0,
        explicit_books=explicit_books > 0,
    )


# ---------------------------------------------------------------------------
# Регулятор запуска
# ---------------------------------------------------------------------------

class RunRegulator(AdaptiveRequestGate):
    """Единый регулятор запросов на весь запуск (разделяется всеми книгами).

    AIMD: на 429 параллельность делится пополам (не ниже 1), потолок опускается, пауза между
    запросами растёт ×2 (с шагом ``interval_step``), ``Retry-After`` и ``X-RateLimit-Reset`` задают
    общий backoff. После серии успехов сначала сокращается пауза, затем параллельность растёт
    на 1 до потолка, а потолок медленно возвращается к исходному. Суточный лимит/нехватка кредитов
    переводят регулятор в состояние ``exhausted``: ждать бессмысленно, ИИ-этап надо остановить.
    """

    def __init__(
        self,
        plan: RunPlan | None = None,
        *,
        stop_event: Optional[threading.Event] = None,
        retry_delays: Iterable[float] = (5, 15, 30, 60, 90),
        success_streak_to_recover: int = 4,
        max_interval: float = 30.0,
        clock=None,
        provider_id: str = "",
        model: str = "",
    ) -> None:
        plan = plan or RunPlan(
            tier=TIER_PAID, source="default", requests=1, requests_cap=1, books=1, books_cap=1,
            interval_step=1.0, explicit_requests=False, explicit_books=False,
        )
        super().__init__(
            plan.requests,
            hard_cap=plan.requests_cap,
            min_limit=1,
            stop_event=stop_event,
            retry_delays=retry_delays,
            success_streak_to_recover=success_streak_to_recover,
            clock=clock,
        )
        self.plan = plan
        self.tier = plan.tier
        self.provider_id = str(provider_id or "")
        self.model = str(model or "")
        self._initial_cap = plan.requests_cap
        self._ceiling = plan.requests_cap
        self._interval_step = max(0.0, float(plan.interval_step))
        self._max_interval = max(0.0, float(max_interval))
        self._books_limit = plan.books
        self._books_cap = plan.books_cap
        self._exhausted: dict | None = None
        self._rate_limit_hits = 0
        self._good_streak = 0
        self._last_wait_kind = ""
        self._recover_after = max(1, int(success_streak_to_recover))

    # --- Состояние -----------------------------------------------------------
    @property
    def exhausted(self) -> dict | None:
        with self._cond:
            return dict(self._exhausted) if self._exhausted else None

    @property
    def rate_limit_hits(self) -> int:
        with self._cond:
            return self._rate_limit_hits

    @property
    def book_slots(self) -> int:
        """Сколько книг можно держать в работе прямо сейчас (после 429 — 1)."""
        with self._cond:
            return self._books_limit

    @property
    def request_cap(self) -> int:
        with self._cond:
            return self._ceiling

    @property
    def worker_hint(self) -> int:
        """Сколько потоков запросов открывать внутри книги; реальную нагрузку ограничивает сам регулятор."""
        with self._cond:
            if self.tier == TIER_FREE:
                return max(1, self._ceiling)
            return max(1, self._limit)

    def _acquire_blocked(self) -> bool:
        return self._exhausted is not None

    def wait_kind(self) -> str:
        with self._cond:
            now = self._clock()
            if self._exhausted:
                return "quota"
            if self._not_before > now:
                return "rate_limit"
            if self._next_start > now:
                return "pacing"
            return ""

    # --- Обратная связь ------------------------------------------------------
    def report_success(self, headers: Any = None) -> int:  # type: ignore[override]
        with self._cond:
            self._success_streak += 1
            self._good_streak += 1
            self._rate_limit_streak = 0
            if self._success_streak >= self._recover_after:
                self._success_streak = 0
                if self._min_interval > 0:
                    # Сначала возвращаем скорость запросов, потом параллельность.
                    decayed = self._min_interval * 0.7
                    self._min_interval = 0.0 if decayed < max(0.5, self._interval_step * 0.25) else decayed
                elif self._limit < self._ceiling:
                    self._limit += 1
                elif self._ceiling < self._initial_cap and self._good_streak >= self._recover_after * 6:
                    self._ceiling += 1
                    self._limit = min(self._ceiling, self._limit + 1)
                    self._good_streak = 0
                if self._books_limit < self._books_cap and self._good_streak >= self._recover_after * 2:
                    self._books_limit += 1
                self._cond.notify_all()
            limit = self._limit
        if headers is not None:
            self.report_headers(headers)
        return limit

    def report_headers(self, headers: Any) -> None:
        """Заголовки успешного ответа: исчерпанный остаток окна — ждём сброса, а не ловим 429."""
        info = parse_rate_headers(headers)
        remaining, reset_in = info["remaining"], info["reset_in"]
        if remaining is None or reset_in is None or remaining > 0:
            return
        if reset_in > LONG_RESET_THRESHOLD_SEC:
            return  # возможно суточное окно — решит первый 429 с текстом причины
        with self._cond:
            self._not_before = max(self._not_before, self._clock() + min(reset_in, 120.0))
            self._cond.notify_all()

    def report_rate_limit(  # type: ignore[override]
        self,
        retry_after: Optional[float] = None,
        *,
        kind: str = KIND_MINUTE,
        headers: Any = None,
        message: str = "",
    ) -> float:
        """429/402: снижает параллельность, увеличивает паузу; возвращает задержку backoff (секунды)."""
        hdr = parse_rate_headers(headers) if headers is not None else {}
        if retry_after is None:
            retry_after = hdr.get("retry_after") if hdr.get("retry_after") is not None else hdr.get("reset_in")
        if kind in EXHAUSTING_KINDS:
            with self._cond:
                reset = retry_after if retry_after is not None else None
                if reset is None and kind == KIND_DAILY:
                    reset = seconds_until_daily_reset()
                self._exhausted = {
                    "kind": kind,
                    "message": str(message or "")[:300],
                    "reset_in": reset,
                    "reset_at_ts": (time.time() + reset) if reset is not None else None,
                }
                self._rate_limit_hits += 1
                self._cond.notify_all()
            note_limited(self.provider_id, self.model)
            return 0.0
        with self._cond:
            self._rate_limit_hits += 1
            self._good_streak = 0
            before = self._limit
            # Потолок: на уровне, где словили 429, ловить его снова не нужно.
            self._ceiling = max(
                self._min_limit,
                min(self._ceiling, before - 1 if before > self._min_limit else before),
            )
            self._books_limit = 1
            if self._interval_step > 0:
                grown = max(self._min_interval * 2.0, self._interval_step)
                self._min_interval = min(self._max_interval, grown)
        delay = super().report_rate_limit(retry_after=retry_after)
        with self._cond:
            self._limit = min(self._limit, self._ceiling)
            self._last_wait_kind = "rate_limit"
        note_limited(self.provider_id, self.model)
        return delay

    # --- Снимок для UI/событий -----------------------------------------------
    def snapshot(self) -> dict:
        with self._cond:
            now = self._clock()
            return {
                "tier": self.tier,
                "source": self.plan.source,
                "limit": self._limit,
                "cap": self._ceiling,
                "active": self._active,
                "interval": round(self._min_interval, 2),
                "wait_sec": round(max(0.0, self._not_before - now, self._next_start - now), 1),
                "book_slots": self._books_limit,
                "rate_limit_hits": self._rate_limit_hits,
                "exhausted": dict(self._exhausted) if self._exhausted else None,
            }


# ---------------------------------------------------------------------------
# Оценка до запуска
# ---------------------------------------------------------------------------

def estimate_free_tier_minutes(portions: int, *, seconds_per_portion: float = FREE_TIER_SECONDS_PER_PORTION) -> int:
    """≈ минут на пачку при последовательных запросах free-тарифа (минимум 1 для непустой пачки)."""
    n = max(0, int(portions or 0))
    if n == 0:
        return 0
    return max(1, int(round(n * float(seconds_per_portion) / 60.0)))
