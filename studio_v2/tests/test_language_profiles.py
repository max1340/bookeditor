import sys
import unittest
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STUDIO))
from app.core.languages.base import get_language_profile


class LanguageTests(unittest.TestCase):
    def test_russian(self):
        self.assertEqual(get_language_profile("RU").code, "ru")
        self.assertEqual(get_language_profile(text="Русская книга").code, "ru")

    def test_engine_is_profile_independent(self):
        source = (STUDIO / "app/core/pipeline/engine.py").read_text("utf-8")
        self.assertNotIn("languages.ru", source)
        self.assertNotIn("languages import ru", source)

    def test_detection_and_priority(self):
        for code, text, expected in [
            ("en-US", "Несмотря на кириллицу", "en"),
            ("ru_RU", "The text is in English.", "ru"),
            ("de", "The text is in English.", "generic"),
            ("und", "The rain fell all morning.", "en"),
            (None, "Це українська книга", "generic"),
            ("be", "Беларуская кніга", "generic"),
            (None, "Bonjour tout le monde", "generic"),
            (None, "1234...", "generic"),
        ]:
            with self.subTest(code=code, text=text):
                self.assertEqual(get_language_profile(code, text=text).code, expected)

    def test_generic_no_word_changes(self):
        profile = get_language_profile("fr")
        self.assertFalse(profile.allow_proofread)
        self.assertEqual(profile.typography_rules("C'est  bon !"), "C'est bon !")
        accepted, rejected = profile.filter_paragraph_edits(
            "une belle maison", [{"before": "belle", "after": "bille"}], set())
        self.assertFalse(accepted)
        self.assertEqual(len(rejected), 1)

    def test_wrap(self):
        from app.core.pipeline import hard_wrap
        for left, right, expected in [
            ("An inter-", "national conference.", "An international conference."),
            ("A well-", "known figure.", "A well-known figure."),
        ]:
            plan = hard_wrap.plan_hard_wrap([left, right], profile=get_language_profile("en"))
            join = plan.deterministic_decisions[0].join
            self.assertEqual(hard_wrap.merge_texts(left, right, join), expected)

    def test_english_prompts_and_schema(self):
        profile = get_language_profile("en")
        for prompt in [profile.proofread_system_prompt(), profile.verify_system_prompt(),
                       profile.verify_batch_system_prompt(), profile.arbiter_system_prompt()]:
            self.assertNotRegex(prompt, "[а-яА-Я]")
            self.assertIn("reason", prompt)
        item = profile.PROOFREAD_JSON_SCHEMA["properties"]["edits"]["items"]
        self.assertFalse(item["additionalProperties"])
        self.assertEqual(set(item["required"]), set(item["properties"]))
        self.assertEqual(item["properties"]["category"]["enum"], list(profile.PROOFREAD_CATEGORIES))
