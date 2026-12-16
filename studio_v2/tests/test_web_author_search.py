# -*- coding: utf-8 -*-
"""Веб-поиск автора: разбор выдачи поисковика, проверка ответа ИИ по найденным страницам, перепроверка книг."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import metadata_fix as mfix  # noqa: E402
from app.core import web_search as ws  # noqa: E402

ZONA = [
    {"title": "Произведение Зона дремлет — Николай Грошев", "snippet": "Автор Николай Грошев. Рецензии, цитаты."},
    {"title": "Книга Зона дремлет - Николай Грошев читать онлайн", "snippet": "9-ая книга о приключениях Велеса."},
    {"title": "Николай Грошев: Зона дремлет читать онлайн бесплатно", "snippet": "Николай Геннадьевич Грошев Зона дремлет."},
    {"title": "Зона дремлет (Николай Геннадьевич Грошев) читать онлайн", "snippet": ""},
    {"title": "Зона дремлет, STALKER", "snippet": "Аудиокнига. Читает Иван Петров."},
]

LITE_PAGE = """
<table>
<tr><td>1.&nbsp;</td><td><a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fbook&amp;rut=abc" class='result-link'>Зона дремлет &mdash; <b>Грошев</b></a></td></tr>
<tr><td>&nbsp;</td><td class='result-snippet'>Автор Николай   Грошев. <b>Читать</b> онлайн</td></tr>
<tr><td>2.&nbsp;</td><td><a rel="nofollow" href="https://other.example/x" class='result-link'>Вторая</a></td></tr>
<tr><td>&nbsp;</td><td class='result-snippet'>Описание</td></tr>
</table>
"""


class WebResultsParsingTests(unittest.TestCase):
    def test_parse_lite_page(self):
        res = ws.parse_results(LITE_PAGE)
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["title"], "Зона дремлет — Грошев")
        self.assertEqual(res[0]["snippet"], "Автор Николай Грошев. Читать онлайн")
        self.assertEqual(res[0]["url"], "https://example.org/book")
        self.assertEqual(res[1]["url"], "https://other.example/x")

    def test_search_off_in_tests_and_when_blocked(self):
        self.assertEqual(ws.search_web("Зона дремлет книга автор"), [])  # FB2_STUDIO_NO_WEB из conftest/раннера

    def test_blocked_search_does_not_hit_network(self):
        class _Resp:
            status = 202

            def read(self):
                return b"<html>challenge</html>"

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        ws._cache.clear()
        with mock.patch.dict("os.environ", {"FB2_STUDIO_NO_WEB": ""}), \
                mock.patch.object(ws.urllib.request, "urlopen", return_value=_Resp()) as op, \
                mock.patch.object(ws, "_MIN_INTERVAL", 0.0):
            try:
                self.assertEqual(ws.search_web("уникальный запрос один"), [])
                self.assertTrue(ws.is_blocked())
                self.assertEqual(ws.search_web("уникальный запрос два"), [])
                self.assertEqual(op.call_count, 1)  # второй запрос пауза не пропустила
            finally:
                ws._blocked_until = 0.0
                ws._cache.clear()


class AuthorsFromResultsTests(unittest.TestCase):
    def test_zona_dremlet_gives_groshev(self):
        self.assertEqual(mfix.author_from_web_results(ZONA, "Зона дремлет"), "Николай Грошев")

    def test_patronymic_is_dropped_and_votes_counted_once_per_page(self):
        ranked = mfix.authors_from_web_results(ZONA, "Зона дремлет")
        self.assertEqual(ranked[0][:2], ("Николай", "Грошев"))
        self.assertEqual(ranked[0][2], 4)

    def test_title_words_are_not_taken_for_a_name(self):
        res = [{"title": "Автор Николай Грошев Зона дремлет", "snippet": ""}] * 1
        res += [{"title": "Николай Грошев - Зона дремлет", "snippet": ""}]
        self.assertEqual(mfix.author_from_web_results(res, "Зона дремлет"), "Николай Грошев")

    def test_single_vote_is_not_enough(self):
        self.assertEqual(
            mfix.author_from_web_results([{"title": "Зона дремлет — Николай Грошев", "snippet": ""}], "Зона дремлет"), ""
        )

    def test_disagreeing_pages_give_nothing(self):
        res = [
            {"title": "Зона дремлет — Николай Грошев", "snippet": ""},
            {"title": "Зона дремлет — Иван Петров", "snippet": ""},
            {"title": "Зона дремлет — Пётр Сидоров", "snippet": ""},
        ]
        self.assertEqual(mfix.author_from_web_results(res, "Зона дремлет"), "")

    def test_no_results_or_title(self):
        self.assertEqual(mfix.author_from_web_results([], "Зона дремлет"), "")
        self.assertEqual(mfix.author_from_web_results(ZONA, ""), "")

    def test_oblique_name_in_results_is_normalized(self):
        res = [
            {"title": "Зона дремлет — Николая Грошева", "snippet": ""},
            {"title": "Николая Грошева: Зона дремлет", "snippet": ""},
        ]
        self.assertEqual(mfix.author_from_web_results(res, "Зона дремлет"), "Николай Грошев")


class ResolveAuthorTests(unittest.TestCase):
    def test_search_first_then_nothing_else_called(self):
        catalog = mock.Mock(return_value=("", ""))
        llm = mock.Mock(return_value="Кто-то Другой")
        name, src = mfix.resolve_author_via_web(
            "Зона дремлет", "", "zona", search=lambda q: ZONA, catalog=catalog, llm_web=llm
        )
        self.assertEqual((name, src), ("Николай Грошев", "web"))
        catalog.assert_not_called()
        llm.assert_not_called()

    def test_falls_back_to_llm_with_web_then_catalog(self):
        name, src = mfix.resolve_author_via_web(
            "Белая волна", "", "", search=lambda q: [], catalog=lambda t: ("Кто", "Нибудь"), llm_web=lambda t, a: "Хью Хауи"
        )
        self.assertEqual((name, src), ("Хью Хауи", "web_ai"))
        name, src = mfix.resolve_author_via_web(
            "Белая волна", "", "", search=lambda q: [], catalog=lambda t: ("Николай", "Грошев"), llm_web=lambda t, a: ""
        )
        self.assertEqual((name, src), ("Николай Грошев", "web"))

    def test_catalog_is_skipped_for_short_one_word_titles(self):
        catalog = mock.Mock(return_value=("Ирина", "Батакова"))
        self.assertEqual(mfix.resolve_author_via_web("Песок", "", "", search=lambda q: [], catalog=catalog), ("", ""))
        catalog.assert_not_called()

    def test_second_query_uses_known_author(self):
        queries = []

        def search(q):
            queries.append(q)
            return []

        mfix.resolve_author_via_web("Новый вектор", "Грошев Н.Г.", "", search=search, catalog=lambda t: ("", ""))
        self.assertEqual(queries[0], "Новый вектор книга автор")
        self.assertEqual(len(queries), 2)
        self.assertIn("Грошев Н.Г.", queries[1])

    def test_everything_failing_is_safe(self):
        def boom(*a):
            raise OSError("offline")

        self.assertEqual(
            mfix.resolve_author_via_web("Белая волна", "", "", search=lambda q: [], catalog=boom, llm_web=boom), ("", "")
        )
        self.assertEqual(mfix.resolve_author_via_web("", "", "", search=lambda q: ZONA), ("", ""))


class ConfirmedBySourcesTests(unittest.TestCase):
    SOURCES = [{"title": "Зона дремлет", "snippet": "Автор романа — Николай Грошев", "url": "https://x"}]

    def test_author_on_pages_is_confirmed(self):
        data = {"first_name": "Николай", "last_name": "Грошев", "confidence": 0.9}
        self.assertEqual(mfix.author_confirmed_by_sources(data, self.SOURCES), ("Николай Грошев", "confirmed"))

    def test_invented_author_is_rejected(self):
        data = {"first_name": "Виктор", "last_name": "Пелевин", "confidence": 0.99, "source_url": "https://x"}
        self.assertEqual(mfix.author_confirmed_by_sources(data, self.SOURCES), ("", ""))

    def test_initials_are_not_accepted(self):
        data = {"first_name": "Н.", "last_name": "Грошев", "confidence": 0.9}
        self.assertEqual(mfix.author_confirmed_by_sources(data, self.SOURCES), ("", ""))

    def test_no_sources_needs_high_confidence_and_url(self):
        data = {"first_name": "Николай", "last_name": "Грошев", "confidence": 0.9, "source_url": "https://x"}
        self.assertEqual(mfix.author_confirmed_by_sources(data, []), ("Николай Грошев", "trusted"))
        self.assertEqual(mfix.author_confirmed_by_sources({**data, "confidence": 0.5}, []), ("", ""))
        self.assertEqual(mfix.author_confirmed_by_sources({**data, "source_url": ""}, []), ("", ""))
        self.assertEqual(mfix.author_confirmed_by_sources(None, self.SOURCES), ("", ""))


class OpenSuspectTests(unittest.TestCase):
    def test_old_applied_record_without_mark_is_rechecked(self):
        fix = {"state": mfix.STATE_APPLIED}
        self.assertTrue(mfix.is_open_suspect(fix, "Зона дремлет", "Без автора", "zona"))
        self.assertTrue(mfix.is_open_suspect(fix, "Новый вектор", "Грошев Н.Г.", "nv"))

    def test_recent_check_is_not_repeated_until_window_passes(self):
        now = 10 * mfix.AUTHOR_RECHECK_MS
        fresh = {"state": mfix.STATE_APPLIED, "author_checked_at": now - 1000}
        stale = {"state": mfix.STATE_APPLIED, "author_checked_at": now - mfix.AUTHOR_RECHECK_MS - 1}
        self.assertFalse(mfix.is_open_suspect(fresh, "Зона дремлет", "Без автора", "z", now_ms=now))
        self.assertTrue(mfix.is_open_suspect(stale, "Зона дремлет", "Без автора", "z", now_ms=now))

    def test_new_fix_record_carries_check_mark(self):
        rec = mfix.make_fix_record(original={}, applied={}, method="clean", confidence=0.6, applied_at_ms=12345)
        self.assertEqual(rec["author_checked_at"], 12345)

    def test_applied_book_with_good_author_is_done(self):
        self.assertFalse(mfix.is_open_suspect({"state": mfix.STATE_APPLIED}, "Зона дремлет", "Николай Грошев", "zona"))

    def test_reverted_book_is_left_alone(self):
        self.assertFalse(mfix.is_open_suspect({"state": mfix.STATE_REVERTED}, "Зона дремлет", "Без автора", "zona"))

    def test_fresh_book_follows_is_suspect(self):
        self.assertTrue(mfix.is_open_suspect(None, "Зона дремлет", "Без автора", "zona"))
        self.assertFalse(mfix.is_open_suspect(None, "Зона дремлет", "Николай Грошев", "zona"))


class ScanRechecksAppliedBooksTests(unittest.TestCase):
    """Книга уже «исправлена» (название почищено), а автор так и не найден: поиск должен её взять снова."""

    def _setup(self, td: Path):
        sys.path.insert(0, str(STUDIO_DIR / "tests"))
        from test_metadata_fix import BridgeMetadataFixTests

        helper = BridgeMetadataFixTests("test_scan_without_ai_gives_clean_suggestion")
        bridge, store, _out, _orig = helper._bridge(td, False)
        store.patch_entry("lib_z", {
            "title": "Зона дремлет", "author": "",
            "metadata_fix": {"v": 1, "state": mfix.STATE_APPLIED, "original": {}, "applied": {}, "method": "clean"},
        })
        return helper, bridge, store

    def test_blank_author_found_on_the_web(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            helper, bridge, store = self._setup(Path(td))
            self.assertTrue(bridge.get_library()["library"][0]["metadata_suspect"])
            with mock.patch.object(ws, "search_web", return_value=ZONA), \
                    mock.patch.object(mfix, "best_web_author", return_value=("", "")):
                snap = helper._scan(bridge)
            self.assertEqual(len(snap["results"]), 1, snap)
            self.assertEqual(snap["results"][0]["proposal"]["author"], "Николай Грошев")

    def test_nothing_found_is_remembered_and_not_asked_again(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            helper, bridge, store = self._setup(Path(td))
            with mock.patch.object(ws, "search_web", return_value=[]), \
                    mock.patch.object(mfix, "best_web_author", return_value=("", "")):
                snap = helper._scan(bridge)
            self.assertEqual(snap["results"], [])
            self.assertGreater(store.get_entry("lib_z")["metadata_fix"]["author_checked_at"], 0)
            self.assertFalse(bridge.get_library()["library"][0]["metadata_suspect"])
            self.assertEqual(helper._scan(bridge)["total"], 0)


class FindAuthorViaWebEngineTests(unittest.TestCase):
    def test_annotations_become_sources(self):
        from app.core.pipeline import engine as eng

        msg = mock.Mock()
        msg.content = '{"first_name": "Николай", "last_name": "Грошев", "confidence": 0.9, "source_url": "https://x"}'
        msg.annotations = [
            {"type": "url_citation", "url_citation": {"url": "https://x", "title": "Зона дремлет", "content": "Николай Грошев"}}
        ]
        resp = mock.Mock()
        resp.choices = [mock.Mock(message=msg)]
        resp.usage = None
        client = mock.Mock()
        client.chat.completions.create.return_value = resp

        engine = eng.FB2RepairEngineV2()
        data, sources = engine.find_author_via_web(client, "m", title="Зона дремлет")
        self.assertEqual(data["last_name"], "Грошев")
        self.assertEqual(sources[0]["url"], "https://x")
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs["extra_body"]["plugins"][0]["id"], "web")
        self.assertEqual(mfix.author_confirmed_by_sources(data, sources)[1], "confirmed")


if __name__ == "__main__":
    unittest.main()
