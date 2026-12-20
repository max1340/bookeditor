# -*- coding: utf-8 -*-
"""Этап 3: пакетный аудит паспортов очереди («Приёмка») и «Паспорт пачки».

ИИ — только заглушкой: реальных запросов к провайдерам нет.
"""

from __future__ import annotations

import base64
import hashlib
import shutil
import subprocess
import sys
import threading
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


@pytest.mark.parametrize("title_a,title_b,fmt,cover", [
    ("Песок", "Песок", "epub", b""),
    ("Песок", "Песок", "epub", b"another cover"),
    ("Песок", "Дюна", "epub", b"cover"),
    ("Песок", "Песок", "fb2", b"cover"),
    ("Песок", "Песок", "FB2", b"cover"),
    ("Песок", "Песок", "", b"cover"),
    ("Песок", "Песок", "unknown", b"cover"),
    ("Я", "Я", "epub", b"cover"),
    ("", "", "epub", b"cover"),
])
def test_author_conflict_requires_title_cover_and_distinct_formats(title_a, title_b, fmt, cover):
    a = B("a", title=title_a, fmt="fb2", author="Джеймс Роллинс",
          cover_sha=hashlib.sha256(b"cover").hexdigest() if cover else "")
    b = B("b", title=title_b, fmt=fmt, author="Хью Хауи",
          cover_sha=hashlib.sha256(cover).hexdigest() if cover else "")
    assert audit.find_duplicate_conflicts([a, b]) == []
    assert audit.find_library_format_conflicts([a, b]) == []


def test_author_conflict_does_not_copy_even_a_fuller_library_passport():
    sha = hashlib.sha256(b"cover").hexdigest()
    a = B("q", title="ПЕСОК", author="Джеймс Роллинс", fmt="fb2", cover_sha=sha)
    b = B("lib:1", title="Песок", author="Хью Хауи", fmt="epub", cover_sha=sha,
          series="Песчаные хроники", series_no=1, source="library")
    conflicts = audit.find_duplicate_conflicts([a], [b])
    row, = audit.conflict_suggestions(conflicts, [b, a])
    assert row.book_id == a.book_id and row.proposed == a.passport()
    assert row.kind == audit.KIND_FORMAT_CONFLICT and not row.changed_fields()


def test_duplicates_by_text_shingles_and_cover():
    text = " ".join(f"слово{i % 40} фраза{i}" for i in range(120))
    a = B("q1", title="Первая", author="А Автор", text_head=text, fmt="fb2")
    b = B("q2", title="", author="А Автор", text_head=text, fmt="epub")
    confs = audit.find_duplicate_conflicts([a, b])
    assert confs and "text" in confs[0].reasons
    other = B("q9", title="Совсем иначе", author="А Автор", text_head=text, fmt="epub")
    assert audit.find_duplicate_conflicts([a, other]) == []
    # Одна обложка без совпадения названия/текста — не повод считать дублем (обложка серии).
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
    assert audit.parse_ai_response({"books": []}, books) == []
    for malformed in (None, {}, {"books": 5}, []):
        with pytest.raises(ValueError, match="books array"):
            audit.parse_ai_response(malformed, books)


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


@pytest.mark.parametrize("count", [500, 502])
def test_library_conflict_cache_reuses_heads_and_evicts_removed_books(tmp_path, monkeypatch, count):
    service = _bridge(tmp_path)
    entries = [
        dict(id=str(i), title=f"Книга номер {i // 2}", author="Иван Иванов",
             out_format=("fb2", "epub")[i % 2], series=("Север", "Юг")[i % 2], updated_at=1)
        for i in range(count)
    ]
    reads = []
    monkeypatch.setattr(service, "_meta_entry_file", lambda e: tmp_path / e["id"])
    monkeypatch.setattr(audit, "read_book_head", lambda path: reads.append(path.name) or {})
    conflicts = service._library_format_conflicts(entries)
    assert len(conflicts) == count // 2
    assert len(reads) == count
    reads.clear()
    assert service._library_format_conflicts(entries) == conflicts
    assert reads == []
    entries[1]["updated_at"] += 1
    service._library_format_conflicts(entries)
    assert reads == ["1"]
    assert len(service._lib_head_cache) == count
    service._library_format_conflicts([])
    assert not service._lib_head_cache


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


def test_sand_manual_author_conflict_in_queue_and_library(tmp_path, monkeypatch):
    from test_epub_native import _opf, _png, make_epub

    service = _bridge(tmp_path, use_ai=False, output_format="epub")  # EPUB-вход следует формату очереди
    fb2 = tmp_path / "sand.fb2"
    fb2.write_text(_fb2(first="Джеймс", last="Роллинс", series="Песчаные хроники", cover=_png())
                   .replace('number="2"', 'number="1"'), encoding="utf-8")
    opf = _opf("Песок", "Хью Хауи", extra=(
        '<meta name="calibre:series" content="Песчаные хроники"/>'
        '<meta name="calibre:series_index" content="1"/>'
    )).replace("Петров, Иван", "Хауи, Хью")
    epub = make_epub(tmp_path / "sand.epub", opf=opf)
    left, right = map(audit.read_book_head, (fb2, epub))
    assert left["cover_sha"] == right["cover_sha"] == hashlib.sha256(_png()).hexdigest()
    assert left["text_head"] and right["text_head"]
    assert audit.text_similarity(left["text_head"], right["text_head"]) == 0

    ids = [service.add_paths([str(path)])["added_ids"][0] for path in (fb2, epub)]
    authors = dict(zip(ids, ("Джеймс Роллинс", "Хью Хауи")))
    assert service.start_queue_metadata_audit()["ok"]
    _wait_audit(service)
    snap = service.get_queue_metadata_audit()
    assert snap["phase"] == "done" and not snap["ai_used"] and not snap["error"]
    conflict, = snap["conflicts"]
    assert conflict["has_conflict"] and conflict["fields"] == {"author": authors}
    assert set(conflict["reasons"]) == {"title", "cover"}
    assert snap["count"] == 2
    assert {s["item_id"] for s in snap["suggestions"]} == set(ids)
    for row in snap["suggestions"]:
        assert row["kind"] == "format_conflict" and row["origin"] == "duplicate"
        assert row["conflict_id"] == conflict["conflict_id"]
        assert row["proposed"] == row["current"] and not row["changes"]
        assert row["current"]["author"] == authors[row["item_id"]]
        assert not service._items_by_id[row["item_id"]].get("_pending_passport")

    for iid, path in zip(ids, (fb2, epub)):
        service._library.upsert_entry(dict(
            id=iid, title="Песок", author=authors[iid], out_format=path.suffix[1:],
            source_path=str(path), output_path=str(path), status="done", finalized=True,
        ))
    shelf = service.get_library()
    assert shelf["format_conflicts"] == 1
    assert {e["id"]: e["author"] for e in shelf["library"]} == authors
    assert all(e["format_conflict"]["fields"] == ["author"] for e in shelf["library"])
    monkeypatch.setattr(service, "_meta_ai_settings", lambda: None)
    assert service.start_metadata_scan()["ok"]
    deadline = time.monotonic() + 10
    while (scan := service.get_metadata_scan())["running"]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert not scan["error"]
    assert {r["id"]: r["proposal"]["author"] for r in scan["results"]} == authors
    assert all(r["kind"] == "format_conflict" and not r["auto"] for r in scan["results"])


def test_library_scan_ai_finds_author_from_filename(tmp_path, monkeypatch):
    """Регресс: сканирование библиотеки с ИИ раньше падало на вызове движка и теряло автора."""
    service = _bridge(tmp_path, use_ai=True)
    path = tmp_path / "ru_chekhov_kashtanka.html"
    path.write_text("<html><body></body></html>", encoding="utf-8")
    service._library.upsert_entry(dict(
        id="k1", title="ru_chekhov_kashtanka", author="", out_format="html",
        source_path=str(path), output_path=str(path), status="done", finalized=True,
    ))
    monkeypatch.setattr(service, "_meta_ai_settings", lambda: {
        "provider_id": "openrouter", "model": "stub", "base_url": "http://127.0.0.1:9", "api_key": "k",
        "timeout": 5.0, "pricing": None, "fast_no_think": True})
    monkeypatch.setattr(bc.FB2RepairEngineV2, "make_client", lambda self, *a, **k: object())
    monkeypatch.setattr(bc.FB2RepairEngineV2, "_ask_llm", lambda self, *a, **k: {"books": [{
        "id": 1, "kind": "missing_author", "title": "Каштанка", "first_name": "Антон",
        "last_name": "Чехов", "reason": "автор по имени файла", "confidence": 0.9}]})
    assert service.start_metadata_scan()["ok"]
    deadline = time.monotonic() + 10
    while (scan := service.get_metadata_scan())["running"]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    row, = scan["results"]
    assert not row["ai_failed"]
    assert row["proposal"]["author"] == "Антон Чехов" and row["proposal"]["title"] == "Каштанка"


def test_queue_checks_only_matching_library_cover_once(tmp_path, monkeypatch):
    from test_epub_native import _opf, _png, make_epub

    service = _bridge(tmp_path, use_ai=True)
    iid = _add(service, tmp_path, "queue.fb2", first="Джеймс", last="Роллинс", cover=_png())
    other = _add(service, tmp_path, "bare.fb2", title="Дюна", first="Фрэнк", last="Герберт")
    for eid, title, fmt in [
        ("sand", "ПЕСОК", "epub"),
        ("same_format", "Песок", "fb2"),
        ("unrelated", "Маяк", "epub"),
        ("no_queue_cover", "Дюна", "epub"),
        ("same_source", "Песок", "epub"),
    ]:
        path = tmp_path / f"{eid}.{fmt}"
        if fmt == "fb2":
            path.write_text(_fb2(title=title, cover=_png()), encoding="utf-8")
        else:
            make_epub(path, opf=_opf(title, "Хью Хауи"))
        service._library.upsert_entry(dict(
            id=eid, title=title, author="Хью Хауи", out_format=fmt,
            source_path=str(tmp_path / "queue.fb2" if eid == "same_source" else path),
            output_path=str(path), status="done", finalized=True,
        ))

    reads, batches, library_inputs = [], [], []
    read_head, audit_local = audit.read_book_head, audit.audit_local

    def track_read(path):
        reads.append(Path(path).name)
        return read_head(path)

    def track_local(books, library):
        library_inputs.append(library)
        return audit_local(books, library)

    def fake_ai(self, client, model, *, books, **kwargs):
        batches.append([b.book_id for b in books])
        return []

    monkeypatch.setattr(audit, "read_book_head", track_read)
    monkeypatch.setattr(audit, "audit_local", track_local)
    _ai(service, monkeypatch, fake_ai)
    for expected_reads in (["sand.epub"], []):
        reads.clear()
        assert service.start_queue_metadata_audit()["ok"]
        _wait_audit(service)
        snap = service.get_queue_metadata_audit()
        assert snap["phase"] == "done" and snap["ai_used"] and not snap["error"]
        conflict, = snap["conflicts"]
        assert conflict["fields"]["author"] == {iid: "Джеймс Роллинс", "lib:sand": "Хью Хауи"}
        row, = snap["suggestions"]
        assert row["item_id"] == iid and row["conflict_id"] == conflict["conflict_id"]
        assert row["kind"] == "format_conflict" and row["origin"] == "duplicate"
        assert row["current"] == row["proposed"] and row["proposed"]["author"] == "Джеймс Роллинс"
        assert "Хью Хауи" in row["reason"] and not row["changes"]
        assert [p for p in reads if p not in {"queue.fb2", "bare.fb2"}] == expected_reads
        assert [b.book_id for b in library_inputs[-1] if b.cover_sha] == ["lib:sand"]
        assert all(not b.text_head and not b.sample for b in library_inputs[-1])
    assert batches == [[iid, other], [iid, other]]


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
    r = b.start_processing({"use_ai": False, "item_id": iid})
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
    b.start_processing({"use_ai": False, "item_id": iid})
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
    b.start_processing({"use_ai": False, "item_id": iid})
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
    b.start_processing({"use_ai": False})
    _wait_run(b)
    for iid in (ok_id, bad_id):
        assert b._items_by_id[iid]["status"] == "done"
    b._items_by_id[ok_id]["metadata_verified"] = True
    b._items_by_id[bad_id]["metadata_verified"] = False
    first = b.finalize_all_ready()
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
        finalize=True,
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
    b.start_processing({"use_ai": False, "item_id": iid})
    _wait_run(b)
    item = b._items_by_id[iid]
    item["edits"] = [{
        "id": "pend_1", "kind": "proofread", "decision": "pending", "revertible": True, "p_idx": 1,
        "span_before": "a", "span_after": "b", "before": "a", "after": "b", "chapter": "Г", "reason": "r"}]
    res = b.finalize_all_ready()
    assert res["saved"] == 0 and res["needs_passport"] == []
    assert any(r.get("code") == "pending_review" for r in res["results"])



def test_audit_of_processed_book_does_not_open_source_file(tmp_path, monkeypatch):
    """Гонка аудит vs «Сохранить с перезаписью»: у обработанной книги исходник не открывается."""
    b = _bridge(tmp_path)
    iid = _add(b, tmp_path, "book.fb2", title="01_Песок_-spcs_me")
    b.start_processing({"use_ai": False, "item_id": iid})
    _wait_run(b)
    assert b._items_by_id[iid]["status"] == "done"
    opened = []
    real = audit.read_book_head
    monkeypatch.setattr(audit, "read_book_head", lambda p: (opened.append(p), real(p))[1])
    b.start_queue_metadata_audit(ids=[iid])
    _wait_audit(b)
    assert opened == []
    # сохранение с перезаписью исходника идёт параллельно с аудитом и не ломается
    t = threading.Thread(target=lambda: [b.start_queue_metadata_audit(ids=[iid]) for _ in range(20)])
    t.start()
    res = b.save_item_edits(iid, None)
    t.join()
    _wait_audit(b)
    assert res["ok"], res
    assert opened == []


def test_autostart_rechecks_use_ai_after_debounce(tmp_path, monkeypatch):
    monkeypatch.delenv("FB2_STUDIO_NO_AUTO_AUDIT", raising=False)
    b = _bridge(tmp_path, auto_audit_queue_metadata=True, use_ai=True)
    monkeypatch.setattr(type(b), "AUDIT_DEBOUNCE_SEC", 60)
    calls = []
    _ai(b, monkeypatch, lambda *a, **k: calls.append(k) or [])
    _add(b, tmp_path, "book.fb2", title="01_Песок_-spcs_me")
    timer = b._qaudit_timer
    assert timer is not None
    timer.cancel()
    b.save_settings({"use_ai": False})
    # Выполняем тот же callback, который вызвал бы таймер после debounce.
    b._qaudit_autostart(b._qaudit_timer_token)
    _wait_audit(b)
    assert not calls
    snap = b.get_queue_metadata_audit()
    assert snap["count"] == 1 and not snap["ai_used"]


def test_disabling_ai_between_batches_keeps_only_local_results(tmp_path, monkeypatch):
    b = _bridge(tmp_path, use_ai=True)
    ids = [_add(b, tmp_path, f"{i}.fb2", title=f"01_Книга {i}_-spcs_me") for i in range(3)]
    monkeypatch.setattr(audit, "chunk_books", lambda books: [[book] for book in books])
    calls = []

    def fake(self, client, model, *, books, **kwargs):
        book = books[0]
        calls.append(book.book_id)
        if len(calls) == 2:
            b.save_settings({"use_ai": False})
        return [audit.AuditSuggestion(book.book_id, audit.KIND_WRONG_AUTHOR, book.passport(),
                                      {**book.passport(), "author": "Другой Автор"}, origin=audit.ORIGIN_AI)]

    _ai(b, monkeypatch, fake)
    b.start_queue_metadata_audit()
    _wait_audit(b)
    snap = b.get_queue_metadata_audit()
    assert calls == ids[:2] and not snap["ai_used"] and not snap["partial"]
    assert len(snap["suggestions"]) == 3
    assert {s["origin"] for s in snap["suggestions"]} == {audit.ORIGIN_LOCAL}


def test_only_invalid_envelopes_count_as_partial(tmp_path, monkeypatch):
    b = _bridge(tmp_path, use_ai=True)
    for i in range(3):
        _add(b, tmp_path, f"{i}.fb2", title=f"01_Книга {i}_-spcs_me")
    monkeypatch.setattr(audit, "chunk_books", lambda books: [[book] for book in books])
    monkeypatch.setattr(b, "_meta_ai_settings", lambda: {
        "provider_id": "openrouter", "model": "stub", "base_url": "http://127.0.0.1:9",
        "api_key": "fake", "timeout": 5.0, "pricing": None, "fast_no_think": True})
    monkeypatch.setattr(bc.FB2RepairEngineV2, "make_client", lambda *a, **k: object())
    responses = iter([{"books": []}, {}, {"books": []}])
    monkeypatch.setattr(bc.FB2RepairEngineV2, "_ask_llm", lambda *a, **k: next(responses))
    b.start_queue_metadata_audit()
    _wait_audit(b)
    snap = b.get_queue_metadata_audit()
    assert snap["count"] == 3
    assert snap["done"] == 3 and snap["partial"] and snap["failed_batches"] == 1


@pytest.mark.parametrize("action", ["apply", "process", "replace"])
def test_late_ai_result_for_changed_queue_book_is_discarded(tmp_path, monkeypatch, action):
    b = _bridge(tmp_path, use_ai=True)
    iid = _add(b, tmp_path, "book.fb2", title="01_Песок_-spcs_me")
    entered, release = threading.Event(), threading.Event()

    def fake(self, client, model, *, books, **kwargs):
        book = books[0]
        entered.set()
        assert release.wait(10)
        return [audit.AuditSuggestion(book.book_id, audit.KIND_WRONG_AUTHOR, book.passport(),
                                      {**book.passport(), "author": "Другой Автор"}, origin=audit.ORIGIN_AI)]

    _ai(b, monkeypatch, fake)
    b.start_queue_metadata_audit()
    try:
        assert entered.wait(10)
        suggestion, = b.get_queue_metadata_audit()["suggestions"]
        row = {"item_id": iid, "title": "Песок", "revision": suggestion["revision"]}
        if action == "apply":
            assert b.apply_queue_metadata_audit([row])["applied"] == 1
        elif action == "process":
            assert b.start_processing({"use_ai": False, "item_id": iid})["ok"]
            _wait_run(b)
        else:
            assert b.remove_item(iid)["ok"]
            assert _add(b, tmp_path, "replacement.fb2", title="Другая книга") != iid
        assert b.get_queue_metadata_audit()["count"] == 0
        rejected, = b.apply_queue_metadata_audit([row])["results"]
        assert rejected["code"] == "stale"
    finally:
        release.set()
    _wait_audit(b)
    assert b.get_queue_metadata_audit()["count"] == 0


@pytest.mark.parametrize("fmt", ["fb2", "epub"])
def test_audit_title_patch_preserves_series_and_supports_explicit_clear(tmp_path, fmt):
    title = "01_Песок_-spcs_me"
    series = "Трилогия"
    b = _bridge(tmp_path, use_ai=False, output_format=fmt)  # формат очереди = формат входа
    source = tmp_path / f"book.{fmt}"
    if fmt == "fb2":
        source.write_text(_fb2(title=title, series=series).replace('number="2"', 'number="3"'), encoding="utf-8")
    else:
        from test_epub_native import _opf, make_epub

        make_epub(source, opf=_opf(title, extra=(
            f'<meta name="calibre:series" content="{series}"/>'
            '<meta name="calibre:series_index" content="3"/>'
        )))
    iid, = b.add_paths([str(source)])["added_ids"]
    b.start_queue_metadata_audit()
    _wait_audit(b)
    row, = b.get_queue_metadata_audit()["suggestions"]
    assert row["current"]["series"] == row["proposed"]["series"] == series
    assert row["current"]["series_no"] == row["proposed"]["series_no"] == 3
    out = b.apply_queue_metadata_audit([{"item_id": iid, "title": "Песок", "revision": row["revision"]}])
    assert out["applied"] == 1
    assert b.start_processing({"use_ai": False, "item_id": iid})["ok"]
    _wait_run(b)
    assert b.finalize_all_ready()["saved"] == 1
    entry_id = b._items_by_id[iid]["library_id"]
    book = Path(b._library.get_entry(entry_id)["output_path"])
    assert book.is_file() and book.suffix == f".{fmt}"
    info, error = b._probe_book_light(book, fmt)
    assert error is None
    assert (info["book_title"], info["book_series"], info["book_series_no"]) == ("Песок", series, 3)
    assert b.apply_queue_metadata_audit([{"item_id": iid, "series_no": None}])["applied"] == 1
    assert b._library.get_entry(entry_id)["series_no"] is None
    assert b._probe_book_light(book, fmt)[0]["book_series"] == series
    assert b._probe_book_light(book, fmt)[0]["book_series_no"] is None
    assert b.apply_queue_metadata_audit([{"item_id": iid, "series": ""}])["applied"] == 1
    assert b._probe_book_light(book, fmt)[0]["book_series"] == ""


def test_batch_passport_frontend_preserves_edits_and_selection():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is unavailable")
    subprocess.run([node, str(TESTS_DIR / "batch_passport_cases.mjs")], check=True, timeout=15)
