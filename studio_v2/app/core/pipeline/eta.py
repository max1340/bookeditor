# -*- coding: utf-8 -*-
"""Оценка оставшегося времени обработки (ETA)."""

from __future__ import annotations

import time

from ..i18n import normalize_lang, tr


def format_eta(seconds: float | None, lang: str = "ru") -> str:
    """Форматирует остаток времени в понятном виде на выбранном языке."""
    clean = normalize_lang(lang)
    if seconds is None:
        return tr("eta.calculating", clean)
    sec = max(0, int(round(seconds)))
    if sec < 5:
        return tr("eta.under_5s", clean)
    if sec < 60:
        return tr("eta.sec", clean, sec=sec)
    mins, rem_s = divmod(sec, 60)
    if mins < 60:
        return tr("eta.min_sec", clean, mins=mins, rem_s=rem_s)
    hrs, rem_m = divmod(mins, 60)
    return tr("eta.hr_min", clean, hrs=hrs, rem_m=rem_m)


def format_eta_ru(seconds: float | None) -> str:
    """Форматирует остаток времени в понятном виде на русском."""
    return format_eta(seconds, "ru")


class ETATracker:
    """Динамический поэтапный расчёт оценочного времени по скорости батчей."""

    def __init__(self):
        self._started_at: float | None = None
        self._ema_batch_sec: float | None = None
        self._batches_done: int = 0
        self._batches_total: int = 0
        self._expecting_ai_batches: bool = False
        self._active_stage: str = ""
        self._batch_started_at: float | None = None
        # Известные паузы из-за лимитов провайдера: ключ (книга) -> момент окончания (monotonic).
        self._waits: dict[str, float] = {}

    def reset(self, *, expecting_ai_batches: bool = False) -> None:
        self._started_at = time.monotonic()
        self._ema_batch_sec = None
        self._batches_done = 0
        self._batches_total = 0
        self._expecting_ai_batches = bool(expecting_ai_batches)
        self._active_stage = ""
        self._batch_started_at = None
        self._waits = {}

    # --- Паузы лимитов ------------------------------------------------------
    def note_wait(self, seconds: float, key: str = "") -> None:
        """Книга ``key`` ждёт ``seconds`` с из-за лимита провайдера; ``seconds <= 0`` снимает паузу."""
        sec = float(seconds or 0.0)
        if sec <= 0:
            self._waits.pop(str(key), None)
            return
        self._waits[str(key)] = time.monotonic() + sec

    def clear_wait(self, key: str = "") -> None:
        self._waits.pop(str(key), None)

    def wait_left(self) -> float:
        """Сколько секунд ещё продлится известная пауза лимита (0, если пауз нет)."""
        if not self._waits:
            return 0.0
        now = time.monotonic()
        for k in [k for k, until in self._waits.items() if until <= now]:
            self._waits.pop(k, None)
        return max((until - now for until in self._waits.values()), default=0.0)

    def start_batch(self, stage_id: str, batch_idx: int, batch_total: int) -> None:
        st = str(stage_id or "").strip()
        if st and st != self._active_stage:
            self._active_stage = st
            self._ema_batch_sec = None
            self._batches_done = max(0, int(batch_idx) - 1)
        self._batches_total = max(self._batches_done, int(batch_total))
        self._batch_started_at = time.monotonic()

    def record_batch(
        self,
        duration_sec: float,
        batch_idx: int,
        batch_total: int,
        stage_id: str = "",
    ) -> None:
        dur = max(0.05, float(duration_sec))
        st = str(stage_id or "").strip()
        if st and self._active_stage and st != self._active_stage:
            self._active_stage = st
            self._ema_batch_sec = None
        elif st and not self._active_stage:
            self._active_stage = st
        if self._ema_batch_sec is None:
            self._ema_batch_sec = dur
        else:
            prev = self._ema_batch_sec
            ratio = dur / prev if prev > 0 else 1.0
            # Резкая смена режима (другая параллельность, пауза 429 и
            # восстановление после неё, иной размер батча) — усваиваем новую
            # скорость быстрее, чтобы оценка не залипала на старых значениях.
            alpha = 0.70 if (ratio < 0.6 or ratio > 1.8) else 0.45
            self._ema_batch_sec = alpha * dur + (1.0 - alpha) * prev
        self._batches_done = max(0, int(batch_idx))
        self._batches_total = max(self._batches_done, int(batch_total))
        self._batch_started_at = None

    def estimate(self, overall_frac: float, lang: str = "ru") -> tuple[int | None, str]:
        clean = normalize_lang(lang)
        calc_lbl = tr("eta.calculating", clean)
        fin_lbl = tr("eta.finishing", clean)
        if self._started_at is None:
            return None, calc_lbl
        frac = max(0.0, min(1.0, float(overall_frac)))
        if frac >= 0.995:
            return 0, fin_lbl

        wait_left = self.wait_left()
        wait_lbl = tr("eta.rate_wait", clean, sec=max(1, int(round(wait_left)))) if wait_left > 0 else ""

        if self._active_stage or self._batches_total > 0:
            if self._ema_batch_sec is None:
                # Первый батч ещё не завершён: если стоим на лимите провайдера, честно говорим об этом,
                # а не показываем вечное «расчёт…».
                return None, (wait_lbl or calc_lbl)
            rem_batches = max(0, self._batches_total - self._batches_done)
            if rem_batches == 0:
                return (0, fin_lbl) if frac >= 0.96 else (None, calc_lbl)
            if self._batch_started_at is not None:
                in_flight = max(0.0, time.monotonic() - self._batch_started_at)
                # Время «в полёте» при параллельной волне относится сразу к
                # нескольким батчам, поэтому не раздуваем из-за него оценку:
                # просто вычитаем прошедшее время из бюджета оставшихся батчей
                # (амортизированная длительность уже учтена в EMA).
                est = max(1.0, rem_batches * self._ema_batch_sec - in_flight)
            else:
                est = rem_batches * self._ema_batch_sec
            # Длительность батчей в EMA уже включает прошлые паузы; текущую известную паузу
            # добавляем сверху, если её ещё не отразил завершённый батч.
            est += wait_left
            est_int = max(1, int(round(est)))
            return est_int, format_eta(est_int, clean)

        if self._expecting_ai_batches:
            return None, (wait_lbl or calc_lbl)

        elapsed = max(0.0, time.monotonic() - self._started_at)
        if elapsed >= 2.0 and frac >= 0.05:
            rem_overall = elapsed * (1.0 - frac) / frac
            est_int = max(1, int(round(rem_overall)))
            return est_int, format_eta(est_int, clean)
        return None, calc_lbl
