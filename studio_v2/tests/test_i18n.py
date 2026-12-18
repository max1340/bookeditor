# -*- coding: utf-8 -*-
"""Тесты мультиязычности (ru/en) для бэкенда и фронтенда Studio v2."""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio_v2.app.core import i18n
from studio_v2.app.core import messages as msg_catalog
from studio_v2.app.core.config import SettingsStoreV2
from studio_v2.app.core.formats.output import describe_available
from studio_v2.app.core.pipeline.eta import format_eta
from studio_v2.app.core.providers.catalog import estimate_run_cost, get_provider_defs_localized
from studio_v2.app.server.state import StudioService

STUDIO_DIR = Path(__file__).resolve().parents[1]


class FrontendI18nTests(unittest.TestCase):
    def test_frontend_i18n_contracts_via_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available")
        res = subprocess.run(
            [node, str(STUDIO_DIR / "tests" / "i18n_cases.mjs")],
            cwd=str(STUDIO_DIR.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}")


class BackendI18nTests(unittest.TestCase):
    def test_settings_store_follows_system_language_until_chosen(self):
        for system_lang in ("ru", "en"):
            with self.subTest(system=system_lang), mock.patch.object(
                i18n, "detect_system_lang", return_value=system_lang
            ), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "settings.json"
                # Свежая установка: файла нет.
                self.assertEqual(SettingsStoreV2(path).load()["ui_lang"], system_lang)
                # Обновление: старый файл настроек без выбранного языка.
                path.write_text('{"settings_version": 2, "use_ai": true}', encoding="utf-8")
                self.assertEqual(SettingsStoreV2(path).load()["ui_lang"], system_lang)
                # Явный выбор пользователя сильнее языка системы.
                path.write_text('{"settings_version": 2, "ui_lang": "en"}', encoding="utf-8")
                self.assertEqual(SettingsStoreV2(path).load()["ui_lang"], "en")
                path.write_text('{"settings_version": 2, "ui_lang": "ru"}', encoding="utf-8")
                self.assertEqual(SettingsStoreV2(path).load()["ui_lang"], "ru")

    def test_detect_system_lang_maps_windows_ui_language(self):
        class _Kernel:
            def __init__(self, lang_id):
                self._id = lang_id

            def GetUserDefaultUILanguage(self):
                return self._id

        for lang_id, expected in ((0x0419, "ru"), (0x0409, "en"), (0x0809, "en"), (0x0407, "en")):
            fake = mock.Mock(kernel32=_Kernel(lang_id))
            with self.subTest(lang_id=hex(lang_id)), mock.patch.dict(os.environ, clear=False), mock.patch.object(
                ctypes, "windll", fake, create=True
            ):
                os.environ.pop("FB2_STUDIO_UI_LANG", None)
                self.assertEqual(i18n.detect_system_lang(), expected)

    def test_settings_store_ui_lang_default_and_sanitize(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            i18n, "detect_system_lang", return_value="ru"
        ):
            store = SettingsStoreV2(Path(tmp) / "settings.json")
            loaded = store.load()
            self.assertEqual(loaded["ui_lang"], "ru")

            saved = store.save({"ui_lang": "en-US"})
            self.assertEqual(saved["ui_lang"], "en")
            self.assertEqual(store.load()["ui_lang"], "en")

            sanitized = store.save({"ui_lang": "fr"})
            self.assertEqual(sanitized["ui_lang"], "ru")

    def test_messages_catalog_ru_and_en(self):
        self.assertEqual(msg_catalog.status_label("running", lang="en"), "Running")
        self.assertEqual(msg_catalog.status_label("running", lang="ru"), "В работе")
        en_msg = msg_catalog.user_error("ERR_AUTH", lang="en")
        self.assertTrue(en_msg["message"])
        self.assertFalse(any("А" <= ch <= "я" or ch in "Ёё" for ch in en_msg["message"]))

    def test_backend_dictionaries_ru_en_parity(self):
        """Ключ без пары на другом языке, расхождение {плейсхолдеров} и кириллица в en не проходят."""
        import re

        ph = lambda s: sorted(re.findall(r"\{(\w+)(?::[^}]*)?\}", s))  # noqa: E731
        cyr = re.compile("[А-Яа-яЁё]")

        def check(name: str, ru: dict, en: dict) -> None:
            self.assertEqual(sorted(set(ru) - set(en)), [], f"{name}: нет в en")
            self.assertEqual(sorted(set(en) - set(ru)), [], f"{name}: нет в ru")
            for key in ru:
                ru_v, en_v = ru[key], en[key]
                ru_parts = ru_v if isinstance(ru_v, tuple) else (ru_v,)
                en_parts = en_v if isinstance(en_v, tuple) else (en_v,)
                self.assertEqual(len(ru_parts), len(en_parts), f"{name}: {key} — разная форма значения")
                for r, e in zip(ru_parts, en_parts):
                    self.assertEqual(ph(r), ph(e), f"{name}: {key} — плейсхолдеры ru/en различаются")
                    self.assertFalse(cyr.search(e), f"{name}: {key} — кириллица в en")

        check("i18n._STRINGS", i18n._STRINGS["ru"], i18n._STRINGS["en"])
        check("messages._CATALOG", msg_catalog._CATALOG, msg_catalog._CATALOG_EN)
        check("messages.STATUS_LABELS", msg_catalog.STATUS_LABELS, msg_catalog.STATUS_LABELS_EN)
        check("messages.IMPORT_KIND_LABELS", msg_catalog.IMPORT_KIND_LABELS, msg_catalog.IMPORT_KIND_LABELS_EN)

    def test_provider_defs_eta_cost_and_formats_en(self):
        defs_en = get_provider_defs_localized("en")
        local_en = next(p for p in defs_en if p["id"] == "local")
        self.assertEqual(local_en["label"], "Local")
        self.assertEqual(format_eta(95, lang="en"), "~1m 35s")
        est = estimate_run_cost(paragraphs=100, chars=12000, mode="smart", provider_id="local", model="test", lang="en")
        self.assertIn("Free", est["text"])
        fmts = describe_available(lang="en")
        self.assertTrue(any(f["id"] == "fb2" for f in fmts))

    def test_studio_service_switches_language(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(i18n, "detect_system_lang", return_value="ru"):
            tmp_path = Path(tmp)
            service = StudioService(config_path=tmp_path / "settings.json")
            init_ru = service.get_initial_state()
            self.assertEqual(init_ru["settings"]["ui_lang"], "ru")

            res_en = service.save_settings({"ui_lang": "en"})
            self.assertTrue(res_en["ok"])
            self.assertEqual(res_en["settings"]["ui_lang"], "en")
            local_en = next(p for p in res_en["provider_defs"] if p["id"] == "local")
            self.assertEqual(local_en["label"], "Local")
            self.assertEqual(res_en["connection"]["message"], "Not checked")


if __name__ == "__main__":
    unittest.main()
