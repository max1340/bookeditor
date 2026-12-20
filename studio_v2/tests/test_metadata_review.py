# -*- coding: utf-8 -*-
"""Этап F: окно «Данные книги» по кнопке «Сохранить» — ввод пользователя, запись title-info, откат."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from lxml import etree  # noqa: E402

from app.core import metadata_fix as mfix  # noqa: E402
from app.core.formats import fb2_meta, xsd  # noqa: E402

NS = {"f": "http://www.gribuser.ru/xml/fictionbook/2.0"}
FB2 = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
<description>
<title-info><genre>sf</genre>{author}<book-title>{title}</book-title><lang>ru</lang>{seq}</title-info>
<document-info><author><nickname>t</nickname></author><date>2026-01-01</date><id>abc-123</id><version>1.0</version></document-info>
</description>
<body><section><title><p>Зона дремлет</p></title><p>Первая строка книги &amp; текст.</p><p>{para}</p></section></body>
<binary id="c.png" content-type="image/png">iVBORw0KGgo=</binary>
</FictionBook>
"""
NO_AUTHOR = "<author><first-name>Unknown</first-name><last-name>Unknown</last-name></author>"
FULL_AUTHOR = "<author><first-name>Иван</first-name><last-name>Петров</last-name></author>"


def _fb2(title="9_Zona_dremlet-spcs_me", author=NO_AUTHOR, seq="", para="Вторая «строка».") -> str:
    return FB2.format(title=title, author=author, seq=seq, para=para)


def _c14n_parts(data: bytes) -> dict:
    root = etree.fromstring(data)
    return {tag: [etree.tostring(el, method="c14n") for el in root.findall(f"f:{tag}", NS)]
            for tag in ("body", "binary")}


class SanitizeUserValuesTests(unittest.TestCase):
    def test_clean_and_valid(self):
        vals, err = mfix.sanitize_user_values(
            {"title": "  Зона\x00 ​дремлет\t", "author": "Иван  Петров", "series": "Зона", "series_no": "9"}
        )
        self.assertEqual(err, {})
        self.assertEqual(vals, {"title": "Зона дремлет", "author": "Иван Петров", "series": "Зона", "series_no": 9})

    def test_errors(self):
        cases = [
            ({"title": "   "}, "title"),
            ({"title": "x" * 301}, "title"),
            ({"title": "T", "series": "С", "series_no": 0}, "series_no"),
            ({"title": "T", "series": "С", "series_no": 10000}, "series_no"),
            ({"title": "T", "series": "С", "series_no": "abc"}, "series_no"),
            ({"title": "T", "series": "С", "series_no": 2.5}, "series_no"),
            ({"title": "T", "series_no": 3}, "series_no"),
            ({"title": "T", "author": "Пушкин"}, "author"),
        ]
        for raw, key in cases:
            vals, err = mfix.sanitize_user_values(raw)
            self.assertIsNone(vals, raw)
            self.assertIn(key, err, raw)

    def test_single_word_author_allowed_when_unchanged(self):
        vals, err = mfix.sanitize_user_values({"title": "T", "author": "Гомер"}, current_author="Гомер")
        self.assertEqual(err, {})
        self.assertEqual(vals["author"], "Гомер")

    def test_split_author(self):
        self.assertEqual(mfix.split_author("Иван Петров"), ("Иван", "", "Петров"))
        self.assertEqual(mfix.split_author("Иван Петрович Сидоров"), ("Иван", "Петрович", "Сидоров"))
        self.assertEqual(mfix.split_author(""), ("", "", ""))


class TitleInfoCoreTests(unittest.TestCase):
    def _root(self, **kw):
        return etree.fromstring(_fb2(**kw).encode("utf-8"))

    def test_read_title_info(self):
        root = self._root(author=FULL_AUTHOR, seq='<sequence name="Зона" number="3"/>')
        info = fb2_meta.read_title_info(root)
        self.assertEqual((info["title"], info["author"], info["series"], info["series_no"]),
                         ("9_Zona_dremlet-spcs_me", "Иван Петров", "Зона", 3))

    def test_set_title_info_replaces_author_and_drops_number(self):
        root = self._root(
            author=FULL_AUTHOR + "<author><first-name>Анна</first-name><last-name>Вторая</last-name></author>",
            seq='<sequence name="Зона" number="3"/>',
        )
        before = fb2_meta.content_digest(root)
        changed = fb2_meta.set_title_info(root, title="Новое", author=("Пётр", "", "Сидоров"),
                                          series="Зона", series_no=None)
        self.assertTrue(changed)
        self.assertEqual(fb2_meta.content_digest(root), before)
        authors = root.findall(".//f:title-info/f:author", NS)
        self.assertEqual(authors[0].findtext("f:last-name", namespaces=NS), "Сидоров")
        self.assertEqual(authors[1].findtext("f:last-name", namespaces=NS), "Вторая")
        seq = root.find(".//f:title-info/f:sequence", NS)
        self.assertIsNone(seq.get("number"))
        self.assertEqual(xsd._schema_errors(root), [])

    def test_set_title_info_author_none_keeps_author_and_removes_series(self):
        root = self._root(author=FULL_AUTHOR, seq='<sequence name="Зона" number="3"/>')
        fb2_meta.set_title_info(root, title="Т", author=None, series="", series_no=None)
        self.assertEqual(fb2_meta.read_title_info(root)["author"], "Иван Петров")
        self.assertIsNone(root.find(".//f:title-info/f:sequence", NS))

    def test_unchanged_returns_false(self):
        root = self._root(title="Т", author=FULL_AUTHOR)
        self.assertFalse(fb2_meta.set_title_info(root, title="Т", author=("Иван", "", "Петров")))

    def test_transplant_title_info(self):
        a = self._root(title="Старое")
        b = self._root(title="Новое", para="Другой текст")
        self.assertTrue(fb2_meta.transplant_title_info(b, a))
        self.assertEqual(fb2_meta.read_title_info(b)["title"], "Старое")
        self.assertIn("Другой текст", etree.tostring(b, encoding="unicode"))


class RevertBackupRuleTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.bak = self.dir / "meta" / "b.fb2"

    def tearDown(self):
        self._td.cleanup()

    def test_new_backup_then_kept_for_same_content(self):
        first = _fb2().encode("utf-8")
        r = fb2_meta.ensure_revert_backup(self.bak, first)
        self.assertTrue(r["ok"] and not r["kept"])
        self.assertEqual(self.bak.read_bytes(), first)
        second = _fb2(title="Другое название").encode("utf-8")
        r = fb2_meta.ensure_revert_backup(self.bak, second)
        self.assertTrue(r["kept"])
        self.assertEqual(self.bak.read_bytes(), first)  # первый оригинал
        self.assertEqual(r["original"]["title"], "9_Zona_dremlet-spcs_me")

    def test_stale_backup_rebuilt_with_new_text_and_first_metadata(self):
        fb2_meta.ensure_revert_backup(self.bak, _fb2().encode("utf-8"))
        changed = _fb2(title="Подтверждённое", para="Исправленная строка").encode("utf-8")
        r = fb2_meta.ensure_revert_backup(self.bak, changed)
        self.assertTrue(r["rebuilt"])
        text = self.bak.read_text(encoding="utf-8")
        self.assertIn("Исправленная строка", text)
        self.assertIn("9_Zona_dremlet-spcs_me", text)
        self.assertNotIn("Подтверждённое", text)

    def test_restore_requires_same_content_and_title_info_fallback(self):
        book = self.dir / "book.fb2"
        book.write_bytes(_fb2().encode("utf-8"))
        w = fb2_meta.write_metadata_only(book, backup_path=self.bak, title="Зона дремлет")
        self.assertTrue(w["changed"])
        # после записи книгу «обработали заново»: другой текст, но наши метаданные
        new_text = _fb2(title="Зона дремлет", para="Новая обработка").encode("utf-8")
        book.write_bytes(new_text)
        ok, _ = fb2_meta.restore_from_backup(book, self.bak, expect_sha256=fb2_meta.file_sha256(book),
                                             require_same_content=True)
        self.assertFalse(ok)
        ok, _ = fb2_meta.restore_title_info_from(book, self.bak)
        self.assertTrue(ok)
        text = book.read_text(encoding="utf-8")
        self.assertIn("Новая обработка", text)  # правки не потеряны
        self.assertIn("9_Zona_dremlet-spcs_me", text)

    def test_write_metadata_only_refreshes_stale_backup(self):
        book = self.dir / "book.fb2"
        book.write_bytes(_fb2().encode("utf-8"))
        fb2_meta.write_metadata_only(book, backup_path=self.bak, title="Первое")
        book.write_bytes(_fb2(title="Первое", para="Текст после повторной обработки").encode("utf-8"))
        fb2_meta.write_metadata_only(book, backup_path=self.bak, title="Второе")
        text = self.bak.read_text(encoding="utf-8")
        self.assertIn("Текст после повторной обработки", text)
        self.assertIn("9_Zona_dremlet-spcs_me", text)


class BridgeMetadataReviewTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        # resolve(): на CI временная папка лежит под коротким именем (RUNNER~1),
        # а add_paths хранит полный путь — без этого пути не совпадают.
        self.tmp = Path(self._td.name).resolve()

    def tearDown(self):
        self._td.cleanup()

    def _bridge(self):
        import web_ui as wu

        bridge = wu.WebBridge(config_path=self.tmp / "cfg.json", library_data_dir=self.tmp / "lib")
        bridge._settings = bridge._store.save({"library_dir": str(self.tmp / "books")})
        return bridge

    def _item(self, bridge, name="9_Zona_dremlet-spcs_me.fb2", text=None, out_name="out.fb2"):
        src = self.tmp / name
        src.write_text(text or _fb2(), encoding="utf-8")
        added = bridge.add_paths([str(src)])
        item_id = next(i for i in [added.get("active_id")] + [q["id"] for q in added.get("queue") or []]
                       if bridge._items_by_id[i]["path"] == str(src))
        item = bridge._items_by_id[item_id]
        item["status"] = "done"
        item["status_label"] = "Готово"
        item["save_target"] = ""  # итоговый файл создаёт «Сохранить» в библиотеке
        return item_id, item, self.tmp / out_name

    def _vals(self, **kw):
        base = {"title": "Зона дремлет", "author": "Иван Петров", "series": "Зона", "series_no": 9}
        base.update(kw)
        return base

    def test_proposal_for_garbage_title_without_ai(self):
        bridge = self._bridge()
        item_id, _item, _out = self._item(bridge)
        res = bridge.get_metadata_proposal(item_id)
        self.assertTrue(res["ok"] and res["needs_review"], res)
        self.assertTrue(res["token"].startswith("mp_"))
        self.assertEqual(res["fields"]["title"]["proposed"], "Zona dremlet")
        self.assertEqual(res["fields"]["title"]["source"], "filename")
        self.assertFalse(res["ai"]["used"])
        self.assertEqual(set(res["fields"]), {"title", "author", "series", "series_no"})

    def test_normal_book_saves_without_dialog(self):
        bridge = self._bridge()
        item_id, _i, _o = self._item(bridge, name="good.fb2", text=_fb2(title="Нормальное", author=FULL_AUTHOR))
        res = bridge.get_metadata_proposal(item_id)
        self.assertFalse(res["needs_review"])
        self.assertEqual(res["reason"], "none")

    def test_state_guards(self):
        bridge = self._bridge()
        item_id, item, _o = self._item(bridge)
        item["status"] = "stopped"
        self.assertEqual(bridge.get_metadata_proposal(item_id)["reason"], "not_done")
        item["status"] = "done"
        bridge._settings = bridge._store.save({"metadata_review_on_save": "off"})
        self.assertFalse(bridge.get_metadata_proposal(item_id)["needs_review"])
        bridge._settings = bridge._store.save({"metadata_review_on_save": "ask"})
        token = bridge.get_metadata_proposal(item_id)["token"]
        bridge._running = True
        bridge._run_item_ids = {item_id}
        item["status"] = "running"
        try:
            self.assertEqual(bridge.get_metadata_proposal(item_id)["code"], "processing")
            self.assertEqual(bridge.confirm_metadata_and_save(item_id, token, self._vals())["code"],
                             "processing")
        finally:
            item["status"] = "done"
            bridge._running = False
            bridge._run_item_ids = set()

    def test_confirm_writes_title_info_only_and_reverts_byte_exact(self):
        bridge = self._bridge()
        item_id, item, out = self._item(bridge)
        plain = bridge.save_item_edits(item_id, None)
        self.assertTrue(plain["ok"], plain)
        plain_bytes = Path(item["save_target"]).read_bytes()
        token = bridge.get_metadata_proposal(item_id)["token"]
        res = bridge.confirm_metadata_and_save(item_id, token, self._vals())
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["metadata"]["file_written"])
        data = Path(item["save_target"]).read_bytes()
        root = etree.fromstring(data)
        self.assertEqual(xsd._schema_errors(root), [])
        info = fb2_meta.read_title_info(root)
        self.assertEqual((info["title"], info["author"], info["series"], info["series_no"]),
                         ("Зона дремлет", "Иван Петров", "Зона", 9))
        self.assertEqual(_c14n_parts(data), _c14n_parts(plain_bytes))  # тело и binary те же
        entry = bridge._library.get_entry(item["library_id"])
        fix = entry["metadata_fix"]
        self.assertEqual(fix["method"], "user")
        self.assertTrue(fix["file_written"])
        self.assertEqual(fix["original"]["title"], "9_Zona_dremlet-spcs_me")
        self.assertEqual((entry["title"], entry["series"], entry["series_no"]), ("Зона дремлет", "Зона", 9))
        self.assertFalse(res["preview"]["unsaved"])
        self.assertEqual(item["book_title"], "Зона дремлет")
        # повторно не спрашиваем
        self.assertEqual(bridge.get_metadata_proposal(item_id)["reason"], "resolved")
        rev = bridge.revert_metadata_fix(item["library_id"])
        self.assertTrue(rev["ok"], rev)
        self.assertEqual(rev["message"], "")
        self.assertEqual(Path(item["save_target"]).read_bytes(), plain_bytes)  # байт в байт

    def test_second_confirm_keeps_first_original(self):
        bridge = self._bridge()
        item_id, item, out = self._item(bridge)
        bridge.save_item_edits(item_id, None)
        plain_bytes = Path(item["save_target"]).read_bytes()
        t1 = bridge.get_metadata_proposal(item_id)["token"]
        self.assertTrue(bridge.confirm_metadata_and_save(item_id, t1, self._vals())["ok"])
        # подтверждённый паспорт: кэш предложения сброшен, в режиме «пока не подтверждена» окна нет
        self.assertNotIn("_meta_proposal", item)
        item.pop("_meta_review_resolved", None)
        self.assertEqual(bridge.get_metadata_proposal(item_id)["reason"], "verified")
        bridge._settings = bridge._store.save({"metadata_review_on_save": "always"})
        p2 = bridge.get_metadata_proposal(item_id)
        self.assertTrue(p2["needs_review"], p2)
        t2 = p2["token"]
        r2 = bridge.confirm_metadata_and_save(item_id, t2, self._vals(title="Зона дремлет. Часть 2"))
        self.assertTrue(r2["ok"], r2)
        fix = bridge._library.get_entry(item["library_id"])["metadata_fix"]
        self.assertEqual(fix["original"]["title"], "9_Zona_dremlet-spcs_me")
        self.assertEqual(fix["applied"]["title"], "Зона дремлет. Часть 2")
        self.assertTrue(bridge.revert_metadata_fix(item["library_id"])["ok"])
        self.assertEqual(Path(item["save_target"]).read_bytes(), plain_bytes)

    def test_revert_after_later_edit_keeps_edit(self):
        bridge = self._bridge()
        item_id, item, out = self._item(bridge)
        bridge.save_item_edits(item_id, None)
        token = bridge.get_metadata_proposal(item_id)["token"]
        self.assertTrue(bridge.confirm_metadata_and_save(item_id, token, self._vals())["ok"])
        ed = bridge.edit_paragraph(item_id, 1, "Строка, исправленная после подтверждения.")
        self.assertTrue(ed["ok"], ed)
        self.assertTrue(bridge.save_item_edits(item_id, None)["ok"])
        rev = bridge.revert_metadata_fix(item["library_id"])
        self.assertTrue(rev["ok"], rev)
        text = Path(item["save_target"]).read_text(encoding="utf-8")
        self.assertIn("Строка, исправленная после подтверждения.", text)
        self.assertIn("9_Zona_dremlet-spcs_me", text)

    def test_invalid_values_and_stale_token_change_nothing(self):
        bridge = self._bridge()
        item_id, item, out = self._item(bridge)
        bridge.save_item_edits(item_id, None)
        before = Path(item["save_target"]).read_bytes()
        editor_before = item["editor_xml"]
        token = bridge.get_metadata_proposal(item_id)["token"]
        bad = bridge.confirm_metadata_and_save(item_id, token, self._vals(title="", series_no=5, series=""))
        self.assertEqual(bad["code"], "invalid_values")
        self.assertIn("title", bad["errors"])
        stale = bridge.confirm_metadata_and_save(item_id, "mp_other", self._vals())
        self.assertEqual(stale["code"], "stale_proposal")
        self.assertEqual(Path(item["save_target"]).read_bytes(), before)
        self.assertEqual(item["editor_xml"], editor_before)

    def test_write_failure_leaves_book_and_backup_untouched(self):
        bridge = self._bridge()
        item_id, item, out = self._item(bridge)
        bridge.save_item_edits(item_id, None)
        before = Path(item["save_target"]).read_bytes()
        editor_before = item["editor_xml"]
        token = bridge.get_metadata_proposal(item_id)["token"]
        failed = xsd.Fb2SaveResult(ok=False, valid=True, path=None, target_path=Path(item["save_target"]), errors=("disk",),
                                   message="Не удалось записать файл книги.")
        with mock.patch.object(xsd, "write_fb2_file", return_value=failed):
            res = bridge.confirm_metadata_and_save(item_id, token, self._vals())
        self.assertFalse(res["ok"])
        self.assertEqual(Path(item["save_target"]).read_bytes(), before)
        self.assertEqual(item["editor_xml"], editor_before)
        self.assertFalse(bridge._meta_backup_path(item["library_id"]).exists())
        self.assertNotIn("metadata_fix", bridge._library.get_entry(item["library_id"]) or {})

    def test_save_without_changes_dismisses(self):
        bridge = self._bridge()
        item_id, item, out = self._item(bridge)
        token = bridge.get_metadata_proposal(item_id)["token"]
        res = bridge.save_item_edits(item_id, None, dismiss_token=token)
        self.assertTrue(res["ok"])
        self.assertIn("9_Zona_dremlet-spcs_me", Path(item["save_target"]).read_text(encoding="utf-8"))
        self.assertEqual(bridge.get_metadata_proposal(item_id)["reason"], "resolved")

    def test_batch_books_have_separate_proposals(self):
        bridge = self._bridge()
        a_id, _a, _ = self._item(bridge, name="9_Zona_dremlet-spcs_me.fb2", out_name="a.fb2")
        b_id, _b, _ = self._item(bridge, name="10_Novyj_vektor-spcs_me.fb2",
                                 text=_fb2(title="10_Novyj_vektor-spcs_me"), out_name="b.fb2")
        pa = bridge.get_metadata_proposal(a_id)
        pb = bridge.get_metadata_proposal(b_id)
        self.assertNotEqual(pa["token"], pb["token"])
        self.assertEqual(pb["fields"]["title"]["proposed"], "Novyj vektor")
        self.assertEqual(bridge.confirm_metadata_and_save(a_id, pb["token"], self._vals())["code"],
                         "stale_proposal")

    def test_library_mode_moves_folder_to_new_passport(self):
        bridge = self._bridge()
        lib_root = self.tmp / "Библиотека"
        bridge._settings = bridge._store.save({"library_dir": str(lib_root)})
        item_id, item, _o = self._item(bridge)
        first = bridge.save_item_edits(item_id, None)
        self.assertTrue(first["ok"], first)
        path_before = Path(first["path"])
        old_author_dir = path_before.parent.parent
        token = bridge.get_metadata_proposal(item_id)["token"]
        res = bridge.confirm_metadata_and_save(item_id, token, self._vals())
        self.assertTrue(res["ok"], res)
        new_path = Path(res["path"])
        # файл и копия исходника переехали в <Автор>/<Название>, старая мусорная папка удалена
        self.assertEqual(new_path, lib_root / "Иван Петров" / "Зона дремлет" / "Зона дремлет_fixed.fb2")
        self.assertTrue(new_path.is_file())
        self.assertIn("Зона дремлет", new_path.read_text(encoding="utf-8"))
        self.assertFalse(path_before.exists())
        self.assertFalse(old_author_dir.exists())
        self.assertEqual(Path(item["save_target"]), new_path)
        entry = bridge._library.get_entry(item["library_id"])
        self.assertEqual(Path(entry["output_path"]), new_path)
        self.assertEqual(Path(entry["book_dir"]), new_path.parent)
        self.assertTrue(Path(entry["backup_path"]).is_file())
        self.assertEqual(Path(entry["backup_path"]).parent, new_path.parent / "backup")
        self.assertTrue(entry["metadata_verified"])
        # следующее обычное сохранение попадает в ту же папку, новых папок не появляется
        again = bridge.save_item_edits(item_id, None)
        self.assertTrue(again["ok"], again)
        self.assertEqual(Path(again["path"]), new_path)
        self.assertEqual(sorted(p.name for p in lib_root.iterdir()), ["Иван Петров"])

    def test_pipeline_ai_proposal_validated(self):
        bridge = self._bridge()
        item_id, item, _o = self._item(bridge)
        from app.core.pipeline import engine as bc

        fake = {"title": "Война и мир", "first_name": "Лев", "last_name": "Толстой", "confidence": 0.99}
        with mock.patch.object(bc.FB2RepairEngineV2, "make_client", return_value=object()), \
                mock.patch.object(bc.FB2RepairEngineV2, "suggest_book_metadata", return_value=fake):
            bridge._prepare_meta_proposal_ai(item, {
                "provider_id": "local", "model": "m", "base_url": "http://127.0.0.1:1/v1", "api_key": "",
                "timeout": 5, "pricing": {}, "fast_no_think": True,
            })
        prop = bridge.get_metadata_proposal(item_id)
        self.assertTrue(prop["ai"]["used"])
        self.assertNotEqual(prop["fields"]["title"]["proposed"], "Война и мир")  # выдумка отброшена
        self.assertEqual(prop["fields"]["author"]["proposed"], "")  # заглушка = «без автора»
        self.assertEqual(prop["fields"]["author"]["current"], "")

    def test_library_fix_goes_into_book_file_and_save_dialog(self):
        # Паспорт один: правка из библиотеки сразу в файле, в editor_xml и в окне сохранения
        bridge = self._bridge()
        item_id, item, out = self._item(bridge)
        bridge.save_item_edits(item_id, None)
        stale = bridge.get_metadata_proposal(item_id)
        self.assertTrue(stale["needs_review"])
        res = bridge._apply_one_metadata_fix(item["library_id"], {"title": "Зона дремлет", "method": "clean"})
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["file_written"], res)
        self.assertIn("<book-title>Зона дремлет", item["editor_xml"])
        self.assertFalse(item["_unsaved"])
        self.assertNotIn("_meta_proposal", item)
        self.assertIn("<book-title>Зона дремлет", Path(item["save_target"]).read_text(encoding="utf-8"))
        entry = bridge._library.get_entry(item["library_id"])
        self.assertEqual(entry["title"], "Зона дремлет")
        self.assertTrue(entry["metadata_verified"])
        self.assertEqual(bridge.get_metadata_proposal(item_id)["reason"], "verified")
        bridge._settings = bridge._store.save({"metadata_review_on_save": "always"})
        shown = bridge.get_metadata_proposal(item_id)
        self.assertEqual(shown["fields"]["title"]["current"], "Зона дремлет")

    def test_library_fix_with_write_blocked_marks_unsaved(self):
        bridge = self._bridge()
        bridge._settings = bridge._store.save({"metadata_write_to_file": True})
        item_id, item, out = self._item(bridge)
        bridge.save_item_edits(item_id, None)
        bridge.edit_paragraph(item_id, 1, "Несохранённая правка абзаца.")
        bridge._save_item_to_library(item)  # запись библиотеки: unsaved
        res = bridge._apply_one_metadata_fix(item["library_id"], {"title": "Зона дремлет", "method": "clean"})
        self.assertTrue(res["ok"])
        self.assertIn("не записано", res["message"])
        self.assertTrue(item["_unsaved"])
        self.assertIn("Зона дремлет", item["editor_xml"])


class FrontendContractTests(unittest.TestCase):
    FRONT = STUDIO_DIR / "frontend"

    def _read(self, rel):
        return (self.FRONT / rel).read_text(encoding="utf-8")

    def test_routes_api_and_ui(self):
        routes = (STUDIO_DIR / "app" / "server" / "routes.py").read_text(encoding="utf-8")
        for path in ("/metadata-proposal", "/metadata-confirm", "metadata_dismiss_token"):
            self.assertIn(path, routes)
        api = self._read("js/api.js")
        for name in ("get_metadata_proposal", "confirm_metadata_and_save", "metadata_dismiss_token"):
            self.assertIn(name, api)
        html = self._read("index.html")
        for el in ("modal-metareview", "metareview-body", "btn-metareview-confirm", "btn-metareview-plain",
                   "btn-metareview-cancel", "btn-metareview-noask", "set-meta-review"):
            self.assertIn(f'id="{el}"', html)
        main = self._read("js/main.js")
        for token in ("initMetaReviewUi", "openMetaReview", "saveBookWithReview",
                      '$("btn-save-book").addEventListener("click", saveBookWithReview)',
                      '$("btn-xml-save").addEventListener("click", saveCurrent)'):
            self.assertIn(token, main)
        # окно открывается из обработчика кнопки «Сохранить» или плашки паспорта (режим «только правка»)
        self.assertEqual(main.count("openMetaReview("), 2)
        self.assertIn("metadata_review_on_save", self._read("js/settings.js"))
        mr = self._read("js/metareview.js")
        self.assertIn("confirm_metadata_and_save", mr)
        self.assertIn("metadata_review_on_save", mr)

    def test_setting_default_and_sanitize(self):
        from app.core import config

        self.assertEqual(config.DEFAULT_SETTINGS_V2["metadata_review_on_save"], "unverified")
        store = config.SettingsStoreV2(Path(tempfile.mkdtemp()) / "s.json")
        self.assertEqual(store.save({"metadata_review_on_save": "OFF"})["metadata_review_on_save"], "off")
        self.assertEqual(store.save({"metadata_review_on_save": "ALWAYS"})["metadata_review_on_save"], "always")
        self.assertEqual(store.save({"metadata_review_on_save": "ask"})["metadata_review_on_save"], "unverified")
        self.assertEqual(store.save({"metadata_review_on_save": "maybe"})["metadata_review_on_save"], "unverified")
        self.assertEqual(config.SettingsStoreV2._sanitize({})["metadata_review_on_save"], "unverified")


if __name__ == "__main__":
    unittest.main()
