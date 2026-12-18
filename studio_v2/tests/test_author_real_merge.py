# -*- coding: utf-8 -*-
"""Тесты этапа 4: нечёткое сопоставление авторов, кэш ИИ, реальное слияние/откат, конфликты форматов."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from lxml import etree

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import author_merge  # noqa: E402
from app.core import library as lib_store  # noqa: E402
from app.core import metadata_audit as maudit  # noqa: E402
from app.server.state import StudioService  # noqa: E402

FB2_NS = "http://www.gribuser.ru/xml/fictionbook/2.0"


def _fb2_bytes(title: str, first: str, last: str, body: str = "Первый абзац текста книги.") -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<FictionBook xmlns="{FB2_NS}">'
        "<description><title-info>"
        f"<genre>sf</genre><author><first-name>{first}</first-name><last-name>{last}</last-name></author>"
        f"<book-title>{title}</book-title><lang>ru</lang>"
        "</title-info>"
        "<document-info><author><nickname>test</nickname></author>"
        "<date>2026-01-01</date><id>test-id</id><version>1.0</version></document-info>"
        "</description>"
        f"<body><section><p>{body}</p></section></body>"
        "</FictionBook>"
    ).encode("utf-8")


def _epub_bytes(path: Path, title: str, creator: str, body: str = "Первый абзац текста книги.") -> Path:
    container = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
        "</container>"
    )
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="bookid" version="2.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title>{title}</dc:title>"
        f"<dc:creator>{creator}</dc:creator>"
        "<dc:language>ru</dc:language>"
        '<dc:identifier id="bookid">urn:uuid:test-1</dc:identifier>'
        "</metadata>"
        "<manifest>"
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        "</manifest>"
        "<spine><itemref idref=\"ch1\"/></spine>"
        "</package>"
    )
    xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>1</title></head>'
        f"<body><p>{body}</p></body></html>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/ch1.xhtml", xhtml)
    return path


class FuzzyAuthorMatchTests(unittest.TestCase):
    def test_rowling_typo_suggested_locally(self):
        out = author_merge.suggest_duplicates({"Джоан Роулинг": 2, "Джоанн Роулинг": 1})
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["into"], "Джоан Роулинг")
        self.assertEqual(out[0]["source"], "Джоанн Роулинг")
        self.assertFalse(author_merge.names_conflict("Джоан Роулинг", "Джоанн Роулинг"))

    def test_distinct_names_still_not_suggested(self):
        self.assertEqual(author_merge.suggest_duplicates({"Николай Грошев": 2, "Наталья Грошев": 1}), [])
        self.assertTrue(author_merge.names_conflict("Николай Грошев", "Наталья Грошев"))

    def test_short_first_names_not_fuzzy_matched(self):
        self.assertEqual(author_merge.suggest_duplicates({"Аня Петрова": 1, "Аля Петрова": 1}), [])


class AuthorAiCacheTests(unittest.TestCase):
    def test_cache_persists_across_service_restart_and_invalidates_on_change(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lib_dir = root / "lib"
            svc1 = StudioService(config_path=root / "settings.json", library_data_dir=lib_dir)
            svc1._library.upsert_entry({"id": "b1", "title": "К1", "author": "Стивен Кинг", "status": "done"})
            svc1._library.upsert_entry({"id": "b2", "title": "К2", "author": "Stephen King", "status": "done"})
            names_hash = author_merge.author_names_hash(["Стивен Кинг", "Stephen King"])
            svc1._library.author_ai_cache.save(
                names_hash,
                [{"names": ["Стивен Кинг", "Stephen King"], "confidence": 0.95, "reason": "транслитерация"}],
                model="test-model",
            )
            svc2 = StudioService(config_path=root / "settings.json", library_data_dir=lib_dir)
            ov = svc2.get_author_overview()
            ai = ov["author_ai"]
            self.assertTrue(ai["checked"])
            self.assertEqual(ai["model"], "test-model")
            self.assertEqual([(s["source"], s["into"]) for s in ai["suggestions"]], [("Stephen King", "Стивен Кинг")])

            # Добавился новый автор — хэш изменился, старый кэш не подходит
            svc2._library.upsert_entry({"id": "b3", "title": "К3", "author": "Велес", "status": "done"})
            ov2 = svc2.get_author_overview()
            self.assertFalse(ov2["author_ai"]["checked"])

            # Повреждённый кэш игнорируется без падения
            svc2._library.author_ai_cache.path.write_text("{bad json", encoding="utf-8")
            self.assertIsNone(svc2._library.author_ai_cache.get(names_hash))


class RealAuthorMergeAndUnmergeTests(unittest.TestCase):
    def _setup_books(self, root: Path):
        out_root = root / "out_lib"
        out_root.mkdir(parents=True)
        lib_dir = root / "appdata_lib"

        # 1. FB2 финализированная книга с папкой на диске
        b1_dir = out_root / "Джоанн Роулинг" / "Гарри Поттер"
        b1_dir.mkdir(parents=True)
        b1_out = b1_dir / "Гарри Поттер_fixed.fb2"
        b1_src = root / "hp1.fb2"
        raw1 = _fb2_bytes("Гарри Поттер", "Джоанн", "Роулинг")
        b1_out.write_bytes(raw1)
        b1_src.write_bytes(raw1)

        # 2. Native EPUB финализированная книга с папкой на диске
        b2_dir = out_root / "Джоанн Роулинг" / "Тайная комната"
        b2_dir.mkdir(parents=True)
        b2_out = b2_dir / "Тайная комната_fixed.epub"
        b2_src = root / "hp2.epub"
        _epub_bytes(b2_out, "Тайная комната", "Джоанн Роулинг")
        _epub_bytes(b2_src, "Тайная комната", "Джоанн Роулинг")

        svc = StudioService(config_path=root / "settings.json", library_data_dir=lib_dir)
        svc._settings = svc._store.save({"library_dir": str(out_root)})
        svc._library.upsert_entry({
            "id": "hp1",
            "title": "Гарри Поттер",
            "author": "Джоанн Роулинг",
            "status": "done",
            "finalized": True,
            "out_format": "fb2",
            "source_path": str(b1_src),
            "book_dir": str(b1_dir),
            "output_path": str(b1_out),
        })
        svc._library.upsert_entry({
            "id": "hp2",
            "title": "Тайная комната",
            "author": "Джоанн Роулинг",
            "status": "done",
            "finalized": True,
            "out_format": "epub",
            "pipeline_mode": "native_epub",
            "source_path": str(b2_src),
            "book_dir": str(b2_dir),
            "output_path": str(b2_out),
        })
        svc._library.upsert_entry({
            "id": "hp0",
            "title": "Философский камень",
            "author": "Джоан Роулинг",
            "status": "done",
            "finalized": True,
        })
        return svc, out_root

    def test_real_merge_and_unmerge_updates_files_folders_and_aliases(self):
        with tempfile.TemporaryDirectory() as td:
            svc, out_root = self._setup_books(Path(td))
            res = svc.merge_authors(["Джоанн Роулинг"], "Джоан Роулинг")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["updated_books"], 2)
            self.assertEqual(res["skipped_processing"], [])

            e1 = svc._library.get_entry("hp1")
            e2 = svc._library.get_entry("hp2")
            self.assertEqual(e1["author"], "Джоан Роулинг")
            self.assertEqual(e2["author"], "Джоан Роулинг")
            self.assertTrue(e1["metadata_verified"])
            self.assertTrue(e2["metadata_verified"])

            # Файлы и папки реально обновлены и перенесены
            self.assertTrue(Path(e1["output_path"]).is_file())
            self.assertIn("Джоан Роулинг", e1["book_dir"])
            self.assertFalse((out_root / "Джоанн Роулинг").exists())
            fb2_root = etree.fromstring(Path(e1["output_path"]).read_bytes())
            self.assertEqual(fb2_root.findtext(f".//{{{FB2_NS}}}title-info/{{{FB2_NS}}}author/{{{FB2_NS}}}first-name"), "Джоан")

            with zipfile.ZipFile(e2["output_path"], "r") as zf:
                opf_txt = zf.read("OEBPS/content.opf").decode("utf-8")
            self.assertIn("Джоан Роулинг", opf_txt)
            self.assertNotIn("Джоанн Роулинг", opf_txt)

            # Правило для будущих импортов сохранено
            self.assertEqual(
                author_merge.resolve_alias("Джоанн Роулинг", svc._library.author_aliases.aliases()),
                "Джоан Роулинг",
            )

            # Откат возвращает прежние паспорта, файлы и папки
            un = svc.unmerge_author("Джоан Роулинг")
            self.assertTrue(un["ok"], un)
            self.assertEqual(un["restored_books"], 2)
            e1_back = svc._library.get_entry("hp1")
            e2_back = svc._library.get_entry("hp2")
            self.assertEqual(e1_back["author"], "Джоанн Роулинг")
            self.assertEqual(e2_back["author"], "Джоанн Роулинг")
            self.assertIn("Джоанн Роулинг", e1_back["book_dir"])
            self.assertEqual("Джоанн", etree.fromstring(Path(e1_back["output_path"]).read_bytes()).findtext(
                f".//{{{FB2_NS}}}title-info/{{{FB2_NS}}}author/{{{FB2_NS}}}first-name"
            ))
            with zipfile.ZipFile(e2_back["output_path"], "r") as zf:
                self.assertIn("Джоанн Роулинг", zf.read("OEBPS/content.opf").decode("utf-8"))

    def test_processing_books_are_skipped_and_listed(self):
        with tempfile.TemporaryDirectory() as td:
            svc, _out_root = self._setup_books(Path(td))
            with mock.patch.object(svc, "_entry_is_processing", side_effect=lambda eid, e: eid == "hp1"):
                res = svc.merge_authors(["Джоанн Роулинг"], "Джоан Роулинг")
            self.assertTrue(res["ok"])
            self.assertEqual(res["updated_books"], 1)
            self.assertEqual([x["id"] for x in res["skipped_processing"]], ["hp1"])
            # hp1 не тронут, hp2 обновлён
            self.assertEqual(svc._library.get_entry("hp1")["author"], "Джоанн Роулинг")
            self.assertEqual(svc._library.get_entry("hp2")["author"], "Джоан Роулинг")

    def test_future_import_uses_saved_alias_rule(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = StudioService(config_path=root / "settings.json", library_data_dir=root / "lib")
            svc._library.author_aliases.merge(["Джоанн Роулинг"], "Джоан Роулинг")
            fb2 = root / "new_hp.fb2"
            fb2.write_bytes(_fb2_bytes("Кубок огня", "Джоанн", "Роулинг"))
            res = svc.add_paths([str(fb2)], source="picker")
            self.assertTrue(res["ok"])
            item = svc._items_by_id[res["added_ids"][0]]
            self.assertEqual(item["book_author"], "Джоан Роулинг")
            self.assertEqual(item.get("_alias_author_target"), "Джоан Роулинг")


class PassportEditOnlyAndFormatConflictsTests(unittest.TestCase):
    def test_update_item_passport_edits_draft_without_finalizing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_root = root / "out_lib"
            out_root.mkdir()
            svc = StudioService(config_path=root / "settings.json", library_data_dir=root / "lib")
            svc._settings = svc._store.save({"library_dir": str(out_root)})
            work_fb2 = svc._library.work_copy_path("draft1")
            work_fb2.parent.mkdir(parents=True, exist_ok=True)
            xml_txt = _fb2_bytes("11_Novyj_vektor", "Unknown", "Unknown").decode("utf-8")
            work_fb2.write_text(xml_txt, encoding="utf-8")
            svc._library.upsert_entry({
                "id": "draft1",
                "title": "11_Novyj_vektor",
                "author": "Unknown Unknown",
                "status": "done",
                "finalized": False,
                "work_path": str(work_fb2),
            }, session_payload={"editor_xml": xml_txt})
            svc._items_by_id["q1"] = {
                "id": "q1",
                "path": str(root / "11_Novyj_vektor.fb2"),
                "name": "11_Novyj_vektor.fb2",
                "ext": "fb2",
                "encoding": "utf-8",
                "size_bytes": len(xml_txt),
                "save_target": "",
                "output_format": "",
                "status": "done",
                "status_label": "Готово",
                "stage_detail": "",
                "finalized": False,
                "library_id": "draft1",
                "editor_xml": xml_txt,
                "baseline_editor_xml": xml_txt,
                "original_full_xml": xml_txt,
                "current_full_xml": xml_txt,
                "bin_map": {},
                "edits": [],
                "_applied_decisions": {},
                "_xml_dirty_decisions": False,
                "logs": [],
                "log_entries": [],
                "stats": None,
                "excluded_auto_terms": [],
                "book_title": "11_Novyj_vektor",
                "book_author": "Unknown Unknown",
            }
            res = svc.update_item_passport("q1", {
                "title": "Новый вектор",
                "author": "Николай Грошев",
                "series": "Новый вектор",
                "series_no": 2,
            })
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["changed"])
            entry = svc._library.get_entry("draft1")
            self.assertEqual(entry["title"], "Новый вектор")
            self.assertEqual(entry["author"], "Николай Грошев")
            self.assertTrue(entry["metadata_verified"])
            self.assertFalse(entry["finalized"])
            # Итоговая папка в Documents не создавалась — книга остаётся черновиком
            self.assertEqual(list(out_root.iterdir()), [])

    def test_library_format_conflict_detected_and_shown_in_scan(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = StudioService(config_path=root / "settings.json", library_data_dir=root / "lib")
            shared_text = " ".join(["Жаркий ветер гнал песок по дюнам разрушенного города"] * 12)
            fb2_p = root / "sand.fb2"
            epub_p = root / "sand.epub"
            fb2_p.write_bytes(_fb2_bytes("Песок", "Джеймс", "Роллинс", body=shared_text))
            _epub_bytes(epub_p, "Песок", "Хью Хауи", body=shared_text)
            svc._library.upsert_entry({
                "id": "sand_fb2", "title": "Песок", "author": "Джеймс Роллинс",
                "status": "done", "finalized": True, "out_format": "fb2",
                "source_path": str(fb2_p), "output_path": str(fb2_p),
            })
            svc._library.upsert_entry({
                "id": "sand_epub", "title": "Песок", "author": "Хью Хауи",
                "status": "done", "finalized": True, "out_format": "epub",
                "source_path": str(epub_p), "output_path": str(epub_p),
            })
            lib_res = svc.get_library()
            self.assertEqual(lib_res["format_conflicts"], 1)
            by_id = {e["id"]: e for e in lib_res["library"]}
            self.assertIn("format_conflict", by_id["sand_fb2"])
            self.assertIn("format_conflict", by_id["sand_epub"])
            self.assertEqual(by_id["sand_fb2"]["format_conflict"]["formats"], ["EPUB", "FB2"])

            with mock.patch.object(svc, "_meta_ai_settings", return_value=None):
                svc.start_metadata_scan()
                for _ in range(200):
                    snap = svc.get_metadata_scan()
                    if not snap["running"]:
                        break
                    time.sleep(0.02)
            self.assertTrue(any(r.get("kind") == "format_conflict" for r in snap["results"]), snap)


class Stage4FrontendContractTests(unittest.TestCase):
    def test_stage4_ui_and_routes_wired(self):
        html = (STUDIO_DIR / "frontend" / "index.html").read_text(encoding="utf-8")
        for dom_id in (
            "btn-lib-order", "lib-order-count", "modal-lib-order",
            "tab-order-passports", "tab-order-authors",
            "panel-order-passports", "panel-order-authors", "lib-authors-datalist",
        ):
            self.assertIn(f'id="{dom_id}"', html)
        routes = (STUDIO_DIR / "app" / "server" / "routes.py").read_text(encoding="utf-8")
        self.assertIn("/passport", routes)
        api_js = (STUDIO_DIR / "frontend" / "js" / "api.js").read_text(encoding="utf-8")
        self.assertIn("update_item_passport", api_js)
        main_js = (STUDIO_DIR / "frontend" / "js" / "main.js").read_text(encoding="utf-8")
        works_js = (STUDIO_DIR / "frontend" / "js" / "libraryworks.js").read_text(encoding="utf-8")
        self.assertIn("lib-fmt-badge", works_js)
        self.assertIn("lib-conflict-badge", main_js)
        self.assertIn("editActiveBookPassport", main_js)


if __name__ == "__main__":
    unittest.main()
