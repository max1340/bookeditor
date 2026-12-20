# -*- coding: utf-8 -*-
"""Поиск недостающего автора в интернете: отдельный выключатель, не зависящий от ИИ."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parent.parent
for _p in (STUDIO_DIR, Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.core import config  # noqa: E402
from app.server import state as srv_state  # noqa: E402
from test_metadata_review import BridgeMetadataReviewTests  # noqa: E402


class WebLookupSettingTests(unittest.TestCase):
    def test_default_is_on_and_coerced_to_bool(self):
        self.assertIs(config.DEFAULT_SETTINGS_V2["metadata_web_lookup"], True)
        self.assertIs(config.SettingsStoreV2._sanitize({})["metadata_web_lookup"], True)
        self.assertIs(config.SettingsStoreV2._sanitize({"metadata_web_lookup": False})["metadata_web_lookup"], False)
        self.assertIs(config.SettingsStoreV2._sanitize({"metadata_web_lookup": "false"})["metadata_web_lookup"], False)
        self.assertIs(config.SettingsStoreV2._sanitize({"metadata_web_lookup": "мусор"})["metadata_web_lookup"], True)

    def test_frontend_wires_the_toggle_and_both_locales(self):
        front = STUDIO_DIR / "frontend"
        html = (front / "index.html").read_text(encoding="utf-8")
        js = (front / "js" / "settings.js").read_text(encoding="utf-8")
        self.assertIn('id="set-web-lookup"', html)
        self.assertIn("metadata_web_lookup", js)
        for name in ("ru.js", "en.js"):
            text = (front / "js" / "locales" / name).read_text(encoding="utf-8")
            self.assertIn('"set.webLookup"', text)
            self.assertIn('"set.webLookupDesc"', text)


class WebLookupGatingTests(unittest.TestCase):
    """Книга без автора: сеть трогаем только при включённой настройке, ИИ при этом не нужен."""

    setUp = BridgeMetadataReviewTests.setUp
    tearDown = BridgeMetadataReviewTests.tearDown
    _bridge = BridgeMetadataReviewTests._bridge
    _item = BridgeMetadataReviewTests._item

    def _lookup_calls(self, enabled: bool) -> int:
        bridge = self._bridge()
        bridge._settings = bridge._store.save({"metadata_web_lookup": enabled, "use_ai": False})
        item_id, _item, _out = self._item(bridge)
        with mock.patch.object(srv_state.mfix, "resolve_author_via_web", return_value=("", "")) as lookup:
            bridge.get_metadata_proposal(item_id)
        return lookup.call_count

    def test_lookup_runs_without_ai_when_enabled(self):
        self.assertGreaterEqual(self._lookup_calls(True), 1)

    def test_lookup_is_skipped_when_disabled(self):
        self.assertEqual(self._lookup_calls(False), 0)


if __name__ == "__main__":
    unittest.main()
