# -*- coding: utf-8 -*-
"""Нативный мост ОС: диалоги выбора, Проводник, буфер обмена.

Единственное место десктопного слоя, которому разрешён pywebview
(импорт ленивый, только при открытом окне). В браузере операциям
моста соответствует фолбэк в frontend/js/api.js (file upload и т.п.).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path


class NativeBridge:
    """Нативные действия поверх окна pywebview (если оно открыто)."""

    def __init__(self, window=None):
        self.window = window

    # -- диалоги ------------------------------------------------------------
    def pick_files(self) -> list[str] | None:
        if self.window is None:
            return None
        import webview

        from app.core.formats.fb2 import ALL_EXTS

        exts = ";".join(f"*{e}" for e in sorted(ALL_EXTS))
        res = self.window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=(
                f"Все книги ({exts})",
                "FictionBook (*.fb2;*.zip)",
                "Все файлы (*.*)",
            ),
        )
        return list(res) if res else None

    def pick_folder(self) -> list[str] | None:
        if self.window is None:
            return None
        import webview

        res = self.window.create_file_dialog(webview.FileDialog.FOLDER)
        return list(res) if res else None

    def pick_library_dir(self) -> list[str] | None:
        if self.window is None:
            return None
        import webview

        res = self.window.create_file_dialog(webview.FileDialog.FOLDER)
        return list(res) if res else None

    # -- буфер обмена ---------------------------------------------------------
    def read_clipboard_text(self) -> dict:
        """Безопасно читает текст из системного буфера обмена (Win32 API / fallback)."""
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                cf_unicodetext = 13
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

                user32.OpenClipboard.argtypes = [wintypes.HWND]
                user32.OpenClipboard.restype = wintypes.BOOL
                user32.CloseClipboard.argtypes = []
                user32.CloseClipboard.restype = wintypes.BOOL
                user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
                user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
                user32.GetClipboardData.argtypes = [wintypes.UINT]
                user32.GetClipboardData.restype = wintypes.HANDLE
                kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalLock.restype = wintypes.LPVOID
                kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
                kernel32.GlobalUnlock.restype = wintypes.BOOL

                opened = False
                for _ in range(5):
                    if user32.OpenClipboard(None):
                        opened = True
                        break
                    time.sleep(0.015)
                if not opened:
                    return {"ok": False, "text": ""}

                try:
                    if not user32.IsClipboardFormatAvailable(cf_unicodetext):
                        return {"ok": False, "text": ""}
                    handle = user32.GetClipboardData(cf_unicodetext)
                    if not handle:
                        return {"ok": False, "text": ""}
                    ptr = kernel32.GlobalLock(handle)
                    if not ptr:
                        return {"ok": False, "text": ""}
                    try:
                        txt = ctypes.wstring_at(ptr)
                        return {"ok": True, "text": txt}
                    finally:
                        kernel32.GlobalUnlock(handle)
                finally:
                    user32.CloseClipboard()
            except Exception:
                return {"ok": False, "text": ""}

        try:
            import tkinter as tk

            r = tk.Tk()
            r.withdraw()
            try:
                txt = r.clipboard_get()
            finally:
                r.destroy()
            return {"ok": True, "text": txt}
        except Exception:
            return {"ok": False, "text": ""}

    # -- Проводник / открытие файлов -----------------------------------------
    @staticmethod
    def open_path_in_explorer(target: Path, *, select_file: bool = True) -> tuple[bool, str]:
        target = Path(target)
        if os.name != "nt":
            folder = target if target.is_dir() else target.parent
            return True, str(folder)
        if select_file and target.is_file():
            subprocess.Popen(["explorer", "/select,", str(target)])
            return True, str(target.parent)
        folder = target if target.is_dir() else target.parent
        os.startfile(str(folder))
        return True, str(folder)

    def open_file(self, target: Path) -> None:
        """Открыть файл программой по умолчанию (Windows)."""
        if os.name == "nt":
            os.startfile(str(Path(target)))
