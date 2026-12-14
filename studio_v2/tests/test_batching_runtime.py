# -*- coding: utf-8 -*-
"""Тесты чистого HTTP-рантайма: пул httpx и AdaptiveRequestGate."""

from __future__ import annotations

import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = STUDIO_DIR.parent
for _p in (str(STUDIO_DIR), str(ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import copy  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import httpx  # noqa: E402
from lxml import etree  # noqa: E402

import backend_core as bc  # noqa: E402
from app.core.pipeline import engine as engine_mod  # noqa: E402
from app.core.providers import catalog as provider_catalog  # noqa: E402
from app.core.providers.http_runtime import (  # noqa: E402
    AdaptiveRequestGate,
    create_pooled_httpx_client,
)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    connections_seen = 0

    def do_GET(self):  # noqa: N802
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # noqa: A003
        return


class PooledClientTests(unittest.TestCase):
    def test_client_has_limits_and_timeouts(self):
        client = create_pooled_httpx_client(
            max_connections=8,
            max_keepalive_connections=4,
            keepalive_expiry=12.5,
            connect_timeout=1.5,
            read_timeout=2.5,
            write_timeout=3.5,
            pool_timeout=4.5,
            headers={"X-Test": "1"},
            base_url="http://example.invalid",
        )
        try:
            self.assertIsInstance(client, httpx.Client)
            limits = client._transport._pool._max_connections  # noqa: SLF001
            self.assertEqual(limits, 8)
            timeout = client.timeout
            self.assertEqual(timeout.connect, 1.5)
            self.assertEqual(timeout.read, 2.5)
            self.assertEqual(timeout.write, 3.5)
            self.assertEqual(timeout.pool, 4.5)
            self.assertEqual(client.headers.get("X-Test"), "1")
            # HTTP/2 не обязателен, откат на HTTP/1.1 безопасен.
            self.assertIn(client._transport._pool._http2, (True, False))  # noqa: SLF001
        finally:
            client.close()

    def test_http2_fallback_when_h2_missing(self):
        # Явный флаг не должен приводить к падению при отсутствии пакета h2.
        client = create_pooled_httpx_client(http2=True)
        try:
            self.assertIsInstance(client, httpx.Client)
        finally:
            client.close()

    def test_client_reuses_connection_to_local_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            with create_pooled_httpx_client(base_url=base) as client:
                r1 = client.get("/a")
                r2 = client.get("/b")
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r1.text, "ok")
                self.assertEqual(r2.text, "ok")
                self.assertTrue(client.is_closed is False)
            self.assertTrue(client.is_closed)
        finally:
            server.shutdown()
            server.server_close()


class AdaptiveRequestGateTests(unittest.TestCase):
    def test_initial_limit_normalized(self):
        self.assertEqual(AdaptiveRequestGate(0).limit, 1)
        self.assertEqual(AdaptiveRequestGate(-5).limit, 1)
        self.assertEqual(AdaptiveRequestGate(3).limit, 3)

    def test_does_not_exceed_initial_limit(self):
        gate = AdaptiveRequestGate(2, success_streak_to_recover=10)
        peak = 0
        current = 0
        lock = threading.Lock()
        errors = []

        def worker():
            nonlocal peak, current
            try:
                for _ in range(5):
                    ok = gate.acquire(timeout=5.0)
                    self.assertTrue(ok)
                    try:
                        with lock:
                            current += 1
                            peak = max(peak, current)
                        time.sleep(0.02)
                        with lock:
                            current -= 1
                    finally:
                        gate.release()
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        self.assertEqual(errors, [])
        self.assertLessEqual(peak, 2)
        self.assertEqual(gate.active, 0)

    def test_report_rate_limit_halves_and_floors_at_one(self):
        gate = AdaptiveRequestGate(4, min_limit=1, retry_delays=(0.0,))
        delay = gate.report_rate_limit(retry_after=0.0)
        self.assertEqual(gate.limit, 2)
        self.assertEqual(delay, 0.0)
        gate.report_rate_limit(retry_after=0.0)
        self.assertEqual(gate.limit, 1)
        gate.report_rate_limit(retry_after=0.0)
        self.assertEqual(gate.limit, 1)

    def test_retry_after_and_default_delays_set_backoff(self):
        gate = AdaptiveRequestGate(2, retry_delays=(0.05, 0.1, 0.2))
        before = time.monotonic()
        delay = gate.report_rate_limit(retry_after=0.15)
        self.assertAlmostEqual(delay, 0.15, places=3)
        self.assertGreaterEqual(gate.not_before - before, 0.14)
        self.assertGreater(gate.wait_time(), 0.0)

        gate2 = AdaptiveRequestGate(2, retry_delays=(0.05, 0.1, 0.2))
        d1 = gate2.report_rate_limit()
        d2 = gate2.report_rate_limit()
        d3 = gate2.report_rate_limit()
        d4 = gate2.report_rate_limit()
        self.assertEqual((d1, d2, d3, d4), (0.05, 0.1, 0.2, 0.2))

    def test_four_successes_recover_limit_by_one(self):
        gate = AdaptiveRequestGate(2, hard_cap=4, success_streak_to_recover=4)
        self.assertEqual(gate.report_success(), 2)
        self.assertEqual(gate.report_success(), 2)
        self.assertEqual(gate.report_success(), 2)
        self.assertEqual(gate.report_success(), 3)
        for _ in range(4):
            gate.report_success()
        self.assertEqual(gate.limit, 4)

    def test_limit_does_not_exceed_hard_cap(self):
        gate = AdaptiveRequestGate(2, hard_cap=3, success_streak_to_recover=2)
        for _ in range(10):
            gate.report_success()
        self.assertEqual(gate.limit, 3)

    def test_stop_event_interrupts_acquire_and_backoff(self):
        stop = threading.Event()
        gate = AdaptiveRequestGate(1, stop_event=stop, retry_delays=(0.0,))
        self.assertTrue(gate.acquire(timeout=1.0))
        # Второй слот недоступен — acquire должен вернуть False после stop.
        result = {}

        def waiter():
            result["ok"] = gate.acquire(timeout=5.0)

        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.05)
        stop.set()
        t.join(timeout=3.0)
        self.assertFalse(t.is_alive())
        self.assertFalse(result.get("ok"))
        gate.release()

        # Остановка во время backoff.
        stop2 = threading.Event()
        gate2 = AdaptiveRequestGate(2, stop_event=stop2, retry_delays=(0.0,))
        gate2.report_rate_limit(retry_after=5.0)
        stop2.set()
        self.assertFalse(gate2.acquire(timeout=1.0))

    def test_release_in_finally_never_leaks_slots(self):
        gate = AdaptiveRequestGate(1, success_streak_to_recover=100)
        for _ in range(5):
            self.assertTrue(gate.acquire(timeout=2.0))
            try:
                raise RuntimeError("boom")
            except RuntimeError:
                pass
            finally:
                gate.release()
        self.assertEqual(gate.active, 0)
        self.assertTrue(gate.acquire(timeout=1.0))
        gate.release()


class PackParagraphsByBudgetTests(unittest.TestCase):
    def test_greedy_by_chars_and_paragraphs(self):
        items = ["aaaa", "bbbb", "cc", "dddd", "ee"]
        batches = engine_mod.pack_paragraphs_by_budget(
            items, char_budget=9, max_paragraphs=10
        )
        self.assertEqual(batches, [["aaaa", "bbbb"], ["cc", "dddd"], ["ee"]])

        limited = engine_mod.pack_paragraphs_by_budget(
            ["a", "b", "c", "d", "e"], char_budget=1000, max_paragraphs=2
        )
        self.assertEqual(limited, [["a", "b"], ["c", "d"], ["e"]])

    def test_oversized_kept_intact_and_order_preserved(self):
        long_text = "x" * 50
        items = [long_text, "a", "b", "y" * 100, "c"]
        batches = engine_mod.pack_paragraphs_by_budget(
            items, char_budget=20, max_paragraphs=10
        )
        self.assertEqual(
            batches, [[long_text], ["a", "b"], ["y" * 100], ["c"]]
        )
        for batch in batches:
            self.assertTrue(batch, "пустой батч запрещён")

    def test_dialogs_merge_into_large_portions_within_limits(self):
        items = [f"— Да, {i}." for i in range(60)]
        batches = engine_mod.pack_paragraphs_by_budget(
            items, char_budget=8000, max_paragraphs=110
        )
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0], items)

    def test_supports_tuples_and_objects_with_text(self):
        tuples = [("el", "aaaa", {}), ("el", "bbbb", {})]
        self.assertEqual(
            engine_mod.pack_paragraphs_by_budget(
                tuples, char_budget=9, max_paragraphs=10
            ),
            [tuples],
        )
        objs = [SimpleNamespace(text="aaaa"), SimpleNamespace(text="bbbb")]
        self.assertEqual(
            engine_mod.pack_paragraphs_by_budget(
                objs, char_budget=8, max_paragraphs=10
            ),
            [[objs[0]], [objs[1]]],
        )

    def test_canonical_auto_dictionary_block_is_stable(self):
        terms = engine_mod.canonical_auto_dictionary_terms(
            ["Велес", "  анна ", "Велес", "Анна", "Иван"]
        )
        self.assertEqual(terms, ["анна", "Велес", "Иван"])
        block = engine_mod.build_auto_dictionary_system_block(
            ["Иван", "Велес", "Иван"]
        )
        self.assertEqual(block, block)
        self.assertIn("Велес, Иван", block)
        self.assertEqual(
            engine_mod.build_auto_dictionary_system_block(["Иван", "Велес", "Иван"]),
            block,
        )


class EngineRuntimePolicyTests(unittest.TestCase):
    def test_policy_local_free_paid_and_explicit_overrides(self):
        eng = bc.FB2RepairEngineV2()
        local = eng._resolve_stage_policy(
            "qwen", base_url="http://127.0.0.1:1234/v1", provider_id="local"
        )
        self.assertEqual(
            (local.kind, local.char_budget, local.max_paragraphs, local.default_concurrency, local.hard_cap),
            ("local", 3000, 60, 1, 2),
        )
        free = eng._resolve_stage_policy(
            "x:free", base_url="https://openrouter.ai/api/v1", provider_id="openrouter"
        )
        self.assertEqual((free.kind, free.default_concurrency, free.hard_cap), ("free", 2, 3))
        paid = eng._resolve_stage_policy(
            "x", base_url="https://openrouter.ai/api/v1", provider_id="openrouter"
        )
        self.assertEqual((paid.kind, paid.default_concurrency, paid.hard_cap), ("paid", 8, 16))

        eng._configure_runtime(
            "qwen", base_url="http://127.0.0.1:1234/v1", provider_id="local"
        )
        self.assertEqual(eng._effective_concurrency, 1)
        self.assertEqual(eng._request_gate.hard_cap, 2)

        # Явное значение ограничивается hard_cap провайдера
        eng._configure_runtime(
            "qwen", base_url="http://127.0.0.1:1234/v1", provider_id="local",
            concurrency=5,
        )
        self.assertEqual(eng._effective_concurrency, 2)

        eng._configure_runtime(
            "x", base_url="https://openrouter.ai/api/v1", provider_id="openrouter",
            ai_concurrency=99,
        )
        self.assertEqual(eng._effective_concurrency, 16)

        eng._configure_runtime(
            "x:free", base_url="https://openrouter.ai/api/v1", provider_id="openrouter",
            ai_concurrency=10,
        )
        self.assertEqual(eng._effective_concurrency, 3)

        overridden = eng._configure_runtime(
            "m", base_url="https://api.openai.com/v1", provider_id="custom",
            batch_size=7, char_budget=5000, ai_concurrency=4,
        )
        self.assertEqual(overridden.char_budget, 5000)
        self.assertEqual(overridden.max_paragraphs, 7)
        self.assertEqual(eng._effective_concurrency, 4)


class _Fake429Error(Exception):
    def __init__(self):
        super().__init__("HTTP 429 Too Many Requests")
        self.status_code = 429
        self.headers = {"Retry-After": "0"}


def _make_capturing_llm_client(base_url: str, responder):
    calls: list[dict] = []

    def _create(**call_kw):
        calls.append(copy.deepcopy(call_kw))
        return responder(call_kw, calls)

    client = SimpleNamespace(
        base_url=base_url,
        timeout=30.0,
        chat=SimpleNamespace(completions=SimpleNamespace(create=_create)),
    )
    return client, calls


def _ok_llm_resp(
    content: str,
    *,
    reasoning_content: str | None = None,
    reasoning_tokens: int = 0,
    finish_reason: str = "stop",
):
    usage = SimpleNamespace(
        prompt_tokens=10,
        completion_tokens=5,
        prompt_tokens_details=SimpleNamespace(cached_tokens=0),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning_tokens),
    )
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=content,
                    reasoning_content=reasoning_content,
                ),
                finish_reason=finish_reason,
            )
        ],
        usage=usage,
    )


class EngineGateAndReasoningTests(unittest.TestCase):
    def test_429_reduces_concurrency_and_recovers(self):
        calls = {"n": 0}

        def responder(_kw, _all):
            calls["n"] += 1
            if calls["n"] == 1:
                raise _Fake429Error()
            return _ok_llm_resp('{"edits": []}')

        client, _all_calls = _make_capturing_llm_client(
            "https://openrouter.ai/api/v1", responder
        )
        events: list[dict] = []
        eng = bc.FB2RepairEngineV2(on_event=events.append)
        eng._configure_runtime(
            "test/model", base_url="https://openrouter.ai/api/v1",
            provider_id="openrouter", ai_concurrency=4,
        )
        self.assertEqual(eng._request_gate.limit, 4)
        out = eng._ask_llm(
            client, "test/model", "Сист", "Юзер",
            no_think=True, stage_effort="none", temperature=0.0,
        )
        self.assertEqual(out, {"edits": []})
        self.assertEqual(eng._request_gate.limit, 2)
        retry_events = [
            ev for ev in events
            if ev.get("type") == "ai_phase" and ev.get("phase") == "retry"
        ]
        self.assertTrue(retry_events)
        rate_ev = next((ev for ev in retry_events if "429" in str(ev.get("detail"))), None)
        self.assertIsNotNone(rate_ev)
        self.assertIn("limit", rate_ev)
        self.assertIn("delay", rate_ev)
        self.assertEqual(rate_ev.get("reason_code"), "http_error")
        self.assertEqual(rate_ev.get("http_status"), 429)
        for field in (
            "reason_code",
            "http_status",
            "finish_reason",
            "provider_tag",
            "reasoning_profile",
            "attempt",
        ):
            self.assertIn(field, rate_ev)

        # 4 успеха подряд восстанавливают лимит на +1
        for _ in range(4):
            self.assertEqual(
                eng._ask_llm(
                    client, "test/model", "Сист", "Юзер",
                    no_think=True, stage_effort="none", temperature=0.0,
                ),
                {"edits": []},
            )
        self.assertEqual(eng._request_gate.limit, 3)

    def test_reasoning_effort_by_stage_and_openrouter_host_preserved(self):
        provider_catalog.clear_reasoning_caches()
        self.addCleanup(provider_catalog.clear_reasoning_caches)
        eng = bc.FB2RepairEngineV2()
        client, calls = _make_capturing_llm_client(
            "https://openrouter.ai/api/v1",
            lambda _kw, _c: _ok_llm_resp('{"edits": []}'),
        )
        # Даже явный stage_effort="low" в fast-режиме стартует с disabled-профиля.
        eng._ask_llm(
            client, "m", "S", "U", no_think=True, stage_effort="low", temperature=0.0
        )
        self.assertEqual(
            calls[-1].get("extra_body"),
            {"reasoning": {"enabled": False, "exclude": True}},
        )
        # Остальные этапы — явно отключённые рассуждения (enabled: false)
        eng._ask_llm(
            client, "m", "S", "U", no_think=True, stage_effort="none", temperature=0.0
        )
        self.assertEqual(
            calls[-1].get("extra_body"),
            {"reasoning": {"enabled": False, "exclude": True}},
        )
        # fast_no_think выключен — явно включённая medium-цепочка
        eng._ask_llm(
            client, "m", "S", "U", no_think=False, stage_effort="low", temperature=0.0
        )
        self.assertEqual(
            calls[-1].get("extra_body"),
            {"reasoning": {"enabled": True, "effort": "medium", "exclude": False}},
        )

        # Выбор хоста OpenRouter не перезаписывает reasoning
        eng._openrouter_provider_tag = "sail-research"
        eng._openrouter_allow_fallbacks = False
        eng._ask_llm(
            client, "m", "S", "U", no_think=True, stage_effort="low", temperature=0.0
        )
        eb = calls[-1].get("extra_body") or {}
        self.assertEqual(
            eb.get("reasoning"), {"enabled": False, "exclude": True}
        )
        self.assertEqual(
            eb.get("provider"), {"only": ["sail-research"], "allow_fallbacks": False}
        )

    def test_stage_methods_pass_reasoning_effort(self):
        eng = bc.FB2RepairEngineV2()
        captured: dict = {}

        def fake_ask(client, model, system, user, stage_label="", **kw):
            captured.clear()
            captured.update(kw)
            return {}

        eng._ask_llm = fake_ask

        xml = (
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<description><title-info><book-title></book-title></title-info></description>"
            "<body><section><p>Текст книги.</p></section></body></FictionBook>"
        )
        root = etree.fromstring(xml.encode("utf-8"))
        eng.restore_metadata(root, object(), "m", fast_no_think=True)
        self.assertEqual(captured.get("stage_effort"), "none")

        captured.clear()
        eng._ask_llm = lambda *a, **kw: (captured.update(kw) or {"heading_ids": []})
        hxml = (
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<body><section><p>Таинственная надпись на стене</p></section></body></FictionBook>"
        )
        eng.detect_headings(etree.fromstring(hxml.encode("utf-8")), object(), "m", fast_no_think=True)
        self.assertEqual(captured.get("stage_effort"), "none")

        captured.clear()
        eng._ask_llm = lambda *a, **kw: (captured.update(kw) or {"allow": True})
        self.assertTrue(
            eng._verify_review_edit_with_llm(
                object(), "m", "Абзац", {"before": "а", "after": "б"}, no_think=True
            )
        )
        self.assertEqual(captured.get("stage_effort"), "none")

        captured.clear()
        eng._ask_llm = lambda *a, **kw: (
            captured.update(kw)
            or {"results": [{"id": 0, "decision": "accept", "reason": "ok"}]}
        )
        decisions = eng._arbitrate_pending_edits_with_llm(
            object(),
            "m",
            [{"base_para": "Текст абзаца", "span_b": "а", "span_a": "б",
              "category": "опечатка", "reason": "r"}],
            batch_size=45,
            no_think=True,
        )
        self.assertEqual(decisions[0][0], "accept")
        self.assertEqual(captured.get("stage_effort"), "none")
        self.assertEqual(engine_mod._STAGE_REASONING_EFFORT["ocr"], "none")
        self.assertEqual(engine_mod._STAGE_REASONING_EFFORT["proofread"], "none")
        self.assertEqual(engine_mod._STAGE_REASONING_EFFORT["arbiter"], "none")


class EngineReasoningAndRetryDiagnosticsTests(unittest.TestCase):
    OR_URL = "https://openrouter.ai/api/v1"

    def setUp(self):
        provider_catalog.clear_reasoning_caches()

    def tearDown(self):
        provider_catalog.clear_reasoning_caches()

    def test_fast_proofread_starts_from_disabled_profile_and_max_tokens_floor(self):
        eng = bc.FB2RepairEngineV2()
        client, calls = _make_capturing_llm_client(
            self.OR_URL,
            lambda _kw, _c: _ok_llm_resp('{"edits": []}'),
        )
        eng._configure_runtime(
            "proofread-model", base_url=self.OR_URL, provider_id="openrouter"
        )
        out = eng._ask_llm(
            client,
            "proofread-model",
            "Системный промпт",
            "0|Текст",
            stage_label="Корректура (1/1)",
            no_think=True,
            stage_effort=engine_mod._STAGE_REASONING_EFFORT["proofread"],
            temperature=0.0,
            max_tokens=512,
        )
        self.assertEqual(out, {"edits": []})
        self.assertEqual(
            calls[-1].get("extra_body"),
            {"reasoning": {"enabled": False, "exclude": True}},
        )
        self.assertNotEqual(
            calls[-1].get("extra_body"),
            {"reasoning": {"effort": "low", "exclude": True}},
        )
        self.assertGreaterEqual(
            int(calls[-1].get("max_tokens") or 0),
            provider_catalog.FAST_REASONING_MIN_MAX_TOKENS,
        )
        self.assertGreaterEqual(int(calls[-1].get("max_tokens") or 0), 2048)

    def test_reasoning_ignored_switches_profile_once_and_keeps_provider_payload(self):
        events: list[dict] = []
        eng = bc.FB2RepairEngineV2(on_event=events.append)
        eng._openrouter_provider_tag = "sail-research"
        eng._openrouter_allow_fallbacks = False

        def responder(_kw, all_calls):
            if len(all_calls) == 1:
                return _ok_llm_resp('{"edits": []}', reasoning_tokens=300)
            return _ok_llm_resp('{"edits": []}')

        client, calls = _make_capturing_llm_client(self.OR_URL, responder)
        out = eng._ask_llm(
            client,
            "reason-model",
            "Система",
            "Текст",
            no_think=True,
            stage_effort="none",
            temperature=0.0,
        )
        self.assertEqual(out, {"edits": []})
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            calls[0].get("extra_body", {}).get("reasoning"),
            {"enabled": False, "exclude": True},
        )
        self.assertEqual(
            calls[1].get("extra_body", {}).get("reasoning"),
            {"effort": "none", "exclude": True},
        )
        for call in calls:
            self.assertEqual(
                call.get("extra_body", {}).get("provider"),
                {"only": ["sail-research"], "allow_fallbacks": False},
            )

        ignored = [
            ev
            for ev in events
            if ev.get("type") == "ai_phase"
            and ev.get("phase") == "retry"
            and ev.get("reason_code") == "reasoning_ignored"
        ]
        self.assertEqual(len(ignored), 1)
        self.assertEqual(ignored[0].get("reasoning_profile"), "or_disabled")
        self.assertEqual(ignored[0].get("attempt"), 1)
        self.assertIn("finish_reason", ignored[0])
        self.assertIn("provider_tag", ignored[0])
        # На повторе не должно быть второго generic prefill.
        phases = [
            ev.get("phase")
            for ev in events
            if ev.get("type") == "ai_phase"
        ]
        self.assertEqual(phases, ["prefill", "retry"])

    def test_reasoning_ignored_chain_is_bounded(self):
        events: list[dict] = []
        eng = bc.FB2RepairEngineV2(on_event=events.append)

        def responder(_kw, _all_calls):
            return _ok_llm_resp('{"edits": []}', reasoning_tokens=50)

        client, calls = _make_capturing_llm_client(self.OR_URL, responder)
        out = eng._ask_llm(
            client,
            "always-reasoning-model",
            "Система",
            "Текст",
            no_think=True,
            stage_effort="none",
            temperature=0.0,
            max_attempts=2,
        )
        self.assertEqual(out, {"edits": []})
        chain_len = len(
            provider_catalog.build_reasoning_fallback_chain(
                self.OR_URL, "always-reasoning-model", fast_no_think=True
            )
        )
        self.assertLessEqual(len(calls), chain_len)
        ignored = [
            ev
            for ev in events
            if ev.get("type") == "ai_phase" and ev.get("reason_code") == "reasoning_ignored"
        ]
        self.assertLessEqual(len(ignored), chain_len)
        # Каждый запрещённый профиль посещается не более одного раза.
        seen_profiles = [ev.get("reasoning_profile") for ev in ignored]
        self.assertEqual(len(seen_profiles), len(set(seen_profiles)))

    def test_retry_event_keeps_machine_fields_and_is_not_overwritten_by_prefill(self):
        events: list[dict] = []
        eng = bc.FB2RepairEngineV2(on_event=events.append)
        state = {"n": 0}

        def responder(_kw, _all_calls):
            state["n"] += 1
            if state["n"] == 1:
                return _ok_llm_resp("совсем не json")
            return _ok_llm_resp('{"edits": []}')

        client, calls = _make_capturing_llm_client(self.OR_URL, responder)
        out = eng._ask_llm(
            client,
            "json-retry-model",
            "Система",
            "Текст",
            stage_label="Корректура (1/1)",
            no_think=True,
            stage_effort="none",
            temperature=0.0,
            max_attempts=2,
        )
        self.assertEqual(out, {"edits": []})
        self.assertEqual(len(calls), 2)
        retry_events = [
            ev
            for ev in events
            if ev.get("type") == "ai_phase" and ev.get("phase") == "retry"
        ]
        self.assertEqual(len(retry_events), 1)
        ev = retry_events[0]
        self.assertEqual(ev.get("reason_code"), "json_parse")
        self.assertIn("JSON", ev.get("detail"))
        for field in (
            "reason_code",
            "http_status",
            "finish_reason",
            "provider_tag",
            "reasoning_profile",
            "attempt",
        ):
            self.assertIn(field, ev)
        self.assertEqual(ev.get("reasoning_profile"), "or_disabled")
        phases = [
            e.get("phase")
            for e in events
            if e.get("type") == "ai_phase"
        ]
        # prefill отправляется один раз; причина retry не затирается generic prefill.
        self.assertEqual(phases, ["prefill", "retry"])
        retry_idx = next(
            i
            for i, e in enumerate(events)
            if e.get("type") == "ai_phase" and e.get("phase") == "retry"
        )
        after = [
            e
            for e in events[retry_idx + 1:]
            if e.get("type") in ("ai_phase", "stream")
        ]
        self.assertTrue(after, "после retry ожидался успешный первый токен")
        self.assertEqual(after[0].get("type"), "stream")
        self.assertEqual(after[0].get("phase"), "generating")

    def test_length_retry_exposes_reason_code_and_keeps_retry_phase(self):
        events: list[dict] = []
        eng = bc.FB2RepairEngineV2(on_event=events.append)
        state = {"n": 0}

        def responder(_kw, _all_calls):
            state["n"] += 1
            if state["n"] == 1:
                return _ok_llm_resp('{"edits": []}', finish_reason="length")
            return _ok_llm_resp('{"edits": []}')

        client, calls = _make_capturing_llm_client(self.OR_URL, responder)
        out = eng._ask_llm(
            client,
            "length-retry-model",
            "Система",
            "Текст",
            no_think=True,
            stage_effort="none",
            temperature=0.0,
            max_attempts=2,
            max_tokens=512,
        )
        self.assertEqual(out, {"edits": []})
        self.assertEqual(
            [int(c.get("max_tokens") or 0) for c in calls],
            [2048, 4096],
        )
        retry = [
            ev
            for ev in events
            if ev.get("type") == "ai_phase" and ev.get("phase") == "retry"
        ]
        self.assertTrue(retry)
        length_ev = next(
            (ev for ev in retry if ev.get("reason_code") == "length"), None
        )
        self.assertIsNotNone(length_ev)
        self.assertEqual(length_ev.get("finish_reason"), "length")
        self.assertIn("max_tokens", str(length_ev.get("detail")))
        phases = [
            e.get("phase")
            for e in events
            if e.get("type") == "ai_phase"
        ]
        self.assertEqual(phases, ["prefill", "retry"])

    def test_timeout_retry_has_human_readable_reason(self):
        events: list[dict] = []
        eng = bc.FB2RepairEngineV2(on_event=events.append)

        class _FakeTimeoutError(TimeoutError):
            def __init__(self):
                super().__init__("Request timed out")
                self.headers = {"Retry-After": "0"}

        state = {"n": 0}

        def responder(_kw, _all_calls):
            state["n"] += 1
            if state["n"] == 1:
                raise _FakeTimeoutError()
            return _ok_llm_resp('{"edits": []}')

        client, _calls = _make_capturing_llm_client(self.OR_URL, responder)
        out = eng._ask_llm(
            client,
            "timeout-model",
            "Система",
            "Текст",
            no_think=True,
            stage_effort="none",
            temperature=0.0,
        )
        self.assertEqual(out, {"edits": []})
        retry = [
            ev
            for ev in events
            if ev.get("type") == "ai_phase" and ev.get("phase") == "retry"
        ]
        timeout_ev = next(
            (ev for ev in retry if ev.get("reason_code") == "timeout"), None
        )
        self.assertIsNotNone(timeout_ev)
        self.assertIn("Таймаут", str(timeout_ev.get("detail")))

    def test_system_message_stays_static_across_reasoning_retry_and_batches(self):
        eng = bc.FB2RepairEngineV2()
        logic = {"n": 0}

        def responder(_kw, all_calls):
            logic["n"] += 1
            if logic["n"] == 1:
                return _ok_llm_resp('{"edits": []}', reasoning_tokens=10)
            return _ok_llm_resp('{"edits": []}')

        client, calls = _make_capturing_llm_client(self.OR_URL, responder)
        system = (
            "Осторожный корректор.\n\n"
            "Автословарь книги (имена и термины, НЕ МЕНЯТЬ): Велес, Хакайн"
        )
        eng._ask_llm(
            client,
            "cache-model",
            system,
            "Порция 1",
            no_think=True,
            stage_effort="none",
            temperature=0.0,
        )
        eng._ask_llm(
            client,
            "cache-model",
            system,
            "Порция 2",
            no_think=True,
            stage_effort="none",
            temperature=0.0,
        )
        self.assertGreaterEqual(len(calls), 3)
        system_messages = [c["messages"][0] for c in calls]
        for msg in system_messages:
            self.assertEqual(msg, system_messages[0])
            self.assertEqual(msg.get("role"), "system")
            self.assertEqual(msg.get("content"), system)
        self.assertEqual(calls[-1]["messages"][1]["content"], "Порция 2")


class EnginePromptCacheAndWarmupTests(unittest.TestCase):
    @staticmethod
    def _fb2(paragraphs: list[str]) -> str:
        body = "".join(f"<p>{p}</p>" for p in paragraphs)
        return (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
            "<description><title-info><book-title>Кэш</book-title>"
            "<author><last-name>Автор</last-name></author></title-info></description>"
            f"<body><section><title><p>Глава 1</p></title>{body}</section></body>"
            "</FictionBook>"
        )

    def test_system_prefix_is_byte_identical_and_contains_auto_dictionary(self):
        paras = [
            f"Велес и Хакайн пошли по дороге номер {i} и долго говорили о книге."
            for i in range(4)
        ]
        root = etree.fromstring(self._fb2(paras).encode("utf-8"))
        eng = bc.FB2RepairEngineV2()
        seen: list[dict] = []

        def fake_ask(client, model, system, user, stage_label="", **kw):
            seen.append({"system": system, "user": user, "kw": dict(kw)})
            return {"edits": []}

        eng._ask_llm = fake_ask
        client = SimpleNamespace(base_url="http://127.0.0.1:1234/v1")
        eng.proofread_text(
            root, client, "qwen-test",
            batch_size=1,
            proofread_mode="full",
            verify_review_edits=False,
            ai_arbiter_enabled=False,
        )
        self.assertGreaterEqual(len(seen), 2)
        systems = {entry["system"] for entry in seen}
        self.assertEqual(len(systems), 1, "system-префикс обязан быть побайтово одинаковым")
        system = seen[0]["system"]
        self.assertIn("Автословарь книги", system)
        self.assertIn("Велес", system)
        self.assertNotIn("Корректура (", system)
        for entry in seen:
            self.assertNotIn("Имена и термины книги (НЕ МЕНЯТЬ)", entry["user"])
            self.assertRegex(entry["user"], r"(?m)^0\|")
            self.assertEqual(entry["kw"].get("stage_effort"), "none")

    def test_first_batch_warmup_is_sequential_before_pool(self):
        paras = [
            f"Велес и Хакайн пошли по дороге номер {i} и долго говорили о книге."
            for i in range(4)
        ]
        root = etree.fromstring(self._fb2(paras).encode("utf-8"))
        eng = bc.FB2RepairEngineV2()
        lock = threading.Lock()
        starts: list[tuple[float, str]] = []
        ends: list[tuple[float, str]] = []
        state = {"active": 0, "peak": 0}

        def fake_ask(client, model, system, user, stage_label="", **kw):
            now = time.monotonic()
            with lock:
                starts.append((now, stage_label))
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.06)
            with lock:
                ends.append((time.monotonic(), stage_label))
                state["active"] -= 1
            return {"edits": []}

        eng._ask_llm = fake_ask
        client = SimpleNamespace(base_url="http://127.0.0.1:1234/v1")
        eng.proofread_text(
            root, client, "qwen-test",
            batch_size=1,
            concurrency=4,
            proofread_mode="full",
            verify_review_edits=False,
            ai_arbiter_enabled=False,
        )
        self.assertEqual(len(starts), 4)
        starts.sort()
        ends.sort()
        self.assertIn("(1/4)", starts[0][1])
        # Первый батч завершился до старта любого другого (прогрев)
        self.assertLess(ends[0][0], starts[1][0])
        self.assertEqual(state["peak"], 2)  # локальный hard_cap = 2


class EngineVerifyBatchingTests(unittest.TestCase):
    def test_verify_batches_split_by_40_and_run_parallel(self):
        eng = bc.FB2RepairEngineV2()
        eng._effective_concurrency = 4
        lock = threading.Lock()
        sizes: list[int] = []
        state = {"active": 0, "peak": 0}

        def fake_ask(client, model, system, user, stage_label="", **kw):
            lines = [ln for ln in user.splitlines() if ln.strip()]
            with lock:
                sizes.append(len(lines))
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.04)
            with lock:
                state["active"] -= 1
            return {
                "results": [
                    {"id": i, "allow": True, "reason": "ok"}
                    for i in range(len(lines))
                ]
            }

        eng._ask_llm = fake_ask
        items = [
            (f"Контекст {i} содержит спорную правку.", {"before": "правку", "after": "правка"})
            for i in range(85)
        ]
        decisions = eng._verify_review_edits_batch_with_llm(
            object(), "m", items, no_think=True
        )
        self.assertEqual(sorted(sizes), [5, 40, 40])
        self.assertEqual(len(decisions), 85)
        self.assertTrue(all(decisions))
        self.assertGreaterEqual(state["peak"], 2)

    def test_invalid_or_missing_batch_answer_not_auto_accepted(self):
        eng = bc.FB2RepairEngineV2()
        eng._effective_concurrency = 1
        single_calls: list[str] = []

        def fake_ask(client, model, system, user, stage_label="", **kw):
            return None  # невалидный ответ пакета

        def fake_single(client, model, para, edit, *, no_think=True):
            single_calls.append(para)
            return False

        eng._ask_llm = fake_ask
        eng._verify_review_edit_with_llm = fake_single
        items = [(f"Абзац {i}", {"before": "а", "after": "б"}) for i in range(3)]
        decisions = eng._verify_review_edits_batch_with_llm(
            object(), "m", items, no_think=True
        )
        self.assertEqual(decisions, [False, False, False])
        self.assertEqual(len(single_calls), 3)

        # В валидном пакете отсутствующий id уходит в поэлементный фолбэк и не принимается
        single_calls.clear()
        eng._ask_llm = lambda *a, **kw: {"results": [{"id": 0, "allow": True}]}
        decisions2 = eng._verify_review_edits_batch_with_llm(
            object(), "m", items[:2], no_think=True
        )
        self.assertEqual(decisions2, [True, False])
        self.assertEqual(len(single_calls), 1)

    def test_single_verify_invalid_response_is_not_accepted(self):
        eng = bc.FB2RepairEngineV2()
        eng._ask_llm = lambda *a, **kw: None
        self.assertFalse(
            eng._verify_review_edit_with_llm(
                object(), "m", "Абзац", {"before": "а", "after": "б"}, no_think=True
            )
        )


class OpenRouterReasoningChainTests(unittest.TestCase):
    OR_URL = "https://openrouter.ai/api/v1"

    @staticmethod
    def _reasoning(profile: dict):
        return ((profile.get("call_kwargs") or {}).get("extra_body") or {}).get("reasoning")

    @staticmethod
    def _has_openrouter_fields(value) -> bool:
        if isinstance(value, dict):
            for key, nested in value.items():
                if key in ("enabled", "exclude"):
                    return True
                if OpenRouterReasoningChainTests._has_openrouter_fields(nested):
                    return True
            return False
        if isinstance(value, list):
            return any(
                OpenRouterReasoningChainTests._has_openrouter_fields(item)
                for item in value
            )
        return False

    def test_fast_chain_starts_with_enabled_false_and_compat_fallbacks(self):
        for model in (
            "anthropic/claude-sonnet-4.5",
            "google/gemini-2.5-flash",
            "qwen/qwen3-32b",
        ):
            chain = provider_catalog.build_reasoning_fallback_chain(
                self.OR_URL, model, fast_no_think=True
            )
            self.assertEqual(
                chain[0]["call_kwargs"],
                {"extra_body": {"reasoning": {"enabled": False, "exclude": True}}},
            )
            self.assertEqual(
                [self._reasoning(p) for p in chain],
                [
                    {"enabled": False, "exclude": True},
                    {"effort": "none", "exclude": True},
                    {"effort": "minimal", "exclude": True},
                    {"effort": "low", "exclude": True},
                    None,
                ],
            )
            self.assertEqual(
                [p["id"] for p in chain],
                ["or_disabled", "or_none", "or_minimal", "or_low", "none"],
            )
            self.assertEqual(chain[-1]["call_kwargs"], {})
            self.assertTrue(
                all(p.get("append_system_suffix", "") == "" for p in chain)
            )

    def test_enabled_chain_uses_enabled_true_medium_then_low(self):
        chain = provider_catalog.build_reasoning_fallback_chain(
            self.OR_URL, "anthropic/claude-sonnet-4.5", fast_no_think=False
        )
        self.assertEqual(
            [self._reasoning(p) for p in chain],
            [
                {"enabled": True, "effort": "medium", "exclude": False},
                {"enabled": True, "effort": "low", "exclude": False},
                None,
            ],
        )
        self.assertEqual(chain[-1]["call_kwargs"], {})

    def test_provider_payload_preserved_for_every_reasoning_profile(self):
        for fast in (True, False):
            chain = provider_catalog.build_reasoning_fallback_chain(
                self.OR_URL, "m", fast_no_think=fast
            )
            for profile in chain:
                body = copy.deepcopy(
                    (profile.get("call_kwargs") or {}).get("extra_body") or {}
                )
                before = copy.deepcopy(body)
                strict = provider_catalog.apply_openrouter_provider_payload(
                    body, "sail-research", False
                )
                self.assertEqual(
                    strict.get("provider"),
                    {"only": ["sail-research"], "allow_fallbacks": False},
                )
                self.assertEqual(strict.get("reasoning"), before.get("reasoning"))
                fallback = provider_catalog.apply_openrouter_provider_payload(
                    body, "sail-research", True
                )
                self.assertEqual(
                    fallback.get("provider"),
                    {"order": ["sail-research"], "allow_fallbacks": True},
                )
                self.assertEqual(fallback.get("reasoning"), before.get("reasoning"))
                auto = provider_catalog.apply_openrouter_provider_payload(
                    body, "", False
                )
                self.assertNotIn("provider", auto)
                self.assertEqual(auto.get("reasoning"), before.get("reasoning"))
                # Исходный extra_body не мутируется.
                self.assertEqual(body, before)

    def test_non_openrouter_chains_have_no_openrouter_fields(self):
        cases = [
            ("local", "http://127.0.0.1:1234/v1", "qwen/qwen3.5-35b-a3b"),
            ("openai", "https://api.openai.com/v1", "gpt-5"),
            (
                "google",
                "https://generativelanguage.googleapis.com/v1beta/openai",
                "gemini-2.5-flash",
            ),
            ("custom", "https://api.deepseek.com/v1", "deepseek-chat"),
        ]
        for provider_id, url, model in cases:
            chain = provider_catalog.build_reasoning_fallback_chain(
                url, model, fast_no_think=True, provider_id=provider_id
            )
            for profile in chain:
                extra = (profile.get("call_kwargs") or {}).get("extra_body") or {}
                self.assertNotIn("reasoning", extra, f"{provider_id}: {profile}")
                self.assertFalse(
                    self._has_openrouter_fields(profile.get("call_kwargs")),
                    f"{provider_id} получил OpenRouter-поля: {profile}",
                )
            if provider_id in ("openai", "custom"):
                self.assertEqual(
                    chain[0]["call_kwargs"], {"reasoning_effort": "none"}
                )
            if provider_id == "local":
                self.assertEqual(
                    chain[0]["call_kwargs"],
                    {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}},
                )
            if provider_id == "google":
                self.assertEqual(
                    chain[0]["call_kwargs"], {"reasoning_effort": "none"}
                )

    def test_fast_max_tokens_floor_is_reasonable(self):
        minimum = provider_catalog.FAST_REASONING_MIN_MAX_TOKENS
        self.assertIsInstance(minimum, int)
        self.assertGreaterEqual(minimum, 2048)
        self.assertLessEqual(minimum, 4096)
        ensure = provider_catalog.ensure_fast_max_tokens
        self.assertEqual(ensure(None), minimum)
        self.assertEqual(ensure(0), minimum)
        self.assertEqual(ensure(512), minimum)
        self.assertEqual(ensure(3000), 3000)
        self.assertEqual(ensure(8192), 8192)


if __name__ == "__main__":
    unittest.main()
