# -*- coding: utf-8 -*-
"""Тесты доработок v2.4: автословарь, честный Resume, хосты OpenRouter, синхронизация статусов и смета очереди."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ai_providers as aip  # noqa: E402
import backend_core as bc  # noqa: E402
import proofread_guard as pg  # noqa: E402
import web_ui as wu  # noqa: E402
from app.core.pipeline import checkpoints as cp  # noqa: E402
from app.core.providers import openrouter_endpoints as ope  # noqa: E402
from test_studio_v2 import _MockLLMServer  # noqa: E402


def _simple_fb2(title: str = "Книга", paragraphs: list[str] | None = None) -> str:
    paras = paragraphs or [
        "Первый обычный абзац книги с достаточным количеством слов.",
        "Второй обычный абзац книги с достаточным количеством слов.",
    ]
    body = "".join(f"<p>{p}</p>" for p in paras)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
        f"  <description><title-info><book-title>{title}</book-title>"
        "<author><last-name>Автор</last-name></author></title-info></description>\n"
        f"  <body><section><title><p>Глава 1</p></title>{body}</section></body>\n"
        "</FictionBook>\n"
    )


class AutoDictionaryV24Tests(unittest.TestCase):
    def test_case_forms_collapse_to_single_canonical_name(self):
        paragraphs = [
            "Гарри посмотрел на Хагрида и улыбнулся, а Хагрид кивнул в ответ.",
            "Затем Хагриду пришлось объяснять всё заново.",
            "Хагридом он восхищался с самого детства.",
            "Рядом стоял Рон, и Рона это тоже удивило.",
            "Потом Рону пришлось бежать по коридору.",
            "Малфой усмехнулся, а Малфоя никто не поддержал.",
            "Филч открыл дверь, и Филча никто не ждал.",
            "Дурсль вышел из дома, а Дурслей он не любил.",
        ]
        _protected, names = pg.extract_book_proper_nouns(paragraphs)
        low = [n.lower() for n in names]
        self.assertIn("хагрид", low)
        self.assertIn("рон", low)
        self.assertIn("малфой", low)
        self.assertIn("филч", low)
        self.assertIn("дурсль", low)
        for case_form in ("хагрида", "хагриду", "хагридом", "рона", "рону", "малфоя", "филча", "дурслей"):
            self.assertNotIn(case_form, low, f"падежный дубль не должен попадать в автословарь: {case_form}")
        self.assertEqual(low.count("хагрид"), 1)

    def test_sentence_start_and_common_words_are_filtered(self):
        paragraphs = [
            "Большой дом стоял на холме. Он был большой и старый.",
            "Профессор вошёл в зал. Профессор начал лекцию.",
            "Шляпа лежала на столе. На столе лежала шляпа.",
            "Он подошёл к окну и увидел Большой зал и Шляпу на столе.",
        ]
        _protected, names = pg.extract_book_proper_nouns(paragraphs)
        low = {n.lower() for n in names}
        self.assertNotIn("большой", low)
        self.assertNotIn("профессор", low)
        self.assertNotIn("шляпа", low)

    def test_rare_ocr_typo_is_dropped_when_close_to_frequent_name(self):
        paragraphs = [
            "Утром Вернон вышел из дома и сел в машину.",
            "За завтраком Вернон читал газету.",
            "Потом Вернон отправился на работу.",
            "Вечером Вернон вернулся домой довольно поздно.",
            "Ночью Вернон долго не мог уснуть.",
            "На следующий день Вернон снова был недоволен.",
            "Встретив Верной у ворот, он удивился.",
        ]
        protected, names = pg.extract_book_proper_nouns(paragraphs)
        low = [n.lower() for n in names]
        self.assertIn("вернон", low)
        self.assertNotIn("верной", low)
        self.assertNotIn("верной", {x.lower() for x in protected})

    def test_manually_excluded_auto_term_is_removed_from_prompt_and_guard(self):
        paragraphs = [
            "Гарри посмотрел на Хагрида и улыбнулся, а Хагрид кивнул.",
            "Рядом стоял Рон, и Рона это тоже удивило.",
            "Хагриду пришлось объяснять всё заново.",
        ]
        protected, names = pg.extract_book_proper_nouns(paragraphs)
        self.assertIn("Хагрид", names)
        self.assertIn("хагрид", {x.lower() for x in protected})
        protected2, names2 = pg.apply_excluded_auto_terms(protected, names, ["Хагрид"])
        self.assertNotIn("Хагрид", names2)
        self.assertNotIn("хагрид", {x.lower() for x in protected2})
        self.assertIn("Рон", names2)


class OpenRouterProviderV24Tests(unittest.TestCase):
    def test_normalize_endpoints_converts_prices_to_per_million_and_sorts(self):
        payload = {
            "data": {
                "endpoints": [
                    {
                        "provider_name": "Expensive",
                        "tag": "expensive",
                        "pricing": {"prompt": "0.00001", "completion": "0.00005", "input_cache_read": "0.000002"},
                    },
                    {
                        "provider_name": "Cheap",
                        "tag": "cheap",
                        "pricing": {"prompt": "0.0000002", "completion": "0.000002"},
                    },
                    {
                        "provider_name": "Free Host",
                        "tag": "free-host",
                        "pricing": {"prompt": "0", "completion": "0"},
                    },
                ]
            }
        }
        endpoints = ope.normalize_endpoints_payload(payload)
        self.assertEqual([e["tag"] for e in endpoints], ["free-host", "cheap", "expensive"])
        cheap = endpoints[1]
        self.assertAlmostEqual(cheap["pricing"]["prompt_per_1m"], 0.2)
        self.assertAlmostEqual(cheap["pricing"]["completion_per_1m"], 2.0)
        self.assertIsNone(cheap["pricing"]["cache_read_per_1m"])
        expensive = endpoints[2]
        self.assertAlmostEqual(expensive["pricing"]["prompt_per_1m"], 10.0)
        self.assertAlmostEqual(expensive["pricing"]["completion_per_1m"], 50.0)
        self.assertAlmostEqual(expensive["pricing"]["cache_read_per_1m"], 2.0)
        self.assertTrue(endpoints[0]["is_free"])

    def test_fetch_falls_back_without_suffix_and_filters_free_endpoints(self):
        ope.clear_openrouter_endpoints_cache()
        payload_with_free = {
            "data": {
                "endpoints": [
                    {"provider_name": "Paid", "tag": "paid", "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
                    {"provider_name": "Free", "tag": "free", "pricing": {"prompt": "0", "completion": "0"}},
                ]
            }
        }
        calls: list[str] = []

        def fake_get(url, headers=None, timeout=15.0):
            calls.append(url)
            if url.endswith("/endpoints") and "/models/google/gemini:free/endpoints" in url:
                raise aip.ProviderHTTPError(404, "not found")
            return payload_with_free

        with mock.patch.object(ope, "_http_get_json", side_effect=fake_get):
            res = ope.fetch_openrouter_endpoints("google/gemini:free", force_refresh=True)
        self.assertEqual(len(calls), 2)
        self.assertIn("/models/google/gemini:free/endpoints", calls[0])
        self.assertTrue(calls[1].endswith("/models/google/gemini/endpoints"))
        self.assertEqual([e["tag"] for e in res["endpoints"]], ["free"])
        self.assertFalse(res["cached"])
        ope.clear_openrouter_endpoints_cache()

    def test_provider_payload_three_routing_modes(self):
        self.assertIsNone(aip.build_openrouter_provider_payload("", False))
        self.assertEqual(
            aip.build_openrouter_provider_payload("sail-research", False),
            {"only": ["sail-research"], "allow_fallbacks": False},
        )
        self.assertEqual(
            aip.build_openrouter_provider_payload("sail-research", True),
            {"order": ["sail-research"], "allow_fallbacks": True},
        )
        base = {"model": "x/y", "extra_body": {"reasoning": {"effort": "none"}}}
        auto = aip.apply_openrouter_provider_payload(base, "", False)
        self.assertNotIn("provider", auto)
        self.assertIn("reasoning", auto["extra_body"])
        strict = aip.apply_openrouter_provider_payload(base, "sail-research", False)
        self.assertEqual(strict["provider"], {"only": ["sail-research"], "allow_fallbacks": False})

    def test_resolve_pricing_uses_selected_provider_tariff_and_falls_back(self):
        endpoints_payload = {
            "model": "author/model",
            "endpoints": [
                {
                    "tag": "sail-research",
                    "provider_name": "Sail Research",
                    "pricing": {
                        "prompt_per_1m": 0.026,
                        "completion_per_1m": 0.26,
                        "cache_read_per_1m": 0.0013,
                    },
                }
            ],
        }
        with mock.patch.object(ope, "fetch_openrouter_endpoints", return_value=endpoints_payload):
            pricing = aip.resolve_openrouter_model_pricing(
                "author/model",
                "sail-research",
                fallback_pricing={"input_per_1m": 1.0, "output_per_1m": 2.0, "price_source": "api"},
            )
        self.assertEqual(pricing["price_source"], "openrouter_endpoint")
        self.assertAlmostEqual(pricing["input_per_1m"], 0.026)
        self.assertAlmostEqual(pricing["output_per_1m"], 0.26)
        self.assertAlmostEqual(pricing["cache_read_per_1m"], 0.0013)

        fallback = {"input_per_1m": 1.0, "output_per_1m": 2.0, "price_source": "api"}
        with mock.patch.object(ope, "fetch_openrouter_endpoints", side_effect=RuntimeError("offline")):
            pricing_fb = aip.resolve_openrouter_model_pricing(
                "author/model", "sail-research", fallback_pricing=fallback
            )
        self.assertEqual(pricing_fb["price_source"], "api")
        self.assertEqual(pricing_fb["input_per_1m"], 1.0)


class ResumeV24Tests(unittest.TestCase):
    _PRELIM_METHODS = (
        "extract_binaries",
        "deterministic_pass",
        "fix_typography_pass",
        "restore_metadata",
        "detect_headings",
        "merge_ocr_pairs",
    )

    def _resume_fb2(self) -> str:
        paras = []
        for idx in range(40):
            if idx in (5, 15, 25, 35):
                paras.append(f"<p>Здесь автор написал что бы помочь номер {idx} и продолжил рассказ.</p>")
            elif idx == 2:
                paras.append("<p>Текст  с двойным пробелом для офлайн-правки.</p>")
            else:
                paras.append(f"<p>Спокойный чистый абзац номер {idx}, в котором всё расставлено верно.</p>")
        return (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Resume тест</book-title>'
            "<author><last-name>Автор</last-name></author></title-info></description>\n"
            "  <body>\n"
            '    <section><title><p>Глава 1. Начало</p></title>\n'
            f'      {"".join(paras[:20])}\n'
            "    </section>\n"
            '    <section><title><p>Глава 2. Продолжение</p></title>\n'
            f'      {"".join(paras[20:])}\n'
            "    </section>\n"
            "  </body>\n"
            "</FictionBook>"
        )

    @staticmethod
    def _handler(user_msg, _payload):
        edits = []
        for line in user_msg.splitlines():
            if "|" not in line:
                continue
            i_s, txt = line.split("|", 1)
            if not i_s.isdigit():
                continue
            if "что бы помочь" in txt:
                edits.append({
                    "paragraph_id": int(i_s),
                    "before": "что бы",
                    "after": "чтобы",
                    "category": "слитно-раздельно",
                    "reason": "Союз чтобы слитно",
                    "confidence": "high",
                })
        return {"edits": edits}

    def _process(self, fp, srv, ckpt_dir, *, stop_event=None, on_event=None, batch_size=10):
        eng = bc.FB2RepairEngineV2(stop_event=stop_event, on_event=on_event)
        return eng.process_file(
            fp,
            use_ai=True,
            base_url=srv.base_url,
            api_key="k",
            model="qwen-test",
            fix_encoding=True,
            fix_structure=True,
            fix_typography=True,
            ai_metadata=True,
            ai_headings=True,
            ai_ocr=True,
            ai_proofread=True,
            proofread_mode="full",
            fast_no_think=True,
            batch_size=batch_size,
            verify_review_edits=False,
            ai_arbiter_enabled=False,
            checkpoint_dir=ckpt_dir,
        )

    def test_stage_order_and_preprocess_fingerprint_schema(self):
        self.assertEqual(
            bc._PRELIM_STAGE_ORDER,
            ("encoding", "structure", "ocr", "headings", "metadata"),
        )
        fp = bc.make_preprocess_fingerprint(
            fix_encoding=True,
            fix_structure=True,
            fix_typography=True,
            ai_metadata=True,
            ai_headings=True,
            ai_ocr=True,
            proofread_mode="full",
            batch_size=10,
            fast_no_think=True,
            use_ai=True,
            model="qwen-test",
        )
        self.assertTrue(fp.startswith("pre2:"))
        self.assertNotEqual(
            fp,
            bc.make_preprocess_fingerprint(
                fix_encoding=True,
                fix_structure=True,
                fix_typography=True,
                ai_metadata=True,
                ai_headings=True,
                ai_ocr=True,
                proofread_mode="full",
                batch_size=10,
                fast_no_think=False,
                use_ai=True,
                model="qwen-test",
            ),
        )

    def test_resume_skips_preliminary_stages_and_does_not_duplicate_edits_or_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "resume.fb2"
            fp.write_text(self._resume_fb2(), encoding="utf-8")
            ckpt_dir = Path(tmp) / "ckpts"

            run_events: list[list[dict]] = [[], [], []]
            with _MockLLMServer(expected_key="k", proofread_handler=self._handler) as srv:
                stop1 = threading.Event()

                def on_ev1(ev):
                    run_events[0].append(ev)
                    if ev.get("type") == "batch" and ev.get("stage_id") == "proofread" and ev.get("batch_idx") == 2:
                        stop1.set()

                st1 = self._process(fp, srv, ckpt_dir, stop_event=stop1, on_event=on_ev1)
                self.assertEqual(st1["status"], "stopped")
                self.assertTrue(cp.has_proofread_checkpoint(fp, checkpoint_dir=ckpt_dir))
                info = cp.get_proofread_checkpoint_info(fp, checkpoint_dir=ckpt_dir)
                self.assertIsNotNone(info)
                self.assertEqual(
                    info.get("completed_stages", []),
                    ["encoding", "structure", "ocr", "headings", "metadata"],
                )
                active_stages = [
                    ev.get("stage_id")
                    for ev in run_events[0]
                    if ev.get("type") == "stage" and ev.get("state") == "active"
                ]
                self.assertEqual(
                    active_stages[:6],
                    ["encoding", "structure", "ocr", "headings", "metadata", "proofread"],
                )

                # Второй цикл: Resume обязан пропустить все предварительные этапы.
                stop2 = threading.Event()

                def on_ev2(ev):
                    run_events[1].append(ev)
                    if ev.get("type") == "batch" and ev.get("stage_id") == "proofread" and ev.get("batch_idx") == 3:
                        stop2.set()

                with ExitStack() as stack:
                    for name in self._PRELIM_METHODS:
                        if hasattr(bc.FB2RepairEngineV2, name):
                            stack.enter_context(mock.patch.object(
                                bc.FB2RepairEngineV2,
                                name,
                                side_effect=AssertionError(f"этап {name} не должен вызываться при Resume"),
                            ))
                    st2 = self._process(fp, srv, ckpt_dir, stop_event=stop2, on_event=on_ev2)
                self.assertEqual(st2["status"], "stopped")
                self.assertTrue(cp.has_proofread_checkpoint(fp, checkpoint_dir=ckpt_dir))

                # Третий цикл: добираем оставшиеся батчи, снова без предварительных этапов.
                with ExitStack() as stack:
                    for name in self._PRELIM_METHODS:
                        if hasattr(bc.FB2RepairEngineV2, name):
                            stack.enter_context(mock.patch.object(
                                bc.FB2RepairEngineV2,
                                name,
                                side_effect=AssertionError(f"этап {name} не должен вызываться при Resume"),
                            ))
                    st3 = self._process(fp, srv, ckpt_dir, on_event=run_events[2].append)
                self.assertEqual(st3["status"], "done")
                self.assertFalse(cp.has_proofread_checkpoint(fp, checkpoint_dir=ckpt_dir))

                proof_requests = [
                    r for r in srv.requests
                    if '"edits"' in (r.get("messages", [{}])[0].get("content") or "")
                ]
                # 4 батча по 10 абзацев: каждый батч отправлен в ИИ ровно один раз.
                self.assertEqual(len(proof_requests), 4)

            def _edit_key(e):
                return (
                    e.get("kind"), e.get("p_idx"), e.get("span_before"), e.get("span_after"),
                    e.get("before"), e.get("after"),
                )

            all_edit_events = [e for evs in run_events for e in evs if e.get("type") == "edit"]
            unique_keys = {_edit_key(e) for e in all_edit_events}
            proof_keys = {k for k in unique_keys if k[0] == "proofread"}
            self.assertEqual(len(proof_keys), 4, proof_keys)
            # Внутри каждого запуска повторных edit-событий быть не должно.
            for evs in run_events:
                seen = set()
                for e in evs:
                    if e.get("type") != "edit":
                        continue
                    key = _edit_key(e)
                    self.assertNotIn(key, seen, "дублирующееся edit-событие")
                    seen.add(key)
            # Офлайн-правка (двойной пробел) присутствует в итоговом наборе один раз.
            self.assertEqual(len({k for k in unique_keys if k[0] == "typography"}), 1)

    def test_checkpoint_is_invalidated_when_source_file_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "changed.fb2"
            fp.write_text(_simple_fb2(), encoding="utf-8")
            ckpt_dir = Path(tmp) / "ckpts"
            preset = "test-preset"
            payload = {
                "version": 5,
                "proofread_mode": "full",
                "source_sha256": cp.make_checkpoint_sig(fp),
                "preset_sig": preset,
                "completed_stages": ["encoding", "structure"],
                "completed_batches": 1,
                "total_batches": 2,
                "preprocess_fingerprint": "pre2:abc",
            }
            cp.save_proofread_checkpoint(fp, payload, checkpoint_dir=ckpt_dir, preset_sig=preset)
            loaded = cp.load_resume_checkpoint(
                fp,
                checkpoint_dir=ckpt_dir,
                mode="full",
                preset_sig=preset,
                preprocess_fingerprint="pre2:abc",
            )
            self.assertIsNotNone(loaded)

            fp.write_text(_simple_fb2(title="Изменённая книга"), encoding="utf-8")
            self.assertIsNone(cp.load_resume_checkpoint(
                fp,
                checkpoint_dir=ckpt_dir,
                mode="full",
                preset_sig=preset,
                preprocess_fingerprint="pre2:abc",
            ))


class StatusSyncAndEstimateV24Tests(unittest.TestCase):
    def test_queue_library_and_library_filters_share_pending_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fp = tmp_path / "sync.fb2"
            fp.write_text(_simple_fb2(), encoding="utf-8")
            bridge = wu.WebBridge(
                config_path=tmp_path / "cfg.json",
                library_data_dir=tmp_path / "lib",
            )
            added = bridge.add_paths([str(fp)])
            item_id = added["active_id"]
            item = bridge._items_by_id[item_id]
            item["status"] = "done"
            item["status_label"] = "Готово"
            item["edits"] = [
                {
                    "id": f"e{i}", "kind": "proofread", "group_key": "proofread",
                    "decision": "pending", "revertible": False, "p_idx": None,
                    "before": "а", "after": "б", "chapter": "Глава 1",
                }
                for i in range(3)
            ]
            bridge._save_item_to_library(item)

            entry = next(e for e in bridge.get_library()["library"] if e["id"] == item["library_id"])
            self.assertEqual(entry["pending_review_count"], 3)
            self.assertEqual(bridge._serialize_queue_item(item)["pending_review_count"], 3)

            res = bridge.accept_all_pending(item_id, "all", "")
            self.assertTrue(res["ok"])
            self.assertEqual(res["counts"]["pending"], 0)
            self.assertEqual(res["pending_review_count"], 0)
            entry_after = next(e for e in res["library"] if e["id"] == item["library_id"])
            self.assertEqual(entry_after["pending_review_count"], 0)
            self.assertEqual(bridge._serialize_queue_item(item)["pending_review_count"], 0)

            restored = bridge.restore_decisions_batch(item_id, res.get("prev_decisions"))
            self.assertTrue(restored["ok"])
            self.assertEqual(restored["counts"]["pending"], 3)
            self.assertEqual(restored["pending_review_count"], 3)
            entry_restored = next(e for e in restored["library"] if e["id"] == item["library_id"])
            self.assertEqual(entry_restored["pending_review_count"], 3)
            self.assertEqual(bridge._serialize_queue_item(item)["pending_review_count"], 3)

    def test_cost_estimate_counts_only_books_to_process_and_uses_provider_pricing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            paths = []
            for idx in range(3):
                fp = tmp_path / f"book_{idx}.fb2"
                fp.write_text(_simple_fb2(title=f"Книга {idx}"), encoding="utf-8")
                paths.append(str(fp))
            bridge = wu.WebBridge(
                config_path=tmp_path / "cfg.json",
                library_data_dir=tmp_path / "lib",
            )
            added = bridge.add_paths(paths)
            items = bridge._queue
            bridge._active_id = items[-1]["id"]
            bridge._settings["model"] = "test/model"

            paid = {
                "input_per_1m": 0.026,
                "output_per_1m": 0.26,
                "cache_read_per_1m": 0.0013,
                "is_local": False,
                "price_source": "openrouter_endpoint",
            }
            bridge._current_pricing = lambda pid, mid: dict(paid)
            bridge._pricing_for_provider = lambda pid, mid, fallback=None: dict(paid)

            opts = {"use_ai": True, "ai_proofread": True, "proofread_mode": "smart"}
            est3 = bridge.get_cost_estimate(opts)
            self.assertTrue(est3["ok"])
            self.assertEqual(est3["estimate_book_count"], 3)
            self.assertFalse(est3["estimate_all_done"])
            self.assertTrue(est3["text"].startswith("Оценка (3 книги):"), est3["text"])
            self.assertGreater(est3["total_portions"], 0)
            self.assertAlmostEqual(est3["pricing"]["input_per_1m"], 0.026)

            items[0]["status"] = "done"
            items[1]["status"] = "done"
            est1 = bridge.get_cost_estimate(opts)
            self.assertEqual(est1["estimate_book_count"], 1)
            self.assertTrue(est1["text"].startswith("Оценка (1 книга):"), est1["text"])
            self.assertLessEqual(est1["total_portions"], est3["total_portions"])

            items[2]["status"] = "done"
            est_done = bridge.get_cost_estimate(opts)
            self.assertTrue(est_done["estimate_all_done"])
            self.assertEqual(est_done["estimate_book_count"], 0)
            self.assertEqual(est_done["text"], "Все книги в очереди уже обработаны")


class FrontendV24ContractTests(unittest.TestCase):
    @staticmethod
    def _read(rel: str) -> str:
        return (STUDIO_DIR / rel).read_text(encoding="utf-8")

    def test_openrouter_host_selector_contract(self):
        html = self._read("frontend/index.html")
        js = self._read("frontend/js/settings.js")
        api = self._read("frontend/js/api.js")
        for marker in (
            'id="set-or-provider-block"',
            "Провайдер модели (хост)",
            'id="set-or-provider"',
            'id="set-or-provider-summary"',
            'id="set-or-allow-fallbacks"',
            "Разрешить запасной провайдер при сбое",
        ):
            self.assertIn(marker, html)
        self.assertIn("fetchOpenRouterEndpoints", api)
        self.assertIn("Загружаю провайдеров…", js)
        for marker in (
            "loadOpenRouterEndpoints",
            "formatProviderOptionLabel",
            "formatProviderSummary",
            "setOpenRouterProvider",
            "setOpenRouterAllowFallbacks",
            "openrouter_provider_name",
            "openrouter_allow_fallbacks",
            "openrouter_provider",
        ):
            self.assertIn(marker, js)
        main_js = self._read("frontend/js/main.js")
        self.assertIn("set-or-provider", main_js)
        self.assertIn("btn-refresh-or-providers", main_js)
        self.assertIn("openrouter_provider_name", js)

    def test_status_badges_and_ui_defects_contract(self):
        main_js = self._read("frontend/js/main.js")
        review_js = self._read("frontend/js/review.js")
        layout_css = self._read("frontend/css/layout.css")
        lib_css = self._read("frontend/css/library-settings.css")
        self.assertIn("Проверить: ${pendingN}", main_js)
        self.assertIn("is-review", main_js)
        self.assertIn("is-review", review_js)
        self.assertIn("syncActiveQueueReviewCount", review_js)
        self.assertIn(".q-status.is-review", layout_css)
        self.assertIn("border: 1.5px solid var(--accent)", layout_css)
        self.assertIn(".q-card.is-selected::before", layout_css)
        self.assertIn("content: none", layout_css)
        self.assertIn(".workspace-hero.has-queue .hero-dropzone", lib_css)
        self.assertIn("hero-compact-line", self._read("frontend/index.html"))
        self.assertIn("lib-card-remove svg", lib_css)
        self.assertIn('aria-label="Убрать книгу с полки"', main_js)

    def test_processing_library_navigation_and_cards_contract(self):
        html = self._read("frontend/index.html")
        main_js = self._read("frontend/js/main.js")
        progress_js = self._read("frontend/js/progress.js")
        state_js = self._read("frontend/js/state.js")
        api_js = self._read("frontend/js/api.js")
        lib_css = self._read("frontend/css/library-settings.css")
        self.assertIn('id="btn-return-processing"', html)
        self.assertIn('id="btn-open-library"', html)
        self.assertIn("review_only", api_js)
        self.assertIn("runItemId", state_js)
        self.assertIn("runPreview", state_js)
        self.assertIn("renderRunningReturnPill", main_js)
        self.assertIn("returnToProcessing", main_js)
        self.assertIn("state.runItemId", progress_js)
        self.assertIn("state.runPreview", progress_js)
        self.assertIn("state.libraryOpen = !state.libraryOpen", main_js)
        self.assertNotIn('if (state.running) {\n        showToast("Дождитесь завершения обработки", "info");', main_js)
        self.assertIn("normalizeAuthorDisplay", main_js)
        self.assertNotIn("normalizeLibraryAuthor", main_js)
        self.assertIn('mainLabel = "Продолжить"', main_js)
        self.assertIn('mainAction = "resume"', main_js)
        self.assertIn('secondaryAction = "open"', main_js)
        self.assertIn("Нельзя убрать книгу с полки, пока она обрабатывается", main_js)
        self.assertIn("is_processing", main_js)
        self.assertIn("is-processing", main_js)
        self.assertIn("disabled", main_js)
        for marker in (
            ".btn-running-return",
            ".lib-status-pill.is-processing",
            ".lib-card-actions.is-paused",
            ".lib-card-remove:disabled",
        ):
            self.assertIn(marker, lib_css)

    def test_batching_and_concurrency_auto_ui_contract(self):
        html = self._read("frontend/index.html")
        settings_js = self._read("frontend/js/settings.js")
        state_js = self._read("frontend/js/state.js")
        for marker in (
            'id="set-batch"',
            'id="set-char-budget"',
            'id="set-concurrency"',
            'min="0" max="120"',
            'min="0" max="20000"',
            'min="0" max="16"',
            "Бюджет символов на порцию",
            "облако ~8000",
            "локальные ~3000",
            "потолок 16",
        ):
            self.assertIn(marker, html)
        for marker in (
            "export function sanitizeBatchSize",
            "export function sanitizeBatchCharBudget",
            "export function sanitizeAiConcurrency",
            "Math.min(120",
            "Math.min(20000",
            "Math.min(16",
            "batch_char_budget: sanitizeBatchCharBudget",
            "ai_concurrency: sanitizeAiConcurrency",
            'set-char-budget',
        ):
            self.assertIn(marker, settings_js)
        # 0 = Авто: нельзя превращать сохранённый 0 в 1/25 через ||.
        for old in (
            'Number($("set-concurrency").value || 1)',
            'Number($("set-batch").value || 25)',
            "String(s.ai_concurrency || 1)",
            "String(s.batch_size || 25)",
        ):
            self.assertNotIn(old, settings_js)
        self.assertIn("batch_size: 0", state_js)
        self.assertIn("batch_char_budget: 0", state_js)
        self.assertIn("ai_concurrency: 0", state_js)

    def test_progress_and_stats_author_display_contract(self):
        progress_js = self._read("frontend/js/progress.js")
        settings_js = self._read("frontend/js/settings.js")
        self.assertIn("normalizeAuthorDisplay", progress_js)
        self.assertIn(
            "it.book_author_display || it.author_display || normalizeAuthorDisplay(it.book_author)",
            progress_js,
        )
        self.assertIn("normalizeAuthorDisplay", settings_js)
        self.assertIn(
            "s.book_author_display || s.author_display || s.book_author",
            settings_js,
        )

    def test_model_and_host_visual_contract(self):
        html = self._read("frontend/index.html")
        js = self._read("frontend/js/settings.js")
        main_js = self._read("frontend/js/main.js")
        lib_css = self._read("frontend/css/library-settings.css")
        self.assertIn(" / $${formatRateNumber(item.output_per_1m)}", js)
        self.assertIn("if (!m.rec_key && m.name && m.name !== m.id)", js)
        self.assertIn("summary.classList.add(\"hidden\")", js)
        self.assertIn("refreshBtn.classList.toggle(\"is-spin\", loading)", js)
        self.assertIn('class="btn btn-secondary model-refresh-icon-btn or-provider-refresh"', html)
        self.assertIn('aria-label="Обновить список провайдеров"', html)
        self.assertIn("max-width: 340px", lib_css)
        self.assertIn(".qm-search-input:focus-visible", lib_css)
        self.assertIn("outline: none !important", lib_css)
        self.assertIn("box-shadow: none !important", lib_css)
        self.assertIn("width: 34px", lib_css)
        self.assertIn("min-width: 34px", lib_css)
        self.assertIn("height: 34px", lib_css)
        self.assertIn(".or-provider-refresh.is-spin svg", lib_css)
        self.assertIn("btn-refresh-or-providers", main_js)

    def test_provider_selection_reset_cases_with_node(self):
        node = shutil.which("node")
        cases = STUDIO_DIR / "tests" / "v24_frontend_cases.mjs"
        if not node or not cases.is_file():
            self.skipTest("Node.js недоступен")
        proc = subprocess.run(
            [node, str(cases)],
            cwd=str(STUDIO_DIR.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("v24_frontend: ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
