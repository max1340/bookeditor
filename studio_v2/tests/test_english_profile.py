"""Fixture coverage for the English profile independent of provider credentials."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.languages import en


class EnglishProfileTests(unittest.TestCase):
    profile = en.EnglishLanguageProfile()

    def test_typography(self):
        for source, expected in [
            ('"Hi!"', '“Hi!”'), ("'Hi!'", "‘Hi!’"), ("don't", "don’t"),
            ("Alice's dog", "Alice’s dog"), ("Yes--no", "Yes—no"),
            ("Yes - no", "Yes—no"), ("Yes — no", "Yes—no"),
            ("Wait...", "Wait…"), ("I  know , right ?", "I know, right?"),
            ("New\xa0 York", "New York"), ("inter-\nnational", "international"),
            ("well-\nknown", "well-known"), ("self-\ncontrol", "self-control"),
            ("— Hello!", "— Hello!"), ("- Hello!", "- Hello!"),
            ('"Room 42"', '“Room 42”'), ('6\'2"', '6\'2"'), ("10 - 20", "10 - 20"),
            ('<a href="test">...</a>', '<a href="test">...</a>'),
            ('print("a  b")', 'print("a  b")'), ('`x -- y`', '`x -- y`'),
            ("https://x.com/a--b...", "https://x.com/a--b..."), ("3.14 or 1,000", "3.14 or 1,000"),
        ]:
            with self.subTest(source=source):
                self.assertEqual(self.profile.typography_rules(source), expected)
                self.assertEqual(self.profile.typography_rules(expected), expected)

    def test_guard(self):
        for before, after, category, expected in [
            ("teh", "the", "typo", True), ("wrld", "world", "typo", True),
            ("i", "I", "capitalization", True), ("foo ,", "foo,", "spacing", True),
            ("yes", "yes,", "punctuation", True),
            ("42", "43", "typo", False), ("3.14", "314", "typo", False),
            ("1,000", "1000", "spacing", False), ("Alice", "Alicia", "typo", False),
            ("qorld", "world", "typo", False), ("— Wait", "Wait", "spacing", False),
            ("“hello”", "hello", "typography", False), ("cat", "cats", "typo", False),
            ("runs", "run", "typo", False), ("big", "little", "typo", False),
            ("walk", "talk", "typo", False), ("cat", "a cat", "spacing", False),
            ("the cat", "cat", "spacing", False), ("teh", "the", "spacing", False),
            ("hello", "hello!!!!!!", "punctuation", False),
            ("print('teh')", "print('the')", "typo", False),
            ("https://x/teh", "https://x/the", "typo", False),
            ("teh", "the", "invalid", False),
            ("teh end.", "the end?", "typo", False),
            ("wait!", "wait?", "spacing", False),
        ]:
            with self.subTest(before=before, after=after, category=category):
                edit = dict(before=before, after=after, category=category, confidence="high")
                accepted, rejected = self.profile.filter_paragraph_edits(
                    before + " near an enormous stone tower.", [edit], {"qorld"})
                self.assertEqual(bool(accepted), expected)
                self.assertNotEqual(bool(rejected), expected)

    def test_offline(self):
        edits = self.profile.find_offline_confident_edits("He saw alot of the the world,, once , too.", set())
        self.assertEqual([e["after"] for e in edits], ["a lot", "the", ",", ","])
        self.assertEqual(self.profile.find_offline_confident_edits("Hello, , world", set())[0]["after"], ",")
        for text in ["They had had tea.", "The cant of his head.", "https://test/alot", "alot"]:
            self.assertEqual(self.profile.find_offline_confident_edits(text, {"alot"}), [])

    def test_prefilter(self):
        for text in ["the the", "Then i fell.", "End. next", "Mаn", "Hi,,", "Hi.."]:
            self.assertTrue(self.profile.is_suspicious_paragraph(text))
        self.assertFalse(self.profile.is_suspicious_paragraph("A quiet morning."))
        rare = self.profile.rare_oov_words(["teh red stone"], set())
        self.assertIn("teh", rare)
        self.assertTrue(self.profile.is_suspicious_paragraph("an xxyyzz", rare_oov_words={"xxyyzz"}))

    def test_names(self):
        forms, names = self.profile.vocab_terms(
            ["I saw Dr. Jones, Mrs. Smith and Mr. Gray.", "Alice’s cat read Lord of the Rings.",
             "And The King left the king."], ["MyTerm"])
        self.assertEqual(set(names), {"Jones", "Smith", "Gray", "Alice", "Lord of the Rings", "MyTerm"})
        self.assertIn("rings", forms)
        forms, names = self.profile.apply_excluded_auto_terms(forms, names, ["Smith", "MyTerm"], user_terms=["MyTerm"])
        self.assertNotIn("smith", forms)
        self.assertIn("myterm", forms)

    def test_fallback(self):
        morph = en.EnglishMorph()
        self.assertEqual(morph.lemma("running"), "run")
        self.assertEqual(morph.lemma("cities"), "city")
        self.assertEqual(morph.lemma("walked"), "walk")
        with patch.object(en, "_dictionary", return_value=None):
            self.assertFalse(en.EnglishMorph().has_dictionary)
            self.assertEqual(self.profile.join_hyphen("inter", "national"), "international")
            self.assertTrue(en.validate_atomic_edit("teh", dict(before="teh", after="the", category="typo"), set())[0])
            self.assertFalse(en.validate_atomic_edit("word here in a sentence", dict(before="word", after="world", category="typo"), set())[0])

    def test_prompts_and_schema(self):
        for prompt in (self.profile.proofread_system_prompt, self.profile.verify_system_prompt,
                       self.profile.verify_batch_system_prompt, self.profile.arbiter_system_prompt):
            self.assertTrue(prompt().isascii())
            self.assertIn("JSON", prompt())
        schema = self.profile.PROOFREAD_JSON_SCHEMA["properties"]["edits"]["items"]
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(tuple(schema["properties"]["category"]["enum"]), self.profile.PROOFREAD_CATEGORIES)
