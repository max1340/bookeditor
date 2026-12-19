# -*- coding: utf-8 -*-
"""Тесты OTA-обновлений и быстрых массовых решений (Studio v2)."""

from __future__ import annotations

import hashlib
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parents[1]
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

import proofread_guard as pg  # noqa: E402
import updater  # noqa: E402
import web_ui as wu  # noqa: E402


class OTAUpdaterTests(unittest.TestCase):
    def test_zip_limits_before_read_and_crc_during_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "package.zip"
            dest = Path(tmp) / "extracted"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("book.exe", b"sample-data")
            with mock.patch.object(updater, "_MAX_UNPACKED_BYTES", 5), \
                    mock.patch.object(zipfile.ZipFile, "open", side_effect=AssertionError):
                with self.assertRaises(updater.UpdateVerificationError):
                    updater._extract_update_zip(archive, dest)
            archive.write_bytes(archive.read_bytes().replace(b"sample-data", b"broken-data"))
            with self.assertRaises(zipfile.BadZipFile):
                updater._extract_update_zip(archive, dest)

    def test_semver_compare_handles_v_prefix(self):
        self.assertTrue(updater.is_newer_version("v2.3.0", "2.2.0"))
        self.assertTrue(updater.is_newer_version("2.2.1", "v2.2.0"))
        self.assertFalse(updater.is_newer_version("v2.2.0", "2.2.0"))
        self.assertFalse(updater.is_newer_version("2.1.9", "2.2.0"))
        self.assertTrue(updater.is_newer_version("2.10.0", "2.9.0"))
        self.assertTrue(updater.is_newer_version("v2.4.0", "2.3.1"))
        self.assertFalse(updater.is_newer_version("v2.4.0", "2.4.0"))

    def test_detects_inno_installed_and_portable_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "FB2RepairStudio_v2.4.0.exe"
            exe.write_bytes(b"MZ")
            self.assertEqual(updater.detect_install_mode(exe), "portable")
            (Path(tmp) / "unins000.exe").write_bytes(b"MZ")
            self.assertEqual(updater.detect_install_mode(exe), "installed")

    def test_asset_selection_matches_install_mode(self):
        assets = [
            {"name": "FB2-Repair-Studio-Setup-v2.4.0-win64.exe", "browser_download_url": "https://x/setup.exe"},
            {"name": "FB2-Repair-Studio-v2.4.0-win64.zip", "browser_download_url": "https://x/portable.zip"},
            {"name": "FB2-Repair-Studio-v2.4.0-linux.zip", "browser_download_url": "https://x/linux.zip"},
            {"name": "sha256sums.txt", "browser_download_url": "https://x/sha256sums.txt"},
        ]
        installed = updater.select_windows_asset(assets, mode="installed")
        portable = updater.select_windows_asset(assets, mode="portable")
        self.assertEqual(installed["name"], "FB2-Repair-Studio-Setup-v2.4.0-win64.exe")
        self.assertEqual(portable["name"], "FB2-Repair-Studio-v2.4.0-win64.zip")
        for chosen in (installed, portable):
            self.assertEqual(chosen["sha256_name"], "sha256sums.txt")
            self.assertEqual(chosen["sha256_url"], "https://x/sha256sums.txt")

    @staticmethod
    def _minimal_pe_bytes(machine: int = 0x8664, e_lfanew: int = 0x40) -> bytes:
        buf = bytearray(0x40)
        buf[0:2] = b"MZ"
        struct.pack_into("<I", buf, 0x3C, e_lfanew)
        if e_lfanew == 0x40:
            buf += b"PE\0\0" + struct.pack("<H", machine) + b"\x00" * 2
        return bytes(buf)

    def test_validate_windows_pe64_accepts_valid_and_rejects_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            valid = root / "valid.exe"
            valid.write_bytes(self._minimal_pe_bytes(0x8664))
            updater.validate_windows_pe64(valid)

            pe32 = root / "pe32.exe"
            pe32.write_bytes(self._minimal_pe_bytes(0x014C))
            updater.validate_windows_pe64(pe32)

            empty = root / "empty.exe"
            empty.write_bytes(b"")
            with self.assertRaises(ValueError):
                updater.validate_windows_pe64(empty)

            mz_no_pe = root / "mz-no-pe.exe"
            buf = bytearray(0x40)
            buf[0:2] = b"MZ"
            struct.pack_into("<I", buf, 0x3C, 0x40)
            mz_no_pe.write_bytes(bytes(buf) + b"XXXX" + struct.pack("<H", 0x8664) + b"\x00" * 2)
            with self.assertRaises(ValueError):
                updater.validate_windows_pe64(mz_no_pe)

            garbage = root / "garbage.exe"
            garbage.write_bytes(b"<html>not an executable</html>" * 4)
            with self.assertRaises(ValueError):
                updater.validate_windows_pe64(garbage)

            short = root / "short.exe"
            short.write_bytes(b"MZ")
            with self.assertRaises(ValueError):
                updater.validate_windows_pe64(short)

            bad_lfanew = root / "bad-lfanew.exe"
            bad_lfanew.write_bytes(self._minimal_pe_bytes(0x8664, e_lfanew=0xFFFF0))
            with self.assertRaises(ValueError):
                updater.validate_windows_pe64(bad_lfanew)

            unsupported = root / "arm64.exe"
            unsupported.write_bytes(self._minimal_pe_bytes(0xAA64))
            with self.assertRaises(ValueError):
                updater.validate_windows_pe64(unsupported)

    def test_retry_does_not_pick_executable_from_previous_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stale = root / "unpacked"
            stale.mkdir()
            (stale / "FB2RepairStudio_v2.exe").write_bytes(self._minimal_pe_bytes(0x8664))
            archive = root / "package.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("README.txt", "no executable")
            result = updater.apply_windows_update(
                archive, current_exe=root / "old.exe", pid=4321, dry_run=True
            )
            self.assertFalse(result["ok"])
            self.assertEqual(result["failed_step"], "verify")

    def test_inno_setup_silent_update_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current_exe = root / "FB2RepairStudio_v2.3.1.exe"
            current_exe.write_bytes(b"old")
            (root / "unins000.exe").write_bytes(b"uninstall")
            setup = root / "FB2-Repair-Studio-Setup-v2.4.0-win64.exe"
            setup.write_bytes(self._minimal_pe_bytes(0x8664))
            result = updater.apply_windows_update(
                setup, current_exe=current_exe, pid=4321, dry_run=True
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["installer_mode"], "inno-setup")
            command = result["command"]
            for flag in (
                "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-",
                "/CLOSEAPPLICATIONS", "/AUTOSTART=1", "/WAITPID=4321",
            ):
                self.assertIn(flag, command)
            expected_flags = getattr(updater.subprocess, "DETACHED_PROCESS", 0) | getattr(
                updater.subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
            self.assertEqual(result["creationflags"], expected_flags)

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

    def _fake_urlopen(self, payload: bytes):
        chunks = [payload[i:i + 4] for i in range(0, len(payload), 4)] or [b""]

        class FakeResp:
            headers = {"Content-Length": str(len(payload))}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _n=-1):
                return chunks.pop(0) if chunks else b""

        return mock.patch.object(updater.urllib.request, "urlopen", return_value=FakeResp())

    def test_download_is_atomic_and_requires_matching_sha256(self):
        payload = b"update-payload-123"
        digest = hashlib.sha256(payload).hexdigest()
        asset = {
            "name": "FB2-Repair-Studio-v9.9.9-win64.zip",
            "browser_download_url": "https://example.invalid/update.zip",
            "size": len(payload),
            "sha256_expected": digest,
        }
        with tempfile.TemporaryDirectory() as tmp:
            with self._fake_urlopen(payload):
                target = updater.download_update_asset(asset, Path(tmp))
            self.assertEqual(target.read_bytes(), payload)
            self.assertFalse(Path(str(target) + ".part").exists())

    def test_download_verifies_against_release_manifest(self):
        payload = b"setup-update-payload"
        name = "FB2-Repair-Studio-Setup-v2.4.0-win64.exe"
        digest = hashlib.sha256(payload).hexdigest()
        asset = {
            "name": name,
            "browser_download_url": "https://example.invalid/setup.exe",
            "size": len(payload),
            "sha256_url": "https://example.invalid/sha256sums.txt",
        }
        manifest = f"{digest}  {name}\n"
        with tempfile.TemporaryDirectory() as tmp:
            with self._fake_urlopen(payload), \
                mock.patch.object(updater, "_http_get_text", return_value=(200, manifest)) as get_text:
                target = updater.download_update_asset(asset, Path(tmp))
            self.assertEqual(target.read_bytes(), payload)
            get_text.assert_called_once()
            self.assertLessEqual(get_text.call_args.kwargs.get("timeout", 0), 5.0)

    def test_download_uses_digest_without_network_when_present(self):
        payload = b"update-payload-digest"
        digest = hashlib.sha256(payload).hexdigest()
        asset = {
            "name": "FB2-Repair-Studio-v9.9.9-win64.zip",
            "browser_download_url": "https://example.invalid/update.zip",
            "size": len(payload),
            "sha256_expected": digest,
            "sha256_url": "https://example.invalid/sha256sums.txt",
        }
        with tempfile.TemporaryDirectory() as tmp:
            with self._fake_urlopen(payload), \
                mock.patch.object(
                    updater, "_http_get_text", side_effect=AssertionError("network call")
                ) as get_text:
                t0 = time.perf_counter()
                target = updater.download_update_asset(asset, Path(tmp))
                elapsed = time.perf_counter() - t0
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_bytes(), payload)
            get_text.assert_not_called()
            self.assertLess(elapsed, 0.5)

    def test_download_sha_mismatch_leaves_no_file(self):
        payload = b"update-payload-123"
        asset = {
            "name": "update.zip",
            "browser_download_url": "https://example.invalid/update.zip",
            "size": len(payload),
            "sha256_expected": "0" * 64,
        }
        with tempfile.TemporaryDirectory() as tmp:
            with self._fake_urlopen(payload):
                with self.assertRaises(ValueError):
                    updater.download_update_asset(asset, Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_download_without_checksum_asset_skips_network_and_fails(self):
        payload = b"update-payload-123"
        asset = {
            "name": "update.zip",
            "browser_download_url": "https://example.invalid/update.zip",
            "size": len(payload),
        }
        phases: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            with self._fake_urlopen(payload), \
                mock.patch.object(
                    updater, "_http_get_text", side_effect=AssertionError("network call")
                ) as get_text:
                t0 = time.perf_counter()
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    updater.download_update_asset(asset, Path(tmp), on_phase=phases.append)
                elapsed = time.perf_counter() - t0
            self.assertEqual(list(Path(tmp).iterdir()), [])
            get_text.assert_not_called()
            self.assertIn("preparing", phases)
            self.assertLess(elapsed, 0.5)

    def test_download_manifest_timeout_falls_back_without_retries(self):
        payload = b"setup-update-payload"
        name = "FB2-Repair-Studio-Setup-v2.4.0-win64.exe"
        digest = hashlib.sha256(payload).hexdigest()
        asset = {
            "name": name,
            "browser_download_url": "https://example.invalid/setup.exe",
            "size": len(payload),
            "sha256_url": "https://example.invalid/sha256sums.txt",
            "sha256_expected": digest,
        }
        with tempfile.TemporaryDirectory() as tmp:
            with self._fake_urlopen(payload), \
                mock.patch.object(
                    updater, "_http_get_text", side_effect=TimeoutError("slow")
                ) as get_text:
                t0 = time.perf_counter()
                target = updater.download_update_asset(asset, Path(tmp))
                elapsed = time.perf_counter() - t0
            self.assertEqual(target.read_bytes(), payload)
            get_text.assert_not_called()
            self.assertLess(elapsed, 0.5)

        asset_no_expected = {k: v for k, v in asset.items() if k != "sha256_expected"}
        with tempfile.TemporaryDirectory() as tmp:
            with self._fake_urlopen(payload), \
                mock.patch.object(
                    updater, "_http_get_text", side_effect=TimeoutError("slow")
                ) as get_text:
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    updater.download_update_asset(asset_no_expected, Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertEqual(get_text.call_count, 1)

    def test_download_manifest_hard_timeout_is_bounded(self):
        payload = b"setup-update-payload"
        name = "FB2-Repair-Studio-Setup-v2.4.0-win64.exe"
        digest = hashlib.sha256(payload).hexdigest()
        asset = {
            "name": name,
            "browser_download_url": "https://example.invalid/setup.exe",
            "size": len(payload),
            "sha256_url": "https://example.invalid/sha256sums.txt",
        }
        manifest = f"{digest}  {name}\n"

        def slow_get_text(*_args, **_kwargs):
            time.sleep(2.0)
            return 200, manifest

        with tempfile.TemporaryDirectory() as tmp:
            with self._fake_urlopen(payload), \
                mock.patch.object(updater, "CHECKSUM_FETCH_TIMEOUT_SEC", 0.2), \
                mock.patch.object(updater, "_http_get_text", side_effect=slow_get_text):
                t0 = time.perf_counter()
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    updater.download_update_asset(asset, Path(tmp))
                elapsed = time.perf_counter() - t0
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertLess(elapsed, 1.0)

    def test_download_without_manifest_uses_digest_and_reports_preparing_phase(self):
        payload = b"update-payload-no-manifest"
        digest = hashlib.sha256(payload).hexdigest()
        asset = {
            "name": "FB2-Repair-Studio-v9.9.9-win64.zip",
            "browser_download_url": "https://example.invalid/update.zip",
            "size": len(payload),
            "sha256_expected": digest,
        }
        phases: list[str] = []
        progress: list[int] = []
        with tempfile.TemporaryDirectory() as tmp:
            with self._fake_urlopen(payload):
                target = updater.download_update_asset(
                    asset,
                    Path(tmp),
                    on_progress=lambda _done, _total, pct: progress.append(pct),
                    on_phase=phases.append,
                )
            self.assertTrue(target.is_file())
            self.assertGreater(target.stat().st_size, 0)
            self.assertEqual(target.read_bytes(), payload)
            self.assertFalse(Path(str(target) + ".part").exists())
            self.assertEqual(phases, ["preparing"])
            self.assertEqual(progress[-1], 100)

    def test_download_cancelled_during_verification_leaves_no_files(self):
        payload = b"update-payload-cancel"
        digest = hashlib.sha256(payload).hexdigest()
        name = "FB2-Repair-Studio-Setup-v2.4.0-win64.exe"
        asset = {
            "name": name,
            "browser_download_url": "https://example.invalid/setup.exe",
            "size": len(payload),
            "sha256_url": "https://example.invalid/sha256sums.txt",
        }
        manifest = f"{digest}  {name}\n"
        stop_event = threading.Event()

        def fake_get_text(*_args, **_kwargs):
            stop_event.set()
            return 200, manifest

        phases: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            with self._fake_urlopen(payload), \
                mock.patch.object(updater, "_http_get_text", side_effect=fake_get_text):
                with self.assertRaises(InterruptedError):
                    updater.download_update_asset(
                        asset,
                        Path(tmp),
                        on_phase=phases.append,
                        stop_event=stop_event,
                    )
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertEqual(phases, ["preparing"])

    def _prepare_ready_update(self, tmp: str, *, downloaded: bool = False):
        root = Path(tmp)
        bridge = wu.WebBridge(config_path=root / "cfg.json")
        bridge._window = None
        bridge._update_state["asset"] = {
            "name": "FB2-Repair-Studio-v9.9.9-win64.zip",
            "browser_download_url": "https://example.invalid/update.zip",
            "size": 3,
        }
        bridge._update_state["update_available"] = True
        bridge._update_state["latest_version"] = "9.9.9"
        bridge._update_state["tag_name"] = "v9.9.9"
        bridge._update_state["ready_to_install"] = downloaded
        target = root / "update.zip"
        target.write_bytes(b"zip")
        if downloaded:
            bridge._verified_update_sha = hashlib.sha256(target.read_bytes()).hexdigest()
            bridge._update_state["downloaded_path"] = str(target)
        return bridge, target

    def test_recheck_keeps_verified_file_offline_but_invalidates_replaced_asset(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _ = self._prepare_ready_update(tmp, downloaded=True)
            bridge._update_state.update(phase="ready_to_install", install_on_exit=True)
            with mock.patch.object(updater, "check_for_update", return_value={"ok": False, "error": "offline"}):
                self.assertFalse(bridge.check_for_updates()["ok"])
            self.assertTrue(bridge.get_update_state()["ready_to_install"])
            replacement = dict(bridge._update_state["asset"], id=42)
            with mock.patch.object(updater, "check_for_update", return_value={
                "ok": True, "tag_name": "v9.9.9", "update_available": True, "asset": replacement
            }):
                state = bridge.check_for_updates()
            self.assertFalse(state["ready_to_install"])
            self.assertFalse(state["install_on_exit"])

    def test_bridge_download_stops_at_ready_without_installing(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, downloaded = self._prepare_ready_update(tmp)
            seen = {}

            def fake_download(asset, dest_dir, on_progress=None, on_phase=None, stop_event=None, on_verified=None):
                seen["download"] = dict(asset)
                if on_progress:
                    on_progress(3, 3, 100)
                if on_phase:
                    on_phase("preparing")
                return downloaded

            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "make_temp_update_dir", return_value=Path(tmp)), \
                mock.patch.object(updater, "download_update_asset", side_effect=fake_download), \
                mock.patch.object(updater, "apply_windows_update") as apply_mock:
                res = bridge.download_and_install_update()
                self.assertTrue(res["ok"], res)
                self.assertTrue(res.get("started"))
                bridge._update_thread.join(timeout=5)
                state = bridge.get_update_state()
            self.assertEqual(seen["download"]["name"], "FB2-Repair-Studio-v9.9.9-win64.zip")
            apply_mock.assert_not_called()
            self.assertTrue(state["ready_to_install"])
            self.assertEqual(state["phase"], "ready_to_install")
            self.assertFalse(state["installing"])
            self.assertFalse(state["downloading"])
            self.assertEqual(state["downloaded_path"], str(downloaded))

    def test_bridge_download_phase_machine_downloading_preparing_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, downloaded = self._prepare_ready_update(tmp)
            observed = {}

            def fake_download(asset, dest_dir, on_progress=None, on_phase=None, stop_event=None, on_verified=None):
                if on_progress:
                    on_progress(2, 3, 66)
                if on_phase:
                    on_phase("preparing")
                observed["preparing"] = bridge.get_update_state()
                # Финальный on_progress(100) приходит после проверки SHA-256
                # и не должен откатывать фазу preparing обратно в downloading.
                if on_progress:
                    on_progress(3, 3, 100)
                observed["after_final_progress"] = bridge.get_update_state()
                return downloaded

            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "make_temp_update_dir", return_value=Path(tmp)), \
                mock.patch.object(updater, "download_update_asset", side_effect=fake_download), \
                mock.patch.object(updater, "apply_windows_update") as apply_mock:
                res = bridge.start_update_download()
                self.assertTrue(res["ok"], res)
                bridge._update_thread.join(timeout=5)
                self.assertFalse(bridge._update_thread.is_alive())
                state = bridge.get_update_state()
                events = bridge.poll_events()
            apply_mock.assert_not_called()
            preparing = observed["preparing"]
            self.assertEqual(preparing["phase"], "preparing")
            self.assertTrue(preparing["downloading"])
            self.assertFalse(preparing["ready_to_install"])
            self.assertFalse(preparing["installing"])
            self.assertEqual(observed["after_final_progress"]["phase"], "preparing")
            self.assertEqual(state["phase"], "ready_to_install")
            self.assertTrue(state["ready_to_install"])
            self.assertFalse(state["downloading"])
            self.assertEqual(state["progress_pct"], 100)
            self.assertEqual(state["downloaded_path"], str(downloaded))
            status_phases = [e.get("phase") for e in events if e.get("type") == "update_status"]
            self.assertIn("downloading", status_phases)
            self.assertIn("preparing", status_phases)
            self.assertEqual(status_phases[-1], "ready_to_install")
            # Устаревший update_progress (фаза preparing) не должен прийти после ready_to_install:
            # иначе UI «залипает» на проверке суммы.
            self.assertEqual([e for e in events if e.get("type") == "update_progress"], [])

    def test_bridge_download_retry_then_recovery_returns_to_downloading(self):
        """Обрыв → «повторяем» → данные снова идут: сервер шлёт update_status со сброшенным повтором."""
        with tempfile.TemporaryDirectory() as tmp:
            bridge, downloaded = self._prepare_ready_update(tmp)
            observed = {}

            def fake_download(asset, dest_dir, on_progress=None, on_phase=None, stop_event=None, on_verified=None):
                on_progress(1, 3, 33)
                on_phase("retrying:2:3")
                observed["retrying"] = bridge.get_update_state()
                observed["before_recovery_events"] = bridge.poll_events()
                on_progress(2, 3, 66)
                observed["recovered"] = bridge.get_update_state()
                observed["recovery_events"] = bridge.poll_events()
                on_phase("preparing")
                return downloaded

            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "make_temp_update_dir", return_value=Path(tmp)), \
                mock.patch.object(updater, "download_update_asset", side_effect=fake_download), \
                mock.patch.object(updater, "apply_windows_update"):
                res = bridge.start_update_download()
                self.assertTrue(res["ok"], res)
                bridge._update_thread.join(timeout=5)
            retrying = observed["retrying"]
            self.assertEqual(retrying["phase"], "downloading")
            self.assertEqual(retrying["retry_attempt"], 2)
            self.assertEqual(retrying["speed_bps"], 0)
            recovered = observed["recovered"]
            self.assertEqual(recovered["phase"], "downloading")
            self.assertEqual(recovered["retry_attempt"], 0)
            self.assertEqual(recovered["retry_max"], 0)
            self.assertEqual(recovered["downloaded_bytes"], 2)
            statuses = [e for e in observed["recovery_events"] if e.get("type") == "update_status"]
            self.assertTrue(statuses, "после восстановления должен прийти update_status")
            self.assertEqual(statuses[-1]["retry_attempt"], 0)
            self.assertEqual(statuses[-1]["phase"], "downloading")
            progress = [e for e in observed["recovery_events"] if e.get("type") == "update_progress"]
            for ev in progress:
                self.assertEqual(ev.get("retry_attempt"), 0)

    def test_bridge_download_without_manifest_reaches_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, downloaded = self._prepare_ready_update(tmp)
            seen = {}

            def fake_download(asset, dest_dir, on_progress=None, on_phase=None, stop_event=None, on_verified=None):
                seen["asset"] = dict(asset)
                if on_phase:
                    on_phase("preparing")
                return downloaded

            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "make_temp_update_dir", return_value=Path(tmp)), \
                mock.patch.object(updater, "download_update_asset", side_effect=fake_download), \
                mock.patch.object(updater, "apply_windows_update") as apply_mock:
                res = bridge.start_update_download()
                self.assertTrue(res["ok"], res)
                bridge._update_thread.join(timeout=5)
                self.assertFalse(bridge._update_thread.is_alive())
                state = bridge.get_update_state()
            apply_mock.assert_not_called()
            self.assertNotIn("sha256_url", seen["asset"])
            self.assertNotIn("sha256_expected", seen["asset"])
            self.assertEqual(state["phase"], "ready_to_install")
            self.assertTrue(state["ready_to_install"])
            self.assertFalse(state["downloading"])
            self.assertEqual(state["error"], "")
            self.assertEqual(state["downloaded_path"], str(downloaded))

    def test_bridge_download_worker_exception_sets_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _downloaded = self._prepare_ready_update(tmp)

            def fake_download(asset, dest_dir, on_progress=None, on_phase=None, stop_event=None, on_verified=None):
                if on_phase:
                    on_phase("preparing")
                raise RuntimeError("network exploded")

            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "make_temp_update_dir", return_value=Path(tmp)), \
                mock.patch.object(updater, "download_update_asset", side_effect=fake_download), \
                mock.patch.object(updater, "apply_windows_update") as apply_mock:
                res = bridge.start_update_download()
                self.assertTrue(res["ok"], res)
                bridge._update_thread.join(timeout=5)
                self.assertFalse(bridge._update_thread.is_alive())
                state = bridge.get_update_state()
            apply_mock.assert_not_called()
            self.assertEqual(state["phase"], "error")
            self.assertFalse(state["ready_to_install"])
            self.assertFalse(state["downloading"])
            self.assertFalse(state["installing"])
            self.assertIn("network exploded", state["detail"])
            self.assertNotIn("network exploded", state["error"])
            self.assertEqual(state["code"], "update_download_failed")
            self.assertEqual(state["failed_step"], "download")
            self.assertTrue(state["message"])

    def test_bridge_download_cancelled_during_preparing_not_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, downloaded = self._prepare_ready_update(tmp)

            def fake_download(asset, dest_dir, on_progress=None, on_phase=None, stop_event=None, on_verified=None):
                if on_phase:
                    on_phase("preparing")
                # Мок игнорирует stop_event и возвращает файл — worker обязан сам
                # проверить отмену и не переводить состояние в ready_to_install.
                if stop_event is not None:
                    stop_event.set()
                return downloaded

            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "make_temp_update_dir", return_value=Path(tmp)), \
                mock.patch.object(updater, "download_update_asset", side_effect=fake_download), \
                mock.patch.object(updater, "apply_windows_update") as apply_mock:
                res = bridge.start_update_download()
                self.assertTrue(res["ok"], res)
                bridge._update_thread.join(timeout=5)
                self.assertFalse(bridge._update_thread.is_alive())
                state = bridge.get_update_state()
            apply_mock.assert_not_called()
            self.assertEqual(state["phase"], "cancelled")
            self.assertFalse(state["ready_to_install"])
            self.assertFalse(state["downloading"])
            self.assertEqual(state["downloaded_path"], "")

    def test_bridge_install_requires_explicit_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, downloaded = self._prepare_ready_update(tmp, downloaded=True)
            seen = {}

            def fake_apply(path, **kwargs):
                seen["apply"] = str(path)
                return {"ok": True, "restarting": True, "mode": "onedir"}

            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "apply_windows_update", side_effect=fake_apply):
                before = bridge.get_update_state()
                self.assertTrue(before["ready_to_install"])
                self.assertNotIn("apply", seen)
                res = bridge.install_update_and_restart()
                self.assertTrue(res["ok"], res)
                bridge._update_thread.join(timeout=5)
                state = bridge.get_update_state()
            self.assertEqual(seen["apply"], str(downloaded))
            self.assertTrue(state["installing"])
            self.assertEqual(state["phase"], "installing")
            self.assertFalse(state["ready_to_install"])

    def test_bridge_download_allowed_while_processing(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, downloaded = self._prepare_ready_update(tmp)
            bridge._running = True
            bridge._stop_event = threading.Event()

            def fake_download(asset, dest_dir, on_progress=None, on_phase=None, stop_event=None, on_verified=None):
                if on_phase:
                    on_phase("preparing")
                return downloaded

            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "make_temp_update_dir", return_value=Path(tmp)), \
                mock.patch.object(updater, "download_update_asset", side_effect=fake_download), \
                mock.patch.object(updater, "apply_windows_update") as apply_mock:
                res = bridge.start_update_download()
                self.assertTrue(res["ok"], res)
                bridge._update_thread.join(timeout=5)
                state = bridge.get_update_state()
            apply_mock.assert_not_called()
            self.assertTrue(state["ready_to_install"])
            self.assertTrue(state["processing_active"])

    def test_bridge_install_stops_processing_and_saves_checkpoint_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, downloaded = self._prepare_ready_update(tmp, downloaded=True)
            bridge._running = True
            bridge._stop_event = threading.Event()
            marker = Path(tmp) / "checkpoint.saved"
            seen = {}

            def fake_run():
                bridge._stop_event.wait(timeout=2)
                marker.write_text("saved", encoding="utf-8")
                bridge._running = False

            run_thread = threading.Thread(target=fake_run, daemon=True)
            run_thread.start()

            def fake_apply(path, **kwargs):
                seen["apply"] = str(path)
                seen["checkpoint_saved"] = marker.is_file()
                return {"ok": True, "restarting": True, "mode": "onedir"}

            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "apply_windows_update", side_effect=fake_apply):
                res = bridge.install_update_and_restart()
                self.assertTrue(res["ok"], res)
                self.assertTrue(res["stopping_processing"])
                bridge._update_thread.join(timeout=5)
                run_thread.join(timeout=5)
            self.assertEqual(seen["apply"], str(downloaded))
            self.assertTrue(seen["checkpoint_saved"])

    def test_bridge_install_failure_keeps_ready_and_does_not_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, downloaded = self._prepare_ready_update(tmp, downloaded=True)
            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "apply_windows_update", return_value={"ok": False, "message": "installer failed"}), \
                mock.patch.object(bridge, "_schedule_close_for_update") as close_mock:
                res = bridge.install_update_and_restart()
                self.assertTrue(res["ok"], res)
                bridge._update_thread.join(timeout=5)
                state = bridge.get_update_state()
            close_mock.assert_not_called()
            self.assertFalse(state["ready_to_install"])
            self.assertFalse(state["installing"])
            self.assertIn(state["phase"], ("error", "verification_failed"))
            self.assertIn("installer failed", state["detail"])
            self.assertEqual(state["code"], "update_installer_failed")
            self.assertEqual(state["failed_step"], "install")
            self.assertTrue(state["message"])
            self.assertEqual(state["downloaded_path"], str(downloaded))

    def test_inno_setup_accepts_pe32_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current_exe = root / "FB2RepairStudio_v2.3.1.exe"
            current_exe.write_bytes(b"old")
            (root / "unins000.exe").write_bytes(b"uninstall")
            setup = root / "FB2-Repair-Studio-Setup-v2.4.0-win64.exe"
            setup.write_bytes(self._minimal_pe_bytes(0x014C))
            result = updater.apply_windows_update(
                setup, current_exe=current_exe, pid=4321, dry_run=True
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["installer_mode"], "inno-setup")
            self.assertIn("/WAITPID=4321", result["command"])

    def test_bridge_verifying_with_slow_manifest_fails_fast(self):
        payload = b"setup-update-payload"
        name = "FB2-Repair-Studio-Setup-v2.4.0-win64.exe"
        digest = hashlib.sha256(payload).hexdigest()
        manifest = f"{digest}  {name}\n"

        def slow_get_text(*_args, **_kwargs):
            time.sleep(2.0)
            return 200, manifest

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = wu.WebBridge(config_path=root / "cfg.json")
            bridge._window = None
            bridge._update_state["asset"] = {
                "name": name,
                "browser_download_url": "https://example.invalid/setup.exe",
                "size": len(payload),
                "sha256_url": "https://example.invalid/sha256sums.txt",
            }
            bridge._update_state["update_available"] = True
            bridge._update_state["latest_version"] = "9.9.9"
            bridge._update_state["tag_name"] = "v9.9.9"
            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "make_temp_update_dir", return_value=root), \
                mock.patch.object(updater, "CHECKSUM_FETCH_TIMEOUT_SEC", 0.2), \
                mock.patch.object(updater, "_http_get_text", side_effect=slow_get_text), \
                self._fake_urlopen(payload), \
                mock.patch.object(updater, "apply_windows_update") as apply_mock:
                t0 = time.perf_counter()
                res = bridge.start_update_download()
                self.assertTrue(res["ok"], res)
                bridge._update_thread.join(timeout=5)
                elapsed = time.perf_counter() - t0
                self.assertFalse(bridge._update_thread.is_alive())
                state = bridge.get_update_state()
                events = bridge.poll_events()
            apply_mock.assert_not_called()
            self.assertEqual(state["phase"], "verification_failed")
            self.assertFalse(state["ready_to_install"])
            self.assertEqual(state["code"], "update_checksum_missing")
            self.assertLess(elapsed, 1.5)
            status_phases = [e.get("phase") for e in events if e.get("type") == "update_status"]
            self.assertIn("preparing", status_phases)
            self.assertIn("verification_failed", status_phases)

    def test_bridge_download_pe32_payload_with_matching_sha256_reaches_ready(self):
        payload = self._minimal_pe_bytes(0x014C)
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = wu.WebBridge(config_path=root / "cfg.json")
            bridge._window = None
            bridge._update_state["asset"] = {
                "name": "FB2-Repair-Studio-Setup-v9.9.9-win64.exe",
                "browser_download_url": "https://example.invalid/setup.exe",
                "size": len(payload),
                "sha256_expected": digest,
            }
            bridge._update_state["update_available"] = True
            bridge._update_state["latest_version"] = "9.9.9"
            bridge._update_state["tag_name"] = "v9.9.9"
            with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(updater, "make_temp_update_dir", return_value=root), \
                self._fake_urlopen(payload), \
                mock.patch.object(updater, "apply_windows_update") as apply_mock:
                res = bridge.start_update_download()
                self.assertTrue(res["ok"], res)
                bridge._update_thread.join(timeout=5)
                self.assertFalse(bridge._update_thread.is_alive())
                state = bridge.get_update_state()
            apply_mock.assert_not_called()
            self.assertEqual(state["phase"], "ready_to_install")
            self.assertTrue(state["ready_to_install"])
            self.assertEqual(state["error"], "")
            self.assertTrue(Path(state["downloaded_path"]).is_file())

    def test_background_update_checks_repeat_and_respect_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
            calls = []
            done = threading.Event()

            def fake_check(manual=False, api_url=None):
                calls.append(manual)
                if len(calls) >= 2:
                    done.set()
                return {"ok": True}

            bridge.check_for_updates = fake_check
            bridge._settings["check_updates_on_start"] = True
            stop = bridge.start_background_update_checks(first_delay=0.02, interval=0.05)
            try:
                self.assertTrue(done.wait(5.0), "periodic check must repeat")
            finally:
                stop.set()
            self.assertTrue(all(manual is False for manual in calls))

    def test_background_update_checks_skip_when_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
            calls = []
            bridge.check_for_updates = lambda manual=False, api_url=None: calls.append(manual) or {"ok": True}
            bridge._settings["check_updates_on_start"] = False
            stop = bridge.start_background_update_checks(first_delay=0.05, interval=60)
            time.sleep(0.4)
            stop.set()
            self.assertEqual(calls, [])

    def test_auto_check_exposes_update_and_release_notes_without_installing(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
            release = {
                "ok": True,
                "update_available": True,
                "current_version": "2.3.0",
                "latest_version": "9.9.9",
                "tag_name": "v9.9.9",
                "release_name": "FB2 Repair Studio 9.9.9",
                "release_notes": "- Исправлено окно справки\n- Ускорена загрузка",
                "release_url": "https://github.com/example/repo/releases/tag/v9.9.9",
                "asset": {"name": "FB2-Repair-Studio-v9.9.9-win64.zip", "browser_download_url": "https://example.invalid/update.zip"},
                "install_mode": "portable",
                "message": "Доступна новая версия v9.9.9",
            }
            with mock.patch.object(updater, "check_for_update", return_value=release), \
                mock.patch.object(updater, "apply_windows_update") as apply_mock:
                state = bridge.check_for_updates(manual=False)
            self.assertTrue(state["ok"])
            self.assertTrue(state["update_available"])
            self.assertEqual(state["latest_version"], "9.9.9")
            self.assertIn("Исправлено окно справки", state["release_notes"])
            apply_mock.assert_not_called()
            events = bridge.poll_events()
            status_events = [e for e in events if e.get("type") == "update_status"]
            self.assertTrue(status_events)
            self.assertFalse(status_events[-1]["manual"])
            self.assertEqual(status_events[-1]["release_notes"], state["release_notes"])

    def test_update_ui_contract(self):
        _front = STUDIO_DIR / "frontend"
        app_js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((_front / "js").glob("*.js")))
        html = (_front / "index.html").read_text(encoding="utf-8")
        css = "\n".join(p.read_text(encoding="utf-8") for p in sorted((_front / "css").glob("*.css")))
        notes_js = (_front / "js" / "release_notes.js").read_text(encoding="utf-8")
        updater_js = (_front / "js" / "updater.js").read_text(encoding="utf-8")
        self.assertIn("download_and_install_update", app_js)
        self.assertIn("cancel_update_download", app_js)
        self.assertIn('id="update-message"', html)
        self.assertIn(".update-message", css)
        # Видимый вход в обновление из настроек (фикс «механизма нет»):
        self.assertIn('id="btn-settings-update-action"', html)
        self.assertIn('id="settings-update-message"', html)
        ru_js = (STUDIO_DIR / "frontend" / "js" / "locales" / "ru.js").read_text(encoding="utf-8")
        self.assertIn("openUpdateModal", app_js)
        self.assertIn('t("upd.btnUpdateTo"', app_js)
        self.assertIn("Обновить до v", ru_js)
        self.assertIn("btn-settings-update-action", app_js)
        # Найденное обновление (проверка при запуске, по таймеру и ручная) окно само не открывает:
        # его открывает только кнопка «Обновить».
        self.assertNotIn("autoPromptedTag", updater_js)
        self.assertNotIn("dismissedUpdateTag", updater_js)
        handle_check = updater_js[updater_js.index("export async function handleCheckUpdates"):
                                  updater_js.index("export async function handleUpdatePrimaryAction")]
        self.assertNotIn("openUpdateModal", handle_check)
        handle_event = updater_js[updater_js.index("export function handleUpdateEvent"):
                                  updater_js.index("export async function handleCheckUpdates")]
        self.assertNotIn("openUpdateModal", handle_event)
        self.assertIn("openUpdateModal(trigger, { manual: true })", updater_js)
        self.assertIn("readyPromptedTag", updater_js)
        # Ошибки не оставляют вечное busy-состояние:
        self.assertIn('t("upd.errCheck")', app_js)
        self.assertIn('t("upd.startFail")', app_js)
        self.assertIn("Не удалось проверить обновления", ru_js)
        self.assertIn("Не удалось запустить обновление", ru_js)
        # Новое окно: структурная вёрстка вместо сырого <pre> с Markdown.
        self.assertNotIn('<pre id="update-notes"', html)
        for needle in (
            'id="update-versions"',
            'class="modal-body update-body"',
            'id="update-notes"',
            'id="btn-update-notes-toggle"',
            'id="btn-update-release-page"',
            'id="update-progress-wrap"',
            'id="update-stage-label"',
            'id="update-progress-bytes"',
            'id="update-step-download"',
            'id="update-step-verify"',
            'id="update-step-install"',
            'id="btn-update-cancel-download"',
            'class="update-link-btn update-release-link hidden"',
        ):
            self.assertIn(needle, html)
        self.assertNotIn('class="update-safe"', html)
        ru_js = (STUDIO_DIR / "frontend" / "js" / "locales" / "ru.js").read_text(encoding="utf-8")
        for key, text in (
            ("upd.btnBackground", "Свернуть в фон"),
            ("upd.cancelDownload", "Отменить загрузку"),
            ("upd.btnRestartInstall", "Перезапустить и установить"),
            ("upd.installNow", "Обновить сейчас"),
            ("upd.titleReady", "Обновление готово к установке"),
            ("upd.stoppingConfirm", "Сейчас обрабатывается книга"),
        ):
            self.assertIn(f't("{key}")', updater_js)
            self.assertIn(text, ru_js)
        self.assertIn("ready_to_install", updater_js)
        self.assertIn('import { parseReleaseNotes } from "./release_notes.js"', app_js)
        self.assertIn("parseReleaseNotes", app_js)
        self.assertIn("closeUpdateModal", app_js)
        self.assertIn('t("upd.showAllChanges")', app_js)
        self.assertIn("Показать все изменения", ru_js)
        # Changelog собирается только через DOM API, без innerHTML.
        self.assertNotIn("innerHTML", notes_js)
        self.assertNotIn("innerHTML", updater_js)
        self.assertNotIn("insertAdjacentHTML", updater_js)
        self.assertIn("update-note-list", notes_js + css)
        self.assertIn(".update-notes{", css.replace(" ", ""))
        self.assertIn(".update-notes.is-collapsed", css)
        self.assertIn(".update-progress-fill.is-indeterminate", css)
        self.assertIn("overflow-wrap:anywhere", css.replace(" ", ""))

    @unittest.skipUnless(shutil.which("node"), "Node.js недоступен — OTA-проверка интерфейса пропущена")
    def test_update_frontend_node_cases(self):
        cases = STUDIO_DIR / "tests" / "update_frontend_cases.mjs"
        self.assertTrue(cases.is_file(), cases)
        proc = subprocess.run(
            [shutil.which("node"), str(cases)],
            cwd=str(STUDIO_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("update_frontend: ok", proc.stdout)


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
