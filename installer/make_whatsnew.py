# -*- coding: utf-8 -*-
"""Блок «Что нового» для страницы завершения установщика из CHANGELOG.md.

Запуск: python installer/make_whatsnew.py [--version X.Y.Z]
Без --version берётся самая новая версия из CHANGELOG. Результат: installer/whatsnew.iss
(кастомные сообщения Inno Setup; подключается из shell.iss). Только стандартная библиотека.
Файл whatsnew.iss хранится в репозитории, а в релизной сборке пересоздаётся под версию тега.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = ROOT / "CHANGELOG.md"
OUT = Path(__file__).resolve().parent / "whatsnew.iss"

MAX_ITEMS = 5
MAX_LEN = 90
SKIP_SECTIONS = ("разработчик",)


def _section(text: str, version: str | None) -> tuple[str, str]:
    heads = list(re.finditer(r"^## \[([^\]]+)\][^\n]*$", text, re.M))
    for i, m in enumerate(heads):
        if version is None or m.group(1) == version:
            end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
            return m.group(1), text[m.end():end]
    raise SystemExit(f"В CHANGELOG нет версии {version}")


def _title(bullet: str) -> str:
    """Короткая строка из пункта: жирный заголовок, иначе первая фраза."""
    m = re.match(r"\*\*(.+?)\*\*", bullet)
    s = m.group(1) if m else re.split(r"(?<=[.!?;])\s", bullet, maxsplit=1)[0]
    s = re.sub(r"[`*_]", "", s).strip().rstrip(".;:")
    if len(s) > MAX_LEN:
        s = s[: MAX_LEN - 1].rsplit(" ", 1)[0].rstrip(",;:—- ") + "…"
    return s


def build(version: str | None = None) -> tuple[str, list[str]]:
    ver, body = _section(CHANGELOG.read_text(encoding="utf-8"), version)
    items: list[str] = []
    skip = False
    for line in body.splitlines():
        if line.startswith("### "):
            skip = any(w in line.lower() for w in SKIP_SECTIONS)
        elif line.startswith("- ") and not skip:
            title = _title(line[2:].strip())
            if title and title not in items:
                items.append(title)
    return ver, items[:MAX_ITEMS]


def render(ver: str, items: list[str]) -> str:
    # В CustomMessages процент надо удваивать, перевод строки — %n.
    esc = lambda s: s.replace("%", "%%")
    lines = [
        "; Создаётся installer/make_whatsnew.py из CHANGELOG.md. Руками не править.",
        "[CustomMessages]",
        f"russian.WhatsNewTitle=Что нового в версии {esc(ver)}",
        "russian.WhatsNewBody=" + "%n".join("• " + esc(i) for i in items),
        # CHANGELOG ведётся по-русски: английскому интерфейсу блок не показываем (см. shell.iss),
        # а строки нужны, чтобы компилятор не предупреждал об отсутствующем переводе.
        f"english.WhatsNewTitle=What's new in {esc(ver)}",
        "english.WhatsNewBody=",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version")
    args = ap.parse_args(argv)
    ver, items = build(args.version)
    if not items:
        print(f"Для версии {ver} в CHANGELOG нет пунктов для «Что нового»", file=sys.stderr)
        return 1
    # UTF-8 с BOM: так Inno Setup читает включаемый файл с кириллицей.
    OUT.write_bytes(b"\xef\xbb\xbf" + render(ver, items).encode("utf-8"))
    print(f"whatsnew.iss: версия {ver}, пунктов {len(items)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
