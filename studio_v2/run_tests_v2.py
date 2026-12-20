# -*- coding: utf-8 -*-
"""Единый раннер автотестов для FB2 Repair Studio v2."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent
TESTS_DIR = STUDIO_DIR / "tests"
os.environ.setdefault("FB2_STUDIO_UI_LANG", "ru")  # тесты ждут русский язык по умолчанию, а не язык системы
os.environ.setdefault("FB2_STUDIO_NO_WEB", "1")  # тесты не ходят в интернет
os.environ.setdefault("FB2_STUDIO_NO_AUTO_AUDIT", "1")  # без фонового ИИ-аудита очереди (как в conftest.py)

# Профиль пользователя подменяется ДО импорта app.*, чтобы тесты и --self-test не писали
# в реальные %APPDATA%\FB2RepairStudio и Документы\FB2 Repair Library. Подпроцессы наследуют переменные.
_TEST_PROFILE = tempfile.mkdtemp(prefix="fb2_studio_run_")
for _env_name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME"):
    os.environ[_env_name] = _TEST_PROFILE


def _pytest_style_modules() -> list[Path]:
    """Файлы тестов, написанные под pytest (fixtures/raises), а не unittest."""
    modules: list[Path] = []
    for path in sorted(TESTS_DIR.glob("test_*.py")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if "import pytest" in text or "from pytest" in text:
            modules.append(path)
    return modules


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    print("1) Запуск unit- и integration-тестов Studio v2...")
    loader = unittest.TestLoader()
    suite = loader.discover(str(TESTS_DIR), pattern="test_*.py")
    runner = unittest.TextTestRunner(verbosity=2)
    res = runner.run(suite)
    if not res.wasSuccessful():
        return 1

    pytest_modules = _pytest_style_modules()
    if pytest_modules:
        print("\n1b) Запуск pytest-тестов Studio v2...")
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "--tb=short",
                *[str(path) for path in pytest_modules],
            ],
            check=False,
        )
        if proc.returncode != 0:
            print(f"pytest завершился с кодом {proc.returncode}")
            return proc.returncode

    print("\n2) Проверка web_ui.py --self-test...")
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        report_path = tmp.name
    proc = subprocess.run(
        [sys.executable, str(STUDIO_DIR / "web_ui.py"), "--self-test", report_path],
        check=False,
    )
    Path(report_path).unlink(missing_ok=True)
    if proc.returncode != 0:
        print(f"--self-test завершился с кодом {proc.returncode}")
        return proc.returncode

    print("\nВсе проверки Studio v2 прошли успешно.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
