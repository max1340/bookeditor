# -*- coding: utf-8 -*-
"""Регрессионные тесты исправлений v2.6: XSD, стоимость при Resume, логирование, чекпоинты, очередь и UI."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import config as cfg  # noqa: E402
from app.core.formats import xsd as fbs  # noqa: E402
from app.core.pipeline import checkpoints as ckpt  # noqa: E402
from app.core.pipeline import engine as eng_mod  # noqa: E402
from app.server import state as srv_state  # noqa: E402


def _wrap_fb2(*, desc_extra: str = "", body_inner: str = "<section><p>Текст.</p></section>") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
        'xmlns:l="http://www.w3.org/1999/xlink">'
        "<description>"
        "<title-info>"
        "<genre>prose</genre>"
        "<author><first-name>Иван</first-name><last-name>Тестов</last-name></author>"
        "<book-title>Книга</book-title>"
        "<lang>ru</lang>"
        "</title-info>"
        "<document-info>"
        "<author><first-name>Иван</first-name><last-name>Тестов</last-name></author>"
        "<program-used>Test</program-used>"
        "<date>2026-01-01</date>"
        "<id>id-1</id>"
        "<version>1.0</version>"
        "</document-info>"
        f"{desc_extra}"
        "</description>"
        f"<body>{body_inner}</body>"
        "</FictionBook>"
    )


class TestXsdFixesV26(unittest.TestCase):
    def test_author_empty_first_name_reused_without_duplicate(self):
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">'
            "<description><title-info>"
            "<genre>prose</genre>"
            "<author><first-name/><last-name>Иванов</last-name></author>"
            "<book-title>Книга</book-title>"
            "<lang>ru</lang>"
            "</title-info><document-info>"
            "<author><first-name>А</first-name><last-name>Б</last-name></author>"
            "<program-used>Test</program-used><date>2026-01-01</date><id>id-1</id><version>1.0</version>"
            "</document-info></description>"
            "<body><section><p>Текст.</p></section></body></FictionBook>"
        )
        valid, _xml_text, errors, _, _ = fbs.validate_or_fix_xml(xml, fallback_title="Книга")
        self.assertTrue(valid, f"XSD errors: {errors}")

    def test_author_last_name_and_nickname(self):
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">'
            "<description><title-info>"
            "<genre>prose</genre>"
            "<author><last-name>X</last-name><nickname>Y</nickname></author>"
            "<book-title>Книга</book-title>"
            "<lang>ru</lang>"
            "</title-info><document-info>"
            "<author><first-name>А</first-name><last-name>Б</last-name></author>"
            "<program-used>Test</program-used><date>2026-01-01</date><id>id-1</id><version>1.0</version>"
            "</document-info></description>"
            "<body><section><p>Текст.</p></section></body></FictionBook>"
        )
        valid, _xml_text, errors, _, _ = fbs.validate_or_fix_xml(xml, fallback_title="Книга")
        self.assertTrue(valid, f"XSD errors: {errors}")

    def test_block_image_with_id_and_title_inside_section(self):
        xml = _wrap_fb2(
            body_inner='<section><image id="i1" title="t" l:href="#img1"/><p>Текст.</p></section>'
        )
        valid, _xml_text, errors, _, _ = fbs.validate_or_fix_xml(xml, fallback_title="Книга")
        self.assertTrue(valid, f"XSD errors: {errors}")

    def test_nested_empty_section_removed_parent_still_valid(self):
        xml = _wrap_fb2(
            body_inner="<section><title><p>Глава</p></title><section><empty-line/></section></section>"
        )
        valid, xml_text, errors, _, _ = fbs.validate_or_fix_xml(xml, fallback_title="Книга")
        self.assertTrue(valid, f"XSD errors: {errors}")
        self.assertIn("<empty-line/>", xml_text)

    def test_referenced_empty_section_gets_empty_line(self):
        xml = _wrap_fb2(
            body_inner='<section><p><a l:href="#s_ref">link</a></p></section><section id="s_ref"/>'
        )
        valid, _xml_text, errors, _, _ = fbs.validate_or_fix_xml(xml, fallback_title="Книга")
        self.assertTrue(valid, f"XSD errors: {errors}")

    def test_empty_section_with_only_title(self):
        xml = _wrap_fb2(body_inner="<section><title><p>Ch</p></title></section>")
        valid, _xml_text, errors, _, _ = fbs.validate_or_fix_xml(xml, fallback_title="Книга")
        self.assertTrue(valid, f"XSD errors: {errors}")

    def test_epigraph_after_subtitle_keeps_text_and_order(self):
        xml = _wrap_fb2(
            body_inner="<section><title><p>Книга</p></title><subtitle>или</subtitle><empty-line/>"
                       "<epigraph><p>Мысль.</p><cite><p>Слова.</p><text-author>Кто-то</text-author></cite>"
                       "<text-author>Автор</text-author></epigraph>"
                       "<section><title><p>Пролог</p></title><p>Текст.</p></section></section>"
        )
        valid, xml_text, errors, _, _ = fbs.validate_or_fix_xml(xml, fallback_title="Книга")
        self.assertTrue(valid, f"XSD errors: {errors}")
        places = [xml_text.index(word) for word in ("или", "Мысль.", "Слова.", "Кто-то", ">Автор<", "Пролог", "Текст.")]
        self.assertEqual(places, sorted(places))
        self.assertIn("<cite>", xml_text)
        self.assertNotIn("<epigraph>", xml_text)

    def test_epigraph_and_annotation_inside_chapter_text(self):
        xml = _wrap_fb2(
            body_inner="<section><title><p>Глава</p></title><epigraph><p>На месте.</p></epigraph><p>Начало.</p>"
                       "<epigraph><p>Внутри.</p></epigraph><annotation><p>Справка.</p></annotation><p>Конец.</p></section>"
        )
        valid, xml_text, errors, _, _ = fbs.validate_or_fix_xml(xml, fallback_title="Книга")
        self.assertTrue(valid, f"XSD errors: {errors}")
        self.assertEqual(xml_text.count("<epigraph>"), 1)
        places = [xml_text.index(word) for word in ("На месте.", "Начало.", "Внутри.", "Справка.", "Конец.")]
        self.assertEqual(places, sorted(places))

    def test_plain_chapter_gets_no_extra_section_level(self):
        xml = _wrap_fb2(
            desc_extra="<publish-info><year>2020 г.</year></publish-info>",
            body_inner='<section><title><p>Глава</p></title><p>До.</p><image l:href="#img1"/><p>После.</p></section>',
        )
        valid, xml_text, errors, fixed, _ = fbs.validate_or_fix_xml(xml, fallback_title="Книга")
        self.assertTrue(valid and fixed, f"XSD errors: {errors}")
        self.assertEqual(xml_text.count("<section>"), 1)
        self.assertLess(xml_text.index("До."), xml_text.index("<image"))
        self.assertLess(xml_text.index("<image"), xml_text.index("После."))

    def test_publish_info_year_normalized(self):
        xml = _wrap_fb2(desc_extra="<publish-info><year>2020 г.</year></publish-info>")
        valid, _xml_text, errors, _, _ = fbs.validate_or_fix_xml(xml, fallback_title="Книга")
        self.assertTrue(valid, f"XSD errors: {errors}")
        self.assertIn("<year>2020</year>", _xml_text)


class TestUsageCostAndLoggingV26(unittest.TestCase):
    def test_resume_incremental_cost_preserves_checkpoint_cost_and_source(self):
        engine = eng_mod.FB2RepairEngineV2()
        pricing = {
            "input_per_1m": 0.07,
            "output_per_1m": 0.35,
            "is_local": False,
            "price_source": "api",
        }
        engine.reset_usage_tracking(pricing, model="meta/muse-ember-1.1", provider_id="openrouter")
        engine._merge_usage_snapshot(
            {
                "prompt_tokens": 380000,
                "completion_tokens": 120000,
                "cached_tokens": 90000,
                "reasoning_tokens": 70000,
                "requests": 180,
                "cost_usd": 0.062,
                "cost_source": "api_billing",
            }
        )
        engine._record_usage(
            10232,
            3559,
            3916,
            2195,
            stage_label="Корректура",
            api_cost_usd=0.0026,
        )
        snap = engine.get_usage_snapshot()
        self.assertAlmostEqual(snap["cost_usd"], 0.0646, places=6)
        self.assertEqual(snap["cost_source"], "api_billing")
        self.assertEqual(snap["requests"], 181)

    def test_log_error_writes_tech_detail_to_core_log(self):
        engine = eng_mod.FB2RepairEngineV2()
        with mock.patch.object(eng_mod.core.log, "error") as mock_err:
            engine._log("error", "human", detail="XSD detail")
        mock_err.assert_called_once()
        logged_msg = mock_err.call_args[0][0]
        self.assertIn("human", logged_msg)
        self.assertIn("XSD detail", logged_msg)


class TestCheckpointAndResumeV26(unittest.TestCase):
    def test_prelim_stats_not_doubled_when_snapshot_not_restored(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            fb2_path = td_path / "book.fb2"
            fb2_path.write_text(
                _wrap_fb2(body_inner="<section><p>Первый абзац,</p><p>второй абзац.</p></section>"),
                encoding="utf-8",
            )
            ckpt_dir = td_path / "ckpts"
            engine = eng_mod.FB2RepairEngineV2()
            resume_ckpt = {
                "completed_stages": ["encoding", "structure", "ocr"],
                "prelim_stats": {
                    "ocr_merged": 5,
                    "typography_fixed": 3,
                    "paragraphs_fixed": 2,
                    "headings_found": 1,
                    "metadata_restored": 1,
                },
                "offline_edits": [],
            }
            with (
                mock.patch.object(engine, "merge_ocr_pairs", return_value=0),
                mock.patch.object(engine, "detect_headings", return_value=0),
                mock.patch.object(engine, "restore_metadata", return_value=0),
            ):
                tree, enc = engine.load_and_clean(fb2_path, fix_encoding=False)
                stats = engine._run_pipeline(
                    fb2_path,
                    tree,
                    enc,
                    fix_encoding=False,
                    fix_structure=False,
                    fix_typography=False,
                    ai_metadata=False,
                    ai_headings=False,
                    ai_ocr=False,
                    ai_proofread=False,
                    use_ai=False,
                    base_url="",
                    model="",
                    checkpoint_dir=ckpt_dir,
                    resume_ckpt=resume_ckpt,
                    resume_skip_stages=[],
                    snapshot_restored=False,
                )
            self.assertEqual(stats["ocr_merged"], 0)
            self.assertEqual(stats["typography_fixed"], 0)
            self.assertEqual(stats["headings_found"], 0)

    def test_applied_map_preserves_original_before_on_second_edit(self):
        from lxml import etree

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "book.fb2"
            xml = _wrap_fb2(body_inner="<section><p>Првет мир!</p></section>")
            p.write_text(xml, encoding="utf-8")
            cp_dir = Path(td) / "ckpts"
            root = etree.fromstring(xml.encode("utf-8"))
            engine = eng_mod.FB2RepairEngineV2()

            def fake_batch(client, model, system, batch, **kwargs):
                return [
                    {
                        "item": batch[0],
                        "edits": [
                            {
                                "before": "Првет",
                                "after": "Привет",
                                "confidence": "confident",
                                "category": "опечатка",
                                "reason": "опечатка",
                            },
                            {
                                "before": "мир!",
                                "after": "мир.",
                                "confidence": "review",
                                "category": "пунктуация",
                                "reason": "пунктуация",
                            },
                        ],
                    }
                ]

            def fake_classify(base_para, ed, **kwargs):
                return "confident" if ed.get("before") == "Првет" else "review"

            with (
                mock.patch.object(engine, "_ask_proofread_batch_with_split", side_effect=fake_batch),
                mock.patch.object(engine._language_profile, "classify_edit_confidence", side_effect=fake_classify),
                mock.patch.object(
                    engine,
                    "_arbitrate_pending_edits_with_llm",
                    return_value=[("accept", "ok")],
                ),
            ):
                engine.proofread_text(
                    root,
                    mock.MagicMock(),
                    "test-model",
                    apply_live=True,
                    proofread_mode="full",
                    source_path=p,
                    checkpoint_dir=cp_dir,
                    verify_review_edits=False,
                    ai_arbiter_enabled=True,
                    arbiter_threshold=0,
                    clear_checkpoint_on_done=False,
                )

            ckpt_files = list(cp_dir.glob("*.json"))
            self.assertTrue(ckpt_files)
            loaded = json.loads(ckpt_files[0].read_text(encoding="utf-8"))
            self.assertIsNotNone(loaded)
            rec = next(iter((loaded.get("applied") or {}).values()), None)
            self.assertIsNotNone(rec)
            self.assertEqual(rec["before"], "Првет мир!")
            self.assertEqual(rec["after"], "Привет мир.")
            self.assertGreaterEqual(len(rec.get("edits") or []), 2)


class TestQueueAndParallelV26(unittest.TestCase):
    def test_settings_clamps_max_parallel_books(self):
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "settings.json"
            store = cfg.SettingsStoreV2(sp)
            s_low = store.save({"max_parallel_books": 0})
            self.assertEqual(s_low["max_parallel_books"], 0)  # 0 = Авто («умная очередь» подбирает по тарифу)
            self.assertEqual(store.save({"max_parallel_books": -4})["max_parallel_books"], 0)
            s_high = store.save({"max_parallel_books": 9})
            self.assertEqual(s_high["max_parallel_books"], 3)
            s_mid = store.save({"max_parallel_books": 2})
            self.assertEqual(s_mid["max_parallel_books"], 2)

    def _make_bridge(self, td: str) -> srv_state.StudioService:
        td_path = Path(td)
        return srv_state.StudioService(
            config_path=td_path / "settings.json",
            library_data_dir=td_path / "lib",
        )

    def test_add_paths_while_running_does_not_overwrite_active_id(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            f1 = td_path / "a.fb2"
            f2 = td_path / "b.fb2"
            f1.write_text(_wrap_fb2(), encoding="utf-8")
            f2.write_text(_wrap_fb2(), encoding="utf-8")
            svc = self._make_bridge(td)
            svc.add_paths([str(f1)])
            first_id = svc._active_id
            self.assertTrue(first_id)
            svc._running = True
            svc.add_paths([str(f2)])
            self.assertEqual(svc._active_id, first_id)

    def test_enqueue_items_adds_to_run_queue_ids(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            f1 = td_path / "a.fb2"
            f2 = td_path / "b.fb2"
            f1.write_text(_wrap_fb2(), encoding="utf-8")
            f2.write_text(_wrap_fb2(), encoding="utf-8")
            svc = self._make_bridge(td)
            res1 = svc.add_paths([str(f1), str(f2)])
            id1, id2 = res1["added_ids"]
            svc._running = True
            svc._run_queue_ids = [id1]
            svc._run_item_ids = {id1}
            svc._run_total = 1
            enq = svc.enqueue_items([id2])
            self.assertTrue(enq["ok"])
            self.assertEqual(enq["enqueued"], [id2])
            self.assertIn(id2, svc._run_queue_ids)
            self.assertEqual(enq["total"], 2)

    def test_open_item_folder_uses_invalid_path_on_error(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            src = td_path / "book.fb2"
            inv = td_path / "book_fixed_invalid.fb2"
            src.write_text(_wrap_fb2(), encoding="utf-8")
            inv.write_text(_wrap_fb2(), encoding="utf-8")
            svc = self._make_bridge(td)
            res = svc.add_paths([str(src)])
            iid = res["added_ids"][0]
            it = svc._items_by_id[iid]
            it["status"] = "error"
            it["stats"] = {"invalid_path": str(inv)}
            with mock.patch.object(svc, "_open_path_in_explorer", return_value=("", str(td_path))) as mock_exp:
                out = svc.open_item_folder(iid)
            self.assertTrue(out["ok"])
            mock_exp.assert_called_once_with(inv, select_file=True)

    def test_select_pending_items_runs_all_pending_even_when_done_exists(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            paths = []
            for name in ("done.fb2", "p1.fb2", "p2.fb2", "p3.fb2"):
                p = td_path / name
                p.write_text(_wrap_fb2(), encoding="utf-8")
                paths.append(str(p))
            svc = self._make_bridge(td)
            res = svc.add_paths(paths)
            id_done, id1, id2, id3 = res["added_ids"]
            svc._items_by_id[id_done]["status"] = "done"
            svc._active_id = id2
            selected = [it["id"] for it in svc._select_pending_items({})]
            self.assertEqual(selected, [id2, id1, id3])

    def test_enqueuing_during_restart_preserves_other_checkpoint(self):
        with tempfile.TemporaryDirectory() as td:
            paths = [Path(td) / name for name in ("first.fb2", "later.fb2")]
            for path in paths:
                path.write_text(_wrap_fb2(), encoding="utf-8")
            svc = self._make_bridge(td)
            first, later = svc.add_paths(list(map(str, paths)))["added_ids"]
            actions = []

            def process(engine, path, **kwargs):
                actions.append((Path(path).name, kwargs["checkpoint_action"]))
                if len(actions) == 1:
                    svc.enqueue_items([later])
                return {"status": "done", "result_xml": _wrap_fb2(), "original_xml": _wrap_fb2()}

            with (mock.patch.object(srv_state.bc.FB2RepairEngineV2, "process_file", new=process),
                  mock.patch.object(srv_state.bc, "clear_proofread_checkpoint") as clear):
                start = svc.start_processing({"item_ids": [first], "checkpoint_action": "restart",
                                              "use_ai": False, "max_parallel_books": 1})
                self.assertTrue(start["ok"], start)
                for _ in range(500):
                    if not svc._running:
                        break
                    threading.Event().wait(0.02)
                self.assertFalse(svc._running)
                # Windows может вернуть короткий алиас пути (RUNNER~1), поэтому сравниваем разрешённые пути.
                self.assertEqual([Path(c.args[0]).resolve() for c in clear.call_args_list],
                                 [p.resolve() for p in paths[:1]])
                self.assertEqual(actions, [("first.fb2", "restart"), ("later.fb2", "resume")])
            svc.flush_background_writes()

    def test_start_processing_parallel_3_books_with_item_ids(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            files = []
            for idx in range(4):
                fp = td_path / f"book_{idx}.fb2"
                fp.write_text(_wrap_fb2(), encoding="utf-8")
                files.append(str(fp))
            svc = self._make_bridge(td)
            res = svc.add_paths(files)
            ids = res["added_ids"]
            self.assertEqual(len(ids), 4)

            barrier = threading.Barrier(3, timeout=5.0)
            lock = threading.Lock()
            active = 0
            max_active = 0
            order: list[str] = []

            def fake_process_file(self_eng, path, **kwargs):
                nonlocal active, max_active
                name = Path(path).name
                with lock:
                    active += 1
                    max_active = max(max_active, active)
                    order.append(name)
                if name in ("book_0.fb2", "book_1.fb2", "book_2.fb2"):
                    barrier.wait()
                with lock:
                    active -= 1
                out_p = Path(path).with_name(Path(path).stem + "_fixed.fb2")
                out_p.write_text(_wrap_fb2(), encoding="utf-8")
                return {
                    "status": "done",
                    "fixed_path": str(out_p),
                    "used_ai": False,
                    "result_xml": _wrap_fb2(),
                    "original_xml": _wrap_fb2(),
                }

            with mock.patch.object(srv_state.bc.FB2RepairEngineV2, "process_file", new=fake_process_file):
                start_res = svc.start_processing(
                    {
                        "use_ai": False,
                        "max_parallel_books": 3,
                        "item_ids": ids,
                    }
                )
                self.assertTrue(start_res["ok"], start_res)
                import time as _t
                deadline = _t.monotonic() + 10.0
                while svc._running and _t.monotonic() < deadline:
                    _t.sleep(0.02)

            self.assertEqual(max_active, 3)
            self.assertEqual(len(order), 4)
            for iid in ids:
                self.assertEqual(svc._items_by_id[iid]["status"], "done")

    def test_done_book_unlocked_while_other_book_running(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            f_done = td_path / "done_book.fb2"
            f_run = td_path / "run_book.fb2"
            xml_done = _wrap_fb2(body_inner="<section><p>Исходный текст.</p></section>")
            f_done.write_text(xml_done, encoding="utf-8")
            f_run.write_text(_wrap_fb2(), encoding="utf-8")

            svc = self._make_bridge(td)
            svc.save_settings({"library_dir": str(td_path / "books"), "metadata_review_on_save": "off"})
            ids = svc.add_paths([str(f_done), str(f_run)])["added_ids"]
            done_id, run_id = ids[0], ids[1]

            done_it = svc._items_by_id[done_id]
            done_it["status"] = "done"
            done_it["save_target"] = str(td_path / "done_book_fixed.fb2")
            done_it["current_full_xml"] = xml_done
            done_it["editor_xml"] = xml_done
            done_it["edits"] = [
                {
                    "id": "e1",
                    "kind": "proofread",
                    "decision": "pending",
                    "p_idx": 0,
                    "before": "Исходный текст.",
                    "after": "Исправленный текст.",
                    "revertible": True,
                }
            ]

            svc._running = True
            svc._run_item_ids = {run_id}
            svc._active_run_ids = {run_id}
            svc._items_by_id[run_id]["status"] = "running"

            self.assertIsNone(svc._processing_block(done_id, "blocked"))
            dec_res = svc.set_edit_decision(done_id, "e1", "accepted")
            self.assertTrue(dec_res.get("ok"), dec_res)
            save_res = svc.save_item_edits(done_id, None)
            self.assertTrue(save_res.get("ok"), save_res)


class TestUiIntegrationV26(unittest.TestCase):
    def test_frontend_contains_v26_elements_and_calls(self):
        fe = STUDIO_DIR / "frontend"
        html_txt = (fe / "index.html").read_text(encoding="utf-8")
        css_txt = "\n".join(p.read_text(encoding="utf-8") for p in (fe / "css").glob("*.css"))
        js_txt = "\n".join(p.read_text(encoding="utf-8") for p in (fe / "js").glob("*.js"))

        self.assertIn('id="proc-det-usd"', html_txt)
        self.assertIn('id="parallel-books-seg"', html_txt)
        self.assertIn('id="res-error-box"', html_txt)
        self.assertIn(".lib-tile-dock", css_txt)
        self.assertIn("grid-template-columns: repeat(var(--cols, auto-fill), 148px);", css_txt)
        self.assertIn("flex-wrap: nowrap;", css_txt)
        self.assertIn("enqueue_items", js_txt)
        self.assertIn(".q-check", css_txt)
        self.assertIn("q-check", js_txt)
        self.assertIn("isActiveBookProcessing", js_txt)
        self.assertIn("expandedChapters", js_txt)
        self.assertIn("workspaceForceReview", js_txt)
        self.assertIn("item_ids", js_txt)
        self.assertIn('id="btn-queue-select"', html_txt)
        self.assertIn("is-selecting", css_txt)
        self.assertIn("is-selecting", js_txt)
        self.assertNotIn('status === "processing"', js_txt)
        metareview_js = (fe / "js" / "metareview.js").read_text(encoding="utf-8")
        self.assertIn("library:", metareview_js)


class TestMetadataAndLibraryMatchV26(unittest.TestCase):
    def test_clean_title_and_is_suspect_for_chapter_range(self):
        from app.core import metadata_fix as mfix

        c = mfix.clean_title("Новый вектор. Белая волна. 1-157")
        self.assertEqual(c.title, "Новый вектор. Белая волна")
        self.assertTrue(mfix.is_suspect("Новый вектор. Белая волна. 1-157", "Грошев Н.Г."))

    def test_normalize_author_nominative_and_safe_names(self):
        from app.core import metadata_fix as mfix

        self.assertEqual(mfix.normalize_author_nominative("Николая", "Грошев"), ("Николай", "Грошев"))
        for fn, ln in (
            ("Илья", "Ильин"),
            ("Никита", "Соколов"),
            ("Анна", "Грошева"),
            ("Александра", "Маринина"),
        ):
            self.assertEqual(mfix.normalize_author_nominative(fn, ln), (fn, ln))

    def test_find_library_author_match_unique_and_ambiguous(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            svc = srv_state.StudioService(
                config_path=td_path / "settings.json",
                library_data_dir=td_path / "lib",
            )
            with mock.patch.object(
                svc._library,
                "list_entries",
                return_value=[{"id": "1", "author": "Николай Грошев"}],
            ):
                self.assertEqual(svc._find_library_author_match("Грошев Н.Г."), "Николай Грошев")

            with mock.patch.object(
                svc._library,
                "list_entries",
                return_value=[
                    {"id": "1", "author": "Николай Грошев"},
                    {"id": "2", "author": "Наталья Грошев"},
                ],
            ):
                self.assertEqual(svc._find_library_author_match("Грошев Н.Г."), "")


if __name__ == "__main__":
    unittest.main()
