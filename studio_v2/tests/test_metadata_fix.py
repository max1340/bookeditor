# -*- coding: utf-8 -*-
"""Исправление названий, авторов и серий (этап 3): очистка, проверка ИИ, запись FB2, откат, хранение."""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from lxml import etree  # noqa: E402

from app.core import library as lib_store  # noqa: E402
from app.core import metadata_fix as mfix  # noqa: E402
from app.core.formats import fb2_meta, xsd  # noqa: E402

FB2_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
<description>
<title-info><genre>sf</genre>{author}<book-title>{title}</book-title><lang>ru</lang></title-info>
<document-info><author><nickname>t</nickname></author><date>2026-01-01</date><id>abc-123</id><version>1.0</version></document-info>
</description>
<body><section><title><p>Зона дремлет</p></title><p>Первая строка книги &amp; текст.</p><p>Вторая «строка».</p></section></body>
<binary id="c.png" content-type="image/png">iVBORw0KGgo=</binary>
</FictionBook>
"""
AUTHOR_EMPTY = "<author><first-name>Unknown</first-name><last-name>Unknown</last-name></author>"
AUTHOR_FULL = "<author><first-name>Иван</first-name><last-name>Петров</last-name></author>"


def _write_fb2(path: Path, title: str = "9_Zona_dremlet-spcs_me", author: str = AUTHOR_EMPTY) -> bytes:
    data = FB2_TEMPLATE.format(title=title, author=author).encode("utf-8")
    path.write_bytes(data)
    return data


class CleanTitleTests(unittest.TestCase):
    def test_real_examples(self):
        cases = {
            "10_Novyj_vektor_Chast_1-spcs_me": ("Novyj vektor Chast 1", 10),
            "9_Zona_dremlet-spcs_me": ("Zona dremlet", 9),
            "11_Novyj_vektor_Chast_2-spcs_me": ("Novyj vektor Chast 2", 11),
            "Новый вектор. Белая волна. 1-157": ("Новый вектор. Белая волна", None),
        }
        for raw, (title, no) in cases.items():
            c = mfix.clean_title(raw)
            self.assertEqual((c.title, c.series_no), (title, no), raw)
            self.assertTrue(mfix.is_garbage_title(raw))

    def test_good_titles_untouched(self):
        for raw in ("Война и мир", "1984", "451 градус по Фаренгейту", "Битва (1941-1945)"):
            self.assertFalse(mfix.is_garbage_title(raw), raw)
            c = mfix.clean_title(raw)
            self.assertEqual((c.title, c.series_no, c.changed), (raw, None, False))

    def test_suspect_flags_missing_author(self):
        self.assertTrue(mfix.is_suspect("Нормальное название", ""))
        self.assertFalse(mfix.is_suspect("Нормальное название", "Иван Петров"))


class ValidateAiTests(unittest.TestCase):
    SAMPLE = "Зона дремлет. Глава первая. Иван Петров вышел из дома."

    def test_confirmed_fields_kept(self):
        res = mfix.validate_ai_result(
            {"title": "Зона дремлет", "first_name": "Иван", "last_name": "Петров", "confidence": 0.93},
            sample=self.SAMPLE, filename_text="9_Zona_dremlet-spcs_me",
        )
        self.assertEqual(res["title"], "Зона дремлет")
        self.assertEqual(res["last_name"], "Петров")
        self.assertAlmostEqual(res["confidence"], 0.93)

    def test_fabricated_fields_dropped(self):
        res = mfix.validate_ai_result(
            {"title": "Война и мир", "first_name": "Лев", "last_name": "Толстой", "series": "Эпопея",
             "series_no": 1, "confidence": 0.99},
            sample=self.SAMPLE, filename_text="9_Zona_dremlet",
        )
        self.assertIsNone(res)  # всё выдумано — пользы нет

    def test_title_confirmed_by_translit_filename(self):
        res = mfix.validate_ai_result(
            {"title": "Новый вектор. Часть 1", "confidence": 0.9},
            sample="", filename_text="10_Novyj_vektor_Chast_1-spcs_me",
        )
        self.assertEqual(res["title_source"], "filename")

    def test_garbage_shapes_rejected(self):
        for bad in (None, "text", [], 5, {"title": 5}, {"title": ""}):
            self.assertIsNone(mfix.validate_ai_result(bad, sample="x", filename_text="y"))

    def test_confidence_clamped_and_nan(self):
        res = mfix.validate_ai_result({"title": "Зона дремлет", "confidence": 7}, sample=self.SAMPLE, filename_text="")
        self.assertEqual(res["confidence"], 1.0)
        res = mfix.validate_ai_result({"title": "Зона дремлет", "confidence": float("nan")}, sample=self.SAMPLE, filename_text="")
        self.assertEqual(res["confidence"], 0.0)


class ProposalTests(unittest.TestCase):
    def test_clean_only_is_not_auto(self):
        p = mfix.build_proposal(current_title="9_Zona_dremlet-spcs_me", current_author="", stem="9_Zona_dremlet-spcs_me")
        self.assertEqual(p.title, "Zona dremlet")
        self.assertEqual(p.method, "clean")
        self.assertFalse(mfix.is_auto_applicable(p))

    def test_ai_high_confidence_on_garbage_is_auto(self):
        ai = {"title": "Зона дремлет", "first_name": "Иван", "last_name": "Петров", "series": "", "confidence": 0.9}
        p = mfix.build_proposal(current_title="9_Zona_dremlet-spcs_me", current_author="", stem="x", ai=ai)
        self.assertEqual(p.author, "Иван Петров")
        self.assertTrue(mfix.is_auto_applicable(p))

    def test_existing_author_is_not_replaced(self):
        ai = {"title": "Зона дремлет", "first_name": "Иван", "last_name": "Петров", "confidence": 0.9}
        p = mfix.build_proposal(current_title="9_Zona_dremlet", current_author="Пётр Сидоров", stem="x", ai=ai)
        self.assertEqual(p.author, "")

    def test_nothing_to_change_returns_none(self):
        self.assertIsNone(mfix.build_proposal(current_title="Нормальное", current_author="А Б", stem="x"))

    def test_series_number_requires_series(self):
        p = mfix.build_proposal(current_title="10_Novyj_vektor", current_author="", stem="x")
        self.assertIsNone(p.series_no)


class Fb2MetaWriterTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.book = self.dir / "book.fb2"
        self.backup = self.dir / "bak" / "book.fb2"

    def tearDown(self):
        self._td.cleanup()

    def test_write_title_author_series_keeps_body_and_binary(self):
        original = _write_fb2(self.book)
        res = fb2_meta.write_metadata_only(
            self.book, backup_path=self.backup, title="Зона дремлет", first_name="Иван", last_name="Петров",
            series="Зона", series_no=2,
        )
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["changed"])
        root = etree.fromstring(self.book.read_bytes())
        self.assertEqual(xsd._schema_errors(root), [])
        ns = {"f": "http://www.gribuser.ru/xml/fictionbook/2.0"}
        self.assertEqual(root.findtext(".//f:book-title", namespaces=ns), "Зона дремлет")
        self.assertEqual(root.findtext(".//f:title-info/f:author/f:last-name", namespaces=ns), "Петров")
        seq = root.find(".//f:title-info/f:sequence", namespaces=ns)
        self.assertEqual((seq.get("name"), seq.get("number")), ("Зона", "2"))
        orig_root = etree.fromstring(original)
        for tag in ("body", "binary"):
            a = etree.tostring(orig_root.find(f"f:{tag}", ns), method="c14n")
            b = etree.tostring(root.find(f"f:{tag}", ns), method="c14n")
            self.assertEqual(a, b, tag)
        self.assertEqual(self.backup.read_bytes(), original)  # бэкап — точные исходные байты

    def test_backup_made_only_once(self):
        original = _write_fb2(self.book)
        fb2_meta.write_metadata_only(self.book, backup_path=self.backup, title="Первое")
        fb2_meta.write_metadata_only(self.book, backup_path=self.backup, title="Второе")
        self.assertEqual(self.backup.read_bytes(), original)

    def test_existing_author_not_overwritten(self):
        _write_fb2(self.book, author=AUTHOR_FULL)
        res = fb2_meta.write_metadata_only(
            self.book, backup_path=self.backup, first_name="Пётр", last_name="Сидоров"
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["changed"])
        self.assertIn("Петров", self.book.read_text(encoding="utf-8"))

    def test_invalid_book_refused_untouched(self):
        data = FB2_TEMPLATE.format(title="X", author="").replace("<lang>ru</lang>", "").encode("utf-8")  # нарушает XSD
        self.book.write_bytes(data)
        res = fb2_meta.write_metadata_only(self.book, backup_path=self.backup, title="Новое")
        self.assertFalse(res["ok"])
        self.assertEqual(self.book.read_bytes(), data)
        self.assertFalse(self.backup.exists())

    def test_broken_xml_refused(self):
        self.book.write_bytes(b"<FictionBook><oops></FictionBook>")
        res = fb2_meta.write_metadata_only(self.book, backup_path=self.backup, title="Новое")
        self.assertFalse(res["ok"])

    def test_restore_from_backup_exact_and_guard(self):
        original = _write_fb2(self.book)
        res = fb2_meta.write_metadata_only(self.book, backup_path=self.backup, title="Новое имя")
        ok, _ = fb2_meta.restore_from_backup(self.book, self.backup, expect_sha256=res["sha256_after"])
        self.assertTrue(ok)
        self.assertEqual(self.book.read_bytes(), original)
        # Файл изменён после нашей записи — не откатываем
        fb2_meta.write_metadata_only(self.book, backup_path=self.backup, title="Опять")
        self.book.write_bytes(self.book.read_bytes() + b"\n")
        ok, msg = fb2_meta.restore_from_backup(self.book, self.backup, expect_sha256="deadbeef")
        self.assertFalse(ok)
        self.assertIn("изменён", msg)

    def test_overwrite_mode_clears_author_and_series(self):
        root = etree.fromstring(
            FB2_TEMPLATE.format(title="T", author=AUTHOR_FULL).replace(
                "<lang>ru</lang>", '<lang>ru</lang><sequence name="С" number="1"/>').encode("utf-8")
        )
        fb2_meta.apply_title_info(root, title="T", overwrite=True)
        ns = {"f": "http://www.gribuser.ru/xml/fictionbook/2.0"}
        self.assertIsNone(root.find(".//f:title-info/f:author", ns))
        self.assertIsNone(root.find(".//f:title-info/f:sequence", ns))


class ManualEditWriterTests(unittest.TestCase):
    NS = {"f": "http://www.gribuser.ru/xml/fictionbook/2.0"}

    def test_exact_mode_replaces_author_and_removes_series(self):
        with tempfile.TemporaryDirectory() as td:
            book = Path(td) / "book.fb2"
            data = FB2_TEMPLATE.format(title="T", author=AUTHOR_FULL).replace(
                "<lang>ru</lang>", '<lang>ru</lang><sequence name="Старая" number="4"/>').encode("utf-8")
            book.write_bytes(data)
            res = fb2_meta.write_metadata_only(
                book, backup_path=Path(td) / "bak" / "b.fb2", title="Новое", series="", series_no=None,
                exact=True, author=("Пётр", "", "Сидоров"),
            )
            self.assertTrue(res["ok"] and res["changed"], res)
            root = etree.fromstring(book.read_bytes())
            self.assertEqual(xsd._schema_errors(root), [])
            self.assertEqual(root.findtext(".//f:title-info/f:author/f:last-name", namespaces=self.NS), "Сидоров")
            self.assertEqual(root.findtext(".//f:book-title", namespaces=self.NS), "Новое")
            self.assertIsNone(root.find(".//f:title-info/f:sequence", self.NS))

    def test_default_mode_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            book = Path(td) / "book.fb2"
            _write_fb2(book, author=AUTHOR_FULL)
            res = fb2_meta.write_metadata_only(
                book, backup_path=Path(td) / "bak" / "b.fb2", first_name="Пётр", last_name="Сидоров")
            self.assertFalse(res["changed"])


class LibraryStorageTests(unittest.TestCase):
    def test_upsert_preserves_fix_and_patch_entry(self):
        with tempfile.TemporaryDirectory() as td:
            store = lib_store.LibraryStore(Path(td) / "library")
            store.upsert_entry({"id": "lib_a", "title": "T", "author": "", "status": "done"})
            fix = mfix.make_fix_record(
                original={"title": "T"}, applied={"title": "Т2"}, method="ai", confidence=0.9, applied_at_ms=1
            )
            store.patch_entry("lib_a", {"title": "Т2", "author": "Иван Петров", "series": "С", "series_no": 2, "metadata_fix": fix})
            # повторное сохранение книги без этих полей не стирает их
            store.upsert_entry({"id": "lib_a", "title": "Т2", "author": "Иван Петров", "status": "done"})
            e = store.get_entry("lib_a")
            self.assertEqual(e["metadata_fix"]["state"], "applied")
            self.assertEqual((e["series"], e["series_no"]), ("С", 2))
            self.assertEqual(e["author_display"], lib_store.normalize_author_display("Иван Петров"))
            self.assertIsNone(store.patch_entry("missing", {"title": "x"}))

    def test_old_entries_without_fields_load(self):
        with tempfile.TemporaryDirectory() as td:
            store = lib_store.LibraryStore(Path(td) / "library")
            store.upsert_entry({"id": "lib_old", "title": "Старая", "status": "done"})
            e = store.get_entry("lib_old")
            self.assertNotIn("metadata_fix", e)


class BridgeMetadataFixTests(unittest.TestCase):
    def _bridge(self, td: Path, write_to_file: bool):
        import web_ui as wu

        lib_dir = td / "library"
        store = lib_store.LibraryStore(lib_dir)
        out = td / "out" / "9_Zona_dremlet-spcs_me_fixed.fb2"
        out.parent.mkdir(parents=True)
        original = _write_fb2(out)
        src = td / "9_Zona_dremlet-spcs_me.fb2"
        src.write_bytes(original)
        store.upsert_entry({
            "id": "lib_z", "source_path": str(src), "output_path": str(out), "title": "9_Zona_dremlet-spcs_me",
            "author": "", "status": "done", "finished_at": time.time(), "updated_at": time.time(),
        })
        bridge = wu.WebBridge(config_path=td / "settings.json", library_data_dir=lib_dir)
        if write_to_file:
            bridge._settings = bridge._store.save({"metadata_write_to_file": True})
        return bridge, store, out, original

    def _scan(self, bridge):
        bridge.start_metadata_scan()
        for _ in range(600):
            snap = bridge.get_metadata_scan()
            if not snap["running"]:
                return snap
            time.sleep(0.05)
        self.fail("поиск не завершился")

    def test_scan_without_ai_gives_clean_suggestion(self):
        with tempfile.TemporaryDirectory() as td:
            bridge, *_ = self._bridge(Path(td), False)
            lib = bridge.get_library()["library"]
            self.assertTrue(lib[0]["metadata_suspect"])
            snap = self._scan(bridge)
            self.assertFalse(snap["ai_used"])
            self.assertEqual(len(snap["results"]), 1)
            self.assertEqual(snap["results"][0]["proposal"]["title"], "Zona dremlet")
            self.assertFalse(snap["results"][0]["auto"])

    def test_apply_always_writes_file_and_revert(self):
        # v3: настройки «только показ в библиотеке» больше нет — паспорт всегда идёт в файл
        with tempfile.TemporaryDirectory() as td:
            bridge, store, out, original = self._bridge(Path(td), False)
            self.assertIs(bridge._settings["metadata_write_to_file"], True)
            self._scan(bridge)
            res = bridge.apply_metadata_fixes()
            self.assertEqual(res["applied_count"], 1)
            e = store.get_entry("lib_z")
            self.assertEqual(e["title"], "Zona dremlet")
            self.assertEqual(e["metadata_fix"]["original"]["title"], "9_Zona_dremlet-spcs_me")
            self.assertTrue(e["metadata_fix"]["file_written"])
            self.assertTrue(e["metadata_verified"])
            self.assertIn("Zona dremlet", out.read_text(encoding="utf-8"))
            lib = bridge.get_library()["library"]
            self.assertFalse(lib[0]["metadata_suspect"])
            rev = bridge.revert_metadata_fix("lib_z")
            self.assertTrue(rev["ok"])
            e = store.get_entry("lib_z")
            self.assertEqual(e["title"], "9_Zona_dremlet-spcs_me")
            self.assertEqual(e["metadata_fix"]["state"], "reverted")
            self.assertFalse(e["metadata_verified"])
            self.assertEqual(out.read_bytes(), original)
            # отклонённое исправление повторно не предлагается
            self.assertEqual(self._scan(bridge)["results"], [])

    def test_apply_with_file_write_and_exact_revert(self):
        with tempfile.TemporaryDirectory() as td:
            bridge, store, out, original = self._bridge(Path(td), True)
            self._scan(bridge)
            res = bridge.apply_metadata_fixes()
            self.assertTrue(res["applied"][0]["file_written"], res)
            self.assertIn("Zona dremlet", out.read_text(encoding="utf-8"))
            rev = bridge.revert_metadata_fix("lib_z")
            self.assertTrue(rev["ok"])
            self.assertEqual(rev["message"], "")
            self.assertEqual(out.read_bytes(), original)

    def test_second_apply_keeps_first_original(self):
        with tempfile.TemporaryDirectory() as td:
            bridge, store, out, original = self._bridge(Path(td), False)
            bridge._apply_one_metadata_fix("lib_z", {"title": "Первое", "method": "clean", "confidence": 0.6})
            bridge._apply_one_metadata_fix("lib_z", {"title": "Второе", "method": "clean", "confidence": 0.6})
            e = store.get_entry("lib_z")
            self.assertEqual(e["metadata_fix"]["original"]["title"], "9_Zona_dremlet-spcs_me")
            self.assertEqual(e["title"], "Второе")


class BridgeManualEditTests(unittest.TestCase):
    """Ручная правка данных книги из меню карточки (edit_library_book_metadata)."""

    _bridge = BridgeMetadataFixTests._bridge

    NS = {"f": "http://www.gribuser.ru/xml/fictionbook/2.0"}
    VALUES = {"title": "Зона дремлет", "author": "Пётр Сидоров", "series": "Зона", "series_no": 3}

    def test_manual_edit_writes_file_then_revert(self):
        with tempfile.TemporaryDirectory() as td:
            bridge, store, out, original = self._bridge(Path(td), False)
            res = bridge.edit_library_book_metadata("lib_z", dict(self.VALUES))
            self.assertTrue(res["ok"] and res["changed"], res)
            e = store.get_entry("lib_z")
            self.assertEqual((e["title"], e["author"], e["series"], e["series_no"]),
                             ("Зона дремлет", "Пётр Сидоров", "Зона", 3))
            self.assertEqual(e["metadata_fix"]["method"], "user")
            self.assertTrue(e["metadata_fix"]["file_written"])
            self.assertTrue(e["metadata_verified"] and e["metadata_verified_at"])
            self.assertIn("Зона дремлет", out.read_text(encoding="utf-8"))
            self.assertTrue(any(x["id"] == "lib_z" for x in res["library"]))
            rev = bridge.revert_metadata_fix("lib_z")
            self.assertTrue(rev["ok"])
            e = store.get_entry("lib_z")
            self.assertEqual((e["title"], e["author"]), ("9_Zona_dremlet-spcs_me", ""))
            self.assertEqual(out.read_bytes(), original)

    def test_file_write_exact_and_byte_exact_revert(self):
        with tempfile.TemporaryDirectory() as td:
            bridge, store, out, original = self._bridge(Path(td), True)
            res = bridge.edit_library_book_metadata("lib_z", dict(self.VALUES))
            self.assertTrue(res["ok"] and res["file_written"], res)
            root = etree.fromstring(out.read_bytes())
            self.assertEqual(xsd._schema_errors(root), [])
            self.assertEqual(root.findtext(".//f:title-info/f:author/f:first-name", namespaces=self.NS), "Пётр")
            self.assertEqual(root.findtext(".//f:title-info/f:author/f:last-name", namespaces=self.NS), "Сидоров")
            seq = root.find(".//f:title-info/f:sequence", self.NS)
            self.assertEqual((seq.get("name"), seq.get("number")), ("Зона", "3"))
            # второй раз: убрать серию — из файла она пропадает, оригинал остаётся первым
            res2 = bridge.edit_library_book_metadata("lib_z", {**self.VALUES, "series": "", "series_no": None})
            self.assertTrue(res2["ok"], res2)
            root = etree.fromstring(out.read_bytes())
            self.assertIsNone(root.find(".//f:title-info/f:sequence", self.NS))
            self.assertEqual(store.get_entry("lib_z")["metadata_fix"]["original"]["title"], "9_Zona_dremlet-spcs_me")
            rev = bridge.revert_metadata_fix("lib_z")
            self.assertTrue(rev["ok"])
            self.assertEqual(out.read_bytes(), original)

    def test_invalid_values_rejected_without_changes(self):
        with tempfile.TemporaryDirectory() as td:
            bridge, store, out, original = self._bridge(Path(td), True)
            res = bridge.edit_library_book_metadata("lib_z", {"title": "", "author": "Один", "series": "", "series_no": 5})
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "invalid_values")
            self.assertIn("title", res["errors"])
            self.assertIn("author", res["errors"])
            self.assertIn("series_no", res["errors"])
            self.assertNotIn("metadata_fix", store.get_entry("lib_z"))
            self.assertEqual(out.read_bytes(), original)

    def test_unchanged_values_and_missing_entry(self):
        with tempfile.TemporaryDirectory() as td:
            bridge, store, out, original = self._bridge(Path(td), True)
            same = {"title": "9_Zona_dremlet-spcs_me", "author": "", "series": "", "series_no": None}
            res = bridge.edit_library_book_metadata("lib_z", same)
            self.assertTrue(res["ok"])
            self.assertFalse(res["changed"])
            self.assertNotIn("metadata_fix", store.get_entry("lib_z"))
            self.assertEqual(bridge.edit_library_book_metadata("nope", dict(self.VALUES))["code"], "not_found")

    def test_only_title_keeps_author_in_file(self):
        with tempfile.TemporaryDirectory() as td:
            bridge, store, out, original = self._bridge(Path(td), True)
            res = bridge.edit_library_book_metadata("lib_z", {"title": "Только название", "author": "", "series": "", "series_no": None})
            self.assertTrue(res["ok"] and res["changed"], res)
            root = etree.fromstring(out.read_bytes())
            self.assertEqual(root.findtext(".//f:book-title", namespaces=self.NS), "Только название")
            self.assertEqual(root.findtext(".//f:title-info/f:author/f:last-name", namespaces=self.NS), "Unknown")


class FrontendContractTests(unittest.TestCase):
    FRONT = STUDIO_DIR / "frontend"

    def _read(self, rel: str) -> str:
        return (self.FRONT / rel).read_text(encoding="utf-8")

    def test_api_and_routes_declared(self):
        api = self._read("js/api.js")
        routes = (STUDIO_DIR / "app" / "server" / "routes.py").read_text(encoding="utf-8")
        for name in ("start_metadata_scan", "get_metadata_scan", "apply_metadata_fixes", "revert_metadata_fix"):
            self.assertIn(name, api)
        for path in ("metadata-scan/start", "metadata-scan/status", "metadata-fix/apply", "metadata-fix/revert"):
            self.assertIn(path, routes)

    def test_ui_elements_wired(self):
        html = self._read("index.html")
        for el in ("btn-lib-fix-meta", "modal-metafix", "metafix-body", "btn-metafix-apply"):
            self.assertIn(f'id="{el}"', html)
        # v3: переключателя «писать в файл» нет — паспорт всегда идёт в файл
        self.assertNotIn('id="set-meta-write"', html)
        main = self._read("js/main.js")
        for token in ("initMetaFixUi", "revert-meta", "fixedMarkHtml", "countSuspectBooks", "authorBySeries"):
            self.assertIn(token, main)
        settings = self._read("js/settings.js")
        self.assertIn("metadata_review_on_save", settings)

    def test_book_edit_modal_wired(self):
        api = self._read("js/api.js")
        self.assertIn("edit_library_book_metadata", api)
        routes = (STUDIO_DIR / "app" / "server" / "routes.py").read_text(encoding="utf-8")
        self.assertIn("/metadata/edit", routes)
        html = self._read("index.html")
        for el in ("modal-bookedit", "bookedit-body", "btn-bookedit-save", "btn-bookedit-cancel", "btn-close-bookedit"):
            self.assertIn(f'id="{el}"', html)
        main = self._read("js/main.js")
        for token in ("initBookEditUi", "openBookEdit", "closeBookEdit", 'data-menu-action="edit-meta"'):
            self.assertIn(token, main)
        self.assertTrue((self.FRONT / "js" / "bookedit.js").is_file())

    def test_setting_is_sanitized(self):
        from app.core import config

        # v3: запись паспорта в файл всегда включена, старое False мигрирует к True
        self.assertIs(config.DEFAULT_SETTINGS_V2["metadata_write_to_file"], True)
        out = config.SettingsStoreV2(Path(tempfile.mkdtemp()) / "s.json")
        self.assertIs(out.save({"metadata_write_to_file": False})["metadata_write_to_file"], True)
        self.assertIs(config.SettingsStoreV2._sanitize(
            {"settings_version": 2, "metadata_write_to_file": False})["metadata_write_to_file"], True)


if __name__ == "__main__":
    unittest.main()
