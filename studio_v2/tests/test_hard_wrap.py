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

from app.core.pipeline import hard_wrap as hw  # noqa: E402


class _StubMorph:
    """Детерминированная замена RussianMorph для тестов без pymorphy3."""

    def __init__(self, known: set[str] | None = None, available: bool = True):
        self._known = {w.lower() for w in (known or set())}
        self.has_dictionary = available

    def is_known(self, word: str) -> bool:
        return str(word or "").lower() in self._known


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
            {"text": "— реплика диалога"}, right_plain, "dialog"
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

        plan_q = hw.plan_hard_wrap(
            ["Вопрос закончен?", "ответ начинается"],
            morph=_StubMorph(),
            stats=_forced_stats(True),
        )
        self.assertEqual(plan_q.deterministic_decisions, [])

    def test_zero_ambiguous_pairs_returns_empty_list(self):
        plan = hw.plan_hard_wrap(
            ["Незаконченная строка текста", "продолжение этой строки"],
            morph=_StubMorph(),
            stats=_forced_stats(True),
        )
        self.assertEqual(len(plan.deterministic_decisions), 1)
        self.assertEqual(plan.ambiguous_pairs, [])


class StageBTests(unittest.TestCase):
    def test_join_windows_are_exactly_100_chars(self):
        left = "а" * 250
        right = "б" * 250
        plan = hw.plan_hard_wrap(
            [left, right],
            morph=_StubMorph(),
            stats=_forced_stats(False),
        )
        self.assertEqual(len(plan.ambiguous_pairs), 1)
        pair = plan.ambiguous_pairs[0]
        self.assertEqual(len(pair.left_window), 100)
        self.assertEqual(len(pair.right_window), 100)
        self.assertEqual(pair.left_window, left[-100:])
        self.assertEqual(pair.right_window, right[:100])

    def test_batches_split_up_to_80_pairs(self):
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
        for batch in batches:
            json.dumps(batch)
            for item in batch["pairs"]:
                self.assertEqual(
                    set(item.keys()), {"pair_id", "left", "right", "kind"}
                )

    def test_parse_ai_response_filters_invalid_decisions(self):
        pairs = [
            hw.WrapPair(pair_id="p1", a_idx=0, b_idx=1, left_text="без точки", right_text="продолжение", kind="plain"),
            hw.WrapPair(pair_id="p2", a_idx=1, b_idx=2, left_text="ещё без точки", right_text="дальше", kind="plain"),
            hw.WrapPair(pair_id="p3", a_idx=2, b_idx=3, left_text="прив-", right_text="ет", kind="hyphen"),
            hw.WrapPair(pair_id="p4", a_idx=3, b_idx=4, left_text="четвёртая", right_text="строка", kind="plain"),
            hw.WrapPair(pair_id="p5", a_idx=4, b_idx=5, left_text="пятая", right_text="строка", kind="plain"),
        ]
        response = {
            "results": [
                {"pair_id": "p1", "merge": True, "join": "space"},
                {"pair_id": "p2", "merge": True, "join": "comma"},
                {"pair_id": "p3", "merge": True, "join": "dehyphen"},
                {"pair_id": "p4", "merge": True, "join": "space"},
                {"pair_id": "p4", "merge": True, "join": "space"},
                {"pair_id": "unknown", "merge": True, "join": "space"},
            ]
        }
        decisions = hw.parse_ai_response(
            json.dumps(response), pairs, morph=_StubMorph({"привет"})
        )
        by_id = {d.pair_id: d for d in decisions}
        self.assertEqual(set(by_id.keys()), {"p1", "p2", "p3", "p4", "p5"})
        self.assertEqual(by_id["p1"].action, "merge")
        self.assertEqual(by_id["p1"].join, "space")
        self.assertEqual(by_id["p2"].action, "skip")
        self.assertIn("unsupported_join", by_id["p2"].reason)
        self.assertEqual(by_id["p3"].action, "merge")
        self.assertEqual(by_id["p3"].join, "dehyphen")
        self.assertEqual(by_id["p4"].action, "skip")
        self.assertIn("duplicate", by_id["p4"].reason)
        self.assertEqual(by_id["p5"].action, "skip")
        self.assertIn("missing", by_id["p5"].reason)

        # dehyphen без подтверждения морфологией -> skip
        decisions_no_morph = hw.parse_ai_response(
            response, pairs, morph=None
        )
        by_id_no_morph = {d.pair_id: d for d in decisions_no_morph}
        self.assertEqual(by_id_no_morph["p3"].action, "skip")
        self.assertIn("dehyphen", by_id_no_morph["p3"].reason)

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


if __name__ == "__main__":
    unittest.main()
