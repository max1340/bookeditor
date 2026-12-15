# -*- coding: utf-8 -*-
"""Тесты: человеческие ошибки хостов OpenRouter и поле used_ai у готовых книг очереди."""

from __future__ import annotations

import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = STUDIO_DIR.parent
for _p in (str(STUDIO_DIR), str(ROOT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import messages  # noqa: E402
from app.core.providers import catalog as aip_catalog  # noqa: E402
from app.core.providers import openrouter_endpoints as ope  # noqa: E402
from app.server import routes  # noqa: E402
from app.server import state as server_state  # noqa: E402

_TECH_MARKERS = ("Error", "Exception", "Errno", "Traceback", "[Errno", "urlopen", "timed out")


def _assert_human(tc: unittest.TestCase, text: str) -> None:
    for marker in _TECH_MARKERS:
        tc.assertNotIn(marker, text, f"технический маркер {marker!r} в тексте для пользователя: {text!r}")


class OpenRouterEndpointsErrorTests(unittest.TestCase):
    def setUp(self):
        ope.clear_openrouter_endpoints_cache()

    def tearDown(self):
        ope.clear_openrouter_endpoints_cache()

    def _fetch_with_side_effect(self, exc: Exception) -> ope.OpenRouterEndpointsError:
        with mock.patch.object(ope, "_http_get_json", side_effect=exc):
            with self.assertRaises(ope.OpenRouterEndpointsError) as ctx:
                ope.fetch_openrouter_endpoints("deepseek/deepseek-chat", force_refresh=True)
        return ctx.exception

    def test_generic_os_error_has_human_message_and_technical_detail(self):
        err = self._fetch_with_side_effect(OSError("boom: socket reset"))
        self.assertEqual(err.code, "openrouter_unreachable")
        self.assertEqual(err.message, messages.describe("openrouter_unreachable")["message"])
        _assert_human(self, err.message)
        self.assertIn("socket reset", err.detail)
        self.assertEqual(err.status_code, 502)

    def test_url_error_maps_to_unreachable_without_raw_reason(self):
        err = self._fetch_with_side_effect(urllib.error.URLError("name resolution failed"))
        self.assertEqual(err.code, "openrouter_unreachable")
        _assert_human(self, err.message)
        self.assertNotIn("name resolution", err.message)
        self.assertIn("name resolution", err.detail)

    def test_timeout_maps_to_504_with_timeout_code(self):
        err = self._fetch_with_side_effect(TimeoutError("read timed out"))
        self.assertEqual(err.code, "openrouter_timeout")
        self.assertEqual(err.status_code, 504)
        _assert_human(self, err.message)

    def test_unexpected_exception_keeps_class_name_only_in_detail(self):
        err = self._fetch_with_side_effect(ValueError("bad json at pos 3"))
        self.assertEqual(err.code, "openrouter_endpoints_failed")
        self.assertNotIn("ValueError", err.message)
        self.assertNotIn("bad json", err.message)
        self.assertIn("ValueError", err.detail)
        self.assertIn("bad json", err.detail)

    def test_http_auth_error_message_is_human(self):
        exc = aip_catalog.ProviderHTTPError(401, "Unauthorized raw body")
        err = self._fetch_with_side_effect(exc)
        self.assertEqual(err.code, "openrouter_auth")
        self.assertEqual(err.status_code, 502)
        self.assertNotIn("401", err.message)
        self.assertNotIn("Unauthorized", err.message)
        self.assertIn("401", err.detail)

    def test_http_404_maps_to_model_not_found(self):
        exc = aip_catalog.ProviderHTTPError(404, "not found raw")
        err = self._fetch_with_side_effect(exc)
        self.assertEqual(err.code, "openrouter_model_not_found")
        self.assertEqual(err.status_code, 404)
        _assert_human(self, err.message)

    def test_bad_model_id_is_400_with_code(self):
        with self.assertRaises(ope.OpenRouterEndpointsError) as ctx:
            ope.parse_openrouter_model_id("")
        self.assertEqual(ctx.exception.code, "openrouter_bad_model_id")
        self.assertEqual(ctx.exception.status_code, 400)


class OpenRouterEndpointsRouteTests(unittest.TestCase):
    def setUp(self):
        ope.clear_openrouter_endpoints_cache()

    def tearDown(self):
        ope.clear_openrouter_endpoints_cache()

    def _call_route(self, query: dict):
        return routes._openrouter_model_endpoints(None, {}, {}, query)

    def test_route_error_payload_shape(self):
        with mock.patch.object(ope, "_http_get_json", side_effect=OSError("Errno 111 refused")):
            status, body = self._call_route({"model": "deepseek/deepseek-chat", "refresh": "1"})
        self.assertEqual(status, 502)
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "openrouter_unreachable")
        self.assertTrue(body["hint"])
        _assert_human(self, body["message"])
        self.assertNotIn("Errno", body["message"])
        self.assertIn("Errno 111 refused", body["detail"])

    def test_route_missing_model_returns_400_with_code(self):
        status, body = self._call_route({})
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "openrouter_bad_model_id")
        self.assertIn("message", body)
        self.assertIn("detail", body)


class QueueItemUsedAiTests(unittest.TestCase):
    @staticmethod
    def _item(**extra) -> dict:
        base = {
            "id": "item_1",
            "name": "book.fb2",
            "path": "",
            "ext": "FB2",
            "status": "done",
            "status_label": "Готово",
            "stage_detail": "Сохранено",
            "encoding": "utf-8",
            "stats": {},
        }
        base.update(extra)
        return base

    def test_finished_item_with_ai_serializes_used_ai_true(self):
        item = self._item(used_ai=True, stats={"used_ai": True, "ai_provider_id": "openrouter"})
        out = server_state.StudioService._serialize_queue_item(item)
        self.assertIn("used_ai", out)
        self.assertIs(out["used_ai"], True)

    def test_finished_item_without_ai_serializes_used_ai_false(self):
        item = self._item(used_ai=False, stats={"used_ai": False})
        out = server_state.StudioService._serialize_queue_item(item)
        self.assertIn("used_ai", out)
        self.assertIs(out["used_ai"], False)

    def test_item_without_info_serializes_null(self):
        item = self._item(status="pending", status_label="В очереди")
        out = server_state.StudioService._serialize_queue_item(item)
        self.assertIn("used_ai", out)
        self.assertIsNone(out["used_ai"])


if __name__ == "__main__":
    unittest.main()
