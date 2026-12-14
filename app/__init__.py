# -*- coding: utf-8 -*-
"""Shim пакета ``app`` для импорта от корня репозитория.

Настоящий пакет живёт в ``studio_v2/app/``; здесь только расширение
``__path__``, чтобы ``import app.core...`` работал и из корня.
"""

from __future__ import annotations

from pathlib import Path

_here = Path(__file__).resolve().parent
_real = _here.parent / "studio_v2" / "app"
if _real.is_dir() and str(_real) not in __path__:
    __path__.append(str(_real))
