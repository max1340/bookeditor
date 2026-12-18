# -*- coding: utf-8 -*-
"""Тесты API (Atomic Chat / Bearer Auth), импорта FB2/FB2.ZIP и логики лайв-превью.

Запуск: python tests/test_live_preview_and_api.py
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lxml import etree

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import fb2_preview as pv  # noqa: E402
import fb2_repair_app as m  # noqa: E402
from app.core import messages  # noqa: E402
from ui_components import SettingsStore  # noqa: E402

FAILURES: list[str] = []
CHECKS = [0]


def check(cond: bool, msg: str):
    CHECKS[0] += 1
    if cond:
        print(f"  [OK]   {msg}")
    else:
        FAILURES.append(msg)
        print(f"  [FAIL] {msg}")


# ---------------------------------------------------------------------------
# Локальный mock OpenAI/Atomic Chat сервер с проверкой Bearer-ключа
# ---------------------------------------------------------------------------

def start_mock_openai_server(expected_key: str):
    captured_auth: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _check_auth(self) -> bool:
            auth = self.headers.get("Authorization", "")
            captured_auth.append(auth)
            if auth != f"Bearer {expected_key}":
                body = json.dumps({"error": {"message": "Unauthorized: invalid API key"}}).encode("utf-8")
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return False
            return True

        def do_GET(self):
            if not self._check_auth():
                return
            if self.path.endswith("/models"):
                body = json.dumps({
                    "object": "list",
                    "data": [
                        {"id": "atomic-qwen-7b", "object": "model"},
                        {"id": "atomic-llama-8b", "object": "model"},
                    ],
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
            if not self._check_auth():
                return
            length = int(self.headers.get("Content-Length", "0") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            msgs = payload.get("messages") or []
            sys_prompt = (msgs[0].get("content") if msgs else "") or ""

            if "heading_indices" in sys_prompt:
                reply = json.dumps({"heading_indices": [0]})
            elif "merge_pairs" in sys_prompt:
                reply = json.dumps({"merge_pairs": [0]})
            else:
                reply = json.dumps({
                    "title": "Свет Маяка",
                    "first_name": "Иван",
                    "last_name": "Петров",
                    "annotation": "История одного смотрителя.",
                })

            if payload.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.end_headers()
                chunks = ["<think>думаю</think>", reply[: len(reply) // 2], reply[len(reply) // 2 :]]
                for piece in chunks:
                    ev = {
                        "id": "chatcmpl-mock",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {"content": piece}}],
                    }
                    self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return

            body = json.dumps({
                "id": "chatcmpl-mock",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": reply}}],
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/v1", captured_auth


# ---------------------------------------------------------------------------
# Наборы проверок
# ---------------------------------------------------------------------------

def test_url_normalization_and_settings():
    print("\n== A1. Нормализация URL и SettingsStore ==")
    check(m.normalize_base_url("") == "http://127.0.0.1:1337/v1", "пустой URL → порт Atomic 1337/v1")
    check(m.normalize_base_url("127.0.0.1:1337") == "http://127.0.0.1:1337/v1", "добавлены http:// и /v1")
    check(m.normalize_base_url("http://127.0.0.1:1337/") == "http://127.0.0.1:1337/v1", "корень дополняется до /v1")
    check(m.normalize_base_url("  http://localhost:1234/v1/ ") == "http://localhost:1234/v1", "убран пробел и хвостовой слэш")
    check(m.normalize_base_url("http://localhost:11434/api/v1/") == "http://localhost:11434/api/v1", "нестандартный путь сохранён")

    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = Path(tmp) / "settings.json"
        store = SettingsStore(cfg_path)
        store.save({"base_url": "http://127.0.0.1:1337/v1", "api_key": "atomic-secret", "model": "qwen", "use_ai": True})
        loaded = SettingsStore(cfg_path).load()
        check(loaded["api_key"] == "atomic-secret" and loaded["model"] == "qwen", "SettingsStore сохраняет и загружает ключ и модель")

        cfg_path.write_text("{broken json", encoding="utf-8")
        fallback = SettingsStore(cfg_path).load()
        check(fallback["base_url"] == "http://127.0.0.1:1337/v1", "битый JSON не роняет SettingsStore")


def test_api_key_auth_and_full_ai_pipeline():
    print("\n== A2. Bearer API-ключ, 401 классификация и полный ИИ-конвейер (apply_headings) ==")
    secret = "atomic-test-key-42"
    server, base_url, auth_log = start_mock_openai_server(secret)
    try:
        eng = m.FB2RepairEngine()

        # 1) Неверный ключ → 401 + classify_api_error == 'auth'
        bad_client = eng.make_client(base_url, api_key="wrong-key", timeout=5.0)
        try:
            eng.list_models(bad_client)
            check(False, "запрос с неверным ключом должен отклоняться с 401")
        except m.AuthenticationError as exc:
            check(exc.status_code == 401 and "Bearer wrong-key" in auth_log,
                  "сервер отклонил переданный Bearer-ключ с HTTP 401")
            kind, msg = m.classify_api_error(exc)
            check(kind == "auth" and msg == messages.full_text("ai_auth"),
                  f"401 классифицирован как ошибка авторизации: {msg}")
            check("API-ключ" in msg and "wrong-key" not in msg,
                  "сообщение указывает на API-ключ и не раскрывает его")

        # 2) Верный ключ → список моделей + полный пайплайн ИИ
        good_client = eng.make_client(base_url, api_key=secret, timeout=5.0)
        models = eng.list_models(good_client)
        check(models == ["atomic-llama-8b", "atomic-qwen-7b"], f"получены модели с Bearer-ключом: {models}")
        check(f"Bearer {secret}" in auth_log, "заголовок Authorization: Bearer <key> передан серверу")

        sample_fb2 = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">\n'
            '  <description><title-info><book-title></book-title><author></author></title-info></description>\n'
            '  <body>\n'
            '    <p>ГЛАВА ПЕРВАЯ</p>\n'
            '    <p>Волны бились о скалы,</p>\n'
            '    <p>и ветер гасил фонарь маяка.</p>\n'
            '  </body>\n'
            '</FictionBook>\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            book_path = Path(tmp) / "ai_test.fb2"
            book_path.write_text(sample_fb2, encoding="utf-8")

            # Неверный ключ в process_file → мягкая деградация с auth_error=True
            eng_bad = m.FB2RepairEngine()
            st_bad = eng_bad.process_file(
                book_path, use_ai=True, base_url=base_url, api_key="bad",
                model="atomic-qwen-7b", save_mode="sidecar",
            )
            check(st_bad["status"] == "done" and eng_bad.auth_error is True,
                  "неверный ключ в process_file даёт auth_error=True без падения")

            # Верный ключ → метаданные, секция <section> (apply_headings!), OCR-склейка, стриминг и события
            stages: list[str] = []
            events: list[dict] = []
            eng_ok = m.FB2RepairEngine(
                on_preview=lambda stage, _xml, _st: stages.append(stage),
                on_event=events.append,
            )
            st_ok = eng_ok.process_file(
                book_path, use_ai=True, base_url=base_url, api_key=secret,
                model="atomic-qwen-7b", save_mode="sidecar",
            )
            check(st_ok["status"] == "done" and eng_ok.server_ok is True, "ИИ-обработка завершилась успешно")
            check(st_ok["metadata_restored"] >= 1, f"ИИ восстановил метаданные ({st_ok['metadata_restored']})")
            check(st_ok["headings_found"] == 1, f"ИИ нашёл заголовок и apply_headings сработал ({st_ok['headings_found']})")
            check(st_ok["ocr_merged"] == 1, f"ИИ склеил OCR-пару ({st_ok['ocr_merged']})")
            check("Готово" in stages and len(stages) >= 3, f"on_preview сработал на этапах: {stages}")

            ev_types = {ev.get("type") for ev in events}
            check({"stage", "batch", "stream", "edit", "stats"}.issubset(ev_types),
                  f"on_event зафиксировал все типы событий: {sorted(ev_types)}")
            stream_evs = [ev for ev in events if ev.get("type") == "stream"]
            check(any(ev.get("tok_per_sec", 0) > 0 for ev in stream_evs),
                  f"стриминг замерил скорость генерации (событий: {len(stream_evs)})")
            check(m.strip_code_fences("<think>рассуждение</think>\n```json\n{\"a\": 1}\n```") == '{"a": 1}',
                  "strip_code_fences удаляет блок <think> и markdown-обёртку")

            out_root = etree.fromstring(Path(st_ok["fixed_path"]).read_bytes())
            titles = ["".join(t.itertext()).strip() for t in out_root.findall(f".//{m.F}section/{m.F}title")]
            check("ГЛАВА ПЕРВАЯ" in titles, f"глава оформлена как <section><title>: {titles}")
    finally:
        server.shutdown()


def test_fb2_and_fb2_zip_import():
    print("\n== A3. Импорт .fb2 и .fb2.zip ==")
    fb2_cp1251 = (
        '<?xml version="1.0" encoding="windows-1251"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
        '  <description><title-info><book-title>Архивная книга</book-title></title-info></description>\n'
        '  <body><section><title><p>Глава 1</p></title><p>Текст из архива.</p></section></body>\n'
        '</FictionBook>\n'
    ).encode("windows-1251")

    converted_fb2 = m.convert_to_fb2(fb2_cp1251, "book.fb2")
    check("Архивная книга" in converted_fb2 and "Текст из архива." in converted_fb2,
          "convert_to_fb2 принимает .fb2 напрямую и декодирует cp1251")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("nested/book.fb2", fb2_cp1251)
    zip_bytes = buf.getvalue()

    converted_zip = m.convert_to_fb2(zip_bytes, "book.fb2.zip")
    check("Архивная книга" in converted_zip and "Глава 1" in converted_zip,
          "convert_to_fb2 распаковывает .fb2.zip")

    with tempfile.TemporaryDirectory() as tmp:
        zpath = Path(tmp) / "archive.fb2.zip"
        zpath.write_bytes(zip_bytes)
        eng = m.FB2RepairEngine()
        st = eng.process_file(zpath, use_ai=False, save_mode="overwrite")
        check(st["status"] == "done" and st["converted_from"] == ".zip",
              f".fb2.zip обработан конвейером: {st['status']} ({st['converted_from']})")
        check(Path(st["fixed_path"]).name == "archive_fixed.fb2" and Path(st["fixed_path"]).exists(),
              f"для archive.fb2.zip сохранён {Path(st['fixed_path']).name}")

    bad_buf = io.BytesIO()
    with zipfile.ZipFile(bad_buf, "w") as zf:
        zf.writestr("readme.txt", b"no fb2 here")
    try:
        m.convert_to_fb2(bad_buf.getvalue(), "empty.zip")
        check(False, "ZIP без .fb2 должен вызывать ValueError")
    except ValueError as exc:
        check("не содержит .fb2" in str(exc), f"ZIP без .fb2 отклонён: {exc}")


def test_live_preview_logic():
    print("\n== A4. Чистые функции лайв-превью ==")
    b64 = "SGVsbG8gV29ybGQgQmluYXJ5IERhdGE=" * 10
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
        'xmlns:l="http://www.w3.org/1999/xlink">\n'
        '  <description><title-info>\n'
        '    <book-title>Исходное название</book-title>\n'
        '    <author><first-name>Анна</first-name><last-name>Каренина</last-name></author>\n'
        '  </title-info></description>\n'
        '  <body>\n'
        '    <section><title><p>Глава 1</p></title>\n'
        '      <p>Простой <strong>жирный</strong> и <emphasis>курсивный</emphasis> текст.</p>\n'
        '    </section>\n'
        f'    <binary id="cover.jpg" content-type="image/jpeg">{b64}</binary>\n'
        '  </body>\n'
        '</FictionBook>\n'
    )

    stripped, bin_map = pv.strip_binaries_for_editor(xml)
    check(b64 not in stripped and pv.BINARY_PLACEHOLDER_PREFIX in stripped,
          "тяжёлый <binary> скрыт за плейсхолдером в редакторе")
    restored = pv.restore_binaries_from_editor(stripped, bin_map)
    check(b64 in restored and restored == xml,
          "restore_binaries_from_editor восстанавливает <binary> байт в байт")

    ok, msg, root = pv.validate_fb2_xml(stripped)
    check(ok and msg == "XML валиден" and root is not None, f"валидация корректного XML: {msg}")

    broken = stripped.replace("</p>", "")
    ok_b, msg_b, rec_root = pv.validate_fb2_xml(broken)
    check((not ok_b) and "Ошибка XML" in msg_b and rec_root is not None,
          f"битый XML даёт точную ошибку и recover-дерево: {msg_b}")

    meta = pv.extract_metadata(root)
    check(meta["title"] == "Исходное название" and meta["last_name"] == "Каренина",
          f"извлечение метаданных: {meta}")

    updated = pv.apply_metadata_to_xml(stripped, "Новое название", "Лев", "Толстой")
    check("Новое название" in updated and "Толстой" in updated and pv.BINARY_PLACEHOLDER_PREFIX in updated,
          "apply_metadata_to_xml обновляет метаданные, сохраняя плейсхолдер <binary>")

    _, _, upd_root = pv.validate_fb2_xml(updated)
    blocks = pv.render_fb2_blocks(upd_root)
    joined = "".join(t for t, _tags in blocks)
    check("Новое название" in joined and "Глава 1" in joined and "жирный" in joined,
          "render_fb2_blocks генерирует блоки книги с форматированием")
    check(any("p_bold" in tags for _t, tags in blocks), "тег p_bold присутствует для <strong>")

    diff_lines, add_n, del_n = pv.build_unified_diff(stripped, updated, "test.fb2")
    check(add_n >= 2 and del_n >= 2 and any(tag == "diff_add" for _, tag in diff_lines),
          f"build_unified_diff считает правки (+{add_n} / -{del_n})")


def main():
    test_url_normalization_and_settings()
    test_api_key_auth_and_full_ai_pipeline()
    test_fb2_and_fb2_zip_import()
    test_live_preview_logic()

    print("\n" + "=" * 60)
    if FAILURES:
        print(f"ПРОВАЛЕНО проверок API/превью: {len(FAILURES)} из {CHECKS[0]}")
        for f_ in FAILURES:
            print("  -", f_)
        sys.exit(1)
    print(f"ВСЕ ТЕСТЫ API, ИМПОРТА FB2 И ЛАЙВ-ПРЕВЬЮ ПРОЙДЕНЫ ({CHECKS[0]} проверок)")


if __name__ == "__main__":
    main()
