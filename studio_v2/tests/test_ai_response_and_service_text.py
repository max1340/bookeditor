# -*- coding: utf-8 -*-
"""Разбор нестандартных ответов ИИ-корректора и исключение служебного текста."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.languages import common  # noqa: E402
from app.core.languages.en import EnglishLanguageProfile  # noqa: E402
from app.core.pipeline.engine import FB2RepairEngineV2  # noqa: E402

E1 = {"paragraph_id": 0, "before": "teh", "after": "the", "category": "typo", "reason": "typo", "confidence": "high"}
E2 = {"paragraph_id": 1, "before": "hous", "after": "house", "category": "typo", "reason": "typo", "confidence": "high"}


class ArrayResponseParsingTests(unittest.TestCase):
    def parse(self, text, key="edits"):
        return common.repair_and_parse_json(text, array_key=key)

    def test_bare_array(self):
        self.assertEqual(self.parse(json.dumps([E1, E2])), {"edits": [E1, E2]})

    def test_bare_array_without_key_is_inferred(self):
        self.assertEqual(common.repair_and_parse_json(json.dumps([E1, E2])), {"edits": [E1, E2]})

    def test_array_in_code_fence_and_preface(self):
        txt = "Here are the fixes [see below]:\n```json\n" + json.dumps([E1, E2]) + "\n```"
        self.assertEqual(self.parse(txt), {"edits": [E1, E2]})

    def test_array_with_trailing_comma(self):
        txt = "[" + json.dumps(E1) + "," + json.dumps(E2) + ",]"
        self.assertEqual(self.parse(txt), {"edits": [E1, E2]})

    def test_truncated_array_keeps_complete_items(self):
        txt = "[" + json.dumps(E1) + "," + json.dumps(E2)[:-1]
        res = self.parse(txt)
        self.assertEqual(res["edits"][0], E1)

    def test_single_object_is_one_edit(self):
        self.assertEqual(self.parse(json.dumps(E1)), {"edits": [E1]})

    def test_stream_of_objects(self):
        txt = json.dumps(E1) + "\n" + json.dumps(E2)
        self.assertEqual(self.parse(txt), {"edits": [E1, E2]})

    def test_list_wrapping_container(self):
        payload = {"edits": [E1, E2]}
        self.assertEqual(self.parse(json.dumps([payload])), payload)

    def test_normal_object_unchanged(self):
        payload = {"edits": [E1]}
        self.assertEqual(self.parse(json.dumps(payload)), payload)
        self.assertEqual(self.parse(json.dumps({"edits": []})), {"edits": []})

    def test_results_array_for_arbiter(self):
        rows = [{"id": 0, "decision": "accept", "reason": "ok"}, {"id": 1, "decision": "reject", "reason": "no"}]
        self.assertEqual(self.parse(json.dumps(rows), key="results"), {"results": rows})

    def test_other_dict_payloads_untouched(self):
        self.assertEqual(common.repair_and_parse_json('{"heading_indices": [1, 2]}'), {"heading_indices": [1, 2]})

    def test_garbage_still_raises(self):
        with self.assertRaises((json.JSONDecodeError, ValueError)):
            self.parse("sorry, I cannot do that")


class ServiceTextTests(unittest.TestCase):
    def test_gutenberg_markers_cut_header_and_footer(self):
        texts = [
            "The Project Gutenberg eBook of X",
            "*** START OF THE PROJECT GUTENBERG EBOOK X ***",
            "It was a dark night.",
            "He laughs.",
            "*** END OF THE PROJECT GUTENBERG EBOOK X ***",
            "1.E.7. Do not charge a fee for access.",
        ]
        self.assertEqual(common.service_paragraph_indices(texts), {0, 1, 4, 5})

    def test_plain_book_has_no_service_text(self):
        self.assertEqual(common.service_paragraph_indices(["Hello there.", "Привет, мир."]), set())

    def test_litres_stub(self):
        self.assertEqual(common.service_paragraph_indices(["Текст.", "Конец ознакомительного фрагмента."]), {1})


class _StubEngine(FB2RepairEngineV2):
    def __init__(self, response):
        self._language_profile = EnglishLanguageProfile()
        self._response = response
        self.events = []
        self._proofread_ok_batches = 0
        self._proofread_unverified_paragraphs = 0
        self.calls = 0

    def _ask_llm(self, *a, **k):
        self.calls += 1
        return self._response

    def _emit_event(self, ev):
        self.events.append(ev)

    def info(self, *a, **k):
        pass

    def warn(self, *a, **k):
        pass


class ProofreadBatchValidityTests(unittest.TestCase):
    def _batch(self, n=2):
        return [(mock.Mock(), f"paragraph {i} teh text", {"p_idx": i}) for i in range(n)]

    def _ask(self, eng, batch):
        return eng._ask_proofread_batch_with_split(
            None, "m", "sys", batch, stage_label="t", no_think=True
        )

    def test_response_without_edits_list_is_unverified_not_empty_success(self):
        eng = _StubEngine({"something": 1})
        res = self._ask(eng, self._batch(2))
        self.assertEqual(res, [])
        self.assertEqual(eng._proofread_unverified_paragraphs, 2)
        self.assertEqual(eng._proofread_ok_batches, 0)
        self.assertGreater(eng.calls, 1)  # порция дробилась и перезапрашивалась

    def test_none_response_is_unverified(self):
        eng = _StubEngine(None)
        self._ask(eng, self._batch(1))
        self.assertEqual(eng._proofread_unverified_paragraphs, 1)

    def test_valid_response_counts_ok(self):
        eng = _StubEngine({"edits": [E1]})
        res = self._ask(eng, self._batch(2))
        self.assertEqual(len(res), 1)
        self.assertEqual(eng._proofread_ok_batches, 1)
        self.assertEqual(eng._proofread_unverified_paragraphs, 0)

    def test_empty_edits_list_is_a_checked_batch(self):
        eng = _StubEngine({"edits": []})
        self._ask(eng, self._batch(2))
        self.assertEqual(eng._proofread_ok_batches, 1)
        self.assertEqual(eng._proofread_unverified_paragraphs, 0)


if __name__ == "__main__":
    unittest.main()
