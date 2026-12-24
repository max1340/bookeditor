# -*- coding: utf-8 -*-
"""Мост Android: запуск, правила «только облако» и книги, пережившие закрытие приложения."""

import importlib
import json
import re
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

BOOK = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"><description><title-info><genre>prose</genre>
<author><first-name>Антон</first-name><last-name>Чехов</last-name></author><book-title>Каштанка</book-title>
<lang>ru</lang></title-info><document-info><author><nickname>x</nickname></author><date>2026</date><id>1</id>
<version>1.0</version></document-info></description><body><section><title><p>Глава 1</p></title>
<p>- Каштанка , пойдем! - крикнул столяр и вышел на улицу, что бы помочь.</p></section></body></FictionBook>"""


@pytest.fixture()
def boot(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    started = []

    def _boot(vault=None):
        """Новый процесс приложения на тех же данных."""
        import mobile_bridge

        if started:
            started[-1].flush()
        mod = importlib.reload(mobile_bridge)
        started.append(mod)
        mod.state = json.loads(mod.start(str(tmp_path), "ru-RU", vault))
        return mod

    yield _boot
    for mod in started:
        mod.flush()
    from app.core import diagnostics

    diagnostics.remove_file_logging()  # иначе журнал держит временную папку открытой


def _call(mod, method, path, body=None):
    return json.loads(mod.call(method, path, json.dumps(body) if body is not None else ""))


@pytest.fixture()
def book(tmp_path):
    path = tmp_path / "books" / "kashtanka.fb2"
    path.parent.mkdir()
    path.write_text(BOOK, encoding="utf-8")
    return path


def test_first_start_is_cloud_only(boot):
    state = boot().state
    assert state["http_status"] == 200
    assert state["settings"]["active_provider"] == "openrouter"
    assert state["settings"]["base_url"].startswith("https://openrouter.ai/")
    assert state["settings"]["ui_lang"] == "ru"
    assert [d["id"] for d in state["provider_defs"]] == ["openrouter", "google", "custom"]
    assert "presets" not in state


def test_books_are_kept_inside_the_app(boot, tmp_path):
    assert Path(boot().state["settings"]["library_dir"]).is_relative_to(tmp_path)


def test_engine_language_follows_the_app(boot, tmp_path):
    mod = boot()
    mod.flush()
    again = importlib.reload(mod)
    state = json.loads(again.start(str(tmp_path), "en"))
    again.flush()
    assert state["settings"]["ui_lang"] == "en"


def test_draft_can_be_saved_and_removed(boot, book):
    """Последовательность вызовов кнопок «Сохранить книгу» и «Удалить» на странице книги."""
    mod = boot()
    # Предохранитель: без него сбой настройки писал бы в настоящую библиотеку на ПК.
    assert Path(mod.state["settings"]["library_dir"]).is_relative_to(book.parents[1])
    _call(mod, "POST", "/api/books/add-paths", {"paths": [str(book)]})
    _call(mod, "POST", "/api/processing/start", {"options": {"use_ai": False, "run_all": True}})
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and "run_done" not in [e["type"] for e in json.loads(mod.wait_events(1.0))]:
        pass
    entry = _call(mod, "GET", "/api/library")["library"][0]
    assert entry["is_draft"]
    refused = _call(mod, "POST", f"/api/library/{entry['id']}/remove", {"delete_files": False})
    assert refused["code"] == "draft_protected"

    assert _call(mod, "POST", f"/api/mobile/books/{entry['id']}/save", {})["ok"]
    saved = _call(mod, "GET", "/api/library")["library"][0]
    assert not saved["is_draft"] and saved["output_exists"]
    # FileProvider отдаёт наружу только эту папку.
    assert Path(saved["output_path"]).is_relative_to(mod.state["settings"]["library_dir"])

    assert _call(mod, "POST", f"/api/library/{entry['id']}/remove", {"delete_files": False})["ok"]
    token = _call(mod, "GET", "/api/library/trash")["items"][0]["token"]
    assert _call(mod, "POST", f"/api/library/trash/{token}/restore", {})["ok"]
    assert len(_call(mod, "GET", "/api/library")["library"]) == 1


@pytest.mark.parametrize("path,body", [
    ("/api/settings", {"patch": {"active_provider": "local"}}),
    ("/api/settings", {"patch": {"providers": {"custom": {"base_url": "http://192.168.1.5:1234/v1"}}}}),
    ("/api/providers/custom/config", {"patch": {"base_url": "http://example.com/v1"}}),
    ("/api/providers/custom/config", {"patch": {"base_url": "localhost:1234"}}),
    ("/api/providers/local/models", {}),
    ("/api/connection/test", {"provider_id": "local"}),
])
def test_local_ai_is_refused(boot, path, body):
    res = _call(boot(), "POST", path, body)
    assert res["code"] == "cloud_only" and "https://" in res["message"]


def test_https_server_is_accepted(boot):
    mod = boot()
    res = _call(mod, "POST", "/api/providers/custom/config", {"patch": {"base_url": "https://api.example.com/v1"}})
    assert res["http_status"] == 200 and res.get("ok") is not False


@pytest.mark.parametrize("path", [
    "/api/updates/check", "/api/updates/start-download", "/api/books/pick-files", "/api/library/open-root",
    "/api/library/abc/open-folder", "/api/items/item_1/open-file", "/api/logs/open",
])
def test_desktop_actions_are_closed(boot, path):
    assert _call(boot(), "POST", path, {})["code"] == "desktop_only"


def test_link_by_copy_never_overwrites(tmp_path):
    import mobile_bridge

    src, dst = tmp_path / "a.part", tmp_path / "a.fb2"
    src.write_text("новая", encoding="utf-8")
    mobile_bridge.link_by_copy(src, dst)
    assert dst.read_text(encoding="utf-8") == "новая" and src.exists()
    dst.write_text("чужая", encoding="utf-8")
    with pytest.raises(FileExistsError):
        mobile_bridge.link_by_copy(src, dst)
    assert dst.read_text(encoding="utf-8") == "чужая"

    with pytest.raises(OSError):
        mobile_bridge.link_by_copy(tmp_path / "нет", tmp_path / "b.fb2")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.fb2", "a.part"]


def test_imported_book_survives_restart(boot, book):
    mod = boot()
    _call(mod, "POST", "/api/books/add-paths", {"paths": [str(book)]})
    again = boot().state
    assert [q["book_title"] for q in again["queue"]] == ["Каштанка"]


def test_removed_book_does_not_return(boot, book):
    mod = boot()
    _call(mod, "POST", "/api/books/add-paths", {"paths": [str(book)]})
    item = _call(mod, "GET", "/api/state")["queue"][0]["id"]
    assert _call(mod, "POST", f"/api/items/{item}/remove", {})["http_status"] == 200
    assert boot().state["queue"] == []


def test_processed_book_moves_to_library(boot, book):
    mod = boot()
    _call(mod, "POST", "/api/books/add-paths", {"paths": [str(book)]})
    res = _call(mod, "POST", "/api/processing/start", {"options": {"use_ai": False, "run_all": True}})
    assert res.get("ok"), res
    seen, deadline = [], time.monotonic() + 60
    while "run_done" not in seen and time.monotonic() < deadline:
        seen += [e["type"] for e in json.loads(mod.wait_events(1.0))]
    assert "run_done" in seen
    mod.flush()
    again = boot().state
    assert [e["title"] for e in again["library"]] == ["Каштанка"]
    assert again["queue"] == []
    assert "- Каштанка , пойдем!" in book.read_text(encoding="utf-8")  # исходник не тронут


def test_path_may_carry_a_query(boot, monkeypatch):
    from app.core.providers import openrouter_endpoints

    asked = []
    monkeypatch.setattr(openrouter_endpoints, "fetch_openrouter_endpoints",
                        lambda model, **kw: asked.append(model) or {"endpoints": [{"tag": "deepinfra"}]})
    res = _call(boot(), "GET", "/api/openrouter/endpoints?model=google%2Fgemini-2.5-flash")
    assert res["ok"] and res["endpoints"] == [{"tag": "deepinfra"}] and asked == ["google/gemini-2.5-flash"]


def test_log_for_reports_has_no_keys(boot, tmp_path):
    import logging

    mod = boot(Vault())
    _call(mod, "POST", "/api/providers/openrouter/config", {"patch": {"api_key": KEY}})
    logging.getLogger("fb2repair").warning("отказ: %s", KEY)
    log = tmp_path / "FB2RepairStudio" / "logs" / "fb2_repair_studio.log"
    text = log.read_text(encoding="utf-8")
    assert "отказ" in text and KEY not in text


def test_log_hides_key_from_the_vault(boot, tmp_path):
    import logging

    from app.core import diagnostics

    vault = Vault()
    _call(boot(vault), "POST", "/api/providers/custom/config", {"patch": {"api_key": "my-own-server-key"}})
    diagnostics.forget_secrets()
    boot(vault)  # новый запуск: ключ берётся из хранилища
    logging.getLogger("fb2repair").warning("отказ: %s", "my-own-server-key")
    log = tmp_path / "FB2RepairStudio" / "logs" / "fb2_repair_studio.log"
    assert "my-own-server-key" not in log.read_text(encoding="utf-8")


# -- порядок в библиотеке ---------------------------------------------------------------


def _shelf(mod, folder, *books):
    """Кладёт на полку книги (автор, название) и возвращает записи по названию."""
    folder.mkdir(exist_ok=True)
    paths = []
    for i, (first, last, title) in enumerate(books):
        path = folder / (f"{title}.fb2" if not last else f"book{i}.fb2")
        path.write_text(
            BOOK.replace("Антон</first", f"{first}</first").replace("Чехов</last", f"{last}</last")
            .replace("<book-title>Каштанка", f"<book-title>{title}").replace("крикнул столяр", f"крикнул столяр {i}"), encoding="utf-8")
        paths.append(str(path))
    _call(mod, "POST", "/api/books/add-paths", {"paths": paths})
    _call(mod, "POST", "/api/processing/start", {"options": {"use_ai": False, "run_all": True}})
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and "run_done" not in [e["type"] for e in json.loads(mod.wait_events(1.0))]:
        pass
    return {e["title"]: e for e in _call(mod, "GET", "/api/library")["library"]}


def _until_done(ask):
    deadline = time.monotonic() + 30
    while (answer := ask())["running"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not answer["running"]
    return answer


def _authors(mod):
    return {e["title"]: e["author_display"] for e in _call(mod, "GET", "/api/library")["library"]}


def test_same_authors_can_be_merged_and_split(boot, tmp_path):
    mod = boot()
    _shelf(mod, tmp_path / "in", ("Антон", "Чехов", "Каштанка"), ("А.", "Чехов", "Степь"))
    view = _call(mod, "POST", "/api/library/authors/overview", {})
    assert "library" not in view  # полка с каждым ответом слишком велика
    pair = view["authors"]["suggestions"][0]
    assert {pair["source"], pair["into"]} == {"Антон Чехов", "А. Чехов"}
    merged = _call(mod, "POST", "/api/library/authors/merge", {"sources": ["А. Чехов"], "into": "Антон Чехов"})
    assert merged["ok"] and merged["authors"]["merged"]
    assert _authors(mod) == {"Каштанка": "Антон Чехов", "Степь": "Антон Чехов"}
    assert _call(mod, "POST", "/api/library/authors/unmerge", {"name": "А. Чехов"})["ok"]
    assert _authors(mod)["Степь"] == "А. Чехов"


def test_file_name_in_title_is_fixed_and_can_be_reverted(boot, tmp_path):
    mod = boot()
    _call(mod, "POST", "/api/settings", {"patch": {"metadata_web_lookup": False}})
    book_id = _shelf(mod, tmp_path / "in", ("Иван", "Тургенев", "01. Муму"))["01. Муму"]["id"]
    _call(mod, "POST", "/api/library/metadata-scan/start", {})
    scan = _until_done(lambda: _call(mod, "POST", "/api/library/metadata-scan/status", {}))
    assert [(r["id"], r["title"], r["proposal"]["title"]) for r in scan["results"]] == [(book_id, "01. Муму", "Муму")]
    assert _call(mod, "POST", "/api/library/metadata-fix/apply", {"ids": [book_id]})["applied_count"] == 1
    assert _authors(mod) == {"Муму": "Иван Тургенев"}
    assert _call(mod, "POST", f"/api/library/{book_id}/metadata-fix/revert", {})["ok"]
    assert _authors(mod) == {"01. Муму": "Иван Тургенев"}


def test_leftover_files_are_deleted_and_books_stay(boot, tmp_path):
    mod = boot()
    _shelf(mod, tmp_path / "in", ("Антон", "Чехов", "Каштанка"))
    mod.flush()
    data = Path(mod.state["settings"]["library_dir"]).parent / "library"
    leftover = data / "sessions" / "lib_0123456789abcdef.json.gz"
    leftover.write_bytes(b"x")
    before = {p for p in data.rglob("*") if p.is_file()} - {leftover}

    def check():
        _call(mod, "POST", "/api/library/integrity/start", {})
        return _until_done(lambda: _call(mod, "GET", "/api/library/integrity/status"))

    report = check()
    assert report["summary"]["ok"] == 1 and [x["code"] for x in report["extras"]] == ["orphan_session"]
    # Чужой путь не удаляется, даже если его назвать прямо.
    kept = next(iter(before))
    removed = _call(mod, "POST", "/api/library/integrity/cleanup", {"paths": [str(leftover), str(kept)]})
    assert removed["ok"] and removed["errors"] == [] and removed["skipped"] == [str(kept)]
    assert not leftover.exists() and all(p.exists() for p in before)
    assert check()["extras"] == []


# -- ИИ ---------------------------------------------------------------------------------

KEY = "sk-or-test-0123456789abcdef"


class Vault:
    """Хранилище ключей вместо Android Keystore."""

    def __init__(self):
        self.text = None

    def load(self):
        return self.text

    def save(self, text):
        self.text = text


def _files_with(root, needle):
    return [p.name for p in root.rglob("*") if p.is_file() and needle.encode() in p.read_bytes()]


def test_key_is_kept_only_in_the_vault(boot, tmp_path):
    vault = Vault()
    mod = boot(vault)
    res = _call(mod, "POST", "/api/providers/openrouter/config", {"patch": {"api_key": KEY, "model": "a/b"}})
    assert KEY not in json.dumps(res) and res["settings"]["providers"]["openrouter"]["has_key"]
    assert _files_with(tmp_path, KEY) == []
    assert json.loads(vault.text) == {"openrouter": KEY}

    again = boot(vault)
    assert again._service._settings["api_key"] == KEY
    assert again.state["settings"]["model"] == "a/b"
    assert KEY not in json.dumps(again.state)
    assert _files_with(tmp_path, KEY) == []


def test_key_can_be_deleted(boot):
    vault = Vault()
    mod = boot(vault)
    _call(mod, "POST", "/api/providers/openrouter/config", {"patch": {"api_key": KEY}})
    res = _call(mod, "POST", "/api/providers/openrouter/config", {"patch": {"api_key": ""}})
    assert not res["settings"]["providers"]["openrouter"]["has_key"]
    assert json.loads(vault.text) == {}
    assert boot(vault)._service._settings["api_key"] == ""


def test_each_provider_keeps_its_key(boot):
    vault = Vault()
    mod = boot(vault)
    _call(mod, "POST", "/api/providers/openrouter/config", {"patch": {"api_key": KEY}})
    _call(mod, "POST", "/api/providers/google/config", {"patch": {"api_key": "AIza-test-key"}})
    _call(mod, "POST", "/api/settings", {"patch": {"active_provider": "google"}})
    settings = boot(vault)._service._settings
    assert settings["active_provider"] == "google" and settings["api_key"] == "AIza-test-key"
    assert settings["providers"]["openrouter"]["api_key"] == KEY


def test_without_vault_key_is_not_written(boot, tmp_path):
    _call(boot(), "POST", "/api/providers/openrouter/config", {"patch": {"api_key": KEY}})
    assert _files_with(tmp_path, KEY) == []


def test_damaged_vault_does_not_break_start(boot):
    vault = Vault()
    vault.text = "не json"
    assert not boot(vault).state["settings"]["providers"]["openrouter"]["has_key"]


def test_first_run_starts_without_ai(boot):
    mod = boot()
    assert mod.state["settings"]["use_ai"] is False
    _call(mod, "POST", "/api/settings", {"patch": {"use_ai": True}})
    assert boot().state["settings"]["use_ai"] is True


class FakeAI(BaseHTTPRequestHandler):
    """OpenAI-совместимый сервер: исправляет «что бы» на «чтобы» либо отвечает ошибкой. Ответ — поток SSE."""

    status = 200
    delay = 0.0
    seen: list = []

    def log_message(self, *args):
        pass

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._send(200, {"data": [{"id": "test-model", "pricing": {"prompt": "0.0000001", "completion": "0.0000004"}}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append((self.headers.get("Authorization"), body.get("model")))
        time.sleep(self.delay)
        if self.status != 200:
            return self._send(self.status, {"error": {"message": "bad key", "code": self.status}})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, finish in (({"role": "assistant", "content": _reply(body["messages"][-1]["content"])}, None), ({}, "stop")):
            chunk = {"id": "1", "object": "chat.completion.chunk", "model": "test-model",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if finish:
                chunk["usage"] = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


TYPOS = {"фанарь": "фонарь", "дваре": "дворе", "сегодян": "сегодня"}


def _reply(prompt):
    # Абзацы приходят строками «номер|текст».
    edits = [{"paragraph_id": int(n), "before": "что бы", "after": "чтобы", "category": "слитно-раздельно",
              "reason": "Слитно", "confidence": "high"} for n in re.findall(r"(?m)^(\d+)\|.*что бы", prompt)]
    edits += [{"paragraph_id": int(n), "before": bad, "after": TYPOS[bad], "category": "опечатка",
               "reason": f"Опечатка в слове «{TYPOS[bad]}»", "confidence": "low"}
              for n, bad in re.findall(r"(?m)^(\d+)\|.*(фанарь|дваре|сегодян)", prompt)]
    # Вторая проверка приходит строками «номер|(категория) «было» → «стало» | …».
    checks = [{"id": int(n), "allow": True} for n in re.findall(r"(?m)^(\d+)\|\(", prompt)]
    return json.dumps({"edits": edits, "heading_indices": [], "heading_ids": [], "merge_pairs": [], "merge": [], "results": checks})


@pytest.fixture()
def ai(boot, monkeypatch):
    """Мост, подключённый к тестовому серверу. Правило «только HTTPS» снято только здесь."""
    FakeAI.status, FakeAI.delay, FakeAI.seen = 200, 0.0, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    mod = boot(Vault())
    monkeypatch.setattr(mod, "_is_cloud_url", lambda url: True)
    _call(mod, "POST", "/api/settings", {"patch": {"metadata_web_lookup": False, "auto_audit_queue_metadata": False}})
    mod.url = f"http://127.0.0.1:{server.server_port}/v1"
    yield mod
    server.shutdown()
    server.server_close()


def _run(mod, options):
    res = _call(mod, "POST", "/api/processing/start", {"options": options})
    assert res.get("ok"), res
    events, deadline = [], time.monotonic() + 90
    while time.monotonic() < deadline and not any(e["type"] == "run_done" for e in events):
        events += json.loads(mod.wait_events(1.0))
    return events


def test_cloud_ai_from_connection_to_run(ai, book):
    """Путь пользователя: ключ, модель, смета, проверка, запуск."""
    res = _call(ai, "POST", "/api/connection/test", {"provider_id": "custom", "base_url": ai.url, "api_key": KEY})
    assert res["ok"] and res["models"] == ["test-model"] and KEY not in json.dumps(res)
    assert _call(ai, "POST", "/api/providers/custom/select-model", {"model": "test-model"})["ok"]

    _call(ai, "POST", "/api/books/add-paths", {"paths": [str(book)]})
    item = _call(ai, "GET", "/api/state")["queue"][0]["id"]
    options = {"use_ai": True, "ai_metadata": True, "ai_headings": True, "ai_ocr": True, "ai_proofread": True,
               "proofread_mode": "full", "item_ids": [item]}
    est = _call(ai, "POST", "/api/processing/cost-estimate", {"options": options})
    assert est["ai"] and est["books_to_process"] == 1
    assert _call(ai, "POST", "/api/processing/preflight", {"options": options})["ready"]

    events = _run(ai, options)
    assert FakeAI.seen and set(FakeAI.seen) == {(f"Bearer {KEY}", "test-model")}
    progress = [e for e in events if e["type"] == "progress"]
    assert progress and all("stage_detail" in e and "run_pct" in e for e in progress)
    assert all(not set(e) & {"library", "preview", "queue"} for e in events)
    done = events[-1]
    assert done["books_done"] == 1 and done["ai_outcome"]["state"] == "done" and done["retry_ai_ids"] == []
    assert any(c["after"].endswith("чтобы помочь.") for c in ai._service._items_by_id[item]["edits"])


def test_rejected_key_is_reported_and_can_be_retried(ai, book):
    _call(ai, "POST", "/api/connection/test", {"provider_id": "custom", "base_url": ai.url, "api_key": KEY})
    _call(ai, "POST", "/api/books/add-paths", {"paths": [str(book)]})
    FakeAI.status = 401
    item = _call(ai, "GET", "/api/state")["queue"][0]["id"]
    done = _run(ai, {"use_ai": True, "ai_proofread": True, "proofread_mode": "full", "item_ids": [item]})[-1]
    assert done["ai_outcome"]["reason"] == "auth" and done["retry_ai_ids"] == [item]
    FakeAI.status = 200
    assert _call(ai, "POST", "/api/processing/retry-ai", {"options": {"item_ids": [item]}})["ok"]


def test_stopped_book_continues_after_restart(ai, boot, tmp_path):
    """Обработку остановили, потом Android закрыл приложение: книга ждёт в очереди и продолжается с места."""
    long_book = tmp_path / "books" / "long.fb2"
    long_book.parent.mkdir(exist_ok=True)
    line = "<p>Старый дом стоял у реки, и каждое утро над водой поднимался густой туман номер {}. {}</p>"
    text = "".join(line.format(i, "Рыбаки выходили на берег раньше всех и долго смотрели вдаль. " * 4) for i in range(260))
    long_book.write_text(BOOK.replace("<p>- Каштанка", text + "<p>- Каштанка"), encoding="utf-8")
    _call(ai, "POST", "/api/connection/test", {"provider_id": "custom", "base_url": ai.url, "api_key": KEY})
    _call(ai, "POST", "/api/books/add-paths", {"paths": [str(long_book)]})
    item = _call(ai, "GET", "/api/state")["queue"][0]["id"]
    FakeAI.delay = 0.4
    options = {"use_ai": True, "ai_proofread": True, "proofread_mode": "full", "ai_concurrency": 1}
    assert _call(ai, "POST", "/api/processing/start", {"options": {**options, "item_ids": [item]}})["ok"]
    events, deadline = [], time.monotonic() + 60
    while time.monotonic() < deadline and not any(e["type"] == "run_done" for e in events):
        events += json.loads(ai.wait_events(0.5))
        if len(FakeAI.seen) >= 3:
            _call(ai, "POST", "/api/processing/stop")
    assert events[-1]["stopped"]
    ai.flush()
    before = len(FakeAI.seen)

    again = boot()
    queue = again.state["queue"]
    assert [q["has_checkpoint"] for q in queue] == [True]
    FakeAI.delay = 0.0
    # Ключ в этом тесте жил только в памяти прошлого запуска, поэтому подключаемся заново.
    again._is_cloud_url = lambda url: True
    _call(again, "POST", "/api/connection/test", {"provider_id": "custom", "base_url": ai.url, "api_key": KEY})
    total = _run(again, {**options, "item_ids": [queue[0]["id"]]})[-1]
    assert total["books_done"] == 1 and total["ai_outcome"]["state"] == "done"
    assert len(FakeAI.seen) - before < queue[0]["checkpoint_total"]  # готовые порции второй раз не отправлены
    again.flush()
    assert boot().state["queue"] == []


# -- проверка правок ----------------------------------------------------------------------


def _edits_of(mod, entry):
    return _call(mod, "GET", f"/api/mobile/books/{entry}/edits")["edits"]


def _decide(mod, entry, **decisions):
    return _call(mod, "POST", f"/api/mobile/books/{entry}/decide", {"decisions": decisions})


def _text(mod, entry):
    return Path(_call(mod, "GET", "/api/library")["library"][0]["output_path"]).read_text(encoding="utf-8")


@pytest.fixture()
def reviewed(ai, book):
    """Обработанная книга: три опечатки движок считает спорными и ждёт решения человека."""
    lines = ("На краю поля стоял старый фанарь с тусклым стеклом.", "Во дваре тихо падал первый мокрый снег.",
             "Мы выходим ровно сегодян на рассвете.", "Вечером в доме было тепло.")
    book.write_text(BOOK.replace("<p>- Каштанка", "".join(f"<p>{x}</p>" for x in lines) + "<p>- Каштанка"), encoding="utf-8")
    _call(ai, "POST", "/api/connection/test", {"provider_id": "custom", "base_url": ai.url, "api_key": KEY})
    _call(ai, "POST", "/api/books/add-paths", {"paths": [str(book)]})
    item = _call(ai, "GET", "/api/state")["queue"][0]["id"]
    _run(ai, {"use_ai": True, "ai_proofread": True, "proofread_mode": "full", "item_ids": [item]})
    ai.entry = _call(ai, "GET", "/api/library")["library"][0]["id"]
    return ai


def _pending(mod, entry):
    return [e["id"] for e in _edits_of(mod, entry) if e["decision"] == "pending"]


def test_disputed_edits_come_ready_for_the_screen(reviewed):
    edits = _edits_of(reviewed, reviewed.entry)
    first, *_ = disputed = [e for e in edits if e["decision"] == "pending"]
    assert len(disputed) == 3 and not any(e["locked"] for e in disputed)
    assert first["parts"] == [
        [0, "На краю поля стоял старый "], [-1, "фанарь"], [1, "фонарь"], [0, " с тусклым стеклом."]]
    assert first["reason"] == "Опечатка в слове «фонарь»" and first["chapter"] == "Глава 1"
    assert first["next"].startswith("Во дваре")
    assert all("lead" not in e for e in edits if e["decision"] == "accepted")


def test_decisions_reach_the_saved_book(reviewed, boot):
    """Решения переживают закрытие приложения, а непроверенное без ответа человека не сохраняется."""
    first, second, third = _pending(reviewed, reviewed.entry)
    assert _decide(reviewed, reviewed.entry, **{first: "accepted", second: "rejected"})["updated"] == 2
    assert _call(reviewed, "GET", "/api/library")["library"][0]["pending_review_count"] == 1

    mod = boot(Vault())
    assert _pending(mod, reviewed.entry) == [third]
    asked = _call(mod, "POST", f"/api/mobile/books/{reviewed.entry}/save", {})
    assert not asked["ok"] and asked["code"] == "pending_review" and asked["pending"] == 1
    assert _call(mod, "POST", f"/api/mobile/books/{reviewed.entry}/save", {"pending_action": "reject"})["ok"]
    text = _text(mod, reviewed.entry)
    assert "фонарь" in text and "дваре" in text and "сегодян" in text and "чтобы помочь" in text


def test_undo_returns_the_question_and_the_text(reviewed):
    first = _pending(reviewed, reviewed.entry)[0]
    _decide(reviewed, reviewed.entry, **{first: "accepted"})
    _decide(reviewed, reviewed.entry, **{first: "pending"})
    assert len(_pending(reviewed, reviewed.entry)) == 3
    _call(reviewed, "POST", f"/api/mobile/books/{reviewed.entry}/save", {"pending_action": "reject"})
    assert "фанарь" in _text(reviewed, reviewed.entry)


def test_accepting_the_rest_while_saving(reviewed):
    assert _call(reviewed, "POST", f"/api/mobile/books/{reviewed.entry}/save", {"pending_action": "accept"})["ok"]
    text = _text(reviewed, reviewed.entry)
    assert "фонарь" in text and "дворе" in text and "сегодня" in text


def test_saved_book_can_lose_an_edit_and_be_saved_again(reviewed):
    _call(reviewed, "POST", f"/api/mobile/books/{reviewed.entry}/save", {"pending_action": "accept"})
    joined = next(e["id"] for e in _edits_of(reviewed, reviewed.entry) if [1, "чтобы"] in e["parts"])
    _decide(reviewed, reviewed.entry, **{joined: "rejected"})
    entry = _call(reviewed, "GET", "/api/library")["library"][0]
    assert entry["unsaved"]
    assert _call(reviewed, "POST", f"/api/mobile/books/{reviewed.entry}/save", {})["ok"]
    entry = _call(reviewed, "GET", "/api/library")["library"][0]
    assert not entry["unsaved"] and not entry["is_draft"]
    assert "что бы помочь" in _text(reviewed, reviewed.entry)


def test_closed_review_frees_the_book(reviewed, boot):
    mod = boot(Vault())
    first = _pending(mod, reviewed.entry)[0]
    assert len(mod._service._items_by_id) == 1
    _decide(mod, reviewed.entry, **{first: "accepted"})
    _call(mod, "POST", f"/api/mobile/books/{reviewed.entry}/close", {})
    assert mod._service._items_by_id == {}
    assert first not in _pending(mod, reviewed.entry) and len(_pending(mod, reviewed.entry)) == 2


def test_heading_cannot_be_rejected_alone(boot, book):
    book.write_text(BOOK.replace("<p>- Каштанка", "<p>ГЛАВА ВТОРАЯ</p><p>- Каштанка"), encoding="utf-8")
    mod = boot()
    _call(mod, "POST", "/api/books/add-paths", {"paths": [str(book)]})
    _run(mod, {"use_ai": False, "run_all": True})
    entry = _call(mod, "GET", "/api/library")["library"][0]["id"]
    heading = next(e for e in _edits_of(mod, entry) if e["kind"] == "heading")
    assert heading["locked"] and heading["parts"] == [
        [-1, "Обычный абзац:"], [1, "Заголовок главы:"], [0, " ГЛАВА ВТОРАЯ"]]
    assert _decide(mod, entry, **{heading["id"]: "rejected"})["updated"] == 0


def test_edits_of_a_missing_book(boot):
    res = _call(boot(), "GET", "/api/mobile/books/none/edits")
    assert not res["ok"] and res["message"]


@pytest.mark.parametrize("old,new,parts", [
    ("a <mark class=\"w-del\">b</mark> c", "a  c", [[0, "a "], [-1, "b"], [0, " c"]]),
    ("a c", "a <mark class=\"w-ins\">b </mark>c", [[0, "a "], [1, "b "], [0, "c"]]),
    ("&lt;x&gt;<mark class=\"w-del\"><span class=\"diff-ws\">·</span></mark>", "&lt;x&gt;", [[0, "<x>"], [-1, "·"]]),
    ("один", "два", [[-1, "один"], [1, "два"]]),
    ("", "<mark class=\"w-ins\">новое</mark>", [[1, "новое"]]),
    ("", "", []),
])
def test_diff_is_merged_into_one_line(old, new, parts):
    import mobile_bridge

    assert mobile_bridge._merge_diff(old, new) == parts


def test_error_does_not_mention_files_the_phone_cannot_open():
    import mobile_bridge

    note = "Исправить не удалось. Исходный файл не изменён. Черновик и отчёт об ошибках сохранены рядом: a_invalid.fb2."
    shown = mobile_bridge._for_screens({"queue": [{"id": "1", "stage_detail": note}, {"id": "2"}]})["queue"]
    assert [i["stage_detail"] for i in shown] == ["Исправить не удалось. Исходный файл не изменён.", ""]


# -- EPUB, копии, корзина, расходы, повторная обработка -------------------------------------

EPUB = Path(__file__).resolve().parents[2] / "test_books" / "epub_story.epub"
NO_AI = {"use_ai": False}


def _repair(mod, path, fmt):
    """Как на телефоне: добавить файл, назначить формат, починить без ИИ, сохранить."""
    _call(mod, "POST", "/api/books/add-paths", {"paths": [str(path)]})
    item = next(i for i in _call(mod, "GET", "/api/state")["queue"] if i["path"] == str(path))["id"]
    assert _call(mod, "POST", "/api/queue/output-format", {"ids": [item], "format": fmt})["changed"] == [item]
    done = _run(mod, {**NO_AI, "item_ids": [item]})[-1]
    assert done["books_done"] == 1
    entry = next(e for e in _call(mod, "GET", "/api/library")["library"] if e["source_path"] == str(path))
    assert _call(mod, "POST", f"/api/mobile/books/{entry['id']}/save", {})["ok"]
    return next(e for e in _call(mod, "GET", "/api/library")["library"] if e["id"] == entry["id"])


@pytest.fixture()
def epub(tmp_path):
    path = tmp_path / "books" / "story.epub"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(EPUB.read_bytes())
    return path


@pytest.mark.parametrize(("source", "fmt", "copy"), [
    ("epub", "epub", "fb2"), ("epub", "fb2", "epub"), ("book", "epub", "fb2"), ("book", "fb2", "epub"),
])
def test_formats_and_copies(boot, tmp_path, request, source, fmt, copy):
    """Готовая книга лежит в выбранном формате, а копию можно отправить в другом."""
    mod = boot()
    entry = _repair(mod, request.getfixturevalue(source), fmt)
    assert entry["out_format"] == fmt and entry["output_path"].endswith("." + fmt) and entry["output_exists"]
    target = tmp_path / "cache" / f"copy.{copy}"
    target.parent.mkdir()
    res = _call(mod, "POST", f"/api/library/{entry['id']}/export-copy", {"format": copy, "path": str(target)})
    assert res["ok"], res
    assert target.read_bytes()[:2] == (b"PK" if copy == "epub" else b"<?")


def test_same_book_in_two_formats_is_repaired_twice(boot, book, tmp_path):
    mod = boot()
    saved = _repair(mod, book, "fb2")
    twin = tmp_path / "books" / "twin.epub"
    assert _call(mod, "POST", f"/api/library/{saved['id']}/export-copy", {"format": "epub", "path": str(twin)})["ok"]
    other = book.with_name("other.fb2")
    other.write_text(BOOK.replace("столяр", "плотник"), encoding="utf-8")
    _call(mod, "POST", "/api/books/add-paths", {"paths": [str(twin), str(other)]})
    items = [i["id"] for i in _call(mod, "GET", "/api/state")["queue"] if i["status"] == "pending"]
    assert len(items) == 2
    assert _run(mod, {**NO_AI, "item_ids": items})[-1]["books_done"] == 2


def test_saved_book_is_repaired_again_from_the_source(ai, book):
    """Починили без ИИ, потом решили вычитать с ИИ: готовый файл не трогаем до нового сохранения."""
    saved = _repair(ai, book, "fb2")
    before = Path(saved["output_path"]).read_bytes()
    _call(ai, "POST", "/api/connection/test", {"provider_id": "custom", "base_url": ai.url, "api_key": KEY})
    again = _call(ai, "POST", f"/api/mobile/books/{saved['id']}/again", {})
    assert again["ok"] and again["id"] in [i["id"] for i in _call(ai, "GET", "/api/state")["queue"]]
    # Проверка правок закрывается при уходе с книги, очередь от этого не страдает.
    _call(ai, "POST", f"/api/mobile/books/{saved['id']}/close", {})
    done = _run(ai, {"use_ai": True, "ai_proofread": True, "proofread_mode": "full", "item_ids": [again["id"]]})[-1]
    assert done["books_done"] == 1 and FakeAI.seen
    library = _call(ai, "GET", "/api/library")["library"]
    assert [e["id"] for e in library] == [saved["id"]]
    assert Path(saved["output_path"]).read_bytes() == before
    assert _call(ai, "POST", f"/api/mobile/books/{saved['id']}/save", {"pending_action": "accept"})["ok"]
    assert "чтобы помочь" in _text(ai, saved["id"])


@pytest.mark.parametrize(("source", "first", "then"), [("book", "fb2", "epub"), ("book", "epub", "fb2"), ("epub", "epub", "fb2"), ("epub", "fb2", "epub")])
def test_repaired_again_in_another_format(boot, request, source, first, then):
    """Формат, выбранный перед повторным запуском, важнее того, в котором книга лежала."""
    mod = boot()
    saved = _repair(mod, request.getfixturevalue(source), first)
    item = _call(mod, "POST", f"/api/mobile/books/{saved['id']}/again", {})["id"]
    _call(mod, "POST", "/api/queue/output-format", {"ids": [item], "format": then})
    assert _run(mod, {**NO_AI, "item_ids": [item]})[-1]["books_done"] == 1
    assert _call(mod, "POST", f"/api/mobile/books/{saved['id']}/save", {})["ok"]
    [now] = _call(mod, "GET", "/api/library")["library"]
    assert now["id"] == saved["id"] and now["out_format"] == then and not now["is_draft"]
    assert now["output_path"].endswith("." + then)
    assert Path(now["output_path"]).read_bytes()[:2] == (b"PK" if then == "epub" else b"<?")


@pytest.mark.parametrize("again", [False, True])
def test_draft_keeps_the_chosen_format_after_restart(boot, book, again):
    """Android закрыл приложение между обработкой и сохранением: выбранный EPUB не должен стать FB2."""
    mod = boot()
    if again:
        item = _call(mod, "POST", f"/api/mobile/books/{_repair(mod, book, 'fb2')['id']}/again", {})["id"]
    else:
        _call(mod, "POST", "/api/books/add-paths", {"paths": [str(book)]})
        item = _call(mod, "GET", "/api/state")["queue"][0]["id"]
    _call(mod, "POST", "/api/queue/output-format", {"ids": [item], "format": "epub"})
    _run(mod, {**NO_AI, "item_ids": [item]})
    mod = boot()
    [draft] = mod.state["library"]
    assert draft["is_draft"] and draft["out_format"] == "epub"
    assert _call(mod, "POST", f"/api/mobile/books/{draft['id']}/save", {})["ok"]
    [saved] = _call(mod, "GET", "/api/library")["library"]
    assert saved["out_format"] == "epub" and Path(saved["output_path"]).read_bytes()[:2] == b"PK"


def test_expenses_of_a_run(reviewed):
    from app.core import usage_ledger

    # Тестовый сервер локальный, для движка он бесплатный: платный запрос добавляем сами.
    reviewed._service._ledger.append(usage_ledger.make_event(
        event_id="paid", book_id=reviewed.entry, book_title="Каштанка", provider="custom", model="test-model",
        requests=1, tokens_in=1000, tokens_out=100, cost_usd=0.25))
    stats = _call(reviewed, "POST", "/api/usage/stats", {"period": "7d", "bucket": "auto", "tz_offset_min": 180})
    assert stats["ok"] and len(stats["series"]) == 7
    assert stats["total"]["cost_usd"] == 0.25 and stats["total"]["requests"] > 1
    assert [(b["book_id"], b["title"]) for b in stats["books"]] == [(reviewed.entry, "Каштанка")]
    assert [m["model"] for m in stats["models"]] == ["test-model"]
    own = _call(reviewed, "POST", "/api/usage/stats", {"period": "all", "book_id": reviewed.entry})
    assert own["total"]["cost_usd"] == stats["total"]["cost_usd"] and own["book_title"] == "Каштанка"
    entry = _call(reviewed, "GET", "/api/library")["library"][0]
    assert entry["ledger_cost_usd"] == pytest.approx(stats["total"]["cost_usd"])


def test_trash_keeps_restores_and_discards(boot, book):
    mod = boot()
    entry = _repair(mod, book, "fb2")
    for action, left in (("restore", 1), ("discard", 0)):
        assert _call(mod, "POST", f"/api/library/{entry['id']}/remove", {"delete_files": False})["ok"]
        item = _call(mod, "GET", "/api/library/trash")["items"][0]
        assert item["title"] == "Каштанка" and item["author"] and item["removed_ms"] > 0 and item["format"] == "fb2"
        res = _call(mod, "POST", f"/api/library/trash/{item['token']}/{action}")
        assert res["ok"] and res["items"] == [] and len(res["library"]) == left


@pytest.mark.parametrize("fmt", ["fb2", "epub"])
def test_book_data_is_written_to_the_file(boot, book, epub, fmt):
    mod = boot()
    entry = _repair(mod, book if fmt == "fb2" else epub, fmt)
    url = f"/api/library/{entry['id']}/metadata/edit"
    bad = _call(mod, "POST", url, {"values": {"title": "", "author": "Чехов", "series": "", "series_no": "5"}})
    assert not bad["ok"] and set(bad["errors"]) == {"title", "author", "series_no"}
    values = {"title": "Рыжая собака", "author": "Антон Павлович Чехов", "series": "Рассказы", "series_no": "3"}
    res = _call(mod, "POST", url, {"values": values})
    assert res["ok"] and res["changed"], res
    now = _call(mod, "GET", "/api/library")["library"][0]
    assert (now["title"], now["series"], now["series_no"]) == ("Рыжая собака", "Рассказы", 3)
    raw = Path(now["output_path"]).read_bytes()
    if fmt == "epub":
        with zipfile.ZipFile(now["output_path"]) as z:
            raw = b"".join(z.read(n) for n in z.namelist() if n.endswith(".opf"))
    assert "Рыжая собака".encode() in raw


def test_dictionary_and_recheck_are_kept(boot):
    mod = boot()
    assert _call(mod, "POST", "/api/dictionary/custom", {"terms": ["Велес", " Велес ", "Сталкер"]})["ok"]
    _call(mod, "POST", "/api/settings", {"patch": {"verify_review_edits": False}})
    mod.flush()
    settings = boot().state["settings"]
    assert settings["custom_dictionary"] == ["Велес", "Сталкер"] and settings["verify_review_edits"] is False


def test_language_of_a_waiting_book(boot, book):
    mod = boot()
    _call(mod, "POST", "/api/books/add-paths", {"paths": [str(book)]})
    item = _call(mod, "GET", "/api/state")["queue"][0]
    assert (item["language"], item["language_override"]) == ("ru", "")
    res = _call(mod, "POST", f"/api/items/{item['id']}/language", {"language": "en"})
    assert res["ok"] and res["queue"][0]["language_override"] == "en"


# -- ручная правка абзаца -----------------------------------------------------------------


def _rewrite(mod, edit, text):
    return _call(mod, "POST", f"/api/mobile/books/{mod.entry}/rewrite", {"id": edit, "text": text})


def _card(mod, edit):
    return next(e for e in _edits_of(mod, mod.entry) if e["id"] == edit)


def test_paragraph_is_rewritten_instead_of_a_disputed_edit(reviewed, boot):
    """Предложение ИИ уточняют руками: спорная правка решена, в файл попадает текст человека."""
    first, second, third = _pending(reviewed, reviewed.entry)
    offered = _call(reviewed, "POST", f"/api/mobile/books/{reviewed.entry}/paragraph", {"id": first})
    assert offered == {"ok": True, "http_status": 200, "text": "На краю поля стоял старый фонарь с тусклым стеклом.", "pending": False}
    assert _pending(reviewed, reviewed.entry) == [first, second, third]  # пока только посмотрели

    res = _rewrite(reviewed, first, "На краю поля стоял  ржавый фонарь\nс тусклым стеклом.")
    assert res["ok"] and res["manual"] and res["decisions"] == {first: "accepted"}
    manual = _card(reviewed, res["manual"])
    assert manual["kind"] == "manual" and not manual["locked"] and [1, "ржавый"] in manual["parts"]
    assert _card(reviewed, first)["covered"] and _card(reviewed, first)["locked"]
    order = [e["id"] for e in _edits_of(reviewed, reviewed.entry)]
    assert order.index(res["manual"]) == order.index(first) + 1
    assert _decide(reviewed, reviewed.entry, **{first: "rejected"})["updated"] == 0

    mod = boot(Vault())
    mod.entry = reviewed.entry
    assert _card(mod, first)["covered"] and _pending(mod, mod.entry) == [second, third]
    assert _call(mod, "POST", f"/api/mobile/books/{mod.entry}/save", {"pending_action": "reject"})["ok"]
    assert "стоял ржавый фонарь с тусклым стеклом." in _text(mod, mod.entry)


def test_manual_edit_can_be_undone_and_changed(reviewed):
    first = _pending(reviewed, reviewed.entry)[0]
    one = _rewrite(reviewed, first, "Текст первый.")["manual"]
    refused = _rewrite(reviewed, first, "Поверх старой правки.")
    assert not refused["ok"] and refused["message"]
    two = _rewrite(reviewed, one, "Текст второй.")["manual"]
    assert one != two and _card(reviewed, one)["covered"]
    _decide(reviewed, reviewed.entry, **{two: "rejected"})
    assert not _card(reviewed, one)["covered"]
    _decide(reviewed, reviewed.entry, **{one: "rejected"})
    _decide(reviewed, reviewed.entry, **{first: "accepted"})
    back = _decide(reviewed, reviewed.entry, **{one: "accepted"})  # абзац уже другой
    assert not back["ok"] and back["message"]
    _call(reviewed, "POST", f"/api/mobile/books/{reviewed.entry}/save", {"pending_action": "reject"})
    text = _text(reviewed, reviewed.entry)
    assert "старый фонарь с тусклым" in text and "Текст" not in text


@pytest.mark.parametrize(("text", "decision"), [
    ("На краю поля стоял старый фанарь с тусклым стеклом.", "rejected"),
    ("На краю поля стоял старый фонарь с тусклым стеклом.", "accepted"),
])
def test_unchanged_text_is_just_a_decision(reviewed, text, decision):
    first = _pending(reviewed, reviewed.entry)[0]
    total = len(_edits_of(reviewed, reviewed.entry))
    res = _rewrite(reviewed, first, text)
    assert res["ok"] and res["manual"] == "" and res["decisions"] == {first: decision}
    assert _card(reviewed, first)["decision"] == decision and len(_edits_of(reviewed, reviewed.entry)) == total


def test_paragraph_cannot_become_empty(reviewed):
    res = _rewrite(reviewed, _pending(reviewed, reviewed.entry)[0], " \n ")
    assert not res["ok"] and res["message"]


@pytest.mark.parametrize("fmt", ["fb2", "epub"])
def test_paragraph_of_an_epub_is_rewritten(boot, book, tmp_path, fmt):
    mod = boot()
    book.write_text(BOOK.replace("<p>- Каштанка", "<p>- Кто там ? - спросил он.</p><p>- Каштанка"), encoding="utf-8")
    epub = tmp_path / "books" / "twin.epub"
    source = _repair(mod, book, "fb2")["id"]
    _call(mod, "POST", f"/api/library/{source}/export-copy", {"format": "epub", "path": str(epub)})
    typos = zipfile.ZipFile(epub)
    with zipfile.ZipFile(epub.with_name("dirty.epub"), "w") as out:
        for info in typos.infolist():
            raw = typos.read(info).decode("utf-8") if info.filename.endswith("html") else typos.read(info)
            out.writestr(info, raw.replace("— ", "- ") if isinstance(raw, str) else raw)
    typos.close()
    mod.entry = _repair(mod, epub.with_name("dirty.epub"), fmt)["id"]
    done = 0
    for edit in [e for e in _edits_of(mod, mod.entry) if not e["locked"]][:3]:
        res = _rewrite(mod, edit["id"], f"Written by hand {done}, “with quotes” & signs <b>.")
        assert res["ok"] and res["manual"], res
        done += 1
    assert done
    assert _call(mod, "POST", f"/api/mobile/books/{mod.entry}/save", {})["ok"]
    entry = next(e for e in _call(mod, "GET", "/api/library")["library"] if e["id"] == mod.entry)
    path = Path(entry["output_path"])
    assert path.suffix == f".{fmt}"
    if fmt == "fb2":
        text = path.read_text(encoding="utf-8")
    else:
        with zipfile.ZipFile(path) as z:
            text = "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith("html"))
    assert text.count("“with quotes” &amp; signs &lt;b&gt;.") == done
    assert not [e for e in _edits_of(mod, mod.entry) if e["kind"] == "manual" and e["locked"]]


# -- вычитка, которую ИИ не закончил ------------------------------------------------------


@pytest.fixture()
def unfinished(ai, tmp_path, monkeypatch):
    """Сервер перестал принимать ключ на середине книги: книга на полке, но проверена не вся."""
    path = tmp_path / "books" / "long.fb2"
    path.parent.mkdir(exist_ok=True)
    lines = "".join(f"<p>Старый дом стоял у реки, и над водой поднимался густой туман номер {i}. "
                    + "Рыбаки выходили на берег раньше всех и долго смотрели вдаль. " * 4 + "</p>" for i in range(160))
    typo = ("<p>На краю поля стоял старый фанарь с тусклым стеклом.</p><p>Во дваре тихо падал первый мокрый снег.</p>"
            "<p>Он вышел из за угла.</p><p>Она вышла из за дома.</p>")
    path.write_text(BOOK.replace("<p>- Каштанка", typo + lines + "<p>- Каштанка"), encoding="utf-8")
    _call(ai, "POST", "/api/connection/test", {"provider_id": "custom", "base_url": ai.url, "api_key": KEY})
    _call(ai, "POST", "/api/books/add-paths", {"paths": [str(path)]})
    item = _call(ai, "GET", "/api/state")["queue"][0]["id"]
    answer = FakeAI.do_POST

    def flaky(self):
        type(self).status = 401 if len(FakeAI.seen) >= 3 else 200
        answer(self)

    with monkeypatch.context() as patch:
        patch.setattr(FakeAI, "do_POST", flaky)
        done = _run(ai, {"use_ai": True, "ai_proofread": True, "proofread_mode": "full", "ai_concurrency": 1, "item_ids": [item]})[-1]
    FakeAI.status = 200
    assert done["ai_outcome"]["state"] == "partial"
    [entry] = _call(ai, "GET", "/api/library")["library"]
    assert entry["has_checkpoint"] and entry["status"] == "done"
    ai.entry = entry["id"]
    return ai


def test_disputed_edits_found_before_the_break_are_not_lost(unfinished, boot):
    """Раньше их показывали только после конца проверки, и сохранение книги их теряло."""
    lamp, yard = _pending(unfinished, unfinished.entry)
    _decide(unfinished, unfinished.entry, **{lamp: "accepted"})
    unfinished.flush()
    mod = boot(Vault())
    assert _pending(mod, unfinished.entry) == [yard]
    assert _call(mod, "POST", f"/api/mobile/books/{unfinished.entry}/save", {})["code"]  # спросит про оставшуюся
    assert _call(mod, "POST", f"/api/mobile/books/{unfinished.entry}/save", {"pending_action": "accept"})["ok"]
    text = _text(mod, unfinished.entry)
    assert "старый фонарь" in text and "Во дворе" in text

def test_unfinished_book_can_be_saved_after_restart(unfinished, boot):
    mod = boot(Vault())
    res = _call(mod, "POST", f"/api/mobile/books/{unfinished.entry}/save", {"pending_action": "accept"})
    assert res["ok"], res
    [entry] = _call(mod, "GET", "/api/library")["library"]
    assert not entry["is_draft"] and not entry["has_checkpoint"]


def test_unfinished_book_stays_on_the_shelf_while_ai_is_unavailable(unfinished, boot):
    mod = boot(Vault())
    mod._is_cloud_url = lambda url: True
    dead = {"patch": {"base_url": "http://127.0.0.1:9/v1"}}
    assert _call(mod, "POST", "/api/providers/custom/config", dead)["ok"]
    res = _call(mod, "POST", f"/api/mobile/books/{unfinished.entry}/resume", {})
    assert not res["ok"] and res["reason"], res
    assert _call(mod, "GET", "/api/state")["queue"] == [] and not mod._service._running
    assert _edits_of(mod, unfinished.entry)
    assert _call(mod, "POST", f"/api/mobile/books/{unfinished.entry}/save", {"pending_action": "accept"})["ok"]


@pytest.mark.parametrize("restart", [True, False])
def test_unfinished_book_is_finished_with_ai(unfinished, boot, restart):
    """Сменили сценарий, закрыли приложение, вернулись: вычитка идёт с места обрыва, решения на месте."""
    mod = unfinished
    his, hers = [e["id"] for e in _edits_of(mod, mod.entry) if e["kind"] == "proofread" and e["decision"] == "accepted"]
    lamp, yard = _pending(mod, mod.entry)
    _decide(mod, mod.entry, **{his: "rejected", lamp: "accepted"})
    assert _rewrite(mod, hers, "Она вышла из-за старого дома.")["manual"]
    _call(mod, "POST", "/api/settings", {"patch": {"use_ai": False, "proofread_mode": "smart"}})
    if restart:
        mod = boot(Vault())
        mod._is_cloud_url = lambda url: True
        mod.entry = unfinished.entry
        _call(mod, "POST", "/api/connection/test", {"provider_id": "custom", "base_url": unfinished.url, "api_key": KEY})
    before = len(FakeAI.seen)
    res = _call(mod, "POST", f"/api/mobile/books/{mod.entry}/resume", {})
    assert res["ok"], res
    events, deadline = [], time.monotonic() + 60
    while time.monotonic() < deadline and not any(e["type"] == "run_done" for e in events):
        events += json.loads(mod.wait_events(1.0))
    assert events[-1]["ai_outcome"]["state"] == "done"
    assert len(FakeAI.seen) - before <= 17  # из 18 порций две уже вычитаны
    [entry] = _call(mod, "GET", "/api/library")["library"]
    assert entry["id"] == mod.entry and not entry["has_checkpoint"] and entry["is_draft"]
    manual = next(e for e in _edits_of(mod, mod.entry) if e["kind"] == "manual")
    assert manual["parts"] == [[0, "Она вышла из-за "], [1, "старого "], [0, "дома."]]
    # Решённое до продолжения второй раз не спрашивают, нерешённое не двоится.
    assert _pending(mod, mod.entry) == [yard]
    assert _call(mod, "POST", f"/api/mobile/books/{mod.entry}/save", {"pending_action": "accept"})["ok"]
    text = _text(mod, mod.entry)
    assert "чтобы помочь" in text and "Он вышел из за угла." in text and "Она вышла из-за старого дома." in text
    assert "фонарь" in text and "Во дворе тихо" in text  # найденное до обрыва не потерялось
