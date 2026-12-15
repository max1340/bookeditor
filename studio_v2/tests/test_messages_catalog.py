# -*- coding: utf-8 -*-
"""Каталог пользовательских сообщений и честные состояния UI."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = STUDIO_DIR.parent
for _p in (str(STUDIO_DIR), str(ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import messages  # noqa: E402
from app.server import routes  # noqa: E402
from app.server import state as server_state  # noqa: E402

_RAW_MARKERS = re.compile(r"Traceback|Errno|Exception|\{exc\}|0x[0-9a-f]{4,}", re.I)


class MessagesCatalogTests(unittest.TestCase):
    def test_every_entry_is_human_text(self):
        for code, (text, hint) in messages._CATALOG.items():
            self.assertTrue(text.strip(), code)
            self.assertTrue(text.rstrip().endswith((".", "!", "?")), f"{code}: нет точки в конце")
            self.assertIsNone(_RAW_MARKERS.search(text + hint), code)
            self.assertNotIn("lxml", text + hint, code)

    def test_user_error_keeps_detail_separate(self):
        res = messages.user_error("save_failed", detail="PermissionError: [Errno 13] x")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "save_failed")
        self.assertNotIn("Errno", res["message"])
        self.assertIn("Errno", res["detail"])
        self.assertTrue(res["hint"])

    def test_unknown_code_falls_back_to_internal(self):
        self.assertEqual(messages.describe("no-such-code")["code"], "internal")

    def test_status_labels_are_single_source(self):
        self.assertEqual(messages.status_label("pending"), "В очереди")
        self.assertEqual(messages.status_label("error"), "Ошибка")
        self.assertEqual(messages.status_label("stopped"), "Приостановлено")


class ServerContractTests(unittest.TestCase):
    def test_import_issue_has_human_message_hint_and_detail(self):
        issue = server_state.make_import_issue(
            "rejected", "/x/a.fb2", "a.fb2", "unreadable", "Файл недоступен: [Errno 2] No such file", stage="validate"
        )
        self.assertNotIn("Errno", issue["message"])
        self.assertTrue(issue["hint"])
        self.assertIn("Errno", issue["details"]["detail"])
        self.assertEqual(issue["reason"], "unreadable")

    def test_unsupported_extension_names_the_format(self):
        issue = server_state.make_import_issue(
            "rejected", "", "a.xyz", "unsupported_extension", "x", details={"ext": ".xyz"}
        )
        self.assertIn(".xyz", issue["message"])

    def test_dispatch_exception_hides_class_name(self):
        def boom(service, params, body, query):
            raise RuntimeError("секрет sk-ABCDEF1234567890ABCDEF")

        old = list(routes.ROUTES)
        try:
            routes.ROUTES.append(("GET", re.compile(r"^/api/_boom$"), boom))
            status, payload = routes.dispatch(object(), "GET", "/api/_boom", {}, {})
        finally:
            routes.ROUTES[:] = old
        self.assertEqual(status, 500)
        self.assertNotIn("RuntimeError", payload["message"])
        self.assertEqual(payload["code"], "internal")
        self.assertNotIn("sk-ABCDEF1234567890ABCDEF", payload.get("detail", ""))

    def test_queue_status_labels_use_catalog(self):
        src = (STUDIO_DIR / "app" / "server" / "state.py").read_text(encoding="utf-8")
        self.assertNotIn('"Ожидает"', src)
        self.assertNotIn('"В работе…"', src)


class ImportNotFoundTests(unittest.TestCase):
    def test_missing_file_is_not_found_without_errno_in_message(self):
        import os
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.dict(os.environ, {"APPDATA": str(base / "appdata")}):
                svc = server_state.StudioService(
                    config_path=base / "cfg.json", library_data_dir=base / "lib",
                )
                res = svc.add_paths([str(base / "missing_book.fb2")])
        self.assertTrue(res["ok"])
        self.assertEqual(res["added"], 0)
        self.assertEqual(len(res["rejected_items"]), 1)
        issue = res["rejected_items"][0]
        self.assertEqual(issue["reason"], "not_found")
        self.assertNotIn("Errno", issue["message"])
        self.assertNotIn("WinError", issue["message"])
        self.assertNotIn("missing_book", issue["message"])
        self.assertTrue(issue["hint"])
        self.assertTrue(issue["details"].get("detail"))


class OtaPackageVerificationTests(unittest.TestCase):
    def test_corrupt_package_reports_code_and_verify_step(self):
        import tempfile

        from app.desktop import updater

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current_exe = root / "FB2RepairStudio_v2.exe"
            current_exe.write_bytes(b"MZ" + b"\0" * 62)
            broken = root / "update.zip"
            broken.write_bytes(b"definitely not a zip archive")
            res = updater.apply_windows_update(broken, current_exe=current_exe, pid=1, dry_run=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "update_package_corrupt")
        self.assertEqual(res["failed_step"], "verify")
        self.assertEqual(res["message"], messages.describe("update_package_corrupt")["message"])
        self.assertNotIn("BadZipFile", res["message"])
        self.assertTrue(res.get("detail"))

    def test_verification_failure_maps_checksum_code(self):
        from app.desktop import updater

        exc = updater.UpdateVerificationError("update_checksum_mismatch", "SHA-256 mismatch: abc")
        res = updater._verification_failure(exc)
        self.assertEqual(res["code"], "update_checksum_mismatch")
        self.assertEqual(res["failed_step"], "verify")
        self.assertNotIn("SHA-256", res["message"])
        self.assertIn("SHA-256", res["detail"])

    def test_check_network_error_is_human_text_with_detail(self):
        from unittest import mock

        from app.desktop import updater

        with mock.patch.object(updater, "_http_get_text", side_effect=OSError("getaddrinfo failed")):
            res = updater.check_for_update(
                current_version="2.0.0", api_url="https://example.invalid/x", install_mode="portable",
            )
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "update_check_failed")
        self.assertNotIn("OSError", res["error"])
        self.assertIn("OSError", res["detail"])


class ArchitectureMessagesTests(unittest.TestCase):
    def test_messages_module_imports_no_server_desktop_or_gui(self):
        import ast

        tree = ast.parse((STUDIO_DIR / "app" / "core" / "messages.py").read_text(encoding="utf-8"))
        forbidden = ("app.server", "app.desktop", "webview", "clr", "tkinter", "customtkinter")
        names: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.append(node.module or "")
        for name in names:
            for bad in forbidden:
                self.assertFalse(name == bad or name.startswith(bad + "."), f"messages.py imports {name}")


class FrontendFeedbackTests(unittest.TestCase):
    def test_ui_feedback_cases_with_node(self):
        node = shutil.which("node")
        cases = STUDIO_DIR / "tests" / "ui_feedback_cases.mjs"
        if not node or not cases.is_file():
            self.skipTest("Node.js недоступен")
        proc = subprocess.run(
            [node, str(cases)], cwd=str(ROOT_DIR), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("ui_feedback: ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
