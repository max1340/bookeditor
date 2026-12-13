# -*- coding: utf-8 -*-
"""Сборка автономного FB2RepairStudio_v2.exe (WebView2) в папке studio_v2."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent
ROOT_DIR = STUDIO_DIR.parent


def main() -> int:
    assets_dir = STUDIO_DIR / "web_assets"
    build_dir = STUDIO_DIR / "build"
    entry = STUDIO_DIR / "web_ui.py"
    icon = ROOT_DIR / "app_icon.ico"

    if not assets_dir.is_dir():
        print(f"Не найдены web_assets: {assets_dir}")
        return 1

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "FB2RepairStudio_v2",
        "--distpath",
        str(STUDIO_DIR),
        "--workpath",
        str(build_dir),
        "--specpath",
        str(build_dir),
        "--paths",
        str(STUDIO_DIR),
        "--paths",
        str(ROOT_DIR),
        "--add-data",
        f"{assets_dir};web_assets",
        "--collect-all",
        "webview",
        "--collect-all",
        "pythonnet",
        "--collect-all",
        "clr_loader",
        "--collect-data",
        "certifi",
        "--collect-data",
        "pymorphy3_dicts_ru",
        "--collect-submodules",
        "charset_normalizer",
        "--hidden-import",
        "proofread_guard",
        "--hidden-import",
        "library_store",
        "--hidden-import",
        "ai_providers",
        "--hidden-import",
        "app_meta",
        "--hidden-import",
        "updater",
        "--hidden-import",
        "bottle",
        "--hidden-import",
        "proxy_tools",
        "--hidden-import",
        "lxml._elementpath",
        "--hidden-import",
        "lxml.etree",
        "--hidden-import",
        "lxml.html",
        "--hidden-import",
        "PIL._tkinter_finder",
    ]
    if icon.is_file():
        cmd.extend(["--icon", str(icon)])
    cmd.append(str(entry))

    print("Запуск PyInstaller:", " ".join(cmd))
    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        return proc.returncode

    exe_path = STUDIO_DIR / "FB2RepairStudio_v2.exe"
    if not exe_path.is_file():
        print("EXE не создан!")
        return 1

    if build_dir.is_dir():
        shutil.rmtree(build_dir, ignore_errors=True)

    print(f"Успешно собран: {exe_path} ({exe_path.stat().st_size / (1024 * 1024):.1f} МБ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
