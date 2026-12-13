# -*- coding: utf-8 -*-
"""Сборка standalone-приложения FB2RepairStudio.exe через PyInstaller."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
ICON_PATH = ROOT / "app_icon.ico"


def ensure_icon(path: Path = ICON_PATH) -> Path:
    """Генерирует минималистичную монохромную иконку книги (.ico) для EXE."""
    if path.exists():
        return path

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Тёмный скруглённый квадрат-основа (#111215)
    draw.rounded_rectangle(
        [(16, 16), (size - 16, size - 16)],
        radius=48,
        fill=(17, 18, 21, 255),
    )

    # Раскрытая книга: две белые страницы + тёмный корешок
    draw.rounded_rectangle([(54, 68), (124, 188)], radius=10, fill=(255, 255, 255, 255))
    draw.rounded_rectangle([(132, 68), (202, 188)], radius=10, fill=(238, 240, 244, 255))

    # Имитация строк текста на левой и правой страницах
    for y in (92, 114, 136, 158):
        draw.rounded_rectangle([(68, y), (110, y + 8)], radius=4, fill=(17, 18, 21, 255))
        draw.rounded_rectangle([(146, y), (188, y + 8)], radius=4, fill=(100, 105, 115, 255))

    img.save(
        str(path),
        format="ICO",
        sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    return path


def main() -> int:
    icon = ensure_icon()
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "FB2RepairStudio",
        "--paths",
        str(ROOT),
        "--icon",
        str(icon),
        "--add-data",
        f"{icon};.",
        "--collect-data",
        "customtkinter",
        "--collect-data",
        "certifi",
        "--collect-submodules",
        "charset_normalizer",
        "--hidden-import",
        "lxml._elementpath",
        "--hidden-import",
        "lxml.etree",
        "--hidden-import",
        "lxml.html",
        "--hidden-import",
        "PIL._tkinter_finder",
        str(ROOT / "fb2_repair_app.py"),
    ]
    print("Запуск PyInstaller:", " ".join(cmd))
    rc = subprocess.run(cmd, cwd=str(ROOT)).returncode
    if rc != 0:
        print(f"Ошибка сборки PyInstaller (код {rc})")
        return rc

    dist_exe = ROOT / "dist" / "FB2RepairStudio.exe"
    if not dist_exe.is_file():
        print("Не найден собранный файл:", dist_exe)
        return 1

    target_exe = ROOT / "FB2RepairStudio.exe"
    shutil.copy2(dist_exe, target_exe)
    size_mb = target_exe.stat().st_size / (1024 * 1024)
    print(f"Готово: {target_exe} ({size_mb:.1f} МБ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
