# -*- coding: utf-8 -*-
"""Тесты v2.5.2: сохранение промежуточных правок, saved_current в библиотеке, скроллбар и суффикс модели."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import web_ui as wu  # noqa: E402
from app.core import library as lib_store  # noqa: E402

NODE = shutil.which("node")
V25_CASES = Path(__file__).resolve().parent / "v25_frontend_cases.mjs"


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


def _pending_card(
    card_id: str,
    p_idx: int,
    span_before: str,
    span_after: str,
    before: str,
    after: str,
) -> dict:
    return {
        "id": card_id,
        "kind": "proofread",
        "decision": "pending",
        "revertible": True,
        "p_idx": p_idx,
        "span_before": span_before,
        "span_after": span_after,
        "before": before,
        "after": after,
        "chapter": "Глава 1",
        "reason": "Спорная правка",
    }


class SavedStateLibraryV25Tests(unittest.TestCase):
    def _make_bridge(self, tmp_path: Path, src_text: str):
        src = tmp_path / "book.fb2"
        src.write_text(src_text, encoding="utf-8")
        bridge = wu.WebBridge(
            config_path=tmp_path / "cfg.json",
            library_data_dir=tmp_path / "lib",
        )
        bridge.save_settings({"library_dir": str(tmp_path / "books"), "metadata_review_on_save": "off"})
        added = bridge.add_paths([str(src)])
        item_id = added["active_id"]
        item = bridge._items_by_id[item_id]
        item["status"] = "done"
        item["status_label"] = "Готово"
        item["save_target"] = ""  # итоговый файл ещё не записан: его создаст «Сохранить»
        return bridge, item_id, item, tmp_path / "books"

    def test_intermediate_save_with_pending_updates_file_and_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bridge, item_id, item, books_root = self._make_bridge(tmp_path, _simple_fb2())

            first_res = bridge.edit_paragraph(
                item_id, 0, "Правка вручную для проверки промежуточного сохранения."
            )
            self.assertTrue(first_res["ok"])

            item["edits"].append(
                _pending_card(
                    "pending_1",
                    1,
                    "Второй",
                    "Другой",
                    "Второй обычный абзац книги с достаточным количеством слов.",
                    "Другой обычный абзац книги с достаточным количеством слов.",
                )
            )
            item.setdefault("_applied_decisions", {})["pending_1"] = "pending"
            bridge._save_item_to_library(item)

            entry_before = next(e for e in bridge._list_library() if e["id"] == item["library_id"])
            self.assertEqual(entry_before["pending_review_count"], 1)
            self.assertEqual(entry_before["accepted_count"], 1)
            self.assertTrue(entry_before["unsaved"])
            self.assertFalse(entry_before["file_saved"])
            self.assertFalse(entry_before["saved_current"])

            save_res = bridge.save_item_edits(item_id, None)
            self.assertTrue(save_res["ok"], save_res)
            out_path = Path(save_res["path"])
            self.assertTrue(out_path.is_file())
            self.assertTrue(out_path.is_relative_to(books_root))

            saved_text = out_path.read_text(encoding="utf-8")
            self.assertIn("Правка вручную для проверки промежуточного сохранения.", saved_text)
            self.assertNotIn("Другой обычный абзац", saved_text)

            self.assertEqual(save_res["preview"]["pending_review_count"], 1)
            self.assertFalse(save_res["preview"]["unsaved"])
            self.assertTrue(save_res["preview"]["saved_current"])

            entry_after = next(e for e in save_res["library"] if e["id"] == item["library_id"])
            self.assertEqual(entry_after["pending_review_count"], 1)
            self.assertGreaterEqual(entry_after["accepted_count"], 1)
            self.assertFalse(entry_after["unsaved"])
            self.assertTrue(entry_after["file_saved"])
            self.assertTrue(entry_after["saved_current"])

    def test_accept_all_pending_updates_library_counts_and_saved_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bridge, item_id, item, books_root = self._make_bridge(tmp_path, _simple_fb2())

            item["edits"] = [
                _pending_card(
                    "pending_1",
                    0,
                    "книги",
                    "книги!",
                    "Первый обычный абзац книги с достаточным количеством слов.",
                    "Первый обычный абзац книги! с достаточным количеством слов.",
                ),
                _pending_card(
                    "pending_2",
                    1,
                    "Второй",
                    "Другой",
                    "Второй обычный абзац книги с достаточным количеством слов.",
                    "Другой обычный абзац книги с достаточным количеством слов.",
                ),
            ]
            item["_applied_decisions"] = {"pending_1": "pending", "pending_2": "pending"}
            bridge._save_item_to_library(item)

            res = bridge.accept_all_pending(item_id, "all", "")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["pending_review_count"], 0)
            self.assertEqual(res["counts"]["pending"], 0)
            self.assertEqual(res["counts"]["accepted"], 2)
            self.assertTrue(item.get("_unsaved"))
            self.assertEqual(bridge._serialize_queue_item(item)["pending_review_count"], 0)

            entry_mid = next(e for e in res["library"] if e["id"] == item["library_id"])
            self.assertEqual(entry_mid["pending_review_count"], 0)
            self.assertTrue(entry_mid["unsaved"])
            self.assertFalse(entry_mid["saved_current"])

            save_res = bridge.save_item_edits(item_id, None)
            self.assertTrue(save_res["ok"], save_res)
            out_path = Path(save_res["path"])
            saved_text = out_path.read_text(encoding="utf-8")
            self.assertIn("книги!", saved_text)
            self.assertIn("Другой обычный абзац", saved_text)

            entry_after = next(e for e in save_res["library"] if e["id"] == item["library_id"])
            self.assertEqual(entry_after["pending_review_count"], 0)
            self.assertFalse(entry_after["unsaved"])
            self.assertTrue(entry_after["file_saved"])
            self.assertTrue(entry_after["saved_current"])

    def test_bulk_decision_marks_unsaved(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bridge, item_id, item, _out_path = self._make_bridge(tmp_path, _simple_fb2())
            item["edits"] = [
                _pending_card(
                    "pending_1",
                    0,
                    "книги",
                    "книги!",
                    "Первый обычный абзац книги с достаточным количеством слов.",
                    "Первый обычный абзац книги! с достаточным количеством слов.",
                )
            ]
            item["_applied_decisions"] = {"pending_1": "pending"}

            res = bridge.set_edits_decision_bulk(item_id, ["pending_1"], "accepted")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["updated"], 1)
            self.assertTrue(item.get("_unsaved"))
            entry = next(e for e in res["library"] if e["id"] == item["library_id"])
            self.assertTrue(entry["unsaved"])
            self.assertFalse(entry["saved_current"])

    def test_library_annotate_saved_current_for_old_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            out_file = data_dir / "book.fb2"
            out_file.write_text("<FictionBook/>", encoding="utf-8")
            store = lib_store.LibraryStore(data_dir)
            store.upsert_entry({
                "id": "lib_old",
                "title": "Старая запись",
                "output_path": str(out_file),
            })
            store.upsert_entry({
                "id": "lib_unsaved",
                "title": "Несохранённая запись",
                "output_path": str(out_file),
                "unsaved": True,
            })
            entries = {e["id"]: e for e in store.list_entries()}
            self.assertTrue(entries["lib_old"]["file_saved"])
            self.assertTrue(entries["lib_old"]["saved_current"])
            self.assertTrue(entries["lib_unsaved"]["file_saved"])
            self.assertFalse(entries["lib_unsaved"]["saved_current"])


class LibraryViewSettingTests(unittest.TestCase):
    """Этап 2 UI: вид библиотеки (list/grid) хранится как аддитивное поле настроек."""

    def test_library_view_default_and_sanitize(self):
        from app.core.config import DEFAULT_SETTINGS_V2, SettingsStoreV2

        self.assertEqual(DEFAULT_SETTINGS_V2.get("library_view"), "list")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "settings_v2.json"
            # Старый файл без поля: безопасное значение по умолчанию
            path.write_text("{}", encoding="utf-8")
            store = SettingsStoreV2(path)
            self.assertEqual(store.load().get("library_view"), "list")
            self.assertEqual(store.save({"library_view": "grid"}).get("library_view"), "grid")
            self.assertEqual(SettingsStoreV2(path).load().get("library_view"), "grid")
            # Мусор приводится к «list»
            self.assertEqual(store.save({"library_view": "carousel"}).get("library_view"), "list")


class FrontendV25ContractTests(unittest.TestCase):
    @staticmethod
    def _read(rel: str) -> str:
        return (STUDIO_DIR / rel).read_text(encoding="utf-8")

    def test_library_list_grid_and_drop_window_contract(self):
        html = self._read("frontend/index.html")
        main_js = self._read("frontend/js/main.js")
        lib_css = self._read("frontend/css/library-settings.css")
        # Верхняя полоса «Перетащите ещё книги» убрана; добавление — кнопка в шапке библиотеки
        self.assertNotIn("hero-compact-line", html)
        self.assertIn('id="btn-lib-add"', html)
        # Вид списка/сетки и иконки группировки
        self.assertIn('data-lib-view="list"', html)
        self.assertIn('data-lib-view="grid"', html)
        self.assertIn("library_view", main_js)
        for marker in (".lib-row", ".lib-tile", ".lib-cover[data-tone", ".lib-author-body", "grid-template-rows: 0fr", ".lib-progress"):
            self.assertIn(marker, lib_css)
        # Нулевые вкладки скрываются, оверлей перетаскивания работает над всем окном
        self.assertIn("btn.hidden = key !== \"all\" && n === 0", main_js)
        self.assertIn("state.library.length > 0", main_js)

    def test_save_now_and_library_badges_contract(self):
        html = self._read("frontend/index.html")
        main_js = self._read("frontend/js/main.js")
        review_js = self._read("frontend/js/review.js")
        lib_css = self._read("frontend/css/library-settings.css")

        # Этап 2 (черновик → финализация): «Сохранить сейчас» убрана, кнопка сохранения одна.
        self.assertNotIn('id="btn-save-now"', html)
        self.assertNotIn("btn-save-now", main_js)
        ru_js = self._read("frontend/js/locales/ru.js")
        for marker in (
            "saved_current",
            't("lib.statusUnsaved")',
            "is-unsaved",
            "res.library",
            "renderLibraryShelf",
            "pendingCount",
        ):
            self.assertIn(marker, main_js)
        self.assertIn("Не сохранено", ru_js)
        self.assertIn("syncActiveQueueReviewCount", review_js)
        self.assertIn("syncActiveBookHeader", review_js)
        # Нормальные состояния («Сохранено», «Готово») на карточке не показываются
        self.assertNotIn("lib-status-pill is-saved", main_js)
        self.assertIn(".status-label.is-warn", self._read("frontend/css/base.css"))

    def test_library_filter_counts_sync_contract(self):
        main_js = self._read("frontend/js/main.js")
        # Счётчики и отбор используют одни и те же условия, проверенные в ui_feedback_cases.mjs.
        self.assertIn("Object.entries(libraryFilters)", main_js)
        self.assertIn("variants.some(matches)", main_js)
        self.assertIn("libraryFilters[state.libFilter](e)", main_js)
        self.assertIn('data-lib-filter="draft"', self._read("frontend/index.html"))

    def test_left_sidebar_scrollbar_and_density_contract(self):
        layout_css = self._read("frontend/css/layout.css")
        for marker in (
            ".sidebar ::-webkit-scrollbar",
            "width: 6px",
            "var(--tint-1)",
            "padding: 0 2px 4px 0;",
            "scrollbar-gutter: stable;",
            "padding: 10px 12px;",
            "gap: 6px;",
            "padding: 6px 4px;",  # сегменты сценария
            "padding: var(--sp-2) var(--sp-2) var(--sp-2) var(--sp-3);",  # строка очереди
        ):
            self.assertIn(marker, layout_css)

    def test_model_badge_width_and_suffix_contract(self):
        lib_css = self._read("frontend/css/library-settings.css")
        utils_js = self._read("frontend/js/utils.js")
        self.assertIn("max-width: 200px", self._read("frontend/css/base.css"))
        self.assertIn("const maxLen = 28;", utils_js)
        self.assertIn("suffixMatch", utils_js)
        self.assertIn("${cut}…${suffix}", utils_js)

    def test_frontend_v25_cases_with_node(self):
        if not NODE or not V25_CASES.is_file():
            self.skipTest("Node.js недоступен")
        proc = subprocess.run(
            [NODE, str(V25_CASES)],
            cwd=str(STUDIO_DIR.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("v25_frontend: ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
