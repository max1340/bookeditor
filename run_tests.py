# -*- coding: utf-8 -*-
"""Общий раннер всех тестов проекта FB2 Repair Studio.

Шаги: 1) генерация фикстур в ./test_books, 2) тесты движка и импорта,
3) тесты API, импорта FB2 и лайв-превью, 4) GUI smoke-тест.
Код выхода = 1 при любом провале.

Запуск:  python run_tests.py
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

STEPS = [
    ("Генерация тестовых книг", [sys.executable, str(ROOT / "tests" / "make_fixtures.py")]),
    ("Тесты движка и импорта форматов", [sys.executable, str(ROOT / "tests" / "test_engine_imports.py")]),
    ("Тесты API, импорта FB2 и лайв-превью", [sys.executable, str(ROOT / "tests" / "test_live_preview_and_api.py")]),
    ("GUI smoke-тест (дизайн, API, лайв-превью)", [sys.executable, str(ROOT / "tests" / "test_gui_smoke.py")]),
]


def main():
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    failed_steps = []
    for i, (name, cmd) in enumerate(STEPS, 1):
        print("\n" + "#" * 64)
        print(f"# ШАГ {i}/{len(STEPS)}: {name}")
        print("#" * 64)
        rc = subprocess.run(cmd, cwd=str(ROOT), env=env).returncode
        if rc != 0:
            failed_steps.append(name)

    print("\n" + "=" * 64)
    if failed_steps:
        print("ИТОГ: ПРОВАЛЕННЫЕ ШАГИ:")
        for s in failed_steps:
            print("  -", s)
        sys.exit(1)
    print(f"ИТОГ: ВСЕ ШАГИ ПРОЙДЕНЫ ({len(STEPS)})")


if __name__ == "__main__":
    main()
