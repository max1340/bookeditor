# -*- coding: utf-8 -*-
"""Совместимый фасад поверх app.core (см. AGENTS.md)."""

from __future__ import annotations

import sys
from pathlib import Path

_studio = Path(__file__).resolve().parent
for _p in (str(_studio), str(_studio.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core.providers.catalog import *
from app.core.providers import catalog as _target
globals().update({k: v for k, v in vars(_target).items() if not k.startswith('__')})
sys.modules[__name__] = _target
