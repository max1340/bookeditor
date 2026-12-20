# -*- coding: utf-8 -*-
"""UX-полировка: заголовки глав, даты библиотеки, светлая рамка и пробельный diff."""

from __future__ import annotations

import json
import os
import re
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

    def test_single_spaces_inside_inserted_words_are_not_marked(self):
        _before, after = bc.render_inline_word_diff("а", "а один два три")
        self.assertNotIn("diff-ws", after)

    def test_glue_rows_show_join_markers_and_count(self):
        def book(paras):
            body = "".join(f"<p>{p}</p>" for p in paras)
            return etree.fromstring(
                '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
                f"<body><section>{body}</section></body></FictionBook>"
            )

        old = book(["Первая часть фразы", "вторая часть фразы", "третья часть."])
        new = book(["Первая часть фразы вторая часть фразы третья часть."])
        out = bc.build_book_compare_html(old, new)["html"]
        self.assertIn("cmp-join", out)
        self.assertIn("Склеено 3 строки", out)
        self.assertNotIn("удалено / склеено", out)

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
        ru_js = (STUDIO_DIR / "frontend" / "js" / "locales" / "ru.js").read_text(encoding="utf-8")
        self.assertIn('tr("proc.detGuard"', js)
        self.assertIn("отсечено защитой", ru_js)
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
        ru_js = (STUDIO_DIR / "frontend" / "js" / "locales" / "ru.js").read_text(encoding="utf-8")
        self.assertIn('mainLabel = t("lib.resumeBook")', main_js)
        self.assertIn('"lib.resumeBook": "Продолжить"', ru_js)
        self.assertNotIn("Продолжить · ${pct}%", main_js)
        # Этап 1-2 UI-обновления: вторичные действия («Правки») живут в меню «⋯», а не в строке.
        self.assertNotIn('secondaryLabel = "Правки"', main_js)
        self.assertIn('class="lib-card-actions"', main_js)
        self.assertIn('data-lib-action="menu"', main_js)
        self.assertIn('data-menu-action="remove"', main_js)
        self.assertIn('t("lib.menuRemove")', main_js)
        self.assertIn("из библиотеки…", ru_js)

    def test_paused_checkpoint_actions_fill_row_without_left_gap(self):
        v23_css = (STUDIO_DIR / "frontend" / "css" / "layout.css").read_text(encoding="utf-8")
        review_js = (STUDIO_DIR / "frontend" / "js" / "review.js").read_text(encoding="utf-8")

        def rule(selector: str) -> str:
            match = re.search(rf"(?:^|\n){re.escape(selector)}\s*\{{([^}}]*)\}}", v23_css)
            self.assertIsNotNone(match, f"правило {selector} должно существовать в layout.css")
            return match.group(1)

        block = rule(".q-ckpt-block")
        self.assertRegex(block, r"flex-direction\s*:\s*column", "meta и кнопки — отдельные строки")
        self.assertIn("align-items: stretch", block)

        actions = rule(".q-ckpt-actions")
        self.assertRegex(
            actions,
            r"(display\s*:\s*(?:grid|flex)|grid-template-columns\s*:\s*1fr\s+1fr|flex\s*:\s*1)",
            ".q-ckpt-actions должен раскладывать кнопки равномерно",
        )
        if re.search(r"display\s*:\s*grid", actions):
            self.assertRegex(actions, r"grid-template-columns\s*:\s*1fr\s+1fr")
        else:
            self.assertRegex(actions, r"flex\s*:\s*1")
        self.assertRegex(actions, r"margin-left\s*:\s*0\b", "не должно быть пустой дыры слева")
        self.assertRegex(actions, r"width\s*:\s*100%")

        btn = rule(".q-ckpt-btn")
        self.assertRegex(btn, r"min-width\s*:\s*0\b")
        self.assertRegex(btn, r"overflow\s*:\s*hidden")
        self.assertRegex(btn, r"text-overflow\s*:\s*ellipsis")
        self.assertRegex(btn, r"padding\s*:\s*0\s+[0-8]px\b", "уменьшенный horizontal padding")

        ru_js = (STUDIO_DIR / "frontend" / "js" / "locales" / "ru.js").read_text(encoding="utf-8")
        self.assertIn("data-ckpt-resume=", review_js)
        self.assertIn('t("rev.resumeBtn")', review_js)
        self.assertIn('"rev.resumeBtn": "Продолжить"', ru_js)
        self.assertIn("data-ckpt-restart=", review_js)
        self.assertIn('t("rev.restartBtn")', review_js)
        self.assertIn('"rev.restartBtn": "Начать заново"', ru_js)

    def test_help_modal_fixed_size_and_current_copy(self):
        html, _js, css = self._assets()
        start = html.find('<div id="modal-guide"')
        end = html.find('<!-- Модальное окно: Pre-flight', start)
        self.assertGreater(start, 0)
        self.assertGreater(end, start)
        guide = html[start:end]
        for marker in (
            "Режимы и языки, модели ИИ, проверка правок, библиотека, настройки и пауза",
            "Быстрая починка",
            "Полная с ИИ",
            "Только типографика",
            "Нужно проверить",
            "Режим проверки",
            "Порядок в библиотеке",
            "Корзина",
            "Формат очереди",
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
            "Как работает продолжение с места остановки",
            "символы, разметка",
            "Открыть настройки",
        ):
            self.assertIn(marker, guide)
        for obsolete in (
            "Тест_Сборник_косяков.epub",
            "Автосохранение батчей",
            "Как работает продолжение с N%",
            "Боковая панель → Формат книги",
            "Конвертировать в…",
            "Проверьте",
            "локальную модель ИИ для книг",
            "Открыть настройки ИИ",
            "через запятую",
            "тумблеры",
            "Рядом",
            "Заменить",
            "без пересборки (включено по умолчанию)",
            "_fixed",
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

    def test_setting_descriptions_hide_under_help_icon(self):
        html, _js, css = self._assets()
        frontend = STUDIO_DIR / "frontend"
        start = html.find('<div id="modal-settings"')
        end = html.find('<!-- Модальное окно обновления приложения -->', start)
        self.assertGreater(start, 0)
        self.assertGreater(end, start)
        settings = html[start:end]
        helps = re.findall(r"<[^>]*\bdata-help\b[^>]*>", settings)
        self.assertGreaterEqual(len(helps), 15)
        for tag in helps:
            self.assertIn("data-i18n=", tag, tag)
        # Поля вкладок «Файлы» и «Расширенные» не держат пояснения в нативных подсказках.
        for panel in ("settings-panel-library", "settings-panel-advanced"):
            ps = settings.find(f'id="{panel}"')
            self.assertGreater(ps, 0, panel)
            pe = settings.find("<!-- Раздел", ps)
            block = settings[ps:pe if pe > ps else len(settings)]
            self.assertNotIn("data-i18n-title", block, panel)
            self.assertNotRegex(block, r"\btitle=", panel)
        helper = (frontend / "js" / "settingshelp.js").read_text(encoding="utf-8")
        for marker in ("aria-describedby", "aria-expanded", "Escape", 'role", "tooltip"'):
            self.assertIn(marker, helper)
        pop = re.search(r"\.set-help-pop\s*\{[^}]*\}", css)
        self.assertIsNotNone(pop)
        transition = re.search(r"transition:\s*([^;]+);", pop.group(0))
        self.assertIsNotNone(transition)
        self.assertEqual(
            sorted(re.findall(r"([a-z-]+)\s+var\(", transition.group(1))),
            ["opacity", "transform"],
        )
        for lang in ("ru", "en"):
            locale = (frontend / "js" / "locales" / f"{lang}.js").read_text(encoding="utf-8")
            self.assertIn('"set.helpAria"', locale)

    def test_save_modes_and_epub_native_switch_are_gone_from_frontend(self):
        html, js, css = self._assets()
        for gone in ("save-mode-group", "save-mode-hint", "set-epub-native", "data-save-mode", "setSaveMode",
                     "saveMode", "save_mode", "epub_native", "sidecarSuffix", "formatSaveModeRu",
                     "dict-pill", "dict-count-pill", "dict-tag-rm"):
            self.assertNotIn(gone, html + js + css, gone)

    def test_ai_task_toggles_follow_pipeline_order(self):
        """Тумблеры «С нейросетью» идут в порядке пайплайна:
        OCR (склейка строк) -> главы -> данные книги -> вычитка."""
        html, _js, _css = self._assets()
        start = html.find('id="tasks-ai-group"')
        self.assertGreater(start, 0)
        footer = html.find('class="sidebar-footer"', start)
        block = html[start:footer] if footer > start else html[start:]
        expected_ids = (
            "chk-ai-ocr",
            "chk-ai-headings",
            "chk-ai-meta",
            "chk-ai-proofread",
        )
        positions = [block.find(f'id="{toggle_id}"') for toggle_id in expected_ids]
        self.assertTrue(all(pos > 0 for pos in positions), positions)
        self.assertEqual(positions, sorted(positions))
        # Подписи идут в том же порядке, независимо от форматирования разметки.
        labels = (
            "Склеить разорванные строки",
            "Оформить главы",
            "Заполнить данные о книге",
            "Проверить орфографию и запятые",
        )
        label_positions = [block.find(label) for label in labels]
        self.assertTrue(all(pos > 0 for pos in label_positions), label_positions)
        self.assertEqual(label_positions, sorted(label_positions))
        # Состояние по умолчанию «склейки строк» — выключено.
        self.assertNotRegex(block, r'id="chk-ai-ocr"[^>]*\bchecked\b')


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


class BookStatsAuthorAndKpiSubTests(unittest.TestCase):
    """Окно статистики: сохранение display-автора и title для подписи KPI."""

    @classmethod
    def setUpClass(cls):
        cls.settings_js = (STUDIO_DIR / "frontend" / "js" / "settings.js").read_text(
            encoding="utf-8"
        )

    def _function_slice(self, name: str) -> str:
        match = re.search(rf"(?:export\s+)?function\s+{re.escape(name)}\s*\(", self.settings_js)
        self.assertIsNotNone(match, f"функция {name} должна существовать в settings.js")
        start = match.start()
        tail = self.settings_js[match.end():]
        next_fn = re.search(r"\n(?:export\s+)?(?:async\s+)?function\s+\w+\s*\(", tail)
        end = match.end() + next_fn.start() if next_fn else len(self.settings_js)
        return self.settings_js[start:end]

    def test_build_book_stats_keeps_display_author_fields(self):
        fn = self._function_slice("buildBookStatsFromLibraryEntry")
        self.assertIn("book_author_display:", fn)
        self.assertIn("author_display:", fn)
        self.assertRegex(
            fn,
            r"e\.author_display\s*\|\|\s*e\.book_author_display\s*\|\|\s*e\.author",
            "display-автор должен браться из entry с приоритетом display-поля",
        )
        # Сырой author для путей/поиска не подменяется.
        self.assertIn('book_author: e.author || ""', fn)

    def test_render_stats_uses_normalize_author_with_display_priority(self):
        fn = self._function_slice("renderBookStatsModal")
        self.assertRegex(
            fn,
            r"normalizeAuthorDisplay\(\s*s\.book_author_display\s*\|\|\s*s\.author_display\s*\|\|\s*s\.book_author",
            "display-поля автора имеют приоритет перед сырым book_author",
        )

    def test_kpi_sub_has_full_text_title_attribute(self):
        fn = self._function_slice("renderBookStatsModal")
        self.assertIn(
            'class="bstat-kpi-sub" title="${escapeHtml(sub)}"',
            fn,
            ".bstat-kpi-sub должен получать полный текст подписи в title",
        )


class RunDoneBookPctContractTests(unittest.TestCase):
    """Пауза/завершение показывают согласованный процент книги, а не очереди."""

    @classmethod
    def setUpClass(cls):
        cls.progress_js = (STUDIO_DIR / "frontend" / "js" / "progress.js").read_text(encoding="utf-8")

    def _run_done_branch(self) -> str:
        start = self.progress_js.find('ev.type === "run_done"')
        self.assertGreater(start, 0, "ветка run_done должна существовать в progress.js")
        end = self.progress_js.find("if (needQueueRender) renderQueue();", start)
        self.assertGreater(end, start)
        return self.progress_js[start:end]

    def _function_slice(self, name: str) -> str:
        match = re.search(rf"(?:export\s+)?function\s+{re.escape(name)}\s*\(", self.progress_js)
        self.assertIsNotNone(match, f"функция {name} должна существовать в progress.js")
        start = match.start()
        tail = self.progress_js[match.end():]
        next_fn = re.search(r"\n(?:export\s+)?function\s+\w+\s*\(", tail)
        end = match.end() + next_fn.start() if next_fn else len(self.progress_js)
        return self.progress_js[start:end]

    def test_run_done_uses_item_pct_for_book_percentage(self):
        branch = self._run_done_branch()
        self.assertIn("item_pct", branch)
        self.assertIn("resolveBookPct", branch)
        self.assertRegex(branch, r"(?:const|let)\s+pctNow\b")
        # Старая логика брала только ev.pct; не допускаем возврата.
        self.assertNotIn("ev.pct != null ? ev.pct : state.lastPct", branch)

    def test_pause_title_and_toast_use_book_percentage(self):
        branch = self._run_done_branch()
        ru_js = (STUDIO_DIR / "frontend" / "js" / "locales" / "ru.js").read_text(encoding="utf-8")
        self.assertGreaterEqual(
            branch.count('tr("res.pausedToast", { pct: pctNow })'),
            2,
            "заголовок и toast паузы должны использовать pctNow",
        )
        self.assertIn("Приостановлено на {pct}%", ru_js)
        self.assertIn('$("tel-title").textContent', branch)
        self.assertIn('showToast(tr("res.pausedToast", { pct: pctNow })', branch)

    def test_stopped_branch_updates_queue_item_pct(self):
        branch = self._run_done_branch()
        self.assertIn("ev.stopped", branch)
        for field in ("item_pct", "checkpoint_pct", "progress_pct"):
            self.assertIn(field, branch)

    def test_restore_resume_payload_uses_book_pct_keys(self):
        self.assertIn("BOOK_PCT_KEYS", self.progress_js)
        fn = self._function_slice("restoreResumePayload")
        self.assertIn("hasBookPctField(p)", fn)
        self.assertIn("resolveBookPct(p", fn)
        # Процент чекпоинта не должен подменяться на 1%.
        self.assertNotRegex(fn, r"targetPct\s*=\s*1\b")

    def test_successful_run_done_still_shows_100_percent(self):
        branch = self._run_done_branch()
        self.assertIn("!ev.stopped", branch)
        self.assertRegex(
            branch,
            r"ev\.stopped\s*\?\s*`\$\{pctNow\}%`\s*:\s*\"100%\"",
            "при успешном завершении прогресс/процент должны быть 100%",
        )


class AuthorPlaceholderNormalizationTests(unittest.TestCase):
    """normalizeAuthorDisplay: повторённые placeholder-токены -> «Без автора»."""

    @classmethod
    def setUpClass(cls):
        cls.utils_path = STUDIO_DIR / "frontend" / "js" / "utils.js"
        cls.utils_js = cls.utils_path.read_text(encoding="utf-8")

    def test_utils_source_contains_placeholder_set_and_all_tokens_logic(self):
        self.assertIn("AUTHOR_PLACEHOLDER_PHRASES", self.utils_js)
        self.assertIn("AUTHOR_PLACEHOLDER_TOKENS", self.utils_js)
        for token in ('"unknown"', '"неизвестен"', '"n/a"', '"none"', '"без автора"'):
            self.assertIn(token, self.utils_js)
        fn_start = self.utils_js.find("export function isPlaceholderAuthor")
        self.assertGreater(fn_start, 0)
        fn = self.utils_js[fn_start:fn_start + 1400]
        self.assertIn("replace(/\\s+/g", fn)
        self.assertIn("AUTHOR_PLACEHOLDER_TOKENS.has", fn)
        self.assertRegex(fn, r"tokens\.every\s*\(")
        self.assertIn('t("lib.unknownAuthor")', fn)
        self.assertIn("return clean;", fn)

    @unittest.skipUnless(NODE, "Node.js недоступен — JS-проверка автора пропущена")
    def test_normalize_author_display_in_node(self):
        script = r"""
import { pathToFileURL } from "node:url";
const mod = await import(pathToFileURL(process.env.UTILS_PATH).href);
const f = mod.normalizeAuthorDisplay;
const cases = [
  ["", "Без автора"],
  ["   ", "Без автора"],
  [null, "Без автора"],
  [undefined, "Без автора"],
  ["Unknown Unknown", "Без автора"],
  ["Unknown Unknown Unknown", "Без автора"],
  ["Неизвестен Неизвестен", "Без автора"],
  ["неизвестно, неизвестно.", "Без автора"],
  ["N/A n/a", "Без автора"],
  ["none none", "Без автора"],
  ["Без автора Без автора", "Без автора"],
  ["  Иван   Петров  ", "Иван Петров"],
  ["Unknown Иван", "Unknown Иван"],
  ["Иван Петров", "Иван Петров"],
  ["Лев Толстой", "Лев Толстой"],
];
for (const [input, expected] of cases) {
  const actual = f(input);
  if (actual !== expected) {
    console.error(`FAIL ${JSON.stringify(input)}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
    process.exit(1);
  }
}
console.log("author_normalize: ok");
"""
        env = dict(os.environ, UTILS_PATH=str(self.utils_path))
        proc = subprocess.run(
            [NODE, "--input-type=module", "-e", script],
            cwd=str(ROOT_DIR),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("author_normalize: ok", proc.stdout)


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
