# -*- coding: utf-8 -*-
"""Страж: тесты не должны писать в реальный профиль пользователя (библиотека, %APPDATA%)."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

from app.core import config


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


class SandboxGuardTests(unittest.TestCase):
    def test_default_library_dir_is_inside_temp_profile(self) -> None:
        profile = Path(os.environ["USERPROFILE"])
        self.assertIn("fb2_studio_", profile.name, "профиль тестов не подменён")
        library = Path(config.DEFAULT_SETTINGS_V2["library_dir"])
        self.assertTrue(
            _is_inside(library, profile),
            f"библиотека по умолчанию {library} лежит вне временного профиля {profile}",
        )

    def test_appdata_is_temp_profile(self) -> None:
        self.assertIn("fb2_studio_", Path(os.environ["APPDATA"]).name)


if __name__ == "__main__":
    unittest.main()
