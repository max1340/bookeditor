# -*- coding: utf-8 -*-
"""Комплексные автотесты для FB2 Repair Studio v2 (backend_core, WebBridge, web_assets)."""

from __future__ import annotations

import base64
import copy
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lxml import etree
from PIL import Image

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

import ai_providers as aip  # noqa: E402
import backend_core as bc  # noqa: E402
import fb2_schema as fbs  # noqa: E402
import proofread_guard as pg  # noqa: E402
import web_ui as wu  # noqa: E402


def _make_sample_fb2(*, title: str = "", include_cover: bool = True, broken_link: bool = True) -> str:
    cover_desc = "<coverpage><image l:href=\"#cover.jpg\"/></coverpage>" if include_cover else ""
    cover_bin = ""
    if include_cover:
        raw_b64 = base64.b64encode(b"\xff\xd8\xff\xe0MOCKJPEG").decode("ascii")
        cover_bin = f'<binary id="cover.jpg" content-type="image/jpeg">{raw_b64}</binary>'
    link_part = ' и <a l:href="#missing_note">битая ссылка</a>' if broken_link else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
        'xmlns:l="http://www.w3.org/1999/xlink">\n'
        '  <description>\n'
        '    <title-info>\n'
        f'      <book-title>{title}</book-title>\n'
        '      <author><first-name></first-name><last-name></last-name></author>\n'
        f'      {cover_desc}\n'
        '    </title-info>\n'
        '  </description>\n'
        '  <body>\n'
        '    <p>Часть первая. Начало</p>\n'
        f'    <p><p>Вложенный абзац текста{link_part}.</p></p>\n'
        '    <p>Конец первой строки обрывается</p>\n'
        '    <p>без знака препинания продолжается.</p>\n'
        '    <p>Глава 2. Возвращение</p>\n'
        '    <p>Обычный завершённый абзац.</p>\n'
        '    <p>Глава 3. Финал</p>\n'
        '    <p>Глава 4. Продолжение</p>\n'
        '    <p>Глава 5. Развязка</p>\n'
        '    <p>Глава 6. Эпилог</p>\n'
        '    <p>Последний абзац истории.</p>\n'
        '  </body>\n'
        f'  {cover_bin}\n'
        '</FictionBook>\n'
    )


class _MockLLMServer:
    """Локальный OpenAI-совместимый SSE-сервер для проверки стриминга, auth, батчей и timeout."""

    def __init__(
        self,
        expected_key: str = "test-secret",
        slow_delay: float = 0.0,
        reject_no_think: bool = False,
        reject_chat_template_kwargs: bool = False,
        reject_json_schema: bool = False,
        proofread_handler=None,
        verify_handler=None,
    ):
        self.expected_key = expected_key
        self.slow_delay = slow_delay
        self.reject_no_think = reject_no_think
        self.reject_chat_template_kwargs = reject_chat_template_kwargs
        self.reject_json_schema = reject_json_schema
        self.proofread_handler = proofread_handler
        self.verify_handler = verify_handler
        self.requests: list[dict] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    def __enter__(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _check_auth(self) -> bool:
                auth = self.headers.get("Authorization", "")
                token = auth.removeprefix("Bearer ").strip()
                if parent.expected_key and token != parent.expected_key:
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"error": {"message": "Unauthorized"}}')
                    return False
                return True

            def do_GET(self):
                if not self._check_auth():
                    return
                if self.path.endswith("/models"):
                    body = json.dumps({"data": [{"id": "qwen-test-35b"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                if not self._check_auth():
                    return
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length).decode("utf-8")
                payload = json.loads(raw)
                parent.requests.append(payload)

                if parent.reject_no_think and (
                    "reasoning_effort" in payload or "chat_template_kwargs" in payload
                ):
                    body = b'{"error": {"message": "Unknown field reasoning_effort"}}'
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if parent.reject_chat_template_kwargs and "chat_template_kwargs" in payload:
                    body = b'{"error": {"message": "Unsupported field chat_template_kwargs"}}'
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if parent.reject_json_schema and "response_format" in payload:
                    body = b'{"error": {"message": "response_format json_schema unsupported"}}'
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if parent.slow_delay > 0:
                    time.sleep(parent.slow_delay)

                user_msg = "\n".join(
                    m.get("content", "") for m in payload.get("messages", []) if m.get("role") == "user"
                )
                sys_msg = "\n".join(
                    m.get("content", "") for m in payload.get("messages", []) if m.get("role") == "system"
                )

                raw_override = None
                custom_deltas = None
                if "heading_ids" in sys_msg:
                    cid = "0"
                    try:
                        heading_req = json.loads(user_msg)
                        heading_cands = heading_req.get("candidates") or []
                        if heading_cands:
                            cid = str(heading_cands[0].get("candidate_id", "0"))
                    except Exception:
                        pass
                    answer = json.dumps({"heading_ids": [cid]}, ensure_ascii=False)
                elif "heading_indices" in sys_msg:
                    answer = json.dumps({"heading_indices": [0]}, ensure_ascii=False)
                elif "merge_pairs" in sys_msg or "pair_id" in sys_msg:
                    answer = json.dumps({"results": []}, ensure_ascii=False)
                elif '"allow"' in sys_msg:
                    if parent.verify_handler is not None:
                        answer = json.dumps(parent.verify_handler(user_msg, payload), ensure_ascii=False)
                    else:
                        answer = json.dumps({"allow": True, "reason": "Допустимо"}, ensure_ascii=False)
                elif '"edits"' in sys_msg or "paragraph_id" in sys_msg:
                    if parent.proofread_handler is not None:
                        res = parent.proofread_handler(user_msg, payload)
                        if isinstance(res, list):
                            custom_deltas = res
                            answer = ""
                        elif isinstance(res, str):
                            raw_override = res
                            answer = res
                        else:
                            answer = json.dumps(res, ensure_ascii=False)
                    else:
                        answer = json.dumps(
                            {
                                "edits": [
                                    {
                                        "paragraph_id": 0,
                                        "before": "дваре",
                                        "confidence": "low",
                                        "after": "дворе",
                                        "category": "опечатка",
                                        "reason": "Опечатка в слове «дворе»",
                                    },
                                    {
                                        "paragraph_id": 0,
                                        "before": "снег а у",
                                        "after": "снег, а у",
                                        "category": "пунктуация",
                                        "reason": "Запятая перед союзом «а»",
                                    },
                                    {
                                        "paragraph_id": 0,
                                        "before": "фанарь.",
                                        "confidence": "low",
                                        "after": "фонарь.",
                                        "category": "опечатка",
                                        "reason": "Опечатка в слове «фонарь»",
                                    },
                                    {
                                        "paragraph_id": 1,
                                        "before": "Большой длинный абзац который нехорошая модель попытается полностью обрезать до двух слов ради проверки защиты.",
                                        "after": "Кот прыгнул.",
                                        "category": "пунктуация",
                                        "reason": "Тест переписывания",
                                    },
                                ]
                            },
                            ensure_ascii=False,
                        )
                elif "book_title" in sys_msg or "first_name" in sys_msg:
                    answer = json.dumps(
                        {
                            "title": "Восстановленное название",
                            "first_name": "Анна",
                            "last_name": "Смирнова",
                            "annotation": "Краткая восстановленная аннотация книги.",
                        },
                        ensure_ascii=False,
                    )
                else:
                    answer = "{}"

                if payload.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    try:
                        if custom_deltas is not None:
                            for d_item in custom_deltas:
                                evt = {"choices": [{"index": 0, "delta": d_item, "finish_reason": None}]}
                                self.wfile.write(f"data: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8"))
                                self.wfile.flush()
                        else:
                            chunk_sz = 12
                            for i in range(0, len(answer), chunk_sz):
                                piece = answer[i : i + chunk_sz]
                                evt = {"choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]}
                                self.wfile.write(f"data: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8"))
                                self.wfile.flush()
                        end_evt = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                        self.wfile.write(f"data: {json.dumps(end_evt)}\n\n".encode("utf-8"))
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        return
                else:
                    resp = {"choices": [{"index": 0, "message": {"role": "assistant", "content": answer}}]}
                    body = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._server:
            self._server.shutdown()
            self._server.server_close()


class StudioV2SettingsAndETATests(unittest.TestCase):
    def test_appdata_settings_path_and_one_time_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            appdata = tmp_path / "AppData"
            legacy_dir = tmp_path / "legacy"
            legacy_dir.mkdir()
            (legacy_dir / "settings.json").write_text(
                json.dumps({"api_key": "legacy-key", "base_url": "http://127.0.0.1:1234/v1"}),
                encoding="utf-8",
            )

            with mock.patch.dict(os.environ, {"APPDATA": str(appdata)}):
                target = bc.get_user_settings_path(legacy_dir=legacy_dir)
                self.assertEqual(target, appdata / "FB2RepairStudio" / "settings.json")
                self.assertTrue(target.is_file())
                self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["api_key"], "legacy-key")

                # Modify target and make sure second call doesn't overwrite from legacy
                store = bc.SettingsStoreV2(target)
                saved = store.save({"api_key": "new-key", "timeout": 200, "batch_size": 15})
                self.assertEqual(saved["api_key"], "new-key")
                self.assertEqual(saved["timeout"], 200)
                self.assertEqual(saved["batch_size"], 15)

                target2 = bc.get_user_settings_path(legacy_dir=legacy_dir)
                self.assertEqual(bc.SettingsStoreV2(target2).load()["api_key"], "new-key")

    def test_settings_clamping_timeout_and_batch_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            store = bc.SettingsStoreV2(cfg)
            st = store.save({
                "timeout": 3,
                "batch_size": 999,
                "batch_char_budget": 500,
                "ai_concurrency": 999,
                "auto_connect": False,
            })
            self.assertEqual(st["timeout"], 15)
            self.assertEqual(st["batch_size"], 120)
            self.assertEqual(st["batch_char_budget"], 1000)
            self.assertEqual(st["ai_concurrency"], 16)
            self.assertEqual(st["settings_version"], 3)
            self.assertFalse(st["auto_connect"])
            reloaded = bc.SettingsStoreV2(cfg).load()
            self.assertEqual(reloaded["timeout"], 15)
            self.assertEqual(reloaded["batch_size"], 120)
            self.assertEqual(reloaded["batch_char_budget"], 1000)
            self.assertEqual(reloaded["ai_concurrency"], 16)

    def test_settings_auto_defaults_are_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            store = bc.SettingsStoreV2(cfg)
            # Дефолты: авто для батчинга/параллельности
            self.assertEqual(store.load()["batch_size"], 0)
            self.assertEqual(store.load()["batch_char_budget"], 0)
            self.assertEqual(store.load()["ai_concurrency"], 0)
            self.assertEqual(store.load()["settings_version"], 3)

    def test_settings_migration_v1_default_batch_size_becomes_auto(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            cfg.write_text(
                json.dumps({"batch_size": 25, "ai_concurrency": 1, "timeout": 120}),
                encoding="utf-8",
            )
            loaded = bc.SettingsStoreV2(cfg).load()
            self.assertEqual(loaded["batch_size"], 0)
            self.assertEqual(loaded["ai_concurrency"], 1)
            self.assertEqual(loaded["settings_version"], 3)
            self.assertEqual(loaded["batch_char_budget"], 0)
            # Миграция сохранена на диск
            on_disk = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["settings_version"], 3)
            self.assertEqual(on_disk["batch_size"], 0)

    def test_settings_migration_v1_explicit_batch_size_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            cfg.write_text(
                json.dumps({"batch_size": 40}),
                encoding="utf-8",
            )
            loaded = bc.SettingsStoreV2(cfg).load()
            self.assertEqual(loaded["batch_size"], 40)
            self.assertEqual(loaded["settings_version"], 3)

    def test_settings_migration_v1_explicit_concurrency_one_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            cfg.write_text(
                json.dumps({"batch_size": 25, "ai_concurrency": 1}),
                encoding="utf-8",
            )
            loaded = bc.SettingsStoreV2(cfg).load()
            self.assertEqual(loaded["ai_concurrency"], 1)
            self.assertEqual(loaded["batch_size"], 0)
            self.assertEqual(loaded["settings_version"], 3)

    def test_settings_new_fields_sanitization_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            store = bc.SettingsStoreV2(cfg)
            st = store.save({
                "batch_size": -5,
                "batch_char_budget": -1,
                "ai_concurrency": -3,
            })
            self.assertEqual(st["batch_size"], 0)
            self.assertEqual(st["batch_char_budget"], 0)
            self.assertEqual(st["ai_concurrency"], 0)

            st = store.save({
                "batch_size": 120,
                "batch_char_budget": 20000,
                "ai_concurrency": 16,
            })
            self.assertEqual(st["batch_size"], 120)
            self.assertEqual(st["batch_char_budget"], 20000)
            self.assertEqual(st["ai_concurrency"], 16)

            st = store.save({
                "batch_size": 500,
                "batch_char_budget": 999999,
                "ai_concurrency": 500,
            })
            self.assertEqual(st["batch_size"], 120)
            self.assertEqual(st["batch_char_budget"], 20000)
            self.assertEqual(st["ai_concurrency"], 16)

    def test_job_config_defaults_and_legacy_kwargs(self):
        from app.core.schemas import JobConfig

        default_cfg = JobConfig()
        self.assertEqual(default_cfg.batch_size, 0)
        self.assertEqual(default_cfg.batch_char_budget, 0)
        self.assertEqual(default_cfg.ai_concurrency, 0)
        self.assertEqual(default_cfg.settings_version, 2)
        self.assertEqual(default_cfg.max_paragraphs, 0)

        # Старые вызовы с прежними kwargs продолжают работать
        legacy_cfg = JobConfig(batch_size=25, concurrency=3, timeout=45.0, save_mode="sidecar")
        self.assertEqual(legacy_cfg.batch_size, 25)
        self.assertEqual(legacy_cfg.concurrency, 3)
        self.assertEqual(legacy_cfg.timeout, 45.0)
        self.assertEqual(legacy_cfg.save_mode, "sidecar")
        self.assertEqual(legacy_cfg.batch_char_budget, 0)
        self.assertEqual(legacy_cfg.ai_concurrency, 0)
        self.assertEqual(legacy_cfg.settings_version, 2)

        # from_dict/to_dict пробрасывают новые поля
        from_dict_cfg = JobConfig.from_dict({
            "batch_size": 10,
            "batch_char_budget": 8000,
            "ai_concurrency": 4,
            "settings_version": 2,
        })
        self.assertEqual(from_dict_cfg.batch_char_budget, 8000)
        self.assertEqual(from_dict_cfg.ai_concurrency, 4)
        d = from_dict_cfg.to_dict()
        self.assertEqual(d["batch_size"], 10)
        self.assertEqual(d["batch_char_budget"], 8000)
        self.assertEqual(d["ai_concurrency"], 4)
        self.assertEqual(d["settings_version"], 2)

    def test_format_eta_ru_and_tracker(self):
        self.assertEqual(bc.format_eta_ru(None), "расчёт…")
        self.assertEqual(bc.format_eta_ru(3), "~менее 5 сек")
        self.assertEqual(bc.format_eta_ru(42), "~42 сек")
        self.assertEqual(bc.format_eta_ru(125), "~2 мин 05 сек")
        self.assertEqual(bc.format_eta_ru(3720), "~1 ч 02 мин")

        tracker = bc.ETATracker()
        self.assertEqual(tracker.estimate(0.2)[0], None)
        tracker.reset()
        tracker.record_batch(2.0, batch_idx=1, batch_total=5)
        secs, label = tracker.estimate(0.25)
        self.assertIsNotNone(secs)
        self.assertGreater(secs, 0)
        self.assertIn("~", label)
        self.assertEqual(tracker.estimate(0.999), (0, "завершается…"))

        # Не должно быть ложного "~6 сек" на раннем шаге 58% перед ИИ-батчами
        tracker.reset(expecting_ai_batches=True)
        self.assertEqual(tracker.estimate(0.58), (None, "расчёт…"))

        # Смена этапа headings -> proofread сбрасывает EMA предыдущего этапа
        tracker.record_batch(0.8, batch_idx=1, batch_total=1, stage_id="headings")
        tracker.start_batch("proofread", batch_idx=1, batch_total=10)
        self.assertEqual(tracker.estimate(0.58), (None, "расчёт…"))

        # После 1-го батча proofread (20 сек) оценка считается по оставшимся 9 батчам (~180 сек)
        tracker.record_batch(20.0, batch_idx=1, batch_total=10, stage_id="proofread")
        est_p, lbl_p = tracker.estimate(0.62)
        self.assertIsNotNone(est_p)
        self.assertGreaterEqual(est_p, 175)
        self.assertLessEqual(est_p, 185)
        self.assertEqual(lbl_p, bc.format_eta_ru(est_p))

        # Во время длинного активного батча оценка остаётся положительной и не уходит в минус
        tracker.start_batch("proofread", batch_idx=2, batch_total=10)
        est_inflight, _ = tracker.estimate(0.62)
        self.assertIsNotNone(est_inflight)
        self.assertGreater(est_inflight, 0)

    def test_eta_parallel_amortized_and_inflight(self):
        tracker = bc.ETATracker()
        tracker.reset(expecting_ai_batches=True)
        # Параллельная волна: 8 батчей за 16 с => амортизированная длительность 2 с/батч
        for i in range(1, 9):
            tracker.record_batch(2.0, batch_idx=i, batch_total=40, stage_id="proofread")
        est, label = tracker.estimate(0.3)
        self.assertIsNotNone(est)
        # Осталось 32 батча * 2 с ≈ 64 с (а не 32 * 16 = 512 с)
        self.assertGreaterEqual(est, 58)
        self.assertLessEqual(est, 72)
        self.assertEqual(label, bc.format_eta_ru(est))

        # Во время следующей параллельной волны время «в полёте» не раздувает оценку
        now = [1000.0]
        with mock.patch(
            "app.core.pipeline.eta.time.monotonic", side_effect=lambda: now[0]
        ):
            tracker.reset()
            for i in range(1, 9):
                tracker.record_batch(2.0, batch_idx=i, batch_total=40, stage_id="proofread")
            now[0] += 10.0
            tracker.start_batch("proofread", batch_idx=9, batch_total=40)
            now[0] += 10.0  # волна идёт 10 с (все 8 батчей параллельно)
            est_inflight, _ = tracker.estimate(0.3)
        self.assertIsNotNone(est_inflight)
        # Бюджет 32 * 2 = 64 с минус 10 с прошедших ≈ 54 с, а не раздутые сотни секунд
        self.assertGreaterEqual(est_inflight, 35)
        self.assertLessEqual(est_inflight, 75)

    def test_eta_monotonic_decrease_and_no_data(self):
        tracker = bc.ETATracker()
        self.assertEqual(tracker.estimate(0.4), (None, "расчёт…"))
        tracker.reset(expecting_ai_batches=True)
        self.assertEqual(tracker.estimate(0.5), (None, "расчёт…"))
        tracker.reset()
        # Нет батчей, но есть прогресс и время — fallback по общему времени
        now = [2000.0]
        with mock.patch(
            "app.core.pipeline.eta.time.monotonic", side_effect=lambda: now[0]
        ):
            tracker.reset()
            now[0] += 10.0
            self.assertEqual(tracker.estimate(0.0), (None, "расчёт…"))
            est_fallback, _ = tracker.estimate(0.5)
            self.assertIsNotNone(est_fallback)
            self.assertGreater(est_fallback, 0)

        # Монотонное убывание оценки по мере обработки батчей
        tracker.reset()
        estimates = []
        for i in range(1, 10):
            tracker.record_batch(5.0, batch_idx=i, batch_total=10, stage_id="proofread")
            est, _ = tracker.estimate(0.3)
            estimates.append(est)
        self.assertTrue(all(e is not None for e in estimates))
        for prev, nxt in zip(estimates, estimates[1:]):
            self.assertGreater(prev, nxt)

        # Нулевой остаток батчей не даёт ложного ETA
        tracker.record_batch(5.0, batch_idx=10, batch_total=10, stage_id="proofread")
        self.assertEqual(tracker.estimate(0.5), (None, "расчёт…"))
        self.assertEqual(tracker.estimate(0.97), (0, "завершается…"))

    def test_format_eta_ru_boundaries(self):
        self.assertEqual(bc.format_eta_ru(None), "расчёт…")
        self.assertEqual(bc.format_eta_ru(0), "~менее 5 сек")
        self.assertEqual(bc.format_eta_ru(-10), "~менее 5 сек")
        self.assertEqual(bc.format_eta_ru(4), "~менее 5 сек")
        self.assertEqual(bc.format_eta_ru(5), "~5 сек")
        self.assertEqual(bc.format_eta_ru(59), "~59 сек")
        self.assertEqual(bc.format_eta_ru(60), "~1 мин 00 сек")
        self.assertEqual(bc.format_eta_ru(3599), "~59 мин 59 сек")
        self.assertEqual(bc.format_eta_ru(3600), "~1 ч 00 мин")
        self.assertEqual(bc.format_eta_ru(90000), "~25 ч 00 мин")

    def test_eta_updates_after_regime_change_and_429_recovery(self):
        tracker = bc.ETATracker()
        tracker.reset(expecting_ai_batches=True)
        for i in range(1, 6):
            tracker.record_batch(20.0, batch_idx=i, batch_total=30, stage_id="proofread")
        est_slow, _ = tracker.estimate(0.2)
        self.assertIsNotNone(est_slow)
        # Резкое ускорение (смена параллельности): оценка быстро снижается
        for i in range(6, 9):
            tracker.record_batch(2.0, batch_idx=i, batch_total=30, stage_id="proofread")
        est_fast, _ = tracker.estimate(0.2)
        self.assertIsNotNone(est_fast)
        self.assertLess(est_fast, est_slow / 3)
        self.assertLess(est_fast, 100)

        # Всплеск из-за 429 и восстановление: оценка возвращается к норме, не залипает
        tracker.reset(expecting_ai_batches=True)
        for i in range(1, 11):
            tracker.record_batch(2.0, batch_idx=i, batch_total=30, stage_id="proofread")
        tracker.record_batch(300.0, batch_idx=11, batch_total=30, stage_id="proofread")
        est_429, _ = tracker.estimate(0.3)
        self.assertIsNotNone(est_429)
        self.assertGreater(est_429, 1000)
        for i in range(12, 17):
            tracker.record_batch(2.0, batch_idx=i, batch_total=30, stage_id="proofread")
        est_recovered, _ = tracker.estimate(0.3)
        self.assertIsNotNone(est_recovered)
        self.assertGreater(est_recovered, 0)
        self.assertLess(est_recovered, 100)
        self.assertLess(est_recovered, est_429 / 10)


class StudioV2ReaderAndEngineTests(unittest.TestCase):
    def test_cover_extraction_and_safe_reader_html(self):
        fb2 = _make_sample_fb2(
            title='Книга &lt;script&gt;alert("xss")&lt;/script&gt;',
            include_cover=True,
            broken_link=False,
        )
        from lxml import etree

        root = etree.fromstring(fb2.encode("utf-8"))
        cover = bc.extract_cover_data_url(root)
        self.assertIsNotNone(cover)
        self.assertTrue(cover.startswith("data:image/jpeg;base64,"))

        rendered = bc.render_fb2_html(root)
        self.assertIn('class="book-cover"', rendered)
        self.assertIn(cover, rendered)
        self.assertNotIn("<script>", rendered)
        self.assertIn("&lt;script&gt;", rendered)

    def test_engine_v2_streaming_custom_batch_and_human_cards(self):
        with _MockLLMServer(expected_key="test-secret") as srv, tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "book.fb2"
            src.write_text(_make_sample_fb2(title="", include_cover=True, broken_link=True), encoding="utf-8")

            events: list[dict] = []
            engine = bc.FB2RepairEngineV2(on_event=events.append)
            stats = engine.process_file(
                src,
                use_ai=True,
                base_url=srv.base_url,
                api_key="test-secret",
                model="qwen-test-35b",
                timeout=45.0,
                batch_size=2,
                save_mode="sidecar",
                ai_proofread=True,
                proofread_mode="full",
            )

            self.assertEqual(stats["status"], "done")
            self.assertTrue(stats["used_ai"])
            self.assertGreater(stats["headings_found"], 0)
            self.assertGreater(stats["metadata_restored"], 0)
            self.assertTrue(any(ev.get("type") == "stream" and ev.get("tokens", 0) > 0 for ev in events))
            self.assertTrue(any(ev.get("type") == "batch" and ev.get("batch_total", 0) >= 1 for ev in events))

            edit_events = [ev for ev in events if ev.get("type") == "edit"]
            self.assertTrue(len(edit_events) >= 2)
            for ev in edit_events:
                self.assertIn("before", ev)
                self.assertIn("after", ev)
                self.assertNotIn("<section>", ev["after"])
                self.assertNotIn("<book-title>", ev["after"])

            fixed_path = Path(stats["fixed_path"])
            self.assertTrue(fixed_path.is_file())
            fixed_text = fixed_path.read_text(encoding="utf-8")
            self.assertIn("Восстановленное название", fixed_text)
            self.assertIn('id="cover.jpg"', fixed_text)


class StudioV2WebBridgeTests(unittest.TestCase):
    def _drain_until_done(self, bridge: wu.WebBridge, timeout: float = 15.0) -> list[dict]:
        collected: list[dict] = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            batch = bridge.poll_events()
            collected.extend(batch)
            if any(ev.get("type") == "run_done" for ev in batch):
                return collected
            time.sleep(0.03)
        self.fail("Timeout waiting for run_done event")

    def test_web_bridge_full_lifecycle(self):
        with _MockLLMServer(expected_key="test-secret") as srv, tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cfg = tmp_dir / "settings.json"
            bridge = wu.WebBridge(config_path=cfg)

            init = bridge.get_initial_state()
            self.assertIn("settings", init)
            self.assertIn("supported_exts", init)

            # Wrong key -> auth failure
            bad_conn = bridge.test_connection(base_url=srv.base_url, api_key="wrong-key", timeout=5)
            self.assertFalse(bad_conn["ok"])
            self.assertEqual(bad_conn["kind"], "auth")

            # Valid key -> connected and model selected
            ok_conn = bridge.test_connection(base_url=srv.base_url, api_key="test-secret", timeout=15)
            self.assertTrue(ok_conn["ok"])
            self.assertEqual(ok_conn["selected_model"], "qwen-test-35b")

            # Preflight when queue empty
            pf_empty = bridge.preflight_check({"use_ai": True})
            self.assertFalse(pf_empty["ready"])
            self.assertEqual(pf_empty["reason"], "empty")

            # Add FB2 + TXT files
            fb2_path = tmp_dir / "novel.fb2"
            fb2_path.write_text(_make_sample_fb2(title="Черновик"), encoding="utf-8")
            txt_path = tmp_dir / "notes.txt"
            txt_path.write_text("Глава 1\n\nПростой текстовый абзац для импорта.", encoding="utf-8")

            add_res = bridge.add_paths([str(fb2_path), str(txt_path)])
            self.assertEqual(add_res["added"], 2)
            item_id = add_res["active_id"]

            # Live edit XML (invalid -> revert -> valid edit -> revert)
            bad_xml = bridge.live_edit_xml(item_id, "<FictionBook><broken>")
            self.assertFalse(bad_xml["validation"]["ok"])
            rev_bad = bridge.revert_item_edits(item_id)
            self.assertTrue(rev_bad["validation"]["ok"])

            tmp_meta = bridge.apply_metadata(item_id, "Временное название", "Пётр", "Сидоров")
            self.assertIn("Временное название", tmp_meta["reader_html"])
            rev = bridge.revert_item_edits(item_id)
            self.assertTrue(rev["ok"])
            self.assertNotIn("Временное название", rev["reader_html"])

            meta_res = bridge.apply_metadata(item_id, "Исправленная книга", "Иван", "Петров")
            self.assertTrue(meta_res["ok"])
            self.assertIn("Исправленная книга", meta_res["reader_html"])

            save_res = bridge.save_item_edits(item_id)
            self.assertTrue(save_res["ok"])
            saved_txt = Path(save_res["path"]).read_text(encoding="utf-8")
            self.assertIn("Исправленная книга", saved_txt)
            self.assertIn('id="cover.jpg"', saved_txt)

            # Preflight ready with AI
            pf_ai = bridge.preflight_check({"use_ai": True})
            self.assertTrue(pf_ai["ready"])
            self.assertEqual(pf_ai["mode"], "ai")

            # Remove txt so AI runs on single book quickly
            second_id = next(it["id"] for it in bridge.get_initial_state()["queue"] if it["id"] != item_id)
            bridge.remove_item(second_id)

            bridge.save_settings({"batch_size": 5, "timeout": 30})
            start = bridge.start_processing({"use_ai": True, "save_mode": "sidecar", "ai_proofread": True, "proofread_mode": "full"})
            self.assertTrue(start["ok"])
            events = self._drain_until_done(bridge)

            ev_types = {ev["type"] for ev in events}
            self.assertTrue({"run_start", "file_start", "progress", "stage", "stream", "edit", "file_done", "run_done"}.issubset(ev_types))
            done_ev = next(ev for ev in events if ev["type"] == "run_done")
            self.assertFalse(done_ev["stopped"])
            self.assertTrue(done_ev["used_ai"])
            self.assertGreaterEqual(done_ev["totals"]["headings_found"], 1)

            clip_res = bridge.read_clipboard_text()
            self.assertIsInstance(clip_res, dict)
            self.assertIn("ok", clip_res)
            self.assertIn("text", clip_res)

            # Test stop_processing cleanly stops an in-flight slow AI run
            slow_srv_delay_orig = srv.slow_delay
            srv.slow_delay = 0.4
            try:
                stop_start = bridge.start_processing({"use_ai": True, "save_mode": "sidecar"})
                self.assertTrue(stop_start["ok"])
                time.sleep(0.08)
                bridge.stop_processing()
                stop_events = self._drain_until_done(bridge, timeout=10.0)
                stop_done = next(ev for ev in stop_events if ev["type"] == "run_done")
                self.assertTrue(stop_done["stopped"])
            finally:
                srv.slow_delay = slow_srv_delay_orig

            bridge.clear_queue()
            self.assertEqual(len(bridge.get_initial_state()["queue"]), 0)

    def test_start_processing_targets_selected_book_preserves_stopped_book(self):
        with _MockLLMServer(expected_key="test-secret") as srv, tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            book_a = tmp_dir / "book_a.fb2"
            book_b = tmp_dir / "book_b.fb2"
            book_a.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
                '  <description><title-info><book-title>Книга А</book-title>'
                '<author><first-name>Иван</first-name><last-name>Иванов</last-name></author>'
                '</title-info></description>\n'
                '  <body><section><title><p>Глава 1</p></title>\n'
                '    <p>Первый длинный абзац первой книги для проверки остановки.</p>\n'
                '    <p>Второй длинный абзац первой книги с обычным текстом.</p>\n'
                '  </section></body>\n'
                '</FictionBook>',
                encoding="utf-8",
            )
            book_b.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
                '  <description><title-info><book-title>Книга Б</book-title>'
                '<author><first-name>Пётр</first-name><last-name>Петров</last-name></author>'
                '</title-info></description>\n'
                '  <body><section><title><p>Глава 1</p></title>\n'
                '    <p>- Привет, "мир" ! — сказал герой второй книги.</p>\n'
                '  </section></body>\n'
                '</FictionBook>',
                encoding="utf-8",
            )

            bridge = wu.WebBridge(config_path=tmp_dir / "cfg.json")
            bridge.save_settings({"base_url": srv.base_url, "api_key": "test-secret", "model": "qwen-test-35b"})
            bridge.test_connection(base_url=srv.base_url, api_key="test-secret", timeout=10)

            add_res = bridge.add_paths([str(book_a), str(book_b)])
            self.assertEqual(add_res["added"], 2)
            book_a_id = add_res["queue"][0]["id"]
            book_b_id = add_res["queue"][1]["id"]

            # 1) Запускаем книгу А (с ИИ-вычиткой) и останавливаем её посреди обработки
            bridge.select_item(book_a_id)
            srv.slow_delay = 0.6
            try:
                st_a = bridge.start_processing({
                    "use_ai": True,
                    "fix_typography": True,
                    "ai_metadata": True,
                    "ai_headings": True,
                    "ai_proofread": True,
                    "proofread_mode": "full",
                    "item_id": book_a_id,
                    "save_mode": "sidecar",
                })
                self.assertTrue(st_a["ok"])
                time.sleep(0.12)
                bridge.stop_processing()
                ev_a = self._drain_until_done(bridge, timeout=15.0)
            finally:
                srv.slow_delay = 0.0

            done_a = next(e for e in ev_a if e.get("type") == "run_done")
            self.assertTrue(done_a["stopped"])
            self.assertEqual([e["item"]["id"] for e in ev_a if e.get("type") == "file_start"], [book_a_id])
            q_after_a = {it["id"]: it for it in bridge.get_initial_state()["queue"]}
            self.assertEqual(q_after_a[book_a_id]["status"], "stopped")
            self.assertGreater(int(q_after_a[book_a_id].get("checkpoint_pct") or 0), 0)
            saved_a_pct = int(q_after_a[book_a_id]["checkpoint_pct"])

            # 2) Переключаемся на книгу Б и запускаем её с явным item_id — книга А НЕ должна перезапускаться
            bridge.select_item(book_b_id)
            st_b = bridge.start_processing({
                "use_ai": False,
                "fix_typography": True,
                "item_id": book_b_id,
                "save_mode": "sidecar",
            })
            self.assertTrue(st_b["ok"])
            ev_b = self._drain_until_done(bridge, timeout=15.0)

            started_ids_b = [e["item"]["id"] for e in ev_b if e.get("type") == "file_start"]
            done_ids_b = [e["item"]["id"] for e in ev_b if e.get("type") == "file_done"]
            self.assertEqual(started_ids_b, [book_b_id])
            self.assertEqual(done_ids_b, [book_b_id])

            q_after_b = {it["id"]: it for it in bridge.get_initial_state()["queue"]}
            self.assertEqual(q_after_b[book_b_id]["status"], "done")
            self.assertTrue((tmp_dir / "book_b_fixed.fb2").is_file())
            self.assertEqual(q_after_b[book_a_id]["status"], "stopped")
            self.assertEqual(int(q_after_b[book_a_id].get("checkpoint_pct") or 0), saved_a_pct)

            # 3) Вызов start_processing БЕЗ явного item_id при активной книге Б (и остановленной А) тоже берёт только активную Б
            st_b2 = bridge.start_processing({
                "use_ai": False,
                "fix_typography": True,
                "save_mode": "sidecar",
            })
            self.assertTrue(st_b2["ok"])
            ev_b2 = self._drain_until_done(bridge, timeout=15.0)
            self.assertEqual([e["item"]["id"] for e in ev_b2 if e.get("type") == "file_start"], [book_b_id])
            q_after_b2 = {it["id"]: it for it in bridge.get_initial_state()["queue"]}
            self.assertEqual(q_after_b2[book_a_id]["status"], "stopped")

            # 4) Возвращаемся на книгу А и запускаем её — книга Б остаётся готовой со своими правками
            bridge.select_item(book_a_id)
            pv_b_before = bridge.select_item(book_b_id)
            edits_b_before = len(pv_b_before.get("edits") or [])
            bridge.select_item(book_a_id)
            st_a2 = bridge.start_processing({
                "use_ai": False,
                "fix_typography": True,
                "item_id": book_a_id,
                "save_mode": "sidecar",
            })
            self.assertTrue(st_a2["ok"])
            ev_a2 = self._drain_until_done(bridge, timeout=15.0)
            self.assertEqual([e["item"]["id"] for e in ev_a2 if e.get("type") == "file_start"], [book_a_id])
            self.assertEqual([e["item"]["id"] for e in ev_a2 if e.get("type") == "file_done"], [book_a_id])
            q_final = {it["id"]: it for it in bridge.get_initial_state()["queue"]}
            self.assertEqual(q_final[book_a_id]["status"], "done")
            self.assertEqual(q_final[book_b_id]["status"], "done")
            self.assertEqual(len(bridge.select_item(book_b_id).get("edits") or []), edits_b_before)

    def test_assets_light_monochrome_and_dom_ids_contract(self):
        assets_dir = wu.get_assets_dir()
        html_text = (assets_dir / "index.html").read_text(encoding="utf-8")
        css_text = "\n".join(
            (assets_dir / href).read_text(encoding="utf-8")
            for href in re.findall(r'href="(css/[^"]+\.css)"', html_text)
        )
        js_text = "\n".join(
            p.read_text(encoding="utf-8") for p in sorted((assets_dir / "js").glob("*.js"))
        )

        # Every $("...") id in app.js must exist in index.html
        ids_used = set(re.findall(r'\$\("([A-Za-z0-9_-]+)"\)', js_text))
        ids_html = set(re.findall(r'id="([A-Za-z0-9_-]+)"', html_text))
        missing = sorted(ids_used - ids_html)
        self.assertEqual(missing, [], f"IDs referenced in app.js but missing in index.html: {missing}")

        # Must be light monochrome paper palette (no dark background root)
        self.assertIn("--bg-app: #F8F8F9", css_text)
        self.assertIn("--bg-surface: #FFFFFF", css_text)
        self.assertNotIn("background: #0", css_text.lower())
        self.assertIn("__FB2_STUDIO_TEST__", js_text)
        self.assertIn("pollingInFlight", js_text)
        self.assertIn('setStageState("save", "done")', js_text)

        # Offline font files bundled locally (valid WOFF2 headers)
        for font_name in (
            "manrope-cyrillic.woff2",
            "manrope-latin.woff2",
            "jetbrains-mono-cyrillic.woff2",
            "jetbrains-mono-latin.woff2",
        ):
            fp = assets_dir / "fonts" / font_name
            self.assertTrue(fp.exists(), f"Missing local font: {fp}")
            raw = fp.read_bytes()
            self.assertGreater(len(raw), 4000)
            self.assertEqual(raw[:4], b"wOF2")

        # v2.4 Part B consumer UI controls & strict non-mono counters contract
        self.assertNotIn(".tabular {\n  font-family: var(--font-mono);", css_text)
        self.assertNotIn(".log-row {\n  display: flex;\n  flex-direction: column;\n  gap: 6px;\n  padding: 8px 12px;\n  border-radius: var(--radius-sm);\n  background: var(--bg-surface);\n  border: 1px solid var(--border);\n  font-family: var(--font-mono);", css_text)
        for req_html_id in (
            "sidebar-presets",
            "edits-grouping-modes",
            "proc-view-switch",
            "res-review-cnt",
            "guide-tabs",
            "settings-panel-providers",
            "settings-panel-proofread",
            "settings-panel-dictionary",
            "settings-panel-library",
            "settings-panel-advanced",
        ):
            self.assertIn(req_html_id, ids_html)
        for req_id in (
            "workspace-empty-hero",
            "workspace-processing",
            "workspace-result",
            "workspace-active",
            "btn-toggle-custom-tasks",
            "sidebar-custom-tasks",
            "btn-more-menu",
            "more-menu-popover",
            "btn-back-to-review",
            "btn-accept-confident",
            "btn-toggle-meta",
            "set-custom-dict",
            "set-dict-add-input",
            "btn-dict-add",
            "set-custom-dict-tags",
            "set-dict-auto-search",
            "set-dict-auto-count",
            "btn-dict-auto-reset",
            "btn-expand-all",
            "btn-collapse-all",
            "xml-gutter",
            "log-filters",
            "chk-log-autoscroll",
            "btn-copy-log",
            "set-fast-nothink",
            "btn-open-guide",
            "modal-guide",
            "btn-close-guide",
            "btn-guide-ok",
            "btn-guide-open-settings",
            "set-concurrency",
            "set-verify-review",
            "proc-live-dot",
            "proc-detail-grid",
            "proc-det-batch",
            "proc-det-chapter",
            "proc-det-edits",
            "proc-last-edit",
            "res-meta-line",
            "btn-open-library",
            "header-lib-count",
            "library-shelf-section",
            "lib-group-modes",
            "lib-filters",
            "lib-search",
            "lib-grid",
            "btn-open-lib-root",
            "save-library",
            "save-mode-hint",
            "set-library-dir",
            "btn-set-pick-lib",
            "btn-set-open-lib",
            "model-switcher-popover",
            "quick-provider-tabs",
            "quick-model-search",
            "btn-quick-refresh-models",
            "quick-model-list",
            "btn-quick-open-settings",
            "proc-live-cost",
            "proc-det-cost-cell",
            "proc-det-cost",
            "settings-tabs",
            "provider-selector",
            "settings-local-presets-wrap",
            "set-key-hint",
            "set-model-combo",
            "set-model-trigger",
            "set-model-dropdown",
            "set-model-search",
            "set-model-list",
            "set-model-price",
        ):
            self.assertIn(req_id, ids_html)
            self.assertIn(req_id, ids_used)

        for sym in (
            "set_edit_decision",
            "set_edits_decision_bulk",
            "accept_confident_edits",
            "set_group_decision",
            "get_book_dictionary",
            "save_custom_dictionary",
            "open_item_file",
            "open_item_folder",
            "syncXmlGutter",
            "renderLogs",
            "applyPreset",
            "renderResultScreen",
            "[data-preset]",
            "#edits-grouping-modes",
            "syncActiveBookHeader",
            "clearPreview(true)",
            "if (state.activeId !== id) return;",
            "tickRunClock",
            "openGuideModal",
            "setGuideTab",
        ):
            self.assertIn(sym, js_text)
        self.assertNotIn('activeQ.status === "queued"', js_text)


class StudioV2EpubAndSchemaTests(unittest.TestCase):
    @staticmethod
    def _schema_issues(root) -> list[str]:
        issues: list[str] = []
        content_tags = {"p", "poem", "subtitle", "cite", "empty-line", "table"}

        def lname(t):
            return etree.QName(t).localname.lower() if isinstance(t, str) else ""

        def walk(el):
            children = list(el)
            tags = [lname(c.tag) for c in children]
            has_sec = "section" in tags
            has_blk = any(t in content_tags for t in tags)
            if has_sec and has_blk:
                issues.append(f"mixed:{lname(el.tag)}")
            if lname(el.tag) == "body" and has_blk:
                issues.append("direct_p_in_body")
            if lname(el.tag) == "section" and not "".join(el.itertext()).strip():
                issues.append("empty_section")
            for c in children:
                if lname(c.tag) in ("body", "section"):
                    walk(c)

        for b in root:
            if lname(b.tag) == "body":
                walk(b)
        return issues

    def test_parse_author_name_and_epub_v2_import(self):
        self.assertEqual(bc.parse_author_name("Николай Геннадьевич Грошев"), ("Николай", "Геннадьевич", "Грошев"))
        self.assertEqual(bc.parse_author_name("Грошев, Николай Геннадьевич"), ("Николай", "Геннадьевич", "Грошев"))
        self.assertEqual(bc.parse_author_name("Иван Петров"), ("Иван", "", "Петров"))
        self.assertEqual(bc.parse_author_name("Пушкин"), ("", "", "Пушкин"))

        # Реальный минимальный JPEG для обложки
        buf_img = io.BytesIO()
        Image.new("RGB", (64, 96), "#222222").save(buf_img, format="JPEG")
        cover_jpg = buf_img.getvalue()

        buf_zip = io.BytesIO()
        with zipfile.ZipFile(buf_zip, "w") as zf:
            zf.writestr(
                "META-INF/container.xml",
                '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                '<rootfiles><rootfile full-path="OPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
            )
            zf.writestr(
                "OPS/content.opf",
                '<?xml version="1.0" encoding="utf-8"?>'
                '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
                '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                '    <dc:title>Эволюция Хакайна</dc:title>'
                '    <dc:creator>Николай Геннадьевич Грошев</dc:creator>'
                '    <dc:description>&lt;p&gt;Возвращение сталкеров в Зону.&lt;/p&gt;</dc:description>'
                '    <dc:language>ru-RU</dc:language>'
                '    <meta name="cover" content="cover-img"/>'
                '  </metadata>'
                '  <manifest>'
                '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
                '    <item id="cover-img" href="images/my%20cover.jpg" media-type="image/jpeg"/>'
                '    <item id="p0" href="cover.xhtml" media-type="application/xhtml+xml"/>'
                '    <item id="p1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
                '    <item id="p2" href="ch2.xhtml" media-type="application/xhtml+xml"/>'
                '    <item id="p3" href="ch3.xhtml" media-type="application/xhtml+xml"/>'
                '    <item id="p4" href="ch4.xhtml" media-type="application/xhtml+xml"/>'
                '  </manifest>'
                '  <spine toc="ncx">'
                '    <itemref idref="p0"/><itemref idref="p1"/><itemref idref="p2"/><itemref idref="p3"/><itemref idref="p4"/>'
                '  </spine>'
                '</package>',
            )
            zf.writestr(
                "OPS/toc.ncx",
                '<?xml version="1.0" encoding="utf-8"?>'
                '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/">'
                '  <navMap>'
                '    <navPoint id="n1"><navLabel><text>Первый шаг</text></navLabel><content src="ch1.xhtml#id1"/></navPoint>'
                '    <navPoint id="n2"><navLabel><text>Пролог</text></navLabel><content src="ch1.xhtml#id2"/></navPoint>'
                '    <navPoint id="n3"><navLabel><text>1. Начало</text></navLabel><content src="ch2.xhtml"/></navPoint>'
                '  </navMap>'
                '</ncx>',
            )
            zf.writestr("OPS/images/my cover.jpg", cover_jpg)
            zf.writestr("OPS/cover.xhtml", "<html><body><img src='images/my%20cover.jpg'/></body></html>")
            zf.writestr(
                "OPS/ch1.xhtml",
                "<html><body><p><strong>Первый шаг</strong></p><p>Пролог</p><p>Тишина накрыла лагерь.</p></body></html>",
            )
            zf.writestr(
                "OPS/ch2.xhtml",
                "<html><body><p>1. Начало</p><p>Сталкер проверил дозиметр.</p></body></html>",
            )
            zf.writestr(
                "OPS/ch3.xhtml",
                "<html><body><p>Продолжение<!-- ignored --> первой главы<?test ignored?> из следующего файла.</p></body></html>",
            )
            zf.writestr(
                "OPS/ch4.xhtml",
                "<html><body><p>Примечания</p><p>1. Хакайна — имя.</p></body></html>",
            )

        fb2_xml = bc.convert_to_fb2_v2(buf_zip.getvalue(), "book.epub")
        root = etree.fromstring(fb2_xml.encode("utf-8"))

        self.assertEqual(self._schema_issues(root), [])
        self.assertEqual(root.findtext(".//{*}first-name"), "Николай")
        self.assertEqual(root.findtext(".//{*}middle-name"), "Геннадьевич")
        self.assertEqual(root.findtext(".//{*}last-name"), "Грошев")
        self.assertEqual(root.findtext(".//{*}book-title"), "Эволюция Хакайна")
        self.assertEqual(root.findtext(".//{*}lang"), "ru")
        ann_txt = "".join(root.find(".//{*}annotation").itertext()).strip()
        self.assertEqual(ann_txt, "Возвращение сталкеров в Зону.")

        cover_url = bc.extract_cover_data_url(root)
        self.assertIsNotNone(cover_url)
        self.assertTrue(cover_url.startswith("data:image/jpeg;base64,"))

        titles = [" ".join("".join(t.itertext()).split()) for t in root.findall(".//{*}body//{*}title")]
        self.assertEqual(titles, ["Первый шаг", "Пролог", "1. Начало", "Примечания"])

        # ch3.xhtml должен склеиться внутрь секции «1. Начало»
        secs = root.findall(".//{*}body/{*}section")
        sec_begin = next(s for s in secs if "1. Начало" in "".join(s.find("{*}title").itertext()))
        self.assertIn("Продолжение первой главы из следующего файла.", "".join(sec_begin.itertext()))

    def test_normalize_fb2_sections_strict_schema(self):
        broken_fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Схема</book-title></title-info></description>\n'
            '  <body>\n'
            '    <p>Прямой абзац в body.</p>\n'
            '    <section></section>\n'
            '    <section>\n'
            '      <section><p>Вложенная обёртка.</p></section>\n'
            '    </section>\n'
            '    <section>\n'
            '      <title><p>Глава</p></title>\n'
            '      <p>Первый текст.</p>\n'
            '      <section><title><p>Подглава</p></title><p>Второй текст.</p></section>\n'
            '      <p>Хвост после подглавы.</p>\n'
            '    </section>\n'
            '  </body>\n'
            '</FictionBook>'
        )
        root = etree.fromstring(broken_fb2.encode("utf-8"))
        changes = bc.normalize_fb2_sections(root)
        self.assertGreater(changes, 0)
        self.assertEqual(self._schema_issues(root), [])
        full_text = "".join(root.find("{*}body").itertext())
        for needle in ("Прямой абзац в body.", "Вложенная обёртка.", "Первый текст.", "Второй текст.", "Хвост после подглавы."):
            self.assertIn(needle, full_text)

    def test_heading_false_positive_filter(self):
        # Подменяем _ask_llm так, будто модель ошибочно вернула ВСЕ candidate_id из batch
        with _MockLLMServer(expected_key="k") as srv:
            fb2 = (
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
                '  <description><title-info><book-title>Фильтр</book-title><author><last-name>А</last-name></author></title-info></description>\n'
                '  <body>\n'
                '    <section>\n'
                '      <p>Пролог</p>\n'
                '      <p>Настоящий сталкер.</p>\n'
                '      <p>— Привет!</p>\n'
                '      <p>Эволюция Хакайна[1]</p>\n'
                '      <p>Два часа назад</p>\n'
                '      <p>Триумфальный поиск артефактов начинался!</p>\n'
                '      <p>Кстати!</p>\n'
                '      <p>5. Свободу Зоне!</p>\n'
                '      <p>И Выродок рядом.</p>\n'
                '      <p>Глава 2. Возвращение</p>\n'
                '      <p>Последний обычный текст.</p>\n'
                '    </section>\n'
                '  </body>\n'
                '</FictionBook>'
            )
            root = etree.fromstring(fb2.encode("utf-8"))
            engine = bc.FB2RepairEngineV2()
            cand_texts = [c.text for c in engine.collect_heading_candidates(root)]

            # Обычные точки/диалоги/сноски должны отсеиваться ещё в collect_heading_candidates
            self.assertNotIn("Настоящий сталкер.", cand_texts)
            self.assertNotIn("И Выродок рядом.", cand_texts)
            self.assertNotIn("— Привет!", cand_texts)
            self.assertNotIn("Эволюция Хакайна[1]", cand_texts)
            for must_have in ("Пролог", "Два часа назад", "5. Свободу Зоне!", "Глава 2. Возвращение"):
                self.assertIn(must_have, cand_texts)

            def _return_all_heading_ids(_client, _model, _system, user_msg, **_kw):
                payload = json.loads(user_msg)
                return {"heading_ids": [c["candidate_id"] for c in payload.get("candidates", [])]}

            engine._ask_llm = _return_all_heading_ids
            client = engine.make_client(srv.base_url, api_key="k")
            confirmed = engine.detect_headings(root, client, "dummy", apply_live=True)
            confirmed_texts = ["".join(el.itertext()).strip() for el in confirmed]
            engine.apply_headings(root, confirmed)

            titles = [" ".join("".join(t.itertext()).split()) for t in root.findall(".//{*}body//{*}title")]
            for bad in ("Кстати!", "Триумфальный поиск артефактов начинался!", "Настоящий сталкер.", "И Выродок рядом."):
                self.assertNotIn(bad, confirmed_texts)
                self.assertNotIn(bad, titles)
            for good in ("Пролог", "Два часа назад", "5. Свободу Зоне!", "Глава 2. Возвращение"):
                self.assertIn(good, titles)
            self.assertEqual(self._schema_issues(root), [])

    def test_heading_prefilter_limits_context_and_exclusions(self):
        long_ok = "А" * 140
        long_bad = "Б" * 141
        long_next = "Следующий текст " + ("с" * 90)
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Предфильтр</book-title><author><last-name>А</last-name></author></title-info></description>\n'
            '  <body>\n'
            '    <section>\n'
            '      <p>Пролог</p>\n'
            '      <title><p>Вложенный заголовок</p></title>\n'
            '      <epigraph><p>Эпиграф автора</p></epigraph>\n'
            '      <cite><p>Цитата великого</p></cite>\n'
            '      <p>— Диалог с тире</p>\n'
            '      <p>- Реплика дефис</p>\n'
            '      <p>продолжение реплики</p>\n'
            '      <p>Эволюция Хакайна[1]</p>\n'
            '      <p>Вопрос о смысле?</p>\n'
            f'      <p>{long_bad}</p>\n'
            f'      <p>{long_ok}</p>\n'
            '      <p>Тихий рассвет</p>\n'
            f'      <p>{long_next}</p>\n'
            '    </section>\n'
            '  </body>\n'
            '  <body name="notes"><section><p>Текст примечания</p></section></body>\n'
            '</FictionBook>'
        )
        root = etree.fromstring(fb2.encode("utf-8"))
        engine = bc.FB2RepairEngineV2()
        cands = engine.collect_heading_candidates(root)
        by_text = {c.text: c for c in cands}

        self.assertIn(long_ok, by_text)
        self.assertNotIn(long_bad, by_text)
        self.assertIn("Тихий рассвет", by_text)
        for excluded in (
            "Вложенный заголовок",
            "Эпиграф автора",
            "Цитата великого",
            "— Диалог с тире",
            "- Реплика дефис",
            "продолжение реплики",
            "Эволюция Хакайна[1]",
            "Вопрос о смысле?",
            "Текст примечания",
        ):
            self.assertNotIn(excluded, by_text)

        self.assertTrue(by_text["Пролог"].section_start)
        entry = by_text["Тихий рассвет"]
        self.assertFalse(entry.section_start)
        self.assertEqual(len(entry.before), 70)
        self.assertEqual(len(entry.after), 70)
        self.assertTrue(entry.after.startswith("Следующий текст"))

    def test_formal_headings_deterministic_without_ai(self):
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Формальные</book-title><author><last-name>А</last-name></author></title-info></description>\n'
            '  <body><section>\n'
            '    <p>Глава 1</p>\n'
            '    <p>Обычный завершённый абзац.</p>\n'
            '    <p>Пролог</p>\n'
            '    <p>Ещё один обычный текст.</p>\n'
            '  </section></body>\n'
            '</FictionBook>'
        )
        root = etree.fromstring(fb2.encode("utf-8"))
        engine = bc.FB2RepairEngineV2()
        calls = []

        def _forbidden(*_a, **_kw):
            calls.append(1)
            raise AssertionError("ИИ не должен вызываться для формальных заголовков")

        engine._ask_llm = _forbidden
        confirmed = engine.detect_headings(root, object(), "dummy", apply_live=True)
        self.assertEqual(calls, [])
        self.assertEqual(len(confirmed), 2)
        titles = [" ".join("".join(t.itertext()).split()) for t in root.findall(".//{*}body//{*}title")]
        self.assertIn("Глава 1", titles)
        self.assertIn("Пролог", titles)
        self.assertEqual(self._schema_issues(root), [])

    def test_no_ai_candidates_skips_request(self):
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Без кандидатов</book-title><author><last-name>А</last-name></author></title-info></description>\n'
            '  <body><section><p>Обычный завершённый абзац.</p></section></body>\n'
            '</FictionBook>'
        )
        root = etree.fromstring(fb2.encode("utf-8"))
        engine = bc.FB2RepairEngineV2()
        calls = []

        def _forbidden(*_a, **_kw):
            calls.append(1)
            raise AssertionError("Запрос к ИИ не должен выполняться без кандидатов")

        engine._ask_llm = _forbidden
        confirmed = engine.detect_headings(root, object(), "dummy", apply_live=True)
        self.assertEqual(calls, [])
        self.assertEqual(confirmed, [])

    def test_heading_unknown_candidate_id_ignored_and_indices_compat(self):
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>ID</book-title><author><last-name>А</last-name></author></title-info></description>\n'
            '  <body><section>\n'
            '    <p>Тихий вечер</p>\n'
            '    <p>Обычный завершённый абзац.</p>\n'
            '  </section></body>\n'
            '</FictionBook>'
        )
        root = etree.fromstring(fb2.encode("utf-8"))
        engine = bc.FB2RepairEngineV2()
        captured = {}

        def _unknown_id(_client, _model, _system, user_msg, **_kw):
            captured["payload"] = json.loads(user_msg)
            return {"heading_ids": ["999", "unknown-id"]}

        engine._ask_llm = _unknown_id
        confirmed = engine.detect_headings(root, object(), "dummy", apply_live=True)
        self.assertEqual(confirmed, [])
        self.assertEqual(root.findall(".//{*}body//{*}title"), [])
        req = captured["payload"]
        self.assertIn("candidates", req)
        self.assertEqual(
            set(req["candidates"][0]),
            {"candidate_id", "text", "before", "after", "section_start"},
        )
        self.assertLessEqual(len(req["candidates"][0]["before"]), 70)
        self.assertLessEqual(len(req["candidates"][0]["after"]), 70)

        # Обратная совместимость со старым форматом heading_indices.
        engine._ask_llm = lambda *_a, **_kw: {"heading_indices": [0]}
        confirmed2 = engine.detect_headings(root, object(), "dummy", apply_live=True)
        self.assertEqual(len(confirmed2), 1)
        titles = [" ".join("".join(t.itertext()).split()) for t in root.findall(".//{*}body//{*}title")]
        self.assertIn("Тихий вечер", titles)

    def test_deterministic_headings_fb2_passes_xsd(self):
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">\n'
            '  <description>\n'
            '    <title-info>\n'
            '      <genre>prose_classic</genre>\n'
            '      <author><first-name>Иван</first-name><last-name>Иванов</last-name></author>\n'
            '      <book-title>Проверка XSD</book-title>\n'
            '      <lang>ru</lang>\n'
            '    </title-info>\n'
            '    <document-info>\n'
            '      <author><first-name>Иван</first-name><last-name>Иванов</last-name></author>\n'
            '      <date>2024-01-01</date>\n'
            '      <id>heading-xsd-1</id>\n'
            '      <version>1.0</version>\n'
            '    </document-info>\n'
            '  </description>\n'
            '  <body><section>\n'
            '    <p>Глава 1</p>\n'
            '    <p>Обычный завершённый абзац.</p>\n'
            '    <p>Пролог</p>\n'
            '  </section></body>\n'
            '</FictionBook>'
        )
        root = etree.fromstring(fb2.encode("utf-8"))
        engine = bc.FB2RepairEngineV2()
        confirmed = engine.detect_headings(root, None, "", apply_live=True)
        self.assertEqual(len(confirmed), 2)
        self.assertEqual(self._schema_issues(root), [])
        ok, _xml, errors, fixed, _actions = fbs.validate_or_fix_xml(root, fallback_title="Проверка XSD")
        self.assertTrue(ok, errors)
        self.assertFalse(fixed)


class StudioV2TypographyProofreadCompareTests(unittest.TestCase):
    def test_typography_pass_safe_rules(self):
        sample = (
            "- Привет , как  дела ? У меня всё хо-\n"
            "рошо,даже пе-\nренос\u00ad исчез из-\nза дождя, по-\nрусски говорю! Он сказал:привет, "
            '"тест" занял 3,14 и длился до 12:30 на Royallib.com - ура!'
        )
        cleaned = bc.fix_typography_text(sample)
        self.assertTrue(cleaned.startswith("— Привет, как дела? У меня всё хорошо,"))
        self.assertIn("даже перенос исчез из-за дождя, по-русски говорю!", cleaned)
        self.assertIn("сказал: привет", cleaned)
        self.assertIn("«тест»", cleaned)
        self.assertIn("3,14", cleaned)
        self.assertIn("12:30", cleaned)
        self.assertIn("Royallib.com — ура!", cleaned)

        # Прогон в FB2-дереве
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Типографика</book-title></title-info></description>\n'
            '  <body><section><title><p>Глава , не трогать</p></title>'
            '    <p>- Текст  с ошибкой ,пробелом и "кавычками".</p>'
            '  </section></body>\n'
            '</FictionBook>'
        )
        root = etree.fromstring(fb2.encode("utf-8"))
        events = []
        eng = bc.FB2RepairEngineV2(on_event=events.append)
        stats = {"paragraphs_fixed": 0, "typography_fixed": 0}
        fixed = eng.fix_typography_pass(root, stats)
        self.assertEqual(fixed, 1)
        self.assertEqual(stats["typography_fixed"], 1)
        # title не должен изменяться iter_editable_paragraphs
        self.assertEqual(root.find(".//{*}title/{*}p").text, "Глава , не трогать")
        p_out = root.find(".//{*}body//{*}section/{*}p").text
        self.assertEqual(p_out, "— Текст с ошибкой, пробелом и «кавычками».")
        self.assertTrue(any(ev.get("kind") == "typography" and "<mark class=\"w-ins\">" in ev.get("after_html", "") for ev in events))

    def test_ai_proofread_live_and_hallucination_guard(self):
        with _MockLLMServer(expected_key="k") as srv, tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "proof.fb2"
            src.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
                '  <description><title-info><book-title>Корректура</book-title><author><last-name>А</last-name></author></title-info></description>\n'
                '  <body><section><title><p>Глава 1</p></title>\n'
                '    <p>Во дваре тихо падал снег а у крыльца стоял старый фанарь.</p>\n'
                '    <p>Большой длинный абзац который нехорошая модель попытается полностью обрезать до двух слов ради проверки защиты.</p>\n'
                '  </section></body>\n'
                '</FictionBook>',
                encoding="utf-8",
            )
            events = []
            previews = []
            eng = bc.FB2RepairEngineV2(
                on_event=events.append,
                on_preview=lambda stg, xml_s, _stats, hl="": previews.append((stg, hl)),
            )
            stats = eng.process_file(
                src,
                use_ai=True,
                base_url=srv.base_url,
                api_key="k",
                model="qwen-test-35b",
                fix_typography=False,
                ai_metadata=False,
                ai_headings=False,
                ai_ocr=False,
                ai_proofread=True,
                save_mode="sidecar",
            )
            self.assertEqual(stats["status"], "done")
            # Уверенная запятая ("снег а у" -> "снег, а у") применена автоматически, а опечатки ("дваре", "фанарь") ждут проверки!
            self.assertEqual(stats["text_corrected"], 1)
            self.assertEqual(stats["review_pending"], 2)
            fixed_txt = Path(stats["fixed_path"]).read_text(encoding="utf-8")
            self.assertIn("снег, а у крыльца", fixed_txt)
            self.assertIn("Во дваре", fixed_txt)
            self.assertIn("фанарь.", fixed_txt)
            self.assertIn("Большой длинный абзац", fixed_txt)
            self.assertNotIn("Кот прыгнул.", fixed_txt)

            pr_cards = [ev for ev in events if ev.get("type") == "edit" and ev.get("kind") == "proofread"]
            self.assertEqual(len(pr_cards), 3)
            self.assertEqual(sum(1 for c in pr_cards if c["decision"] == "accepted"), 1)
            self.assertEqual(sum(1 for c in pr_cards if c["decision"] == "pending"), 2)
            self.assertIn("Запятая перед союзом", [c["reason"] for c in pr_cards if c["decision"] == "accepted"][0])
            self.assertTrue(any("корректура" in stg.lower() for stg, _ in previews))

    def test_book_compare_html_and_live_paragraph_edit(self):
        orig_xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Книга</book-title></title-info></description>\n'
            '  <body><section><title><p>Глава</p></title>\n'
            '    <p>Привет мир , это старый текст &lt;tag&gt;.</p>\n'
            '    <p>Второй неизменный абзац.</p>\n'
            '    <p>Будущий заголовок</p>\n'
            '    <p>Последний абзац.</p>\n'
            '  </section></body>\n'
            '</FictionBook>'
        )
        curr_xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Книга</book-title></title-info></description>\n'
            '  <body><section><title><p>Глава</p></title>\n'
            '    <p>Привет мир, это новый текст &lt;tag&gt;.</p>\n'
            '    <p>Второй неизменный абзац.</p>\n'
            '  </section>\n'
            '  <section><title><p>Будущий заголовок</p></title>\n'
            '    <p>Последний абзац.</p>\n'
            '  </section></body>\n'
            '</FictionBook>'
        )
        o_root = etree.fromstring(orig_xml.encode("utf-8"))
        c_root = etree.fromstring(curr_xml.encode("utf-8"))
        cmp_res = bc.build_book_compare_html(o_root, c_root)
        # Изменение в 1 абзаце + повышение "Будущий заголовок" p -> h = минимум 2 изменения
        self.assertGreaterEqual(cmp_res["changed_count"], 2)
        self.assertIn('<mark class="w-del">', cmp_res["html"])
        self.assertIn('<mark class="w-ins">', cmp_res["html"])
        self.assertIn("Заголовок главы", cmp_res["html"])
        self.assertNotIn("<tag>", cmp_res["html"])
        self.assertIn("&lt;tag&gt;", cmp_res["html"])
        self.assertIn('data-p-idx="0"', cmp_res["html"])

        # Живое редактирование абзаца через WebBridge с сохранением <binary>
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "live.fb2"
            fp.write_text(_make_sample_fb2(title="Тест"), encoding="utf-8")
            bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
            add_res = bridge.add_paths([str(fp)])
            item_id = add_res["active_id"]
            self.assertIn("compare_html", add_res["preview"])

            edit_res = bridge.edit_paragraph(item_id, 1, "Полностью отредактированный вручную абзац.")
            self.assertTrue(edit_res["ok"])
            self.assertIn("Полностью отредактированный вручную абзац.", edit_res["reader_html"])
            self.assertIn("Полностью отредактированный вручную абзац.", edit_res["compare_html"])
            self.assertGreaterEqual(edit_res["compare_changed"], 1)

            save_res = bridge.save_item_edits(item_id)
            self.assertTrue(save_res["ok"])
            saved = Path(save_res["path"]).read_text(encoding="utf-8")
            self.assertIn("Полностью отредактированный вручную абзац.", saved)
            self.assertIn('id="cover.jpg"', saved)

        # Замер скорости build_book_compare_html на 6300 абзацах
        many_ps = "".join(f"<p>Абзац номер {i} художественного текста с разными словами.</p>" for i in range(6300))
        big_orig = etree.fromstring(f'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"><body><section>{many_ps}</section></body></FictionBook>'.encode("utf-8"))
        big_curr = etree.fromstring(f'<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"><body><section>{many_ps.replace("номер 10 ", "номер 10 исправлен ")}</section></body></FictionBook>'.encode("utf-8"))
        t0 = time.perf_counter()
        big_cmp = bc.build_book_compare_html(big_orig, big_curr, live_light=True)
        dt = time.perf_counter() - t0
        self.assertTrue(big_cmp["is_light"])
        self.assertLess(dt, 1.5)


class StudioV2SpeedupAndBackendSupportTests(unittest.TestCase):
    def test_fast_settings_and_no_think_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            store = bc.SettingsStoreV2(cfg)
            st = store.load()
            self.assertTrue(st["fast_no_think"])
            self.assertEqual(st["proofread_mode"], "smart")

            st2 = store.save({"fast_no_think": False, "proofread_mode": "invalid"})
            self.assertFalse(st2["fast_no_think"])
            self.assertEqual(st2["proofread_mode"], "smart")
            st3 = store.save({"proofread_mode": "full"})
            self.assertEqual(st3["proofread_mode"], "full")

        # 1) Локальный сервер принимает extra_body -> fast_no_think отправляет chat_template_kwargs
        aip.clear_reasoning_caches()
        with _MockLLMServer(expected_key="k") as srv:
            eng = bc.FB2RepairEngineV2()
            client = eng.make_client(srv.base_url, api_key="k")
            out = eng._ask_llm(client, "qwen", '{"heading_indices": []}', "0|Глава", no_think=True)
            self.assertEqual(out, {"heading_indices": [0]})
            self.assertFalse(srv.requests[0].get("chat_template_kwargs", {}).get("enable_thinking", True))
            self.assertNotIn("reasoning_effort", srv.requests[0])

        # 2) Сервер отклоняет unknown field -> поэтапный фоллбэк цепочки до полного удаления (none) и _no_think_supported=False
        aip.clear_reasoning_caches()
        with _MockLLMServer(expected_key="k", reject_no_think=True) as srv:
            eng = bc.FB2RepairEngineV2()
            client = eng.make_client(srv.base_url, api_key="k")
            out = eng._ask_llm(client, "qwen", '{"heading_indices": []}', "0|Глава", no_think=True)
            self.assertEqual(out, {"heading_indices": [0]})
            self.assertFalse(eng._no_think_supported)
            self.assertGreaterEqual(len(srv.requests), 3)
            self.assertNotIn("reasoning_effort", srv.requests[-1])
            self.assertNotIn("chat_template_kwargs", srv.requests[-1])

    def test_smart_prefilter_and_compact_patch_applier(self):
        self.assertFalse(bc.is_suspicious_paragraph_for_proofread(
            "Он медленно повернулся к окну, за которым уже сгущались осенние сумерки."
        ))
        self.assertFalse(bc.is_suspicious_paragraph_for_proofread(
            "— Что случилось? — тихо спросил напарник."
        ))
        self.assertTrue(bc.is_suspicious_paragraph_for_proofread(
            "У меня нет слов дружище!"
        ))
        self.assertTrue(bc.is_suspicious_paragraph_for_proofread(
            "Кажется сталкер всетаки решил вернутца назад в лагерь."
        ))
        self.assertTrue(bc.is_suspicious_paragraph_for_proofread(
            "Он присел на мягкую кровать стоящую посреди комнаты."
        ))
        self.assertTrue(bc.is_suspicious_paragraph_for_proofread(
            "Очень длинный фрагмент предложения без единого знака препинания в котором много разных слов подряд и снова слова."
        ))

        base = "И пошёл в лес и ещё раз пошёл в лес где стояла старая избушка."
        # Неоднозначный патч ("пошёл в" встречается 2 раза) пропускается, однозначный ("лес где") применяется!
        patched = bc.apply_compact_replacements(base, [
            ["пошёл в", "вышел из"],
            ["лес где", "лес, где"],
            ["полная галлюцинация которого нет", "абсолютно другой текст"],
        ])
        self.assertEqual(patched, "И пошёл в лес и ещё раз пошёл в лес, где стояла старая избушка.")

    def test_compact_proofread_smart_context_and_checkpoints(self):
        # 20 абзацев: часть «чистые», в 2 абзацах есть ошибки; batch_size=15 + компактные патчи + чекпоинт
        paras_xml = []
        for idx in range(20):
            if idx == 1:
                paras_xml.append("<p>Я пришёл что бы помочь другу в этом важном деле!</p>")
            elif idx == 18:
                paras_xml.append("<p>Кажется сталкер решил остаться и ждать утра.</p>")
            else:
                paras_xml.append(f"<p>Спокойный чистый абзац номер {idx}, в котором всё расставлено верно.</p>")
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Скорость</book-title><author><last-name>А</last-name></author></title-info></description>\n'
            '  <body>\n'
            '    <section><title><p>Глава 1. Начало</p></title>\n'
            f'      {"".join(paras_xml[:10])}\n'
            '    </section>\n'
            '    <section><title><p>Глава 2. Лагерь</p></title>\n'
            f'      {"".join(paras_xml[10:])}\n'
            '    </section>\n'
            '  </body>\n'
            '</FictionBook>'
        )

        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "speed_book.fb2"
            fp.write_text(fb2, encoding="utf-8")
            ckpt_dir = Path(tmp) / "ckpts"

            # Smart mode должен отобрать ТОЛЬКО 2 подозрительных абзаца (вместо 20!) -> 1 батч
            def smart_handler(user_msg, _payload):
                edits = []
                for line in user_msg.splitlines():
                    if "|" not in line:
                        continue
                    i_s, txt = line.split("|", 1)
                    if not i_s.isdigit():
                        continue
                    i_n = int(i_s)
                    if "что бы помочь" in txt:
                        edits.append({
                            "paragraph_id": i_n,
                            "before": "что бы",
                            "after": "чтобы",
                            "category": "слитно-раздельно",
                            "reason": "Союз «чтобы» слитно",
                        })
                    elif "Кажется сталкер" in txt:
                        edits.append({
                            "paragraph_id": i_n,
                            "before": "Кажется сталкер",
                            "after": "Кажется, сталкер",
                            "category": "пунктуация",
                            "reason": "Вводное слово",
                        })
                return {"edits": edits}

            events = []
            with _MockLLMServer(expected_key="k", proofread_handler=smart_handler) as srv:
                eng = bc.FB2RepairEngineV2(on_event=events.append)
                stats = eng.process_file(
                    fp,
                    use_ai=True,
                    base_url=srv.base_url,
                    api_key="k",
                    model="qwen-test",
                    fix_typography=False,
                    ai_metadata=False,
                    ai_headings=False,
                    ai_ocr=False,
                    ai_proofread=True,
                    proofread_mode="smart",
                    fast_no_think=True,
                    checkpoint_dir=ckpt_dir,
                )
                self.assertEqual(stats["status"], "done")
                self.assertEqual(stats["text_corrected"], 1)
                self.assertEqual(stats["review_pending"], 1)
                # Всего 1 LLM-запрос вместо 2! Вычитка при fast_no_think стартует с reasoning disabled / enable_thinking=False.
                self.assertEqual(len(srv.requests), 1)
                self.assertIsNone(srv.requests[0].get("reasoning_effort"))
                self.assertEqual(srv.requests[0].get("chat_template_kwargs"), {"enable_thinking": False})

            pr_cards = [ev for ev in events if ev.get("type") == "edit" and ev.get("kind") == "proofread"]
            self.assertEqual(len(pr_cards), 2)
            self.assertEqual(pr_cards[0]["decision"], "accepted")
            self.assertEqual(pr_cards[1]["decision"], "pending")
            self.assertEqual(pr_cards[0]["chapter"], "Глава 1. Начало")
            self.assertEqual(pr_cards[0]["p_idx"], 1)
            self.assertTrue(pr_cards[0]["revertible"])
            self.assertIn("номер 0", pr_cards[0]["context_before"])
            self.assertIn("номер 2", pr_cards[0]["context_after"])
            self.assertEqual(pr_cards[1]["chapter"], "Глава 2. Лагерь")
            self.assertEqual(pr_cards[1]["p_idx"], 18)
            self.assertFalse(bc.has_proofread_checkpoint(fp, checkpoint_dir=ckpt_dir))

            # Тест чекпоинтов при остановке перед 2-м батчем в режиме "full" (20 абзацев по 15 => 2 батча)
            stop_ev = threading.Event()

            def stop_on_second_batch(ev):
                if ev.get("type") == "batch" and ev.get("batch_idx") == 2:
                    stop_ev.set()

            with _MockLLMServer(expected_key="k", proofread_handler=smart_handler) as srv:
                eng1 = bc.FB2RepairEngineV2(stop_event=stop_ev, on_event=stop_on_second_batch)
                st_stop = eng1.process_file(
                    fp,
                    use_ai=True,
                    base_url=srv.base_url,
                    api_key="k",
                    model="qwen-test",
                    fix_typography=False,
                    ai_metadata=False,
                    ai_headings=False,
                    ai_ocr=False,
                    ai_proofread=True,
                    proofread_mode="full",
                    batch_size=15,
                    checkpoint_dir=ckpt_dir,
                )
                self.assertEqual(st_stop["status"], "stopped")
                self.assertEqual(len(srv.requests), 1)
                self.assertTrue(bc.has_proofread_checkpoint(fp, checkpoint_dir=ckpt_dir))

                # Перезапуск с чистого stop_event: должен доделать ТОЛЬКО батч 2 (1 запрос) и очистить чекпоинт!
                eng2 = bc.FB2RepairEngineV2()
                st_resume = eng2.process_file(
                    fp,
                    use_ai=True,
                    base_url=srv.base_url,
                    api_key="k",
                    model="qwen-test",
                    fix_typography=False,
                    ai_metadata=False,
                    ai_headings=False,
                    ai_ocr=False,
                    ai_proofread=True,
                    proofread_mode="full",
                    batch_size=15,
                    checkpoint_dir=ckpt_dir,
                )
                self.assertEqual(st_resume["status"], "done")
                self.assertEqual(st_resume["text_corrected"], 1)
                self.assertEqual(st_resume["review_pending"], 1)
                # Всего 2 запроса (1 до остановки + 1 после возобновления, не считая second-check, который отдельно)
                self.assertLessEqual(sum(1 for r in srv.requests if '"edits"' in r["messages"][0]["content"]), 2)
                self.assertFalse(bc.has_proofread_checkpoint(fp, checkpoint_dir=ckpt_dir))

    def test_web_bridge_size_and_accept_reject_individual_and_group(self):
        fb2 = _make_sample_fb2(title="Книга", include_cover=True, broken_link=False).replace(
            "<p>Обычный завершённый абзац.</p>",
            "<p>Абзац с пробелом ,до запятой.</p>\n<p>Ещё одна строка  с пробелами.</p>",
        )
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "decisions.fb2"
            fp.write_text(fb2, encoding="utf-8")
            bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
            add_res = bridge.add_paths([str(fp)])
            item_id = add_res["active_id"]
            self.assertGreater(add_res["queue"][0]["size_bytes"], 100)

            bridge.start_processing({
                "use_ai": False,
                "fix_encoding": True,
                "fix_structure": False,
                "fix_typography": True,
                "save_mode": "sidecar",
            }, force_lxml=True)

            t_end = time.monotonic() + 10.0
            edits = []
            done = False
            while time.monotonic() < t_end and not done:
                for ev in bridge.poll_events():
                    if ev.get("type") == "edit":
                        edits.append(ev["card"])
                    elif ev.get("type") == "run_done":
                        done = True
                time.sleep(0.03)
            self.assertTrue(done)
            typo_cards = [c for c in edits if c["kind"] == "typography" and c["revertible"]]
            self.assertEqual(len(typo_cards), 2)
            first_card = typo_cards[0]
            self.assertEqual(first_card["decision"], "accepted")

            # Отклоняем первую правку -> возвращается старый текст с пробелом перед запятой
            rej = bridge.set_edit_decision(item_id, first_card["id"], "rejected")
            self.assertTrue(rej["ok"])
            self.assertEqual(rej["card"]["decision"], "rejected")
            self.assertIn("Абзац с пробелом ,до запятой.", rej["editor_xml"] if "editor_xml" in rej else rej["preview"]["editor_xml"])

            # Принимаем её обратно -> возвращается исправленный текст
            acc = bridge.set_edit_decision(item_id, first_card["id"], "accepted")
            self.assertTrue(acc["ok"])
            self.assertEqual(acc["card"]["decision"], "accepted")
            self.assertIn("Абзац с пробелом, до запятой.", acc["preview"]["editor_xml"])

            # Массово отклоняем всю группу (chapter = first_card["chapter"])
            grp_rej = bridge.set_group_decision(item_id, first_card["chapter"], "rejected")
            self.assertTrue(grp_rej["ok"])
            self.assertEqual(grp_rej["updated"], 2)
            xml_after_grp = grp_rej["preview"]["editor_xml"]
            self.assertIn("Абзац с пробелом ,до запятой.", xml_after_grp)
            self.assertIn("Ещё одна строка  с пробелами.", xml_after_grp)

            # Сохраняем и проверяем, что <binary id="cover.jpg"> остался нетронутым
            save_res = bridge.save_item_edits(item_id)
            self.assertTrue(save_res["ok"])
            saved = Path(save_res["path"]).read_text(encoding="utf-8")
            self.assertIn('id="cover.jpg"', saved)
            self.assertIn("Абзац с пробелом ,до запятой.", saved)


class StudioV2PartAStage1Tests(unittest.TestCase):
    def test_repair_and_parse_json_resilience(self):
        # 1. <think> + ```json fence + trailing comma
        raw1 = (
            "<think>Проверяю текст...</think>\n"
            "```json\n"
            '{"edits": [{"paragraph_id": 0, "before": "что бы", "after": "чтобы", "category": "слитно-раздельно", "reason": "Слитно",},],}\n'
            "```"
        )
        d1 = pg.repair_and_parse_json(raw1)
        self.assertEqual(len(d1["edits"]), 1)
        self.assertEqual(d1["edits"][0]["after"], "чтобы")

        # 2. Сырой перенос строки внутри значения + обрезанная закрывающая скобка
        raw2 = 'Текст ответа:\n{"edits": [{"paragraph_id": 1, "before": "а", "after": "б", "category": "опечатка", "reason": "Опечатка\nв слове"}'
        d2 = pg.repair_and_parse_json(raw2)
        self.assertEqual(d2["edits"][0]["paragraph_id"], 1)

        # 3. Одинарные кавычки (Python-dict)
        raw3 = "{'edits': []}"
        self.assertEqual(pg.repair_and_parse_json(raw3), {"edits": []})

    def test_json_schema_fallback_recursive_split_and_human_logs(self):
        # 1. Автофоллбэк при 400 на json_schema
        with _MockLLMServer(expected_key="k", reject_json_schema=True) as srv:
            eng = bc.FB2RepairEngineV2()
            client = eng.make_client(srv.base_url, api_key="k")
            out = eng._ask_llm(
                client,
                "qwen",
                '"edits"',
                "0|Привет",
                json_schema=pg.PROOFREAD_JSON_SCHEMA,
                temperature=0.0,
            )
            self.assertIsNotNone(out)
            self.assertFalse(eng._json_schema_supported)
            self.assertIn("response_format", srv.requests[0])
            self.assertNotIn("response_format", srv.requests[1])

        # 2. Битый JSON при батче из 2 абзацев -> рекурсивный сплит 2 -> 1 + 1, чистые человеческие логи
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Сплит</book-title><author><last-name>А</last-name></author></title-info></description>\n'
            '  <body><section><title><p>Глава 1</p></title>\n'
            '    <p>Я пришёл что бы помочь другу в этом деле.</p>\n'
            '    <p>Второй сложный абзац который вызовет битый ответ модели.</p>\n'
            '  </section></body>\n'
            '</FictionBook>'
        )

        def flaky_handler(user_msg, _payload):
            lines = [ln for ln in user_msg.splitlines() if ln and ln[0].isdigit() and "|" in ln]
            if len(lines) >= 2 or any("Второй сложный" in ln for ln in lines):
                return "{{{ broken json not parseable"
            return {
                "edits": [{
                    "paragraph_id": 0,
                    "before": "что бы",
                    "after": "чтобы",
                    "category": "слитно-раздельно",
                    "reason": "Союз «чтобы» пишется слитно",
                }]
            }

        with _MockLLMServer(expected_key="k", proofread_handler=flaky_handler) as srv, tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "split.fb2"
            fp.write_text(fb2, encoding="utf-8")
            logs: list[str] = []
            events: list[dict] = []
            eng = bc.FB2RepairEngineV2(on_log=logs.append, on_event=events.append)
            stats = eng.process_file(
                fp,
                use_ai=True,
                base_url=srv.base_url,
                api_key="k",
                model="qwen-test",
                fix_typography=False,
                ai_metadata=False,
                ai_headings=False,
                ai_ocr=False,
                ai_proofread=True,
                proofread_mode="full",
            )
            self.assertEqual(stats["status"], "done")
            self.assertEqual(stats["text_corrected"], 1)
            fixed_xml = Path(stats["fixed_path"]).read_text(encoding="utf-8")
            self.assertIn("чтобы помочь другу", fixed_xml)

            log_entries = [ev for ev in events if ev.get("type") == "log_entry"]
            texts = " | ".join(e["text"] for e in log_entries)
            self.assertIn("ИИ ответил некорректно, повторяю запрос", texts)
            self.assertIn("Один абзац пропущен", texts)
            self.assertNotIn("Expecting", texts)
            self.assertNotIn("<binary>", texts)
            self.assertTrue(any(e.get("detail") for e in log_entries if "некорректно" in e["text"]))


class StudioV2PartAStage2GuardTests(unittest.TestCase):
    def test_veles_case_change_and_proper_nouns_blocked(self):
        para = "На замечание Велеса о неизбежности смерти, даже без этих пар, старик не смог дать пояснения."
        book_paras = [
            "Велес посмотрел на напарника и усмехнулся.",
            para,
            "За спиной Велеса тихо щёлкнул дозиметр Хакайна.",
            "Слова Хакайна звучали слишком серьёзно.",
        ]
        for use_pym in (True, False):
            morph = pg.RussianMorph(use_pymorphy=use_pym)
            protected, canonical = pg.extract_book_proper_nouns(book_paras, user_terms=["Сноркер"], morph=morph)
            self.assertIn("велеса", protected)
            self.assertIn("велес", protected)
            self.assertIn("хакайна", protected)
            self.assertIn("сноркер", protected)
            self.assertTrue(any("Велес" in c for c in canonical))

            # Кейс Велеса обязан блокироваться во всех категориях
            for cat in ("опечатка", "пунктуация", "слитно-раздельно"):
                ok, reason = pg.validate_atomic_edit(
                    para,
                    {
                        "paragraph_id": 0,
                        "before": "Велеса о",
                        "after": "Велес о",
                        "category": cat,
                        "reason": "Тест падежа",
                    },
                    protected,
                    morph=morph,
                )
                self.assertFalse(ok, f"Велеса->Велес прошёл в {cat} (pym={use_pym}): {reason}")

            # Обычные словоизменения (старика -> старик) тоже блокируются
            ok_inf, _ = pg.validate_atomic_edit(
                para,
                {
                    "paragraph_id": 0,
                    "before": "старик",
                    "after": "старика",
                    "category": "опечатка",
                    "reason": "Смена падежа",
                },
                protected,
                morph=morph,
            )
            self.assertFalse(ok_inf)

    def test_guard_all_rejection_rules_and_custom_dictionary(self):
        morph = pg.RussianMorph(use_pymorphy=True)
        protected, _ = pg.extract_book_proper_nouns(
            ["Тихий лес шумел.", "Он встретил Артемида у костра."],
            user_terms=["Зона"],
            morph=morph,
        )

        # 1. Не встречается ровно 1 раз -> блок
        p_dup = "Он пошёл в лес и ещё раз пошёл в лес вечером."
        self.assertFalse(pg.validate_atomic_edit(p_dup, {"before": "пошёл в лес", "after": "вышел в лес", "category": "опечатка", "reason": "x"}, protected, morph)[0])

        # 2. Числа и прямая речь -> блок; типографическое тире -> ок
        p_num = "— В 1986 году он пришёл - сказал «Петя» сюда и видел 3,14."
        self.assertFalse(pg.validate_atomic_edit(p_num, {"before": "1986", "after": "1987", "category": "опечатка", "reason": "число"}, protected, morph)[0])
        self.assertFalse(pg.validate_atomic_edit(p_num, {"before": "— В", "after": "В", "category": "типографика", "reason": "убрать тире"}, protected, morph)[0])
        self.assertFalse(pg.validate_atomic_edit(p_num, {"before": "«Петя»", "after": "Петя", "category": "пунктуация", "reason": "убрать кавычки"}, protected, morph)[0])
        self.assertTrue(pg.validate_atomic_edit(p_num, {"before": "пришёл - сказал", "after": "пришёл — сказал", "category": "типографика", "reason": "Тире"}, protected, morph)[0])

        # 3. Опечатка: реальная (не в словаре -> в словаре, Левенштейн <= 2) vs словарное/длинное/несуществующее слово
        p_typos = "Он видел фонарный столб, а затем пошёл домой и увидел стлакер на дороге к абракадабрававыа."
        self.assertTrue(pg.validate_atomic_edit(p_typos, {"before": "столб", "after": "столб", "category": "опечатка", "reason": "x"}, protected, morph)[0] is False)
        self.assertTrue(pg.validate_atomic_edit("Во дваре было тихо и спокойно.", {"before": "дваре", "after": "дворе", "category": "опечатка", "reason": "Опечатка"}, protected, morph)[0])
        self.assertFalse(pg.validate_atomic_edit(p_typos, {"before": "дороге", "after": "дороги", "category": "опечатка", "reason": "Смена падежа"}, protected, morph)[0])
        self.assertFalse(pg.validate_atomic_edit(p_typos, {"before": "стлакер", "after": "кварфл", "category": "опечатка", "reason": "Галлюцинация"}, protected, morph)[0])
        self.assertFalse(pg.validate_atomic_edit(p_typos, {"before": "абракадабрававыа", "after": "абракадабра", "category": "опечатка", "reason": "Длинно"}, protected, morph)[0])

        # 4. Пунктуация не меняет буквы, а >5% длины и >5 правок отклоняются
        p_long = "Я пришёл что бы помочь ему, но Велеса там уже не было, хотя солнце ещё стояло высоко над лесом."
        self.assertFalse(pg.validate_atomic_edit(p_long, {"before": "солнце ещё", "after": "солнце уже", "category": "пунктуация", "reason": "x"}, protected, morph)[0])
        self.assertTrue(pg.validate_atomic_edit(p_long, {"before": "что бы", "after": "чтобы", "category": "слитно-раздельно", "reason": "Слитно"}, protected, morph)[0])
        self.assertFalse(pg.validate_atomic_edit(p_long, {"before": "над лесом.", "after": "над большим тёмным лесом.", "category": "слитно-раздельно", "reason": "Вставка"}, protected, morph)[0])

        too_many = [{"before": f"x{i}", "after": f"y{i}", "category": "пунктуация", "reason": "r"} for i in range(6)]
        acc, rej = pg.filter_paragraph_edits(p_long, too_many, protected, morph=morph)
        self.assertEqual(acc, [])
        self.assertEqual(len(rej), 6)

        # 5. Пользовательский словарь через WebBridge сохраняется и защищает термин
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "dict_book.fb2"
            fp.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
                '  <description><title-info><book-title>Словарь</book-title><author><last-name>А</last-name></author></title-info></description>\n'
                '  <body><section><title><p>Глава 1</p></title>\n'
                '    <p>Он взял аномалкс и пошёл что бы найти выход к зоне.</p>\n'
                '  </section></body>\n'
                '</FictionBook>',
                encoding="utf-8",
            )
            bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
            saved_dict = bridge.save_custom_dictionary(["Аномалкс"])
            self.assertEqual(saved_dict["custom_terms"], ["Аномалкс"])
            add_r = bridge.add_paths([str(fp)])
            item_id = add_r["active_id"]
            d_info = bridge.get_book_dictionary(item_id)
            self.assertEqual(d_info["custom_terms"], ["Аномалкс"])

            def evil_and_good_handler(_u, _p):
                return {
                    "edits": [
                        {"paragraph_id": 0, "before": "аномалкс", "after": "аномалии", "category": "опечатка", "reason": "Порча термина"},
                        {"paragraph_id": 0, "before": "что бы", "after": "чтобы", "category": "слитно-раздельно", "reason": "Союз «чтобы» слитно"},
                    ]
                }

            with _MockLLMServer(expected_key="k", proofread_handler=evil_and_good_handler) as srv:
                bridge.save_settings({
                    "library_dir": str(Path(tmp) / "library-out"),
                    "base_url": srv.base_url, "api_key": "k", "model": "qwen-test",
                })
                bridge.test_connection(srv.base_url, "k", 5)
                bridge.start_processing({
                    "use_ai": True, "fix_typography": False, "fix_structure": False,
                    "ai_metadata": False, "ai_headings": False, "ai_ocr": False,
                    "ai_proofread": True, "proofread_mode": "full",
                })
                done_ev = None
                for _ in range(100):
                    evs = bridge.poll_events()
                    done_ev = next((e for e in evs if e.get("type") == "run_done"), None)
                    if done_ev:
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(done_ev)
                pv = bridge.select_item(item_id)
                self.assertIn("аномалкс", pv["editor_xml"])
                self.assertIn("чтобы найти выход", pv["editor_xml"])


class StudioV2PartAStage3Tests(unittest.TestCase):
    def test_confidence_punctuation_diff_and_sentence_extractor(self):
        # 1. Подсветка знака препинания вместе со словом без разделения «слово <mark>,</mark>»
        b_h, a_h = bc.render_inline_word_diff("будучи и внешне и внутри", "будучи и внешне, и внутри")
        self.assertIn('<mark class="w-del">внешне</mark>', b_h)
        self.assertIn('<mark class="w-ins">внешне,</mark>', a_h)
        self.assertNotIn('<mark class="w-ins">,</mark>', a_h)

        # 2. Уровни доверия confident vs review
        p1 = "Он пришёл что бы помочь, и в последствии вспомнил и лес и поле и реку."
        self.assertEqual(
            pg.classify_edit_confidence(p1, {"before": "что бы", "after": "чтобы", "category": "слитно-раздельно", "reason": "Слитно"}),
            "confident",
        )
        self.assertEqual(
            pg.classify_edit_confidence(p1, {"before": "в последствии", "after": "впоследствии", "category": "слитно-раздельно", "reason": "Слитно"}),
            "confident",
        )
        self.assertEqual(
            pg.classify_edit_confidence(p1, {"before": "поле и реку", "after": "поле, и реку", "category": "пунктуация", "reason": "Запятая при повторе «и»"}),
            "confident",
        )
        self.assertEqual(
            pg.classify_edit_confidence("Что бы ни случилось, держись.", {"before": "Что бы", "after": "Чтобы", "category": "слитно-раздельно", "reason": "Слитно"}),
            "review",
        )
        self.assertEqual(
            pg.classify_edit_confidence(
                "Он остановился подумать, что бы сделать с найденным ключом.",
                {"before": "что бы сделать", "after": "чтобы сделать", "category": "слитно-раздельно", "reason": "Слитно"},
            ),
            "review",
        )
        self.assertEqual(
            pg.classify_edit_confidence("Старый фанарь горел.", {"before": "фанарь", "after": "фонарь", "category": "опечатка", "reason": "Опечатка", "confidence": "low"}),
            "review",
        )

        # 3. Извлечение только изменённого предложения с «…»
        long_p = "Первое длинное предложение книги. Второе предложение со словом фанарь в углу комнаты. Третье заключительное предложение."
        sb, sa = pg.extract_changed_sentence(
            long_p,
            long_p.replace("фанарь", "фонарь"),
            "фанарь",
            "фонарь",
        )
        self.assertTrue(sb.startswith("… "))
        self.assertTrue(sb.endswith(" …"))
        self.assertNotIn("Первое", sb)
        self.assertNotIn("Третье", sa)
        self.assertIn("фонарь", sa)

    def test_pending_review_workflow_second_check_and_bulk_decision(self):
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Ревью</book-title><author><last-name>А</last-name></author></title-info></description>\n'
            '  <body><section><title><p>Глава 1</p></title>\n'
            '    <p>Он пришёл что бы увидеть старый фанарь и сомненый дом у дороги.</p>\n'
            '  </section></body>\n'
            '</FictionBook>'
        )

        def handler(_u, _p):
            return {
                "edits": [
                    {"paragraph_id": 0, "before": "что бы", "after": "чтобы", "category": "слитно-раздельно", "reason": "Союз «чтобы» слитно"},
                    {"paragraph_id": 0, "before": "фанарь", "after": "фонарь", "category": "опечатка", "reason": "Опечатка в слове «фонарь»", "confidence": "low"},
                    {"paragraph_id": 0, "before": "сомненый", "after": "сонный", "category": "опечатка", "reason": "Сомнительная замена", "confidence": "low"},
                ]
            }

        def verify_handler(user_msg, _p):
            if "«сомненый»" in user_msg:
                return {"allow": False, "reason": "Сомнительно по смыслу"}
            return {"allow": True, "reason": "Очевидная опечатка"}

        with _MockLLMServer(expected_key="k", proofread_handler=handler, verify_handler=verify_handler) as srv, tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "review.fb2"
            fp.write_text(fb2, encoding="utf-8")
            bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
            bridge.save_settings({
                "library_dir": str(Path(tmp) / "library-out"),
                "base_url": srv.base_url, "api_key": "k", "model": "qwen-test",
            })
            bridge.test_connection(srv.base_url, "k", 5)
            add_r = bridge.add_paths([str(fp)])
            item_id = add_r["active_id"]

            bridge.start_processing({
                "use_ai": True, "fix_typography": False, "fix_structure": False,
                "ai_metadata": False, "ai_headings": False, "ai_ocr": False,
                "ai_proofread": True, "proofread_mode": "full",
            })
            done_ev = None
            for _ in range(100):
                evs = bridge.poll_events()
                done_ev = next((e for e in evs if e.get("type") == "run_done"), None)
                if done_ev:
                    break
                time.sleep(0.05)
            self.assertIsNotNone(done_ev)
            pv = bridge.select_item(item_id)
            edits = pv["edits"]
            # 'сомненый->сонный' отсеяна 2-й проверкой; 'что бы->чтобы' accepted; 'фанарь->фонарь' pending!
            self.assertEqual(len(edits), 2)
            conf_card = next(c for c in edits if c["confidence"] == "confident")
            rev_card = next(c for c in edits if c["confidence"] == "review")
            self.assertEqual(conf_card["decision"], "accepted")
            self.assertEqual(rev_card["decision"], "pending")
            self.assertIn("чтобы увидеть", pv["editor_xml"])
            self.assertIn("фанарь", pv["editor_xml"])

            # Принимаем сомнительную правку — применяется ТОЛЬКО её спан, сохраняя "чтобы"!
            acc_rev = bridge.set_edit_decision(item_id, rev_card["id"], "accepted")
            self.assertTrue(acc_rev["ok"])
            self.assertIn("чтобы увидеть старый фонарь", acc_rev["preview"]["editor_xml"])
            self.assertEqual(acc_rev["preview"]["pending_review_count"], 0)

            # Отклоняем уверенную правку — "чтобы" возвращается в "что бы", но "фонарь" остаётся!
            rej_conf = bridge.set_edit_decision(item_id, conf_card["id"], "rejected")
            self.assertTrue(rej_conf["ok"])
            self.assertIn("что бы увидеть старый фонарь", rej_conf["preview"]["editor_xml"])

            # «Принять все уверенные» возвращает "чтобы" обратно за 1 шаг!
            bulk_acc = bridge.accept_confident_edits(item_id)
            self.assertTrue(bulk_acc["ok"])
            self.assertEqual(bulk_acc["updated"], 1)
            self.assertIn("чтобы увидеть старый фонарь", bulk_acc["preview"]["editor_xml"])


class StudioV2RegressionDatasetTests(unittest.TestCase):
    def test_regression_dataset_zero_false_auto_accepts(self):
        import run_proofread_regression as rpr

        res = rpr.run_offline_regression()
        self.assertGreaterEqual(res["total_paragraphs"], 50)
        self.assertTrue(res["veles_protected"])
        self.assertEqual(res["valid_rejected"], [])
        self.assertEqual(res["trap_false_auto_accepted"], [])
        self.assertGreaterEqual(res["valid_confident"], 18)


class StudioV2SpeedupTests(unittest.TestCase):
    def test_offline_confident_prepass_fixes_unambiguous_and_protects_traps(self):
        protected = {"велес", "велеса", "велесу"}
        para = "Мы всё таки успели из за дождя и незнаю, придёт ли кто нибудь от Велеса — врядли."
        edits = pg.find_offline_confident_edits(para, protected)
        pairs = {(e["before"], e["after"]) for e in edits}
        self.assertIn(("всё таки", "всё-таки"), pairs)
        self.assertIn(("из за", "из-за"), pairs)
        self.assertIn(("незнаю", "не знаю"), pairs)
        self.assertIn(("кто нибудь", "кто-нибудь"), pairs)
        self.assertIn(("врядли", "вряд ли"), pairs)

        # Сохранение заглавной буквы в начале фразы
        cap_edits = pg.find_offline_confident_edits("Из под стола выглянул кот.", set())
        self.assertEqual([(e["before"], e["after"]) for e in cap_edits], [("Из под", "Из-под")])

        # Ловушки с контекстом («что бы ни», «в последствии» и имя «Велеса») не трогаются офлайн-проходом
        trap_para = "Что бы ни случилось, Велеса ждать бесполезно — 1986 год прошёл."
        self.assertEqual(pg.find_offline_confident_edits(trap_para, protected), [])

    def test_smart_prefilter_catches_rare_oov_typos_and_trims_clean_clauses(self):
        paras = [
            "На краю площадки качался старый фанарь с треснувшим стеклом.",
            "На замечание Велеса о неизбежности смерти старик тихо кивнул.",
            "Хакайна улыбнулась. Хакайна кивнула. Хакайна ушла в коридор.",
        ]
        protected = {"велес", "велеса", "хакайна"}
        rare_oov = pg.build_rare_oov_set(paras, protected)
        self.assertIn("фанарь", rare_oov)
        self.assertNotIn("велеса", rare_oov)
        self.assertNotIn("хакайна", rare_oov)

        # Короткий абзац с опечаткой попадает в Умную вычитку через rare_oov_words
        self.assertTrue(
            bc.is_suspicious_paragraph_for_proofread(
                "Старый фанарь мигал.",
                rare_oov_words=rare_oov,
            )
        )
        # Чистая литературная фраза из 14 слов без опечаток, вводных и союзов больше не грузит ИИ
        clean_14 = "Высокие сосны тихо шумели на вершине песчаного холма над прозрачной северной лесной рекой вечером."
        self.assertFalse(bc.is_suspicious_paragraph_for_proofread(clean_14, rare_oov_words=rare_oov))

    def test_batch_context_deduplication_and_batch_second_check(self):
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Батч</book-title><author><last-name>А</last-name></author></title-info></description>\n'
            '  <body><section><title><p>Глава 1</p></title>\n'
            '    <p>Первый абзац рядом с Велесом в светлом коридоре.</p>\n'
            '    <p>Второй абзац видит старый фанарь и сомненый ящик.</p>\n'
            '    <p>Третий абзац спокойно завершает этот короткий эпизод.</p>\n'
            '  </section></body>\n'
            '</FictionBook>'
        )
        seen_proofread_prompts: list[str] = []
        verify_calls: list[str] = []

        def proofread_handler(user_msg, _p):
            seen_proofread_prompts.append(user_msg)
            return {
                "edits": [
                    {"paragraph_id": 1, "before": "фанарь", "after": "фонарь", "category": "опечатка", "reason": "Опечатка", "confidence": "low"},
                    {"paragraph_id": 1, "before": "сомненый", "after": "сонный", "category": "опечатка", "reason": "Сомнительно", "confidence": "low"},
                ]
            }

        def verify_handler(user_msg, _p):
            verify_calls.append(user_msg)
            return {
                "results": [
                    {"id": 0, "allow": True, "reason": "Очевидная опечатка"},
                    {"id": 1, "allow": False, "reason": "Меняет смысл"},
                ]
            }

        with _MockLLMServer(expected_key="k", proofread_handler=proofread_handler, verify_handler=verify_handler) as srv, tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "batch.fb2"
            fp.write_text(fb2, encoding="utf-8")
            bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
            bridge.save_settings({
                "library_dir": str(Path(tmp) / "library-out"),
                "base_url": srv.base_url, "api_key": "k", "model": "qwen-test", "batch_size": 25,
            })
            bridge.test_connection(srv.base_url, "k", 5)
            add_r = bridge.add_paths([str(fp)])
            item_id = add_r["active_id"]

            bridge.start_processing({
                "use_ai": True, "fix_typography": False, "fix_structure": False,
                "ai_metadata": False, "ai_headings": False, "ai_ocr": False,
                "ai_proofread": True, "proofread_mode": "full", "verify_review_edits": True,
            })
            done_ev = None
            for _ in range(100):
                evs = bridge.poll_events()
                done_ev = next((e for e in evs if e.get("type") == "run_done"), None)
                if done_ev:
                    break
                time.sleep(0.05)
            self.assertIsNotNone(done_ev)
            self.assertEqual(len(seen_proofread_prompts), 1)
            # В подряд идущих абзацах (0, 1, 2) одного батча НЕ должно быть лишнего дубля [контекст ... #1]
            self.assertNotIn("#1:", seen_proofread_prompts[0])
            # 2 сомнительные правки проверены ОДНИМ батч-запросом вместо 2 отдельных!
            self.assertEqual(len(verify_calls), 1)
            pv = bridge.select_item(item_id)
            self.assertEqual(len(pv["edits"]), 1)
            self.assertEqual(pv["edits"][0]["span_before"], "фанарь")

            # При verify_review_edits=False вторая проверка не вызывается вовсе
            verify_calls.clear()
            bridge.start_processing({
                "use_ai": True, "fix_typography": False, "fix_structure": False,
                "ai_metadata": False, "ai_headings": False, "ai_ocr": False,
                "ai_proofread": True, "proofread_mode": "full", "verify_review_edits": False,
            })
            for _ in range(100):
                evs = bridge.poll_events()
                if any(e.get("type") == "run_done" for e in evs):
                    break
                time.sleep(0.05)
            self.assertEqual(len(verify_calls), 0)

    def test_parallel_proofread_batches_deterministic_order(self):
        from lxml import etree

        paras_xml = "\n".join(
            f'    <p>Абзац номер {i}: на столе лежит крта для проверки батча.</p>'
            for i in range(45)
        )
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Параллель</book-title><author><last-name>А</last-name></author></title-info></description>\n'
            f'  <body><section><title><p>Глава 1</p></title>\n{paras_xml}\n  </section></body>\n'
            '</FictionBook>'
        )

        def pr_handler(user_msg, _p):
            edits = []
            for line in user_msg.splitlines():
                m = re.match(r"^(\d+)\|.*\bкрта\b", line)
                if m:
                    edits.append({
                        "paragraph_id": int(m.group(1)),
                        "before": "крта",
                        "confidence": "low",
                        "after": "карта",
                        "category": "опечатка",
                        "reason": "Опечатка",
                    })
            return {"edits": edits}

        with _MockLLMServer(expected_key="k", proofread_handler=pr_handler) as srv, tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "par.fb2"
            fp.write_text(fb2, encoding="utf-8")
            eng = bc.FB2RepairEngineV2()
            client = eng.make_client(srv.base_url, api_key="k", timeout=15.0)
            root = etree.parse(str(fp)).getroot()
            srv.slow_delay = 0.05
            fixed = eng.proofread_text(
                root,
                client,
                "qwen-test",
                batch_size=15,
                proofread_mode="full",
                concurrency=3,
                verify_review_edits=False,
                source_path=fp,
                checkpoint_dir=Path(tmp) / "ckpt",
            )
            self.assertEqual(fixed, 0)  # 'опечатка' -> review, ждёт проверки
            edit_evs = [e for e in []]  # verified via card emission with concurrency
            cards_out: list[dict] = []
            eng2 = bc.FB2RepairEngineV2(on_event=lambda e: cards_out.append(e) if e.get("type") == "edit" else None)
            eng2.proofread_text(
                etree.parse(str(fp)).getroot(),
                client,
                "qwen-test",
                batch_size=15,
                proofread_mode="full",
                concurrency=3,
                verify_review_edits=False,
                source_path=fp,
                checkpoint_dir=Path(tmp) / "ckpt",
            )
            p_indices = [c["p_idx"] for c in cards_out]
            self.assertEqual(len(p_indices), 45)
            self.assertEqual(p_indices, sorted(p_indices))
            self.assertFalse(bc.has_proofread_checkpoint(fp, checkpoint_dir=Path(tmp) / "ckpt"))


class StudioV2TelemetryTests(unittest.TestCase):
    def test_proofread_progress_weights_and_rich_telemetry_events(self):
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
            '  <description><title-info><book-title>Телеметрия</book-title><author><last-name>Автор</last-name></author></title-info></description>\n'
            '  <body><section><title><p>Глава 1. Проверка телеметрии</p></title>\n'
            '    <p>Он взял фонарь в руку и послушал старую историю о городе.</p>\n'
            '    <p>В темноте тускло светился фанарь, а вокруг было тихо. Замечание Велеса о том, что происходит, казалось тревожным и важным.</p>\n'
            '    <p>Ещё один длинный абзац для проверки разбиения батча с пометкой крта и заметным текстом.</p>\n'
            '  </section></body>\n'
            '</FictionBook>'
        )

        # Первый 2-абзацный батч возвращает битый JSON, чтобы проверить retry + split;
        # по одному абзацу возвращаем опечатку (уходит в review/verify) и ловушку Велеса (отсекается guard).
        def pr_handler(user_msg, _p):
            p_lines = [line for line in user_msg.splitlines() if re.match(r"^\d+\|", line)]
            if len(p_lines) > 1:
                return "{broken json without closing brace"
            edits = []
            for line in p_lines:
                m = re.match(r"^(\d+)\|", line)
                if not m:
                    continue
                pid = int(m.group(1))
                if "фанарь" in line:
                    edits.append({
                        "paragraph_id": pid,
                        "before": "фанарь",
                        "confidence": "low",
                        "after": "фонарь",
                        "category": "опечатка",
                        "reason": "Опечатка",
                    })
                if "Велеса" in line:
                    edits.append({
                        "paragraph_id": pid,
                        "before": "Велеса",
                        "after": "Велес",
                        "category": "опечатка",
                        "reason": "Опечатка падеж",
                    })
                if "крта" in line:
                    edits.append({
                        "paragraph_id": pid,
                        "before": "крта",
                        "confidence": "low",
                        "after": "карту",
                        "category": "опечатка",
                        "reason": "Опечатка",
                    })
            return {"edits": edits}

        def verify_handler(_user_msg, _p):
            return {
                "results": [
                    {"id": 0, "allow": True, "reason": "Опечатка"},
                    {"id": 1, "allow": True, "reason": "Опечатка"},
                ]
            }

        with _MockLLMServer(
            expected_key="k",
            proofread_handler=pr_handler,
            verify_handler=verify_handler,
        ) as srv, tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "telemetry.fb2"
            fp.write_text(fb2, encoding="utf-8")

            # 1) Проверяем низкоуровневые события движка и новые веса прогресса
            events: list[dict] = []
            progresses: list[float] = []
            eng = bc.FB2RepairEngineV2(
                on_progress=progresses.append,
                on_event=events.append,
            )
            stats = eng.process_file(
                fp,
                use_ai=True,
                base_url=srv.base_url,
                api_key="k",
                model="qwen-test",
                fix_encoding=True,
                fix_structure=True,
                fix_typography=True,
                ai_metadata=True,
                ai_headings=True,
                ai_ocr=True,
                ai_proofread=True,
                proofread_mode="full",
                batch_size=25,
                timeout=15,
                fast_no_think=True,
                save_mode="sidecar",
                verify_review_edits=True,
                concurrency=1,
            )
            self.assertGreaterEqual(int(stats.get("guard_rejected", 0)), 1)

            active_stages = [
                ev.get("stage_id")
                for ev in events
                if ev.get("type") == "stage" and ev.get("state") == "active"
            ]
            self.assertEqual(
                active_stages[:5],
                ["encoding", "structure", "ocr", "headings", "metadata"],
            )
            self.assertIn("proofread", active_stages)
            self.assertLess(active_stages.index("ocr"), active_stages.index("headings"))
            self.assertLess(active_stages.index("headings"), active_stages.index("metadata"))
            self.assertLess(active_stages.index("metadata"), active_stages.index("proofread"))

            first_pr_batch_idx = next(
                (idx for idx, ev in enumerate(events) if ev.get("type") == "batch" and ev.get("stage_id") == "proofread"),
                None,
            )
            self.assertIsNotNone(first_pr_batch_idx)
            # При включённой вычитке быстрые этапы занимают 0–18%, а первый батч стартует не выше 20%.
            pr_batch_ev = events[first_pr_batch_idx]
            self.assertEqual(pr_batch_ev.get("paragraphs_done"), 0)
            self.assertGreaterEqual(int(pr_batch_ev.get("paragraphs_in_batch") or 0), 2)
            self.assertEqual(pr_batch_ev.get("paragraphs_total"), pr_batch_ev.get("paragraphs_in_batch"))
            self.assertEqual(pr_batch_ev.get("chapter"), "Глава 1. Проверка телеметрии")
            self.assertTrue(any(0.16 <= p <= 0.20 for p in progresses))
            self.assertFalse(any(0.55 <= p <= 0.60 for p in progresses[:4]))
            for idx_p in range(len(progresses) - 1):
                self.assertLessEqual(
                    progresses[idx_p],
                    progresses[idx_p + 1] + 1e-9,
                    f"Progress went backwards: {progresses}",
                )
            self.assertNotIn(0.25, [round(p, 2) for p in progresses[:3]])

            done_ev = next((ev for ev in events if ev.get("type") == "batch_done" and ev.get("stage_id") == "proofread"), None)
            self.assertIsNotNone(done_ev)
            self.assertEqual(done_ev.get("paragraphs_done"), pr_batch_ev.get("paragraphs_total"))

            phases = {ev.get("phase") for ev in events if ev.get("type") == "ai_phase"}
            self.assertTrue({"prefill", "retry", "split", "verify"}.issubset(phases), f"Observed phases: {phases}")

            stream_evs = [ev for ev in events if ev.get("type") == "stream"]
            self.assertTrue(stream_evs)
            for sev in stream_evs:
                self.assertIn("phase", sev)
                self.assertIn("tokens", sev)
                self.assertIn("tok_per_sec", sev)
                self.assertIn("elapsed", sev)

            # 2) Проверяем, что WebBridge пробрасывает pct_exact, item_stats и ai_phase
            bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
            bridge.save_settings({
                "library_dir": str(Path(tmp) / "library-out"),
                "base_url": srv.base_url, "api_key": "k", "model": "qwen-test", "batch_size": 25,
            })
            bridge.test_connection(srv.base_url, "k", 5)
            bridge.add_paths([str(fp)])
            bridge.start_processing({
                "use_ai": True,
                "fix_encoding": True,
                "fix_structure": True,
                "fix_typography": True,
                "ai_metadata": False,
                "ai_headings": False,
                "ai_ocr": False,
                "ai_proofread": True,
                "proofread_mode": "full",
                "verify_review_edits": True,
            })
            bridge_evs: list[dict] = []
            for _ in range(120):
                batch_e = bridge.poll_events()
                bridge_evs.extend(batch_e)
                if any(e.get("type") == "run_done" for e in batch_e):
                    break
                time.sleep(0.05)
            prog_evs = [e for e in bridge_evs if e.get("type") == "progress"]
            self.assertTrue(prog_evs)
            self.assertTrue(any("pct_exact" in e and isinstance(e["pct_exact"], float) for e in prog_evs))
            stat_evs = [e for e in bridge_evs if e.get("type") == "stats" and isinstance(e.get("item_stats"), dict)]
            self.assertTrue(stat_evs)
            self.assertGreaterEqual(max(s["item_stats"].get("guard_rejected", 0) for s in stat_evs), 1)
            self.assertTrue(any(e.get("type") == "ai_phase" for e in bridge_evs))

    def test_runaway_loop_detection_max_tokens_and_nothink_fallback(self):
        # 1. Зацикленный стрим должен прерываться рано, включать temp>0 на повторе и передавать max_tokens;
        # 2. Локальная fast-цепочка gemma: local_ctk_false -> (400) effort_none -> (reasoning_ignored) effort_minimal;
        # 3. Распознаются маркеры мыслей Gemma 4 (delta.reasoning и <|thought|>).
        aip.clear_reasoning_caches()
        calls = {"n": 0}
        loop_block = '{"paragraph_id": 0, "before": "слово", "after": "слово,", "category": "пунктуация", "reason": "повтор"}, '

        def loop_then_gemma_handler(_user_msg, _payload):
            calls["n"] += 1
            if calls["n"] == 1:
                deltas = [{"content": '{"edits": ['}]
                # Генерируем 30 длинных повторяющихся чанков (~3300 символов) -> должно оборваться сильно раньше конца
                for _ in range(30):
                    deltas.append({"content": loop_block})
                deltas.append({"content": "]}"})
                return deltas
            # На повторе модель возвращает маркеры мыслей Gemma 4 + корректный JSON
            return [
                {"reasoning": "Проверяю пунктуацию в фразе. "},
                {"content": "<|thought|>Краткая мысль</|thought|>"},
                {"content": '{"edits": [{"paragraph_id": 0, "before": "крта", "after": "карта", "category": "опечатка", "reason": "Опечатка"}]}'},
            ]

        events: list[dict] = []
        with _MockLLMServer(
            expected_key="k",
            reject_chat_template_kwargs=True,
            proofread_handler=loop_then_gemma_handler,
        ) as srv:
            eng = bc.FB2RepairEngineV2(on_event=events.append)
            client = eng.make_client(srv.base_url, api_key="k", timeout=15.0)
            from lxml import etree
            xml = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
                '<body><section><title><p>Гл</p></title>'
                '<p>Длинный абзац в котором случайно написали крта вместо нормального слова.</p>'
                '</section></body></FictionBook>'
            )
            root = etree.fromstring(xml.encode("utf-8"))
            eng.proofread_text(
                root,
                client,
                "gemma-test",
                proofread_mode="full",
                fast_no_think=True,
                verify_review_edits=False,
            )

        # Локальная fast-цепочка: #0 local_ctk_false (400) -> #1 effort_none (runaway) ->
        # #2 effort_none (reasoning_ignored) -> #3 effort_minimal (успех). srv.requests содержит и отклонённые запросы.
        post_reqs = srv.requests
        self.assertEqual(len(post_reqs), 4)

        self.assertEqual(post_reqs[0].get("chat_template_kwargs"), {"enable_thinking": False})
        self.assertIsNone(post_reqs[0].get("reasoning_effort"))
        self.assertEqual(post_reqs[0].get("temperature"), 0.0)
        self.assertEqual(post_reqs[0].get("max_tokens"), 2048)

        self.assertEqual(post_reqs[1].get("reasoning_effort"), "none")
        self.assertNotIn("chat_template_kwargs", post_reqs[1])
        self.assertEqual(post_reqs[1].get("temperature"), 0.0)
        self.assertEqual(post_reqs[1].get("max_tokens"), 2048)

        self.assertEqual(post_reqs[2].get("reasoning_effort"), "none")
        self.assertNotIn("chat_template_kwargs", post_reqs[2])
        self.assertGreater(float(post_reqs[2].get("temperature", 0.0)), 0.0)
        self.assertEqual(post_reqs[2].get("max_tokens"), 2048)

        self.assertEqual(post_reqs[3].get("reasoning_effort"), "minimal")
        self.assertNotIn("chat_template_kwargs", post_reqs[3])
        self.assertGreater(float(post_reqs[3].get("temperature", 0.0)), 0.0)
        self.assertEqual(post_reqs[3].get("max_tokens"), 2048)

        stream_phases = [e for e in events if e.get("type") == "stream"]
        self.assertTrue(any(e.get("thinking") is True and e.get("phase") == "thinking" for e in stream_phases))
        retry_phases = [e for e in events if e.get("type") == "ai_phase" and e.get("phase") == "retry"]
        self.assertEqual(len(retry_phases), 2)

        runaway_ev = retry_phases[0]
        self.assertEqual(runaway_ev.get("reason_code"), "runaway")
        self.assertEqual(runaway_ev.get("attempt"), 1)
        self.assertEqual(runaway_ev.get("max_attempts"), 2)
        self.assertEqual(runaway_ev.get("reasoning_profile"), "effort_none")

        ignored_ev = retry_phases[1]
        self.assertEqual(ignored_ev.get("reason_code"), "reasoning_ignored")
        self.assertEqual(ignored_ev.get("attempt"), 2)
        self.assertEqual(ignored_ev.get("max_attempts"), 2)
        self.assertEqual(ignored_ev.get("from_profile"), "effort_none")
        self.assertEqual(ignored_ev.get("to_profile"), "effort_minimal")
        self.assertEqual(ignored_ev.get("reasoning_profile"), "effort_none")

    def test_extract_proper_nouns_filters_dialogue_stopwords(self):
        paragraphs = [
            "— Он опять пошёл туда, — сказал Велес и кивнул.",
            "— Не сейчас, — отозвалась Лиза. — Что ты хочешь от Велеса?",
            "— Но ведь Семён говорил иначе! Да, верно? Всё было не так.",
            "— Он молчит, — повторила Лиза, глядя на Семёна.",
            "— Не надо, Велес. Что это было? Но, может быть, всё обойдётся?",
            "- Так вот зачем Он приходил... Да, странно. Всё уже решено.",
            "Семён и Лиза пошли вслед за Велесом по мокрому коридору.",
        ]
        forms, auto_names = pg.extract_book_proper_nouns(paragraphs)
        for bad in ("он", "не", "что", "но", "да", "всё", "все", "так", "надо"):
            self.assertNotIn(bad, forms, f"Stopword leaked into protected forms: {bad}")
            self.assertFalse(any(n.lower() == bad for n in auto_names), f"Stopword leaked into auto_names: {bad} in {auto_names}")
        for good in ("велес", "велеса", "лиза", "семён"):
            self.assertTrue(good in forms or pg._norm_yo(good) in forms, f"Missing proper noun form: {good}")
        self.assertTrue(any("Велес" in n for n in auto_names))
        self.assertTrue(any("Лиза" in n for n in auto_names))
        self.assertTrue(any("Семён" in n or "Семен" in n for n in auto_names))


class StudioV2LibraryTests(unittest.TestCase):
    def test_library_paths_sanitization_author_folders_and_backup(self):
        import library_store as lib_store

        # 1. Санитизация запрещённых символов Windows, точек/пробелов и зарезервированных имён
        self.assertEqual(lib_store.sanitize_fs_name('  Иван: "Грозный"?/\\*<>|...  '), "Иван Грозный")
        self.assertEqual(lib_store.sanitize_fs_name("CON"), "_CON")
        self.assertEqual(lib_store.sanitize_fs_name("   ", fallback="Без автора"), "Без автора")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            lib_root = tmp_path / "LibraryRoot"
            src = tmp_path / "raw_drop" / "book_src.fb2"
            src.parent.mkdir(parents=True, exist_ok=True)
            original_content = (
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
                '  <description><title-info>'
                '    <book-title>Джин: "ЧАЭС"?</book-title>'
                '    <author><first-name>Николай</first-name><last-name>Грошев</last-name></author>'
                '  </title-info></description>\n'
                '  <body><section><title><p>Глава 1</p></title>'
                '    <p>Он пошёл к мосту ,и остановился.</p>'
                '  </section></body>\n'
                '</FictionBook>'
            )
            src.write_text(original_content, encoding="utf-8")

            bdir, out_p, bak_p = lib_store.resolve_library_book_paths(
                lib_root, author="Николай Грошев", title='Джин: "ЧАЭС"?', source_path=src
            )
            self.assertEqual(bdir, lib_root / "Николай Грошев" / "Джин ЧАЭС")
            self.assertEqual(out_p, bdir / "Джин ЧАЭС_fixed.fb2")
            self.assertEqual(bak_p, bdir / "backup" / "book_src.fb2")

            # Без автора -> папка «Без автора»
            bdir_anon, _, _ = lib_store.resolve_library_book_paths(
                lib_root, author="", title="Черновик", source_path=src
            )
            self.assertEqual(bdir_anon.parent.name, "Без автора")

            # Прогон через FB2RepairEngineV2(save_mode="library", library_dir=..., backup_source=True)
            eng = bc.FB2RepairEngineV2()
            st = eng.process_file(
                src,
                fix_encoding=True,
                fix_structure=False,
                fix_typography=True,
                ai_metadata=False,
                ai_headings=False,
                ai_ocr=False,
                ai_proofread=False,
                use_ai=False,
                save_mode="library",
                library_dir=lib_root,
                backup_source=True,
            )
            self.assertEqual(st["status"], "done")
            saved_out = Path(st["fixed_path"])
            saved_bak = Path(st["backup_path"])
            self.assertEqual(saved_out, out_p)
            self.assertEqual(saved_bak, bak_p)
            self.assertTrue(saved_out.is_file())
            self.assertTrue(saved_bak.is_file())
            self.assertEqual(saved_bak.read_text(encoding="utf-8"), original_content)
            self.assertIn("мосту, и остановился.", saved_out.read_text(encoding="utf-8"))

            # Повторный прогон при уже существующем бэкапе НЕ затирает первоначальный бэкап
            src.write_text(original_content.replace("остановился", "изменено_позже"), encoding="utf-8")
            st2 = eng.process_file(
                src,
                fix_encoding=True,
                fix_structure=False,
                fix_typography=True,
                ai_metadata=False,
                ai_headings=False,
                ai_ocr=False,
                ai_proofread=False,
                use_ai=False,
                save_mode="library",
                library_dir=lib_root,
                backup_source=True,
            )
            self.assertEqual(st2["status"], "done")
            self.assertIn("остановился", saved_bak.read_text(encoding="utf-8"))
            self.assertNotIn("изменено_позже", saved_bak.read_text(encoding="utf-8"))

    def test_library_store_session_roundtrip_and_review_resume(self):
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">\n'
            '  <description><title-info>'
            '    <book-title>Шёпот Зоны</book-title>'
            '    <author><first-name>Максим</first-name><last-name>Волков</last-name></author>'
            '    <coverpage><image l:href="#cover.jpg"/></coverpage>'
            '  </title-info></description>\n'
            '  <body><section><title><p>Глава 1</p></title>'
            '    <p>В коридоре тускло светился фанарь ,и тишина давила на уши.</p>'
            '  </section></body>\n'
            '  <binary id="cover.jpg" content-type="image/jpeg">ZmFrZWpwZw==</binary>\n'
            '</FictionBook>'
        )

        def pr_handler(_user_msg, _p):
            return {
                "edits": [
                    {
                        "paragraph_id": 0,
                        "before": "фанарь",
                        "confidence": "low",
                        "after": "фонарь",
                        "category": "опечатка",
                        "reason": "Опечатка",
                    }
                ]
            }

        with _MockLLMServer(expected_key="k", proofread_handler=pr_handler) as srv, tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = tmp_path / "app" / "settings.json"
            lib_out = tmp_path / "MyBooks"
            src = tmp_path / "in" / "whisper.fb2"
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_text(fb2, encoding="utf-8")

            bridge = wu.WebBridge(config_path=cfg_path)
            bridge.save_settings({
                "base_url": srv.base_url,
                "api_key": "k",
                "model": "qwen-test",
                "save_mode": "library",
                "library_dir": str(lib_out),
                "backup_source": True,
            })
            bridge.test_connection(srv.base_url, "k", 5)
            add_r = bridge.add_paths([str(src)])
            self.assertEqual(add_r["added"], 1)
            bridge.start_processing({
                "use_ai": True,
                "fix_encoding": True,
                "fix_structure": False,
                "fix_typography": True,
                "ai_metadata": False,
                "ai_headings": False,
                "ai_ocr": False,
                "ai_proofread": True,
                "proofread_mode": "full",
                "verify_review_edits": False,
                "save_mode": "library",
            })

            done_ev = None
            for _ in range(120):
                evs = bridge.poll_events()
                done_ev = next((e for e in evs if e.get("type") == "run_done"), None)
                if done_ev:
                    break
                time.sleep(0.05)
            self.assertIsNotNone(done_ev)

            # Этап 2: после обработки книга — черновик, файла в библиотеке ещё нет
            draft = bridge.get_library()["library"][0]
            self.assertFalse(draft["finalized"])
            self.assertFalse(lib_out.exists() and any(p.is_file() for p in lib_out.rglob("*")))
            # «Сохранить книгу» (спорная правка пока остаётся спорной — как прежнее «Сохранить сейчас»)
            fin = bridge.save_item_edits(add_r["active_id"], None, "library")
            self.assertTrue(fin["ok"], fin)

            lib_list = bridge.get_library()["library"]
            self.assertEqual(len(lib_list), 1)
            entry = lib_list[0]
            entry_id = entry["id"]
            self.assertEqual(entry["author"], "Максим Волков")
            self.assertEqual(entry["title"], "Шёпот Зоны")
            self.assertTrue(Path(entry["output_path"]).is_file())
            self.assertTrue(Path(entry["backup_path"]).is_file())
            self.assertEqual(Path(entry["output_path"]).parent, lib_out / "Максим Волков" / "Шёпот Зоны")
            self.assertEqual(entry["pending_review_count"], 1)
            self.assertGreaterEqual(entry["accepted_count"], 1)

            # Имитируем перезапуск приложения: создаём новый WebBridge на том же cfg_path
            bridge2 = wu.WebBridge(config_path=cfg_path)
            init2 = bridge2.get_initial_state()
            self.assertEqual(len(init2["library"]), 1)
            self.assertTrue(init2["library"][0]["output_exists"])
            self.assertTrue(init2["library"][0]["backup_exists"])

            opened = bridge2.open_from_library(entry_id)
            self.assertTrue(opened["ok"])
            new_item_id = opened["active_id"]
            pv = opened["preview"]
            self.assertTrue(pv["validation"]["ok"])
            self.assertIn("фонарь", " ".join(c.get("span_after", "") for c in pv["edits"]))
            self.assertGreater(len(pv.get("compare_html") or ""), 20)

            # Принимаем спорную правку и убеждаемся, что pending_review_count обновился на диске
            rev_card = next(c for c in pv["edits"] if c["decision"] == "pending")
            dec_res = bridge2.set_edit_decision(new_item_id, rev_card["id"], "accepted")
            self.assertTrue(dec_res["ok"])
            save_res = bridge2.save_item_edits(new_item_id, None, "library")
            self.assertTrue(save_res["ok"])
            self.assertEqual(Path(save_res["path"]), Path(entry["output_path"]))
            self.assertIn("фонарь", Path(entry["output_path"]).read_text(encoding="utf-8"))

            bridge3 = wu.WebBridge(config_path=cfg_path)
            entry3 = bridge3.get_library()["library"][0]
            self.assertEqual(entry3["pending_review_count"], 0)

            # Удаление с полки НЕ удаляет готовую книгу и бэкап с диска!
            rm_res = bridge3.remove_library_entry(entry_id)
            self.assertTrue(rm_res["ok"])
            self.assertEqual(bridge3.get_library()["library"], [])
            self.assertTrue(Path(entry["output_path"]).is_file())
            self.assertTrue(Path(entry["backup_path"]).is_file())


class BackgroundLibraryReviewTests(unittest.TestCase):
    def test_review_and_save_other_library_book_while_processing(self):
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">\n'
            '  <description><title-info>'
            '    <book-title>Готовая книга</book-title>'
            '    <author><first-name>Максим</first-name><last-name>Волков</last-name></author>'
            '  </title-info></description>\n'
            '  <body><section><title><p>Глава 1</p></title>'
            '    <p>В коридоре тускло светился фанарь ,и тишина давила на уши.</p>'
            '  </section></body>\n'
            '</FictionBook>'
        )

        def pr_handler(_user_msg, _p):
            return {
                "edits": [{
                    "paragraph_id": 0,
                    "before": "фанарь",
                    "confidence": "low",
                    "after": "фонарь",
                    "category": "опечатка",
                    "reason": "Опечатка",
                }]
            }

        with _MockLLMServer(expected_key="k", proofread_handler=pr_handler) as srv, tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "app" / "settings.json"
            lib_out = root / "MyBooks"
            src_b = root / "in" / "ready.fb2"
            src_a = root / "in" / "active.fb2"
            src_b.parent.mkdir(parents=True, exist_ok=True)
            src_b.write_text(fb2, encoding="utf-8")
            src_a.write_text(fb2.replace("Готовая книга", "Активная книга"), encoding="utf-8")

            first = wu.WebBridge(config_path=cfg)
            first.save_settings({
                "base_url": srv.base_url,
                "api_key": "k",
                "model": "qwen-test",
                "save_mode": "library",
                "library_dir": str(lib_out),
                "backup_source": True,
            })
            first.test_connection(srv.base_url, "k", 5)
            first.add_paths([str(src_b)])
            first.start_processing({
                "use_ai": True,
                "fix_encoding": True,
                "fix_structure": False,
                "fix_typography": True,
                "ai_metadata": False,
                "ai_headings": False,
                "ai_ocr": False,
                "ai_proofread": True,
                "proofread_mode": "full",
                "verify_review_edits": False,
                "save_mode": "library",
            })
            done_ev = None
            for _ in range(160):
                done_ev = next((e for e in first.poll_events() if e.get("type") == "run_done"), None)
                if done_ev:
                    break
                time.sleep(0.05)
            self.assertIsNotNone(done_ev)
            entry_b = first.get_library()["library"][0]
            entry_b_id = entry_b["id"]

            bridge = wu.WebBridge(config_path=cfg)
            bridge.add_paths([str(src_a)])
            item_a = bridge._queue[0]
            item_a_id = item_a["id"]
            bridge._save_item_to_library(item_a)
            entry_a_id = str(item_a.get("library_id") or "")
            self.assertTrue(entry_a_id)

            stop_marks = threading.Event()
            ticks = {"n": 0}

            def fake_active_worker():
                while not stop_marks.wait(0.01):
                    ticks["n"] += 1
                    time.sleep(0.002)
                bridge._running = False
                with bridge._update_lock:
                    bridge._run_item_ids.clear()

            bridge._running = True
            with bridge._update_lock:
                bridge._run_item_ids = {item_a_id}
            worker = threading.Thread(target=fake_active_worker, daemon=True)
            worker.start()
            self.addCleanup(stop_marks.set)
            self.addCleanup(worker.join, 2)

            active_before = ticks["n"]
            opened = bridge.open_from_library(entry_b_id, review_only=True)
            self.assertTrue(opened["ok"], opened)
            self.assertTrue(opened["review_only"])
            self.assertEqual(opened["active_id"], item_a_id)
            self.assertEqual(bridge._active_id, item_a_id)
            review_id = opened["review_item"]["id"]
            self.assertNotEqual(review_id, item_a_id)
            self.assertNotIn(review_id, [it["id"] for it in bridge._queue])
            self.assertTrue(opened["preview"]["ok"])

            lib_now = {e["id"]: e for e in bridge.get_library()["library"]}
            self.assertTrue(lib_now[entry_a_id].get("is_processing"))
            self.assertFalse(lib_now[entry_b_id].get("is_processing"))

            pending = next((c for c in opened["preview"]["edits"] if c.get("decision") == "pending"), None)
            self.assertIsNotNone(pending)
            dec = bridge.set_edit_decision(review_id, pending["id"], "accepted")
            self.assertTrue(dec["ok"], dec)
            saved = bridge.save_item_edits(review_id, None, "library")
            self.assertTrue(saved["ok"], saved)

            tick_deadline = time.monotonic() + 1.0
            while ticks["n"] <= active_before and time.monotonic() < tick_deadline:
                time.sleep(0.005)
            self.assertGreater(ticks["n"], active_before)
            self.assertTrue(bridge._running)

            blocked_edit = bridge.set_edit_decision(item_a_id, "any", "accepted")
            self.assertFalse(blocked_edit["ok"])
            self.assertIn("обработки", blocked_edit["message"])
            blocked_xml = bridge.live_edit_xml(item_a_id, "<FictionBook/>")
            self.assertFalse(blocked_xml["ok"])
            blocked_remove = bridge.remove_library_entry(entry_a_id)
            self.assertFalse(blocked_remove["ok"])
            self.assertIn("обрабатывается", blocked_remove["message"])

            stop_marks.set()
            worker.join(timeout=2)
            self.assertFalse(bridge._running)


class StudioV2CloudProvidersAndCostTests(unittest.TestCase):
    def test_provider_url_catalog_pricing_and_cost_calculator(self):
        import ai_providers as aip

        self.assertEqual(aip.infer_provider_from_url("https://openrouter.ai/api/v1"), "openrouter")
        self.assertEqual(aip.infer_provider_from_url("https://generativelanguage.googleapis.com/v1beta/openai"), "google")
        self.assertEqual(aip.infer_provider_from_url("http://127.0.0.1:1337/v1"), "local")
        self.assertEqual(aip.normalize_provider_url("openrouter", "openrouter.ai"), "https://openrouter.ai/api/v1")
        self.assertEqual(
            aip.normalize_provider_url("google", "https://generativelanguage.googleapis.com"),
            "https://generativelanguage.googleapis.com/v1beta/openai",
        )

        # OpenRouter catalog parsing
        or_items = aip._parse_models_payload(
            {
                "data": [
                    {
                        "id": "google/gemini-2.5-flash",
                        "name": "Google: Gemini 2.5 Flash",
                        "context_length": 1048576,
                        "pricing": {"prompt": "0.0000003", "completion": "0.0000025"},
                    },
                    {
                        "id": "qwen/qwen3-coder:free",
                        "name": "Qwen3 Free",
                        "pricing": {"prompt": "0", "completion": "0"},
                    },
                ]
            },
            "openrouter",
            "https://openrouter.ai/api/v1",
        )
        self.assertEqual(len(or_items), 2)
        gm = next(x for x in or_items if x["id"] == "google/gemini-2.5-flash")
        self.assertAlmostEqual(gm["input_per_1m"], 0.30, places=5)
        self.assertAlmostEqual(gm["output_per_1m"], 2.50, places=5)
        self.assertEqual(gm["price_source"], "api")

        # Google native catalog fallback parsing
        g_items = aip._parse_models_payload(
            {
                "models": [
                    {
                        "name": "models/gemini-3.8-flash",
                        "displayName": "Gemini 3.8 Flash",
                        "supportedGenerationMethods": ["generateContent", "countTokens"],
                        "inputTokenLimit": 1000000,
                    },
                    {
                        "name": "models/text-embedding-004",
                        "displayName": "Embedding",
                        "supportedGenerationMethods": ["embedContent"],
                    },
                ]
            },
            "google",
            "https://generativelanguage.googleapis.com/v1beta/openai",
        )
        self.assertEqual([x["id"] for x in g_items], ["gemini-3.8-flash"])
        self.assertAlmostEqual(g_items[0]["input_per_1m"], 0.75, places=5)
        self.assertAlmostEqual(g_items[0]["output_per_1m"], 3.75, places=5)
        self.assertEqual(g_items[0]["price_source"], "catalog")

        # Cost math: cached tokens get 90% input discount; local -> $0.00; unknown -> None
        pricing = aip.resolve_model_pricing("google", "gemini-3.8-flash")
        cost = aip.calculate_cost_usd(2000, 500, pricing, cached_tokens=1000)
        # (1000*0.75 + 1000*0.075 + 500*3.75) / 1e6 = 2700 / 1e6 = 0.0027
        self.assertAlmostEqual(cost, 0.0027, places=6)
        self.assertEqual(aip.format_cost_usd(cost), "$0.0027")

        local_pricing = aip.resolve_model_pricing("local", "qwen3-35b", base_url="http://127.0.0.1:1337/v1")
        self.assertEqual(aip.calculate_cost_usd(5000, 1000, local_pricing), 0.0)
        self.assertEqual(aip.format_cost_usd(0.0, is_local=True), "$0.00 (локально)")

        unk_pricing = aip.resolve_model_pricing("custom", "brand-new-unknown-model", base_url="https://api.example.com/v1")
        self.assertIsNone(aip.calculate_cost_usd(1000, 100, unk_pricing))
        self.assertEqual(aip.format_cost_usd(None), "тариф неизвестен")

    def test_settings_migration_provider_isolation_and_e2e_usage_cost(self):
        import ai_providers as aip
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cfg_path = tmp_dir / "settings.json"
            # Legacy v2.4 config pointing at OpenRouter
            cfg_path.write_text(
                json.dumps({
                    "base_url": "https://openrouter.ai/api/v1",
                    "api_key": "sk-or-legacy",
                    "model": "google/gemini-2.5-flash",
                }),
                encoding="utf-8",
            )
            store = bc.SettingsStoreV2(cfg_path)
            loaded = store.load()
            self.assertEqual(loaded["active_provider"], "openrouter")
            self.assertEqual(loaded["providers"]["openrouter"]["api_key"], "sk-or-legacy")
            self.assertEqual(loaded["providers"]["openrouter"]["model"], "google/gemini-2.5-flash")

            # Live HTTP server mimicking OpenRouter /models with pricing + streaming usage
            seen_headers = []
            seen_requests = []

            class _CloudMockHandler(BaseHTTPRequestHandler):
                def log_message(self, format, *args):
                    pass

                def do_GET(self):
                    seen_headers.append(dict(self.headers))
                    if self.path.endswith("/models"):
                        body = json.dumps({
                            "data": [
                                {
                                    "id": "google/gemini-3.8-flash",
                                    "name": "Gemini 3.8 Flash",
                                    "context_length": 1000000,
                                    "pricing": {"prompt": "0.00000075", "completion": "0.00000375"},
                                },
                                {
                                    "id": "openai/gpt-4o-mini",
                                    "name": "GPT-4o mini",
                                    "pricing": {"prompt": "0.00000015", "completion": "0.00000060"},
                                },
                            ]
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    self.send_response(404)
                    self.end_headers()

                def do_POST(self):
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    raw = self.rfile.read(length).decode("utf-8", errors="replace")
                    req_obj = json.loads(raw)
                    seen_requests.append((dict(self.headers), req_obj))

                    reply_json = json.dumps({
                        "edits": [
                            {
                                "paragraph_id": 0,
                                "before": "что бы успеть",
                                "after": "чтобы успеть",
                                "category": "слитно-раздельно",
                                "reason": "Слитно",
                            }
                        ]
                    }, ensure_ascii=False)
                    chunks = [
                        {"choices": [{"delta": {"content": reply_json}, "finish_reason": None}]},
                        {
                            "choices": [{"delta": {}, "finish_reason": "stop"}],
                            "usage": {
                                "prompt_tokens": 2000,
                                "completion_tokens": 500,
                                "prompt_tokens_details": {"cached_tokens": 1000},
                            },
                        },
                    ]
                    sse = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks) + "data: [DONE]\n\n"
                    data = sse.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

            srv = HTTPServer(("127.0.0.1", 0), _CloudMockHandler)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                srv_url = f"http://127.0.0.1:{srv.server_port}/api/v1"
                bridge = wu.WebBridge(config_path=cfg_path)

                # Configure Google separately first and ensure OpenRouter key stays isolated
                g_res = bridge.save_provider_config("google", {"api_key": "AIza-secret", "model": "gemini-2.5-flash"})
                self.assertTrue(g_res["ok"])
                self.assertEqual(g_res["settings"]["providers"]["openrouter"]["api_key"], "sk-or-legacy")
                self.assertEqual(g_res["settings"]["providers"]["google"]["api_key"], "AIza-secret")

                # Connect OpenRouter to our mock HTTP server
                conn = bridge.test_connection(srv_url, "sk-or-live", 5, provider_id="openrouter")
                self.assertTrue(conn["ok"])
                self.assertEqual(conn["provider_id"], "openrouter")
                self.assertIn("google/gemini-3.8-flash", conn["models"])
                # Active model fallback or explicit quick selection
                qsel = bridge.select_quick_model("openrouter", "google/gemini-3.8-flash")
                self.assertTrue(qsel["ok"])
                self.assertEqual(qsel["active_pricing"]["input_per_1m"], 0.75)

                bridge.save_settings({"library_dir": str(tmp_dir / "library-out")})
                src = tmp_dir / "cloud_book.fb2"
                src.write_text(
                    '<?xml version="1.0" encoding="utf-8"?>\n'
                    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
                    '  <description><title-info><book-title>Облачная книга</book-title>'
                    '<author><first-name>Иван</first-name><last-name>Петров</last-name></author></title-info></description>\n'
                    '  <body><section><title><p>Глава 1</p></title><p>Семён бежал, что бы успеть до темноты.</p></section></body>\n'
                    '</FictionBook>\n',
                    encoding="utf-8",
                )
                bridge.add_paths([str(src)])
                bridge.start_processing({
                    "use_ai": True,
                    "fix_encoding": True,
                    "fix_structure": False,
                    "fix_typography": False,
                    "ai_metadata": False,
                    "ai_headings": False,
                    "ai_ocr": False,
                    "ai_proofread": True,
                    "proofread_mode": "full",
                    "verify_review_edits": False,
                    "save_mode": "library",
                })

                evs_all = []
                done_ev = None
                for _ in range(120):
                    evs = bridge.poll_events()
                    evs_all.extend(evs)
                    done_ev = next((e for e in evs if e.get("type") == "run_done"), None)
                    if done_ev:
                        break
                    time.sleep(0.05)

                self.assertIsNotNone(done_ev)
                usage_evs = [e for e in evs_all if e.get("type") == "usage"]
                self.assertTrue(len(usage_evs) >= 1)
                ai_u = done_ev.get("ai_usage") or {}
                self.assertEqual(ai_u["prompt_tokens"], 2000)
                self.assertEqual(ai_u["completion_tokens"], 500)
                self.assertEqual(ai_u["cached_tokens"], 1000)
                self.assertAlmostEqual(ai_u["cost_usd"], 0.0027, places=6)
                self.assertFalse(ai_u["is_local"])

                # Library entry also persists usage summary
                lib_entry = bridge.get_library()["library"][0]
                self.assertAlmostEqual(lib_entry["ai_usage"]["cost_usd"], 0.0027, places=6)
            finally:
                srv.shutdown()
                srv.server_close()


class _FakeHttpStatusError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class StudioV2ReasoningControlTests(unittest.TestCase):
    """Тесты адаптивного управления рассуждениями, HTTP 400 фолбэка, обрезания и reasoning_tokens."""

    def setUp(self):
        aip.clear_reasoning_caches()

    def tearDown(self):
        aip.clear_reasoning_caches()

    @staticmethod
    def _make_capturing_client(base_url: str, responder):
        calls: list[dict] = []

        def _create(**call_kw):
            calls.append(copy.deepcopy(call_kw))
            return responder(call_kw, calls)

        client = SimpleNamespace(
            base_url=base_url,
            timeout=30.0,
            chat=SimpleNamespace(completions=SimpleNamespace(create=_create)),
        )
        return client, calls

    @staticmethod
    def _ok_resp(content: str, *, finish_reason: str = "stop", prompt_tokens: int = 100, completion_tokens: int = 40, reasoning_tokens: int = 0):
        usage = SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            prompt_tokens_details=SimpleNamespace(cached_tokens=0),
            completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning_tokens),
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish_reason)],
            usage=usage,
        )

    def test_provider_reasoning_payload_matrix(self):
        # OpenRouter (Claude, Gemini, Qwen) + fast_no_think=True
        for m_name in ("anthropic/claude-sonnet-4.5", "google/gemini-2.5-flash", "qwen/qwen3-32b"):
            chain = aip.build_reasoning_fallback_chain("https://openrouter.ai/api/v1", m_name, fast_no_think=True)
            self.assertEqual(chain[0]["call_kwargs"], {"extra_body": {"reasoning": {"enabled": False, "exclude": True}}})
            self.assertEqual(chain[0]["append_system_suffix"], "")
            self.assertEqual(
                [c["id"] for c in chain],
                ["or_disabled", "or_none", "or_minimal", "or_low", "none"],
            )
            self.assertEqual(
                [(c["call_kwargs"].get("extra_body") or {}).get("reasoning") for c in chain],
                [
                    {"enabled": False, "exclude": True},
                    {"effort": "none", "exclude": True},
                    {"effort": "minimal", "exclude": True},
                    {"effort": "low", "exclude": True},
                    None,
                ],
            )
            self.assertEqual(chain[-1]["call_kwargs"], {})

        # OpenRouter + fast_no_think=False
        chain_on = aip.build_reasoning_fallback_chain("https://openrouter.ai/api/v1", "anthropic/claude-sonnet-4.5", fast_no_think=False)
        self.assertEqual(
            chain_on[0]["call_kwargs"],
            {"extra_body": {"reasoning": {"enabled": True, "effort": "medium", "exclude": False}}},
        )
        self.assertEqual(
            chain_on[1]["call_kwargs"],
            {"extra_body": {"reasoning": {"enabled": True, "effort": "low", "exclude": False}}},
        )
        self.assertEqual(chain_on[2]["call_kwargs"], {})
        self.assertEqual([c["id"] for c in chain_on], ["or_medium", "or_low", "none"])

        # Локальные серверы (LM Studio / Ollama / llama.cpp / LAN IP) + Qwen3/3.5/3.6/3.7 vs non-Qwen3
        for loc_url in ("http://127.0.0.1:1234/v1", "http://localhost:11434/v1", "http://192.168.1.55:8080/v1"):
            for q_model in ("qwen3-30b-a3b", "qwen/qwen3.5-35b-a3b", "qwen3.6-plus", "qwen3.7-7b"):
                c_loc = aip.build_reasoning_fallback_chain(loc_url, q_model, fast_no_think=True)
                self.assertEqual(c_loc[0]["call_kwargs"], {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}})
                self.assertEqual(c_loc[0]["append_system_suffix"], "\n/no_think")

            c_gemma = aip.build_reasoning_fallback_chain(loc_url, "google/gemma-3-12b", fast_no_think=True)
            self.assertEqual(c_gemma[0]["call_kwargs"], {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}})
            self.assertEqual(c_gemma[0]["append_system_suffix"], "")

            c_loc_on = aip.build_reasoning_fallback_chain(loc_url, "qwen/qwen3.5-35b-a3b", fast_no_think=False)
            self.assertEqual(c_loc_on[0]["call_kwargs"], {"extra_body": {"chat_template_kwargs": {"enable_thinking": True}}})
            self.assertEqual(c_loc_on[0]["append_system_suffix"], "")

        # Прямой OpenAI
        c_oai = aip.build_reasoning_fallback_chain("https://api.openai.com/v1", "gpt-5", fast_no_think=True)
        self.assertEqual(c_oai[0]["call_kwargs"], {"reasoning_effort": "none"})
        self.assertEqual([c["id"] for c in c_oai], ["effort_none", "effort_minimal", "effort_low", "none"])

        # Прямой Google Gemini OpenAI-compatible
        c_ggl = aip.build_reasoning_fallback_chain("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash", fast_no_think=True)
        self.assertEqual(c_ggl[0]["call_kwargs"], {"reasoning_effort": "none"})
        self.assertEqual(c_ggl[1]["call_kwargs"], {"extra_body": {"google": {"thinking_config": {"thinking_budget": 0}}}})

    def test_e2e_openrouter_and_lmstudio_qwen3_payloads_and_fast_no_think_false(self):
        eng = bc.FB2RepairEngineV2()

        # 1) OpenRouter: Claude / Gemini / Qwen при fast_no_think=True и False
        for model_id in ("anthropic/claude-sonnet-4.5", "google/gemini-2.5-flash", "qwen/qwen3-32b"):
            client, calls = self._make_capturing_client(
                "https://openrouter.ai/api/v1",
                lambda _kw, _c: self._ok_resp('{"edits": []}'),
            )
            out1 = eng._ask_llm(client, model_id, "Системный промпт", "Текст", no_think=True, temperature=0.0, max_tokens=512)
            self.assertEqual(out1, {"edits": []})
            self.assertEqual(calls[-1].get("extra_body"), {"reasoning": {"enabled": False, "exclude": True}})
            self.assertEqual(calls[-1].get("max_tokens"), 2048)
            self.assertEqual(calls[-1].get("temperature"), 0.0)
            self.assertNotIn("/no_think", calls[-1]["messages"][0]["content"])

            out2 = eng._ask_llm(client, model_id, "Системный промпт", "Текст", no_think=False, temperature=0.0, max_tokens=512)
            self.assertEqual(out2, {"edits": []})
            self.assertEqual(
                calls[-1].get("extra_body"),
                {"reasoning": {"enabled": True, "effort": "medium", "exclude": False}},
            )
            self.assertEqual(calls[-1].get("max_tokens"), 2048)

        # 2) Локальный LM Studio + Qwen3.5
        loc_client, loc_calls = self._make_capturing_client(
            "http://127.0.0.1:1234/v1",
            lambda _kw, _c: self._ok_resp('{"edits": []}'),
        )
        eng._ask_llm(loc_client, "qwen/qwen3.5-35b-a3b", "Осторожный корректор.", "0|Текст", no_think=True, temperature=0.0, max_tokens=600)
        self.assertEqual(loc_calls[-1].get("extra_body"), {"chat_template_kwargs": {"enable_thinking": False}})
        self.assertTrue(loc_calls[-1]["messages"][0]["content"].endswith("\n/no_think"))
        self.assertEqual(loc_calls[-1].get("max_tokens"), 2048)

        eng._ask_llm(loc_client, "qwen/qwen3.5-35b-a3b", "Осторожный корректор.", "0|Текст", no_think=False, temperature=0.0, max_tokens=600)
        self.assertEqual(loc_calls[-1].get("extra_body"), {"chat_template_kwargs": {"enable_thinking": True}})
        self.assertNotIn("/no_think", loc_calls[-1]["messages"][0]["content"])
        self.assertEqual(loc_calls[-1].get("max_tokens"), 2048)

    def test_http_400_reasoning_downgrade_and_session_cache(self):
        # OpenRouter deepseek/deepseek-r1 отклоняет disabled/none/minimal (400), принимает low и кэширует на сессию
        eng = bc.FB2RepairEngineV2()
        seen_efforts: list[str] = []

        def _or_400_responder(call_kw, _all):
            eb = call_kw.get("extra_body") or {}
            reasoning = (eb.get("reasoning") or {}) if isinstance(eb, dict) else {}
            if isinstance(reasoning, dict) and reasoning.get("enabled") is False:
                seen_efforts.append("disabled")
                raise _FakeHttpStatusError(400, "reasoning.enabled=false is not supported by model deepseek-r1")
            eff = reasoning.get("effort") if isinstance(reasoning, dict) else None
            seen_efforts.append(str(eff))
            if eff in ("none", "minimal"):
                raise _FakeHttpStatusError(400, f"reasoning.effort='{eff}' is not supported by model deepseek-r1")
            return self._ok_resp('{"edits": []}')

        or_client, or_calls = self._make_capturing_client("https://openrouter.ai/api/v1", _or_400_responder)
        out1 = eng._ask_llm(or_client, "deepseek/deepseek-r1", "Сист", "Юзер", no_think=True, temperature=0.0)
        self.assertEqual(out1, {"edits": []})
        self.assertEqual(seen_efforts, ["disabled", "none", "minimal", "low"])
        self.assertEqual(len(or_calls), 4)
        for call_i in range(3):
            self.assertEqual(or_calls[call_i]["extra_body"]["reasoning"]["exclude"], True)
        for call_i in range(4):
            self.assertEqual(or_calls[call_i].get("max_tokens"), 2048)

        # Второй запрос к той же паре (base_url, model) сразу идёт с effort="low" (кэш сессии!)
        out2 = eng._ask_llm(or_client, "deepseek/deepseek-r1", "Сист", "Юзер 2", no_think=True, temperature=0.0)
        self.assertEqual(out2, {"edits": []})
        self.assertEqual(len(or_calls), 5)
        self.assertEqual(seen_efforts[-1], "low")
        self.assertEqual(or_calls[-1].get("extra_body"), {"reasoning": {"effort": "low", "exclude": True}})
        self.assertEqual(or_calls[-1].get("max_tokens"), 2048)

        # Прямой Google gemini-2.5-pro: reasoning_effort="none" -> 400 -> фолбэк на google.thinking_config.thinking_budget=0 + кэш
        g_seen: list[tuple] = []

        def _google_400_responder(call_kw, _all):
            re_val = call_kw.get("reasoning_effort")
            g_cfg = (call_kw.get("extra_body") or {}).get("google")
            g_seen.append((re_val, g_cfg))
            if re_val == "none":
                raise _FakeHttpStatusError(400, "reasoning_effort 'none' is not supported for gemini-2.5-pro")
            return self._ok_resp('{"edits": []}')

        g_client, g_calls = self._make_capturing_client("https://generativelanguage.googleapis.com/v1beta/openai", _google_400_responder)
        self.assertEqual(eng._ask_llm(g_client, "google/gemini-2.5-pro", "S", "U", no_think=True), {"edits": []})
        self.assertEqual(len(g_calls), 2)
        self.assertEqual(g_seen[0][0], "none")
        self.assertEqual(g_seen[1][1], {"thinking_config": {"thinking_budget": 0}})
        # Второй вызов сразу использует thinking_budget=0 без 400
        self.assertEqual(eng._ask_llm(g_client, "google/gemini-2.5-pro", "S", "U2", no_think=True), {"edits": []})
        self.assertEqual(len(g_calls), 3)

    def test_forced_thinking_length_truncation_boosts_max_tokens_and_caches(self):
        logs: list[str] = []
        events: list[dict] = []
        eng = bc.FB2RepairEngineV2(on_log=logs.append, on_event=events.append)
        mt_history: list[int | None] = []

        def _forced_think_responder(call_kw, _all):
            mt = call_kw.get("max_tokens")
            mt_history.append(mt)
            if mt is not None and int(mt) < 4096:
                return self._ok_resp(
                    '<think>Модель принудительно рассуждает и съела лимит...\n{"edits": [',
                    finish_reason="length",
                    completion_tokens=int(mt),
                    reasoning_tokens=int(mt) - 12,
                )
            return self._ok_resp(
                '<think>Рассуждение завершено</think>\n{"edits": []}',
                finish_reason="stop",
                completion_tokens=420,
                reasoning_tokens=380,
            )

        client, calls = self._make_capturing_client("http://127.0.0.1:1234/v1", _forced_think_responder)
        out1 = eng._ask_llm(
            client,
            "forced-think-model",
            "Сист",
            "Батч 1",
            stage_label="Корректура (1/2)",
            no_think=True,
            temperature=0.0,
            max_attempts=2,
            max_tokens=512,
        )
        self.assertEqual(out1, {"edits": []})
        # Два перехода reasoning_ignored (local_ctk_false -> effort_none -> effort_minimal),
        # затем length boost 2048 -> 4096 и успешный ответ на 4096.
        self.assertEqual(mt_history, [2048, 2048, 2048, 4096])
        self.assertTrue(all(c.get("temperature") == 0.0 for c in calls))
        self.assertTrue(any("max_tokens до 4096" in ln for ln in logs))

        retry_evs = [
            e for e in events
            if e.get("type") == "ai_phase" and e.get("phase") == "retry"
        ]
        self.assertEqual(
            [e.get("reason_code") for e in retry_evs],
            ["reasoning_ignored", "reasoning_ignored", "length"],
        )
        self.assertTrue(all(e.get("finish_reason") == "length" for e in retry_evs))
        self.assertTrue(all(e.get("max_attempts") == 2 for e in retry_evs))
        self.assertEqual(retry_evs[0].get("from_profile"), "local_ctk_false")
        self.assertEqual(retry_evs[0].get("to_profile"), "effort_none")
        self.assertEqual(retry_evs[0].get("reasoning_profile"), "local_ctk_false")
        self.assertEqual(retry_evs[1].get("from_profile"), "effort_none")
        self.assertEqual(retry_evs[1].get("to_profile"), "effort_minimal")
        self.assertEqual(retry_evs[1].get("reasoning_profile"), "effort_none")
        self.assertEqual(retry_evs[2].get("reasoning_profile"), "effort_minimal")
        self.assertEqual(retry_evs[2].get("max_tokens"), 4096)

        # Следующий батч для той же пары (base_url, model) сразу стартует с max_tokens=4096 без обрезания!
        out2 = eng._ask_llm(
            client,
            "forced-think-model",
            "Сист",
            "Батч 2",
            stage_label="Корректура (2/2)",
            no_think=True,
            temperature=0.0,
            max_attempts=2,
            max_tokens=512,
        )
        self.assertEqual(out2, {"edits": []})
        self.assertEqual(mt_history, [2048, 2048, 2048, 4096, 4096])
        self.assertTrue(all(c.get("temperature") == 0.0 for c in calls))

    def test_unclosed_think_strip_and_reasoning_tokens_logging(self):
        # Незакрытый <think> без JSON удаляется полностью и вызывает чистый ValueError
        with self.assertRaises(ValueError):
            pg.repair_and_parse_json("<think>обрыв потока до завершения мыслей")

        # Закрытый <think> + валидный JSON + оборванный <think> в хвосте
        parsed = pg.repair_and_parse_json('<think>думаю</think>\n{"edits": []}\n<think>хвост без конца')
        self.assertEqual(parsed, {"edits": []})

        # Считывание completion_tokens_details.reasoning_tokens, событие usage и лог батча
        events: list[dict] = []
        logs: list[str] = []
        eng = bc.FB2RepairEngineV2(on_log=logs.append, on_event=events.append)
        client, _ = self._make_capturing_client(
            "https://openrouter.ai/api/v1",
            lambda _kw, _c: self._ok_resp(
                '{"edits": []}',
                prompt_tokens=250,
                completion_tokens=400,
                reasoning_tokens=321,
            ),
        )
        eng._ask_llm(client, "openai/gpt-5", "Сист", "Текст", stage_label="Корректура (1/5)", no_think=False)
        usage_evs = [e for e in events if e.get("type") == "usage"]
        self.assertTrue(usage_evs)
        self.assertEqual(usage_evs[-1]["reasoning_tokens"], 321)
        self.assertTrue(any("Токены рассуждений: 321" in ln and "Корректура (1/5)" in ln for ln in logs))


class StudioV2PersistentStatsTests(unittest.TestCase):
    """Проверка сохранения статистики обработки (время, модель, провайдер, стоимость) после правок и в библиотеке."""

    def test_book_stats_persist_across_edit_decisions_and_library_reopen(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class _StatsMockHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.path.endswith("/models"):
                    body = json.dumps({
                        "data": [{
                            "id": "google/gemini-3.8-flash",
                            "name": "Gemini 3.8 Flash",
                            "pricing": {"prompt": "0.00000075", "completion": "0.00000375"},
                        }]
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                _ = self.rfile.read(length)
                ans = json.dumps({
                    "edits": [{
                        "paragraph_id": 0,
                        "before": "что бы успеть",
                        "after": "чтобы успеть",
                        "category": "слитно-раздельно",
                        "reason": "Слитно",
                    }]
                }, ensure_ascii=False)
                chunks = [
                    {"choices": [{"delta": {"content": ans}, "finish_reason": None}]},
                    {
                        "choices": [{"delta": {}, "finish_reason": "stop"}],
                        "usage": {
                            "prompt_tokens": 2000,
                            "completion_tokens": 500,
                            "prompt_tokens_details": {"cached_tokens": 1000},
                            "completion_tokens_details": {"reasoning_tokens": 50},
                        },
                    },
                ]
                data = ("".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            cfg_path = tmp_dir / "settings.json"
            srv = HTTPServer(("127.0.0.1", 0), _StatsMockHandler)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                srv_url = f"http://127.0.0.1:{srv.server_port}/api/v1"
                bridge = wu.WebBridge(config_path=cfg_path)
                conn = bridge.test_connection(srv_url, "sk-or-stats", 5, provider_id="openrouter")
                self.assertTrue(conn["ok"])
                bridge.select_quick_model("openrouter", "google/gemini-3.8-flash")

                bridge.save_settings({"library_dir": str(tmp_dir / "library-out")})
                src = tmp_dir / "stats_book.fb2"
                src.write_text(
                    '<?xml version="1.0" encoding="utf-8"?>\n'
                    '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
                    '  <description><title-info><book-title>Книга со статистикой</book-title>'
                    '<author><first-name>Иван</first-name><last-name>Петров</last-name></author></title-info></description>\n'
                    '  <body><section><title><p>Глава 1</p></title><p>Герой бежал, что бы успеть до рассвета.</p></section></body>\n'
                    '</FictionBook>\n',
                    encoding="utf-8",
                )
                add_res = bridge.add_paths([str(src)])
                item_id = add_res["queue"][0]["id"]
                bridge.start_processing({
                    "use_ai": True,
                    "fix_encoding": True,
                    "fix_structure": False,
                    "fix_typography": False,
                    "ai_metadata": False,
                    "ai_headings": False,
                    "ai_ocr": False,
                    "ai_proofread": True,
                    "proofread_mode": "full",
                    "fast_no_think": False,
                    "verify_review_edits": False,
                    "save_mode": "library",
                })

                done_ev = None
                for _ in range(120):
                    evs = bridge.poll_events()
                    done_ev = next((e for e in evs if e.get("type") == "run_done"), None)
                    if done_ev:
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(done_ev)

                pv1 = bridge.select_item(item_id)
                rs1 = pv1["run_stats"]
                self.assertTrue(rs1["used_ai"])
                self.assertEqual(rs1["provider_id"], "openrouter")
                self.assertEqual(rs1["provider_label"], "OpenRouter")
                self.assertEqual(rs1["model"], "google/gemini-3.8-flash")
                self.assertEqual(rs1["proofread_mode"], "full")
                self.assertGreaterEqual(float(rs1["elapsed_sec"]), 0.0)
                self.assertAlmostEqual(rs1["ai_usage"]["cost_usd"], 0.0027, places=6)
                self.assertEqual(rs1["ai_usage"]["reasoning_tokens"], 50)

                # Отклоняем правку и убеждаемся, что provider/model/elapsed/cost сохранились, а счётчики обновились
                edit_id = pv1["edits"][0]["id"]
                dec_res = bridge.set_edit_decision(item_id, edit_id, "rejected")
                self.assertTrue(dec_res["ok"])
                rs2 = dec_res["preview"]["run_stats"]
                self.assertEqual(rs2["provider_id"], "openrouter")
                self.assertEqual(rs2["model"], "google/gemini-3.8-flash")
                self.assertEqual(rs2["rejected_count"], 1)
                self.assertEqual(rs2["accepted_count"], 0)
                self.assertAlmostEqual(rs2["ai_usage"]["cost_usd"], 0.0027, places=6)

                # Переоткрываем книгу через новый экземпляр WebBridge (имитация перезапуска)
                bridge2 = wu.WebBridge(config_path=cfg_path)
                lib_list = bridge2.get_library()["library"]
                self.assertEqual(len(lib_list), 1)
                self.assertEqual(lib_list[0]["provider_id"], "openrouter")
                self.assertEqual(lib_list[0]["model"], "google/gemini-3.8-flash")
                self.assertEqual(lib_list[0]["rejected_count"], 1)

                reopen = bridge2.open_from_library(lib_list[0]["id"])
                self.assertTrue(reopen["ok"])
                rs3 = reopen["preview"]["run_stats"]
                self.assertEqual(rs3["provider_id"], "openrouter")
                self.assertEqual(rs3["provider_label"], "OpenRouter")
                self.assertEqual(rs3["model"], "google/gemini-3.8-flash")
                self.assertEqual(rs3["rejected_count"], 1)
                self.assertAlmostEqual(rs3["ai_usage"]["cost_usd"], 0.0027, places=6)
            finally:
                # Отложенная запись решения (таймер ~1 с) не должна пережить тест и заново
                # создать library.json в уже удалённой временной папке.
                for _b in (locals().get("bridge2"), locals().get("bridge")):
                    if _b is not None:
                        self.assertTrue(_b.flush_background_writes())
                srv.shutdown()
                srv.server_close()


class StudioV2MemoryLeakAndChannelTests(unittest.TestCase):
    def test_event_queue_coalescing_and_compact_ticks(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = wu.WebBridge(config_path=Path(tmp) / "cfg.json")
            for i in range(600):
                bridge._push_event({
                    "type": "stream",
                    "item_id": "item_1",
                    "phase": "generating",
                    "tokens": i + 1,
                    "tok_per_sec": 520.5,
                    "elapsed": 1.2,
                })
            for i in range(200):
                bridge._push_event({
                    "type": "progress",
                    "item_id": "item_1",
                    "frac": i / 200.0,
                    "pct": int(round((i / 200.0) * 100)),
                    "pct_exact": round((i / 200.0) * 100.0, 1),
                    "elapsed_sec": 3,
                    "eta_sec": 12,
                    "eta_text": "~12 сек",
                })
            for i in range(150):
                bridge._push_event({
                    "type": "usage",
                    "item_id": "item_1",
                    "total_tokens": (i + 1) * 100,
                    "prompt_tokens": (i + 1) * 70,
                    "completion_tokens": (i + 1) * 30,
                })
            for i in range(100):
                bridge._push_event({
                    "type": "stats",
                    "item_id": "item_1",
                    "status": "running",
                    "pending_review_count": i % 5,
                    "totals": {"text_corrected": i + 1},
                    "item_stats": {"text_corrected": i + 1},
                })
            for i in range(300):
                bridge._push_event({"type": "log", "item_id": "item_1", "message": f"[INFO] строка {i}"})

            # Сбросим таймер последнего стрима, чтобы первый poll_events сразу отдал последний stream-снимок
            bridge._last_stream_emit_ts = 0.0
            first_drain: list[dict] = []
            for _ in range(5):
                chunk = bridge.poll_events()
                if not chunk:
                    break
                first_drain.extend(chunk)

            stream_evs = [e for e in first_drain if e.get("type") == "stream"]
            prog_evs = [e for e in first_drain if e.get("type") == "progress"]
            usage_evs = [e for e in first_drain if e.get("type") == "usage"]
            stats_evs = [e for e in first_drain if e.get("type") == "stats"]
            log_evs = [e for e in first_drain if e.get("type") == "log"]

            self.assertEqual(len(stream_evs), 1)
            self.assertEqual(stream_evs[0]["tokens"], 600)
            self.assertEqual(len(prog_evs), 1)
            self.assertEqual(prog_evs[0]["pct"], 100)
            self.assertEqual(len(usage_evs), 1)
            self.assertEqual(usage_evs[0]["total_tokens"], 15000)
            self.assertEqual(len(stats_evs), 1)
            self.assertEqual(len(log_evs), 300)

            # Быстрый повторный stream (<150 мс) удерживается до окончания интервала троттлинга
            bridge._push_event({"type": "stream", "item_id": "item_1", "tokens": 601, "tok_per_sec": 530.0})
            too_soon = bridge.poll_events()
            self.assertFalse(any(e.get("type") == "stream" for e in too_soon))
            time.sleep(0.17)
            after_wait = bridge.poll_events()
            self.assertEqual(len([e for e in after_wait if e.get("type") == "stream"]), 1)

    def test_processing_does_not_flood_full_preview_and_caps_logs(self):
        paras = [
            f"    <p>Абзац номер {i} в котором надо что бы текст исправился аккуратно и без потерь.</p>"
            for i in range(18)
        ]
        fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">\n'
            '  <description><title-info><book-title>Стрим и память</book-title>'
            '<author><first-name>Антон</first-name><last-name>Тестов</last-name></author>'
            '<coverpage><image l:href="#cover.jpg"/></coverpage></title-info></description>\n'
            '  <body><section><title><p>Глава 1</p></title>\n'
            + "\n".join(paras)
            + '\n  </section></body>\n'
            f'  <binary id="cover.jpg" content-type="image/jpeg">{base64.b64encode(b"\\xff\\xd8\\xff\\xe0MOCK").decode("ascii")}</binary>\n'
            '</FictionBook>\n'
        )

        def pr_handler(user_msg, _payload):
            ids = [int(m) for m in re.findall(r"^(\d+)\|", user_msg, re.MULTILINE)]
            edits = []
            for pid in ids:
                edits.append({
                    "paragraph_id": pid,
                    "before": "что бы текст",
                    "after": "чтобы текст",
                    "category": "слитно-раздельно",
                    "reason": "Союз «чтобы» слитно",
                })
            return {"edits": edits}

        with _MockLLMServer(expected_key="k", proofread_handler=pr_handler) as srv, tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg.json"
            fp = Path(tmp) / "mem_book.fb2"
            fp.write_text(fb2, encoding="utf-8")

            bridge = wu.WebBridge(config_path=cfg)
            bridge.save_settings({
                "library_dir": str(Path(tmp) / "library-out"),
                "base_url": srv.base_url, "api_key": "k", "model": "qwen-test", "batch_size": 3,
            })
            bridge.test_connection(srv.base_url, "k", 5)
            add_r = bridge.add_paths([str(fp)])
            item_id = add_r["active_id"]

            bridge.start_processing({
                "use_ai": True,
                "fix_encoding": True,
                "fix_structure": False,
                "fix_typography": False,
                "ai_metadata": False,
                "ai_headings": False,
                "ai_ocr": False,
                "ai_proofread": True,
                "proofread_mode": "full",
                "batch_size": 3,
                "fast_no_think": True,
                "verify_review_edits": False,
                "save_mode": "library",
            })

            events: list[dict] = []
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                evs = bridge.poll_events()
                events.extend(evs)
                if any(e.get("type") == "run_done" for e in evs):
                    break
                time.sleep(0.02)
            self.assertTrue(any(e.get("type") == "run_done" for e in events))

            # Главная проверка: 0 тяжёлых "preview" событий в канале во время вычитки
            mid_previews = [e for e in events if e.get("type") == "preview"]
            self.assertEqual(mid_previews, [])

            # Никакие тики прогресса/статистики/стрима не тащат тяжёлые поля книги
            heavy_keys = {"editor_xml", "reader_html", "compare_html", "diff_lines", "cover_url", "models", "models_meta"}
            for ev in events:
                if ev.get("type") in ("progress", "stream", "usage", "stats", "batch", "ai_phase"):
                    self.assertFalse(heavy_keys.intersection(ev.keys()), f"Heavy key in {ev.get('type')}: {ev.keys()}")
                    if ev.get("type") == "stats":
                        self.assertNotIn("item", ev)

            # На file_done и при select_item возвращается полный корректный preview
            fd_evs = [e for e in events if e.get("type") == "file_done"]
            self.assertEqual(len(fd_evs), 1)
            fd_pv = fd_evs[0]["preview"]
            self.assertIsNotNone(fd_pv)
            self.assertTrue(fd_pv["ok"])
            self.assertEqual(len(fd_pv["edits"]), 18)
            self.assertIn("чтобы текст", fd_pv["editor_xml"])

            # Проверяем, что ручной стрим перед run_done не приходит ПОСЛЕ завершения run_done
            bridge._push_event({"type": "stream", "item_id": item_id, "tokens": 999, "tok_per_sec": 999.0})
            bridge._push_event({"type": "run_done", "stopped": False, "pct": 100})
            tail_evs = bridge.poll_events()
            self.assertEqual(tail_evs[-1]["type"], "run_done")
            stream_idx = next((idx for idx, e in enumerate(tail_evs) if e.get("type") == "stream"), -1)
            done_idx = next(idx for idx, e in enumerate(tail_evs) if e.get("type") == "run_done")
            if stream_idx >= 0:
                self.assertLess(stream_idx, done_idx)

            # Буфер логов на item жёстко ограничен (<= 200)
            item_obj = bridge._items_by_id[item_id]
            for i in range(260):
                wu.WebBridge._append_item_log(item_obj, f"[INFO] extra {i}")
                wu.WebBridge._append_item_log_entry(item_obj, {"level": "info", "text": f"extra {i}", "detail": ""})
            self.assertEqual(len(item_obj["logs"]), wu.MAX_LOG_ENTRIES)
            self.assertEqual(len(item_obj["log_entries"]), wu.MAX_LOG_ENTRIES)
            self.assertIn("extra 259", item_obj["logs"][-1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
