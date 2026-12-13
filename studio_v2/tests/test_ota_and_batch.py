# -*- coding: utf-8 -*-
"""Тесты OTA-обновлений и быстрых массовых решений (Studio v2)."""

from __future__ import annotations

import hashlib
import sys
import tempfile
import time
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

import proofread_guard as pg  # noqa: E402
import updater  # noqa: E402
import web_ui as wu  # noqa: E402


class OTAUpdaterTests(unittest.TestCase):
    def test_semver_compare_handles_v_prefix(self):
        self.assertTrue(updater.is_newer_version("v2.3.0", "2.2.0"))
        self.assertTrue(updater.is_newer_version("2.2.1", "v2.2.0"))
        self.assertFalse(updater.is_newer_version("v2.2.0", "2.2.0"))
        self.assertFalse(updater.is_newer_version("2.1.9", "2.2.0"))
        self.assertTrue(updater.is_newer_version("2.10.0", "2.9.0"))

    def test_asset_priority_zip_over_exe_and_skips_other_os(self):
        assets = [
            {"name": "FB2RepairStudio_v2.exe", "browser_download_url": "https://x/a.exe"},
            {"name": "FB2RepairStudio_win_x64.zip", "browser_download_url": "https://x/a.zip"},
            {"name": "FB2RepairStudio_linux.zip", "browser_download_url": "https://x/l.zip"},
            {"name": "sha256sums.txt", "browser_download_url": "https://x/s.txt"},
        ]
        chosen = updater.select_windows_asset(assets)
        self.assertEqual(chosen["name"], "FB2RepairStudio_win_x64.zip")
        self.assertIsNone(updater.select_windows_asset([]))

    def test_sha256_manifest_and_file_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "a.zip"
            f.write_bytes(b"hello")
            digest = hashlib.sha256(b"hello").hexdigest()
            manifest = f"{digest}  a.zip\n{'0' * 64} *b.zip\n"
            self.assertEqual(updater.parse_sha256_manifest(manifest, "a.zip"), digest)
            self.assertTrue(updater.verify_file_sha256(f, digest))
            self.assertFalse(updater.verify_file_sha256(f, "0" * 64))


class FastBatchAcceptTests(unittest.TestCase):
    def _bridge_with_edits(self, n: int):
        tmp = tempfile.TemporaryDirectory()
        bridge = wu.WebBridge(config_path=Path(tmp.name) / "cfg.json")
        edits = [
            {
                "id": f"e{i}", "kind": "punct", "group_key": "punct", "decision": "pending",
                "revertible": False, "p_idx": None, "before": "a", "after": "b",
            }
            for i in range(n)
        ]
        item = {"id": "it1", "edits": edits, "name": "t.fb2"}
        bridge._items_by_id["it1"] = item
        return tmp, bridge, item

    def test_accept_all_and_undo_are_fast(self):
        tmp, bridge, item = self._bridge_with_edits(600)
        self.addCleanup(tmp.cleanup)
        t0 = time.perf_counter()
        res = bridge.accept_all_pending("it1", "all", "")
        dt_ms = (time.perf_counter() - t0) * 1000
        self.assertTrue(res["ok"])
        self.assertLess(dt_ms, 50, f"accept_all_pending took {dt_ms:.1f} ms")
        self.assertEqual(res["counts"]["pending"], 0)
        prev = res["prev_decisions"]
        self.assertEqual(len(prev), 600)

        t0 = time.perf_counter()
        back = bridge.restore_decisions_batch("it1", prev)
        self.assertLess((time.perf_counter() - t0) * 1000, 50)
        self.assertEqual(back["counts"]["pending"], 600)

    def test_accept_category_only_touches_group(self):
        tmp, bridge, item = self._bridge_with_edits(10)
        self.addCleanup(tmp.cleanup)
        for c in item["edits"][:4]:
            c["group_key"] = "typo"
        res = bridge.accept_category("it1", "typo")
        self.assertTrue(res["ok"])
        self.assertEqual(res["counts"]["accepted"], 4)
        self.assertEqual(res["counts"]["pending"], 6)


class ArbiterParseTests(unittest.TestCase):
    def test_parse_arbiter_response_decisions(self):
        raw = {"results": [
            {"id": 0, "decision": "accept"},
            {"id": 1, "decision": "reject", "reason": "стиль"},
            {"id": 2, "decision": "zzz"},
            {"id": 9, "decision": "accept"},
        ]}
        out = pg.parse_arbiter_response(raw, 3)
        self.assertEqual(out[0][0], "accept")
        self.assertEqual(out[1], ("reject", "стиль"))
        self.assertEqual(out[2][0], "review")
        self.assertNotIn(9, out)
        self.assertEqual(pg.parse_arbiter_response("junk", 3), {})


if __name__ == "__main__":
    unittest.main()
