# -*- coding: utf-8 -*-
"""Журнал расходов (этап 4): запись/чтение, обрезанная строка, бэкфилл, агрегация, изоляция core."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import usage_ledger as ul  # noqa: E402


def _ms(year, month, day, hour=0, minute=0, tz_min=0) -> int:
    tz = timezone(timedelta(minutes=tz_min))
    return int(datetime(year, month, day, hour, minute, tzinfo=tz).timestamp() * 1000)


def _ev(eid, ts, cost=0.01, book="b1", title="Книга", model="m", provider="openrouter", **kw):
    return ul.make_event(
        event_id=eid, ts_ms=ts, cost_usd=cost, book_id=book, book_title=title,
        model=model, provider=provider, tokens_in=100, tokens_out=50, tokens_cached=10, **kw,
    )


class LedgerIoTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.path = Path(self._td.name) / "usage_ledger.jsonl"
        self.ledger = ul.UsageLedger(self.path)

    def tearDown(self):
        self._td.cleanup()

    def test_append_and_read_roundtrip(self):
        self.assertTrue(self.ledger.append(_ev("a-1", 1000)))
        self.assertTrue(self.ledger.append(_ev("a-2", 2000, cost=None)))
        events = self.ledger.read_events()
        self.assertEqual([e["id"] for e in events], ["a-1", "a-2"])
        self.assertIsNone(events[1]["cost_usd"])  # неизвестный тариф — не 0
        self.assertNotIn("api_key", self.path.read_text(encoding="utf-8"))

    def test_duplicate_ids_are_skipped(self):
        self.ledger.append(_ev("same", 1000))
        self.ledger.append(_ev("same", 1000))
        self.assertEqual(len(self.ledger.read_events()), 1)

    def test_truncated_last_line_does_not_break_next_append(self):
        self.ledger.append(_ev("a-1", 1000))
        with open(self.path, "ab") as fh:
            fh.write(b'{"v":1,"kind":"usage","id":"broken","ts":')  # оборванная запись без \n
        self.ledger.append(_ev("a-2", 2000))
        ids = [e["id"] for e in self.ledger.read_events()]
        self.assertEqual(ids, ["a-1", "a-2"])

    def test_garbage_lines_skipped(self):
        self.path.write_bytes(b"not json\n\n\xff\xfe\n" + json.dumps(_ev("ok", 5)).encode() + b"\n")
        self.assertEqual([e["id"] for e in self.ledger.read_events()], ["ok"])

    def test_concurrent_appends_keep_all_lines(self):
        def work(n):
            for i in range(25):
                self.ledger.append(_ev(f"t{n}-{i}", 1000 + i))

        threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.ledger.read_events()), 100)

    def test_cache_sees_new_appends(self):
        self.ledger.append(_ev("a-1", 1000))
        self.assertEqual(len(self.ledger.read_events()), 1)
        self.ledger.append(_ev("a-2", 2000))
        self.assertEqual(len(self.ledger.read_events()), 2)

    def test_normalize_stage(self):
        self.assertEqual(ul.normalize_stage("Корректура (3/40)"), "proofread")
        self.assertEqual(ul.normalize_stage("ИИ-арбитр (1–5/9)"), "arbiter")
        self.assertEqual(ul.normalize_stage("Проверка правок (4)"), "verify")
        self.assertEqual(ul.normalize_stage("Метаданные"), "metadata")
        self.assertEqual(ul.normalize_stage(""), "other")


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.ledger = ul.UsageLedger(Path(self._td.name) / "usage_ledger.jsonl")

    def tearDown(self):
        self._td.cleanup()

    @staticmethod
    def _entries():
        return [
            {"id": "lib_1", "title": "Платная", "finished_at": 1_700_000_000.0,
             "ai_usage": {"prompt_tokens": 1000, "completion_tokens": 500, "cost_usd": 0.12,
                          "provider_id": "openrouter", "model": "x/y", "requests": 4}},
            {"id": "lib_2", "title": "Локальная", "updated_at": 1_700_100_000.0,
             "ai_usage": {"prompt_tokens": 800, "completion_tokens": 100, "cost_usd": 0.0,
                          "is_local": True, "provider_id": "local", "model": "qwen"}},
            {"id": "lib_3", "title": "Без ИИ", "ai_usage": None},
            {"id": "lib_4", "title": "Пустая", "ai_usage": {"prompt_tokens": 0, "completion_tokens": 0}},
        ]

    def test_backfill_runs_once_and_marks_estimates(self):
        entries = self._entries()
        self.assertEqual(self.ledger.ensure_backfill(entries), 2)
        self.assertEqual(self.ledger.ensure_backfill(entries), 0)  # повторно ничего не делает
        events = self.ledger.read_events()
        self.assertEqual(len(events), 2)
        paid = next(e for e in events if e["book_id"] == "lib_1")
        self.assertTrue(paid["backfilled"] and paid["estimated"])
        self.assertEqual(paid["id"], "bf1:lib_1")
        self.assertEqual(paid["ts"], 1_700_000_000_000)
        self.assertEqual(paid["source"], ul.SOURCE_OWN_KEY)
        local = next(e for e in events if e["book_id"] == "lib_2")
        self.assertEqual(local["source"], ul.SOURCE_LOCAL)
        self.assertEqual(local["cost_usd"], 0.0)

    def test_backfill_skips_books_with_live_events(self):
        self.ledger.append(_ev("live-1", 5000, book="lib_1"))
        self.assertEqual(self.ledger.ensure_backfill(self._entries()), 1)
        ids = {e["id"] for e in self.ledger.read_events()}
        self.assertNotIn("bf1:lib_1", ids)


class AggregateTests(unittest.TestCase):
    def test_day_boundaries_in_timezone(self):
        tz = 180  # UTC+3
        now = _ms(2026, 3, 10, 12, 0, tz)
        events = [
            _ev("late", _ms(2026, 3, 9, 23, 59, tz), cost=1.0),   # 9 марта (локально)
            _ev("early", _ms(2026, 3, 10, 0, 0, tz), cost=2.0),   # 10 марта (локально)
            # по UTC это 9 марта 21:30, а по локальному времени уже 10 марта
            _ev("utc_prev", _ms(2026, 3, 9, 21, 30, 0), cost=4.0),
        ]
        data = ul.aggregate(events, period="7d", tz_offset_min=tz, now_ms=now)
        by_label = {s["label"]: s["cost_usd"] for s in data["series"]}
        self.assertEqual(len(data["series"]), 7)
        self.assertEqual(by_label["2026-03-09"], 1.0)
        self.assertEqual(by_label["2026-03-10"], 6.0)
        self.assertAlmostEqual(data["total"]["cost_usd"], 7.0)

    def test_period_excludes_older_events_and_fills_empty_days(self):
        now = _ms(2026, 3, 10, 12, 0)
        events = [_ev("old", _ms(2026, 2, 1, 12, 0), cost=9.0), _ev("new", _ms(2026, 3, 8, 12, 0), cost=1.5)]
        d7 = ul.aggregate(events, period="7d", now_ms=now)
        self.assertAlmostEqual(d7["total"]["cost_usd"], 1.5)
        self.assertEqual(sum(1 for s in d7["series"] if s["cost_usd"] == 0), 6)
        dall = ul.aggregate(events, period="all", now_ms=now)
        self.assertAlmostEqual(dall["total"]["cost_usd"], 10.5)

    def test_unknown_cost_not_counted_as_zero_and_estimates_tracked(self):
        now = _ms(2026, 3, 10, 12, 0)
        events = [
            _ev("a", _ms(2026, 3, 10, 1, 0), cost=None),
            _ev("b", _ms(2026, 3, 10, 2, 0), cost=0.5, backfilled=True, estimated=True),
        ]
        data = ul.aggregate(events, period="7d", now_ms=now)
        self.assertEqual(data["total"]["unknown_cost_events"], 1)
        self.assertAlmostEqual(data["total"]["estimated_cost_usd"], 0.5)
        self.assertTrue(data["books"][0]["has_estimate"])

    def test_by_book_and_by_model_and_book_filter(self):
        now = _ms(2026, 3, 10, 12, 0)
        events = [
            _ev("1", _ms(2026, 3, 10, 1), cost=1.0, book="b1", title="Старое имя", model="m1"),
            _ev("2", _ms(2026, 3, 10, 2), cost=2.0, book="b1", title="Новое имя", model="m2"),
            _ev("3", _ms(2026, 3, 10, 3), cost=0.5, book="b2", title="Другая", model="m1"),
        ]
        data = ul.aggregate(events, period="7d", now_ms=now)
        books = {b["book_id"]: b for b in data["books"]}
        self.assertAlmostEqual(books["b1"]["cost_usd"], 3.0)
        self.assertEqual(books["b1"]["title"], "Новое имя")  # берётся последний снимок названия
        self.assertEqual(books["b1"]["tokens_in"], 200)
        models = {m["model"]: m for m in data["models"]}
        self.assertAlmostEqual(models["m1"]["cost_usd"], 1.5)
        only = ul.aggregate(events, period="7d", now_ms=now, book_id="b2")
        self.assertEqual([b["book_id"] for b in only["books"]], ["b2"])
        self.assertAlmostEqual(only["total"]["cost_usd"], 0.5)
        self.assertAlmostEqual(ul.book_cost(events, "b1")["cost_usd"], 3.0)

    def test_auto_bucket_for_long_history(self):
        now = _ms(2026, 12, 20, 12, 0)
        events = [_ev("1", _ms(2024, 1, 15, 12), cost=1.0), _ev("2", _ms(2026, 12, 19, 12), cost=1.0)]
        data = ul.aggregate(events, period="all", now_ms=now)
        self.assertEqual(data["bucket"], "month")
        self.assertAlmostEqual(sum(s["cost_usd"] for s in data["series"]), 2.0)
        short = ul.aggregate(events, period="30d", now_ms=now)
        self.assertEqual(short["bucket"], "day")
        self.assertEqual(len(short["series"]), 30)

    def test_empty_ledger(self):
        data = ul.aggregate([], period="30d", now_ms=_ms(2026, 3, 10, 12))
        self.assertEqual(data["total"]["cost_usd"], 0)
        self.assertEqual(data["books"], [])
        self.assertEqual(len(data["series"]), 30)


class EngineSinkTests(unittest.TestCase):
    def test_record_usage_emits_increments_not_totals(self):
        from app.core.pipeline import engine as bc

        got = []
        eng = bc.FB2RepairEngineV2(usage_sink=got.append)
        eng.reset_usage_tracking(
            {"input_per_1m": 1.0, "output_per_1m": 2.0, "is_local": False}, model="m", provider_id="openrouter"
        )
        eng._record_usage(1000, 500, 100, 20, stage_label="Корректура (1/2)")
        eng._record_usage(2000, 0, 0, 0, stage_label="Метаданные", api_cost_usd=0.05)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0]["tokens_in"], 1000)
        self.assertEqual(got[1]["tokens_in"], 2000)  # прирост, а не накопленный итог
        self.assertFalse(got[0]["cost_exact"])
        self.assertTrue(got[1]["cost_exact"])
        self.assertAlmostEqual(got[1]["cost_usd"], 0.05)
        self.assertEqual(got[0]["provider_id"], "openrouter")

    def test_sink_failure_does_not_break_processing(self):
        from app.core.pipeline import engine as bc

        def bad(_ev):
            raise RuntimeError("disk full")

        eng = bc.FB2RepairEngineV2(usage_sink=bad)
        eng._record_usage(10, 5)
        self.assertEqual(eng.get_usage_snapshot()["requests"], 1)


class UsageFrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fe = STUDIO_DIR / "frontend"
        cls.html = (fe / "index.html").read_text(encoding="utf-8")
        cls.main = (fe / "js" / "main.js").read_text(encoding="utf-8")
        cls.api = (fe / "js" / "api.js").read_text(encoding="utf-8")
        cls.usage = (fe / "js" / "usage.js").read_text(encoding="utf-8")
        cls.css = (fe / "css" / "library-settings.css").read_text(encoding="utf-8")
        cls.routes = (STUDIO_DIR / "app" / "server" / "routes.py").read_text(encoding="utf-8")

    def test_topbar_button_order_and_style(self):
        pos = [self.html.index(x) for x in ('id="header-ai-pill"', 'id="btn-open-usage"', 'id="btn-open-guide"', 'id="btn-open-settings"')]
        self.assertEqual(pos, sorted(pos), "порядок: модель, Расходы, Справка, Настройки")
        btn = self.html[self.html.index('id="btn-open-usage"'):][:900]
        self.assertIn("btn-secondary", btn)
        self.assertIn("<svg", btn)
        self.assertIn('title="', btn)
        self.assertNotRegex(btn.split("</button>")[0], r"\$\d")  # на кнопке нет цифр

    def test_modal_shell_and_wiring(self):
        for ident in ("modal-usage", "usage-total-value", "usage-chart", "usage-table", "usage-book-chip"):
            self.assertIn(f'id="{ident}"', self.html)
        self.assertIn('data-usage-period="7d"', self.html)
        self.assertIn('data-usage-period="all"', self.html)
        self.assertIn("modal-backdrop hidden", self.html[self.html.index('id="modal-usage"'):][:120])
        self.assertIn("initUsageUi()", self.main)
        self.assertIn("closeUsageModal();", self.main)
        self.assertIn('data-menu-action="usage"', self.main)
        self.assertIn("ledger_cost_usd", self.main)
        self.assertIn("get_usage_stats", self.api)
        self.assertIn("/api/usage/stats", self.routes)

    def test_chart_uses_only_cheap_animation_and_greys(self):
        self.assertIn("usageBarGrow", self.css)
        grow = self.css[self.css.index("@keyframes usageBarGrow"):][:200]
        self.assertIn("scaleY", grow)
        self.assertNotIn("height:", grow)
        block = self.css[self.css.index("/* --- Расходы на ИИ"):]
        import re
        colors = {c.lower() for c in re.findall(r"#[0-9A-Fa-f]{3,6}\b", block)}
        self.assertEqual(colors, set(), "новых цветов нет: только токены")

    def test_usage_module_has_no_secrets_or_paths_in_requests(self):
        self.assertNotIn("api_key", self.usage)
        self.assertNotIn("localStorage", self.usage)


class BridgeIntegrationTests(unittest.TestCase):
    def test_bridge_creates_backfill_and_serves_stats(self):
        import web_ui as wu

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            lib_dir = tdp / "library"
            from app.core import library as lib_store

            store = lib_store.LibraryStore(lib_dir)
            store.upsert_entry({
                "id": "lib_x", "source_path": str(tdp / "a.fb2"), "title": "Тест", "author": "А",
                "status": "done", "finished_at": 1_700_000_000.0, "updated_at": 1_700_000_000.0,
                "ai_usage": {"prompt_tokens": 100, "completion_tokens": 50, "cost_usd": 0.02,
                             "provider_id": "openrouter", "model": "m"},
            })
            bridge = wu.WebBridge(config_path=tdp / "settings.json", library_data_dir=lib_dir)
            self.assertTrue((tdp / "usage_ledger.jsonl").is_file())
            res = bridge.get_usage_stats({"period": "all", "tz_offset_min": 0})
            self.assertTrue(res["ok"])
            self.assertAlmostEqual(res["total"]["cost_usd"], 0.02)
            self.assertEqual(res["books"][0]["title"], "Тест")
            lib_res = bridge.get_library()
            self.assertAlmostEqual(lib_res["library"][0]["ledger_cost_usd"], 0.02)
            # Повторный запуск не дублирует бэкфилл
            wu.WebBridge(config_path=tdp / "settings.json", library_data_dir=lib_dir)
            res2 = bridge.get_usage_stats({"period": "all", "tz_offset_min": 0})
            self.assertAlmostEqual(res2["total"]["cost_usd"], 0.02)


if __name__ == "__main__":
    unittest.main()
