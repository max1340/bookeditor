"""Статические контракты дизайн-системы фронтенда (без браузера).

Проверяют правила из plans/UI_AUDIT_2026-12-15.md (п. 0.2, 3.1, 3.2, 5.6):
- hex-цвета только в css/tokens.css;
- font-size только через токены, без литеральных px;
- штрих SVG-иконок — только 1.5;
- текстовые глифы вместо иконок не используются;
- тёмной темы нет (prefers-color-scheme / data-theme).
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
TOKENS_CSS = FRONTEND / "css" / "tokens.css"

HEX_RE = re.compile(r"(?<![\w-])#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})(?![\w-])")
FONT_SIZE_PX_RE = re.compile(r"font-size\s*:\s*[0-9.]+px", re.IGNORECASE)
STROKE_WIDTH_RE = re.compile(r"stroke-width\s*[=:]\s*\"?'?([0-9.]+)")
# Глифы, которые использовались как иконки. «×» как знак умножения («3–5× быстрее») не считается.
ICON_GLYPH_RE = re.compile(r"[✕⋯←↑↓✓▸]|(?<![0-9–\-])×")
THEME_RE = re.compile(r"prefers-color-scheme|data-theme", re.IGNORECASE)


def _files(*patterns: str) -> list[Path]:
    out: list[Path] = []
    for pattern in patterns:
        out.extend(sorted(FRONTEND.glob(pattern)))
    return [p for p in out if p.is_file()]


def _lines_with_numbers(path: Path):
    text = path.read_text(encoding="utf-8")
    for no, line in enumerate(text.splitlines(), 1):
        yield no, line


def _rel(path: Path) -> str:
    return path.relative_to(FRONTEND).as_posix()


class DesignTokenContractTests(unittest.TestCase):
    def test_css_files_exist(self) -> None:
        self.assertTrue(TOKENS_CSS.is_file(), "css/tokens.css должен существовать")
        self.assertGreater(len(_files("css/*.css")), 1)

    def test_no_hex_colors_outside_tokens(self) -> None:
        offenders: list[str] = []
        for path in _files("css/*.css"):
            if path == TOKENS_CSS:
                continue
            for no, line in _lines_with_numbers(path):
                if HEX_RE.search(line):
                    offenders.append(f"{_rel(path)}:{no}: {line.strip()[:120]}")
        self.assertEqual(offenders, [], "hex-цвета вне tokens.css:\n" + "\n".join(offenders[:40]))

    def test_no_literal_px_font_size(self) -> None:
        offenders: list[str] = []
        for path in _files("css/*.css", "*.html", "js/*.js"):
            if path == TOKENS_CSS:
                continue
            for no, line in _lines_with_numbers(path):
                if FONT_SIZE_PX_RE.search(line):
                    offenders.append(f"{_rel(path)}:{no}: {line.strip()[:120]}")
        self.assertEqual(offenders, [], "литеральный font-size в px:\n" + "\n".join(offenders[:40]))

    def test_stroke_width_is_always_1_5(self) -> None:
        offenders: list[str] = []
        for path in _files("*.html", "js/*.js", "css/*.css"):
            for no, line in _lines_with_numbers(path):
                for m in STROKE_WIDTH_RE.finditer(line):
                    if m.group(1) != "1.5":
                        offenders.append(f"{_rel(path)}:{no}: stroke-width={m.group(1)}")
        self.assertEqual(offenders, [], "stroke-width должен быть 1.5:\n" + "\n".join(offenders))

    def test_no_text_glyph_icons(self) -> None:
        offenders: list[str] = []
        for path in _files("*.html", "js/*.js"):
            for no, line in _lines_with_numbers(path):
                m = ICON_GLYPH_RE.search(line)
                if m:
                    offenders.append(f"{_rel(path)}:{no}: глиф {m.group(0)!r}: {line.strip()[:120]}")
        self.assertEqual(offenders, [], "текстовые глифы вместо иконок:\n" + "\n".join(offenders))

    def test_no_dark_theme_hooks(self) -> None:
        offenders: list[str] = []
        for path in _files("*.html", "*.css", "css/*.css", "js/*.js"):
            for no, line in _lines_with_numbers(path):
                if THEME_RE.search(line):
                    offenders.append(f"{_rel(path)}:{no}: {line.strip()[:120]}")
        self.assertEqual(offenders, [], "тёмная тема запрещена:\n" + "\n".join(offenders))

    def test_icon_module_exports_icon_function(self) -> None:
        text = (FRONTEND / "js" / "icons.js").read_text(encoding="utf-8")
        self.assertIn("export function icon(name, size", text)
        self.assertIn('stroke-width="1.5"', text)
        self.assertIn('viewBox="0 0 24 24"', text)


class LibraryLayoutTests(unittest.TestCase):
    css = (FRONTEND / "css" / "library-settings.css").read_text(encoding="utf-8")

    def test_integrity_filenames_scroll_without_collapsing(self):
        self.assertRegex(self.css, r"\.integrity-group-files\s*\{[^}]*overflow-y:\s*auto")
        self.assertRegex(self.css, r"\.integrity-group-files li\s*\{[^}]*flex-shrink:\s*0")

    def test_batch_passport_adapts_to_short_lists(self):
        rule = re.search(r"#modal-batchpass \.modal-metafix-card\s*\{([^}]*)\}", self.css)
        self.assertIsNotNone(rule)
        self.assertRegex(rule[1], r"(?m)^\s*height:\s*auto")
        self.assertRegex(rule[1], r"max-height:[^;]*vh")


if __name__ == "__main__":
    unittest.main()
