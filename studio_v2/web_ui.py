# -*- coding: utf-8 -*-
"""Точка входа Studio v2: вызывает desktop.launcher.main()."""
from __future__ import annotations
import sys
from pathlib import Path
_here = Path(__file__).resolve().parent
for _p in (str(_here), str(_here.parent)):
    if _p not in sys.path: sys.path.insert(0, _p)
from app.desktop import launcher
from app.desktop.launcher import main
def __getattr__(name):
    if name in {"WebBridge", "StudioService"}:
        from app.server.state import StudioService; return StudioService
    if name == "get_assets_dir": return launcher.get_frontend_dir
    if name in {"MAX_LOG_ENTRIES", "STREAM_COALESCE_INTERVAL_SEC", "COALESCED_EVENT_TYPES", "APP_VERSION", "GITHUB_REPO", "STUDIO_DIR", "ROOT_DIR"}:
        from app.server import state; return getattr(state, name)
    if name in {"_strip_windows_zone_identifier", "_run_smoke_test", "_run_self_test", "get_frontend_dir", "get_icon_path", "run_desktop", "run_web_app", "os", "sys", "json"}: return getattr(launcher, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
if __name__ == "__main__":
    raise SystemExit(main())
