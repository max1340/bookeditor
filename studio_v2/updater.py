# -*- coding: utf-8 -*-
"""Совместимый фасад OTA поверх app.desktop.updater (тот же module-объект)."""

from __future__ import annotations

import sys
from pathlib import Path

_studio = Path(__file__).resolve().parent
for _p in (str(_studio), str(_studio.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.desktop import updater as _target  # noqa: E402

sys.modules[__name__] = _target
