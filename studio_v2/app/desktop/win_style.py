# -*- coding: utf-8 -*-
"""Светлая системная рамка окна Windows без жёсткой зависимости от pywebview.

Модуль намеренно не импортирует webview/clr: его можно безопасно вызывать
из десктопного слоя и тестировать на любой платформе. Все WinAPI-вызовы
обёрнуты в try/except, поэтому отсутствие HWND, Windows 10 или ctypes
никогда не приводит к падению приложения.
"""

from __future__ import annotations

import ctypes
import sys
from typing import Any

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY = 19
DWMWA_CAPTION_COLOR = 35
WINDOWS_11_BUILD = 22000

# COLORREF 0x00BBGGRR для светлой шапки приложения #F8F8F9.
CAPTION_COLORREF = 0x00F9F8F8


def _resolve_hwnd(window: Any = None, hwnd: int | None = None) -> int | None:
    """Возвращает HWND из явного аргумента или нативного окна pywebview."""
    if hwnd is not None:
        try:
            value = int(hwnd)
        except (TypeError, ValueError):
            return None
        return value or None
    if window is None:
        return None
    native = getattr(window, "native", None)
    if native is None:
        return None
    handle = getattr(native, "Handle", None)
    if handle is None:
        return None
    try:
        return int(handle) or None
    except (TypeError, ValueError):
        try:
            return int(handle.ToInt64()) or None
        except Exception:
            return None


def _windows_build() -> int:
    """Возвращает build Windows или 0, если определить его нельзя."""
    try:
        return int(sys.getwindowsversion().build)
    except Exception:
        return 0


def _set_dwm_attr(dwmapi: Any, hwnd: int, attribute: int, value: int) -> bool:
    """Безопасно вызывает DwmSetWindowAttribute и сообщает об успехе."""
    try:
        data = ctypes.c_int(int(value))
        result = dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(int(hwnd)),
            ctypes.c_uint(int(attribute)),
            ctypes.byref(data),
            ctypes.sizeof(data),
        )
        return int(result) == 0
    except Exception:
        return False


def apply_light_window_style(window: Any = None, *, hwnd: int | None = None) -> bool:
    """Делает системный заголовок окна светлым на Windows 10/11.

    Возвращает True, если хотя бы один атрибут DWM применён. На не-Windows,
    без HWND или при любой ошибке ctypes возвращает False и не бросает
    исключений.
    """
    if sys.platform != "win32":
        return False
    target = _resolve_hwnd(window, hwnd)
    if not target:
        return False
    try:
        dwmapi = ctypes.windll.dwmapi
    except Exception:
        return False

    applied = _set_dwm_attr(dwmapi, target, DWMWA_USE_IMMERSIVE_DARK_MODE, 0)
    if not applied:
        applied = _set_dwm_attr(dwmapi, target, DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY, 0)
    if _windows_build() >= WINDOWS_11_BUILD:
        _set_dwm_attr(dwmapi, target, DWMWA_CAPTION_COLOR, CAPTION_COLORREF)
    return applied
