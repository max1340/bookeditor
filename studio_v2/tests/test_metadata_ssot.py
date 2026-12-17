# -*- coding: utf-8 -*-
"""Этап 1: единый паспорт книги (SSOT).

Правка названия/автора/серии из библиотеки сразу видна в файле, в ``editor_xml``, в сохранённой
сессии, в окне «Данные книги» и в имени папки; три режима окна при сохранении; миграция
настроек v2 → v3 и запрет правки книги, которая сейчас обрабатывается.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from app.core import config  # noqa: E402
from app.core import metadata_fix as mfix  # noqa: E402
from app.core.formats import fb2_meta  # noqa: E402
from lxml import etree  # noqa: E402
from test_metadata_review import FULL_AUTHOR, _fb2  # noqa: E402

VALUES = {"title": "Зона дремлет", "author": "Николай Грошев", "series": "Новый вектор", "series_no": 9}


class NeedsReviewModesTests(unittest.TestCase):
    PROP = mfix.Proposal(title="Зона дремлет", first_name="", last_name="", series="", series_no=None)

    def test_off_never_asks(self):
        self.assertEqual(mfix.needs_review({"title": "x_y_z", "author": ""}, self.PROP, mode="off"), (False, "off"))

    def test_unverified_asks_only_when_something_to_check(self):
        good = {"title": "Нормальная книга", "author": "Иван Петров"}
        self.assertEqual(mfix.needs_review(good, None, mode="unverified"), (False, "none"))
        self.assertEqual(mfix.needs_review(good, self.PROP, mode="unverified"), (True, "proposal"))
        self.assertEqual(mfix.needs_review(good, self.PROP, mode="unverified", verified=True), (False, "verified"))
        # прежнее значение настроек «ask» ведёт себя как «unverified»
        self.assertEqual(mfix.needs_review(good, self.PROP, mode="ask", verified=True), (False, "verified"))

    def test_always_asks_even_when_verified_and_clean(self):
        good = {"title": "Нормальная книга", "author": "Иван Петров"}
        self.assertEqual(mfix.needs_review(good, None, mode="always", verified=True), (True, "always"))
        self.assertEqual(mfix.needs_review(good, self.PROP, mode="always", verified=True), (True, "proposal"))


class SettingsMigrationTests(unittest.TestCase):
    def test_defaults_v3(self):
        d = config.DEFAULT_SETTINGS_V2
        self.assertEqual(config.CURRENT_SETTINGS_VERSION, 3)
        self.assertEqual(d["metadata_review_on_save"], "unverified")
        self.assertIs(d["metadata_write_to_file"], True)
        self.assertIs(d["auto_audit_queue_metadata"], True)

    def test_v2_file_migrates_on_read_without_data_loss(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "settings.json"
            old = {"settings_version": 2, "metadata_review_on_save": "ask", "metadata_write_to_file": False,
                   "library_view": "grid", "timeout": 200, "ui_lang": "ru", "custom_dictionary": ["Велес"]}
            path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
            before = path.read_bytes()
            store = config.SettingsStoreV2(path)
            loaded = store.load()
            self.assertEqual(loaded["settings_version"], 3)
            self.assertEqual(loaded["metadata_review_on_save"], "unverified")
            self.assertIs(loaded["metadata_write_to_file"], True)
            self.assertIs(loaded["auto_audit_queue_metadata"], True)
            self.assertEqual((loaded["library_view"], loaded["timeout"], loaded["custom_dictionary"]),
                             ("grid", 200, ["Велес"]))
            self.assertEqual(path.read_bytes(), before)  # на диск — при следующем сохранении
            store.save({"metadata_review_on_save": "always"})
            on_disk = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual((on_disk["settings_version"], on_disk["metadata_review_on_save"],
                              on_disk["metadata_write_to_file"]), (3, "always", True))

    def test_off_and_audit_flag_kept(self):
        s = config.SettingsStoreV2._sanitize({"metadata_review_on_save": "off", "auto_audit_queue_metadata": False})
        self.assertEqual(s["metadata_review_on_save"], "off")
        self.assertIs(s["auto_audit_queue_metadata"], False)
        self.assertEqual(config.SettingsStoreV2._sanitize({"metadata_review_on_save": 5})["metadata_review_on_save"],
                         "unverified")


class PassportServiceTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name).resolve()
        import web_ui as wu

        self.bridge = wu.WebBridge(config_path=self.tmp / "cfg.json", library_data_dir=self.tmp / "lib")
        self.lib_root = self.tmp / "Библиотека"
        self.bridge._settings = self.bridge._store.save({"library_dir": str(self.lib_root)})

    def tearDown(self):
        self._td.cleanup()

    def _saved_book(self, name="9_Zona_dremlet-spcs_me.fb2", text=None):
        src = self.tmp / name
        src.write_text(text or _fb2(), encoding="utf-8")
        added = self.bridge.add_paths([str(src)])
        item_id = next(q["id"] for q in added["queue"] if self.bridge._items_by_id[q["id"]]["path"] == str(src))
        item = self.bridge._items_by_id[item_id]
        item["status"] = "done"
        res = self.bridge.save_item_edits(item_id, None, "library")
        self.assertTrue(res["ok"], res)
        return item_id, item, Path(res["path"])

    def _title_info(self, path: Path) -> dict:
        return fb2_meta.read_title_info(etree.fromstring(path.read_bytes()))

    def test_library_edit_updates_file_xml_session_dialog_and_folder(self):
        b = self.bridge
        item_id, item, out = self._saved_book()
        lib_id = item["library_id"]
        self.assertEqual(out.parent.parent.name, "Unknown Unknown")
        b.get_metadata_proposal(item_id)
        self.assertIn("_meta_proposal", item)                       # кэш предложения построен
        res = b.edit_library_book_metadata(lib_id, dict(VALUES))
        self.assertTrue(res["ok"] and res["changed"] and res["file_written"], res)
        self.assertTrue(res["relocated"])
        entry = b._library.get_entry(lib_id)
        new_out = Path(entry["output_path"])
        self.assertEqual(new_out, self.lib_root / "Николай Грошев" / "Зона дремлет" / "Зона дремлет_fixed.fb2")
        self.assertFalse(out.exists())
        self.assertFalse((self.lib_root / "Unknown Unknown").exists())
        # файл
        info = self._title_info(new_out)
        self.assertEqual((info["title"], info["author"], info["series"], info["series_no"]),
                         ("Зона дремлет", "Николай Грошев", "Новый вектор", 9))
        # открытая книга и сессия
        self.assertNotIn("_meta_proposal", item)
        cur = fb2_meta.read_title_info(b._editor_root(item))
        self.assertEqual((cur["title"], cur["author"]), ("Зона дремлет", "Николай Грошев"))
        self.assertEqual((item["book_title"], item["book_author"]), ("Зона дремлет", "Николай Грошев"))
        self.assertEqual(Path(item["save_target"]), new_out)
        self.assertFalse(item["_unsaved"])
        sess = b._library.load_session(lib_id)
        self.assertIn("Николай", sess["editor_xml"])
        self.assertIn("Зона дремлет", sess["editor_xml"])
        # паспорт подтверждён; окно «Данные книги» видит новые значения
        self.assertTrue(entry["metadata_verified"])
        self.assertEqual(b.get_metadata_proposal(item_id)["reason"], "verified")
        b._settings = b._store.save({"metadata_review_on_save": "always"})
        prop = b.get_metadata_proposal(item_id)
        self.assertTrue(prop["needs_review"], prop)
        self.assertEqual(prop["fields"]["title"]["current"], "Зона дремлет")
        self.assertEqual(prop["fields"]["author"]["current"], "Николай Грошев")
        self.assertEqual(prop["fields"]["series"]["current"], "Новый вектор")
        # обычное сохранение — в ту же папку, без новых папок
        again = b.save_item_edits(item_id, None, "library")
        self.assertTrue(again["ok"], again)
        self.assertEqual(Path(again["path"]), new_out)
        self.assertEqual(sorted(p.name for p in self.lib_root.iterdir()), ["Николай Грошев"])

    def test_revert_follows_passport_and_resets_verification(self):
        b = self.bridge
        item_id, item, out = self._saved_book()
        lib_id = item["library_id"]
        original = out.read_bytes()
        self.assertTrue(b.edit_library_book_metadata(lib_id, dict(VALUES))["ok"])
        rev = b.revert_metadata_fix(lib_id)
        self.assertTrue(rev["ok"], rev)
        entry = b._library.get_entry(lib_id)
        back = Path(entry["output_path"])
        self.assertEqual(back.parent, out.parent)                   # папка снова по исходным данным
        self.assertEqual(back.read_bytes(), original)
        self.assertFalse(entry["metadata_verified"])
        self.assertFalse(item["metadata_verified"])
        self.assertEqual(sorted(p.name for p in self.lib_root.iterdir()), ["Unknown Unknown"])

    def test_processing_book_is_not_edited(self):
        b = self.bridge
        item_id, item, out = self._saved_book()
        lib_id = item["library_id"]
        before = out.read_bytes()
        b._running = True
        b._run_item_ids = {item_id}
        try:
            res = b.edit_library_book_metadata(lib_id, dict(VALUES))
            self.assertFalse(res["ok"])
            direct = b._apply_one_metadata_fix(lib_id, {"title": "Другое", "method": "user"})
            self.assertEqual(direct["code"], "processing")
        finally:
            b._running = False
            b._run_item_ids = set()
        self.assertEqual(out.read_bytes(), before)
        entry = b._library.get_entry(lib_id)
        self.assertNotIn("metadata_fix", entry)
        self.assertFalse(entry["metadata_verified"])

    def test_unsaved_book_gets_passport_in_xml_and_file_on_next_save(self):
        b = self.bridge
        item_id, item, out = self._saved_book()
        lib_id = item["library_id"]
        b.edit_paragraph(item_id, 1, "Несохранённая правка абзаца.")
        b._save_item_to_library(item)
        res = b.edit_library_book_metadata(lib_id, dict(VALUES))
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["file_written"])
        self.assertIn("не записано", res["message"])
        self.assertTrue(item["_unsaved"])
        self.assertIn("Зона дремлет", item["editor_xml"])
        saved = b.save_item_edits(item_id, None, "library")
        self.assertTrue(saved["ok"], saved)
        info = self._title_info(Path(saved["path"]))
        self.assertEqual((info["title"], info["author"]), ("Зона дремлет", "Николай Грошев"))
        self.assertIn("Несохранённая правка абзаца.", Path(saved["path"]).read_text(encoding="utf-8"))
        self.assertEqual(sorted(p.name for p in self.lib_root.iterdir()), ["Николай Грошев"])

    def test_review_modes_in_service(self):
        b = self.bridge
        item_id, item, _out = self._saved_book(name="good.fb2", text=_fb2(title="Нормальная книга", author=FULL_AUTHOR))
        self.assertEqual(b.get_metadata_proposal(item_id)["reason"], "none")
        b._settings = b._store.save({"metadata_review_on_save": "always"})
        p = b.get_metadata_proposal(item_id)
        self.assertTrue(p["needs_review"])
        self.assertEqual((p["reason"], p["setting"]), ("always", "always"))
        # «Сохранить без изменений» в режиме «всегда» не отключает окно
        self.assertTrue(b.save_item_edits(item_id, None, "library", dismiss_token=p["token"])["ok"])
        self.assertTrue(b.get_metadata_proposal(item_id)["needs_review"])
        b._settings = b._store.save({"metadata_review_on_save": "off"})
        self.assertEqual(b.get_metadata_proposal(item_id)["reason"], "off")

    def test_save_without_changes_confirms_passport_once(self):
        b = self.bridge
        item_id, item, _out = self._saved_book()
        p = b.get_metadata_proposal(item_id)
        self.assertTrue(p["needs_review"])
        self.assertTrue(b.save_item_edits(item_id, None, "library", dismiss_token=p["token"])["ok"])
        self.assertTrue(b._library.get_entry(item["library_id"])["metadata_verified"])
        # после перезапуска (новая книга очереди из библиотеки) окно не появляется снова
        item.pop("_meta_review_resolved", None)
        item.pop("metadata_verified", None)
        self.assertEqual(b.get_metadata_proposal(item_id)["reason"], "verified")


if __name__ == "__main__":
    unittest.main()
