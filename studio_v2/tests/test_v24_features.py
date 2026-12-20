# -*- coding: utf-8 -*-
"""Тесты доработок v2.4: автословарь, честный Resume, хосты OpenRouter, синхронизация статусов и смета очереди."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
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
from app.core.pipeline import engine as engine_mod  # noqa: E402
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

    def _process(self, fp, srv, ckpt_dir, *, stop_event=None, on_event=None, on_progress=None, batch_size=10):
        eng = bc.FB2RepairEngineV2(
            stop_event=stop_event,
            on_event=on_event,
            on_progress=on_progress,
        )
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
            library_dir=Path(ckpt_dir).parent / "books",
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
            run_progress: list[float] = []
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
                paused_pct = float(info.get("overall_pct"))
                self.assertGreaterEqual(paused_pct, 18.0)
                self.assertLessEqual(paused_pct, 99.0)
                self.assertNotEqual(info.get("pct"), 1)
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
                resume_ev1 = next(
                    (ev for ev in run_events[1] if ev.get("type") == "resume_info"),
                    None,
                )
                self.assertIsNotNone(resume_ev1)
                self.assertAlmostEqual(
                    float(resume_ev1.get("pct")),
                    round(paused_pct, 1),
                    places=1,
                )

                # Третий цикл: добираем оставшиеся батчи, снова без предварительных этапов.
                with ExitStack() as stack:
                    for name in self._PRELIM_METHODS:
                        if hasattr(bc.FB2RepairEngineV2, name):
                            stack.enter_context(mock.patch.object(
                                bc.FB2RepairEngineV2,
                                name,
                                side_effect=AssertionError(f"этап {name} не должен вызываться при Resume"),
                            ))
                    st3 = self._process(
                        fp,
                        srv,
                        ckpt_dir,
                        on_event=run_events[2].append,
                        on_progress=run_progress.append,
                    )
                self.assertEqual(st3["status"], "done")
                self.assertFalse(cp.has_proofread_checkpoint(fp, checkpoint_dir=ckpt_dir))
                self.assertTrue(run_progress)
                self.assertAlmostEqual(run_progress[-1], 1.0, places=6)
                for prev, cur in zip(run_progress, run_progress[1:]):
                    self.assertLessEqual(prev, cur + 1e-9)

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

    def test_pause_before_first_proofread_batch_preserves_18_percent_not_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "pause0.fb2"
            fp.write_text(self._resume_fb2(), encoding="utf-8")
            ckpt_dir = Path(tmp) / "ckpts"
            stop = threading.Event()
            events: list[dict] = []

            def on_ev(ev):
                events.append(ev)
                if (
                    ev.get("type") == "stage"
                    and ev.get("stage_id") == "metadata"
                    and ev.get("state") == "done"
                ):
                    stop.set()

            with _MockLLMServer(expected_key="k", proofread_handler=self._handler) as srv:
                st = self._process(fp, srv, ckpt_dir, stop_event=stop, on_event=on_ev)
            self.assertEqual(st["status"], "stopped")

            info = cp.get_proofread_checkpoint_info(fp, checkpoint_dir=ckpt_dir)
            self.assertIsNotNone(info)
            self.assertEqual(
                info["completed_stages"],
                ["encoding", "structure", "ocr", "headings", "metadata"],
            )
            self.assertEqual(info["completed_batches"], 0)
            self.assertEqual(info["pct_source"], "stored")
            self.assertGreaterEqual(info["overall_pct"], 18.0)
            self.assertLess(info["overall_pct"], 19.0)
            self.assertGreaterEqual(info["pct"], 18)
            self.assertLessEqual(info["pct"], 19)
            self.assertNotEqual(info["pct"], 1)
            self.assertEqual(info["current_stage"], "proofread")
            self.assertIn("proofread", info["enabled_stages"])

            raw = cp.load_resume_checkpoint(fp, checkpoint_dir=ckpt_dir)
            self.assertIsNotNone(raw)
            self.assertEqual(raw.get("overall_pct"), info["overall_pct"])
            self.assertEqual(raw.get("pct"), raw.get("overall_pct"))
            self.assertEqual(raw.get("current_stage"), "proofread")
            self.assertAlmostEqual(float(raw.get("stage_fraction") or 0.0), 0.0, places=6)
            self.assertIn("proofread", raw.get("enabled_stages") or [])
            expected_pct = bc.compute_overall_progress(
                ["encoding", "structure", "ocr", "headings", "metadata"],
                enabled_stages=raw.get("enabled_stages"),
                current_stage="proofread",
                stage_fraction=0.0,
                proofread_done=0,
                proofread_total=int(raw.get("total_batches") or 0),
            )
            self.assertAlmostEqual(info["overall_pct"], expected_pct, places=3)

            eng = bc.FB2RepairEngineV2()
            resume_info = eng._build_resume_info(raw)
            self.assertEqual(resume_info["completed_stages"], info["completed_stages"])
            self.assertEqual(resume_info["pct"], round(info["overall_pct"], 1))
            self.assertNotEqual(resume_info["pct"], 1.0)

    def test_checkpoint_progress_calls_use_unified_calculator(self):
        calls: list[dict] = []
        real_update = engine_mod.update_checkpoint_progress

        def recording_update(path, checkpoint_dir=None, **kwargs):
            calls.append(dict(kwargs))
            return real_update(path, checkpoint_dir, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "progress.fb2"
            fp.write_text(self._resume_fb2(), encoding="utf-8")
            ckpt_dir = Path(tmp) / "ckpts"
            with _MockLLMServer(expected_key="k", proofread_handler=self._handler) as srv:
                stop = threading.Event()

                def on_ev(ev):
                    if (
                        ev.get("type") == "batch"
                        and ev.get("stage_id") == "proofread"
                        and ev.get("batch_idx") == 2
                    ):
                        stop.set()

                with mock.patch.object(
                    engine_mod,
                    "update_checkpoint_progress",
                    side_effect=recording_update,
                ):
                    st = self._process(fp, srv, ckpt_dir, stop_event=stop, on_event=on_ev)
                self.assertEqual(st["status"], "stopped")

        self.assertTrue(calls)
        for call in calls:
            for key in ("overall_pct", "enabled_stages", "current_stage", "stage_fraction"):
                self.assertIn(key, call)
            self.assertIsNotNone(call.get("overall_pct"))
            self.assertLessEqual(float(call["overall_pct"]), 99.0)
            self.assertIn("proofread", call.get("enabled_stages") or [])

        order = ["encoding", "structure", "ocr", "headings", "metadata"]
        expected_by_stage = {
            "encoding": 2.0,
            "structure": 6.0,
            "ocr": 12.0,
            "headings": 16.0,
            "metadata": 18.0,
        }
        prelim_calls = [c for c in calls if c.get("completed_stage")]
        by_stage = {c["completed_stage"]: c for c in prelim_calls}
        for stage_id, expected in expected_by_stage.items():
            self.assertIn(stage_id, by_stage)
            call = by_stage[stage_id]
            self.assertAlmostEqual(float(call["overall_pct"]), expected, places=1)
            idx = order.index(stage_id)
            self.assertAlmostEqual(
                float(call["overall_pct"]),
                bc.compute_overall_progress(
                    order[: idx + 1],
                    enabled_stages=call["enabled_stages"],
                    current_stage=call["current_stage"],
                    stage_fraction=call["stage_fraction"],
                ),
                places=3,
            )

        boundary_calls = [
            c
            for c in calls
            if c.get("completed_stage") is None
            and c.get("completed_batches") is None
            and c.get("current_stage") == "proofread"
        ]
        self.assertTrue(boundary_calls)
        self.assertAlmostEqual(float(boundary_calls[-1]["overall_pct"]), 18.0, places=1)

        proof_calls = [
            c for c in calls if c.get("current_stage") == "proofread" and c.get("completed_batches")
        ]
        self.assertTrue(proof_calls)
        last_proof = proof_calls[-1]
        self.assertAlmostEqual(
            float(last_proof["overall_pct"]),
            bc.compute_overall_progress(
                order,
                enabled_stages=last_proof["enabled_stages"],
                current_stage="proofread",
                stage_fraction=last_proof["stage_fraction"],
                proofread_done=int(last_proof["completed_batches"]),
                proofread_total=int(last_proof["total_batches"]),
            ),
            places=3,
        )
        self.assertGreater(float(last_proof["overall_pct"]), 18.0)

    def test_overall_progress_100_after_save_and_capped_on_pause(self):
        all_stages = [
            "encoding", "structure", "ocr", "headings", "metadata", "proofread", "save",
        ]
        done = bc.compute_overall_progress(all_stages, enabled_stages=all_stages)
        self.assertEqual(done, 100.0)
        paused = bc.compute_overall_progress(
            ["encoding", "structure", "ocr", "headings", "metadata", "proofread"],
            enabled_stages=all_stages,
            current_stage="save",
            stage_fraction=1.0,
        )
        self.assertLessEqual(paused, 99.0)
        zero = bc.compute_overall_progress(
            ["encoding", "structure", "ocr", "headings", "metadata"],
            enabled_stages=all_stages,
            current_stage="proofread",
            proofread_done=0,
            proofread_total=4,
        )
        self.assertGreaterEqual(zero, 18.0)
        self.assertLess(zero, 19.0)
        eng = bc.FB2RepairEngineV2()
        self.assertEqual(
            eng._build_resume_info(
                {"completed_stages": all_stages, "total_batches": 0}
            )["pct"],
            100.0,
        )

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


class QueueProgressV24Tests(unittest.TestCase):
    _ALL_STAGES = ["encoding", "structure", "ocr", "headings", "metadata", "proofread", "save"]
    _PRELIM = ["encoding", "structure", "ocr", "headings", "metadata"]

    @classmethod
    def _boundary_payload(cls, path: Path) -> dict:
        overall_pct = bc.compute_overall_progress(
            cls._PRELIM,
            enabled_stages=cls._ALL_STAGES,
            current_stage="proofread",
            stage_fraction=0.0,
            proofread_done=0,
            proofread_total=4,
        )
        return {
            "version": cp.CHECKPOINT_VERSION,
            "proofread_mode": "full",
            "source_sha256": cp.make_checkpoint_sig(path),
            "completed_stages": list(cls._PRELIM),
            "completed_batches": 0,
            "total_batches": 4,
            "overall_pct": overall_pct,
            "enabled_stages": list(cls._ALL_STAGES),
            "current_stage": "proofread",
            "stage_fraction": 0.0,
            "preprocess_fingerprint": "pre2:test",
        }

    @staticmethod
    def _drain_until_done(bridge, timeout: float = 10.0) -> list[dict]:
        events: list[dict] = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            events.extend(bridge.poll_events())
            if any(e.get("type") == "run_done" for e in events):
                return events
            time.sleep(0.01)
        raise AssertionError("Timeout waiting for run_done")

    @staticmethod
    def _base_stats(status: str) -> dict:
        return {
            "status": status,
            "error": "",
            "paragraphs_fixed": 0,
            "headings_found": 0,
            "ocr_merged": 0,
            "broken_links_removed": 0,
            "metadata_restored": 0,
            "fixed_path": None,
            "used_ai": False,
        }

    def test_queue_and_library_serialization_use_unified_checkpoint_pct(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "paused.fb2"
            src.write_text(_simple_fb2(), encoding="utf-8")
            with mock.patch.dict(os.environ, {"APPDATA": str(tmp_path / "appdata")}):
                cp.save_proofread_checkpoint(src, self._boundary_payload(src))
                bridge = wu.WebBridge(
                    config_path=tmp_path / "cfg.json",
                    library_data_dir=tmp_path / "lib",
                )
                added = bridge.add_paths([str(src)])
                item = bridge._items_by_id[added["active_id"]]
                item["status"] = "stopped"
                item["status_label"] = "Остановлено"
                item["last_pct"] = 1
                item["overall_pct"] = 1.0

                serialized = bridge._serialize_queue_item(item)
                self.assertGreaterEqual(serialized["checkpoint_pct"], 18)
                self.assertLess(serialized["checkpoint_pct"], 19)
                self.assertEqual(serialized["item_pct"], serialized["checkpoint_pct"])
                self.assertEqual(serialized["progress_pct"], serialized["item_pct"])
                self.assertNotEqual(serialized["item_pct"], 1)

                bridge._save_item_to_library(item)
                entries = bridge._list_library()
                entry = next(e for e in entries if e["source_path"] == str(src.resolve()))
                self.assertGreaterEqual(entry["checkpoint_pct"], 18)
                self.assertLess(entry["checkpoint_pct"], 19)
                self.assertEqual(entry["item_pct"], entry["checkpoint_pct"])
                self.assertEqual(entry["progress_pct"], entry["item_pct"])
                self.assertNotEqual(entry["item_pct"], 1)

    def test_queue_serialization_falls_back_to_stored_overall_pct_without_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "stored.fb2"
            src.write_text(_simple_fb2(), encoding="utf-8")
            with mock.patch.dict(os.environ, {"APPDATA": str(tmp_path / "appdata")}):
                bridge = wu.WebBridge(
                    config_path=tmp_path / "cfg.json",
                    library_data_dir=tmp_path / "lib",
                )
                added = bridge.add_paths([str(src)])
                item = bridge._items_by_id[added["active_id"]]
                item["status"] = "stopped"
                item["last_pct"] = 1
                item["overall_pct"] = 18.4
                serialized = bridge._serialize_queue_item(item)
                self.assertEqual(serialized["item_pct"], 18)
                self.assertEqual(serialized["checkpoint_pct"], 18)
                self.assertEqual(serialized["progress_pct"], 18)
                self.assertNotEqual(serialized["item_pct"], 1)

    def _start_opts(self, **extra) -> dict:
        opts = {
            "use_ai": True,
            "fix_structure": True,
            "fix_typography": True,
            "ai_metadata": True,
            "ai_headings": True,
            "ai_ocr": True,
            "ai_proofread": True,
            "proofread_mode": "full",
        }
        opts.update(extra)
        return opts

    def test_stop_before_first_proofread_batch_reports_item_pct_18(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "pause0.fb2"
            src.write_text(_simple_fb2(), encoding="utf-8")
            with mock.patch.dict(os.environ, {"APPDATA": str(tmp_path / "appdata")}):
                bridge = wu.WebBridge(
                    config_path=tmp_path / "cfg.json",
                    library_data_dir=tmp_path / "lib",
                )
                bridge.save_settings({
                    "api_key": "k",
                    "model": "qwen-test",
                    "base_url": "http://127.0.0.1:1",
                })
                added = bridge.add_paths([str(src)])
                item_id = added["active_id"]

                def fake_process(engine_self, path, **kwargs):
                    p = Path(path)
                    payload = self._boundary_payload(p)
                    cp.save_proofread_checkpoint(p, payload)
                    info = cp.get_proofread_checkpoint_info(p)
                    resume_pct = float(info["overall_pct"]) if info else float(payload["overall_pct"])
                    if kwargs.get("checkpoint_action") == "resume" and info:
                        engine_self._emit_event({
                            "type": "resume_info",
                            "resumed": True,
                            "pct": round(resume_pct, 1),
                            "completed_stages": list(payload["completed_stages"]),
                            "completed_batches": 0,
                            "total_batches": 4,
                            "current_batch": 1,
                            "auto_dictionary": [],
                        })
                    engine_self._progress(resume_pct / 100.0)
                    engine_self._emit_event({
                        "type": "stage",
                        "stage_id": "metadata",
                        "state": "done",
                    })
                    bridge.stop_processing()
                    return self._base_stats("stopped")

                with mock.patch.object(engine_mod.FB2RepairEngineV2, "process_file", fake_process):
                    started = bridge.start_processing(self._start_opts(item_id=item_id))
                    self.assertTrue(started.get("ok"), started)
                    events = self._drain_until_done(bridge)

                run_done = next(e for e in events if e["type"] == "run_done")
                self.assertTrue(run_done["stopped"])
                self.assertEqual(run_done["item_id"], item_id)
                self.assertGreaterEqual(run_done["item_pct"], 18)
                self.assertLess(run_done["item_pct"], 19)
                self.assertEqual(run_done["pct"], run_done["item_pct"])
                self.assertEqual(run_done["queue_pct"], run_done["pct"])
                self.assertNotEqual(run_done["item_pct"], 1)

                file_done = next(e for e in events if e["type"] == "file_done")
                self.assertGreaterEqual(file_done["item_pct"], 18)
                self.assertLess(file_done["item_pct"], 19)
                self.assertEqual(file_done["item"]["item_pct"], file_done["item_pct"])

                state = bridge.get_initial_state()
                q_item = next(it for it in state["queue"] if it["id"] == item_id)
                self.assertGreaterEqual(q_item["item_pct"], 18)
                self.assertLess(q_item["item_pct"], 19)
                self.assertEqual(q_item["checkpoint_pct"], q_item["item_pct"])
                self.assertEqual(q_item["progress_pct"], q_item["item_pct"])
                self.assertNotEqual(q_item["item_pct"], 1)

                lib_entry = next(
                    e for e in state["library"] if e["source_path"] == str(src.resolve())
                )
                self.assertGreaterEqual(lib_entry["item_pct"], 18)
                self.assertLess(lib_entry["item_pct"], 19)
                self.assertEqual(lib_entry["checkpoint_pct"], lib_entry["item_pct"])
                self.assertEqual(lib_entry["progress_pct"], lib_entry["item_pct"])
                self.assertNotEqual(lib_entry["item_pct"], 1)

                # Повторный запуск (Resume) не должен сбрасывать процент до 1.
                with mock.patch.object(engine_mod.FB2RepairEngineV2, "process_file", fake_process):
                    started2 = bridge.start_processing(
                        self._start_opts(item_id=item_id, checkpoint_action="resume")
                    )
                    self.assertTrue(started2.get("ok"), started2)
                    events2 = self._drain_until_done(bridge)

                run_done2 = next(e for e in events2 if e["type"] == "run_done")
                self.assertGreaterEqual(run_done2["item_pct"], 18)
                self.assertLess(run_done2["item_pct"], 19)
                self.assertNotEqual(run_done2["item_pct"], 1)

                state2 = bridge.get_initial_state()
                q_item2 = next(it for it in state2["queue"] if it["id"] == item_id)
                self.assertGreaterEqual(q_item2["item_pct"], 18)
                self.assertLess(q_item2["item_pct"], 19)
                self.assertEqual(q_item2["checkpoint_pct"], q_item2["item_pct"])
                self.assertNotEqual(q_item2["item_pct"], 1)
                self.assertIsNotNone(q_item2.get("resume_pct"))
                self.assertGreaterEqual(float(q_item2["resume_pct"]), 18.0)
                self.assertLess(float(q_item2["resume_pct"]), 19.0)
                self.assertNotEqual(float(q_item2["resume_pct"]), 1.0)

    def test_multi_book_queue_progress_and_item_pct_are_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            paths: list[Path] = []
            for idx in range(3):
                fp = tmp_path / f"book_{idx}.fb2"
                fp.write_text(_simple_fb2(title=f"Книга {idx}"), encoding="utf-8")
                paths.append(fp)
            with mock.patch.dict(os.environ, {"APPDATA": str(tmp_path / "appdata")}):
                bridge = wu.WebBridge(
                    config_path=tmp_path / "cfg.json",
                    library_data_dir=tmp_path / "lib",
                )
                bridge.save_settings({
                    "api_key": "k",
                    "model": "qwen-test",
                    "base_url": "http://127.0.0.1:1",
                })
                added = bridge.add_paths([str(p) for p in paths])
                item_ids = [q["id"] for q in added["queue"]]

                def fake_process(engine_self, path, **kwargs):
                    p = Path(path)
                    if p.name == "book_2.fb2":
                        payload = self._boundary_payload(p)
                        cp.save_proofread_checkpoint(p, payload)
                        engine_self._progress(float(payload["overall_pct"]) / 100.0)
                        engine_self._emit_event({
                            "type": "stage", "stage_id": "metadata", "state": "done"
                        })
                        bridge.stop_processing()
                        return self._base_stats("stopped")
                    engine_self._progress(1.0)
                    engine_self._emit_event({
                        "type": "stage", "stage_id": "save", "state": "done"
                    })
                    return self._base_stats("done")

                with mock.patch.object(engine_mod.FB2RepairEngineV2, "process_file", fake_process):
                    started = bridge.start_processing(self._start_opts(run_all=True))
                    self.assertTrue(started.get("ok"), started)
                    events = self._drain_until_done(bridge)

                run_done = next(e for e in events if e["type"] == "run_done")
                overall_pct = float(self._boundary_payload(paths[2])["overall_pct"])
                expected_queue_pct = int(round(((2 + overall_pct / 100.0) / 3.0) * 100))
                self.assertEqual(run_done["pct"], expected_queue_pct)
                self.assertEqual(run_done["queue_pct"], expected_queue_pct)
                self.assertGreaterEqual(run_done["item_pct"], 18)
                self.assertLess(run_done["item_pct"], 19)
                self.assertEqual(run_done["item_id"], item_ids[2])
                self.assertNotEqual(run_done["pct"], run_done["item_pct"])

                file_done_by_id = {
                    e["item"]["id"]: e for e in events if e.get("type") == "file_done"
                }
                self.assertEqual(file_done_by_id[item_ids[0]]["item_pct"], 100)
                self.assertEqual(file_done_by_id[item_ids[1]]["item_pct"], 100)
                self.assertGreaterEqual(file_done_by_id[item_ids[2]]["item_pct"], 18)
                self.assertLess(file_done_by_id[item_ids[2]]["item_pct"], 19)

                state = bridge.get_initial_state()
                q_by_id = {it["id"]: it for it in state["queue"]}
                self.assertEqual(q_by_id[item_ids[0]]["item_pct"], 100)
                self.assertEqual(q_by_id[item_ids[1]]["item_pct"], 100)
                self.assertGreaterEqual(q_by_id[item_ids[2]]["item_pct"], 18)
                self.assertLess(q_by_id[item_ids[2]]["item_pct"], 19)
                self.assertEqual(
                    q_by_id[item_ids[2]]["checkpoint_pct"], q_by_id[item_ids[2]]["item_pct"]
                )

                paused_entry = next(
                    e for e in state["library"]
                    if e["source_path"] == str(paths[2].resolve())
                )
                self.assertGreaterEqual(paused_entry["item_pct"], 18)
                self.assertLess(paused_entry["item_pct"], 19)
                self.assertNotEqual(paused_entry["item_pct"], 1)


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
            "Хост модели",
            'id="set-or-provider"',
            'id="set-or-provider-summary"',
            'id="set-or-allow-fallbacks"',
            "Запасной хост при сбое",
        ):
            self.assertIn(marker, html)
        self.assertIn("fetchOpenRouterEndpoints", api)
        self.assertIn('t("set.orLoadingOpt")', js)
        self.assertIn("Загружаю провайдеров…", self._read("frontend/js/locales/ru.js"))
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
        self.assertIn('t("lib.statusReview"', main_js)
        self.assertIn("Проверить: {count}", self._read("frontend/js/locales/ru.js"))
        self.assertIn('tone: "review"', main_js)
        self.assertIn("queueStatusHtml", review_js)
        self.assertIn("syncActiveQueueReviewCount", review_js)
        base_css = self._read("frontend/css/base.css")
        self.assertIn(".status-label.is-review", base_css)
        self.assertIn(".ring-arc", base_css)
        self.assertNotIn(".q-status", layout_css)
        self.assertNotIn("lib-status-pill", lib_css)
        # Плоская очередь: выбранная строка отмечена полоской слева, а не рамкой.
        self.assertIn(".q-card.is-selected::before", layout_css)
        self.assertNotIn("border: 1.5px solid var(--accent)", layout_css)
        self.assertIn("background: var(--accent)", layout_css)
        self.assertIn(".workspace-hero.has-queue .hero-dropzone", lib_css)
        self.assertNotIn("hero-compact-line", self._read("frontend/index.html"))
        self.assertIn("lib-card-more svg", lib_css)
        self.assertIn('data-menu-action="remove"', main_js)

    def test_unified_status_language_contract(self):
        """Этап B: одно кольцо прогресса и одна «метка состояния» вместо капсул и точек."""
        icons_js = self._read("frontend/js/icons.js")
        status_js = self._read("frontend/js/status.js")
        main_js = self._read("frontend/js/main.js")
        review_js = self._read("frontend/js/review.js")
        html = self._read("frontend/index.html")
        base_css = self._read("frontend/css/base.css")
        self.assertIn("export function progressRing", icons_js)
        self.assertIn("stroke-dashoffset", icons_js)
        self.assertIn("export function statusLabelHtml", status_js)
        self.assertIn("export function queueStatusHtml", status_js)
        self.assertIn("export function fixedMarkHtml", status_js)
        # без текстовых глифов в шапке и без точек-кружков в метках
        self.assertNotIn("●", html)
        self.assertNotIn("● В работе", main_js)
        self.assertNotIn("q-status-dot", review_js)
        self.assertNotIn("is-fixed", main_js)
        # Очередь: настоящая обложка, иначе единая типографская (общая с библиотекой), а не метка формата.
        self.assertIn("queueThumbHtml(it)", review_js)
        self.assertIn("typo-cover is-mini", review_js)
        self.assertNotIn('class="q-ext"', review_js)
        # дуга меняется плавно, при «уменьшении движения» — без перехода
        self.assertIn("transition: stroke-dashoffset var(--dur-2)", base_css)
        self.assertIn("prefers-reduced-motion: reduce", base_css)
        # метки переносятся целиком, а не режутся
        lib_css = self._read("frontend/css/library-settings.css")
        start = lib_css.index(".lib-card-badges {\n  display: flex;")
        block = lib_css[start: lib_css.index("}", start)]
        self.assertIn("flex-wrap: wrap", block)
        self.assertNotIn("nowrap", block)

    def test_library_shelf_depth_contract(self):
        """Этап C: токены теней, «полка» свёрнутой группы, обложка-плитка без дубля названия."""
        tokens = self._read("frontend/css/tokens.css")
        lib_css = self._read("frontend/css/library-settings.css")
        main_js = self._read("frontend/js/main.js")
        for token in ("--shadow-1:", "--shadow-2:", "--shadow-inset:"):
            self.assertIn(token, tokens)
        self.assertIn("function libPeekHtml", main_js)
        self.assertIn("${libPeekHtml(groupItems)}", main_js)
        self.assertIn(".lib-author-group.is-collapsed .lib-peek-cover", lib_css)
        self.assertIn("var(--shadow-inset)", lib_css)
        # анимация полки без выхода за transform/opacity/grid-rows и с отключением при reduced-motion
        self.assertIn("grid-template-rows var(--dur-2)", lib_css)
        self.assertIn("prefers-reduced-motion: reduce", lib_css)
        # На плитке без картинки виден заголовок, в компактном списке остаётся монограмма.
        tile_title = lib_css[lib_css.index(".lib-tile .lib-cover-title {"):]
        self.assertIn("display: -webkit-box", tile_title[: tile_title.index("}")])
        self.assertIn("-webkit-line-clamp: 5", tile_title[: tile_title.index("}")])
        mono = lib_css.split(".lib-tile .lib-cover-mono {")[-1].split("}")[0]
        self.assertIn("display: none", mono)
        # узкая колонка: метки переезжают под название
        self.assertIn("@container lib (max-width: 520px)", lib_css)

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
        ru_js = self._read("frontend/js/locales/ru.js")
        self.assertIn('mainLabel = t("lib.resumeBook")', main_js)
        self.assertIn('"lib.resumeBook": "Продолжить"', ru_js)
        self.assertIn('mainAction = "resume"', main_js)
        self.assertNotIn('secondaryAction = "open"', main_js)  # «Правки» — в меню «⋯»
        self.assertIn('t("lib.menuRemoveDisabled")', main_js)
        self.assertIn("Нельзя удалить книгу, пока она обрабатывается", ru_js)
        self.assertIn("is_processing", main_js)
        self.assertIn("is-processing", main_js)
        self.assertIn("disabled", main_js)
        for marker in (
            ".btn-running-return",
            ".btn-running-pct",
            ".lib-card-actions.is-paused",
            ".lib-menu-item:disabled",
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
            'id="parallel-books-seg"',  # «умная очередь»: Авто/1/2/3 книг в сайдбаре (одна настройка, без дубля)
            'type="range" id="set-concurrency-range"',
            'min="0" max="16" step="1"',
            'min="20" max="600" step="10"',
            'min="0" max="120" step="5"',
            'min="0" max="20000" step="1000"',
            'data-i18n-placeholder="set.autoPlaceholder"',
            'min="0" max="120"',
            'min="0" max="20000"',
            "Бюджет символов",
            "около 8000 для облака",
            "3000 для локальной модели",
        ):
            self.assertIn(marker, html)
        for marker in (
            "export function sanitizeBatchSize",
            "export function sanitizeBatchCharBudget",
            "export function sanitizeAiConcurrency",
            "export function sanitizeParallelBooks",
            "Math.min(120",
            "Math.min(20000",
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
        self.assertIn("if (m.name && m.name !== m.id)", js)
        self.assertIn("summary.classList.add(\"hidden\")", js)
        self.assertIn("refreshBtn.classList.toggle(\"is-spin\", loading)", js)
        self.assertIn('class="btn btn-secondary model-refresh-icon-btn or-provider-refresh"', html)
        self.assertIn('aria-label="Обновить список провайдеров"', html)
        # Индикатор ИИ в шапке компактный: статус вместо имени модели, модель — в подсказке
        base_css = self._read("frontend/css/base.css")
        self.assertIn("max-width: 200px", base_css)
        self.assertIn("--pill-dot", base_css)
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
