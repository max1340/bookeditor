# -*- coding: utf-8 -*-
"""Книга без исправления, в которой проверка ничего не нашла, не остаётся «спорной» в счётчике."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import library as lib  # noqa: E402
from app.core import metadata_fix as mfix  # noqa: E402
from app.core import web_search as ws  # noqa: E402


class CheckedMarkTests(unittest.TestCase):
    def test_signature_follows_title_and_author(self):
        self.assertEqual(mfix.check_signature(" Маяк ", None), mfix.check_signature("Маяк", ""))
        self.assertNotEqual(mfix.check_signature("Маяк", ""), mfix.check_signature("Маяк", "Иван Петров"))

    def test_recent_empty_check_is_not_repeated(self):
        now = 10 * mfix.AUTHOR_RECHECK_MS
        sig = mfix.check_signature("Маяк Архимеда", "")
        self.assertTrue(mfix.is_open_suspect(None, "Маяк Архимеда", "", "x", now_ms=now))
        self.assertFalse(mfix.is_open_suspect(
            None, "Маяк Архимеда", "", "x", now_ms=now, checked_at=now - 1000, checked_sig=sig))

    def test_mark_expires_and_follows_changes(self):
        now = 10 * mfix.AUTHOR_RECHECK_MS
        sig = mfix.check_signature("Маяк Архимеда", "")
        old = now - mfix.AUTHOR_RECHECK_MS - 1
        self.assertTrue(mfix.is_open_suspect(None, "Маяк Архимеда", "", "x", now_ms=now, checked_at=old, checked_sig=sig))
        self.assertTrue(mfix.is_open_suspect(
            None, "Маяк Архимеда", "Петров И.", "x", now_ms=now, checked_at=now - 5, checked_sig=sig))
        self.assertTrue(mfix.is_open_suspect(
            None, "Маяк Архимеда", "", "x", now_ms=now, checked_at="bad", checked_sig=sig))

    def test_mark_survives_resave(self):
        self.assertIn("metadata_checked_at", lib.PRESERVED_ENTRY_FIELDS)
        self.assertIn("metadata_checked_sig", lib.PRESERVED_ENTRY_FIELDS)


class ScanMarksCleanBookTests(unittest.TestCase):
    def test_book_without_fix_is_remembered_and_counter_drops(self):
        sys.path.insert(0, str(STUDIO_DIR / "tests"))
        from test_metadata_fix import BridgeMetadataFixTests

        with tempfile.TemporaryDirectory() as td:
            helper = BridgeMetadataFixTests("test_scan_without_ai_gives_clean_suggestion")
            bridge, store, _out, _orig = helper._bridge(Path(td), False)
            store.patch_entry("lib_z", {"title": "Зона дремлет", "author": ""})
            self.assertTrue(bridge.get_library()["library"][0]["metadata_suspect"])
            with mock.patch.object(ws, "search_web", return_value=[]), \
                    mock.patch.object(mfix, "best_web_author", return_value=("", "")):
                snap = helper._scan(bridge)
            self.assertEqual(snap["results"], [])
            entry = store.get_entry("lib_z")
            self.assertGreater(entry["metadata_checked_at"], 0)
            self.assertEqual(entry["metadata_checked_sig"], mfix.check_signature("Зона дремлет", ""))
            self.assertFalse(bridge.get_library()["library"][0]["metadata_suspect"])
            self.assertEqual(helper._scan(bridge)["total"], 0)
            # Автора вписали руками иначе — проверка снова возможна (подпись изменилась).
            store.patch_entry("lib_z", {"author": "Петров И."})
            self.assertTrue(bridge.get_library()["library"][0]["metadata_suspect"])

    def test_dismiss_keeps_book_as_is_until_it_changes(self):
        sys.path.insert(0, str(STUDIO_DIR / "tests"))
        from test_metadata_fix import BridgeMetadataFixTests

        with tempfile.TemporaryDirectory() as td:
            helper = BridgeMetadataFixTests("test_scan_without_ai_gives_clean_suggestion")
            bridge, store, _out, _orig = helper._bridge(Path(td), False)
            store.patch_entry("lib_z", {"title": "Зона дремлет", "author": ""})
            self.assertTrue(bridge.get_library()["library"][0]["metadata_suspect"])
            res = bridge.dismiss_metadata_check("lib_z")
            self.assertTrue(res["ok"])
            self.assertFalse(bridge.get_library()["library"][0]["metadata_suspect"])
            self.assertIn("metadata_ignored_sig", lib.PRESERVED_ENTRY_FIELDS)
            store.patch_entry("lib_z", {"author": "Петров И."})
            self.assertTrue(bridge.get_library()["library"][0]["metadata_suspect"])
            self.assertFalse(bridge.dismiss_metadata_check("missing")["ok"])


if __name__ == "__main__":
    unittest.main()
