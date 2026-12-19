"""Queue language overrides and library round trips through the HTTP service."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.server import routes
from app.server.state import WebBridge


class BookLanguageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.service = self.open_service()
        src = self.path / "English.fb2"
        src.write_text("""<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
<description><title-info><genre>sf</genre><author><nickname>Author</nickname></author>
<book-title>A Test</book-title><lang>en-US</lang></title-info>
<document-info><author><nickname>test</nickname></author><date>2026-01-01</date><id>id</id>
<version>1.0</version></document-info></description>
<body><section><p>The traveller met Alice at the station.</p></section></body>
</FictionBook>""", encoding="utf-8")
        self.row = self.service.add_paths([str(src)])["queue"][0]
        self.item = self.service._items_by_id[self.row["id"]]

    def open_service(self):
        return WebBridge(config_path=self.path / "cfg.json", library_data_dir=self.path / "lib")

    def choose(self, lang):
        _, data = routes.dispatch(self.service, "POST", f"/api/items/{self.row['id']}/language", {"language": lang})
        return data

    def test_choose_and_reset(self):
        self.assertEqual(self.row["language_profile"], "en")
        self.item["book_proper_nouns"] = ["Alice"]
        self.assertFalse(self.choose("xx")["ok"])
        row = self.choose("ru")["queue"][0]
        self.assertEqual(row["language"], "en-us")
        self.assertEqual(row["language_profile"], "ru")
        self.assertFalse(self.item["book_proper_nouns"])
        self.assertEqual(self.choose("")["queue"][0]["language_profile"], "en")
        self.item["status"] = "running"
        self.assertFalse(self.choose("generic")["ok"])

    def test_persist_in_library(self):
        self.item["status"] = "done"
        self.item["save_target"] = str(self.path / "result.fb2")
        self.choose("ru")
        result = self.service.save_item_edits(self.row["id"], None, "sidecar")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["preview"]["passport"]["language_profile"], "ru")
        self.choose("generic")
        service = self.open_service()
        data = service.open_from_library(self.item["library_id"])
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["preview"]["passport"]["language_override"], "generic")

    def test_probe_without_language(self):
        sample = b"<body><section><p>It was the best of times.</p></section></body>"
        self.assertEqual(WebBridge._probe_fb2_bytes(sample)["language"], "en")

    def test_previous_cards_do_not_leak_across_profiles(self):
        self.item.update(status="stopped", edits=[{"id": "old"}], stats={"language_profile": "en"})
        self.choose("ru")
        self.service._prepare_item_for_run(self.item)
        self.assertEqual(self.item["edits"], [])
