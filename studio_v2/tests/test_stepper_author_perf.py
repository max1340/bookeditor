# -*- coding: utf-8 -*-
"""Тесты степпера этапов, нормализации автора и производительности массовых правок."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from lxml import etree

STUDIO_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = STUDIO_DIR.parent
for _p in (str(STUDIO_DIR), str(ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import backend_core as bc  # noqa: E402
import web_ui as wu  # noqa: E402
from app.core import library as lib_store  # noqa: E402
from app.core.formats import preview as pv  # noqa: E402
from app.server import state as state_mod  # noqa: E402

NS = "http://www.gribuser.ru/xml/fictionbook/2.0"
NODE = shutil.which("node")
CASES = Path(__file__).resolve().parent / "stepper_author_cases.mjs"


def _fb2(
    *,
    title: str = "Книга",
    first_name: str = "Иван",
    last_name: str = "Иванов",
    paragraphs: list[str] | None = None,
) -> str:
    paras = paragraphs or [
        "Первый обычный абзац книги с достаточным количеством слов.",
        "Второй обычный абзац книги с достаточным количеством слов.",
    ]
    body = "".join(f"<p>{p}</p>" for p in paras)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<FictionBook xmlns="{NS}">\n'
        "  <description><title-info>"
        "<genre>prose_classic</genre>"
        f"<author><first-name>{first_name}</first-name><last-name>{last_name}</last-name></author>"
        f"<book-title>{title}</book-title><lang>ru</lang>"
        "</title-info></description>\n"
        f"  <body><section><title><p>Глава 1</p></title>{body}</section></body>\n"
        "</FictionBook>\n"
    )


def _make_bridge(tmp_path: Path, fb2_text: str | None = None):
    src = tmp_path / "book.fb2"
    src.write_text(fb2_text or _fb2(), encoding="utf-8")
    bridge = wu.WebBridge(
        config_path=tmp_path / "cfg.json",
        library_data_dir=tmp_path / "lib",
    )
    added = bridge.add_paths([str(src)])
    item_id = added["active_id"]
    item = bridge._items_by_id[item_id]
    return bridge, item_id, item, src


def _edit_card(idx: int, decision: str = "pending") -> dict:
    return {
        "id": f"ed_{idx}",
        "kind": "proofread",
        "decision": decision,
        "revertible": True,
        "p_idx": 0,
        "span_before": "Первый",
        "span_after": "Второй",
        "before": "Первый обычный абзац книги с достаточным количеством слов.",
        "after": "Второй обычный абзац книги с достаточным количеством слов.",
        "chapter": "Глава 1",
        "reason": "Спорная правка",
    }


class StepperStageStatesTests(unittest.TestCase):
    def test_done_item_preview_and_queue_include_stage_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _item_id, item, _src = _make_bridge(Path(tmp))
            item["status"] = "done"
            item["status_label"] = "Готово"
            item["stage_states"] = {
                "encoding": "done",
                "structure": "done",
                "ocr": "skipped",
                "save": "done",
            }
            item["completed_stages"] = ["encoding", "structure", "save"]
            item["enabled_stages"] = ["encoding", "structure", "save"]

            queued = bridge._serialize_queue_item(item)
            self.assertEqual(queued["stage_states"], item["stage_states"])
            self.assertEqual(queued["completed_stages"], item["completed_stages"])
            self.assertEqual(queued["enabled_stages"], item["enabled_stages"])

            preview = bridge._build_preview_payload(item)
            self.assertEqual(preview["stage_states"], item["stage_states"])
            self.assertEqual(preview["completed_stages"], item["completed_stages"])
            self.assertEqual(preview["enabled_stages"], item["enabled_stages"])

    def test_skipped_stage_recorded_in_stage_states(self):
        class FakeEngine:
            def __init__(self, on_log=None, on_progress=None, stop_event=None,
                         on_preview=None, on_event=None, usage_sink=None):
                self.on_event = on_event

            @staticmethod
            def _empty_usage_totals(model_pricing=None, model="", provider_id=""):
                return {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "cached_tokens": 0,
                    "reasoning_tokens": 0,
                    "total_tokens": 0,
                    "requests": 0,
                    "cost_usd": 0.0,
                }

            @staticmethod
            def build_structure(root):
                return []

            def process_file(self, path, **kwargs):
                if self.on_event:
                    self.on_event({"type": "stage", "stage_id": "ocr", "state": "skipped"})
                    self.on_event({"type": "stage", "stage_id": "encoding", "state": "done"})
                return {
                    "status": "done",
                    "fixed_path": None,
                    "used_ai": False,
                    "paragraphs_fixed": 0,
                    "headings_found": 0,
                    "ocr_merged": 0,
                    "broken_links_removed": 0,
                    "metadata_restored": 0,
                    "typography_fixed": 0,
                    "text_corrected": 0,
                }

        with tempfile.TemporaryDirectory() as tmp:
            bridge, item_id, item, _src = _make_bridge(Path(tmp))
            with mock.patch.object(state_mod.bc, "FB2RepairEngineV2", FakeEngine):
                res = bridge.start_processing({"use_ai": False, "item_id": item_id})
                self.assertTrue(res["ok"], res)
                deadline = time.time() + 10.0
                while bridge._running and time.time() < deadline:
                    time.sleep(0.02)
            self.assertFalse(bridge._running, "фоновый воркер не завершился")
            self.assertEqual(item.get("stage_states", {}).get("ocr"), "skipped")
            self.assertEqual(item.get("stage_states", {}).get("encoding"), "done")
            self.assertIn("encoding", item.get("completed_stages") or [])

    def test_library_roundtrip_preserves_stage_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bridge, _item_id, item, src = _make_bridge(tmp_path)
            item["status"] = "done"
            item["status_label"] = "Готово"
            item["save_target"] = str(src)
            item["stage_states"] = {
                "encoding": "done",
                "structure": "done",
                "ocr": "skipped",
                "save": "done",
            }
            item["completed_stages"] = ["encoding", "structure", "save"]
            item["enabled_stages"] = ["encoding", "structure", "save"]
            bridge._save_item_to_library(item)
            entry_id = item["library_id"]
            self.assertTrue(entry_id)

            bridge2 = wu.WebBridge(
                config_path=tmp_path / "cfg2.json",
                library_data_dir=tmp_path / "lib",
            )
            res = bridge2.open_from_library(entry_id)
            self.assertTrue(res["ok"], res)
            preview = res["preview"]
            self.assertEqual(preview["stage_states"], item["stage_states"])
            self.assertEqual(preview["completed_stages"], item["completed_stages"])
            self.assertEqual(preview["enabled_stages"], item["enabled_stages"])

    def test_legacy_library_entry_without_stage_states_opens_as_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "legacy.fb2"
            src.write_text(_fb2(title="Старая книга"), encoding="utf-8")
            lib_dir = tmp_path / "lib"
            store = lib_store.LibraryStore(lib_dir)
            entry_id = "lib_legacy_no_stages"
            store.upsert_entry({
                "id": entry_id,
                "source_path": str(src),
                "output_path": str(src),
                "title": "Старая книга",
                "author": "Иван Иванов",
                "status": "done",
                "updated_at": time.time(),
            })
            bridge = wu.WebBridge(
                config_path=tmp_path / "cfg.json",
                library_data_dir=lib_dir,
            )
            res = bridge.open_from_library(entry_id)
            self.assertTrue(res["ok"], res)
            preview = res["preview"]
            self.assertEqual(preview["status"], "done")
            self.assertEqual(preview["stage_states"], {})
            self.assertEqual(preview["completed_stages"], [])
            self.assertEqual(preview["enabled_stages"], [])


class AuthorNormalizationTests(unittest.TestCase):
    def test_reader_compare_and_blocks_normalize_unknown_author(self):
        xml = _fb2(title="Книга без автора", first_name="Unknown", last_name="Unknown")
        root = etree.fromstring(xml.encode("utf-8"))

        html = bc.render_fb2_html(root)
        self.assertIn("Без автора", html)
        self.assertNotIn("Unknown Unknown", html)

        blocks = pv.render_fb2_blocks(root)
        joined = "".join(text for text, _tags in blocks)
        self.assertIn("Без автора", joined)
        self.assertNotIn("Unknown Unknown", joined)

        compare_blocks = bc._extract_compare_blocks(root, {})
        compare_text = " ".join(b[1] for b in compare_blocks)
        self.assertIn("Без автора", compare_text)
        self.assertNotIn("Unknown Unknown", compare_text)

        compare = bc.build_book_compare_html(root, root)
        self.assertIn("Без автора", compare["html"])
        self.assertNotIn("Unknown Unknown", compare["html"])

    def test_raw_author_and_metadata_unchanged(self):
        xml = _fb2(first_name="Unknown", last_name="Unknown")
        root = etree.fromstring(xml.encode("utf-8"))
        meta = pv.extract_metadata(root)
        self.assertEqual(meta["first_name"], "Unknown")
        self.assertEqual(meta["last_name"], "Unknown")
        self.assertEqual(meta["author_display"], "Без автора")

        with tempfile.TemporaryDirectory() as tmp:
            bridge, _item_id, item, _src = _make_bridge(Path(tmp), xml)
            item["book_author"] = "Unknown Unknown"
            queued = bridge._serialize_queue_item(item)
            self.assertEqual(queued["book_author"], "Unknown Unknown")
            self.assertEqual(queued["book_author_display"], "Без автора")
            preview = bridge._build_preview_payload(item)
            self.assertEqual(preview["book_author"], "Unknown Unknown")
            self.assertEqual(preview["book_author_display"], "Без автора")


class BulkEditsPerformanceTests(unittest.TestCase):
    def test_accept_edits_batch_returns_counts_without_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, item_id, item, _src = _make_bridge(Path(tmp))
            item["status"] = "done"
            item["library_id"] = "lib_perf_test"
            edits = [_edit_card(i) for i in range(5000)]
            item["edits"] = edits
            item["_applied_decisions"] = {c["id"]: "pending" for c in edits}
            ids = [c["id"] for c in edits]

            with mock.patch.object(
                bridge, "_save_item_to_library", wraps=bridge._save_item_to_library
            ) as save_mock, mock.patch.object(bridge, "_schedule_lib_sync") as sched_mock:
                try:
                    res = bridge.accept_edits_batch(item_id, ids, "accepted")
                    self.assertTrue(res["ok"], res)
                    self.assertNotIn("preview", res)
                    self.assertEqual(res["counts"]["total"], 5000)
                    self.assertEqual(res["counts"]["accepted"], 5000)
                    self.assertEqual(res["counts"]["pending"], 0)
                    self.assertEqual(res["updated"], 5000)
                    self.assertEqual(res["pending_review_count"], 0)
                    self.assertTrue(save_mock.called)
                    for call in save_mock.call_args_list:
                        self.assertFalse(
                            call.kwargs.get("write_session", True),
                            "синхронная gzip-запись сессии не должна выполняться",
                        )
                    sched_mock.assert_called_once()
                    with state_mod._PENDING_SESSION_LOCK:
                        self.assertIn("lib_perf_test", state_mod._PENDING_SESSION_FLUSH)
                finally:
                    with state_mod._PENDING_SESSION_LOCK:
                        state_mod._PENDING_SESSION_FLUSH.pop("lib_perf_test", None)

    def test_serialize_queue_item_pending_count_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, item_id, item, _src = _make_bridge(Path(tmp))
            item["status"] = "done"
            edits = [_edit_card(i) for i in range(20)]
            item["edits"] = edits
            item["_applied_decisions"] = {c["id"]: "pending" for c in edits}
            with mock.patch.object(bridge, "_schedule_lib_sync"):
                bridge.accept_edits_batch(
                    item_id, [f"ed_{i}" for i in range(10)], "accepted"
                )
                bridge.accept_edits_batch(
                    item_id, [f"ed_{i}" for i in range(10, 15)], "rejected"
                )
            actual_pending = sum(
                1 for c in item["edits"] if c.get("decision") == "pending"
            )
            self.assertEqual(actual_pending, 5)
            queued = bridge._serialize_queue_item(item)
            self.assertEqual(queued["pending_review_count"], actual_pending)

    def test_set_edit_decision_default_contract_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, item_id, item, _src = _make_bridge(Path(tmp))
            card = _edit_card(1, decision="pending")
            item["edits"] = [card]
            item["_applied_decisions"] = {card["id"]: "pending"}
            with mock.patch.object(bridge, "_schedule_lib_sync"):
                res = bridge.set_edit_decision(item_id, card["id"], "accepted")
            self.assertTrue(res["ok"], res)
            self.assertIn("preview", res)
            self.assertIn("editor_xml", res["preview"])
            self.assertTrue(res["preview"]["editor_xml"])


@unittest.skipUnless(NODE and CASES.is_file(), "Node.js недоступен — JS-проверка пропущена")
class StepperAuthorNodeTests(unittest.TestCase):
    def test_stepper_author_cases(self):
        proc = subprocess.run(
            [NODE, str(CASES)],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(
            proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
        self.assertIn("stepper_author: ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
