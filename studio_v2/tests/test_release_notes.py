# -*- coding: utf-8 -*-
"""Контрактные проверки разбора changelog для окна обновления.

Сам разбор живёт во frontend-модуле release_notes.js (ES-модуль без сборщика).
Node-тест проверяет, что Markdown, таблицы артефактов, хеши и HTML не попадают
в интерфейс, а пробелы вокруг inline-фрагментов сохраняются.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parents[1]
CASES = Path(__file__).resolve().parent / "release_notes_cases.mjs"
NODE = shutil.which("node")

if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))


@unittest.skipUnless(NODE and CASES.is_file(), "Node.js недоступен — JS-проверка changelog пропущена")
class ReleaseNotesFrontendTests(unittest.TestCase):
    def test_release_notes_parser_contract(self):
        proc = subprocess.run(
            [NODE, str(CASES)],
            cwd=str(STUDIO_DIR.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("release_notes: ok", proc.stdout)
