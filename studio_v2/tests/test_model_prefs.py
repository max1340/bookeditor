# -*- coding: utf-8 -*-
"""Этап E2: пользователь сам меняет список рекомендуемых моделей.

Проверяется ключ настроек ``model_prefs`` (санитайзер, слияние, совместимость со
старым settings.json), наложение выбора пользователя на каталог (чистая функция
в core), API сброса и контракт фронтенда (включая паритет JS-зеркала с Python).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

STUDIO_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import config  # noqa: E402
from app.core.config import DEFAULT_SETTINGS_V2, SettingsStoreV2  # noqa: E402
from app.core.providers import catalog as aip  # noqa: E402
from app.core.providers import model_prefs as mp  # noqa: E402

NODE = shutil.which("node")
CASES = TESTS_DIR / "model_prefs_cases.mjs"


def _read(rel: str) -> str:
    return (STUDIO_DIR / rel).read_text(encoding="utf-8")


def _openrouter_catalog() -> list[dict]:
    """Каталог OpenRouter с рекомендованными моделями (как после annotate_recommended)."""
    raw = [
        {"id": "anthropic/claude-haiku-5.5", "input_per_1m": 1.0, "output_per_1m": 5.0},
        {"id": "aaa/first-plain", "input_per_1m": 0.1, "output_per_1m": 0.2},
        {"id": "qwen/qwen4-35b-a3b", "input_per_1m": 0.05, "output_per_1m": 0.1},
        {"id": "deepseek/deepseek-v4.1-flash", "input_per_1m": 0.2, "output_per_1m": 0.8},
        {"id": "zzz/last-plain:free", "input_per_1m": 0.0, "output_per_1m": 0.0},
        {"id": "meta/muse-ember-1.1", "input_per_1m": 2.0, "output_per_1m": 8.0},
    ]
    return aip.annotate_recommended(aip.sanitize_models_cache(raw), "openrouter")


def _ids(rows: list[dict]) -> list[str]:
    return [r["id"] for r in rows]


class ModelPrefsSanitizerTests(unittest.TestCase):
    def test_default_is_empty_dict(self):
        self.assertEqual(DEFAULT_SETTINGS_V2["model_prefs"], {})
        self.assertEqual(SettingsStoreV2(None).load()["model_prefs"], {})

    def test_junk_types_are_dropped(self):
        for junk in (None, "openrouter", 5, 1.5, True, ["openrouter"], ("x",)):
            self.assertEqual(mp.sanitize_model_prefs(junk), {}, repr(junk))
        raw = {
            "openrouter": {"pinned": ["a/b", 5, None, {"id": "x"}, ["c"], "", "   ", True], "hidden": "a/c"},
            "google": "pinned",
            "local": ["x"],
            "custom": None,
            7: {"pinned": ["z"]},
        }
        self.assertEqual(mp.sanitize_model_prefs(raw), {"openrouter": {"pinned": ["a/b"], "hidden": []}})

    def test_unknown_provider_and_case(self):
        raw = {" OpenRouter ": {"pinned": ["m1"]}, "unknown": {"pinned": ["m2"]}}
        self.assertEqual(mp.sanitize_model_prefs(raw), {"openrouter": {"pinned": ["m1"], "hidden": []}})

    def test_empty_entries_are_omitted(self):
        self.assertEqual(mp.sanitize_model_prefs({"openrouter": {"pinned": [], "hidden": []}}), {})
        self.assertEqual(mp.sanitize_model_prefs({"openrouter": {}}), {})

    def test_strip_dedupe_keep_order(self):
        got = mp.sanitize_provider_prefs({"pinned": [" b ", "a", "b", "a", "c"], "hidden": ["x", " x", "y"]})
        self.assertEqual(got, {"pinned": ["b", "a", "c"], "hidden": ["x", "y"]})

    def test_limits(self):
        ok_id = "m" * mp.MAX_MODEL_ID_LEN
        long_id = "m" * (mp.MAX_MODEL_ID_LEN + 1)
        got = mp.sanitize_provider_prefs({"pinned": [long_id, ok_id]})
        self.assertEqual(got["pinned"], [ok_id], "id длиннее 200 отбрасывается, не обрезается")
        many = [f"vendor/m{i}" for i in range(250)]
        got = mp.sanitize_provider_prefs({"pinned": many, "hidden": many})
        self.assertEqual(len(got["pinned"]), mp.MAX_IDS_PER_PROVIDER)
        self.assertEqual(got["pinned"], many[:100])
        self.assertEqual(len(got["hidden"]), mp.MAX_IDS_PER_PROVIDER)
        self.assertEqual(got["hidden"], many[100:200], "hidden без пересечения с pinned, тоже не более 100")

    def test_pinned_wins_over_hidden(self):
        got = mp.sanitize_provider_prefs({"pinned": ["a", "b"], "hidden": ["b", "c", "a"]})
        self.assertEqual(got, {"pinned": ["a", "b"], "hidden": ["c"]})
        self.assertFalse(set(got["pinned"]) & set(got["hidden"]))


class ModelPrefsStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.path = self.tmp / "settings.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _old_settings_payload(self) -> dict:
        """settings.json версии 2.7.0 (без model_prefs) с непустыми настройками."""
        return {
            "active_provider": "openrouter",
            "providers": {
                "openrouter": {
                    "base_url": "https://openrouter.ai/api/v1",
                    "api_key": "sk-or-v1-test",
                    "model": "qwen/qwen4-35b-a3b",
                    "models_cache": [{"id": "qwen/qwen4-35b-a3b", "input_per_1m": 0.05, "output_per_1m": 0.1}],
                },
            },
            "model": "qwen/qwen4-35b-a3b",
            "timeout": 200,
            "batch_size": 7,
            "custom_dictionary": ["Аномалкс"],
            "library_view": "grid",
            "metadata_write_to_file": True,
            "settings_version": 2,
        }

    def test_old_settings_without_key_load_without_losses(self):
        old = self._old_settings_payload()
        self.path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        before = self.path.read_bytes()
        loaded = SettingsStoreV2(self.path).load()
        self.assertEqual(loaded["model_prefs"], {})
        self.assertEqual(self.path.read_bytes(), before, "загрузка v2 без ключа не переписывает файл")
        for key in ("active_provider", "model", "timeout", "batch_size", "custom_dictionary",
                    "library_view", "metadata_write_to_file", "settings_version"):
            self.assertEqual(loaded[key], old[key], key)
        self.assertEqual(loaded["providers"]["openrouter"]["api_key"], "sk-or-v1-test")
        # Результат совпадает с прежним санитайзером, кроме нового ключа
        without = dict(loaded)
        without.pop("model_prefs")
        self.assertEqual(set(without), set(DEFAULT_SETTINGS_V2) - {"model_prefs"})

    def test_v1_settings_migrate_and_get_default(self):
        self.path.write_text(json.dumps({"base_url": "http://127.0.0.1:1234/v1", "batch_size": 25}), encoding="utf-8")
        loaded = SettingsStoreV2(self.path).load()
        self.assertEqual(loaded["model_prefs"], {})
        self.assertEqual(loaded["batch_size"], 0, "прежняя миграция v1 -> v2 не сломана")
        on_disk = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["model_prefs"], {})
        self.assertEqual(on_disk["settings_version"], config.CURRENT_SETTINGS_VERSION)

    def test_garbage_in_file_is_sanitized(self):
        payload = self._old_settings_payload()
        payload["model_prefs"] = {"openrouter": {"pinned": ["a", 1, "a"], "hidden": ["a", "b"]}, "zzz": {"pinned": ["q"]}}
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = SettingsStoreV2(self.path).load()
        self.assertEqual(loaded["model_prefs"], {"openrouter": {"pinned": ["a"], "hidden": ["b"]}})
        payload["model_prefs"] = "broken"
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        self.assertEqual(SettingsStoreV2(self.path).load()["model_prefs"], {})
        self.assertEqual(SettingsStoreV2(self.path).load()["timeout"], 200, "мусор в model_prefs не ломает остальное")

    def test_save_merges_per_provider_and_persists(self):
        store = SettingsStoreV2(self.path)
        store.load()
        s = store.save({"model_prefs": {"openrouter": {"pinned": ["a/b"], "hidden": ["c/d"]}}})
        self.assertEqual(s["model_prefs"], {"openrouter": {"pinned": ["a/b"], "hidden": ["c/d"]}})
        s = store.save({"model_prefs": {"google": {"pinned": ["gemini-x"]}}})
        self.assertEqual(set(s["model_prefs"]), {"openrouter", "google"}, "другие провайдеры не теряются")
        s = store.save({"timeout": 99})
        self.assertIn("openrouter", s["model_prefs"], "сохранение других полей не трогает model_prefs")
        s = store.save({"model_prefs": {"openrouter": {"pinned": ["x/y"]}}})
        self.assertEqual(s["model_prefs"]["openrouter"], {"pinned": ["x/y"], "hidden": []}, "запись провайдера заменяется")
        s = store.save({"model_prefs": {"openrouter": None}})
        self.assertEqual(s["model_prefs"], {"google": {"pinned": ["gemini-x"], "hidden": []}}, "None сбрасывает провайдера")
        s = store.save({"model_prefs": "junk"})
        self.assertEqual(s["model_prefs"], {"google": {"pinned": ["gemini-x"], "hidden": []}}, "мусорный патч игнорируется")
        reloaded = SettingsStoreV2(self.path).load()
        self.assertEqual(reloaded["model_prefs"], s["model_prefs"])
        self.assertEqual(reloaded["timeout"], 99)


class ModelPrefsOverlayTests(unittest.TestCase):
    def test_empty_prefs_identical_to_previous_layout(self):
        items = _openrouter_catalog()
        groups = mp.apply_model_prefs(items, {})
        rec_old = sorted([m for m in items if m.get("rec_key")], key=lambda m: m.get("rec_order") or 0)
        rest_old = [m for m in items if not m.get("rec_key")]
        self.assertEqual(groups["pinned"], [])
        self.assertEqual(_ids(groups["recommended"]), _ids(rec_old))
        self.assertEqual(_ids(groups["all"]), _ids(rest_old))
        self.assertEqual(groups["recommended"], rec_old, "строки не получают лишних полей")
        self.assertEqual(groups["all"], rest_old)
        # Другие провайдеры без рекомендаций: всё в «Все модели» в исходном порядке
        plain = aip.sanitize_models_cache(["m1", "m2"], is_local=True)
        g2 = mp.apply_model_prefs(plain, None, is_local=True)
        self.assertEqual((g2["pinned"], g2["recommended"], _ids(g2["all"])), ([], [], ["m1", "m2"]))

    def test_pinned_hidden_and_custom(self):
        items = _openrouter_catalog()
        prefs = {
            "pinned": ["vendor/my-model", "aaa/first-plain", "meta/muse-ember-1.1"],
            "hidden": ["qwen/qwen4-35b-a3b"],
        }
        g = mp.apply_model_prefs(items, prefs)
        self.assertEqual(_ids(g["pinned"]), prefs["pinned"], "порядок закрепления")
        custom = g["pinned"][0]
        self.assertTrue(custom["custom"])
        self.assertTrue(custom["pinned"])
        self.assertIsNone(custom["input_per_1m"])
        self.assertFalse(g["pinned"][1].get("custom"))
        self.assertEqual(g["pinned"][2]["rec_key"], "quality", "закреплённая рекомендованная сохраняет метку")
        self.assertEqual(_ids(g["recommended"]), ["deepseek/deepseek-v4.1-flash", "anthropic/claude-haiku-5.5"])
        self.assertIn("qwen/qwen4-35b-a3b", _ids(g["all"]), "скрытая остаётся в «Все модели»")
        hidden_row = next(r for r in g["all"] if r["id"] == "qwen/qwen4-35b-a3b")
        self.assertTrue(hidden_row["rec_hidden"])
        # Каждая модель ровно в одной группе
        flat = _ids(g["pinned"]) + _ids(g["recommended"]) + _ids(g["all"])
        self.assertEqual(len(flat), len(set(flat)))
        self.assertEqual(set(flat), {m["id"] for m in items} | {"vendor/my-model"})
        # Исходный каталог не мутируется
        self.assertFalse(any(m.get("pinned") or m.get("rec_hidden") for m in items))

    def test_custom_local_model_is_free(self):
        g = mp.apply_model_prefs([], {"pinned": ["my-gguf"]}, is_local=True)
        self.assertEqual(g["pinned"][0]["input_per_1m"], 0.0)
        self.assertTrue(g["pinned"][0]["is_local"])

    def test_query_mode_flat(self):
        items = _openrouter_catalog()
        prefs = {"pinned": ["vendor/my-qwen", "qwen/qwen4-35b-a3b"], "hidden": []}
        g = mp.apply_model_prefs(items, prefs, query="QWEN")
        self.assertEqual(g["pinned"], [])
        self.assertEqual(g["recommended"], [])
        self.assertEqual(_ids(g["all"]), ["vendor/my-qwen", "qwen/qwen4-35b-a3b"])
        self.assertTrue(g["all"][1]["pinned"])

    def test_hidden_non_recommended_is_ignored(self):
        items = _openrouter_catalog()
        g = mp.apply_model_prefs(items, {"hidden": ["aaa/first-plain", "missing/model"]})
        row = next(r for r in g["all"] if r["id"] == "aaa/first-plain")
        self.assertNotIn("rec_hidden", row)
        self.assertNotIn("missing/model", _ids(g["all"]))


class ModelPrefsServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {"APPDATA": str(self.tmp / "appdata")})
        self._env.start()
        import web_ui as wu

        self.bridge = wu.WebBridge(config_path=self.tmp / "settings.json", library_data_dir=self.tmp / "lib")

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_initial_state_and_save(self):
        self.assertEqual(self.bridge.get_initial_state()["settings"]["model_prefs"], {})
        res = self.bridge.save_settings({"model_prefs": {"openrouter": {"pinned": ["a/b", "a/b", 3]}}})
        self.assertTrue(res["ok"])
        self.assertEqual(res["settings"]["model_prefs"], {"openrouter": {"pinned": ["a/b"], "hidden": []}})
        self.assertEqual(self.bridge.get_initial_state()["settings"]["model_prefs"]["openrouter"]["pinned"], ["a/b"])

    def test_reset_one_and_all(self):
        self.bridge.save_settings({"model_prefs": {
            "openrouter": {"pinned": ["a/b"]},
            "google": {"hidden": ["g1"]},
        }})
        res = self.bridge.reset_model_prefs("openrouter")
        self.assertTrue(res["ok"])
        self.assertEqual(res["provider_id"], "openrouter")
        self.assertEqual(res["model_prefs"], {"google": {"pinned": [], "hidden": ["g1"]}})
        res = self.bridge.reset_model_prefs()
        self.assertTrue(res["ok"])
        self.assertEqual(res["settings"]["model_prefs"], {})
        bad = self.bridge.reset_model_prefs("nope")
        self.assertFalse(bad["ok"])
        on_disk = json.loads((self.tmp / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["model_prefs"], {})

    def test_reset_does_not_touch_other_settings(self):
        self.bridge.save_settings({"timeout": 77, "model_prefs": {"openrouter": {"pinned": ["a/b"]}}})
        res = self.bridge.reset_model_prefs("openrouter")
        self.assertEqual(res["settings"]["timeout"], 77)

    def test_http_routes(self):
        from app.server import routes

        status, body = routes.dispatch(self.bridge, "POST", "/api/settings", {"patch": {"model_prefs": {"local": {"pinned": ["m"]}}}})
        self.assertEqual(status, 200)
        self.assertEqual(body["settings"]["model_prefs"], {"local": {"pinned": ["m"], "hidden": []}})
        status, body = routes.dispatch(self.bridge, "POST", "/api/settings/model-prefs/reset", {"provider_id": "local"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["model_prefs"], {})
        status, body = routes.dispatch(self.bridge, "POST", "/api/settings/model-prefs/reset", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])


class ModelPrefsFrontendContractTests(unittest.TestCase):
    def test_markers(self):
        settings_js = _read("frontend/js/settings.js")
        api_js = _read("frontend/js/api.js")
        routes_py = _read("app/server/routes.py")
        icons_js = _read("frontend/js/icons.js")
        prefs_js = _read("frontend/js/model_prefs.js")
        css = _read("frontend/css/library-settings.css")
        self.assertIn('reset_model_prefs: (provider_id) => post("/api/settings/model-prefs/reset"', api_js)
        self.assertIn('@route("POST", r"/api/settings/model-prefs/reset")', routes_py)
        self.assertIn("service.reset_model_prefs(", routes_py)
        self.assertIn("star:", icons_js)
        self.assertIn('"eye-off":', icons_js)
        for marker in (
            'from "./model_prefs.js"',
            "applyModelPrefs(items, prefs, query",
            'buildModelSectionHtml("Закреплённые"',
            'buildModelSectionHtml("Рекомендуемые"',
            'buildModelSectionHtml("Все модели"',
            'data-model-act="${pinned ? "unpin" : "pin"}"',
            'data-model-act="hide"',
            'data-model-act="unhide"',
            'data-model-act="reset"',
            'data-model-act="add-open"',
            "Сбросить к рекомендованным",
            "Добавить модель…",
            'subParts.push("Своя")',
            "save_settings({ model_prefs: { [pid]:",
            'ensureModelPrefsBinding(listEl, "quick")',
            'ensureModelPrefsBinding(listEl, "settings")',
            '{ listKind: "quick" }',
            '{ listKind: "settings" }',
        ):
            self.assertIn(marker, settings_js, marker)
        for marker in ("export function applyModelPrefs", "export function sanitizeProviderPrefs",
                       "export function validateCustomModelId", "MAX_IDS_PER_PROVIDER = 100",
                       "MAX_MODEL_ID_LEN = 200"):
            self.assertIn(marker, prefs_js, marker)
        for marker in (".qm-row-actions", "@media (hover: none)", ".qm-act-pin.is-on", ".qm-add-hint.is-warn",
                       "text-transform: uppercase"):
            self.assertIn(marker, css, marker)

    def test_frontend_module_has_no_dom_dependencies(self):
        prefs_js = _read("frontend/js/model_prefs.js")
        self.assertNotIn("import ", prefs_js)
        self.assertNotIn("document.", prefs_js)
        self.assertNotIn("window.", prefs_js)

    def test_core_module_is_pure(self):
        text = _read("app/core/providers/model_prefs.py")
        for banned in ("webview", "clr", "tkinter", "app.server", "app.desktop", "urllib", "http"):
            self.assertNotIn(f"import {banned}", text)
            self.assertNotIn(f"from {banned}", text)


@unittest.skipUnless(NODE and CASES.is_file(), "Node.js недоступен — паритет model_prefs.js пропущен")
class ModelPrefsJsParityTests(unittest.TestCase):
    @staticmethod
    def _project(groups: dict) -> dict:
        def row(r: dict) -> dict:
            return {
                "id": r["id"],
                "pinned": bool(r.get("pinned")),
                "custom": bool(r.get("custom")),
                "rec_hidden": bool(r.get("rec_hidden")),
            }

        return {k: [row(r) for r in groups[k]] for k in ("pinned", "recommended", "all")}

    def test_js_mirror_matches_core(self):
        items = _openrouter_catalog()
        sanitize_raw = [
            None,
            "x",
            [],
            {},
            {"pinned": "a", "hidden": 5},
            {"pinned": [" a ", "a", 1, None, "", "b"], "hidden": ["b", "c", "c", {"x": 1}]},
            {"pinned": ["m" * 200, "m" * 201], "hidden": [f"h{i}" for i in range(150)]},
            {"pinned": [f"p{i}" for i in range(120)], "hidden": ["p1", "z"]},
        ]
        apply_cases = [
            ("пусто", items, {}, "", False),
            ("закреплено+скрыто+своя", items,
             {"pinned": ["vendor/own", "aaa/first-plain", "meta/muse-ember-1.1"], "hidden": ["qwen/qwen4-35b-a3b"]},
             "", False),
            ("всё скрыто", items,
             {"hidden": [m["id"] for m in items if m.get("rec_key")]}, "", False),
            ("поиск", items, {"pinned": ["vendor/own-qwen", "qwen/qwen4-35b-a3b"]}, " Qwen ", False),
            ("пустой каталог", [], {"pinned": ["a", "b"]}, "", True),
            ("мусорные строки каталога", [None, "str", {"id": ""}, {"id": "ok"}, {"id": "ok"}], {"pinned": ["ok"]}, "", False),
        ]
        data = {
            "sanitize": [{"raw": raw, "expected": mp.sanitize_provider_prefs(raw)} for raw in sanitize_raw],
            "apply": [
                {
                    "name": name,
                    "items": its,
                    "prefs": prefs,
                    "query": query,
                    "is_local": is_local,
                    "expected": self._project(mp.apply_model_prefs(its, prefs, query=query, is_local=is_local)),
                }
                for name, its, prefs, query, is_local in apply_cases
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            fixture = Path(td) / "model_prefs_fixtures.json"
            fixture.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run(
                [NODE, str(CASES), str(fixture)],
                cwd=str(STUDIO_DIR.parent),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        self.assertIn("model_prefs: ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
