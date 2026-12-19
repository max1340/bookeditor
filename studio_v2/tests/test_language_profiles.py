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
