# -*- coding: utf-8 -*-
"""Тесты нормализации падежей авторов, слияния дублей, вывода по серии и веб-поиска."""

from __future__ import annotations

import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import author_merge as am  # noqa: E402
from app.core import metadata_fix as mfix  # noqa: E402


class RussianCaseNormalizationTests(unittest.TestCase):
    def test_oblique_male_forms_to_nominative(self):
        cases = [
            ("Николая", "Грошев"),
            ("Николая", "Грошева"),
            ("Николаю", "Грошеву"),
            ("Николаем", "Грошевым"),
            ("Николае", "Грошеве"),
            ("Николай", "Грошева"),
            ("Николай", "Грошеву"),
        ]
        for fn, ln in cases:
            self.assertEqual(mfix.normalize_author_nominative(fn, ln), ("Николай", "Грошев"), (fn, ln))

    def test_three_word_name_with_patronymic(self):
        self.assertEqual(
            mfix.normalize_author_nominative("Николая Геннадьевича", "Грошева"),
            ("Николай Геннадьевич", "Грошев"),
        )

    def test_reversed_order_name_words(self):
        self.assertEqual(mfix.normalize_name_words(["Грошева", "Николая"]), ["Грошев", "Николай"])
        self.assertEqual(mfix.normalize_name_words(["Грошева", "Николай"]), ["Грошев", "Николай"])

    def test_feminine_oblique_to_nominative(self):
        for fn, ln, exp in (
            ("Анны", "Грошевой", ("Анна", "Грошева")),
            ("Елены", "Петровой", ("Елена", "Петрова")),
            ("Дарьи", "Донцовой", ("Дарья", "Донцова")),
        ):
            self.assertEqual(mfix.normalize_author_nominative(fn, ln), exp)

    def test_valid_nominative_and_foreign_names_untouched(self):
        untouched = [
            ("Александра", "Маринина"),
            ("Анна", "Грошева"),
            ("Илья", "Ильин"),
            ("Никита", "Перумов"),
            ("Хью", "Хауи"),
            ("Джоан", "Ролинг"),
            ("Дж. К.", "Ролинг"),
            ("Макс", "Фрай"),
            ("Александр", "Дюма"),
            ("Ольга", "Громыко"),
        ]
        for fn, ln in untouched:
            self.assertEqual(mfix.normalize_author_nominative(fn, ln), (fn, ln), (fn, ln))


class AuthorMergeCaseTests(unittest.TestCase):
    def test_safe_key_groups_all_case_and_order_variants(self):
        variants = (
            "Николай Грошев",
            "Николая Грошев",
            "Николая Грошева",
            "Николаю Грошеву",
            "Грошев Николай",
            "Грошева Николая",
            "Грошева Николай",
        )
        keys = {am.safe_key(v) for v in variants}
        self.assertEqual(len(keys), 1)
        self.assertIsNotNone(next(iter(keys)))

    def test_build_author_map_merges_case_and_prefers_nominative(self):
        m1 = am.build_author_map(Counter({"Николай Грошев": 2, "Николая Грошев": 1}))
        self.assertEqual(m1["Николая Грошев"], "Николай Грошев")
        self.assertEqual(m1["Николай Грошев"], "Николай Грошев")

        # Даже если косвенный падеж встречается чаще, каноническим выбирается именительный
        m2 = am.build_author_map(Counter({"Николай Грошев": 1, "Николая Грошев": 4}))
        self.assertEqual(m2["Николая Грошев"], "Николай Грошев")

    def test_suggest_duplicates_works_with_oblique_and_initials(self):
        out = am.suggest_duplicates({"Николая Грошева": 2, "Грошев Н.Г.": 1})
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["into"], "Николая Грошева")
        self.assertEqual(out[0]["source"], "Грошев Н.Г.")

    def test_names_conflict_allows_case_variants_but_blocks_different_people(self):
        self.assertFalse(am.names_conflict("Николай Грошев", "Николая Грошев"))
        self.assertFalse(am.names_conflict("Николай Грошев", "Николая Грошева"))
        self.assertFalse(am.names_conflict("Жюль Верн", "Жюля Верна"))
        self.assertTrue(am.names_conflict("Николай Грошев", "Наталья Грошев"))
        self.assertTrue(am.names_conflict("Иван Петров", "Игорь Петров"))

    def test_ai_suggestions_keeps_case_pairs(self):
        groups = [{"names": ["Жюль Верн", "Жюля Верна"], "confidence": 0.92, "reason": "разные падежи"}]
        out = am.ai_suggestions(groups, {"Жюль Верн": 2, "Жюля Верна": 1})
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["into"], out[0]["source"]), ("Жюль Верн", "Жюля Верна"))


class LibraryAndWebLookupTests(unittest.TestCase):
    def test_find_library_author_by_translit_title_and_series(self):
        entries = [
            {"id": "b1", "title": "Новый вектор. Часть 1", "author": "Николая Грошева", "series": "Новый вектор"},
            {"id": "b2", "title": "9_Zona_dremlet-spcs_me", "author": "Unknown Unknown", "series": ""},
        ]
        found = mfix.find_library_author_for_book(
            entries,
            title="11_Novyj_vektor_Chast_2-spcs_me",
            stem="11_Novyj_vektor_Chast_2-spcs_me",
            exclude_id="b3",
        )
        self.assertEqual(found, "Николай Грошев")

    def test_find_library_author_ambiguous_returns_empty(self):
        entries = [
            {"id": "b1", "title": "Серия. Книга 1", "author": "Иван Петров", "series": "Серия"},
            {"id": "b2", "title": "Серия. Книга 2", "author": "Пётр Сидоров", "series": "Серия"},
        ]
        self.assertEqual(mfix.find_library_author_for_book(entries, title="Серия. Книга 3", series="Серия"), "")

    def test_web_lookup_fantlab_and_strict_title_filter(self):
        payload = {
            "matches": [
                {"rusname": "«Дэдпул» и новый вектор развития", "autor_rusname": "Нина Цыркун"},
                {"rusname": "Зона дремлет", "autor_rusname": "Николая Грошева"},
            ]
        }
        with mock.patch.object(mfix, "_fetch_json", side_effect=[payload, {"docs": []}]):
            fn, ln = mfix.best_web_author("Зона дремлет")
        self.assertEqual((fn, ln), ("Николай", "Грошев"))

    def test_web_lookup_openlibrary_and_google_fallback(self):
        with mock.patch.object(
            mfix,
            "_fetch_json",
            side_effect=[
                {"matches": []},
                {"docs": []},
                {"items": [{"volumeInfo": {"title": "Новый вектор. Часть 2", "authors": ["Николай Грошев"]}}]},
            ],
        ):
            fn, ln = mfix.best_web_author("Новый вектор. Часть 2")
        self.assertEqual((fn, ln), ("Николай", "Грошев"))

    def test_web_lookup_offline_graceful_fallback(self):
        with mock.patch.object(mfix, "_fetch_json", side_effect=OSError("offline")):
            self.assertEqual(mfix.lookup_book_web("Зона дремлет"), [])
            self.assertEqual(mfix.best_web_author("Зона дремлет"), ("", ""))

    def test_validate_ai_result_accepts_external_confirmed_author(self):
        raw = {"title": "Зона дремлет", "first_name": "Николая", "last_name": "Грошева", "confidence": 0.9}
        # Без внешнего подтверждения автор отбрасывается (его нет в тексте/имени файла)
        res_no_ext = mfix.validate_ai_result(raw, sample="Глава 1. Текст.", filename_text="9_Zona_dremlet-spcs_me")
        self.assertEqual(res_no_ext["last_name"], "")
        self.assertIn("author", res_no_ext["dropped"])
        # С подтверждением из веб/библиотеки автор принимается в именительном падеже
        res_ext = mfix.validate_ai_result(
            raw, sample="Глава 1. Текст.", filename_text="9_Zona_dremlet-spcs_me",
            extra_authors=["Николай Грошев"],
        )
        self.assertEqual((res_ext["first_name"], res_ext["last_name"]), ("Николай", "Грошев"))
        self.assertEqual(res_ext["author_source"], "external")

    def test_build_proposal_uses_web_author_for_unknown(self):
        p = mfix.build_proposal(
            current_title="9_Zona_dremlet-spcs_me",
            current_author="Unknown Unknown",
            stem="9_Zona_dremlet-spcs_me",
            web_author="Николай Грошев",
        )
        self.assertEqual(p.author, "Николай Грошев")
        self.assertEqual(p.sources["author"], "web")


if __name__ == "__main__":
    unittest.main()
