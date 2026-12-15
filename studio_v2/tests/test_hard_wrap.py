# -*- coding: utf-8 -*-
"""Unit-тесты чистого модуля hard-wrap анализа и склейки переносов."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = STUDIO_DIR.parent
for _p in (str(STUDIO_DIR), str(ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from lxml import etree  # noqa: E402

from app.core.pipeline import hard_wrap as hw  # noqa: E402
from app.core.pipeline import engine as engine_mod  # noqa: E402
from app.core.pipeline.engine import FB2RepairEngineV2  # noqa: E402
from app.core.languages.ru import RussianMorph  # noqa: E402


class _StubMorph:
    """Детерминированная замена RussianMorph для тестов без pymorphy3."""

    def __init__(self, known: set[str] | None = None, available: bool = True):
        self._known = {w.lower() for w in (known or set())}
        self.has_dictionary = available

    def is_known(self, word: str) -> bool:
        return str(word or "").lower() in self._known


class _FakeParse:
    """Минимальная замена разбора pymorphy3 с флагом is_known."""

    def __init__(self, is_known: bool):
        self.is_known = is_known


class _FakeAnalyzer:
    """Анализатор, имитирующий предсказанный разбор для «яркокрасными»."""

    def parse(self, word: str):
        clean = str(word or "").strip().lower()
        if clean == "яркокрасными":
            return [_FakeParse(False)]
        if clean == "перенос":
            return [_FakeParse(True)]
        return [_FakeParse(False)]

    def word_is_known(self, word: str) -> bool:
        # Старый путь не должен использоваться: строгая проверка смотрит
        # только на is_known у разборов parse().
        return True


def _line(length: int, ending: str = "") -> str:
    body = "а" * max(1, length - len(ending))
    return body + ending


def _forced_stats(is_hard_wrap: bool = True) -> hw.HardWrapStats:
    return hw.HardWrapStats(
        eligible_paragraphs=12,
        median_length=60.0,
        short_band_count=12,
        short_band_ratio=1.0,
        unterminated_count=12,
        unterminated_ratio=1.0,
        is_hard_wrap=is_hard_wrap,
        reason="test",
    )


def _card_get(card, name):
    if isinstance(card, dict):
        return card.get(name)
    return getattr(card, name)


class HardWrapStatsTests(unittest.TestCase):
    def test_valid_hard_wrap_detected(self):
        stats = hw.analyze_hard_wrap([_line(60) for _ in range(12)])
        self.assertTrue(stats.is_hard_wrap)
        self.assertEqual(stats.eligible_paragraphs, 12)
        self.assertEqual(stats.median_length, 60.0)
        self.assertAlmostEqual(stats.short_band_ratio, 1.0)
        self.assertAlmostEqual(stats.unterminated_ratio, 1.0)
        self.assertTrue(stats.reason)

    def test_minimum_twelve_paragraphs(self):
        stats_11 = hw.analyze_hard_wrap([_line(60) for _ in range(11)])
        self.assertFalse(stats_11.is_hard_wrap)
        self.assertEqual(stats_11.eligible_paragraphs, 11)
        stats_12 = hw.analyze_hard_wrap([_line(60) for _ in range(12)])
        self.assertTrue(stats_12.is_hard_wrap)

    def test_median_boundaries_45_and_85(self):
        stats_45 = hw.analyze_hard_wrap([_line(45) for _ in range(12)])
        self.assertTrue(stats_45.is_hard_wrap)
        self.assertEqual(stats_45.median_length, 45.0)
        stats_85 = hw.analyze_hard_wrap([_line(85) for _ in range(12)])
        self.assertTrue(stats_85.is_hard_wrap)
        self.assertEqual(stats_85.median_length, 85.0)
        stats_44 = hw.analyze_hard_wrap([_line(44) for _ in range(12)])
        self.assertFalse(stats_44.is_hard_wrap)
        stats_86 = hw.analyze_hard_wrap([_line(86) for _ in range(12)])
        self.assertFalse(stats_86.is_hard_wrap)

    def test_short_band_ratio_boundary_055(self):
        # 11 из 20 = 0.55, медиана остаётся в диапазоне 45-85.
        accepted = hw.analyze_hard_wrap(
            [_line(60) for _ in range(11)] + [_line(120) for _ in range(9)]
        )
        self.assertAlmostEqual(accepted.short_band_ratio, 0.55)
        self.assertTrue(accepted.is_hard_wrap)

        # 10 из 20 = 0.50; медиана 45 в норме, но доля ниже порога.
        rejected = hw.analyze_hard_wrap(
            [_line(60) for _ in range(10)] + [_line(30) for _ in range(10)]
        )
        self.assertAlmostEqual(rejected.short_band_ratio, 0.50)
        self.assertEqual(rejected.median_length, 45.0)
        self.assertFalse(rejected.is_hard_wrap)

    def test_unterminated_ratio_boundary_040(self):
        accepted_lines = [_line(60) for _ in range(6)] + [
            _line(60, ".") for _ in range(9)
        ]
        accepted = hw.analyze_hard_wrap(accepted_lines)
        self.assertAlmostEqual(accepted.unterminated_ratio, 0.40)
        self.assertTrue(accepted.is_hard_wrap)

        rejected_lines = [_line(60) for _ in range(5)] + [
            _line(60, ".") for _ in range(10)
        ]
        rejected = hw.analyze_hard_wrap(rejected_lines)
        self.assertLess(rejected.unterminated_ratio, 0.40)
        self.assertFalse(rejected.is_hard_wrap)


class HardWrapProtectionTests(unittest.TestCase):
    def _assert_protected(self, left, right, reason_part: str):
        plan = hw.plan_hard_wrap(
            [left, right],
            morph=_StubMorph({"привет"}),
            stats=_forced_stats(True),
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])
        self.assertGreaterEqual(plan.skipped_protected, 1)
        self.assertIn(reason_part, hw.pair_protection_reason(left, right) or "")

    def test_protected_ancestors_and_structures(self):
        cases = [
            ({"text": "Строка стиха без точки", "ancestors": ["poem"]}, "protected_ancestor"),
            ({"text": "Строка таблицы без точки", "ancestors": ["table"]}, "protected_ancestor"),
            ({"text": "Строка эпиграфа без точки", "ancestors": ["epigraph"]}, "protected_ancestor"),
            ({"text": "Строка цитаты без точки", "ancestors": ["cite"]}, "protected_ancestor"),
            ({"text": "Подпись без точки", "ancestors": ["subtitle"]}, "protected_ancestor"),
            ({"text": "Код без точки", "ancestors": ["code"]}, "protected_ancestor"),
            ({"text": "Примечание без точки", "body_name": "notes"}, "body_notes"),
            ({"text": "Заголовок без точки", "is_title": True}, "title"),
            ({"text": "Абзац с разметкой", "has_nested_elements": True}, "nested_elements"),
        ]
        for left, reason_part in cases:
            with self.subTest(reason=reason_part, left=left):
                right = {"text": "продолжение строки"}
                self._assert_protected(left, right, reason_part)

    def test_lists_footnotes_dialogs_are_protected(self):
        right_plain = {"text": "продолжение строки"}
        self._assert_protected(
            {"text": "1. пункт списка без точки"}, right_plain, "list_item"
        )
        self._assert_protected(
            {"text": "Обычная строка"}, {"text": "• пункт списка"}, "list_item"
        )
        self._assert_protected(
            {"text": "Обычная строка"}, {"text": "[1] текст сноски"}, "footnote"
        )
        self._assert_protected(
            {"text": "Обычная строка"}, {"text": "— новая реплика"}, "dialog"
        )
        self._assert_protected(
            {"text": "Обычная строка"}, {"text": "– ответ собеседника"}, "dialog"
        )

    def test_different_parents_and_empty_side_protected(self):
        self._assert_protected(
            {"text": "Строка без точки", "parent_id": "s1"},
            {"text": "продолжение строки", "parent_id": "s2"},
            "different_parent",
        )
        plan = hw.plan_hard_wrap(
            [{"text": "Строка без точки"}, {"text": "   "}],
            morph=_StubMorph({"привет"}),
            stats=_forced_stats(True),
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])
        self.assertEqual(plan.skipped_empty, 1)


class DialogGlueAndLocalWrapTests(unittest.TestCase):
    """Склейка оборванных реплик, узкие терминаторы, локальный порог."""

    def _plan(self, texts, is_hw=False):
        return hw.plan_hard_wrap(
            texts, morph=_StubMorph(set()), stats=_forced_stats(is_hw)
        )

    def test_broken_dialog_line_is_glued_with_lowercase_continuation(self):
        plan = self._plan(
            ["-Пижоны грёбанные. – Пробормотал пожилой мужчина, местами", "драный плащ, мужчина вновь посмотрел"]
        )
        self.assertEqual(len(plan.deterministic_decisions), 1)

    def test_new_dialog_line_is_never_glued(self):
        plan = self._plan(["Обычная строка без точки", "— Привет, — сказал он."])
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])

    def test_closing_quote_after_word_is_not_terminal(self):
        self.assertFalse(hw._left_ends_terminal("в зоне «Периметр»"))
        self.assertFalse(hw._left_ends_terminal("посмотрел (быстро)"))
        self.assertTrue(hw._left_ends_terminal("сказал он.»"))
        self.assertTrue(hw._left_ends_terminal("«Что?!»"))

    def test_line_ending_with_closing_quote_is_glued(self):
        plan = self._plan(["в зоне «Периметр»", "и дальше пошёл"])
        self.assertEqual(len(plan.deterministic_decisions), 1)

    def test_local_wrap_zone_sends_uppercase_break_to_ai_without_global_flag(self):
        texts = [
            "Предложение закончилось тут.",
            "Строка без конца",
            "ещё строка без конца",
            "третья строка без конца",
            "на",
            "Кордоне не помрут",
            "Нормальное завершённое предложение.",
        ]
        plan = self._plan(texts, is_hw=False)
        self.assertTrue(any(p.a_idx == 4 for p in plan.ambiguous_pairs))

    def test_isolated_uppercase_break_stays_untouched_without_global_flag(self):
        texts = ["Нормально.", "Обрыв без конца", "Новая строка", "Нормально."]
        plan = self._plan(texts, is_hw=False)
        self.assertEqual(plan.ambiguous_pairs, [])

    def test_chain_of_broken_lines_is_merged_in_one_pass(self):
        texts = ["первая часть", "вторая часть", "третья часть."]
        plan = self._plan(texts)
        applied = hw.apply_merge_decisions_reverse(
            texts, plan.deterministic_pairs, plan.deterministic_decisions
        )
        self.assertEqual(len(applied), 2)


class HyphenStageATests(unittest.TestCase):
    def test_known_word_merged_dehyphen(self):
        plan = hw.plan_hard_wrap(
            ["прив-", "ет мир"],
            morph=_StubMorph({"привет"}),
            stats=_forced_stats(False),
        )
        self.assertEqual(len(plan.deterministic_decisions), 1)
        decision = plan.deterministic_decisions[0]
        self.assertEqual(decision.action, "merge")
        self.assertEqual(decision.join, "dehyphen")
        self.assertEqual(decision.source, "deterministic")
        pair = plan.deterministic_pairs[0]
        self.assertEqual(pair.kind, "hyphen")
        self.assertEqual(hw.merge_texts(pair.left_text, pair.right_text, "dehyphen"), "привет мир")

    def test_unknown_word_not_auto_merged(self):
        plan = hw.plan_hard_wrap(
            ["фыв-", "аж"],
            morph=_StubMorph({"привет"}),
            stats=_forced_stats(True),
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])
        self.assertEqual(plan.skipped_unknown_word, 1)

    def test_unavailable_morph_goes_to_ambiguous_not_auto_merge(self):
        plan = hw.plan_hard_wrap(
            ["прив-", "ет"],
            morph=None,
            stats=_forced_stats(True),
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(len(plan.ambiguous_pairs), 1)
        self.assertEqual(plan.ambiguous_pairs[0].kind, "hyphen")

        unavailable = _StubMorph({"привет"}, available=False)
        plan2 = hw.plan_hard_wrap(
            ["прив-", "ет"],
            morph=unavailable,
            stats=_forced_stats(True),
        )
        self.assertEqual(plan2.deterministic_decisions, [])
        self.assertEqual(len(plan2.ambiguous_pairs), 1)

    def test_mandatory_hyphen_not_merged(self):
        plan = hw.plan_hard_wrap(
            ["кто-", "то"],
            morph=_StubMorph({"ктото"}),
            stats=_forced_stats(True),
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])
        self.assertEqual(plan.skipped_keep_hyphen, 1)


class PlainBreakStageATests(unittest.TestCase):
    def test_unterminated_left_plus_lowercase_right_merges_in_hard_wrap(self):
        plan = hw.plan_hard_wrap(
            ["Начало строки без точки", "продолжение мысли"],
            morph=_StubMorph(),
            stats=_forced_stats(True),
        )
        self.assertEqual(len(plan.deterministic_decisions), 1)
        decision = plan.deterministic_decisions[0]
        self.assertEqual(decision.join, "space")
        self.assertEqual(decision.action, "merge")
        pair = plan.deterministic_pairs[0]
        self.assertEqual(
            hw.merge_texts(pair.left_text, pair.right_text, "space"),
            "Начало строки без точки продолжение мысли",
        )

    def test_terminated_left_not_merged(self):
        plan = hw.plan_hard_wrap(
            ["Законченное предложение.", "Следующее предложение"],
            morph=_StubMorph(),
            stats=_forced_stats(True),
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])
        self.assertGreaterEqual(plan.skipped_not_wrap, 1)

        plan_q = hw.plan_hard_wrap(
            ["Вопрос закончен?", "ответ начинается"],
            morph=_StubMorph(),
            stats=_forced_stats(True),
        )
        self.assertEqual(plan_q.deterministic_decisions, [])
        self.assertEqual(plan_q.ambiguous_pairs, [])
        self.assertGreaterEqual(plan_q.skipped_not_wrap, 1)

    def test_zero_ambiguous_pairs_returns_empty_list(self):
        plan = hw.plan_hard_wrap(
            ["Незаконченная строка текста", "продолжение этой строки"],
            morph=_StubMorph(),
            stats=_forced_stats(True),
        )
        self.assertEqual(len(plan.deterministic_decisions), 1)
        self.assertEqual(plan.ambiguous_pairs, [])


class MassLocalMergeTests(unittest.TestCase):
    def test_safe_plain_breaks_merge_without_global_hard_wrap(self):
        # Медиана длины > 85, поэтому глобальный порог is_hard_wrap не проходит,
        # но сотни безопасных разрывов внутри предложения должны склеиться
        # локально на Python без обращения к ИИ.
        paragraphs = [
            f"строка номера {i} " + ("слово " * 20) for i in range(300)
        ]
        stats = hw.analyze_hard_wrap(paragraphs)
        self.assertFalse(stats.is_hard_wrap)

        plan = hw.plan_hard_wrap(paragraphs, morph=_StubMorph(), stats=stats)
        self.assertGreaterEqual(len(plan.deterministic_decisions), 290)
        self.assertEqual(len(plan.deterministic_pairs), len(plan.deterministic_decisions))
        self.assertEqual(plan.ambiguous_pairs, [])
        for decision in plan.deterministic_decisions:
            self.assertEqual(decision.action, "merge")
            self.assertEqual(decision.join, "space")
            self.assertEqual(decision.source, "deterministic")


class HyphenMandatoryTests(unittest.TestCase):
    def test_mandatory_prefixes_extended_and_yo_normalized(self):
        for prefix in (
            "ярко",
            "тёмно",
            "темно",
            "светло",
            "бледно",
            "нежно",
            "полу",
        ):
            with self.subTest(prefix=prefix):
                self.assertTrue(hw.is_mandatory_hyphen(prefix, "красный"))
        self.assertTrue(hw.is_mandatory_hyphen("из", "за"))
        self.assertTrue(hw.is_mandatory_hyphen("из", "под"))
        self.assertTrue(hw.is_mandatory_hyphen("кто", "нибудь"))

    def test_yarko_krasnymi_keeps_hyphen_even_if_dictionary_knows(self):
        plan = hw.plan_hard_wrap(
            ["ярко-", "красными"],
            morph=_StubMorph({"яркокрасными"}),
            stats=_forced_stats(True),
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])
        self.assertEqual(plan.skipped_keep_hyphen, 1)
        self.assertEqual(plan.skipped_unknown_word, 0)

    def test_yo_free_left_part_also_protected(self):
        plan = hw.plan_hard_wrap(
            ["темно-", "синий"],
            morph=_StubMorph({"темносиний"}),
            stats=_forced_stats(True),
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])
        self.assertEqual(plan.skipped_keep_hyphen, 1)

    def test_pe_renos_merged_via_strict_known(self):
        plan = hw.plan_hard_wrap(
            ["пе-", "ренос"],
            morph=_StubMorph({"перенос"}),
            stats=_forced_stats(False),
        )
        self.assertEqual(len(plan.deterministic_decisions), 1)
        self.assertEqual(plan.deterministic_decisions[0].join, "dehyphen")
        self.assertEqual(plan.deterministic_pairs[0].kind, "hyphen")

    def test_unavailable_morph_hyphen_skipped_when_not_hard_wrap(self):
        plan = hw.plan_hard_wrap(
            ["прив-", "ет"],
            morph=None,
            stats=_forced_stats(False),
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])
        self.assertEqual(plan.skipped_not_wrap, 1)


class NonHardWrapSkipTests(unittest.TestCase):
    def test_unsafe_breaks_not_mass_ambiguous_without_hard_wrap(self):
        paragraphs = [
            "Начало строки без точки",
            "Заглавная следующая строка.",
            "Обычный завершённый абзац.",
            "Ещё одна строка без точки",
            "Снова заглавная.",
        ]
        plan = hw.plan_hard_wrap(
            paragraphs, morph=_StubMorph(), stats=_forced_stats(False)
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])
        self.assertGreaterEqual(plan.skipped_not_wrap, 3)

    def test_terminated_sentence_not_sent_to_ai_without_hard_wrap(self):
        plan = hw.plan_hard_wrap(
            ["Первое предложение.", "второе начинается"],
            morph=_StubMorph(),
            stats=_forced_stats(False),
        )
        self.assertEqual(plan.deterministic_decisions, [])
        self.assertEqual(plan.ambiguous_pairs, [])
        self.assertEqual(plan.skipped_not_wrap, 1)

    def test_protection_still_blocks_local_merge_without_hard_wrap(self):
        cases = [
            ({"text": "Заголовок без точки", "is_title": True}, "продолжение"),
            ({"text": "Строка стиха", "ancestors": ["poem"]}, "продолжение"),
            ({"text": "1. пункт списка"}, "продолжение"),
            ({"text": "Эпиграф", "ancestors": ["epigraph"]}, "продолжение"),
        ]
        for left, right in cases:
            with self.subTest(left=left):
                plan = hw.plan_hard_wrap(
                    [left, right], morph=_StubMorph(), stats=_forced_stats(False)
                )
                self.assertEqual(plan.deterministic_decisions, [])
                self.assertEqual(plan.ambiguous_pairs, [])
                self.assertGreaterEqual(plan.skipped_protected, 1)


class StageBTests(unittest.TestCase):
    def test_join_windows_are_exactly_100_chars(self):
        left = "а" * 250
        right = "Б" * 250
        plan = hw.plan_hard_wrap(
            [left, right],
            morph=_StubMorph(),
            stats=_forced_stats(True),
        )
        self.assertEqual(len(plan.ambiguous_pairs), 1)
        pair = plan.ambiguous_pairs[0]
        self.assertEqual(len(pair.left_window), 100)
        self.assertEqual(len(pair.right_window), 100)
        self.assertEqual(pair.left_window, left[-100:])
        self.assertEqual(pair.right_window, right[:100])

    def test_batches_split_up_to_80_pairs_compact_triples(self):
        pairs = [
            hw.WrapPair(
                pair_id=f"p{i}",
                a_idx=i,
                b_idx=i + 1,
                left_text="л" * 150,
                right_text="п" * 150,
                left_window="л" * 100,
                right_window="п" * 100,
                kind="plain",
            )
            for i in range(170)
        ]
        self.assertGreaterEqual(hw.AI_BATCH_SIZE, hw.AI_BATCH_SIZE_MIN)
        self.assertLessEqual(hw.AI_BATCH_SIZE, hw.AI_BATCH_SIZE_MAX)
        self.assertEqual(hw.AI_BATCH_SIZE, 80)

        batches = hw.build_ai_batches(pairs)
        self.assertEqual([len(b["pairs"]) for b in batches], [80, 80, 10])
        seen_ids: list[int] = []
        for batch in batches:
            json.dumps(batch)
            for item in batch["pairs"]:
                self.assertIsInstance(item, list)
                self.assertEqual(len(item), 3)
                ai_id, tail, head = item
                self.assertIsInstance(ai_id, int)
                self.assertEqual(tail, "л" * 100)
                self.assertEqual(head, "п" * 100)
                seen_ids.append(ai_id)
        self.assertEqual(seen_ids, list(range(170)))
        # ai_id сохранён в самих парах и доступен через карту.
        self.assertEqual([p.ai_id for p in pairs], list(range(170)))
        id_map = hw.build_ai_id_map(pairs)
        self.assertIs(id_map[42], pairs[42])

    def test_parse_ai_response_compact_merge_contract(self):
        pairs = [
            hw.WrapPair(pair_id="p1", a_idx=0, b_idx=1, left_text="без точки", right_text="продолжение", kind="plain"),
            hw.WrapPair(pair_id="p2", a_idx=1, b_idx=2, left_text="ещё без точки", right_text="дальше", kind="plain"),
            hw.WrapPair(pair_id="p3", a_idx=2, b_idx=3, left_text="прив-", right_text="ет", kind="hyphen"),
            hw.WrapPair(pair_id="p4", a_idx=3, b_idx=4, left_text="четвёртая", right_text="строка", kind="plain"),
            hw.WrapPair(pair_id="p5", a_idx=4, b_idx=5, left_text="пятая", right_text="строка", kind="plain"),
        ]
        for i, p in enumerate(pairs):
            p.ai_id = i
        response = {
            "merge": [0, 2, 3, 3, "abc", None, 999, -1, True]
        }
        decisions = hw.parse_ai_response(
            json.dumps(response), pairs, morph=_StubMorph({"привет"})
        )
        by_id = {d.pair_id: d for d in decisions}
        self.assertEqual(set(by_id.keys()), {"p1", "p2", "p3", "p4", "p5"})
        self.assertEqual(by_id["p1"].action, "merge")
        self.assertEqual(by_id["p1"].join, "space")
        # отсутствующий id -> skip
        self.assertEqual(by_id["p2"].action, "skip")
        # hyphen с подтверждённой морфологией -> dehyphen
        self.assertEqual(by_id["p3"].action, "merge")
        self.assertEqual(by_id["p3"].join, "dehyphen")
        # дубль id игнорируется (склейка один раз), решение всё равно merge
        self.assertEqual(by_id["p4"].action, "merge")
        self.assertEqual(by_id["p4"].join, "space")
        self.assertEqual(by_id["p5"].action, "skip")

        # dehyphen без подтверждения морфологией -> skip
        decisions_no_morph = hw.parse_ai_response(
            response, pairs, morph=None
        )
        by_id_no_morph = {d.pair_id: d for d in decisions_no_morph}
        self.assertEqual(by_id_no_morph["p3"].action, "skip")
        self.assertIn("dehyphen", by_id_no_morph["p3"].reason)

    def test_parse_ai_response_alias_and_invalid_json(self):
        pairs = [
            hw.WrapPair(pair_id="p1", a_idx=0, b_idx=1, left_text="а", right_text="б", kind="plain"),
            hw.WrapPair(pair_id="p2", a_idx=1, b_idx=2, left_text="в", right_text="г", kind="plain"),
        ]
        for i, p in enumerate(pairs):
            p.ai_id = i
        alias = hw.parse_ai_response({"m": [1]}, pairs, morph=_StubMorph())
        self.assertEqual([d.action for d in alias], ["skip", "merge"])
        self.assertEqual(alias[1].join, "space")

        for bad in ("not json at all", "[1, 2, 3]", 42, None, {"merge": "0,1"}):
            with self.subTest(bad=bad):
                decisions = hw.parse_ai_response(bad, pairs, morph=_StubMorph())
                self.assertEqual([d.action for d in decisions], ["skip", "skip"])

    def test_parse_ai_response_forbids_mandatory_dehyphen(self):
        pairs = [
            hw.WrapPair(
                pair_id="p1",
                a_idx=0,
                b_idx=1,
                left_text="ярко-",
                right_text="красными",
                kind="hyphen",
                ai_id=0,
            )
        ]
        # Словарь «знает» склеенную форму, но mandatory-защита приоритетнее.
        decisions = hw.parse_ai_response(
            {"merge": [0]}, pairs, morph=_StubMorph({"яркокрасными"})
        )
        self.assertEqual(decisions[0].action, "skip")
        self.assertIn("mandatory", decisions[0].reason)

    def test_parse_ai_response_dehyphen_requires_strict_known(self):
        pairs = [
            hw.WrapPair(
                pair_id="p1",
                a_idx=0,
                b_idx=1,
                left_text="пе-",
                right_text="ренос",
                kind="hyphen",
                ai_id=0,
            )
        ]
        merged = hw.parse_ai_response(
            {"merge": [0]}, pairs, morph=_StubMorph({"перенос"})
        )
        self.assertEqual(merged[0].action, "merge")
        self.assertEqual(merged[0].join, "dehyphen")

        rejected = hw.parse_ai_response(
            {"merge": [0]}, pairs, morph=_StubMorph({"другое"})
        )
        self.assertEqual(rejected[0].action, "skip")

    def test_reverse_apply_keeps_adjacent_pairs(self):
        paragraphs = ["a", "b", "c", "d"]
        pairs = [
            hw.WrapPair(
                pair_id=hw.make_pair_id(0, 1, "a", "b"),
                a_idx=0,
                b_idx=1,
                left_text="a",
                right_text="b",
            ),
            hw.WrapPair(
                pair_id=hw.make_pair_id(1, 2, "b", "c"),
                a_idx=1,
                b_idx=2,
                left_text="b",
                right_text="c",
            ),
            hw.WrapPair(
                pair_id=hw.make_pair_id(2, 3, "c", "d"),
                a_idx=2,
                b_idx=3,
                left_text="c",
                right_text="d",
            ),
        ]
        decisions = [
            hw.MergeDecision(p.pair_id, "merge", "space", "deterministic", "test")
            for p in pairs
        ]
        applied = hw.apply_merge_decisions_reverse(paragraphs, pairs, decisions)
        self.assertEqual(len(applied), 3)
        self.assertEqual({a.pair_id for a in applied}, {p.pair_id for p in pairs})
        # Последняя применённая (самая левая) содержит всю цепочку.
        final = next(a for a in applied if a.a_idx == 0)
        self.assertEqual(final.merged_text, "a b c d")


class CardAndSnippetTests(unittest.TestCase):
    def test_merge_card_has_standard_fields(self):
        plan = hw.plan_hard_wrap(
            ["Незаконченная строка текста", "продолжение этой строки"],
            morph=_StubMorph(),
            stats=_forced_stats(True),
        )
        pair = plan.deterministic_pairs[0]
        decision = plan.deterministic_decisions[0]
        card = hw.build_merge_card(pair, decision, hard_wrap=True)
        self.assertEqual(_card_get(card, "kind"), "ocr")
        self.assertEqual(_card_get(card, "category"), "переносы")
        self.assertEqual(_card_get(card, "group_key"), "ocr_wrap")
        self.assertEqual(_card_get(card, "group_label"), "Склейка переносов")
        self.assertEqual(_card_get(card, "decision"), "accepted")
        self.assertEqual(_card_get(card, "confidence"), "confident")
        self.assertEqual(
            _card_get(card, "before"),
            "Незаконченная строка текста\nпродолжение этой строки",
        )
        self.assertEqual(
            _card_get(card, "after"),
            "Незаконченная строка текста продолжение этой строки",
        )
        self.assertEqual(_card_get(card, "span_before"), "\n")
        self.assertEqual(_card_get(card, "span_after"), " ")
        self.assertIsNone(_card_get(card, "p_idx"))
        self.assertFalse(_card_get(card, "revertible"))
        extra = _card_get(card, "extra")
        self.assertEqual(extra["pair_id"], pair.pair_id)
        self.assertEqual(extra["merge_source"], "deterministic")
        self.assertTrue(extra["hard_wrap"])

    def test_dehyphen_card_spans(self):
        plan = hw.plan_hard_wrap(
            ["прив-", "ет"],
            morph=_StubMorph({"привет"}),
            stats=_forced_stats(False),
        )
        card = hw.build_merge_card(
            plan.deterministic_pairs[0],
            plan.deterministic_decisions[0],
            hard_wrap=False,
        )
        self.assertEqual(_card_get(card, "after"), "привет")
        self.assertEqual(_card_get(card, "span_before"), "-\n")
        self.assertEqual(_card_get(card, "span_after"), "")
        self.assertFalse(_card_get(card, "extra")["hard_wrap"])

    def test_centered_snippet_marks_break(self):
        left = "а" * 80 + "прив-"
        right = "ет" + "б" * 80
        before, after = hw.build_centered_snippet(left, right, "dehyphen", context=40)
        self.assertIn("↵", before)
        self.assertTrue(before.startswith("…"))
        self.assertTrue(before.endswith("…"))
        self.assertNotIn("↵", after)
        self.assertIn("привет", after)


class RussianMorphStrictKnownTests(unittest.TestCase):
    """Проверка строгого is_known() и parse() реального RussianMorph (pymorphy3)."""

    def _real_morph(self) -> RussianMorph:
        morph = RussianMorph()
        if not morph.has_dictionary:
            self.skipTest("pymorphy3 не установлен или анализатор недоступен")
        return morph

    def test_dehyphen_real_word_is_known(self):
        morph = self._real_morph()
        merged = hw.merge_texts("пе-", "ренос", "dehyphen")
        self.assertEqual(merged, "перенос")
        self.assertIs(morph.is_known(merged), True)
        self.assertTrue(morph.parse(merged))

    def test_nonexistent_word_is_unknown(self):
        morph = self._real_morph()
        self.assertIs(morph.is_known("фывапробный"), False)

    def test_predicted_yarkokrasnymi_rejected_by_strict_check(self):
        """Предсказанный разбор «яркокрасными» не проходит строгую проверку.

        Склейка «ярко- + красными» отклоняется, если разбор предсказанный
        (is_known=False), даже при наличии word_is_known=True у анализатора.
        Свежий экземпляр нужен, чтобы lru_cache на методе is_known не влиял
        на результат.
        """
        morph = RussianMorph(use_pymorphy=False)
        morph._analyzer = _FakeAnalyzer()
        self.assertIs(morph.has_dictionary, True)
        self.assertIs(morph.is_known("яркокрасными"), False)
        self.assertIs(morph.is_known("перенос"), True)

    def test_yarkokrasnymi_is_known_by_dictionary(self):
        """Фиксирует фактическое поведение словаря.

        В OpenCorpora / pymorphy3 2.0.6 имеется нормальная форма
        «яркокрасный» с is_known=True, поэтому для реального анализатора
        is_known(«яркокрасными») == True. Защита составных дефисных слов
        (ярко-) будет обеспечиваться списками HYPHEN_KEEP_PREFIXES на уровне
        hard_wrap в следующей подзадаче.
        """
        morph = self._real_morph()
        self.assertIs(morph.is_known("яркокрасными"), True)

    def test_no_analyzer_returns_false_and_empty_parse(self):
        morph = RussianMorph(use_pymorphy=False)
        self.assertIs(morph.has_dictionary, False)
        self.assertIs(morph.is_known("перенос"), False)
        self.assertEqual(morph.parse("перенос"), [])

    def test_empty_and_non_cyrillic_are_unknown(self):
        morph = self._real_morph()
        for sample in ("", "   ", "hello", "test-123", "12345", "..."):
            with self.subTest(sample=sample):
                self.assertIs(morph.is_known(sample), False)

    def test_case_and_whitespace_normalization(self):
        morph = self._real_morph()
        self.assertIs(morph.is_known("  ПЕРЕНОС  "), True)
        self.assertTrue(morph.parse("ПЕРЕНОС"))


class EngineMergeOcrPairsIntegrationTests(unittest.TestCase):
    """Интеграция ступени B с движком: компактные батчи и {"merge": [ids]}."""

    _NS = "http://www.gribuser.ru/xml/fictionbook/2.0"

    @classmethod
    def _root(cls, inner_xml: str):
        xml = (
            f'<FictionBook xmlns="{cls._NS}">'
            f"<body><section>{inner_xml}</section></body>"
            "</FictionBook>"
        )
        return etree.fromstring(xml.encode("utf-8"))

    @staticmethod
    def _wrap_line(i: int) -> str:
        return (
            f"строка номера {i} продолжается без точки "
            + "слово " * 4
        ).strip()

    @staticmethod
    def _para_texts(root) -> list[str]:
        out: list[str] = []
        for el in root.iter():
            tag = el.tag.split("}")[-1] if isinstance(el.tag, str) else ""
            if tag == "p":
                out.append("".join(el.itertext()).strip())
        return out

    def _hard_wrap_xml(self) -> str:
        lines = "".join(f"<p>{self._wrap_line(i)}</p>" for i in range(12))
        # Заглавная следующая строка -> спорный plain-стык ступени B.
        ambiguous_right = (
            "Начало новой мысли без точки и без конца здесь и сейчас!"
        )
        # Обязательный дефис: не должен уйти в ИИ и не должен склеиться.
        return (
            lines
            + f"<p>{ambiguous_right}</p>"
            + "<p>кто-</p>"
            + "<p>то</p>"
        )

    def test_stage_b_compact_batches_and_merge_ids(self):
        root = self._root(self._hard_wrap_xml())
        eng = FB2RepairEngineV2()
        calls: list[dict] = []

        def fake_ask_llm(client, model, system, user, **kwargs):
            calls.append({"system": system, "user": user, "kwargs": kwargs})
            return {"merge": [0]}

        eng._ask_llm = fake_ask_llm
        merged = eng.merge_ocr_pairs(
            root, object(), "dummy-model", batch_size=25, fast_no_think=True
        )

        self.assertEqual(len(calls), 1)
        system = calls[0]["system"]
        user = calls[0]["user"]
        # Новый промпт не требует старого громоздкого формата.
        self.assertNotIn("results", system)
        self.assertNotIn("join", system)
        self.assertNotIn("pair_id", system)
        self.assertIn("merge", system)

        payload = json.loads(user)
        self.assertEqual(set(payload.keys()), {"pairs"})
        batch_pairs = payload["pairs"]
        self.assertEqual(len(batch_pairs), 1)
        item = batch_pairs[0]
        self.assertIsInstance(item, list)
        self.assertEqual(len(item), 3)
        ai_id, tail, head = item
        self.assertEqual(ai_id, 0)
        self.assertEqual(tail, self._wrap_line(11)[-100:])
        self.assertEqual(
            head,
            "Начало новой мысли без точки и без конца здесь и сейчас!"[:100],
        )
        for forbidden in ("pair_id", "left", "right", "kind"):
            self.assertNotIn(forbidden, user)

        texts = self._para_texts(root)
        # 11 детерминированных склеек + 1 спорный стык по ответу ИИ.
        self.assertEqual(merged, 12)
        # Остались: склеенный абзац 0..12, затем не тронутые «кто-» и «то».
        self.assertEqual(len(texts), 3)
        self.assertTrue(texts[0].startswith("строка номера 0"))
        self.assertIn("Начало новой мысли", texts[0])
        self.assertEqual(texts[1], "кто-")
        self.assertEqual(texts[2], "то")

    def test_invalid_ai_response_does_not_break_pipeline(self):
        root = self._root(self._hard_wrap_xml())
        eng = FB2RepairEngineV2()
        eng._ask_llm = lambda *a, **kw: "это не JSON"

        merged = eng.merge_ocr_pairs(
            root, object(), "dummy-model", batch_size=25, fast_no_think=True
        )

        # Все спорные решения = skip, детерминированные склейки применены.
        self.assertEqual(merged, 11)
        texts = self._para_texts(root)
        self.assertEqual(len(texts), 4)
        self.assertNotIn("Начало новой мысли", texts[0])
        self.assertIn("Начало новой мысли", texts[1])
        self.assertEqual(texts[2], "кто-")
        self.assertEqual(texts[3], "то")

    def test_mandatory_hyphen_not_merged_even_with_unknown_ids(self):
        root = self._root(self._hard_wrap_xml())
        eng = FB2RepairEngineV2()
        eng._ask_llm = lambda *a, **kw: {"merge": [0, 1, 2, 999]}

        eng.merge_ocr_pairs(
            root, object(), "dummy-model", batch_size=25, fast_no_think=True
        )

        texts = self._para_texts(root)
        self.assertIn("кто-", texts)
        self.assertIn("то", texts)
        # Раздельные элементы «кто-» и «то» сохранены, не превращены в «ктото».
        self.assertFalse(any("ктото" in t for t in texts))

    def test_stage_a_local_merges_do_not_call_ai(self):
        inner = "".join(f"<p>{self._wrap_line(i)}</p>" for i in range(12))
        root = self._root(inner)
        eng = FB2RepairEngineV2()

        def fail_ask_llm(*args, **kwargs):
            raise AssertionError("Ступень A не должна обращаться к ИИ")

        eng._ask_llm = fail_ask_llm
        merged = eng.merge_ocr_pairs(
            root, object(), "dummy-model", batch_size=25, fast_no_think=True
        )

        self.assertEqual(merged, 11)
        texts = self._para_texts(root)
        self.assertEqual(len(texts), 1)
        self.assertIn("строка номера 0", texts[0])
        self.assertIn("строка номера 11", texts[0])

    def test_protected_xml_title_and_poem_not_merged(self):
        inner = (
            "<title><p>Заголовок без точки</p></title>"
            "<poem>"
            "<p>Строка стиха без точки</p>"
            "<p>вторая строка стиха</p>"
            "</poem>"
            + "".join(f"<p>{self._wrap_line(i)}</p>" for i in range(12))
        )
        root = self._root(inner)
        eng = FB2RepairEngineV2()

        def fail_ask_llm(*args, **kwargs):
            raise AssertionError("Защищённые абзацы и ступень A не идут в ИИ")

        eng._ask_llm = fail_ask_llm
        merged = eng.merge_ocr_pairs(
            root, object(), "dummy-model", batch_size=25, fast_no_think=True
        )

        self.assertEqual(merged, 11)
        texts = self._para_texts(root)
        self.assertEqual(
            texts[:3],
            [
                "Заголовок без точки",
                "Строка стиха без точки",
                "вторая строка стиха",
            ],
        )
        self.assertEqual(len(texts), 4)
        self.assertTrue(texts[3].startswith("строка номера 0"))
        self.assertIn("строка номера 11", texts[3])

    def test_rules_version_bumped_for_resume(self):
        self.assertGreaterEqual(engine_mod._HARD_WRAP_RULES_VERSION, 3)


if __name__ == "__main__":
    unittest.main()
