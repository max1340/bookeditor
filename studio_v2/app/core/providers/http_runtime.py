# -*- coding: utf-8 -*-
"""Чистый HTTP-рантайм: пул соединений (keep-alive) и адаптивный гейт запросов.

Модуль изолирован от GUI/server/desktop и зависит только от стандартной
библиотеки и ``httpx``. Предоставляет:

* :func:`create_pooled_httpx_client` — синхронный ``httpx.Client`` с
  переиспользуемым пулом соединений (HTTP/1.1 keep-alive по умолчанию);
* :class:`AdaptiveRequestGate` — потокобезопасный примитив ограничения
  параллельности с адаптивным backoff при HTTP 429.
"""

from __future__ import annotations

import threading
import time
from typing import Iterable, Optional

import httpx

__all__ = [
    "DEFAULT_MAX_CONNECTIONS",
    "DEFAULT_MAX_KEEPALIVE_CONNECTIONS",
    "DEFAULT_KEEPALIVE_EXPIRY",
    "DEFAULT_CONNECT_TIMEOUT",
    "DEFAULT_READ_TIMEOUT",
    "DEFAULT_WRITE_TIMEOUT",
    "DEFAULT_POOL_TIMEOUT",
    "create_pooled_httpx_client",
    "AdaptiveRequestGate",
]

# --- Константы пула соединений ------------------------------------------------
DEFAULT_MAX_CONNECTIONS = 32
DEFAULT_MAX_KEEPALIVE_CONNECTIONS = 16
DEFAULT_KEEPALIVE_EXPIRY = 30.0

DEFAULT_CONNECT_TIMEOUT = 10.0
DEFAULT_READ_TIMEOUT = 60.0
DEFAULT_WRITE_TIMEOUT = 30.0
DEFAULT_POOL_TIMEOUT = 30.0


def _http2_available() -> bool:
    """Проверяет, установлен ли пакет ``h2`` (обязателен для HTTP/2 в httpx)."""
    try:
        import h2  # type: ignore  # noqa: F401
    except Exception:
        return False
    return True


def create_pooled_httpx_client(
    *,
    max_connections: int = DEFAULT_MAX_CONNECTIONS,
    max_keepalive_connections: int = DEFAULT_MAX_KEEPALIVE_CONNECTIONS,
    keepalive_expiry: float = DEFAULT_KEEPALIVE_EXPIRY,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    read_timeout: float = DEFAULT_READ_TIMEOUT,
    write_timeout: float = DEFAULT_WRITE_TIMEOUT,
    pool_timeout: float = DEFAULT_POOL_TIMEOUT,
    headers: Optional[dict] = None,
    base_url: Optional[str] = None,
    http2: bool = False,
    follow_redirects: bool = True,
    **client_kwargs,
) -> httpx.Client:
    """Создаёт синхронный ``httpx.Client`` с переиспользуемым пулом соединений.

    По умолчанию используется HTTP/1.1 с keep-alive. HTTP/2 включается только
    при ``http2=True`` и наличии пакета ``h2``; иначе безопасно откатывается на
    HTTP/1.1. Клиент следует закрывать через ``.close()`` или ``with``-контекст.
    """
    limits = httpx.Limits(
        max_connections=max_connections,
        max_keepalive_connections=max_keepalive_connections,
        keepalive_expiry=keepalive_expiry,
    )
    timeout = httpx.Timeout(
        connect=connect_timeout,
        read=read_timeout,
        write=write_timeout,
        pool=pool_timeout,
    )
    use_http2 = bool(http2) and _http2_available()

    kwargs = dict(client_kwargs)
    kwargs.update(
        limits=limits,
        timeout=timeout,
        http2=use_http2,
        follow_redirects=follow_redirects,
    )
    if headers is not None:
        kwargs["headers"] = headers
    if base_url is not None:
        kwargs["base_url"] = base_url
    return httpx.Client(**kwargs)


class AdaptiveRequestGate:
    """Потокобезопасный гейт параллельности с адаптивным backoff при 429.

    Публичный контракт:

    * ``limit`` — текущий активный лимит параллельности; ``hard_cap`` —
      максимально допустимый лимит; ``active`` — число активных запросов.
    * :meth:`acquire` ждёт свободный слот и окончание общего backoff; возвращает
      ``True`` если слот получен и ``False`` при остановке (``stop_event``)
      либо истечении таймаута ``timeout``.
    * :meth:`release` освобождает слот и будит ожидающих (вызывать в ``finally``).
    * :meth:`report_success` после ``success_streak_to_recover`` последовательных
      успехов увеличивает ``limit`` на 1 (не выше ``hard_cap``).
    * :meth:`report_rate_limit` уменьшает ``limit`` вдвое (не ниже ``min_limit``),
      сбрасывает серию успехов и устанавливает общий ``not_before``; возвращает
      фактическую задержку backoff в секундах.
    """

    def __init__(
        self,
        initial_limit: int = 1,
        *,
        hard_cap: Optional[int] = None,
        min_limit: int = 1,
        stop_event: Optional[threading.Event] = None,
        retry_delays: Iterable[float] = (2, 5, 15),
        success_streak_to_recover: int = 4,
        min_interval: float = 0.0,
        clock=None,
    ) -> None:
        if initial_limit is None or int(initial_limit) <= 0:
            initial_limit = 1
        if hard_cap is not None and int(hard_cap) < 1:
            hard_cap = 1
        if min_limit is None or int(min_limit) < 1:
            min_limit = 1
        if hard_cap is not None and initial_limit > hard_cap:
            initial_limit = hard_cap
        if initial_limit < min_limit:
            initial_limit = min_limit

        self._cond = threading.Condition(threading.Lock())
        self._clock = clock or (lambda: time.monotonic())
        self._min_interval = max(0.0, float(min_interval or 0.0))
        self._next_start = 0.0
        self._stop_event = stop_event
        self._min_limit = int(min_limit)
        self._hard_cap = int(hard_cap) if hard_cap is not None else None
        self._limit = int(initial_limit)
        self._active = 0
        self._not_before = 0.0
        self._success_streak = 0
        self._success_streak_to_recover = max(1, int(success_streak_to_recover))
        delays = [float(d) for d in retry_delays]
        self._retry_delays = delays or [0.0]
        self._rate_limit_streak = 0

    # --- Свойства -----------------------------------------------------------
    @property
    def limit(self) -> int:
        with self._cond:
            return self._limit

    @property
    def hard_cap(self) -> Optional[int]:
        return self._hard_cap

    @property
    def active(self) -> int:
        with self._cond:
            return self._active

    @property
    def not_before(self) -> float:
        with self._cond:
            return self._not_before

    @property
    def success_streak(self) -> int:
        with self._cond:
            return self._success_streak

    def wait_time(self) -> float:
        """Оставшееся время общего backoff (секунды), 0 если не в backoff."""
        with self._cond:
            return max(0.0, self._not_before - self._clock())

    def wait_hint(self) -> float:
        """Секунды до ближайшего возможного старта запроса (backoff и пауза между запросами)."""
        with self._cond:
            now = self._clock()
            return max(0.0, self._not_before - now, self._next_start - now)

    @property
    def min_interval(self) -> float:
        with self._cond:
            return self._min_interval

    # --- Синхронизация ------------------------------------------------------
    def _is_stopped(self) -> bool:
        return self._stop_event is not None and self._stop_event.is_set()

    def acquire(self, timeout: Optional[float] = None) -> bool:
        """Ожидает свободный слот и окончание backoff.

        Возвращает ``True`` при успешном захвате слота, ``False`` если ожидание
        прервано ``stop_event`` или истёк ``timeout`` (в этом случае слот не
        захвачен и ``release`` вызывать не нужно).
        """
        # Дедлайн ожидания считаем по реальному времени: инъецируемые часы нужны только для логики пауз.
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._cond:
            while True:
                if self._is_stopped() or self._acquire_blocked():
                    return False
                now = self._clock()
                has_slot = self._active < self._limit
                backoff_left = max(self._not_before, self._next_start) - now
                if has_slot and backoff_left <= 0:
                    self._active += 1
                    if self._min_interval > 0:
                        self._next_start = now + self._min_interval
                    return True

                wait_for = 0.0
                if not has_slot:
                    # Ждём освобождения слота/уведомления.
                    wait_for = backoff_left if backoff_left > 0 else 0.5
                else:
                    wait_for = backoff_left

                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    wait_for = min(wait_for, remaining)
                if wait_for <= 0:
                    wait_for = 0.05
                self._cond.wait(timeout=wait_for)

    def _acquire_blocked(self) -> bool:
        """Хук для наследников: True — ждать слот бессмысленно (например, исчерпана квота)."""
        return False

    def release(self) -> None:
        """Освобождает слот и уведомляет ожидающих."""
        with self._cond:
            if self._active > 0:
                self._active -= 1
            self._cond.notify_all()

    # --- Обратная связь -----------------------------------------------------
    def report_success(self) -> int:
        """Учитывает успешный запрос; возвращает текущий лимит."""
        with self._cond:
            self._success_streak += 1
            self._rate_limit_streak = 0
            if self._success_streak >= self._success_streak_to_recover:
                self._success_streak = 0
                new_limit = self._limit + 1
                if self._hard_cap is not None:
                    new_limit = min(new_limit, self._hard_cap)
                if new_limit > self._limit:
                    self._limit = new_limit
                    self._cond.notify_all()
            return self._limit

    def report_rate_limit(self, retry_after: Optional[float] = None) -> float:
        """Реагирует на HTTP 429: снижает лимит, включает backoff.

        Возвращает фактическую задержку backoff (секунды).
        """
        with self._cond:
            self._success_streak = 0
            self._limit = max(self._min_limit, self._limit // 2)
            if retry_after is not None:
                delay = max(0.0, float(retry_after))
            else:
                idx = min(self._rate_limit_streak, len(self._retry_delays) - 1)
                delay = self._retry_delays[idx]
                self._rate_limit_streak += 1
            self._not_before = max(self._not_before, self._clock() + delay)
            self._cond.notify_all()
            return delay
