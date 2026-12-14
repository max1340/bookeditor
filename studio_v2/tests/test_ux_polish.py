# -*- coding: utf-8 -*-
"""UX-полировка: заголовки глав, даты библиотеки, светлая рамка и пробельный diff."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lxml import etree

STUDIO_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = STUDIO_DIR.parent
for _p in (str(STUDIO_DIR), str(ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import backend_core as bc  # noqa: E402
import library_store as lib_store  # noqa: E402
from app.core.formats import preview as pv  # noqa: E402
from app.desktop import win_style  # noqa: E402

NS = "http://www.gribuser.ru/xml/fictionbook/2.0"
NODE = shutil.which("node")
CASES = Path(__file__).resolve().parent / "ux_polish_cases.mjs"


def _root(body: str) -> etree._Element:
    xml = (
        f'<FictionBook xmlns="{NS}">'
        "<description><title-info><book-title>Тест</book-title></title-info></description>"
        f"<body>{body}</body></FictionBook>"
    )
    return etree.fromstring(xml.encode("utf-8"))


class TitleExtractionTests(unittest.TestCase):
    def test_multiple_title_paragraphs_are_joined_with_dash(self):
        root = _root(
            "<section><title><p>Глава 1</p><p>МАЛЬЧИК, КОТОРЫЙ ВЫЖИЛ</p></title>"
            "<p>Текст главы.</p></section>"
        )
        title = root.find(f".//{{{NS}}}title")
        self.assertEqual(
            pv.extract_title_text(title),
            "Глава 1 — МАЛЬЧИК, КОТОРЫЙ ВЫЖИЛ",
        )

    def test_newlines_inside_one_paragraph_become_spaces(self):
        root = _root(
            "<section><title><p>ГЛАВА\n17\nЧЕЛОВЕК С ДВУМЯ ЛИЦАМИ</p></title>"
            "<p>Текст.</p></section>"
        )
        title = root.find(f".//{{{NS}}}title")
        self.assertEqual(
            pv.extract_title_text(title),
            "ГЛАВА 17 ЧЕЛОВЕК С ДВУМЯ ЛИЦАМИ",
        )

    def test_inline_tag_boundary_does_not_glue_words(self):
        root = _root(
            "<section><title><p><strong>Глава 1</strong>МАЛЬЧИК</p></title>"
            "<p>Текст.</p></section>"
        )
        title = root.find(f".//{{{NS}}}title")
        self.assertEqual(pv.extract_title_text(title), "Глава 1 МАЛЬЧИК")

    def test_punctuation_after_inline_tag_keeps_no_extra_space(self):
        root = _root(
            "<section><title><p>Глава<emphasis>,</emphasis> начало</p></title>"
            "<p>Текст.</p></section>"
        )
        title = root.find(f".//{{{NS}}}title")
        self.assertEqual(pv.extract_title_text(title), "Глава, начало")

    def test_section_title_structure_and_html_use_shared_helper(self):
        root = _root(
            "<section><title><p>Глава 1</p><p>МАЛЬЧИК</p></title>"
            "<p>Текст главы.</p></section>"
        )
        paragraph = root.find(f".//{{{NS}}}section/{{{NS}}}p")
        self.assertEqual(bc.get_section_title(paragraph), "Глава 1 — МАЛЬЧИК")
        structure = bc.FB2RepairEngine.build_structure(root)
        self.assertEqual(structure[0]["title"], "Глава 1 — МАЛЬЧИК")
        html = bc.render_fb2_html(root)
        self.assertIn("Глава 1 — МАЛЬЧИК", html)
        self.assertNotIn("Глава 1МАЛЬЧИК", html)
        blocks = pv.render_fb2_blocks(root)
        self.assertIn("Глава 1 — МАЛЬЧИК", "".join(text for text, _tags in blocks))


class LibraryDateTests(unittest.TestCase):
    def test_normalize_seconds_milliseconds_and_iso(self):
        self.assertEqual(lib_store.normalize_library_timestamp_ms(1700000000), 1700000000000)
        self.assertEqual(lib_store.normalize_library_timestamp_ms(1700000000000), 1700000000000)
        self.assertEqual(
            lib_store.normalize_library_timestamp_ms("2024-01-01T00:00:00Z"),
            1704067200000,
        )
        self.assertIsNone(lib_store.normalize_library_timestamp_ms("not-a-date"))
        self.assertIsNone(lib_store.normalize_library_timestamp_ms(0))

    def test_legacy_seconds_are_migrated_on_read_and_upsert(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            index = data_dir / "library.json"
            index.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "entries": [
                            {
                                "id": "lib_legacy",
                                "title": "Старая книга",
                                "updated_at": 1700000000,
                                "created_at": 1700000000,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            store = lib_store.LibraryStore(data_dir)
            entries = store.list_entries()
            self.assertEqual(entries[0]["updated_at"], 1700000000000)
            self.assertEqual(entries[0]["created_at"], 1700000000000)

            updated = store.upsert_entry({"id": "lib_legacy", "updated_at": 1700000100})
            self.assertEqual(updated["updated_at"], 1700000100000)
            self.assertEqual(updated["created_at"], 1700000000000)

            raw = json.loads(index.read_text(encoding="utf-8"))
            self.assertEqual(raw["entries"][0]["updated_at"], 1700000100000)
            self.assertEqual(raw["entries"][0]["created_at"], 1700000000000)


class WinStyleTests(unittest.TestCase):
    def test_non_windows_and_missing_hwnd_are_safe(self):
        with mock.patch.object(win_style.sys, "platform", "linux"):
            self.assertFalse(win_style.apply_light_window_style())
        with mock.patch.object(win_style.sys, "platform", "win32"):
            self.assertFalse(win_style.apply_light_window_style())
            self.assertFalse(win_style.apply_light_window_style(SimpleNamespace(native=None)))

    def test_ctypes_failure_never_raises(self):
        window = SimpleNamespace(native=SimpleNamespace(Handle=123))
        with mock.patch.object(win_style.sys, "platform", "win32"), \
            mock.patch.object(win_style.ctypes, "windll", create=True) as windll:
            windll.dwmapi.DwmSetWindowAttribute.side_effect = OSError("boom")
            self.assertFalse(win_style.apply_light_window_style(window))

    def test_windows_11_sets_light_caption_attributes(self):
        calls: list[int] = []

        class FakeDwm:
            def DwmSetWindowAttribute(self, _hwnd, attribute, _data, _size):
                calls.append(int(attribute.value))
                return 0

        with mock.patch.object(win_style.sys, "platform", "win32"), \
            mock.patch.object(win_style.ctypes, "windll", SimpleNamespace(dwmapi=FakeDwm()), create=True), \
            mock.patch.object(win_style.sys, "getwindowsversion", return_value=SimpleNamespace(build=22631)):
            self.assertTrue(win_style.apply_light_window_style(hwnd=42))

        self.assertIn(win_style.DWMWA_USE_IMMERSIVE_DARK_MODE, calls)
        self.assertIn(win_style.DWMWA_CAPTION_COLOR, calls)

    def test_legacy_attribute_is_used_as_fallback(self):
        calls: list[int] = []

        class FakeDwm:
            def DwmSetWindowAttribute(self, _hwnd, attribute, _data, _size):
                attr = int(attribute.value)
                calls.append(attr)
                return 1 if attr == win_style.DWMWA_USE_IMMERSIVE_DARK_MODE else 0

        with mock.patch.object(win_style.sys, "platform", "win32"), \
            mock.patch.object(win_style.ctypes, "windll", SimpleNamespace(dwmapi=FakeDwm()), create=True), \
            mock.patch.object(win_style.sys, "getwindowsversion", return_value=SimpleNamespace(build=19045)):
            self.assertTrue(win_style.apply_light_window_style(hwnd=42))

        self.assertEqual(
            calls[:2],
            [win_style.DWMWA_USE_IMMERSIVE_DARK_MODE, win_style.DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY],
        )
        self.assertNotIn(win_style.DWMWA_CAPTION_COLOR, calls)


class WhitespaceDiffTests(unittest.TestCase):
    def test_multiple_spaces_are_visible(self):
        before, after = bc.render_inline_word_diff("слово  слово", "слово слово")
        self.assertIn('class="diff-ws ws-space"', before)
        self.assertIn("·", before)
        self.assertIn('class="diff-ws ws-space"', after)

    def test_nbsp_tab_and_newline_have_distinct_markers(self):
        before, _after = bc.render_inline_word_diff("a\u00a0b\tc\nd", "a b c d")
        self.assertIn("ws-nbsp", before)
        self.assertIn("ws-tab", before)
        self.assertIn("ws-newline", before)

    def test_changed_text_is_still_escaped(self):
        before, _after = bc.render_inline_word_diff("<b>  x</b>", "<b> x</b>")
        self.assertNotIn("<b>", before)
        self.assertIn("lt;b", before)

    def test_existing_word_diff_contract_is_preserved(self):
        before, after = bc.render_inline_word_diff(
            "будучи и внешне и внутри", "будучи и внешне, и внутри"
        )
        self.assertIn('<mark class="w-del">внешне</mark>', before)
        self.assertIn('<mark class="w-ins">внешне,</mark>', after)


class FrontendUxContractTests(unittest.TestCase):
    def _assets(self) -> tuple[str, str, str]:
        frontend = STUDIO_DIR / "frontend"
        html = (frontend / "index.html").read_text(encoding="utf-8")
        js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((frontend / "js").glob("*.js")))
        css = "\n".join(p.read_text(encoding="utf-8") for p in sorted((frontend / "css").glob("*.css")))
        return html, js, css

    def test_main_screen_has_no_duplicate_ai_toggle_or_hero_presets(self):
        html, js, _css = self._assets()
        self.assertNotIn('id="chk-use-ai"', html)
        self.assertNotIn('id="hero-presets"', html)
        self.assertNotIn("chk-use-ai", js)
        self.assertIn('id="proofread-mode-row"', html)
        self.assertIn('id="sidebar-presets"', html)
        self.assertIn('id="btn-run"', html)
        self.assertIn('disabled aria-disabled="true"', html)
        self.assertIn("state.settings.use_ai", js)
        self.assertIn("syncRunControls", js)

    def test_settings_update_block_keeps_control_ids(self):
        html, _js, _css = self._assets()
        self.assertIn('class="settings-update-card"', html)
        for control_id in (
            "settings-app-version",
            "settings-update-status",
            "btn-settings-update-action",
            "btn-check-updates",
            "set-check-updates",
            "settings-update-message",
        ):
            self.assertIn(f'id="{control_id}"', html)

    def test_locked_states_and_whitespace_styles_exist(self):
        _html, _js, css = self._assets()
        for needle in (
            ".preset-list.is-locked",
            ".pr-mode-row.is-locked",
            ".btn-run:disabled:not(.is-busy)",
            ".diff-ws",
            "white-space: pre",
        ):
            self.assertIn(needle, css)

    def test_progress_labels_are_human_readable(self):
        _html, js, _css = self._assets()
        self.assertIn("отсечено защитой", js)
        self.assertIn("formatSpacedInt(t.tokPerSec)", js)
        self.assertNotIn("toFixed(1)} ток/с", js)

    def test_author_display_helper_and_paused_card_contract(self):
        main_js = (STUDIO_DIR / "frontend" / "js" / "main.js").read_text(encoding="utf-8")
        review_js = (STUDIO_DIR / "frontend" / "js" / "review.js").read_text(encoding="utf-8")
        progress_js = (STUDIO_DIR / "frontend" / "js" / "progress.js").read_text(encoding="utf-8")
        settings_js = (STUDIO_DIR / "frontend" / "js" / "settings.js").read_text(encoding="utf-8")
        utils_js = (STUDIO_DIR / "frontend" / "js" / "utils.js").read_text(encoding="utf-8")
        self.assertIn("export function normalizeAuthorDisplay", utils_js)
        self.assertIn("normalizeAuthorDisplay", main_js)
        self.assertNotIn("normalizeLibraryAuthor", main_js)
        self.assertIn("normalizeAuthorDisplay", review_js)
        self.assertIn("it.book_author_display || it.bookAuthorDisplay || it.book_author", review_js)
        self.assertIn("normalizeAuthorDisplay", progress_js)
        self.assertIn(
            "it.book_author_display || it.author_display || normalizeAuthorDisplay(it.book_author)",
            progress_js,
        )
        self.assertIn("normalizeAuthorDisplay", settings_js)
        self.assertIn("item.author_display || item.author", main_js)
        self.assertIn("e.author_display || e.author", main_js)
        self.assertIn('mainLabel = "Продолжить"', main_js)
        self.assertNotIn("Продолжить · ${pct}%", main_js)
        self.assertIn('secondaryLabel = "Правки"', main_js)
        self.assertIn('folderLabel = isPaused ? "Папка" : "Папка книги"', main_js)
        self.assertIn('lib-card-actions${isPaused ? " is-paused" : ""}', main_js)
        self.assertIn('data-lib-action="remove"', main_js)
        self.assertIn('aria-label="Убрать книгу с полки"', main_js)

    def test_help_modal_fixed_size_and_current_copy(self):
        html, _js, css = self._assets()
        start = html.find('<div id="modal-guide"')
        end = html.find('<!-- Модальное окно: Pre-flight', start)
        self.assertGreater(start, 0)
        self.assertGreater(end, start)
        guide = html[start:end]
        for marker in (
            "Режимы вычитки, выбор облачных и локальных моделей, настройка сохранения и паузы",
            "Быстрая починка",
            "Полная с ИИ",
            "Только типографика",
            "Проверить",
            "OpenRouter",
            "Google Gemini",
            "LM Studio",
            "Ollama",
            "Qwen 3",
            "Qwen 4",
            "Gemma 3",
            "Gemma 4",
            "Q4_K_M",
            "Настройки → Словарь",
            "Настройки → Файлы",
            "Библиотека",
            "Рядом",
            "Заменить",
            "Как работает продолжение с места остановки",
            "символы, разметка",
            "Открыть настройки",
        ):
            self.assertIn(marker, guide)
        for obsolete in (
            "Тест_Сборник_косяков.epub",
            "Автосохранение батчей",
            "Как работает продолжение с N%",
            "Нужно проверить",
            "Проверьте",
            "локальную модель ИИ для книг",
            "Открыть настройки ИИ",
            "через запятую",
            "тумблеры",
        ):
            self.assertNotIn(obsolete, guide)
        for css_marker in (
            "#modal-guide .guide-modal-card",
            "width: min(720px, calc(100vw - 40px))",
            "height: min(620px, 84vh)",
            "#modal-guide .modal-head,",
            "#modal-guide .guide-body",
            "overflow-y: auto",
        ):
            self.assertIn(css_marker, css)


class CenteredEditSnippetTests(unittest.TestCase):
    def test_merge_snippet_is_centered_on_line_break(self):
        left = "НАЧАЛО " + ("а" * 100)
        right = ("б" * 100) + " КОНЕЦ"
        before = left + "\n" + right
        after = left + " " + right
        res = pv.build_centered_edit_snippets(
            before, after, span_before="\n", span_after=" ", radius=40
        )
        snippet_b = res["before"]
        self.assertIn("↵", snippet_b)
        self.assertTrue(snippet_b.startswith("…"))
        self.assertTrue(snippet_b.endswith("…"))
        left_part, right_part = snippet_b[1:-1].split("↵")
        self.assertEqual(len(left_part), 40)
        self.assertEqual(len(right_part), 40)
        self.assertNotIn("НАЧАЛО", snippet_b)
        self.assertNotIn("КОНЕЦ", snippet_b)
        self.assertEqual(res["after"], "…" + left[-40:] + " " + right[:40] + "…")
        self.assertNotIn("↵", res["after"])

    def test_dehyphen_merge_removes_hyphen_after_break(self):
        left = ("а" * 100) + "слово-"
        right = "продолжение" + ("б" * 100)
        before = left + "\n" + right
        after = ("а" * 100) + "словопродолжение" + ("б" * 100)
        res = pv.build_centered_edit_snippets(
            before, after, span_before="-\n", span_after=""
        )
        self.assertIn("-↵", res["before"])
        self.assertNotIn("↵", res["after"])
        self.assertNotIn("слово-", res["after"])
        self.assertNotIn("слово продолжение", res["after"])
        self.assertIn("словопродолжение", res["after"])

    def test_short_text_is_not_truncated(self):
        before = "Короткий текст для правки."
        after = "Короткий текст с правкой."
        res = pv.build_centered_edit_snippets(
            before, after, span_before="для", span_after="с", radius=40
        )
        self.assertEqual(res["before"], before)
        self.assertEqual(res["after"], after)
        self.assertNotIn("…", res["before"])
        self.assertNotIn("…", res["after"])

    def test_generic_edit_is_centered_on_span(self):
        prefix = "начало " + ("а" * 120)
        suffix = ("б" * 120) + " конец"
        before = prefix + " опечатка " + suffix
        after = prefix + " опечатка! " + suffix
        res = pv.build_centered_edit_snippets(
            before, after, span_before="опечатка", span_after="опечатка!"
        )
        self.assertIn("опечатка", res["before"])
        self.assertIn("опечатка!", res["after"])
        self.assertTrue(res["before"].startswith("…"))
        self.assertTrue(res["before"].endswith("…"))
        self.assertNotIn("начало", res["before"])
        self.assertNotIn("конец", res["before"])
        center = before.index("опечатка") + len("опечатка") // 2
        expected = "…" + before[center - 40:center + 40] + "…"
        self.assertEqual(res["before"], expected)

    def test_html_escapes_special_chars_and_keeps_break_marker(self):
        before = "a < b & c > d\nnext & <tag>"
        after = "a < b & c > d next & <tag>"
        res = pv.build_centered_edit_snippets(
            before, after, span_before="\n", span_after=" "
        )
        esc_lt = chr(38) + "lt;"
        esc_gt = chr(38) + "gt;"
        esc_amp = chr(38) + "amp;"
        self.assertIn("↵", res["before_html"])
        self.assertIn(esc_lt + "tag" + esc_gt, res["before_html"])
        self.assertIn(esc_amp, res["before_html"])
        self.assertIn(esc_lt, res["after_html"])
        self.assertNotIn("<tag>", res["before_html"])
        self.assertNotIn("<tag>", res["after_html"])

    def test_empty_spans_fall_back_to_first_difference(self):
        prefix = "а" * 100
        before = prefix + "ошибка" + ("б" * 100)
        after = prefix + "опечатка" + ("б" * 100)
        res = pv.build_centered_edit_snippets(before, after)
        self.assertIn("ошибка", res["before"])
        self.assertIn("опечатка", res["after"])
        self.assertTrue(res["before"].startswith("…"))
        self.assertTrue(res["before"].endswith("…"))
        self.assertNotIn("↵", res["before"])

    def test_empty_inputs_are_safe(self):
        res = pv.build_centered_edit_snippets("", "")
        self.assertEqual(res["before"], "")
        self.assertEqual(res["after"], "")
        self.assertEqual(res["before_html"], "")
        self.assertEqual(res["after_html"], "")


@unittest.skipUnless(NODE and CASES.is_file(), "Node.js недоступен — JS-проверка дат пропущена")
class FrontendDateNodeTests(unittest.TestCase):
    def test_date_normalization_cases(self):
        proc = subprocess.run(
            [NODE, str(CASES)],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("ux_polish: ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
