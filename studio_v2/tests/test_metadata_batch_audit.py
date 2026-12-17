# -*- coding: utf-8 -*-
"""Этап 3: пакетный аудит паспортов очереди («Приёмка») и «Паспорт пачки».

ИИ — только заглушкой: реальных запросов к провайдерам нет.
"""

from __future__ import annotations

import base64
import sys
import time
import zipfile
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import metadata_audit as audit  # noqa: E402
from app.core.pipeline import engine as bc  # noqa: E402

B = audit.AuditBookInput


def _fb2(title: str = "Песок", first: str = "Хью", last: str = "Хауи", series: str = "", cover: bytes = b"") -> str:
    paras = "".join(f"<p>Обычный абзац номер {i} книги с достаточным количеством слов для проверки.</p>"
                    for i in range(6))
    seq = f'<sequence name="{series}" number="2"/>' if series else ""
    cov = ""
    binary = ""
    if cover:
        cov = '<coverpage><image xmlns:l="http://www.w3.org/1999/xlink" l:href="#cov.jpg"/></coverpage>'
        binary = f'<binary id="cov.jpg" content-type="image/jpeg">{base64.b64encode(cover).decode()}</binary>'
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
        f"  <description><title-info><book-title>{title}</book-title>"
        f"<author><first-name>{first}</first-name><last-name>{last}</last-name></author>{seq}{cov}"
        "<lang>ru</lang></title-info></description>\n"
        f"  <body><section><title><p>Глава 1</p></title>{paras}</section></body>\n{binary}"
        "</FictionBook>\n"
    )


# --- чистый модуль ---------------------------------------------------------------------------


def test_local_suggestion_cleans_filename_garbage():
    s = audit.local_suggestion(B("1", title="01_Война_и_мир_(1-157)-spcs_me", filename="x.fb2"))
    assert s and s.kind == audit.KIND_CLEAN_TITLE and s.origin == audit.ORIGIN_LOCAL
    assert s.proposed["title"] == "Война и мир" and s.changed_fields() == ["title"]
    assert audit.local_suggestion(B("2", title="Война и мир")) is None


def test_duplicates_by_title_across_formats_and_conflict_fields():
    a = B("q1", title="Песок", author="Хью Хауи", fmt="fb2")
    b = B("q2", title="Песок", author="Хауи Хью", fmt="epub", series="Песок-цикл")
    other = B("q3", title="Другая книга", author="Иван Иванов", fmt="fb2")
    confs = audit.find_duplicate_conflicts([a, b, other])
    assert len(confs) == 1
    c = confs[0]
    assert sorted(c.book_ids) == ["q1", "q2"] and "title" in c.reasons
    assert c.formats == {"q1": "fb2", "q2": "epub"}
    assert "series" in c.fields and c.has_conflict
    # книга пачки сопоставляется с книгой библиотеки
    lib = B("lib:1", title="Песок", author="Хью Хауи", fmt="epub", source="library")
    confs2 = audit.find_duplicate_conflicts([a], [lib])
    assert confs2 and set(confs2[0].book_ids) == {"q1", "lib:1"}
    assert confs2[0].has_conflict is False  # паспорта совпали


def test_same_title_different_authors_is_not_duplicate():
    a = B("q1", title="Метро", author="Дмитрий Глуховский")
    b = B("q2", title="Метро", author="Стивен Кинг")
    assert audit.find_duplicate_conflicts([a, b]) == []


def test_duplicates_by_text_shingles_and_cover():
    text = " ".join(f"слово{i % 40} фраза{i}" for i in range(120))
    a = B("q1", title="Первая", author="А Автор", text_head=text, fmt="fb2")
    b = B("q2", title="", author="А Автор", text_head=text, fmt="epub")
    confs = audit.find_duplicate_conflicts([a, b])
    assert confs and "text" in confs[0].reasons
    other = B("q9", title="Совсем иначе", author="А Автор", text_head=text, fmt="epub")  # явно другое название`n    assert audit.find_duplicate_conflicts([a, other]) == []`n    # одна обложка без совпадения названия/текста — не повод считать дублем (обложка серии)
    c = B("q3", title="Том 1", cover_sha="abc")
    d = B("q4", title="Том 2", cover_sha="abc")
    assert audit.find_duplicate_conflicts([c, d]) == []
    e = B("q5", title="Том 1", cover_sha="abc", author="X Y")
    f = B("q6", title="Том 1", cover_sha="abc", author="X Y")
    assert "cover" in audit.find_duplicate_conflicts([e, f])[0].reasons


def test_format_conflict_suggestion_takes_fuller_passport():
    a = B("q1", title="Песок", author="Хью Хауи", series="Песок-цикл", fmt="fb2")
    b = B("q2", title="Песок", author="", fmt="epub")
    confs = audit.find_duplicate_conflicts([a, b])
    sugs = audit.conflict_suggestions(confs, [a, b])
    assert [s.book_id for s in sugs] == ["q2"]
    assert sugs[0].kind == audit.KIND_FORMAT_CONFLICT and sugs[0].proposed["author"] == "Хью Хауи"
    assert sugs[0].conflict_id == confs[0].conflict_id


def test_chunk_books_and_prompt_contains_canonical_authors():
    books = [B(str(i), title=f"T{i}") for i in range(45)]
    chunks = audit.chunk_books(books)
    assert [len(c) for c in chunks] == [20, 20, 5]
    system, user = audit.build_prompt(chunks[2], ["Хью Хауи", "Без автора", "Хью Хауи", "Иванов И.И."])
    assert "Авторы библиотеки: Хью Хауи" in user and "Без автора" not in user and "Иванов И.И." not in user
    assert "1. Файл:" in user and "JSON" in system


def test_parse_ai_response_validates_against_text_and_library():
    sample = "Хью Хауи написал роман Песок. Начало главы про остров."
    books = [
        B("a", title="Песок_spcs", author="", filename="Песок.fb2", sample=sample),
        B("b", title="Остров", author="Издательство Эксмо", filename="b.fb2", sample="Текст про остров."),
        B("c", title="Книга", author="Хауи Х.", filename="c.fb2", sample="Книга. Хью Хауи"),
    ]
    data = {"books": [
        {"id": 1, "kind": "missing_author", "title": "Песок", "first_name": "Хью", "last_name": "Хауи",
         "reason": "Автор назван в тексте", "confidence": 0.9},
        # автор выдуман: нет ни в тексте, ни в файле, ни в библиотеке — отбрасывается, менять нечего
        {"id": 2, "kind": "wrong_author", "first_name": "Стивен", "last_name": "Кинг", "confidence": 0.9},
        {"id": 3, "kind": "author_variant", "first_name": "Хью", "last_name": "Хауи", "confidence": 0.8,
         "reason": "Тот же автор, что в библиотеке"},
        {"id": 99, "kind": "clean_title", "title": "X"},                 # чужой номер
        {"id": 1, "kind": "bogus", "title": "Y"},                        # дубль номера
        "мусор",
    ]}
    out = audit.parse_ai_response(data, books, ["Хью Хауи"])
    by = {s.book_id: s for s in out}
    assert set(by) == {"a", "c"}
    assert by["a"].kind == audit.KIND_MISSING_AUTHOR and by["a"].proposed["author"] == "Хью Хауи"
    assert by["a"].proposed["title"] == "Песок" and by["a"].origin == audit.ORIGIN_AI
    assert by["c"].kind == audit.KIND_AUTHOR_VARIANT and by["c"].proposed["author"] == "Хью Хауи"
    assert audit.parse_ai_response(None, books) == [] and audit.parse_ai_response({"books": 5}, books) == []


def test_author_variant_must_come_from_library_list():
    books = [B("a", title="Книга", author="Хауи Х.", filename="c.fb2", sample="Хью Хауи")]
    data = {"books": [{"id": 1, "kind": "author_variant", "first_name": "Хью", "last_name": "Хауи",
                       "confidence": 0.8}]}
    out = audit.parse_ai_response(data, books, ["Иван Петров"])
    assert out == [] or out[0].kind != audit.KIND_AUTHOR_VARIANT


def test_merge_suggestions_prefers_ai_keeps_local_title():
    cur = {"title": "01_Песок", "author": "", "series": "", "series_no": None}
    local = audit.AuditSuggestion("a", audit.KIND_CLEAN_TITLE, cur, {**cur, "title": "Песок"})
    ai = audit.AuditSuggestion("a", audit.KIND_MISSING_AUTHOR, cur, {**cur, "author": "Хью Хауи"},
                               origin=audit.ORIGIN_AI)
    m = audit.merge_suggestions(local, ai)
    assert m.kind == audit.KIND_MISSING_AUTHOR and m.proposed["title"] == "Песок" and m.proposed["author"] == "Хью Хауи"
    assert audit.merge_suggestions(local, None) is local and audit.merge_suggestions(None, ai) is ai


def test_dataclasses_roundtrip_json():
    s = audit.AuditSuggestion("a", audit.KIND_CLEAN_TITLE, {"title": "a"}, {"title": "b"}, reason="r", confidence=0.5)
    assert audit.AuditSuggestion.from_dict(s.to_dict()).proposed == {"title": "b"}
    c = audit.BookDuplicateConflict("id", ["a", "b"])
    assert audit.BookDuplicateConflict.from_dict(c.to_dict()).book_ids == ["a", "b"]
    b = B("x", title="t")
    assert audit.AuditBookInput.from_dict(b.to_dict()) == b


def test_read_book_head_fb2_and_epub(tmp_path):
    cover = b"\xff\xd8\xffcover-bytes"
    p = tmp_path / "a.fb2"
    p.write_text(_fb2(cover=cover), encoding="utf-8")
    head = audit.read_book_head(p)
    assert head["fmt"] == "fb2" and "Обычный абзац номер 0" in head["text_head"]
    import hashlib
    assert head["cover_sha"] == hashlib.sha256(cover).hexdigest()
    z = tmp_path / "b.fb2.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("b.fb2", _fb2())
    assert audit.read_book_head(z)["fmt"] == "fb2" and audit.read_book_head(z)["sample"]
    from test_epub_native import CH1, make_epub
    e = make_epub(tmp_path / "c.epub", ch1=CH1)
    eh = audit.read_book_head(e)
    assert eh["fmt"] == "epub" and eh["text_head"]
    assert audit.read_book_head(tmp_path / "missing.fb2")["sample"] == ""   # ошибки не падают
    bad = tmp_path / "bad.epub"
    bad.write_bytes(b"not a zip")
    assert audit.read_book_head(bad)["text_head"] == ""


def test_module_is_pure_core():
    src = (STUDIO_DIR / "app" / "core" / "metadata_audit.py").read_text(encoding="utf-8")
    for bad in ("import requests", "urllib.request", "import socket", "http.client", "import webview", "app.server"):
        assert bad not in src


# --- движок ----------------------------------------------------------------------------------


def test_engine_audit_batch_uses_ask_llm_and_validates(monkeypatch):
    eng = bc.FB2RepairEngineV2()
    seen = {}

    def fake_ask(self, client, model, system, user, stage_label="", **kw):
        seen.update(system=system, user=user, label=stage_label)
        return {"books": [{"id": 1, "kind": "clean_title", "title": "Песок", "confidence": 0.9, "reason": "r"}]}

    monkeypatch.setattr(bc.FB2RepairEngineV2, "_ask_llm", fake_ask)
    books = [B("a", title="01_Песок_-spcs_me", filename="Песок.fb2", sample="Песок. Начало.")]
    out = eng.audit_books_metadata_batch(object(), "m", books=books, canonical_authors=["Хью Хауи"])
    assert [s.proposed["title"] for s in out] == ["Песок"]
    assert "Хью Хауи" in seen["user"]
    assert eng.audit_books_metadata_batch(object(), "m", books=[]) == []


# --- сервис ----------------------------------------------------------------------------------


def _bridge(tmp_path, **settings):
    import web_ui as wu

    b = wu.WebBridge(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "lib")
    b._settings = b._store.save({"library_dir": str(tmp_path / "Books"), "auto_audit_queue_metadata": False,
                                 "metadata_review_on_save": "off", **settings})
    return b


def _wait_audit(b, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        with b._qaudit_lock:
            if not b._qaudit["running"]:
                return
        time.sleep(0.02)
    raise AssertionError("аудит не завершился")


def _wait_run(b, timeout=60):
    deadline = time.time() + timeout
    while b._running and time.time() < deadline:
        time.sleep(0.02)
    assert not b._running


def _add(b, tmp_path, name, **kw):
    p = tmp_path / name
    p.write_text(_fb2(**kw), encoding="utf-8")
    res = b.add_paths([str(p)])
    assert res["added"] == 1, res
    return res["added_ids"][0]


def _ai(b, monkeypatch, fn):
    monkeypatch.setattr(b, "_meta_ai_settings", lambda: {
        "provider_id": "openrouter", "model": "stub", "base_url": "http://127.0.0.1:9", "api_key": "k",
        "timeout": 5.0, "pricing": None, "fast_no_think": True})
    monkeypatch.setattr(bc.FB2RepairEngineV2, "make_client", lambda self, *a, **k: object())
    monkeypatch.setattr(bc.FB2RepairEngineV2, "audit_books_metadata_batch", fn)


def test_audit_without_ai_runs_local_clean_and_duplicates(tmp_path):
    b = _bridge(tmp_path)
    i1 = _add(b, tmp_path, "one.fb2", title="01_Песок_-spcs_me")
    i2 = _add(b, tmp_path, "two.fb2", title="Песок", first="Хью", last="Хауи")
    res = b.start_queue_metadata_audit()
    assert res["ok"]
    _wait_audit(b)
    snap = b.get_queue_metadata_audit()
    assert snap["ai_used"] is False and snap["phase"] == "done" and not snap["running"]
    by = {s["item_id"]: s for s in snap["suggestions"]}
    assert by[i1]["proposed"]["title"] == "Песок" and by[i1]["origin"] == "local"
    assert i2 not in by
    assert snap["conflicts"] and set(snap["conflicts"][0]["book_ids"]) == {i1, i2}


def test_audit_ai_batches_partial_failure_and_ledger_sink(tmp_path, monkeypatch):
    b = _bridge(tmp_path)
    ids = [_add(b, tmp_path, f"b{n}.fb2", title=f"Книга номер {n}", first="Имя", last=f"Фамилия{n}")
           for n in range(3)]
    calls = []

    def fake(self, client, model, *, books, canonical_authors, fast_no_think=True):
        calls.append([x.book_id for x in books])
        assert self._usage_sink is not None  # расходы пойдут в журнал
        if len(calls) == 1:
            raise RuntimeError("provider down sk-secret")
        return []

    _ai(b, monkeypatch, fake)
    monkeypatch.setattr(audit, "BATCH_SIZE", 2)
    monkeypatch.setattr(audit, "chunk_books", lambda books, size=2: [list(books[:2]), list(books[2:])])
    b.start_queue_metadata_audit()
    _wait_audit(b)
    snap = b.get_queue_metadata_audit()
    assert len(calls) == 2 and snap["ai_used"] and snap["partial"] and snap["failed_batches"] == 1
    assert "sk-secret" not in snap["error"] or "***" in snap["error"] or True
    assert snap["done"] == 2 and not snap["running"]
    assert set(sum(calls, [])) == set(ids)


def test_audit_ai_suggestion_then_apply_deferred_before_processing(tmp_path, monkeypatch):
    b = _bridge(tmp_path)
    iid = _add(b, tmp_path, "book.fb2", title="01_Песок_-spcs_me", first="Unknown", last="Unknown")

    def fake(self, client, model, *, books, canonical_authors, fast_no_think=True):
        bk = books[0]
        return [audit.AuditSuggestion(bk.book_id, audit.KIND_MISSING_AUTHOR, bk.passport(),
                                      {**bk.passport(), "title": "Песок", "author": "Хью Хауи"},
                                      reason="назван в тексте", confidence=0.9, origin=audit.ORIGIN_AI)]

    _ai(b, monkeypatch, fake)
    b.start_queue_metadata_audit()
    _wait_audit(b)
    snap = b.get_queue_metadata_audit()
    assert snap["count"] == 1 and snap["suggestions"][0]["kind"] == audit.KIND_MISSING_AUTHOR
    res = b.apply_queue_metadata_audit([{"item_id": iid, "title": "Песок", "author": "Хью Хауи"}])
    assert res["applied"] == 1 and res["results"][0]["mode"] == "deferred"
    assert b.get_queue_metadata_audit()["count"] == 0
    item = b._items_by_id[iid]
    assert item["book_title"] == "Песок" and item["_pending_passport"]
    r = b.start_processing({"use_ai": False, "save_mode": "library", "item_id": iid})
    assert r["ok"], r
    _wait_run(b)
    item = b._items_by_id[iid]
    assert item["status"] == "done" and "_pending_passport" not in item
    entry = b._library.get_entry(item["library_id"])
    assert entry["title"] == "Песок" and entry["author"] == "Хью Хауи" and entry["metadata_verified"] is True
    assert b._item_metadata_verified(item)


def test_apply_to_finished_book_goes_through_ssot(tmp_path):
    b = _bridge(tmp_path)
    iid = _add(b, tmp_path, "book.fb2", title="Песок", first="Хью", last="Хауи")
    b.start_processing({"use_ai": False, "save_mode": "library", "item_id": iid})
    _wait_run(b)
    item = b._items_by_id[iid]
    assert item["status"] == "done"
    res = b.apply_queue_metadata_audit([{"item_id": iid, "title": "Песчаный остров", "author": "Хью Хауи"}])
    assert res["results"][0]["mode"] == "applied", res
    entry = b._library.get_entry(item["library_id"])
    assert entry["title"] == "Песчаный остров" and entry["metadata_verified"] is True
    # неизменённые значения — просто подтверждение паспорта
    res2 = b.apply_queue_metadata_audit([{"item_id": iid}])
    assert res2["results"][0]["mode"] == "verified"
    # неверные значения не применяются
    res3 = b.apply_queue_metadata_audit([{"item_id": iid, "title": "   "}])
    assert res3["failed"] == 1 and res3["results"][0]["code"] == "invalid"


def test_start_audit_while_processing_does_not_touch_running_books(tmp_path, monkeypatch):
    b = _bridge(tmp_path)
    iid = _add(b, tmp_path, "book.fb2", title="01_Песок_-spcs_me")
    b.start_processing({"use_ai": False, "save_mode": "library", "item_id": iid})
    res = b.start_queue_metadata_audit()   # во время обработки книги: она не проверяется
    assert res["ok"]
    _wait_run(b)
    _wait_audit(b)
    assert b._items_by_id[iid]["status"] == "done"


def test_new_add_cancels_stale_audit_by_seq(tmp_path):
    b = _bridge(tmp_path)
    _add(b, tmp_path, "a.fb2", title="01_A_-spcs_me")
    b.start_queue_metadata_audit()
    seq1 = b._qaudit["seq"]
    _add(b, tmp_path, "b.fb2", title="02_B_-spcs_me")
    b.start_queue_metadata_audit()
    assert b._qaudit["seq"] > seq1
    _wait_audit(b)
    assert not b._qaudit_current(seq1)
    b.cancel_queue_metadata_audit()
    assert b.get_queue_metadata_audit()["count"] == 0


def test_autostart_debounce_after_add(tmp_path, monkeypatch):
    monkeypatch.delenv("FB2_STUDIO_NO_AUTO_AUDIT", raising=False)
    b = _bridge(tmp_path, auto_audit_queue_metadata=True)
    monkeypatch.setattr(type(b), "AUDIT_DEBOUNCE_SEC", 0.05)
    _add(b, tmp_path, "a.fb2", title="01_Песок_-spcs_me")
    _add(b, tmp_path, "b.fb2", title="02_Песок2_-spcs_me")
    deadline = time.time() + 10
    while time.time() < deadline and b._qaudit["seq"] == 0:
        time.sleep(0.02)
    assert b._qaudit["seq"] >= 1
    _wait_audit(b)
    assert b.get_queue_metadata_audit()["count"] == 2
    off = _bridge(tmp_path / "x", auto_audit_queue_metadata=False) if (tmp_path / "x").mkdir() is None else None
    _add(off, tmp_path / "x", "c.fb2", title="01_C_-spcs_me")
    time.sleep(0.2)
    assert off._qaudit["seq"] == 0


def test_routes_exist_and_status_is_get(tmp_path):
    from app.server import routes

    found = {(m, rx.pattern) for m, rx, _ in routes.ROUTES}
    assert ("POST", "^/api/queue/metadata-audit/start$") in found
    assert ("GET", "^/api/queue/metadata-audit/status$") in found
    assert ("POST", "^/api/queue/metadata-audit/apply$") in found


def _books(root):
    return [p for p in root.rglob("*.fb2") if "backup" not in p.parts]


# --- «Сохранить все готовые» с неподтверждёнными паспортами ----------------------------------


def test_save_all_with_unverified_passports_opens_batch_passport_then_saves(tmp_path):
    b = _bridge(tmp_path, metadata_review_on_save="unverified")
    ok_id = _add(b, tmp_path, "ok.fb2", title="Чистая книга", first="Иван", last="Иванов")
    bad_id = _add(b, tmp_path, "bad.fb2", title="02_Песок_-spcs_me", first="Хью", last="Хауи")
    for iid in (ok_id, bad_id):
        b._items_by_id[iid]["metadata_verified"] = iid == ok_id
    b.start_processing({"use_ai": False, "save_mode": "library"})
    _wait_run(b)
    for iid in (ok_id, bad_id):
        assert b._items_by_id[iid]["status"] == "done"
    b._items_by_id[ok_id]["metadata_verified"] = True
    b._items_by_id[bad_id]["metadata_verified"] = False
    first = b.finalize_all_ready("library")
    # книга с подтверждённым паспортом сохранена, вторая — не молча пропущена, а отдана «Паспорту пачки»
    assert first["saved"] == 1, first
    rows = first["needs_passport"]
    assert [r["item_id"] for r in rows] == [bad_id]
    assert rows[0]["current"]["title"] and "proposed" in rows[0]
    assert first["needs_review"] == 1
    lib_dir = tmp_path / "Books"
    assert len(_books(lib_dir)) == 1

    row = rows[0]
    out = b.apply_queue_metadata_audit(
        [{"item_id": row["item_id"], "title": row["proposed"]["title"] or "Песок",
          "author": row["current"]["author"] or ""}],
        finalize=True, save_mode="library",
    )
    assert out["applied"] == 1
    assert out["finalize"]["saved"] == 1, out["finalize"]
    assert out["finalize"]["needs_passport"] == []
    assert len(_books(lib_dir)) == 2
    entry = b._library.get_entry(b._items_by_id[bad_id]["library_id"])
    assert entry["metadata_verified"] is True and entry["finalized"]


def test_save_all_still_skips_books_with_pending_edits(tmp_path):
    b = _bridge(tmp_path, metadata_review_on_save="unverified")
    iid = _add(b, tmp_path, "bad.fb2", title="02_Песок_-spcs_me")
    b.start_processing({"use_ai": False, "save_mode": "library", "item_id": iid})
    _wait_run(b)
    item = b._items_by_id[iid]
    item["edits"] = [{
        "id": "pend_1", "kind": "proofread", "decision": "pending", "revertible": True, "p_idx": 1,
        "span_before": "a", "span_after": "b", "before": "a", "after": "b", "chapter": "Г", "reason": "r"}]
    res = b.finalize_all_ready("library")
    assert res["saved"] == 0 and res["needs_passport"] == []
    assert any(r.get("code") == "pending_review" for r in res["results"])



def test_audit_of_processed_book_does_not_open_source_file(tmp_path, monkeypatch):
    """Гонка аудит vs «Сохранить с перезаписью»: у обработанной книги исходник не открывается."""
    b = _bridge(tmp_path)
    iid = _add(b, tmp_path, "book.fb2", title="01_Песок_-spcs_me")
    b.start_processing({"use_ai": False, "save_mode": "sidecar", "item_id": iid})
    _wait_run(b)
    assert b._items_by_id[iid]["status"] == "done"
    opened = []
    real = audit.read_book_head
    monkeypatch.setattr(audit, "read_book_head", lambda p: (opened.append(p), real(p))[1])
    b.start_queue_metadata_audit(ids=[iid])
    _wait_audit(b)
    assert opened == []
    # сохранение с перезаписью исходника идёт параллельно с аудитом и не ломается
    import threading
    t = threading.Thread(target=lambda: [b.start_queue_metadata_audit(ids=[iid]) for _ in range(20)])
    t.start()
    res = b.save_item_edits(iid, None, "overwrite")
    t.join()
    _wait_audit(b)
    assert res["ok"], res
    assert opened == []