# -*- coding: utf-8 -*-
"""Докачка и автоповтор загрузки, установка при закрытии, CHANGELOG и «Что нового»."""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

import updater  # noqa: E402
import web_ui as wu  # noqa: E402
from app.core import changelog  # noqa: E402
from app.core import config as app_meta  # noqa: E402

PAYLOAD = b"0123456789abcdefghij" * 3


def _asset() -> dict:
    return {
        "name": "FB2-Repair-Studio-v9.9.9-win64.zip",
        "browser_download_url": "https://example.invalid/update.zip",
        "size": len(PAYLOAD),
        "sha256_expected": hashlib.sha256(PAYLOAD).hexdigest(),
    }


class _Resp:
    def __init__(self, data: bytes, *, status: int = 200, fail_after: int | None = None):
        self._data = data
        self._pos = 0
        self._fail_after = fail_after
        self.status = status
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, n=-1):
        if self._fail_after is not None and self._pos >= self._fail_after:
            raise ConnectionResetError("обрыв")
        end = min(self._pos + 8, len(self._data))
        if self._fail_after is not None:
            end = min(end, self._fail_after)
        chunk = self._data[self._pos:end]
        self._pos = end
        return chunk


class DownloadResumeTests(unittest.TestCase):
    def test_release_size_takes_priority_over_http_length(self):
        for delta in (-1, 1):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                updater.urllib.request, "urlopen", return_value=_Resp(PAYLOAD)
            ):
                with self.assertRaises(ValueError):
                    updater.download_update_asset(dict(_asset(), size=len(PAYLOAD)+delta), Path(tmp))
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_connection_drop_resumes_with_range_and_verifies_sha(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(dict(req.header_items()))
            if len(calls) == 1:
                return _Resp(PAYLOAD, fail_after=24)
            rng = req.get_header("Range")
            start = int(rng.split("=")[1].rstrip("-"))
            return _Resp(PAYLOAD[start:], status=206)

        phases = []
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(updater.urllib.request, "urlopen", side_effect=fake_urlopen):
            target = updater.download_update_asset(
                _asset(), Path(tmp), on_phase=phases.append, backoff_sec=0,
            )
            self.assertEqual(target.read_bytes(), PAYLOAD)
            self.assertFalse(Path(str(target) + ".part").exists())
        self.assertEqual(len(calls), 2)
        self.assertIn("retrying:2:3", phases)
        self.assertEqual(calls[1].get("Range"), "bytes=24-")

    def test_server_ignoring_range_restarts_from_zero(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(1)
            if len(calls) == 1:
                return _Resp(PAYLOAD, fail_after=16)
            return _Resp(PAYLOAD, status=200)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(updater.urllib.request, "urlopen", side_effect=fake_urlopen):
            target = updater.download_update_asset(_asset(), Path(tmp), backoff_sec=0)
            self.assertEqual(target.read_bytes(), PAYLOAD)

    def test_http_404_is_not_retried(self):
        err = urllib.error.HTTPError("https://x", 404, "nf", {}, None)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(updater.urllib.request, "urlopen", side_effect=err) as op:
            with self.assertRaises(urllib.error.HTTPError):
                updater.download_update_asset(_asset(), Path(tmp), backoff_sec=0)
            self.assertEqual(op.call_count, 1)
            self.assertEqual(list(Path(tmp).glob("*.part")), [])

    def test_exhausted_retries_keep_part_for_manual_resume(self):
        def fake_urlopen(req, timeout=None):
            return _Resp(PAYLOAD, fail_after=8)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(updater.urllib.request, "urlopen", side_effect=fake_urlopen):
            with self.assertRaises(ConnectionResetError):
                updater.download_update_asset(_asset(), Path(tmp), max_attempts=2, backoff_sec=0)
            self.assertTrue(list(Path(tmp).glob("*.part")))

    def test_stable_resume_dir_for_same_tag(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(updater, "get_update_temp_root", return_value=Path(tmp)):
            a = updater.make_temp_update_dir("v9.9.9")
            b = updater.make_temp_update_dir("v9.9.9")
            c = updater.make_temp_update_dir("v9.9.10")
            self.assertEqual(a, b)
            self.assertNotEqual(a, c)

    def test_inno_command_without_relaunch_omits_autostart(self):
        with_relaunch = updater.build_inno_setup_command(Path("Setup.exe"), pid=10)
        without = updater.build_inno_setup_command(Path("Setup.exe"), pid=10, relaunch=False)
        self.assertIn("/AUTOSTART=1", with_relaunch)
        self.assertNotIn("/AUTOSTART=1", without)
        self.assertIn("/WAITPID=10", without)


class ChangelogTests(unittest.TestCase):
    TEXT = (
        "# Журнал\n\n## [Unreleased]\n\n- wip\n\n"
        "## [2.6.2] - 2026-12-15\n\n### Исправлено\n- a\n\n"
        "## [2.6.1] - 2026-12-14\n\n- b\n\n"
        "## [2.5.0] - 2026-12-01\n\n- c\n"
    )

    def test_parse_and_section(self):
        self.assertEqual([s["version"] for s in changelog.parse_sections(self.TEXT)], ["2.6.2", "2.6.1", "2.5.0"])
        self.assertIn("- a", changelog.section_for_version(self.TEXT, "v2.6.2"))
        self.assertEqual(changelog.section_for_version(self.TEXT, "9.0.0"), "")

    def test_notes_between_is_exclusive_of_last_seen(self):
        notes = changelog.notes_between(self.TEXT, "2.5.0", "2.6.2")
        self.assertIn("## v2.6.2", notes)
        self.assertIn("## v2.6.1", notes)
        self.assertNotIn("- c", notes)
        self.assertEqual(changelog.notes_between(self.TEXT, "2.6.2", "2.6.2"), "")

    def test_repo_changelog_has_current_version(self):
        body = changelog.section_for_version(changelog.read_changelog(), app_meta.APP_VERSION)
        self.assertTrue(body, f"В CHANGELOG.md нет секции для текущей версии {app_meta.APP_VERSION}")


class InstallOnExitAndWhatsNewTests(unittest.TestCase):
    def _bridge(self, tmp: str):
        bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
        bridge._window = None
        return bridge

    def test_changed_package_blocked_on_exit_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "apply_windows_update") as apply:
            bridge = self._bridge(tmp)
            pkg = Path(tmp) / "pkg.zip"
            pkg.write_bytes(b"new")
            bridge._verified_update_sha = hashlib.sha256(b"old").hexdigest()
            bridge._update_state.update(ready_to_install=True, downloaded_path=str(pkg))
            bridge.set_install_on_exit(True)
            self.assertEqual(bridge.run_install_on_exit()["code"], "update_checksum_mismatch")
            self.assertTrue(bridge.install_update_and_restart()["started"])
            bridge._update_thread.join(5)
            self.assertEqual(bridge.get_update_state()["phase"], "verification_failed")
            apply.assert_not_called()

    def test_busy_update_does_not_switch_release(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(updater, "check_for_update") as check:
            bridge = self._bridge(tmp)
            bridge._update_state.update(downloading=True, tag_name="v3")
            self.assertEqual(bridge.check_for_updates()["tag_name"], "v3")
            check.assert_not_called()

    def test_install_on_exit_requires_ready_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self._bridge(tmp)
            self.assertFalse(bridge.set_install_on_exit(True)["ok"])
            pkg = Path(tmp) / "pkg.zip"
            pkg.write_bytes(b"zip")
            bridge._verified_update_sha = hashlib.sha256(pkg.read_bytes()).hexdigest()
            bridge._update_state.update(ready_to_install=True, downloaded_path=str(pkg))
            self.assertTrue(bridge.set_install_on_exit(True)["install_on_exit"])
            with mock.patch.object(updater, "apply_windows_update", return_value={"ok": True}) as ap:
                res = bridge.run_install_on_exit()
            self.assertTrue(res["ok"])
            self.assertFalse(ap.call_args.kwargs["relaunch"])

    def test_install_on_exit_skipped_when_not_armed_or_processing(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = self._bridge(tmp)
            pkg = Path(tmp) / "pkg.zip"
            pkg.write_bytes(b"zip")
            bridge._verified_update_sha = hashlib.sha256(pkg.read_bytes()).hexdigest()
            bridge._update_state.update(ready_to_install=True, downloaded_path=str(pkg))
            with mock.patch.object(updater, "apply_windows_update") as ap:
                self.assertTrue(bridge.run_install_on_exit().get("skipped"))
                bridge.set_install_on_exit(True)
                bridge._running = True
                self.assertTrue(bridge.run_install_on_exit().get("skipped"))
                ap.assert_not_called()

    def test_whats_new_first_run_silent_then_shows_after_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"APPDATA": tmp}):
            bridge = self._bridge(tmp)
            first = bridge.get_whats_new()
            self.assertFalse(first["show"])
            bridge._write_last_seen_version("2.5.0")
            with mock.patch.object(changelog, "read_changelog", return_value=ChangelogTests.TEXT), \
                    mock.patch.object(app_meta, "APP_VERSION", "2.6.2"):
                res = bridge.get_whats_new()
                self.assertTrue(res["show"])
                self.assertIn("v2.6.1", res["notes"])
                bridge.ack_whats_new()
                self.assertFalse(bridge.get_whats_new()["show"])


if __name__ == "__main__":
    unittest.main()
