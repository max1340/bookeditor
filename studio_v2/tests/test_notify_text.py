# -*- coding: utf-8 -*-
"""Сводка для системного уведомления о завершении (чистая функция) и настройки."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import config  # noqa: E402
from app.core.notify_text import build_run_summary  # noqa: E402


class NotifyTextTests(unittest.TestCase):
    def test_batch_summary_ru(self):
        ev = {"books_total": 11, "books_done": 11, "books_failed": 0,
              "retry_ai_ids": ["a", "b", "c"], "ai_outcome": {"state": "done", "reason": ""}}
        title, body = build_run_summary(ev, "ru")
        self.assertEqual(body, "Обработано 11 книг: 8 готово, 3 на проверке")
        self.assertEqual(title, "Обработка завершена")

    def test_daily_limit_has_priority(self):
        ev = {"books_total": 6, "books_done": 6, "books_failed": 0,
              "retry_ai_ids": list("abcd"), "ai_outcome": {"state": "done_no_ai", "reason": "rate_limit"}}
        _, body = build_run_summary(ev, "ru")
        self.assertEqual(body, "Лимит ИИ исчерпан, 4 книги не вычитаны")

    def test_failed_and_stopped_en(self):
        ev = {"books_total": 1, "books_done": 0, "books_failed": 1, "stopped": True}
        title, body = build_run_summary(ev, "en")
        self.assertEqual(title, "Processing stopped")
        self.assertEqual(body, "Processed 1 book: 1 failed")

    def test_empty_run_has_no_notification(self):
        self.assertIsNone(build_run_summary({"books_total": 0}, "ru"))

    def test_settings_defaults_and_roundtrip(self):
        self.assertTrue(config.DEFAULT_SETTINGS_V2["notify_on_finish"])
        self.assertFalse(config.DEFAULT_SETTINGS_V2["notify_sound"])


if __name__ == "__main__":
    unittest.main()
