"""Проверка авторов через ИИ: разбор ответа, защита от выдумок, фоновая задача сервиса."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core.author_merge import (  # noqa: E402
    ai_chunks,
    ai_suggestions,
    names_conflict,
    parse_ai_groups,
)


class ParseAiGroupsTests(unittest.TestCase):
    NAMES = {1: "Стивен Кинг", 2: "Stephen King", 3: "Николай Грошев", 4: "Наталья Грошев"}

    def test_valid_group(self):
        raw = {"groups": [{"ids": [1, 2], "confidence": 0.9, "reason": "  транслитерация\n имени "}]}
        out = parse_ai_groups(raw, self.NAMES)
        self.assertEqual(out, [{"names": ["Стивен Кинг", "Stephen King"], "confidence": 0.9, "reason": "транслитерация имени"}])

    def test_unknown_ids_and_short_groups_dropped(self):
        raw = {"groups": [
            {"ids": [1, 99], "confidence": 0.9},      # 99 выдуман → остаётся одно имя
            {"ids": [1, 1], "confidence": 0.9},        # дубль
            {"ids": ["x", None], "confidence": 0.9},   # мусор
            {"ids": [1, 2], "confidence": 0.3},        # ниже порога
            {"ids": [1, 2]},                           # нет уверенности
            "строка",
        ]}
        self.assertEqual(parse_ai_groups(raw, self.NAMES), [])

    def test_garbage_response(self):
        for raw in (None, [], {"groups": "нет"}, {"other": 1}):
            self.assertEqual(parse_ai_groups(raw, self.NAMES), [])

    def test_ids_may_be_strings_and_confidence_is_clamped(self):
        out = parse_ai_groups({"groups": [{"ids": ["1", "2"], "confidence": 7}]}, self.NAMES)
        self.assertEqual(out[0]["confidence"], 1.0)


class ConflictTests(unittest.TestCase):
    def test_same_surname_different_first_names_conflict(self):
        self.assertTrue(names_conflict("Николай Грошев", "Наталья Грошев"))

    def test_initials_and_transliteration_do_not_conflict(self):
        self.assertFalse(names_conflict("Николай Грошев", "Грошев Н.Г."))
        self.assertFalse(names_conflict("Стивен Кинг", "Stephen King"))  # разные алфавиты — защита молчит
        self.assertFalse(names_conflict("Николай Грошев", "Грошев Николай"))


class AiSuggestionsTests(unittest.TestCase):
    GROUPS = {"Стивен Кинг": 3, "Stephen King": 1, "Н. Грошев": 1, "Николай Грошев": 2}

    def _ai(self, *names, conf=0.9, reason="потому что"):
        return {"names": list(names), "confidence": conf, "reason": reason}

    def test_target_is_the_name_without_initials_then_more_books(self):
        out = ai_suggestions([self._ai("Н. Грошев", "Николай Грошев"), self._ai("Stephen King", "Стивен Кинг")], self.GROUPS)
        pairs = {(s["source"], s["into"]) for s in out}
        self.assertEqual(pairs, {("Н. Грошев", "Николай Грошев"), ("Stephen King", "Стивен Кинг")})
        self.assertTrue(all(s["reason"] == "потому что" for s in out))

    def test_conflicting_and_dismissed_pairs_are_hidden(self):
        groups = {"Николай Грошев": 2, "Наталья Грошев": 1, "Стивен Кинг": 3, "Stephen King": 1}
        ai = [self._ai("Николай Грошев", "Наталья Грошев"), self._ai("Стивен Кинг", "Stephen King")]
        out = ai_suggestions(ai, groups, dismissed=[["Stephen King", "Стивен Кинг"]])
        self.assertEqual(out, [])

    def test_already_merged_names_disappear(self):
        # «Stephen King» уже объединён со «Стивен Кинг»: в текущих группах его нет
        out = ai_suggestions([self._ai("Stephen King", "Стивен Кинг")], {"Стивен Кинг": 4},
                             aliases={"stephen king": "Стивен Кинг"})
        self.assertEqual(out, [])

    def test_renamed_target_is_followed(self):
        # группа «Грошев Н.Г.» после слияния показывается как «Николай Грошев»
        out = ai_suggestions(
            [self._ai("Грошев Н.Г.", "Николай Грошев", "Роулинг Дж.")],
            {"Николай Грошев": 3, "Джоанн Роулинг": 1},
            aliases={"грошев н г": "Николай Грошев"},
        )
        self.assertEqual(out, [])

    def test_three_names_in_a_group(self):
        groups = {"Дж. Роулинг": 1, "Джоан Роулинг": 2, "Роулинг Джоанн": 1}
        out = ai_suggestions([self._ai("Дж. Роулинг", "Джоан Роулинг", "Роулинг Джоанн")], groups)
        self.assertTrue(out)
        self.assertTrue(all(s["into"] == "Джоан Роулинг" or s["source"] != s["into"] for s in out))


class ChunkTests(unittest.TestCase):
    def test_small_list_is_one_chunk(self):
        self.assertEqual(ai_chunks(["Б", "А"]), [["А", "Б"]])

    def test_needs_two_names(self):
        self.assertEqual(ai_chunks(["Один"]), [])
        self.assertEqual(ai_chunks(["Без автора", "Один"]), [])

    def test_large_list_is_split_with_overlap_and_covers_everything(self):
        names = [f"Автор{i:03d} Фамилия{i:03d}" for i in range(300)]
        chunks = ai_chunks(names, size=100, overlap=10)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(2 <= len(c) <= 100 for c in chunks))
        self.assertEqual(set().union(*map(set, chunks)), set(names))
        self.assertTrue(set(chunks[0]) & set(chunks[1]))

    def test_latin_and_cyrillic_surnames_sort_next_to_each_other(self):
        names = ["Стивен Кинг", "Stephen King"] + [f"Имя Фамилия{chr(1040 + i)}" for i in range(25)]
        chunks = ai_chunks(names, size=10, overlap=3)
        self.assertTrue(any({"Стивен Кинг", "Stephen King"} <= set(c) for c in chunks))


class FakeEngine:
    """Подмена движка: отвечает по номерам, не ходит в сеть."""

    last_items: list[dict] = []
    answer: dict | None = None
    fail = False

    def __init__(self, *a, **kw):
        self._usage_sink = None

    def reset_usage_tracking(self, *a, **kw):
        pass

    def make_client(self, *a, **kw):
        return object()

    def compare_authors(self, client, model, *, items, fast_no_think=True):
        FakeEngine.last_items = items
        if FakeEngine.fail:
            raise RuntimeError("сеть недоступна, ключ sk-secret-12345678")
        return FakeEngine.answer

    def _close_active_http_client(self):
        pass


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp = Path(self._tmp.name).resolve()
        self._env = mock.patch.dict(os.environ, {"APPDATA": str(self.tmp / "appdata")})
        self._env.start()
        import web_ui as wu

        self.bridge = wu.WebBridge(config_path=self.tmp / "settings.json", library_data_dir=self.tmp / "lib")
        for i, (title, author) in enumerate([
            ("Зона дремлет", "Николай Грошев"), ("Новый вектор", "Грошев Н.Г."),
            ("Тёмная башня", "Стивен Кинг"), ("Оно", "Stephen King"), ("Одиночка", "Велес"),
        ]):
            self.bridge._library.upsert_entry({"id": f"b{i}", "title": title, "author": author, "status": "done"})
        FakeEngine.answer = None
        FakeEngine.fail = False
        FakeEngine.last_items = []
        self._eng = mock.patch("app.server.state.bc.FB2RepairEngineV2", FakeEngine)
        self._eng.start()
        self.ai = {"provider_id": "openai", "model": "test-model", "base_url": "http://x", "api_key": "k",
                   "timeout": 5.0, "pricing": {}, "fast_no_think": True}

    def tearDown(self):
        self._eng.stop()
        self._env.stop()
        # Фоновые записи библиотеки могут ещё писать в папку: дожидаемся их, иначе на Windows
        # очистка временной папки иногда падает с «The directory is not empty».
        try:
            self.bridge.flush_background_writes()
        except Exception:
            pass
        self._tmp.cleanup()

    def _run_check(self) -> dict:
        with mock.patch.object(self.bridge, "_meta_ai_settings", return_value=self.ai):
            res = self.bridge.start_author_ai_check()
            self.assertTrue(res["ok"], res)
        for _ in range(100):
            snap = self.bridge.get_author_overview()
            if not snap["author_ai"]["running"]:
                return snap
            time.sleep(0.05)
        self.fail("проверка не завершилась")

    def _ids(self):
        return {it["name"]: it["id"] for it in FakeEngine.last_items}

    def test_not_configured_model_gives_clear_message(self):
        with mock.patch.object(self.bridge, "_meta_ai_settings", return_value=None):
            res = self.bridge.start_author_ai_check()
        self.assertFalse(res["ok"])
        self.assertIn("Настройках ИИ", res["message"])

    def test_needs_two_authors(self):
        for eid in ("b0", "b1", "b2", "b3"):
            self.assertTrue(self.bridge._library.remove_entry(eid))
        with mock.patch.object(self.bridge, "_meta_ai_settings", return_value=self.ai):
            res = self.bridge.start_author_ai_check()
        self.assertFalse(res["ok"])

    def test_found_pairs_come_back_and_book_data_untouched(self):
        # номера заранее неизвестны: отвечаем по именам из последнего запроса
        orig = FakeEngine.compare_authors

        def answer(self_, client, model, *, items, fast_no_think=True):
            ids = {it["name"]: it["id"] for it in items}
            FakeEngine.answer = {"groups": [{"ids": [ids["Стивен Кинг"], ids["Stephen King"]],
                                             "confidence": 0.95, "reason": "тот же автор по-английски"}]}
            return orig(self_, client, model, items=items, fast_no_think=fast_no_think)

        with mock.patch.object(FakeEngine, "compare_authors", answer):
            snap = self._run_check()
        ai = snap["author_ai"]
        self.assertTrue(ai["checked"])
        self.assertEqual(ai["error"], "")
        self.assertEqual([(s["source"], s["into"]) for s in ai["suggestions"]], [("Stephen King", "Стивен Кинг")])
        self.assertEqual(ai["suggestions"][0]["reason"], "тот же автор по-английски")
        # в запросе ушли имена, число книг и названия, но не пути и не id книг
        sent = FakeEngine.last_items
        self.assertTrue(all(set(it) == {"id", "name", "count", "titles"} for it in sent))
        self.assertNotIn("Без автора", {it["name"] for it in sent})
        # ИИ ничего не применил: полка и авторы прежние
        self.assertEqual({e["author"] for e in self.bridge._library.list_entries()},
                         {"Николай Грошев", "Грошев Н.Г.", "Стивен Кинг", "Stephen King", "Велес"})
        self.assertFalse((self.bridge._library.author_aliases.path).exists())

    def test_confirmed_suggestion_disappears_after_merge(self):
        def answer(self_, client, model, *, items, fast_no_think=True):
            ids = {it["name"]: it["id"] for it in items}
            return {"groups": [{"ids": [ids["Стивен Кинг"], ids["Stephen King"]], "confidence": 0.9, "reason": "r"}]}

        with mock.patch.object(FakeEngine, "compare_authors", answer):
            self._run_check()
        res = self.bridge.merge_authors(["Stephen King"], "Стивен Кинг")
        self.assertTrue(res["ok"])
        self.assertEqual(res["author_ai"]["suggestions"], [])
        self.assertTrue(res["author_ai"]["checked"])

    def test_error_is_masked_and_reported(self):
        FakeEngine.fail = True
        snap = self._run_check()
        ai = snap["author_ai"]
        self.assertFalse(ai["checked"])
        self.assertTrue(ai["error"])
        self.assertNotIn("sk-secret-12345678", ai["error"])
        self.assertEqual(ai["suggestions"], [])


class ContractTests(unittest.TestCase):
    def _read(self, rel: str) -> str:
        return (STUDIO_DIR / rel).read_text(encoding="utf-8")

    def test_route_api_and_ui_are_wired(self):
        self.assertIn("/api/library/authors/ai-check", self._read("app/server/routes.py"))
        self.assertIn("service.start_author_ai_check(", self._read("app/server/routes.py"))
        self.assertIn("/api/library/authors/ai-check", self._read("frontend/js/api.js"))
        js = self._read("frontend/js/authors.js")
        self.assertIn("btn-authors-ai", js)
        self.assertIn("start_author_ai_check", js)

    def test_prompt_forbids_guessing_and_uses_ids(self):
        src = self._read("app/core/pipeline/engine.py")
        start = src.index("def compare_authors(")
        body = src[start:start + 3000]
        self.assertIn("НЕ объединяй", body)
        self.assertIn('"ids"', body)


if __name__ == "__main__":
    unittest.main()
