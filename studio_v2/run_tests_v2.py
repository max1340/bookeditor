# -*- coding: utf-8 -*-
"""Единый раннер автотестов для FB2 Repair Studio v2."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent
TESTS_DIR = STUDIO_DIR / "tests"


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
