# -*- coding: utf-8 -*-
"""«Умная очередь»: тариф, регулятор (AIMD / Retry-After / суточный лимит), приоритеты, ETA, повторы."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (1, 0)]

from app.core import ai_outcome as oc
from app.core.formats import fb2 as core
from app.core.pipeline import engine as eng_mod
from app.core.pipeline.eta import ETATracker
from app.core.providers import rate_control as rc
from app.server.state import StudioService


@pytest.fixture(autouse=True)
def _clean_memory():
    rc.clear_limited_memory()
    yield
    rc.clear_limited_memory()


class _Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def _plan(**kw) -> rc.RunPlan:
    base = dict(tier=rc.TIER_FREE, source="model_suffix", requests=1, requests_cap=2, books=1, books_cap=1,
                interval_step=3.0, explicit_requests=False, explicit_books=False)
    base.update(kw)
    return rc.RunPlan(**base)


class _Http(Exception):
    def __init__(self, status: int, message: str = "", headers: dict | None = None):
        super().__init__(message or f"HTTP {status}")
        self.status_code = status
        self.response = SimpleNamespace(status_code=status, headers=headers or {})


# ------------------------------------------------------------------ тариф


def test_detect_tier_free_by_suffix_price_and_memory():
    assert rc.detect_tier("openrouter", "google/gemma-4-31b-it:free")["tier"] == rc.TIER_FREE
    assert rc.detect_tier("openrouter", "google/gemma-4-31b-it:free")["source"] == "model_suffix"
    zero = {"input_per_1m": 0.0, "output_per_1m": 0.0, "is_local": False}
    assert rc.detect_tier("openrouter", "some/model", pricing=zero) == {"tier": rc.TIER_FREE, "source": "zero_price"}
    assert rc.detect_tier("openrouter", "openai/gpt-4o-mini")["tier"] == rc.TIER_PAID
    assert rc.detect_tier("local", "qwen", base_url="http://127.0.0.1:1234/v1")["tier"] == rc.TIER_LOCAL
    # Динамически: после 429 модель считается лимитированной на ближайшее время.
    rc.note_limited("openrouter", "openai/gpt-4o-mini")
    assert rc.detect_tier("openrouter", "openai/gpt-4o-mini") == {"tier": rc.TIER_FREE, "source": "recent_429"}
    assert rc.detect_tier("openrouter", "openai/gpt-4o-mini", dynamic_limited=True)["tier"] == rc.TIER_FREE


def test_limited_memory_expires():
    rc.note_limited("p", "m", clock=lambda: 100.0)
    assert rc.recently_limited("p", "m", clock=lambda: 100.0 + 60)
    assert not rc.recently_limited("p", "m", clock=lambda: 100.0 + rc.LIMITED_MEMORY_SEC + 1)


def test_run_plan_free_is_one_book_one_request():
    plan = rc.resolve_run_plan("openrouter", "google/gemma-4-31b-it:free", books_total=11)
    assert (plan.tier, plan.requests, plan.books) == (rc.TIER_FREE, 1, 1)
    assert plan.requests_cap <= 2 and plan.limited


def test_run_plan_free_respects_explicit_user_override():
    plan = rc.resolve_run_plan("openrouter", "m:free", requests_setting=2, books_setting=3, books_total=5)
    assert (plan.requests, plan.requests_cap, plan.books) == (2, 2, 3)
    assert plan.explicit_requests and plan.explicit_books
    # Явная единица — реально единица (раньше «1» превращалось в Авто).
    one = rc.resolve_run_plan("openrouter", "openai/gpt-4o", requests_setting=1)
    assert (one.requests, one.requests_cap) == (1, 1)


def test_run_plan_paid_keeps_old_concurrency_and_allows_two_books():
    plan = rc.resolve_run_plan("openrouter", "openai/gpt-4o-mini", books_total=4)
    assert (plan.tier, plan.requests, plan.requests_cap, plan.books) == (rc.TIER_PAID, 8, 16, 2)
    single = rc.resolve_run_plan("openrouter", "openai/gpt-4o-mini", books_total=1)
    assert single.books == 1


def test_run_plan_local_one_book():
    plan = rc.resolve_run_plan("local", "qwen", base_url="http://127.0.0.1:1234/v1", books_total=3)
    assert (plan.tier, plan.books, plan.requests) == (rc.TIER_LOCAL, 1, 1)


# ------------------------------------------------------------------ классификация лимитов


def test_classify_minute_limit_openrouter():
    exc = _Http(429, "Rate limit exceeded: free-models-per-min.", {"Retry-After": "12"})
    info = rc.classify_rate_limit(exc)
    assert info.kind == rc.KIND_MINUTE and info.retry_after == 12.0 and not info.exhausting


def test_classify_daily_limit_by_text():
    exc = _Http(429, "Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000 free model requests per day")
    info = rc.classify_rate_limit(exc)
    assert info.kind == rc.KIND_DAILY and info.exhausting


def test_classify_daily_by_long_retry_after_and_reset_header():
    assert rc.classify_rate_limit(_Http(429, "slow down", {"Retry-After": "7200"})).kind == rc.KIND_DAILY
    now = 1_700_000_000.0
    reset_ms = str(int((now + 20000) * 1000))
    info = rc.classify_rate_limit(
        _Http(429, "limit", {"X-RateLimit-Reset": reset_ms, "X-RateLimit-Remaining": "0"}), now_ts=now)
    assert info.kind == rc.KIND_DAILY and abs(info.reset_in - 20000) < 1


def test_classify_credits_and_non_limit():
    assert rc.classify_rate_limit(_Http(402, "Insufficient credits")).kind == rc.KIND_CREDITS
    assert rc.classify_rate_limit(_Http(429, "You exceeded your current quota, check billing")).kind == rc.KIND_CREDITS
    assert rc.classify_rate_limit(_Http(500, "server error")) is None
    assert rc.classify_rate_limit(ConnectionError("down")) is None


def test_parse_rate_headers_formats():
    now = 1_700_000_000.0
    h = rc.parse_rate_headers(
        {"retry-after-ms": "1500", "x-ratelimit-limit": "20", "x-ratelimit-remaining": "0",
         "x-ratelimit-reset": str(now + 30)}, now_ts=now)
    assert h["retry_after"] == 1.5 and h["limit"] == 20 and h["remaining"] == 0 and abs(h["reset_in"] - 30) < 1e-6
    d = rc.parse_rate_headers({"x-ratelimit-reset-requests": "1m30s", "x-ratelimit-remaining-requests": "3"})
    assert d["reset_in"] == 90.0 and d["remaining"] == 3
    assert rc.parse_rate_headers(None) == {"retry_after": None, "limit": None, "remaining": None, "reset_in": None}


def test_seconds_until_daily_reset_is_before_next_utc_midnight():
    from datetime import datetime, timezone
    sec = rc.seconds_until_daily_reset(now=datetime(2026, 1, 1, 23, 0, 0, tzinfo=timezone.utc))
    assert 3600 <= sec <= 3600 + 10


# ------------------------------------------------------------------ регулятор (AIMD)


def _reg(plan=None, clock=None, **kw) -> rc.RunRegulator:
    return rc.RunRegulator(plan or _plan(), clock=clock or _Clock(), retry_delays=(5, 15, 30), **kw)


def test_regulator_429_halves_limit_grows_interval_and_cuts_books():
    clock = _Clock()
    reg = _reg(_plan(requests=4, requests_cap=4, books=3, books_cap=3, tier=rc.TIER_PAID, interval_step=1.0), clock)
    assert reg.limit == 4 and reg.book_slots == 3
    delay = reg.report_rate_limit()
    assert delay == 5 and reg.limit == 2 and reg.request_cap == 3
    assert reg.book_slots == 1
    assert reg.min_interval == 1.0
    reg.report_rate_limit()
    assert reg.limit == 1 and reg.min_interval == 2.0
    assert reg.wait_hint() >= 15 - 1e-6  # второй 429 — следующая ступень паузы


def test_regulator_retry_after_wins_over_schedule():
    clock = _Clock()
    reg = _reg(clock=clock)
    assert reg.report_rate_limit(retry_after=42.0) == 42.0
    assert 41.9 <= reg.wait_time() <= 42.0
    clock.t += 30
    assert 11.9 <= reg.wait_time() <= 12.0
    # Retry-After из заголовков (без явного значения).
    reg2 = _reg(clock=_Clock())
    assert reg2.report_rate_limit(headers={"Retry-After": "9"}) == 9.0


def test_regulator_free_one_request_never_below_one_and_ceiling_sticks():
    reg = _reg()
    reg.report_rate_limit()
    reg.report_rate_limit()
    assert reg.limit == 1 and reg.request_cap == 1
    # Серия успехов: сначала сокращается пауза, а параллельность выше потолка пока не растёт.
    for _ in range(23):
        reg.report_success()
    assert reg.limit == 1 and reg.request_cap == 1 and reg.min_interval > 0   # пауза ещё не вернулась к 0
    reg.report_success()
    assert reg.limit == 1 and reg.request_cap == 1 and reg.min_interval == 0.0
    # Только после долгой безошибочной серии потолок осторожно возвращается (но не выше исходного).
    for _ in range(40):
        reg.report_success()
    assert reg.request_cap == 2 and reg.limit <= 2


def test_regulator_recovers_after_long_success():
    reg = _reg(_plan(requests=1, requests_cap=2, books=1, books_cap=1))
    assert reg.limit == 1
    for _ in range(4):
        reg.report_success()
    assert reg.limit == 2  # осторожный рост до потолка free-тарифа
    for _ in range(20):
        reg.report_success()
    assert reg.limit == 2  # выше потолка не растёт


def test_regulator_explicit_cap_is_not_exceeded():
    reg = _reg(_plan(requests=1, requests_cap=1, explicit_requests=True))
    for _ in range(40):
        reg.report_success()
    assert reg.limit == 1 and reg.request_cap == 1


def test_regulator_books_recover_after_streak():
    reg = _reg(_plan(requests=4, requests_cap=4, books=2, books_cap=2, tier=rc.TIER_PAID, interval_step=0.0))
    reg.report_rate_limit()
    assert reg.book_slots == 1
    for _ in range(40):
        reg.report_success()
    assert reg.book_slots == 2


def test_regulator_pacing_between_request_starts():
    clock = _Clock()
    reg = _reg(_plan(requests=2, requests_cap=2), clock)
    reg.report_rate_limit()          # интервал = 3 с, пауза 5 с
    clock.t += 5.1                   # backoff прошёл
    assert reg.acquire(timeout=0.5)  # первый запрос стартует сразу
    reg.release()
    assert reg.wait_hint() == pytest.approx(3.0, abs=0.01)   # второй — не раньше интервала
    assert reg.acquire(timeout=0.01) is False
    clock.t += 3.1
    assert reg.wait_hint() == 0.0
    assert reg.acquire(timeout=0.5)
    reg.release()


def test_regulator_daily_limit_exhausts_and_blocks_acquire():
    reg = _reg()
    assert reg.exhausted is None
    reg.report_rate_limit(kind=rc.KIND_DAILY, message="free-models-per-day")
    ex = reg.exhausted
    assert ex["kind"] == rc.KIND_DAILY and ex["reset_in"] > 0 and ex["reset_at_ts"] > time.time()
    assert reg.acquire(timeout=0.5) is False       # не ждём впустую
    assert reg.snapshot()["exhausted"]["kind"] == rc.KIND_DAILY
    assert reg.wait_kind() == "quota"


def test_regulator_credits_exhausted_uses_header_reset_when_given():
    reg = _reg()
    reg.report_rate_limit(kind=rc.KIND_CREDITS, headers={"Retry-After": "3600"})
    assert reg.exhausted["kind"] == rc.KIND_CREDITS and reg.exhausted["reset_in"] == 3600.0


def test_regulator_headers_remaining_zero_sets_short_backoff_not_for_daily():
    clock = _Clock()
    reg = _reg(clock=clock)
    reg.report_headers({"x-ratelimit-remaining": "0", "x-ratelimit-reset": "20"})
    assert 19.9 <= reg.wait_time() <= 20.0
    reg2 = _reg(clock=_Clock())
    reg2.report_headers({"x-ratelimit-remaining": "0", "x-ratelimit-reset": "86400"})
    assert reg2.wait_time() == 0.0


def test_regulator_rate_limit_marks_model_as_limited_for_next_run():
    reg = rc.RunRegulator(_plan(tier=rc.TIER_PAID, requests=8, requests_cap=16), provider_id="openrouter", model="x/paid")
    reg.report_rate_limit(retry_after=0.0)
    plan = rc.resolve_run_plan("openrouter", "x/paid", books_total=3)
    assert plan.tier == rc.TIER_FREE and plan.requests == 1 and plan.books == 1


def test_free_tier_minutes_estimate():
    assert rc.estimate_free_tier_minutes(0) == 0
    assert rc.estimate_free_tier_minutes(1) == 1
    assert rc.estimate_free_tier_minutes(287) == 72


# ------------------------------------------------------------------ единый регулятор на все книги


def test_shared_regulator_keeps_one_request_in_flight_across_books():
    """Две «книги» (потока) на free-плане: запросы идут строго по одному, а не умножаются."""
    reg = rc.RunRegulator(_plan(requests=1, requests_cap=1))
    state = {"active": 0, "max": 0, "calls": 0}
    lock = threading.Lock()

    def one_book(n: int) -> None:
        for _ in range(n):
            assert reg.acquire(timeout=5)
            try:
                with lock:
                    state["active"] += 1
                    state["max"] = max(state["max"], state["active"])
                    state["calls"] += 1
                time.sleep(0.003)
                with lock:
                    state["active"] -= 1
            finally:
                reg.release()
            reg.report_success()

    threads = [threading.Thread(target=one_book, args=(15,)) for _ in range(3)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert state["calls"] == 45 and state["max"] == 1


# ------------------------------------------------------------------ планировщик: приоритеты


def test_smart_order_resume_first_then_small_books():
    sizes = {"/a": 900, "/b": 100, "/c": 500, "/d": 300, "/e": 100}
    items = [{"id": k[1:], "path": k, "status": "pending"} for k in sizes]
    items[2]["status"] = "stopped"          # c — уже начата (resume)
    fake = SimpleNamespace(
        _item_pipeline_mode=lambda it: "fb2_pipeline",
        _size_hint=lambda p: sizes[str(p).replace("\\", "/")],
    )
    ordered = StudioService._smart_order(fake, items)
    # c первой (начата), дальше по возрастанию размера; b и e равны — порядок очереди сохраняется.
    assert [i["id"] for i in ordered] == ["c", "b", "e", "d", "a"]


# ------------------------------------------------------------------ ETA с паузами


def test_eta_shows_rate_wait_instead_of_forever_calculating():
    now = [5000.0]
    with mock.patch("app.core.pipeline.eta.time.monotonic", side_effect=lambda: now[0]):
        tr = ETATracker()
        tr.reset(expecting_ai_batches=True)
        tr.start_batch("proofread", 1, 10)
        assert tr.estimate(0.2) == (None, "расчёт…")
        tr.note_wait(45, key="book1")
        sec, label = tr.estimate(0.2)
        assert sec is None and "45" in label and "лимит" in label
        now[0] += 46
        assert tr.estimate(0.2) == (None, "расчёт…")  # пауза закончилась


def test_eta_adds_current_pause_and_recovers_after_it():
    now = [100.0]
    with mock.patch("app.core.pipeline.eta.time.monotonic", side_effect=lambda: now[0]):
        tr = ETATracker()
        tr.reset(expecting_ai_batches=True)
        for i in range(1, 4):
            tr.record_batch(10.0, i, 10, stage_id="proofread")
        base, _ = tr.estimate(0.3)                    # 7 батчей * 10 с
        assert 65 <= base <= 75
        tr.note_wait(60, key="b")
        waiting, _ = tr.estimate(0.3)
        assert waiting == pytest.approx(base + 60, abs=2)
        tr.clear_wait("b")
        assert tr.estimate(0.3)[0] == base


def test_eta_pause_in_batch_duration_is_reflected_in_speed():
    tr = ETATracker()
    tr.reset(expecting_ai_batches=True)
    tr.record_batch(2.0, 1, 20, stage_id="proofread")
    fast, _ = tr.estimate(0.2)
    tr.record_batch(75.0, 2, 20, stage_id="proofread")  # батч с паузой 429
    slow, _ = tr.estimate(0.2)
    assert slow > fast * 5


# ------------------------------------------------------------------ движок + регулятор


def _fb2(path: Path, n: int = 6) -> Path:
    body = "".join(f"<p>On page {i} the old house near the river was quiet and empty.</p>" for i in range(n))
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info><genre>sf</genre><author><nickname>Jane Smith</nickname></author>'
        '<book-title>The diary</book-title><lang>en-US</lang></title-info>'
        '<document-info><author><nickname>Test</nickname></author><date>2026-01-01</date>'
        '<id>diary</id><version>1.0</version></document-info></description>'
        f'<body><section>{body}</section></body></FictionBook>', encoding="utf-8",
    )
    return path


def _ok_resp():
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"edits": []})))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
    )


def _client(plan):
    calls = []

    def create(**_kw):
        calls.append(len(calls) + 1)
        err = plan(len(calls))
        if err is not None:
            raise err
        return _ok_resp()

    return SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        models=SimpleNamespace(list=lambda: [SimpleNamespace(id="x:free")]),
    ), calls


def _engine_run(tmp_path, monkeypatch, plan, regulator=None, source=None, events=None, name="diary.fb2"):
    monkeypatch.setattr(eng_mod, "_RATE_LIMIT_RETRY_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(eng_mod, "_NETWORK_RETRY_DELAYS", (0.0, 0.0))
    client, calls = _client(plan)
    monkeypatch.setattr(eng_mod.FB2RepairEngineV2, "make_client", lambda self, *a, **k: client)
    source = source or _fb2(tmp_path / name)
    ck = tmp_path / ("ck_" + name)
    ck.mkdir(exist_ok=True)
    engine = eng_mod.FB2RepairEngineV2(on_event=(events.append if events is not None else None))
    if regulator is not None:
        engine.attach_run_regulator(regulator)
    stats = engine.process_file(
        source, output_format="fb2", pipeline_mode="fb2_pipeline", work_dir=tmp_path / "work",
        checkpoint_dir=ck, library_dir=tmp_path / "lib", use_ai=True, ai_metadata=False, ai_ocr=False,
        ai_headings=False, ai_proofread=True, model="x:free", api_key="k",
        proofread_mode="full", batch_size=2, ai_arbiter_enabled=False, verify_review_edits=False,
        base_url="https://openrouter.ai/api/v1", provider_id="openrouter",
    )
    return stats, calls, engine


def test_engine_uses_shared_regulator_and_sequential_workers(tmp_path, monkeypatch):
    reg = rc.RunRegulator(_plan(requests=1, requests_cap=1, explicit_requests=True))
    stats, calls, engine = _engine_run(tmp_path, monkeypatch, lambda n: None, regulator=reg)
    assert engine._request_gate is reg and engine._effective_concurrency == 1
    assert stats["status"] == "done" and stats["ai_outcome"]["state"] == oc.DONE
    assert len(calls) >= 1 and reg.rate_limit_hits == 0


def test_engine_minute_429_emits_rate_limit_wait_and_slows_regulator(tmp_path, monkeypatch):
    reg = rc.RunRegulator(_plan(requests=1, requests_cap=1), retry_delays=(0.0,))
    events: list = []
    err = _Http(429, "Rate limit exceeded: free-models-per-min.", {"Retry-After": "0.05"})
    stats, calls, _ = _engine_run(
        tmp_path, monkeypatch, lambda n: err if n == 1 else None, regulator=reg, events=events)
    assert stats["ai_outcome"]["state"] == oc.DONE            # после паузы и повтора книга вычитана полностью
    retry = [e for e in events if e.get("type") == "ai_phase" and e.get("phase") == "retry" and e.get("http_status") == 429]
    assert retry and retry[0]["rate_limit_wait"] is True and "wait_sec" in retry[0] and retry[0]["until_ts"] > 0
    waits = [e for e in events if e.get("type") == "rate_limit_wait"]
    assert waits and waits[-1]["wait_sec"] == 0                 # ожидание снято по окончании
    assert reg.rate_limit_hits == 1 and reg.min_interval >= 3.0


def test_engine_daily_limit_stops_ai_without_retries_and_marks_book_retryable(tmp_path, monkeypatch):
    reg = rc.RunRegulator(_plan(requests=1, requests_cap=1))
    events: list = []
    err = _Http(429, "Rate limit exceeded: free-models-per-day")
    stats, calls, _ = _engine_run(tmp_path, monkeypatch, lambda n: None if n <= 1 else err, regulator=reg, events=events)
    assert stats["status"] == "done" and stats["ai_degraded"] is True
    assert stats["ai_failure"] == "quota"
    out = stats["ai_outcome"]
    assert out["state"] in (oc.PARTIAL, oc.DONE_NO_AI) and out["reason"] == "quota" and out["can_retry_ai"]
    assert out["quota"]["kind"] == rc.KIND_DAILY and out["quota"]["reset_at_ts"] > time.time()
    assert len(calls) == 2                                      # ни одного пустого повтора после суточного лимита
    assert reg.exhausted and reg.exhausted["kind"] == rc.KIND_DAILY
    deg = [e for e in events if e.get("type") == "ai_degraded"][-1]
    assert deg["reason"] == "quota" and deg["code"] == "ai_degraded_quota"
    assert "Дневной лимит" in deg["message"]


def test_second_book_skips_ai_when_quota_already_exhausted(tmp_path, monkeypatch):
    reg = rc.RunRegulator(_plan(requests=1, requests_cap=1))
    reg.report_rate_limit(kind=rc.KIND_DAILY, message="per day")
    stats, calls, _ = _engine_run(tmp_path, monkeypatch, lambda n: None, regulator=reg)
    assert calls == []                                          # ни одного запроса к провайдеру
    assert stats["status"] == "done"
    assert stats["ai_outcome"]["state"] == oc.DONE_NO_AI and stats["ai_outcome"]["reason"] == "quota"
    assert stats["ai_outcome"]["can_retry_ai"]


def test_engine_credits_402_is_quota_without_retries(tmp_path, monkeypatch):
    reg = rc.RunRegulator(_plan(requests=1, requests_cap=1))
    stats, calls, _ = _engine_run(tmp_path, monkeypatch, lambda n: _Http(402, "Insufficient credits"), regulator=reg)
    assert len(calls) == 1
    assert stats["ai_outcome"]["reason"] == "quota" and stats["ai_outcome"]["quota"]["kind"] == rc.KIND_CREDITS


def test_quota_exhausted_is_server_unavailable_subclass():
    assert issubclass(core.QuotaExhausted, core.ServerUnavailable)


def test_engine_without_regulator_still_detects_daily_limit(tmp_path, monkeypatch):
    err = _Http(429, "Rate limit exceeded: free-models-per-day")
    stats, calls, _ = _engine_run(tmp_path, monkeypatch, lambda n: err)
    assert len(calls) == 1 and stats["ai_outcome"]["reason"] == "quota"


# ------------------------------------------------------------------ сервис: отложенный повтор и очередь повторов


def _service(tmp_path) -> StudioService:
    return StudioService(config_path=tmp_path / "settings.json", library_data_dir=tmp_path / "lib")


def _item(iid: str, state: str = oc.PARTIAL, **extra) -> dict:
    it = {"id": iid, "name": f"{iid}.fb2", "path": f"/x/{iid}.fb2", "ext": "FB2", "status": "done",
          "status_label": "Готово", "stage_detail": "", "encoding": "utf-8", "stats": {},
          "ai_outcome": {"state": state, "reason": "quota", "unverified": 0,
                         "can_retry_ai": state in oc.RETRYABLE_STATES}}
    it.update(extra)
    return it


def _svc_with(tmp_path, *states):
    svc = _service(tmp_path)
    items = []
    for i, st in enumerate(states):
        it = _item(f"b{i}", st)
        svc._queue.append(it)
        svc._items_by_id[it["id"]] = it
        items.append(it)
    return svc, items


def test_retry_later_schedules_timer_and_fires_retry_ai(tmp_path):
    svc, items = _svc_with(tmp_path, oc.PARTIAL, oc.DONE_NO_AI, oc.DONE)
    res = svc.retry_ai_later({"delay_sec": 3600})
    assert res["ok"] and res["ids"] == ["b0", "b1"] and res["delay_sec"] == pytest.approx(3600, abs=5)
    assert svc._retry_later and svc._retry_later["timer"].is_alive()
    with mock.patch.object(StudioService, "retry_ai", return_value={"ok": True}) as ra:
        svc._fire_retry_later()
    assert ra.call_args[0][0] == {"item_ids": ["b0", "b1"]}
    assert svc._retry_later is None


def test_retry_later_cancel_and_nothing_to_retry(tmp_path):
    svc, _ = _svc_with(tmp_path, oc.PARTIAL)
    svc.retry_ai_later({"delay_sec": 3600})
    timer = svc._retry_later["timer"]
    assert svc.cancel_retry_ai_later()["removed"] == ["b0"] and svc._retry_later is None
    timer.join(0.2)
    assert not timer.is_alive()
    none_svc, _ = _svc_with(tmp_path / "n", oc.DONE) if (tmp_path / "n").mkdir() is None else (None, None)
    assert none_svc.retry_ai_later({})["ok"] is False


def test_retry_later_default_waits_for_daily_reset(tmp_path):
    svc, _ = _svc_with(tmp_path, oc.PARTIAL)
    res = svc.retry_ai_later({})
    assert 0 < res["delay_sec"] <= 86400 + 10
    svc.cancel_retry_ai_later()


def test_retry_queue_during_quota_is_deferred_not_drained(tmp_path):
    """Повторы, поставленные в очередь, после суточного лимита уходят в отложенный повтор, а не крутятся впустую."""
    svc, items = _svc_with(tmp_path, oc.PARTIAL, oc.PARTIAL)
    svc._running = True
    svc.retry_ai({"item_ids": ["b0"]})
    assert svc._retry_queue == ["b0"]
    svc._running = False
    with mock.patch.object(StudioService, "start_processing") as sp:
        # то, что делает конец запуска при исчерпанной квоте
        with svc._retry_lock:
            queued, svc._retry_queue = list(svc._retry_queue), []
        svc._schedule_retry_later(queued, at_ts=time.time() + 3600)
    sp.assert_not_called()
    assert svc._retry_later["ids"] == ["b0"]
    svc.cancel_retry_ai_later()


# ------------------------------------------------------------------ сервис: полный запуск пачки на free-модели


def _wait_idle(svc, timeout=30.0):
    deadline = time.monotonic() + timeout
    while svc._running and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not svc._running


def test_full_run_on_free_model_is_sequential_and_quota_stops_ai_for_all_books(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FB2_STUDIO_NO_WEB", "1")
    monkeypatch.setattr(eng_mod, "_RATE_LIMIT_RETRY_DELAYS", (0.0, 0.0))
    state = {"active": 0, "max": 0}
    lock = threading.Lock()
    quota = _Http(429, "Rate limit exceeded: free-models-per-day")
    calls = []

    def create(**_kw):
        with lock:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
            calls.append(1)
            n = len(calls)
        try:
            time.sleep(0.005)
            if n > 3:
                raise quota
            return _ok_resp()
        finally:
            with lock:
                state["active"] -= 1

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        models=SimpleNamespace(list=lambda: [SimpleNamespace(id="x:free")]),
    )
    monkeypatch.setattr(eng_mod.FB2RepairEngineV2, "make_client", lambda self, *a, **k: client)

    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    svc = StudioService()
    svc.save_settings({
        "library_dir": str(lib_dir), "model": "x:free", "api_key": "k", "batch_size": 2,
        "base_url": "https://openrouter.ai/api/v1", "active_provider": "openrouter",
        "max_parallel_books": 3,   # даже явное «3» — запросы всё равно идут через общий регулятор
        "ai_concurrency": 1,
    })
    books = [_fb2(tmp_path / f"b{i}.fb2", n=10) for i in range(3)]
    added = svc.add_paths([str(b) for b in books])["added_ids"]
    events: list = []
    orig = StudioService._push_event
    monkeypatch.setattr(StudioService, "_push_event", lambda self, ev: (events.append(ev), orig(self, ev))[1])
    res = svc.start_processing({"use_ai": True, "ai_proofread": True, "proofread_mode": "full",
                                "ai_metadata": False, "ai_headings": False, "ai_ocr": False,
                                "model": "x:free", "api_key": "k", "batch_size": 2,
                                "ai_arbiter_enabled": False, "verify_review_edits": False})
    assert res["ok"]
    _wait_idle(svc)
    # _running сбрасывается чуть раньше, чем уходит run_done (между ними собирается список библиотеки).
    deadline = time.monotonic() + 10.0
    while not any(e.get("type") == "run_done" for e in list(events)) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert state["max"] == 1, "запросы разных книг не должны идти параллельно на free-тарифе при явной «1»"
    start = next(e for e in events if e.get("type") == "run_start")
    assert start["plan"]["tier"] == rc.TIER_FREE and start["plan"]["requests"] == 1
    pb = [e for e in events if e.get("type") == "parallel_books"]
    assert pb and pb[0]["ceiling"] == 3 and pb[0]["set"] == 3          # настройка пользователя — потолок
    assert all(e["effective"] <= e["ceiling"] for e in pb)
    done = next(e for e in events if e.get("type") == "run_done")
    assert done["ai_quota_exhausted"] is True and done["quota"]["kind"] == rc.KIND_DAILY
    assert "Дневной лимит" in done["quota"]["message"] and done["quota"]["reset_at_ts"] > time.time()
    outcomes = [svc._items_by_id[i].get("ai_outcome") or {} for i in added]
    assert all(o.get("can_retry_ai") and o.get("reason") == "quota" for o in outcomes)
    assert done["retry_ai_ids"] and set(done["retry_ai_ids"]) <= set(added)
    assert len(calls) <= 5, "после суточного лимита провайдера не долбим впустую"


# ------------------------------------------------------------------ подсказка «Сменить модель»


from app.core.providers import model_switch as ms  # noqa: E402

_CATALOG = [
    {"id": "google/gemma-4-31b-it:free", "name": "Gemma 31B", "input_per_1m": 0.0, "output_per_1m": 0.0,
     "context_length": 32000, "price_source": "api"},
    {"id": "meta/llama-3.3-70b:free", "name": "Llama 70B", "input_per_1m": 0.0, "output_per_1m": 0.0,
     "context_length": 128000, "price_source": "api"},
    {"id": "tiny/cheap-model", "name": "Cheap", "input_per_1m": 0.05, "output_per_1m": 0.10,
     "context_length": 4000, "price_source": "api"},       # контекст мал — не предлагаем
    {"id": "acme/small", "name": "Small", "input_per_1m": 0.10, "output_per_1m": 0.30,
     "context_length": 128000, "price_source": "api"},
    {"id": "acme/big", "name": "Big", "input_per_1m": 3.0, "output_per_1m": 15.0,
     "context_length": 200000, "price_source": "api"},
    {"id": "mystery/no-price", "name": "?", "input_per_1m": None, "output_per_1m": None, "price_source": "unknown"},
]


def test_switch_reason_thresholds():
    assert ms.detect_switch_reason({}) == ""
    assert ms.detect_switch_reason({"rate_limit_hits": 2}) == ""
    assert ms.detect_switch_reason({"rate_limit_hits": 3}) == "rate_limit"
    assert ms.detect_switch_reason({"quota_exhausted": True, "rate_limit_hits": 9}) == "quota"
    assert ms.detect_switch_reason({"unverified_paragraphs": 31, "total_paragraphs": 100}) == "invalid_responses"
    assert ms.detect_switch_reason({"unverified_paragraphs": 30, "total_paragraphs": 100}) == ""
    assert ms.detect_switch_reason({"unverified_paragraphs": 5, "total_paragraphs": 10}) == ""   # выборка мала


def test_switch_suggests_other_free_and_cheapest_paid_with_cost():
    sug = ms.suggest_model_switch(
        current_model="google/gemma-4-31b-it:free", provider_id="openrouter", catalog=_CATALOG,
        portions=100, signals={"rate_limit_hits": 5})
    assert sug["reason"] == "rate_limit"
    free, paid = sug["candidates"]
    assert free["model"] == "meta/llama-3.3-70b:free" and free["free"] and free["cost_usd"] == 0.0
    assert paid["model"] == "acme/small" and not paid["free"]
    # 100 порций * (2500*0.10 + 2500*0.30) / 1e6 = 0.1
    assert paid["cost_usd"] == pytest.approx(0.1)


def test_switch_quota_on_openrouter_does_not_offer_another_free_model():
    sug = ms.suggest_model_switch(
        current_model="google/gemma-4-31b-it:free", provider_id="openrouter", catalog=_CATALOG,
        portions=10, signals={"quota_exhausted": True})
    assert sug["reason"] == "quota" and [c["free"] for c in sug["candidates"]] == [False]
    other = ms.suggest_model_switch(
        current_model="gemini-a", provider_id="google", catalog=_CATALOG, portions=10,
        signals={"quota_exhausted": True})
    assert other["candidates"][0]["free"] is True      # у других провайдеров квота на модель


def test_switch_none_for_healthy_local_or_empty_catalog():
    ok = {"rate_limit_hits": 0}
    assert ms.suggest_model_switch(current_model="m", provider_id="openrouter", catalog=_CATALOG, signals=ok) is None
    assert ms.suggest_model_switch(current_model="m", provider_id="local", catalog=_CATALOG,
                                   signals={"rate_limit_hits": 9}) is None
    assert ms.suggest_model_switch(current_model="m", provider_id="openrouter", catalog=[],
                                   signals={"rate_limit_hits": 9}) is None
    assert ms.estimate_batch_cost({"input_per_1m": None, "output_per_1m": 1.0}, 5) is None


def test_service_switch_model_requires_known_model_and_retries(tmp_path):
    svc, items = _svc_with(tmp_path, oc.PARTIAL)
    svc._last_model_suggestion = {"candidates": [{"model": "acme/small"}], "item_ids": ["b0"]}
    bad = svc.switch_model_and_retry({"model": "evil/unknown"})
    assert bad["ok"] is False and svc._settings.get("model") != "evil/unknown"
    with mock.patch.object(StudioService, "retry_ai", return_value={"ok": True, "retried": ["b0"]}) as ra, \
            mock.patch.object(StudioService, "save_settings") as ss:
        res = svc.switch_model_and_retry({"model": "acme/small"})
    ss.assert_called_once_with({"model": "acme/small"})
    assert ra.call_args[0][0] == {"item_ids": ["b0"]} and res["ok"] and res["model"] == "acme/small"
    assert svc.switch_model_and_retry({})["ok"] is False


def test_effective_books_never_exceed_user_ceiling():
    """Итог = min(потолок пользователя, слоты регулятора); пользовательское значение превысить нельзя."""
    plan = rc.resolve_run_plan("openrouter", "x:free", books_setting=3, books_total=5)
    reg = rc.RunRegulator(plan)
    assert min(plan.books, reg.book_slots) == 3
    reg.report_rate_limit(retry_after=0.0)
    assert min(plan.books, reg.book_slots) == 1
    for _ in range(80):
        reg.report_success()
    assert min(plan.books, reg.book_slots) == 3 and reg.book_slots <= plan.books_cap
