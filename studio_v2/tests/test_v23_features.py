# -*- coding: utf-8 -*-
"""Тесты FB2 Repair Studio 2.3: смета, ошибки API, маскирование секретов, рекомендуемые модели, несохранённые правки."""

from __future__ import annotations

import logging
import sys
import tempfile
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

import ai_providers as aip  # noqa: E402
import diagnostics as diag  # noqa: E402
import web_ui as wu  # noqa: E402

OPENROUTER_PRICE = {"input_per_1m": 0.30, "output_per_1m": 2.50, "is_local": False, "price_source": "api"}
LOCAL_PRICE = {"input_per_1m": 0.0, "output_per_1m": 0.0, "is_local": True, "price_source": "local"}
FREE_PRICE = {"input_per_1m": 0.0, "output_per_1m": 0.0, "is_local": False, "price_source": "api"}
EXPENSIVE_PRICE = {"input_per_1m": 3.0, "output_per_1m": 15.0, "is_local": False, "price_source": "api"}


def _fb2_sample() -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
        'xmlns:l="http://www.w3.org/1999/xlink">\n'
        '  <description><title-info><book-title>Тестовая книга</book-title>'
        '<author><first-name>Иван</first-name><last-name>Иванов</last-name></author>'
        '</title-info></description>\n'
        '  <body>\n'
        '    <section><title><p>Глава 1</p></title>\n'
        '      <p>Первый абзац достаточно длинного текста для проверки оценки стоимости.</p>\n'
        '      <p>Второй абзац тоже содержит текст, который будет учтён в смете книги.</p>\n'
        '    </section>\n'
        '  </body>\n'
        '</FictionBook>\n'
    )


class CostEstimateTests(unittest.TestCase):
    def test_offline_preset_is_free_without_ai(self):
        est = aip.estimate_run_cost(paragraphs=500, chars=200000, mode="offline", pricing=OPENROUTER_PRICE)
        self.assertTrue(est["free"])
        self.assertFalse(est["ai"])
        self.assertEqual(est["portions"], 0)
        self.assertIn("Бесплатно, без ИИ", est["text"])
        self.assertIn("офлайн", est["text"])

    def test_fast_mode_uses_share_of_paragraphs_and_range(self):
        est = aip.estimate_run_cost(paragraphs=1000, chars=400000, mode="fast", batch_size=25, pricing=OPENROUTER_PRICE)
        self.assertTrue(est["ai"])
        self.assertFalse(est["free"])
        self.assertGreater(est["cost_high"], est["cost_low"])
        self.assertGreaterEqual(est["paragraphs_selected"], 300)
        self.assertLessEqual(est["paragraphs_selected"], 360)
        self.assertGreater(est["portions"], 0)
        self.assertTrue(est["text"].startswith("Оценка: ~$"))
        self.assertIn("порций", est["text"])

    def test_full_mode_costs_more_than_fast(self):
        fast = aip.estimate_run_cost(paragraphs=1000, chars=400000, mode="fast", pricing=OPENROUTER_PRICE)
        full = aip.estimate_run_cost(paragraphs=1000, chars=400000, mode="full", pricing=OPENROUTER_PRICE)
        self.assertGreater(full["cost_mid"], fast["cost_mid"])
        self.assertEqual(full["paragraphs_selected"], 1000)

    def test_reasoning_enabled_increases_output_cost(self):
        no_think = aip.estimate_run_cost(paragraphs=800, chars=300000, mode="fast", fast_no_think=True, pricing=OPENROUTER_PRICE)
        think = aip.estimate_run_cost(paragraphs=800, chars=300000, mode="fast", fast_no_think=False, pricing=OPENROUTER_PRICE)
        self.assertGreater(think["cost_mid"], no_think["cost_mid"])

    def test_local_server_is_free_and_says_so(self):
        est = aip.estimate_run_cost(paragraphs=500, chars=200000, mode="full", pricing=LOCAL_PRICE)
        self.assertTrue(est["free"])
        self.assertEqual(est["cost_mid"], 0.0)
        self.assertEqual(est["text"].split(" · ")[0], "Бесплатно")
        self.assertIn("локально", est["text"])

    def test_zero_priced_remote_model_is_free_by_provider_tariff(self):
        est = aip.estimate_run_cost(paragraphs=500, chars=200000, mode="fast", pricing=FREE_PRICE)
        self.assertTrue(est["free"])
        self.assertIn("Бесплатно по тарифу провайдера", est["text"])

    def test_unknown_tariff_shows_portions_without_money(self):
        est = aip.estimate_run_cost(
            paragraphs=500, chars=200000, mode="fast",
            pricing={"input_per_1m": None, "output_per_1m": None, "is_local": False},
        )
        self.assertIn("тариф неизвестен", est["text"])
        self.assertNotIn("$", est["text"])
        self.assertGreater(est["portions"], 0)

    def test_expensive_model_gets_calm_warning(self):
        est = aip.estimate_run_cost(paragraphs=1500, chars=600000, mode="full", pricing=EXPENSIVE_PRICE)
        self.assertTrue(est["expensive"])
        self.assertIn("Выбрана дорогая модель", est["warning"])
        self.assertIn("книга выйдет примерно в $", est["warning"])
        self.assertIn("$0.01–$0.04", est["warning"])

    def test_cheap_model_has_no_warning(self):
        est = aip.estimate_run_cost(paragraphs=1000, chars=400000, mode="fast", pricing=OPENROUTER_PRICE)
        self.assertFalse(est["expensive"])
        self.assertEqual(est["warning"], "")

    def test_empty_book_is_offline_like(self):
        est = aip.estimate_run_cost(paragraphs=0, chars=0, mode="fast", pricing=OPENROUTER_PRICE)
        self.assertTrue(est["free"])
        self.assertEqual(est["portions"], 0)
        self.assertEqual(
            set(est["portions_by_stage"]),
            {"ocr", "headings", "metadata", "proofread", "verify", "arbiter"},
        )
        self.assertEqual(est["portions"], sum(est["portions_by_stage"].values()))

    def test_portions_follow_combined_char_and_paragraph_formula(self):
        by_chars = aip.estimate_run_cost(
            paragraphs=100,
            chars=50000,
            mode="full",
            char_budget=1000,
            max_paragraphs=30,
            pricing=OPENROUTER_PRICE,
        )
        # max(ceil(50000/1000)=50, ceil(100/30)=4) = 50
        self.assertEqual(by_chars["portions_by_stage"]["proofread"], 50)

        by_paras = aip.estimate_run_cost(
            paragraphs=100,
            chars=50000,
            mode="full",
            char_budget=10000,
            max_paragraphs=10,
            pricing=OPENROUTER_PRICE,
        )
        # max(ceil(50000/10000)=5, ceil(100/10)=10) = 10
        self.assertEqual(by_paras["portions_by_stage"]["proofread"], 10)

    def test_portions_by_stage_present_consistent_and_packet_sizes(self):
        est = aip.estimate_run_cost(paragraphs=500, chars=200000, mode="full", pricing=OPENROUTER_PRICE)
        stages = est["portions_by_stage"]
        self.assertEqual(
            set(stages),
            {"ocr", "headings", "metadata", "proofread", "verify", "arbiter"},
        )
        self.assertEqual(est["portions"], sum(stages.values()))
        self.assertGreaterEqual(stages["proofread"], 1)
        self.assertIn(stages["metadata"], (0, 1))

        explicit = aip.estimate_run_cost(
            paragraphs=500,
            chars=200000,
            mode="full",
            pricing=OPENROUTER_PRICE,
            ocr_pairs=160,
            heading_candidates=161,
            metadata_items=0,
            verify_paragraphs=81,
            arbiter_paragraphs=91,
        )
        ex = explicit["portions_by_stage"]
        self.assertEqual(ex["ocr"], 2)       # 80 пар на запрос
        self.assertEqual(ex["headings"], 3)  # 80 кандидатов на запрос
        self.assertEqual(ex["metadata"], 0)
        self.assertEqual(ex["verify"], 3)    # 40 абзацев на запрос
        self.assertEqual(ex["arbiter"], 3)   # 45 абзацев на запрос
        self.assertEqual(explicit["portions"], sum(ex.values()))

    def test_calculate_cost_uses_exact_cache_rate_or_fallback(self):
        pricing = {
            "input_per_1m": 1.0,
            "output_per_1m": 2.0,
            "is_local": False,
            "cache_read_per_1m": 0.25,
        }
        # 600k * $1 + 400k * $0.25 = $0.70
        self.assertAlmostEqual(
            aip.calculate_cost_usd(1_000_000, 0, pricing, cached_tokens=400_000),
            0.70,
            places=6,
        )
        fallback = {"input_per_1m": 1.0, "output_per_1m": 2.0, "is_local": False}
        # 600k * $1 + 400k * $0.1 (10% fallback) = $0.64
        self.assertAlmostEqual(
            aip.calculate_cost_usd(1_000_000, 0, fallback, cached_tokens=400_000),
            0.64,
            places=6,
        )


class ProviderPerformancePolicyTests(unittest.TestCase):
    def test_local_policy_for_local_providers_and_urls(self):
        policies = [
            aip.resolve_provider_performance_policy("local"),
            aip.resolve_provider_performance_policy("local", "qwen3-8b", base_url="http://127.0.0.1:1234/v1"),
            aip.resolve_provider_performance_policy("custom", "qwen3-8b", base_url="http://localhost:11434/v1"),
            aip.resolve_provider_performance_policy("custom", "qwen3-8b", base_url="http://192.168.1.10:1234/v1"),
            aip.resolve_provider_performance_policy("custom", "qwen3-8b", base_url="http://10.0.0.2:1234/v1"),
            aip.resolve_provider_performance_policy("custom", "qwen3-8b", base_url="http://172.20.1.2:1234/v1"),
            aip.resolve_provider_performance_policy("custom", "qwen3-8b", base_url="http://box.local:8080/v1"),
            aip.resolve_provider_performance_policy("ollama", "llama3"),
        ]
        for p in policies:
            self.assertEqual(
                (p.kind, p.char_budget, p.max_paragraphs, p.default_concurrency, p.hard_cap),
                ("local", 3000, 60, 1, 2),
            )

    def test_free_model_policy(self):
        policies = [
            aip.resolve_provider_performance_policy("openrouter", "qwen/qwen4-35b-a3b:free"),
            aip.resolve_provider_performance_policy("openrouter", "some/model", is_free=True),
        ]
        for p in policies:
            self.assertEqual(
                (p.kind, p.char_budget, p.max_paragraphs, p.default_concurrency, p.hard_cap),
                ("free", 8000, 110, 2, 3),
            )

    def test_paid_cloud_policy(self):
        policies = [
            aip.resolve_provider_performance_policy("openrouter", "deepseek/deepseek-chat"),
            aip.resolve_provider_performance_policy("google", "gemini-2.5-flash"),
            aip.resolve_provider_performance_policy("custom", "my-model", base_url="https://api.example.com/v1"),
            aip.resolve_provider_performance_policy(),
            aip.resolve_provider_performance_policy("unknown", "some-model"),
        ]
        for p in policies:
            self.assertEqual(
                (p.kind, p.char_budget, p.max_paragraphs, p.default_concurrency, p.hard_cap),
                ("paid", 8000, 110, 8, 16),
            )

    def test_custom_limits_override_but_respect_hard_cap(self):
        local = aip.resolve_provider_performance_policy(
            "local",
            "qwen",
            custom_concurrency=10,
            custom_char_budget=5000,
            custom_max_paragraphs=75,
        )
        self.assertEqual(local.default_concurrency, 2)  # hard_cap локального
        self.assertEqual(local.char_budget, 5000)
        self.assertEqual(local.max_paragraphs, 75)

        paid_low = aip.resolve_provider_performance_policy("openrouter", "x", custom_concurrency=3)
        self.assertEqual(paid_low.default_concurrency, 3)
        paid_high = aip.resolve_provider_performance_policy("openrouter", "x", custom_concurrency=99)
        self.assertEqual(paid_high.default_concurrency, 16)  # hard_cap платного

        free_high = aip.resolve_provider_performance_policy("openrouter", "x:free", custom_concurrency=10)
        self.assertEqual(free_high.default_concurrency, 3)  # hard_cap free

        tiny = aip.resolve_provider_performance_policy(
            "openrouter", "x", custom_char_budget=10, custom_max_paragraphs=0
        )
        self.assertGreaterEqual(tiny.char_budget, 200)
        self.assertGreaterEqual(tiny.max_paragraphs, 1)


class UserErrorMapperTests(unittest.TestCase):
    def _status_exc(self, code: int, msg: str = "error"):
        exc = Exception(msg)
        exc.status_code = code
        return exc

    def test_auth_401_and_403(self):
        for code in (401, 403):
            info = diag.classify_user_error(self._status_exc(code, "HTTP 401: invalid key"))
            self.assertEqual(info["kind"], "auth")
            self.assertEqual(
                info["message"],
                "Неверный API-ключ или нет доступа к модели. Проверьте ключ в Настройках → Подключение.",
            )

    def test_payment_402(self):
        info = diag.classify_user_error(self._status_exc(402, "Payment required"))
        self.assertEqual(info["kind"], "payment")
        self.assertIn("недостаточно средств", info["message"])

    def test_not_found_404(self):
        info = diag.classify_user_error(self._status_exc(404))
        self.assertEqual(info["kind"], "not_found")
        self.assertIn("Обновите список моделей", info["message"])

    def test_rate_limit_429(self):
        info = diag.classify_user_error(self._status_exc(429, "Too many requests"))
        self.assertEqual(info["kind"], "rate_limit")
        self.assertIn("Снизьте параллельность до 1", info["message"])

    def test_timeout_and_connection_errors(self):
        self.assertEqual(diag.classify_user_error(TimeoutError("timed out"))["kind"], "timeout")
        conn = ConnectionError("Connection refused")
        info = diag.classify_user_error(conn)
        self.assertEqual(info["kind"], "timeout")
        self.assertIn("Сервер ИИ не отвечает", info["message"])

    def test_safety_refusal(self):
        info = diag.classify_user_error(ValueError("finish_reason=content_filter: blocked by safety"))
        self.assertEqual(info["kind"], "safety")
        self.assertIn("фильтра контента", info["message"])

    def test_unknown_error_keeps_technical_detail_masked(self):
        info = diag.classify_user_error(RuntimeError("boom sk-or-v1-abcdefSECRETVALUE123"))
        self.assertEqual(info["kind"], "unknown")
        self.assertNotIn("SECRETVALUE123", info["tech"])
        self.assertIn("RuntimeError", info["tech"])

    def test_http_status_from_text(self):
        info = diag.classify_user_error("HTTP 429: rate limit exceeded")
        self.assertEqual(info["kind"], "rate_limit")


class MaskingTests(unittest.TestCase):
    def setUp(self):
        diag.forget_secrets()

    def tearDown(self):
        diag.forget_secrets()

    def test_masks_bearer_openrouter_gemini_and_query_keys(self):
        raw = (
            "Authorization: Bearer sk-or-v1-0123456789abcdef "
            "key sk-proj-ABCDEFGHIJKLMNOP "
            "url https://x.test/v1beta/models?key=AIzaSyA1234567890abcdefghijk&alt=json "
            "api_key=\"my-secret-token-value\""
        )
        out = diag.mask_secrets(raw)
        self.assertNotIn("0123456789abcdef", out)
        self.assertNotIn("ABCDEFGHIJKLMNOP", out)
        self.assertNotIn("AIzaSyA1234567890", out)
        self.assertNotIn("my-secret-token-value", out)
        self.assertIn("alt=json", out)

    def test_registered_secret_is_masked_even_in_unknown_format(self):
        diag.register_secret("PLAINKEY-987654321")
        self.assertEqual(diag.mask_secrets("ошибка у PLAINKEY-987654321 тут"), "ошибка у *** тут")

    def test_log_file_never_contains_keys_and_rotates(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "logs"
            diag.remove_file_logging()
            log_path = diag.setup_file_logging(logs_dir)
            try:
                logger = logging.getLogger(diag.LOGGER_NAME)
                logger.info("Запрос с Bearer sk-or-v1-LEAKEDKEY0000 и ключом AIzaSyLEAKEDGEMINIKEY0000000")
                try:
                    raise RuntimeError("упал с sk-or-v1-LEAKEDKEY0000")
                except RuntimeError:
                    logger.error("Ошибка обработки", exc_info=True)
                for h in logger.handlers:
                    h.flush()
                text = log_path.read_text(encoding="utf-8")
                self.assertIn("Запрос с Bearer", text)
                self.assertNotIn("LEAKEDKEY0000", text)
                self.assertNotIn("LEAKEDGEMINIKEY", text)
                handler = next(h for h in logger.handlers if getattr(h, "_fb2_diag", False))
                self.assertEqual(handler.maxBytes, 2 * 1024 * 1024)
                self.assertEqual(handler.backupCount, 3)
            finally:
                diag.remove_file_logging()

    def test_setup_file_logging_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            diag.remove_file_logging()
            try:
                diag.setup_file_logging(Path(tmp))
                diag.setup_file_logging(Path(tmp))
                count = sum(1 for h in logging.getLogger(diag.LOGGER_NAME).handlers if getattr(h, "_fb2_diag", False))
                self.assertEqual(count, 1)
            finally:
                diag.remove_file_logging()

    def test_system_info_has_no_keys_or_file_names(self):
        text = diag.build_system_info(
            app_version="2.3.0", provider_label="OpenRouter", model="qwen/qwen4-35b-a3b", frozen=True
        )
        self.assertIn("FB2 Repair Studio 2.3.0", text)
        self.assertIn("OpenRouter", text)
        self.assertIn("qwen/qwen4-35b-a3b", text)
        self.assertNotIn("sk-", text)
        self.assertNotIn(".fb2", text)


class RecommendedModelsTests(unittest.TestCase):
    def _catalog(self, *ids: str) -> list[dict]:
        return [{"id": mid, "name": mid} for mid in ids]

    def _rec(self, items: list[dict]) -> dict[str, str]:
        return {it["id"]: it["rec_key"] for it in items if it.get("rec_key")}

    def test_exact_ids_are_marked_in_order(self):
        items = aip.annotate_recommended(
            self._catalog("anthropic/claude-haiku-5.5", "qwen/qwen4-35b-a3b", "meta/muse-ember-1.1", "x/other"),
            "openrouter",
        )
        rec = self._rec(items)
        self.assertEqual(rec["qwen/qwen4-35b-a3b"], "economy")
        self.assertEqual(rec["anthropic/claude-haiku-5.5"], "style")
        self.assertEqual(rec["meta/muse-ember-1.1"], "quality")
        self.assertNotIn("x/other", rec)
        qwen = next(it for it in items if it["id"] == "qwen/qwen4-35b-a3b")
        self.assertEqual(qwen["rec_label"], "Экономная · ~$0.01/книга")

    def test_missing_models_are_skipped_without_errors(self):
        items = aip.annotate_recommended(self._catalog("anthropic/claude-haiku-5.5"), "openrouter")
        self.assertEqual(self._rec(items), {"anthropic/claude-haiku-5.5": "style"})

    def test_snapshot_prefix_fallback_for_deepseek(self):
        items = aip.annotate_recommended(self._catalog("deepseek/deepseek-v4.1-flash-1120"), "openrouter")
        self.assertEqual(self._rec(items), {"deepseek/deepseek-v4.1-flash-1120": "universal"})

    def test_exact_deepseek_beats_fallback_and_is_not_duplicated(self):
        items = aip.annotate_recommended(
            self._catalog("deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash-1017"),
            "openrouter",
        )
        rec = self._rec(items)
        self.assertEqual(rec, {"deepseek/deepseek-v4.1-flash-1017": "universal"})

    def test_free_variant_is_not_preferred_over_paid(self):
        items = aip.annotate_recommended(
            self._catalog("qwen/qwen4-35b-a3b:free", "qwen/qwen4-35b-a3b-paid:latest"),
            "openrouter",
        )
        rec = self._rec(items)
        self.assertNotIn("qwen/qwen4-35b-a3b:free", rec)

    def test_other_providers_get_no_recommendations(self):
        items = aip.annotate_recommended(self._catalog("anthropic/claude-haiku-5.5"), "google")
        self.assertEqual(self._rec(items), {})

    def test_annotation_is_idempotent(self):
        once = aip.annotate_recommended(self._catalog("meta/muse-ember-1.1"), "openrouter")
        twice = aip.annotate_recommended(once, "openrouter")
        self.assertEqual(self._rec(once), self._rec(twice))

    def test_descriptions_match_spec(self):
        defs = {d["id"]: d["description"] for d in aip.list_provider_defs()}
        self.assertEqual(defs["local"], "LM Studio, Ollama, Atomic Chat на вашем ПК")
        self.assertEqual(defs["openrouter"], "Единый ключ для Qwen, DeepSeek, Claude и др.")
        self.assertEqual(defs["google"], "Прямой API Google AI Studio")
        self.assertEqual(defs["custom"], "Любой OpenAI-совместимый сервер")


class BridgeFeatureTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.bridge = wu.WebBridge(config_path=self.tmp / "settings.json", library_data_dir=self.tmp / "lib")
        self.src = self.tmp / "book.fb2"
        self.src.write_text(_fb2_sample(), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_cost_estimate_without_book_and_offline(self):
        res = self.bridge.get_cost_estimate({"use_ai": False})
        self.assertTrue(res["ok"])
        self.assertIn("Бесплатно, без ИИ", res["text"])

    def test_cost_estimate_for_local_provider_with_book(self):
        self.bridge.save_settings({"model": "qwen3-local-test"})
        self.bridge.add_paths([str(self.src)])
        res = self.bridge.get_cost_estimate({"use_ai": True, "ai_proofread": True, "proofread_mode": "smart"})
        self.assertTrue(res["ok"])
        self.assertTrue(res["has_book"])
        self.assertIn("локально", res["text"])
        self.assertGreater(res["portions"], 0)

    def test_unsaved_flag_after_edit_and_cleared_after_save(self):
        add = self.bridge.add_paths([str(self.src)])
        item_id = add["active_id"]
        self.assertFalse(add["preview"]["unsaved"])
        res = self.bridge.edit_paragraph(item_id, 0, "Правка вручную для проверки флага.")
        self.assertTrue(res["ok"])
        self.assertTrue(self.bridge.select_item(item_id)["unsaved"])
        save = self.bridge.save_item_edits(item_id, None, "sidecar")
        self.assertTrue(save["ok"])
        self.assertFalse(save["preview"]["unsaved"])
        self.assertFalse(self.bridge.select_item(item_id)["unsaved"])

    def test_save_with_empty_editor_xml_keeps_book_edits(self):
        add = self.bridge.add_paths([str(self.src)])
        item_id = add["active_id"]
        edit = self.bridge.edit_paragraph(item_id, 0, "Правка, которой нет в скрытом редакторе XML.")
        self.assertTrue(edit["ok"])
        save = self.bridge.save_item_edits(item_id, "", "sidecar")
        self.assertTrue(save["ok"], save.get("message"))
        self.assertIn("Правка, которой нет", Path(save["path"]).read_text(encoding="utf-8"))
        self.assertFalse(save["preview"]["unsaved"])
        save_ws = self.bridge.save_item_edits(item_id, "   \n  ", "sidecar")
        self.assertTrue(save_ws["ok"], save_ws.get("message"))

    def test_invalid_xml_save_does_not_corrupt_item(self):
        add = self.bridge.add_paths([str(self.src)])
        item_id = add["active_id"]
        before_xml = self.bridge.select_item(item_id)["editor_xml"]
        bad = self.bridge.save_item_edits(item_id, "<broken", "sidecar")
        self.assertFalse(bad["ok"])
        self.assertEqual(self.bridge.select_item(item_id)["editor_xml"], before_xml)
        ok = self.bridge.save_item_edits(item_id, None, "sidecar")
        self.assertTrue(ok["ok"], ok.get("message"))
        self.assertTrue(Path(ok["path"]).is_file())

    def test_live_edit_xml_rejects_empty(self):
        add = self.bridge.add_paths([str(self.src)])
        item_id = add["active_id"]
        before_xml = self.bridge.select_item(item_id)["editor_xml"]
        res = self.bridge.live_edit_xml(item_id, "")
        self.assertFalse(res["ok"])
        self.assertEqual(self.bridge.select_item(item_id)["editor_xml"], before_xml)

    def test_frontend_save_and_footer_contract(self):
        assets = STUDIO_DIR / "frontend"
        js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((assets / "js").glob("*.js")))
        html = (assets / "index.html").read_text(encoding="utf-8")
        css = "\n".join(p.read_text(encoding="utf-8") for p in sorted((assets / "css").glob("*.css")))
        self.assertIn("save_item_edits(idNow, null, state.saveMode)", js)
        self.assertIn("xmlUserEdited", js)
        self.assertIn("sidebar-run-actions", html)
        self.assertIn(".sidebar-footer", css)
        self.assertIn("flex-direction: column", css)

    def test_open_external_url_allows_only_known_https_hosts(self):
        self.assertFalse(self.bridge.open_external_url("http://openrouter.ai/keys")["ok"])
        self.assertFalse(self.bridge.open_external_url("https://evil.example.com/keys")["ok"])
        self.assertFalse(self.bridge.open_external_url("javascript:alert(1)")["ok"])

    def test_system_info_contains_no_api_key(self):
        self.bridge.save_settings({"api_key": "sk-or-v1-SHOULDNOTLEAK123456"})
        text = self.bridge.get_system_info()["text"]
        self.assertNotIn("SHOULDNOTLEAK", text)
        self.assertIn("Провайдер ИИ", text)


if __name__ == "__main__":
    unittest.main()
