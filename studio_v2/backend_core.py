# -*- coding: utf-8 -*-
"""Совместимый фасад: прежний backend_core поверх app.core (см. AGENTS.md)."""

from __future__ import annotations

import sys
from pathlib import Path

_studio = Path(__file__).resolve().parent
for _p in (str(_studio), str(_studio.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import config as _config  # noqa: E402
from app.core.formats import fb2 as _fb2fmt  # noqa: E402
from app.core.languages import ru as _ru  # noqa: E402
from app.core.pipeline import checkpoints as _checkpoints  # noqa: E402
from app.core.pipeline import engine as _engine  # noqa: E402
from app.core.pipeline import eta as _eta  # noqa: E402

for _m in (_config, _eta, _checkpoints, _fb2fmt, _ru, _engine):
    globals().update({k: v for k, v in vars(_m).items() if not k.startswith("__")})
