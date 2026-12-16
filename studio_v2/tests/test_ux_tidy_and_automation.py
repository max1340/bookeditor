# -*- coding: utf-8 -*-
"""Тесты улучшений UI/UX и автоматизации («Авторы», «Исправить названия», баннер полки)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import config as cfg  # noqa: E402
from app.server.state import StudioService  # noqa: E402


class TestUxTidyAndAutomation(unittest.TestCase):
    def test_auto_normalize_authors_setting_default_and_sanitize(self):
        self.assertFalse(cfg.DEFAULT_SETTINGS_V2["auto_normalize_authors"])
        s = cfg.SettingsStoreV2._sanitize({"auto_normalize_authors": True})
        self.assertTrue(s["auto_normalize_authors"])
        s2 = cfg.SettingsStoreV2._sanitize({"auto_normalize_authors": 0})
        self.assertFalse(s2["auto_normalize_authors"])

    def test_apply_metadata_fixes_supports_overrides_and_returns_author_suggestions(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = StudioService(
                config_path=root / "settings.json",
                library_data_dir=root / "library",
            )
            svc._library.upsert_entry({
                "id": "b1",
                "title": "11_Novyj_vektor-spcs_me",
                "author": "Unknown Unknown",
                "status": "done",
                "source_path": str(root / "b1.fb2"),
            })
            svc._library.upsert_entry({
                "id": "b2",
                "title": "Зона дремлет",
                "author": "Николай Грошев",
                "status": "done",
                "source_path": str(root / "b2.fb2"),
            })
            with svc._meta_lock:
                svc._meta_scan["results"] = [
                    {
                        "id": "b1",
                        "title": "11_Novyj_vektor-spcs_me",
                        "author": "Unknown Unknown",
                        "auto": True,
                        "proposal": {
                            "title": "Новый вектор",
                            "author": "Грошев Н.",
                            "series": "",
                            "series_no": "",
                            "method": "clean",
                            "confidence": 0.9,
                        },
                    }
                ]
            res = svc.apply_metadata_fixes(
                ["b1"],
                overrides={"b1": {"title": "Новый вектор. Том 1", "author": "Грошев Н."}},
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["applied_count"], 1)
            self.assertIn("author_suggestions", res)
            self.assertGreaterEqual(res["author_suggestions"], 1)
            entry = svc._library.get_entry("b1")
            self.assertEqual(entry["title"], "Новый вектор. Том 1")
            self.assertEqual(entry["author"], "Грошев Н.")

    def test_maybe_auto_merge_authors_respects_setting(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = StudioService(
                config_path=root / "settings.json",
                library_data_dir=root / "library",
            )
            svc._library.upsert_entry({
                "id": "b1",
                "title": "Книга 1",
                "author": "Николай Грошев",
                "status": "done",
                "source_path": str(root / "b1.fb2"),
            })
            svc._library.upsert_entry({
                "id": "b2",
                "title": "Книга 2",
                "author": "Грошев Н.",
                "status": "done",
                "source_path": str(root / "b2.fb2"),
            })
            self.assertEqual(svc._maybe_auto_merge_authors(), 0)
            svc.save_settings({"auto_normalize_authors": True})
            aliases = svc._library.author_aliases.aliases()
            self.assertTrue(aliases, "Expected obvious duplicate to be auto-merged when setting enabled")

    def test_frontend_ux_contracts(self):
        fe = STUDIO_DIR / "frontend"
        html = (fe / "index.html").read_text(encoding="utf-8")
        for dom_id in (
            "lib-tidy-banner",
            "btn-lib-tidy",
            "btn-lib-tidy-dismiss",
            "btn-metafix-next-authors",
            "set-auto-normalize-authors",
        ):
            self.assertIn(f'id="{dom_id}"', html)

        authors_js = (fe / "js" / "authors.js").read_text(encoding="utf-8")
        self.assertIn("data-authors-swap", authors_js)
        self.assertIn("data-authors-manual-preview", authors_js)
        self.assertIn("authors-merged-details", authors_js)

        ru_js = (fe / "js" / "locales" / "ru.js").read_text(encoding="utf-8")
        metafix_js = (fe / "js" / "metafix.js").read_text(encoding="utf-8")
        self.assertIn("data-metafix-edit", metafix_js)
        self.assertIn("metafix-source", metafix_js)
        self.assertIn('"mfix.srcWeb"', metafix_js)
        self.assertIn('"mfix.srcLibrary"', metafix_js)
        self.assertIn("из каталога", ru_js)
        self.assertIn("из серии в библиотеке", ru_js)


if __name__ == "__main__":
    unittest.main()
