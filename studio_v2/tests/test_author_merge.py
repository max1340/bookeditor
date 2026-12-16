# -*- coding: utf-8 -*-
"""Слияние авторов, записанных по-разному: нормализация, подсказки, таблица псевдонимов."""

from __future__ import annotations

import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core.author_merge import (  # noqa: E402
    AuthorAliasStore,
    alias_key,
    build_author_map,
    parse_name,
    resolve_alias,
    safe_key,
    suggest_duplicates,
)
from app.core.library import LibraryStore  # noqa: E402


class ParseAndKeysTests(unittest.TestCase):
    def test_parse_initials_and_yo(self):
        self.assertEqual(parse_name("Грошев Н.Г."), ["грошев", "н", "г"])
        self.assertEqual(parse_name("Н. Г. Грошев"), ["н", "г", "грошев"])
        self.assertEqual(parse_name("Фёдор Достоевский"), ["федор", "достоевский"])

    def test_two_letter_abbreviation_is_an_initial(self):
        self.assertEqual(parse_name("Роулинг Дж."), ["роулинг", "д"])
        self.assertEqual(parse_name("Грошев."), ["грошев"])  # хвост длинного слова — не сокращение
        out = suggest_duplicates({"Джоанн Роулинг": 1, "Роулинг Дж.": 1})
        self.assertEqual([(s["into"], s["source"]) for s in out], [("Джоанн Роулинг", "Роулинг Дж.")])

    def test_parse_rejects_unusable_names(self):
        for bad in ("", "Без автора", "Иванов; Петров", "Иванов и Петров", "A B C D E"):
            self.assertIsNone(parse_name(bad), bad)

    def test_safe_key_ignores_order_case_and_comma(self):
        keys = {safe_key(x) for x in ("Николай Грошев", "Грошев Николай", "грошев, николай", "НИКОЛАЙ  ГРОШЕВ")}
        self.assertEqual(len(keys), 1)
        self.assertIsNotNone(next(iter(keys)))

    def test_safe_key_none_for_initials_and_single_word(self):
        self.assertIsNone(safe_key("Грошев Н.Г."))
        self.assertIsNone(safe_key("Велес"))

    def test_alias_key_is_stable_for_initial_forms(self):
        self.assertEqual(alias_key("Грошев Н.Г."), alias_key("Грошев Н. Г."))
        self.assertNotEqual(alias_key("Грошев Н.Г."), alias_key("Грошев Н."))


class BuildMapTests(unittest.TestCase):
    def test_safe_variants_collapse_to_most_frequent(self):
        counts = Counter({"Николай Грошев": 3, "Грошев Николай": 1, "Велес": 2})
        m = build_author_map(counts)
        self.assertEqual(m["Грошев Николай"], "Николай Грошев")
        self.assertEqual(m["Николай Грошев"], "Николай Грошев")
        self.assertEqual(m["Велес"], "Велес")

    def test_initials_form_is_not_merged_automatically(self):
        m = build_author_map(Counter({"Николай Грошев": 3, "Грошев Н.Г.": 1}))
        self.assertEqual(m["Грошев Н.Г."], "Грошев Н.Г.")

    def test_alias_merges_and_covers_all_order_variants(self):
        aliases = {alias_key("Грошев Н.Г."): "Николай Грошев"}
        counts = Counter({"Николай Грошев": 1, "Грошев Н.Г.": 4})
        m = build_author_map(counts, aliases)
        self.assertEqual(m["Грошев Н.Г."], "Николай Грошев")
        # цель, выбранная пользователем, побеждает, даже когда книг у неё меньше
        self.assertEqual(m["Николай Грошев"], "Николай Грошев")

    def test_alias_on_group_moves_every_order_variant(self):
        aliases = {alias_key("Николай Грошев"): "Н. Грошев Автор"}
        counts = Counter({"Николай Грошев": 1, "Грошев Николай": 1})
        m = build_author_map(counts, aliases)
        self.assertEqual(m["Николай Грошев"], m["Грошев Николай"])

    def test_no_author_untouched(self):
        m = build_author_map(Counter({"Без автора": 5}), {alias_key("Без автора"): "X"})
        self.assertEqual(m["Без автора"], "Без автора")

    def test_alias_cycle_does_not_hang(self):
        aliases = {alias_key("Иван Петров"): "Пётр Иванов", alias_key("Пётр Иванов"): "Иван Петров"}
        self.assertIn(resolve_alias("Иван Петров", aliases), ("Иван Петров", "Пётр Иванов"))


class SuggestionTests(unittest.TestCase):
    def test_initials_vs_full_name(self):
        out = suggest_duplicates({"Николай Грошев": 3, "Грошев Н.Г.": 1})
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["into"], "Николай Грошев")
        self.assertEqual(out[0]["source"], "Грошев Н.Г.")

    def test_different_full_first_names_not_suggested(self):
        self.assertEqual(suggest_duplicates({"Николай Грошев": 1, "Наталья Грошев": 1}), [])

    def test_different_people_not_suggested(self):
        self.assertEqual(suggest_duplicates({"Иван Петров": 1, "Пётр Иванов": 1, "Сидоров И.": 1}), [])

    def test_two_initial_forms_suggested(self):
        out = suggest_duplicates({"Грошев Н.Г.": 2, "Н. Грошев": 1})
        self.assertEqual(len(out), 1)

    def test_dismissed_pair_is_skipped(self):
        dismissed = [["Грошев Н.Г.", "Николай Грошев"]]
        self.assertEqual(suggest_duplicates({"Николай Грошев": 3, "Грошев Н.Г.": 1}, dismissed), [])

    def test_no_author_never_suggested(self):
        self.assertEqual(suggest_duplicates({"Без автора": 3, "Грошев Н.Г.": 1}), [])


class AliasStoreTests(unittest.TestCase):
    def test_merge_unmerge_roundtrip_and_persistence(self):
        with tempfile.TemporaryDirectory() as d:
            store = AuthorAliasStore(d)
            self.assertEqual(store.merge(["Грошев Н.Г."], "Николай Грошев"), 1)
            self.assertEqual(AuthorAliasStore(d).aliases(), {alias_key("Грошев Н.Г."): "Николай Грошев"})
            self.assertEqual(store.merge(["Грошев Н.Г."], "Николай Грошев"), 1)  # идемпотентно по ключу
            self.assertEqual(store.unmerge("Николай Грошев"), 1)
            self.assertEqual(store.aliases(), {})

    def test_chain_is_flattened(self):
        with tempfile.TemporaryDirectory() as d:
            store = AuthorAliasStore(d)
            store.merge(["А. Автор"], "Алексей Автор")
            store.merge(["Алексей Автор"], "Автор Алексей Иванович")
            self.assertEqual(
                resolve_alias("А. Автор", store.aliases()),
                "Автор Алексей Иванович",
            )

    def test_merge_into_itself_and_no_author_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            store = AuthorAliasStore(d)
            self.assertEqual(store.merge(["Николай Грошев", "Грошев Николай"], "Николай Грошев"), 0)
            self.assertEqual(store.merge(["Без автора"], "Николай Грошев"), 0)
            self.assertEqual(store.merge(["X Y"], "Без автора"), 0)

    def test_dismiss_is_order_independent_and_not_duplicated(self):
        with tempfile.TemporaryDirectory() as d:
            store = AuthorAliasStore(d)
            store.dismiss("А Б", "В Г")
            store.dismiss("В Г", "А Б")
            self.assertEqual(len(store.dismissed()), 1)

    def test_corrupt_file_is_treated_as_empty(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "author_aliases.json").write_text("{не json", encoding="utf-8")
            self.assertEqual(AuthorAliasStore(d).aliases(), {})


class LibraryIntegrationTests(unittest.TestCase):
    def _store(self, d: str) -> LibraryStore:
        store = LibraryStore(d)
        for i, author in enumerate(("Николай Грошев", "Николай Грошев", "Грошев Николай", "Грошев Н.Г.", "Велес")):
            store.upsert_entry({"id": f"b{i}", "title": f"Книга {i}", "author": author, "status": "done"})
        return store

    def test_list_entries_has_author_group_without_touching_author(self):
        with tempfile.TemporaryDirectory() as d:
            store = self._store(d)
            by_id = {e["id"]: e for e in store.list_entries()}
            self.assertEqual(by_id["b2"]["author_group"], "Николай Грошев")  # безопасное слияние
            self.assertEqual(by_id["b2"]["author"], "Грошев Николай")  # сырое поле цело
            self.assertEqual(by_id["b3"]["author_group"], "Грошев Н.Г.")  # инициалы — только подсказка

    def test_overview_suggests_then_merge_applies_and_unmerge_reverts(self):
        with tempfile.TemporaryDirectory() as d:
            store = self._store(d)
            ov = store.author_overview()
            self.assertEqual([(s["into"], s["source"]) for s in ov["suggestions"]], [("Николай Грошев", "Грошев Н.Г.")])
            store.author_aliases.merge(["Грошев Н.Г."], "Николай Грошев")
            groups = {e["author_group"] for e in store.list_entries()}
            self.assertEqual(groups, {"Николай Грошев", "Велес"})
            self.assertEqual(store.author_overview()["suggestions"], [])
            self.assertEqual(len(store.author_overview()["merged"]), 1)
            store.author_aliases.unmerge("Николай Грошев")
            self.assertIn("Грошев Н.Г.", {e["author_group"] for e in store.list_entries()})

    def test_library_json_format_is_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            store = self._store(d)
            store.author_aliases.merge(["Грошев Н.Г."], "Николай Грошев")
            raw = (Path(d) / "library.json").read_text(encoding="utf-8")
            self.assertNotIn("author_group", raw)  # индекс не знает про слияния
            self.assertTrue((Path(d) / "author_aliases.json").is_file())


class ContractTests(unittest.TestCase):
    """Маршруты, методы сервиса, api.js и разметка окна «Авторы» согласованы."""

    METHODS = ("get_author_overview", "merge_authors", "unmerge_author", "dismiss_author_suggestion")

    def _read(self, rel: str) -> str:
        return (STUDIO_DIR / rel).read_text(encoding="utf-8")

    def test_service_routes_and_api_expose_the_same_methods(self):
        state_py = self._read("app/server/state.py")
        routes_py = self._read("app/server/routes.py")
        api_js = self._read("frontend/js/api.js")
        for name in self.METHODS:
            self.assertIn(f"def {name}(", state_py, name)
            self.assertIn(f"service.{name}(", routes_py, name)
            self.assertIn(f"{name}:", api_js, name)
        self.assertIn("/api/library/authors/merge", routes_py)
        self.assertIn("/api/library/authors/merge", api_js)

    def test_modal_markup_and_shelf_grouping(self):
        html = self._read("frontend/index.html")
        for dom_id in ("btn-lib-authors", "lib-authors-count", "modal-authors", "authors-body", "btn-close-authors"):
            self.assertIn(f'id="{dom_id}"', html)
        main_js = self._read("frontend/js/main.js")
        self.assertIn("item.author_group || item.author_display || item.author", main_js)
        self.assertIn("initAuthorsUi", main_js)

    def test_shelf_merge_does_not_rewrite_book_files(self):
        # слияние — только показ: ни один метод слияния не трогает запись книги/файл
        state_py = self._read("app/server/state.py")
        start = state_py.index("def merge_authors(")
        body = state_py[start:start + 1200]
        self.assertNotIn("patch_entry", body)
        self.assertNotIn("write_text", body)


if __name__ == "__main__":
    unittest.main()
