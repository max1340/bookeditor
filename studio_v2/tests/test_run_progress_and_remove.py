# -*- coding: utf-8 -*-
"""Прогресс книги в работе не берётся из устаревшего чекпоинта; удаление книг во время обработки."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))


class RunningProgressTests(unittest.TestCase):
    def setUp(self):
        import web_ui as wu

        self.WebBridge = wu.WebBridge

    def test_running_item_ignores_stale_checkpoint_pct(self):
        stale = {"pct": 100, "overall_pct": 100}
        item = {"status": "running", "overall_pct": 18.7, "last_pct": 19}
        self.assertEqual(self.WebBridge._unified_item_pct(item, stale), 19)

    def test_running_item_starts_from_zero_not_from_checkpoint(self):
        stale = {"pct": 100}
        item = {"status": "running", "overall_pct": 0.0, "last_pct": 0}
        self.assertEqual(self.WebBridge._unified_item_pct(item, stale), 0)

    def test_stopped_item_still_uses_checkpoint(self):
        ckpt = {"pct": 42}
        item = {"status": "stopped", "overall_pct": 0.0, "last_pct": 0}
        self.assertEqual(self.WebBridge._unified_item_pct(item, ckpt), 42)


class RemoveDuringRunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self._env = mock.patch.dict(os.environ, {"APPDATA": str(self.tmp / "appdata")})
        self._env.start()
        import web_ui as wu

        self.bridge = wu.WebBridge(config_path=self.tmp / "settings.json", library_data_dir=self.tmp / "lib")
        paths = []
        for name in ("one.txt", "two.txt", "three.txt"):
            p = self.tmp / name
            p.write_text("Привет, мир.\n\nВторой абзац.", encoding="utf-8")
            paths.append(str(p))
        res = self.bridge.add_paths(paths)
        self.assertTrue(res["ok"], res)
        self.ids = [it["id"] for it in self.bridge.get_initial_state()["queue"]]
        self.assertEqual(len(self.ids), 3)

    def tearDown(self):
        self.bridge._running = False
        self._env.stop()
        self._tmp.cleanup()

    def _fake_run(self, statuses):
        self.bridge._running = True
        with self.bridge._update_lock:
            self.bridge._run_item_ids = set(self.ids)
        for item_id, status in zip(self.ids, statuses):
            self.bridge._items_by_id[item_id]["status"] = status

    def test_done_item_can_be_removed_while_another_runs(self):
        self._fake_run(["done", "running", "pending"])
        res = self.bridge.remove_item(self.ids[0])
        self.assertTrue(res["ok"], res)
        self.assertNotIn(self.ids[0], [it["id"] for it in res["queue"]])

    def test_running_and_waiting_items_are_protected(self):
        self._fake_run(["done", "running", "pending"])
        for item_id in self.ids[1:]:
            res = self.bridge.remove_item(item_id)
            self.assertFalse(res["ok"], item_id)
        self.assertEqual(len(self.bridge.get_initial_state()["queue"]), 3)

    def test_item_outside_current_run_can_be_removed(self):
        self._fake_run(["running", "pending", "pending"])
        with self.bridge._update_lock:
            self.bridge._run_item_ids = {self.ids[0]}
        res = self.bridge.remove_item(self.ids[2])
        self.assertTrue(res["ok"], res)

    def test_clear_queue_still_blocked_during_run(self):
        self._fake_run(["running", "pending", "pending"])
        self.assertFalse(self.bridge.clear_queue()["ok"])


class FrontendProgressContractTests(unittest.TestCase):
    def _read(self, rel: str) -> str:
        return (STUDIO_DIR / rel).read_text(encoding="utf-8")

    def test_new_book_resets_percent(self):
        progress = self._read("frontend/js/progress.js")
        state = self._read("frontend/js/state.js")
        self.assertNotIn("keepOverallPct", state)
        self.assertIn("export function resetProcTelemetry(keepUsage = false)", state)
        # на старте книги (file_start) целое значение lastPct сбрасывается
        start = progress.index('ev.type === "file_start"')
        end = progress.index('ev.type === "stage"', start)
        self.assertGreaterEqual(progress[start:end].count("state.lastPct = 0;"), 2)


class SettingsDropdownContractTests(unittest.TestCase):
    def test_dropdown_corrects_fixed_origin(self):
        js = (STUDIO_DIR / "frontend/js/settings.js").read_text(encoding="utf-8")
        i = js.index("export function positionSettingsModelDropdown()")
        body = js[i:js.index("export function toggleSettingsModelDropdown", i)]
        self.assertIn("origin.left", body)
        self.assertIn("origin.top", body)


if __name__ == "__main__":
    unittest.main()
