# -*- coding: utf-8 -*-
"""Устаревшее SSE-подключение (окно перезагрузили) не должно забирать события новой страницы."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.server import state as st  # noqa: E402


class _FakeService:
    def __init__(self):
        self.events = [{"type": "run_start"}]
        self.polled = 0

    def poll_events(self):
        self.polled += 1
        out, self.events = self.events, []
        return out


class SseSupersedeTests(unittest.TestCase):
    def _wait(self, svc, **kw):
        cls = getattr(st, "StudioService", None) or st.WebBridge
        return cls.wait_for_events(svc, **kw)

    def test_stale_stream_does_not_consume_events(self):
        svc = _FakeService()
        self.assertEqual(self._wait(svc, timeout=0.2, is_current=lambda: False), [])
        self.assertEqual(svc.polled, 0)
        self.assertEqual(svc.events, [{"type": "run_start"}])

    def test_current_stream_receives_events(self):
        svc = _FakeService()
        self.assertEqual(self._wait(svc, timeout=0.2, is_current=lambda: True), [{"type": "run_start"}])

    def test_handler_supersedes_previous_connection(self):
        src = (Path(__file__).resolve().parents[1] / "app" / "server" / "app.py").read_text(encoding="utf-8")
        self.assertIn("_sse_generation", src)
        self.assertIn("is_current=_is_current", src)


if __name__ == "__main__":
    unittest.main()
