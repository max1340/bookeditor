# -*- coding: utf-8 -*-
"""Генератор растровых ресурсов установщика из дизайн-токенов приложения.

Цвета берутся из studio_v2/frontend/css/tokens.css, чтобы установщик и приложение
не расходились. Запуск: python installer/make_assets.py  (нужен Pillow).
Результат: installer/assets/*.bmp (24-bit, как требует Inno Setup для WizardImageFile).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
TOKENS = ROOT / "studio_v2" / "frontend" / "css" / "tokens.css"
ICON = ROOT / "app_icon.ico"
OUT = Path(__file__).resolve().parent / "assets"

# Базовый размер левой панели Inno Setup modern-стиля при 96 DPI и коэффициенты масштаба.
BASE_W, BASE_H = 164, 314
SCALES = {"100": 1.0, "125": 1.25, "150": 1.5, "200": 2.0}


def token(css: str, name: str) -> tuple[int, int, int]:
    m = re.search(rf"--{re.escape(name)}\s*:\s*#([0-9A-Fa-f]{{6}})", css)
    if not m:
        raise SystemExit(f"Токен --{name} не найден в tokens.css")
    h = m.group(1)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def hero(size: tuple[int, int], bg: tuple, line: tuple, icon: Image.Image) -> Image.Image:
    """Тёмная панель: иконка приложения сверху и тонкая линия-акцент снизу."""
    w, h = size
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    s = w / BASE_W
    side = int(72 * s)
    ic = icon.resize((side, side), Image.LANCZOS)
    img.paste(ic, ((w - side) // 2, int(56 * s)), ic)
    # Тонкая линия в духе строки прогресса приложения.
    y = h - int(44 * s)
    d.rectangle([int(28 * s), y, w - int(28 * s), y + max(1, int(1 * s))], fill=line)
    return img


def main() -> int:
    css = TOKENS.read_text(encoding="utf-8")
    bg = token(css, "accent")          # графитовый акцент приложения
    line = token(css, "graphite-3")    # тихая линия на тёмном
    icon = Image.open(ICON).convert("RGBA")
    OUT.mkdir(parents=True, exist_ok=True)
    for tag, k in SCALES.items():
        img = hero((round(BASE_W * k), round(BASE_H * k)), bg, line, icon)
        img.save(OUT / f"hero-{tag}.bmp", format="BMP")
    # Маленькая картинка заголовка внутренних страниц не используется (скрыта в оболочке).
    print("Готово:", ", ".join(sorted(p.name for p in OUT.glob("*.bmp"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
