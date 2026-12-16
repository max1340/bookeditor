# -*- coding: utf-8 -*-
"""Контракт собственного оформления установщика (installer/shell.iss, make_whatsnew.py)."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
INSTALLER = ROOT_DIR / "installer"


def _load_whatsnew():
    spec = importlib.util.spec_from_file_location("make_whatsnew", INSTALLER / "make_whatsnew.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class InstallerShellContractTests(unittest.TestCase):
    def setUp(self):
        self.setup = (INSTALLER / "setup.iss").read_text(encoding="utf-8")
        self.shell = (INSTALLER / "shell.iss").read_text(encoding="utf-8-sig")

    def test_folder_and_welcome_pages_stay_on(self):
        self.assertIn("DisableDirPage=no", self.setup)
        self.assertIn("DisableWelcomePage=no", self.setup)
        self.assertIn("PrivilegesRequired=lowest", self.setup)
        self.assertIn('#include "shell.iss"', self.setup)

    def test_no_account_note_on_welcome_page(self):
        low = self.shell.lower()
        self.assertNotIn("учётной записи", low)
        self.assertNotIn("administrator rights", low)
        self.assertNotIn("WelcomeNote", self.shell)

    def test_folder_page_is_styled(self):
        for needle in (
            "WizardForm.SelectDirPage",
            "WizardForm.DirEdit",
            "WizardForm.DirBrowseButton",
            "MakeCover(WizardForm.DirBrowseButton",
            "WizardForm.SelectDirBitmapImage.Visible := False",
        ):
            self.assertIn(needle, self.shell)

    def test_finish_page_is_styled_and_keeps_stock_launch_logic(self):
        for needle in (
            "WizardForm.FinishedPage",
            "WizardForm.RunList.Checked[0]",
            "CustomMessage('WhatsNewBody')",
            "ActiveLanguage = 'russian'",
            '#include "whatsnew.iss"',
        ):
            self.assertIn(needle, self.shell)
        # [Run] со стандартным postinstall остаётся: запуск после «Готово» делает Inno
        self.assertIn("nowait postinstall skipifsilent", self.setup)

    def test_os_language_autodetect_and_custom_messages_parity(self):
        import re
        self.assertIn("ShowLanguageDialog=no", self.setup)
        self.assertIn("LanguageDetectionMethod=uilanguage", self.setup)
        lang_sec = self.setup.split("[Languages]", 1)[1].split("[", 1)[0]
        en_pos = lang_sec.index('Name: "english"')
        ru_pos = lang_sec.index('Name: "russian"')
        self.assertLess(en_pos, ru_pos, "english must be first so non-Russian OSes fall back to English")
        cm_sec = self.shell.split("[CustomMessages]", 1)[1].split("[", 1)[0]
        ru_keys = set(re.findall(r"^russian\.([^=]+)=", cm_sec, re.M))
        en_keys = set(re.findall(r"^english\.([^=]+)=", cm_sec, re.M))
        self.assertTrue(ru_keys)
        self.assertEqual(ru_keys, en_keys)

    def test_release_workflow_regenerates_whatsnew_before_iscc(self):
        wf = (ROOT_DIR / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn("make_whatsnew.py --version", wf)
        self.assertLess(wf.index("make_whatsnew.py"), wf.index("& $iscc"))


class WhatsNewGeneratorTests(unittest.TestCase):
    def test_committed_file_matches_changelog_top_version(self):
        mod = _load_whatsnew()
        ver, items = mod.build(None)
        self.assertTrue(items)
        self.assertLessEqual(len(items), mod.MAX_ITEMS)
        expected = ("﻿" + mod.render(ver, items)).encode("utf-8")
        # на CI git может отдать файл с CRLF: сравниваем без учёта перевода строки
        actual = (INSTALLER / "whatsnew.iss").read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(
            actual, expected,
            "installer/whatsnew.iss устарел: python installer/make_whatsnew.py",
        )

    def test_percent_is_escaped_and_dev_section_skipped(self):
        mod = _load_whatsnew()
        self.assertEqual(
            mod.render("1.0.0", ["Скорость +50%"]).count("%%"), 1,
        )
        ver, items = mod.build(None)
        self.assertFalse(any("app/core" in i or "frontend/js" in i for i in items))

    def test_title_prefers_bold_lead_and_is_short(self):
        mod = _load_whatsnew()
        self.assertEqual(mod._title("**Расходы на ИИ.** Длинное описание."), "Расходы на ИИ")
        long = mod._title("Очень " * 40 + "длинный пункт")
        self.assertLessEqual(len(long), mod.MAX_LEN)


if __name__ == "__main__":
    unittest.main()
