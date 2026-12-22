# -*- coding: utf-8 -*-
"""Python-часть Android-приложения проверяется на ПК, без эмулятора."""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PY_SRC = REPO / "android" / "app" / "src" / "main" / "python"

for p in (str(REPO), str(REPO / "studio_v2")):
    if p not in sys.path:
        sys.path.insert(0, p)
# В конец: настольный пакет openai не должен подмениться для остальных тестов.
if str(PY_SRC) not in sys.path:
    sys.path.append(str(PY_SRC))
