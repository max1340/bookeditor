# -*- coding: utf-8 -*-
"""Тесты десктопного лаунчера: maximized-окно, drop-обработчик и Zone.Identifier."""

from __future__ import annotations

import ast
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

STUDIO_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = STUDIO_DIR.parent
for _p in (str(STUDIO_DIR), str(ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.desktop import launcher


class _FakeEvent:
    def __init__(self):
        self._items = []
        self._ev = threading.Event()

    def __iadd__(self, fn):
        self._items.append(fn)
        return self

    def is_set(self):
        return self._ev.is_set()

    def set(self):
        for fn in list(self._items):
            fn()
        self._ev.set()


class _FakeDocument:
    def __init__(self, dom):
        self._dom = dom
        self.events = SimpleNamespace(drop=_FakeEvent())
        self._dom._elements["document"] = self


class _FakeDOM:
    def __init__(self, window):
        self._elements = {}
        window.events.loaded += self._on_loaded

    def _on_loaded(self):
        self._elements = {}

    @property
    def document(self):
        existing = self._elements.get("document")
        if existing is not None:
            return existing
        return _FakeDocument(self)


class _FakeDOMEventHandler:
    def __init__(self, callback, prevent_default=False, stop_propagation=False, debounce=0):
        self.callback = callback
        self.prevent_default = prevent_default
        self.stop_propagation = stop_propagation
        self.debounce = debounce


def _fake_webview_modules(create_window_return=None):
    dom_mod = SimpleNamespace(DOMEventHandler=_FakeDOMEventHandler)
    wv_mod = MagicMock()
    wv_mod.dom = dom_mod
    if create_window_return is not None:
        wv_mod.create_window.return_value = create_window_return
    return {"webview": wv_mod, "webview.dom": dom_mod}, wv_mod


class DesktopLauncherTests(unittest.TestCase):
    def test_zone_identifier_cleanup_precedes_webview_and_clr_imports(self):
        src_path = STUDIO_DIR / "app" / "desktop" / "launcher.py"
        src = src_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(src_path))

        strip_line = None
        for node in tree.body:
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "_strip_windows_zone_identifier"
            ):
                strip_line = node.lineno
                break
        self.assertIsNotNone(strip_line, "_strip_windows_zone_identifier() должен вызываться на уровне модуля")

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in ("webview", "clr"):
                        self.assertGreater(node.lineno, strip_line)
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                if root in ("webview", "clr"):
                    self.assertGreater(node.lineno, strip_line)

    def test_extract_drop_paths_supports_pywebview_full_path_and_deduplicates(self):
        event = {
            "type": "drop",
            "dataTransfer": {
                "files": [
                    {"name": "book1.fb2", "pywebviewFullPath": r"C:\Books\book1.fb2"},
                    {"name": "book2.fb2.zip", "pywebviewFullPath": r"C:\Books\book2.fb2.zip"},
                    {"name": "dup.fb2", "pywebviewFullPath": r"C:\Books\book1.fb2"},
                    {"name": "empty.fb2"},
                ]
            },
        }
        paths = launcher._extract_drop_paths(event)
        self.assertEqual(paths, [r"C:\Books\book1.fb2", r"C:\Books\book2.fb2.zip"])

    def test_register_loaded_drop_handler_survives_dom_on_loaded_reset_and_reload(self):
        win = SimpleNamespace(events=SimpleNamespace(loaded=_FakeEvent()))
        win.dom = _FakeDOM(win)
        service = MagicMock()
        service.add_paths.return_value = {"ok": True, "added": 1}
        mods, _ = _fake_webview_modules()

        with patch.dict(sys.modules, mods):
            launcher._register_loaded_drop_handler(win, service)

            # Первая загрузка страницы: DOM._on_loaded очищает _elements, затем _bind_document_drop вешает drop.
            win.events.loaded.set()
            doc1 = win.dom._elements.get("document")
            self.assertIsNotNone(doc1, "document должен оставаться в win.dom._elements после DOM._on_loaded")
            self.assertEqual(len(doc1.events.drop._items), 1)

            handler = doc1.events.drop._items[0]
            self.assertTrue(handler.prevent_default)
            self.assertTrue(handler.stop_propagation)

            # Повторный вызов на том же document не дублирует обработчик.
            self.assertTrue(launcher._bind_document_drop(win, service))
            self.assertEqual(len(doc1.events.drop._items), 1)

            # Имитируем реальный drop из Проводника.
            handler.callback(
                {
                    "type": "drop",
                    "dataTransfer": {
                        "files": [{"name": "test.fb2", "pywebviewFullPath": r"D:\Books\test.fb2"}]
                    },
                }
            )
            service.add_paths.assert_called_once_with([r"D:\Books\test.fb2"], source="drop")
            service._push_event.assert_not_called()

            # Повторная загрузка страницы (F5): DOM._on_loaded снова сбрасывает _elements,
            # но _on_dom_loaded заново привязывает drop к новому document.
            win.events.loaded.set()
            doc2 = win.dom._elements.get("document")
            self.assertIsNotNone(doc2)
            self.assertIsNot(doc1, doc2)
            self.assertEqual(len(doc2.events.drop._items), 1)

    def test_drop_handler_pushes_queue_dropped_when_zero_added_with_issues(self):
        service = MagicMock()
        service.add_paths.return_value = {
            "ok": True,
            "added": 0,
            "rejected_items": [{"path": r"C:\Books\bad.txt", "reason": "unsupported"}],
        }
        handle_drop = launcher._make_drop_handler(service)
        handle_drop(
            {
                "type": "drop",
                "dataTransfer": {
                    "files": [{"name": "bad.txt", "pywebviewFullPath": r"C:\Books\bad.txt"}]
                },
            }
        )
        service._push_event.assert_called_once()
        payload = service._push_event.call_args[0][0]
        self.assertEqual(payload["type"], "queue_dropped")
        self.assertEqual(payload["issues"], [{"path": r"C:\Books\bad.txt", "reason": "unsupported"}])

    def test_run_desktop_creates_maximized_window_and_registers_loaded_drop(self):
        fake_window = SimpleNamespace(
            events=SimpleNamespace(
                loaded=_FakeEvent(),
                closing=_FakeEvent(),
                closed=_FakeEvent(),
                shown=_FakeEvent(),
            )
        )
        fake_window.dom = _FakeDOM(fake_window)
        fake_service = MagicMock()
        fake_server = MagicMock()
        fake_server.server_address = ("127.0.0.1", 54321)

        mods, wv_mod = _fake_webview_modules(create_window_return=fake_window)
        with (
            patch.dict(sys.modules, mods),
            patch.object(launcher, "_make_service_and_server", return_value=(fake_service, fake_server)),
            patch.object(launcher, "_attach_update_shutdown"),
            patch.object(launcher, "_serve_in_background"),
            patch.object(launcher, "get_icon_path", return_value=None),
            patch.object(launcher.os, "_exit") as mock_exit,
        ):
            rc = launcher.run_desktop()

            self.assertEqual(rc, 0)
            mock_exit.assert_called_once_with(0)
            wv_mod.create_window.assert_called_once()
            kwargs = wv_mod.create_window.call_args.kwargs
            self.assertTrue(kwargs.get("maximized"), "Окно должно запускаться развёрнутым (maximized=True)")
            self.assertEqual(kwargs.get("width"), 1360)
            self.assertEqual(kwargs.get("height"), 860)
            self.assertEqual(kwargs.get("min_size"), (1040, 680))
            wv_mod.start.assert_called_once()

            # После create_window (до start) на loaded должен быть зарегистрирован drop-биндер.
            fake_window.events.loaded.set()
            self.assertIn("document", fake_window.dom._elements)
            self.assertEqual(len(fake_window.dom._elements["document"].events.drop._items), 1)


if __name__ == "__main__":
    unittest.main()
