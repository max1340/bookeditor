# -*- coding: utf-8 -*-
"""Архитектурные тесты: изоляция core, контракты форматов/языков, headless-сервер."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = STUDIO_DIR.parent
for _p in (str(STUDIO_DIR), str(ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

FORBIDDEN_IMPORT_ROOTS = {"webview", "clr", "tkinter", "customtkinter"}


def _module_roots(tree: ast.AST) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.module:
                roots.add(node.module.split(".")[0])
            elif node.module:
                roots.add(node.module.split(".")[0])
    return roots


class CoreIsolationTests(unittest.TestCase):
    def test_core_has_no_gui_or_desktop_imports(self):
        core_dir = STUDIO_DIR / "app" / "core"
        self.assertTrue(core_dir.is_dir())
        for path in sorted(core_dir.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            roots = _module_roots(tree)
            bad = roots & FORBIDDEN_IMPORT_ROOTS
            self.assertEqual(bad, set(), f"{path} импортирует GUI: {bad}")
            # Относительные импорты внутри core допустимы; абсолютные app.server/app.desktop — нет.
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    self.assertFalse(
                        node.module.startswith(("app.server", "app.desktop")),
                        f"{path}: запрещённый импорт {node.module}",
                    )
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name.startswith(("app.server", "app.desktop")),
                            f"{path}: запрещённый импорт {alias.name}",
                        )

    def test_metadata_audit_module_is_pure_core(self):
        """Этап 3: metadata_audit.py без сети/HTTP и верхних слоёв; запросы к модели делает движок."""
        path = STUDIO_DIR / "app" / "core" / "metadata_audit.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        roots = _module_roots(tree)
        self.assertEqual(roots & (FORBIDDEN_IMPORT_ROOTS | {"requests", "http", "socket", "httpx", "openai"}), set())
        for node in ast.walk(tree):
            mods = [node.module] if isinstance(node, ast.ImportFrom) and node.module else (
                [a.name for a in node.names] if isinstance(node, ast.Import) else [])
            for m in mods:
                self.assertNotEqual(m, "urllib.request")
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                self.assertFalse(node.module.startswith(("app.server", "app.desktop")))

    def test_core_imports_headless_in_clean_subprocess(self):
        code = (
            "import importlib, pkgutil, sys\n"
            "import app.core\n"
            "mods = [m.name for m in pkgutil.walk_packages(app.core.__path__, prefix='app.core.')]\n"
            "for name in mods:\n"
            "    importlib.import_module(name)\n"
            "bad = [m for m in ('webview', 'clr', 'tkinter', 'customtkinter') if m in sys.modules]\n"
            "assert not bad, bad\n"
            "layered = [m for m in sys.modules if m.startswith('app.server') or m.startswith('app.desktop')]\n"
            "assert not layered, layered\n"
            "print('OK', len(mods))\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(STUDIO_DIR) + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=180,
            env=env,
            cwd=str(ROOT_DIR),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-4000:])
        self.assertIn("OK", proc.stdout)


class ContractTests(unittest.TestCase):
    SAMPLE = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info><book-title>Тестовая книга</book-title>'
        '<author><first-name>Иван</first-name><last-name>Автор</last-name></author>'
        '<lang>ru</lang></title-info></description>'
        '<body><section><title><p>Глава 1</p></title>'
        '<p>Привет мир, это обычный абзац книги.</p></section></body></FictionBook>'
    )

    def test_book_document_is_abstract(self):
        from app.core.formats.base import BookDocument

        with self.assertRaises(TypeError):
            BookDocument()  # type: ignore[abstract]

    def test_fb2_document_contract(self):
        from app.core.formats.base import load_document

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "book.fb2"
            src.write_text(self.SAMPLE, encoding="utf-8")
            doc = load_document(src)
            self.assertEqual(doc.format_id, "fb2")
            meta = doc.metadata()
            self.assertEqual(meta["title"], "Тестовая книга")
            self.assertEqual(meta["lang"], "ru")
            paras = doc.iter_paragraphs()
            self.assertEqual(len(paras), 1)
            self.assertEqual(paras[0].index, 0)
            self.assertEqual(paras[0].chapter, "Глава 1")
            applied = doc.apply_edits(
                [{"p_idx": 0, "span_before": "Привет мир", "span_after": "Здравствуй, мир"}]
            )
            self.assertEqual(applied, 1)
            self.assertTrue(doc.validate().ok)
            out = Path(tmp) / "out.fb2"
            result = doc.save(out)
            self.assertTrue(result.ok)
            self.assertTrue(out.is_file())
            self.assertIn("Здравствуй, мир", out.read_text(encoding="utf-8"))

    def test_russian_language_profile_contract(self):
        from app.core.languages.base import LanguageProfile, get_language_profile
        from app.core.languages.ru import RussianLanguageProfile

        with self.assertRaises(TypeError):
            LanguageProfile()  # type: ignore[abstract]
        prof = get_language_profile("ru")
        self.assertIsInstance(prof, RussianLanguageProfile)
        self.assertEqual(prof.code, "ru")
        self.assertEqual(prof.prompt_language, "ru")
        self.assertEqual(prof.detect("Привет, это русский текст книги."), "ru")
        fixed = prof.typography_rules('Привет  мир , тест - слово')
        self.assertEqual(fixed, "Привет мир, тест — слово")
        self.assertTrue(prof.is_suspicious_paragraph("Он чтото сказал и ушёл."))
        forms, names = prof.vocab_terms(["Велес и Сноркер стояли у окна дома."], user_terms=["Сноркер"])
        self.assertIsInstance(forms, set)
        self.assertIsInstance(names, list)
        self.assertIn("сноркер", forms)
        # Фабрика: неизвестный код откатывается к русской реализации (legacy-поведение).
        self.assertEqual(get_language_profile("en").code, "ru")
        self.assertEqual(get_language_profile(text="Русский текст книги о Велесе.").code, "ru")

    def test_web_ui_is_thin_launcher_entry(self):
        text = (STUDIO_DIR / "web_ui.py").read_text(encoding="utf-8")
        self.assertLessEqual(len(text.splitlines()), 20)
        self.assertIn("desktop.launcher.main", text)


class ServerHeadlessTests(unittest.TestCase):
    def _get(self, url: str, timeout: float = 10.0):
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, resp.headers.get_content_type(), resp.read()

    def _post_json(self, url: str, payload: dict, timeout: float = 10.0):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_headless_server_serves_frontend_and_api(self):
        self.assertNotIn("webview", sys.modules)
        from app.server.app import create_server
        from app.server.state import StudioService

        with tempfile.TemporaryDirectory() as tmp:
            service = StudioService(
                config_path=Path(tmp) / "settings.json",
                library_data_dir=Path(tmp) / "lib",
            )
            server = create_server(service=service, host="127.0.0.1", port=0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_address[1]}"
                status, ctype, body = self._get(base + "/")
                self.assertEqual(status, 200)
                html = body.decode("utf-8")
                self.assertIn("FB2 Repair Studio", html)
                self.assertIn('type="module"', html)
                self.assertIn("js/main.js", html)

                status, ctype, body = self._get(base + "/js/api.js")
                self.assertEqual(status, 200)
                self.assertIn("javascript", ctype)
                self.assertIn("/api/events", body.decode("utf-8"))

                status, _ctype, body = self._get(base + "/css/tokens.css")
                self.assertEqual(status, 200)
                self.assertIn("--bg-app: #F8F8F9", body.decode("utf-8"))

                status, _ctype, body = self._get(base + "/fonts/manrope-cyrillic.woff2")
                self.assertEqual(status, 200)
                self.assertEqual(body[:4], b"wOF2")

                status, _ctype, body = self._get(base + "/api/health")
                self.assertEqual(status, 200)
                self.assertTrue(json.loads(body.decode("utf-8"))["ok"])

                status, _ctype, body = self._get(base + "/api/state")
                self.assertEqual(status, 200)
                state = json.loads(body.decode("utf-8"))
                self.assertIn("settings", state)
                self.assertIn("queue", state)

                saved = self._post_json(base + "/api/settings", {"patch": {"timeout": 150}})
                self.assertEqual(saved["settings"]["timeout"], 150)

                picked = self._post_json(base + "/api/books/pick-files", {})
                self.assertFalse(picked["ok"])
                self.assertTrue(picked["cancelled"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_sse_events_endpoint_streams_service_events(self):
        from app.server.app import create_server
        from app.server.state import StudioService

        with tempfile.TemporaryDirectory() as tmp:
            service = StudioService(
                config_path=Path(tmp) / "settings.json",
                library_data_dir=Path(tmp) / "lib",
            )
            server = create_server(service=service, host="127.0.0.1", port=0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                service._push_event({"type": "log", "message": "sse-probe"})
                url = f"http://127.0.0.1:{server.server_address[1]}/api/events"
                with urllib.request.urlopen(url, timeout=5) as resp:
                    self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
                    deadline_lines = []
                    for _ in range(6):
                        line = resp.readline().decode("utf-8", "ignore")
                        if line.strip():
                            deadline_lines.append(line)
                        if any("sse-probe" in item for item in deadline_lines):
                            break
                    joined = "".join(deadline_lines)
                    self.assertIn("sse-probe", joined)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
