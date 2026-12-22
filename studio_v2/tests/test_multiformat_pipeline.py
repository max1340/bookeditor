# -*- coding: utf-8 -*-
"""Этап C: вывод в EPUB через движок, сохранение, библиотеку и метаданные."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest
from lxml import etree

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core.formats import output as fmt_output  # noqa: E402
from app.core.formats import xsd  # noqa: E402
from app.core.formats.export.epub import validate_epub  # noqa: E402
from app.core.formats.export.package import ExportResult  # noqa: E402
from app.core.pipeline import engine as bc  # noqa: E402

FB2_TEXT = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
<description>
<title-info><genre>sf</genre><author><first-name>Иван</first-name><last-name>Петров</last-name></author>
<book-title>Зона дремлет</book-title><lang>ru</lang></title-info>
<document-info><author><nickname>t</nickname></author><date>2026-01-01</date><id>abc-123</id><version>1.0</version></document-info>
</description>
<body><section><title><p>Первая глава</p></title><p>Первая строка книги &amp; текст.</p><p>Вторая «строка» книги.</p></section>
<section><title><p>Вторая глава</p></title><p>Текст второй главы.</p></section></body>
</FictionBook>
"""

NO_AI = dict(
    use_ai=False, ai_metadata=False, ai_headings=False, ai_ocr=False, ai_proofread=False,
)


def _run(src: Path, tmp: Path, **kw):
    kw.setdefault("library_dir", tmp / "lib")
    kw.setdefault("work_dir", tmp / "work")
    kw.setdefault("checkpoint_dir", tmp / "ckpt")
    events: list[dict] = []
    eng = bc.FB2RepairEngineV2(on_event=events.append)
    stats = eng.process_file(src, **NO_AI, **kw)
    return stats, events


@pytest.fixture()
def book(tmp_path):
    src = tmp_path / "Зона.fb2"
    src.write_text(FB2_TEXT, encoding="utf-8")
    return src


def _opf_title(epub: Path) -> str:
    with zipfile.ZipFile(epub) as zf:
        opf = etree.fromstring(zf.read("OEBPS/content.opf"))
    ns = {"dc": "http://purl.org/dc/elements/1.1/"}
    return opf.findtext(".//dc:title", namespaces=ns) or ""


# --- движок --------------------------------------------------------------------------


def test_engine_default_stays_fb2(book, tmp_path):
    stats, _ = _run(book, tmp_path)
    assert stats["status"] == "done", stats
    out = Path(stats["fixed_path"])
    assert out.name == "Зона дремлет_fixed.fb2" and (tmp_path / "lib") in out.parents
    assert stats["out_format"] == "fb2"
    assert stats["work_path"] == ""
    assert not (tmp_path / "work").exists()


def test_engine_library_epub_with_work_copy(book, tmp_path):
    stats, _ = _run(book, tmp_path, output_format="epub")
    assert stats["status"] == "done", stats
    out = Path(stats["fixed_path"])
    assert out.name == "Зона дремлет_fixed.epub" and out.is_file() and (tmp_path / "lib") in out.parents
    assert validate_epub(out).ok
    work = Path(stats["work_path"])
    assert work.is_file() and work.parent == tmp_path / "work"
    assert xsd._schema_errors(etree.fromstring(work.read_bytes())) == []
    assert stats["out_format"] == "epub"
    assert book.read_text(encoding="utf-8") == FB2_TEXT  # исходник не тронут
    assert not (tmp_path / "Зона_fixed.fb2").exists()
    assert _opf_title(out) == "Зона дремлет"


def test_engine_library_mode_epub(book, tmp_path):
    lib = tmp_path / "lib"
    stats, _ = _run(book, tmp_path, output_format="epub", library_dir=lib)
    assert stats["status"] == "done", stats
    out = Path(stats["fixed_path"])
    assert out.suffix == ".epub" and lib in out.parents
    assert out.parent.name == "Зона дремлет"
    assert Path(stats["backup_path"]).is_file()


def test_engine_unavailable_format_falls_back_to_fb2(book, tmp_path, monkeypatch):
    # Формат без писателя (как AZW3 при выключенном AZW3_ENABLED) сохраняется в FB2
    monkeypatch.delitem(fmt_output._EXPORTERS, "azw3", raising=False)
    stats, events = _run(book, tmp_path, output_format="azw3")
    assert stats["status"] == "done", stats
    assert stats["out_format"] == "fb2"
    assert Path(stats["fixed_path"]).suffix == ".fb2"


def test_engine_export_failure_keeps_work_copy(book, tmp_path, monkeypatch):
    def boom(source, target, *, fallback_title=""):
        return ExportResult(ok=False, message="Сломали", errors=("x",))

    monkeypatch.setitem(fmt_output._EXPORTERS, "epub", boom)
    stats, _ = _run(book, tmp_path, output_format="epub")
    assert stats["status"] == "error"
    assert stats["fixed_path"] is None
    assert Path(stats["work_path"]).is_file()  # проверенный FB2 сохранён
    assert not list((tmp_path / "lib").rglob("*.epub"))
    assert not list(tmp_path.rglob("*.part*"))


# --- write_book / convert_file --------------------------------------------------------


def test_failed_export_does_not_damage_previous_result(book, tmp_path, monkeypatch):
    target = tmp_path / "out.epub"
    assert fmt_output.convert_file(book, target, "epub").ok
    good = target.read_bytes()

    def boom(source, target, *, fallback_title=""):
        Path(target).write_bytes(b"broken")
        return ExportResult(ok=False, message="нет")

    monkeypatch.setitem(fmt_output._EXPORTERS, "epub", boom)
    assert not fmt_output.convert_file(book, target, "epub").ok
    assert target.read_bytes() == good
    assert not (tmp_path / "out.epub.part").exists()


def test_write_book_requires_work_path_for_epub(tmp_path):
    with pytest.raises(ValueError):
        fmt_output.write_book(FB2_TEXT, tmp_path / "a.epub", fmt="epub")


def test_available_formats(monkeypatch):
    assert fmt_output.AZW3_ENABLED is False
    assert fmt_output.available_formats() == ("fb2", "epub")
    assert fmt_output.effective_format("AZW3") == "fb2"
    assert fmt_output.effective_format("epub") == "epub"
    # при включении писателя AZW3 формат появляется в доступных
    monkeypatch.setitem(fmt_output._EXPORTERS, "azw3", fmt_output.export_azw3)
    assert fmt_output.available_formats() == ("fb2", "epub", "azw3")
    assert fmt_output.effective_format("AZW3") == "azw3"


# --- сервис: сохранение, библиотека, метаданные ------------------------------------------


@pytest.fixture()
def bridge(tmp_path):
    import web_ui as wu

    b = wu.WebBridge(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "lib")
    b._settings = b._store.save({"library_dir": str(tmp_path / "books"), "metadata_review_on_save": "off"})
    return b


def _process_item(bridge, src: Path):
    """Реальная обработка без ИИ: книга остаётся черновиком, в библиотеку она попадает при сохранении."""
    import time

    added = bridge.add_paths([str(src)])
    item_id = next(q["id"] for q in added["queue"] if bridge._items_by_id[q["id"]]["path"] == str(src))
    res = bridge.start_processing({"use_ai": False, "item_id": item_id})
    assert res["ok"], res
    deadline = time.time() + 60
    while bridge._running and time.time() < deadline:
        time.sleep(0.02)
    assert not bridge._running
    item = bridge._items_by_id[item_id]
    assert item["status"] == "done", item.get("error_detail")
    return item_id, item


def _queue_done(bridge, tmp_path, name="Зона.fb2"):
    src = tmp_path / name
    src.write_text(FB2_TEXT, encoding="utf-8")
    item_id, item = _process_item(bridge, src)
    return item_id, item, src


def _out(bridge, item) -> Path:
    """Файл книги в библиотеке (после сохранения)."""
    return Path(bridge._library.get_entry(item["library_id"])["output_path"])


def _set_format(bridge, fmt, **extra):
    bridge._settings = bridge._store.save({"output_format": fmt, **extra})


def test_service_save_in_default_epub(bridge, tmp_path):
    _set_format(bridge, "epub")
    item_id, item, src = _queue_done(bridge, tmp_path)
    res = bridge.save_item_edits(item_id, None)
    assert res["ok"], res
    out = Path(res["path"])
    assert out.suffix == ".epub" and (tmp_path / "books") in out.parents and validate_epub(out).ok
    entry = bridge._library.get_entry(item["library_id"])
    assert entry["out_format"] == "epub"
    assert Path(entry["work_path"]).is_file()
    assert entry["output_path"] == str(out)
    assert bridge._library.work_copy_path(item["library_id"]) == Path(entry["work_path"])
    assert res["preview"]["out_format"] == "epub"


def test_service_item_choice_overrides_default(bridge, tmp_path):
    _set_format(bridge, "fb2")
    item_id, item, _src = _queue_done(bridge, tmp_path)
    r = bridge.set_item_output_format(item_id, "epub")
    assert r["ok"] and r["changed"] == [item_id]
    assert next(q for q in r["queue"] if q["id"] == item_id)["output_format"] == "epub"
    res = bridge.save_item_edits(item_id, None)
    assert res["ok"] and Path(res["path"]).suffix == ".epub"
    # сброс на «как в настройках»
    assert bridge.set_item_output_format(item_id, "")["ok"]
    assert item["output_format"] == ""


@pytest.mark.parametrize(("first", "then"), [("fb2", "epub"), ("epub", "fb2")])
def test_service_reprocessed_book_uses_the_new_choice(bridge, tmp_path, first, then):
    """Книгу обработали заново с другим форматом: прежний формат файла больше не действует."""
    _set_format(bridge, first)
    item_id, item, src = _queue_done(bridge, tmp_path)
    assert Path(bridge.save_item_edits(item_id, None)["path"]).suffix == "." + first
    assert bridge.set_item_output_format(item_id, then)["ok"]
    assert _process_item(bridge, src)[0] == item_id
    res = bridge.save_item_edits(item_id, None)
    assert res["ok"] and Path(res["path"]).suffix == "." + then
    assert bridge._library.get_entry(item["library_id"])["out_format"] == then


def test_service_format_choice_validation(bridge, tmp_path, monkeypatch):
    item_id, _item, _src = _queue_done(bridge, tmp_path)
    assert bridge.set_item_output_format(item_id, "pdf")["code"] == "bad_format"
    monkeypatch.delitem(fmt_output._EXPORTERS, "azw3", raising=False)   # формат известен, но писатель выключен
    assert bridge.set_item_output_format(item_id, "azw3")["code"] == "unavailable"
    monkeypatch.undo()
    r = bridge.set_queue_output_format([item_id, "nope"], "epub")
    assert r["ok"] and r["changed"] == [item_id]


def test_service_queue_format_skips_running_items(bridge, tmp_path):
    item_id, item, _src = _queue_done(bridge, tmp_path)
    bridge._running = True
    bridge._run_item_ids = {item_id}
    try:
        r = bridge.set_queue_output_format([item_id], "epub")
    finally:
        bridge._running = False
        bridge._run_item_ids = set()
    assert r["skipped"] == [item_id] and not item.get("output_format")


def test_service_convert_library_entry_roundtrip(bridge, tmp_path):
    item_id, item, _src = _queue_done(bridge, tmp_path)
    assert bridge.save_item_edits(item_id, None)["ok"]
    eid = item["library_id"]
    fb2_out = _out(bridge, item)
    assert fb2_out.is_file() and fb2_out.suffix == ".fb2"

    r = bridge.convert_library_entry(eid, "epub")
    assert r["ok"] and r["changed"], r
    epub = fb2_out.with_suffix(".epub")
    assert epub.is_file() and validate_epub(epub).ok
    assert not fb2_out.exists()  # прежний результат убран
    entry = bridge._library.get_entry(eid)
    assert entry["out_format"] == "epub" and entry["output_path"] == str(epub)
    assert Path(entry["work_path"]).is_file()
    assert item["save_target"] == str(epub) and item["out_format"] == "epub"

    assert bridge.convert_library_entry(eid, "epub")["changed"] is False  # уже в этом формате

    back = bridge.convert_library_entry(eid, "fb2")
    assert back["ok"] and back["changed"], back
    assert fb2_out.is_file() and not epub.exists()
    entry = bridge._library.get_entry(eid)
    assert entry["out_format"] == "fb2" and entry["work_path"] == ""
    assert not bridge._library.work_copy_path(eid).exists()
    assert xsd._schema_errors(etree.fromstring(fb2_out.read_bytes())) == []


def test_service_convert_guards(bridge, tmp_path, monkeypatch):
    item_id, item, _src = _queue_done(bridge, tmp_path)
    assert bridge.save_item_edits(item_id, None)["ok"]
    eid = item["library_id"]
    assert bridge.convert_library_entry(eid, "mobi")["code"] == "bad_format"
    monkeypatch.delitem(fmt_output._EXPORTERS, "azw3", raising=False)   # формат известен, но писатель выключен
    assert bridge.convert_library_entry(eid, "azw3")["code"] == "unavailable"
    monkeypatch.undo()
    assert bridge.convert_library_entry("missing", "epub")["code"] == "not_found"


def test_service_convert_never_deletes_source(bridge, tmp_path):
    """Старая запись «Заменить»: результат совпадает с исходником, конвертация его не удаляет."""
    item_id, item, src = _queue_done(bridge, tmp_path)
    assert bridge.save_item_edits(item_id, None)["ok"]
    eid = item["library_id"]
    entry = bridge._library.get_entry(eid)
    entry["output_path"] = str(src)  # запись, созданная прежним режимом
    bridge._library.upsert_entry(entry)
    assert bridge._library.get_entry(eid)["output_path"] == str(src)
    assert bridge.convert_library_entry(eid, "epub")["ok"]
    assert src.is_file()


def test_service_remove_entry_deletes_work_copy(bridge, tmp_path):
    _set_format(bridge, "epub")
    item_id, item, _src = _queue_done(bridge, tmp_path)
    assert bridge.save_item_edits(item_id, None)["ok"]
    eid = item["library_id"]
    work = bridge._library.work_copy_path(eid)
    out = _out(bridge, item)
    assert work.is_file()
    assert bridge.remove_library_entry(eid)["ok"]
    assert not work.exists()
    assert out.is_file()  # файл пользователя не трогаем


def test_service_clear_library_deletes_work_copies(bridge, tmp_path):
    _set_format(bridge, "epub")
    item_id, item, _src = _queue_done(bridge, tmp_path)
    assert bridge.save_item_edits(item_id, None)["ok"]
    work = bridge._library.work_copy_path(item["library_id"])
    assert work.is_file()
    bridge._library.clear_library()
    assert not work.exists()


def test_service_metadata_edit_rewrites_epub_via_work_copy(bridge, tmp_path):
    _set_format(bridge, "epub", metadata_write_to_file=True)
    item_id, item, _src = _queue_done(bridge, tmp_path)
    assert bridge.save_item_edits(item_id, None)["ok"]
    eid = item["library_id"]
    epub = _out(bridge, item)
    assert _opf_title(epub) == "Зона дремлет"
    res = bridge.edit_library_book_metadata(
        eid, {"title": "Новое название", "author": "Иван Петров", "series": "", "series_no": ""}
    )
    assert res["ok"], res
    epub = _out(bridge, item)  # папка книги следует за названием
    assert validate_epub(epub).ok
    assert _opf_title(epub) == "Новое название"
    work_root = etree.fromstring(Path(bridge._library.get_entry(eid)["work_path"]).read_bytes())
    assert xsd._schema_errors(work_root) == []

    rev = bridge.revert_metadata_fix(eid)
    assert rev["ok"] and rev["message"] == "", rev
    epub = _out(bridge, item)
    assert _opf_title(epub) == "Зона дремлет"


def test_service_metadata_edit_without_work_copy_is_not_written(bridge, tmp_path):
    _set_format(bridge, "epub", metadata_write_to_file=True)
    item_id, item, _src = _queue_done(bridge, tmp_path)
    assert bridge.save_item_edits(item_id, None)["ok"]
    eid = item["library_id"]
    epub = _out(bridge, item)
    bridge._library.work_copy_path(eid).unlink()
    before = epub.read_bytes()
    res = bridge.edit_library_book_metadata(
        eid, {"title": "Другое", "author": "Иван Петров", "series": "", "series_no": ""}
    )
    assert res["ok"]
    assert _out(bridge, item).read_bytes() == before  # файл не тронут


def test_service_open_from_library_uses_work_copy(bridge, tmp_path):
    _set_format(bridge, "epub")
    item_id, item, _src = _queue_done(bridge, tmp_path)
    assert bridge.save_item_edits(item_id, None)["ok"]
    eid = item["library_id"]
    bridge.remove_item(item_id)
    res = bridge.open_from_library(eid, review_only=True)
    assert res["ok"], res
    assert res["review_item"]["out_format"] == "epub"
    opened = next(i for i in bridge._items_by_id.values() if i.get("library_id") == eid and i["id"] != item_id)
    assert "Первая строка книги" in opened["current_full_xml"]
    assert opened["save_target"].endswith(".epub")


def test_initial_state_lists_available_output_formats(bridge):
    state = bridge.get_initial_state()
    ids = [f["id"] for f in state["output_formats"]]
    assert ids == list(fmt_output.available_formats())
    assert ids[0] == "fb2"
    assert all(f["label"] and f["ext"].startswith(".") for f in state["output_formats"])


def test_save_settings_persists_output_format(bridge):
    res = bridge.save_settings({"output_format": "epub"})
    assert res["settings"]["output_format"] == "epub"
    assert bridge.get_initial_state()["settings"]["output_format"] == "epub"


# --- повторное сохранение после ошибки экспорта ---------------------------------------


def _prepare_failed_export_item(bridge, tmp_path, monkeypatch, fmt="epub"):
    src = tmp_path / "Зона.fb2"
    src.write_text(FB2_TEXT, encoding="utf-8")
    added = bridge.add_paths([str(src)])
    item_id = next(q["id"] for q in added["queue"] if bridge._items_by_id[q["id"]]["path"] == str(src))
    item = bridge._items_by_id[item_id]
    bridge.set_item_output_format(item_id, fmt)

    def boom(source, target, *, fallback_title=""):
        return ExportResult(ok=False, message="Сломали экспорт", errors=("err1",))

    monkeypatch.setitem(fmt_output._EXPORTERS, fmt, boom)
    stats, _ = _run(src, tmp_path, output_format=fmt, work_dir=bridge._library.work_dir, library_dir=tmp_path / "books")
    assert stats["status"] == "error" and stats["export_failed"] is True
    item["stats"] = stats
    item["status"] = "error"
    item["status_label"] = "Ошибка"
    item["stage_detail"] = stats["error"]
    item["work_path"] = stats["work_path"]
    item["export_failed"] = True
    return item_id, item, src


def test_service_retry_item_save_after_export_failure(bridge, tmp_path, monkeypatch):
    item_id, item, _src = _prepare_failed_export_item(bridge, tmp_path, monkeypatch, fmt="epub")
    q_item = next(q for q in bridge._serialize_queue() if q["id"] == item_id)
    assert q_item["can_retry_save"] is True
    assert Path(item["work_path"]).is_file()

    # Пока экспортёр сломан — повтор возвращает ошибку, но рабочая копия сохраняется
    fail_res = bridge.retry_item_save(item_id)
    assert fail_res["ok"] is False
    assert Path(item["work_path"]).is_file()
    assert next(q for q in fail_res["queue"] if q["id"] == item_id)["can_retry_save"] is True

    # Чиним экспортёр и повторяем сохранение без повторной обработки книги
    monkeypatch.undo()
    ok_res = bridge.retry_item_save(item_id)
    assert ok_res["ok"], ok_res
    out = Path(ok_res["path"])
    assert out.suffix == ".epub" and (tmp_path / "books") in out.parents and validate_epub(out).ok
    assert item["status"] == "done" and item["export_failed"] is False
    assert next(q for q in ok_res["queue"] if q["id"] == item_id)["can_retry_save"] is False
    entry = bridge._library.get_entry(item["library_id"])
    assert entry["out_format"] == "epub"
    assert Path(entry["work_path"]).is_file()


def test_service_retry_item_save_after_switching_format(bridge, tmp_path, monkeypatch):
    item_id, item, _src = _prepare_failed_export_item(bridge, tmp_path, monkeypatch, fmt="epub")
    work_p = Path(item["work_path"])
    assert work_p.is_file()

    # Пользователь переключает формат этой книги в очереди на FB2 и повторяет сохранение
    assert bridge.set_item_output_format(item_id, "fb2")["ok"]
    ok_res = bridge.retry_item_save(item_id)
    assert ok_res["ok"], ok_res
    out = Path(ok_res["path"])
    assert out.suffix == ".fb2" and out.is_file() and (tmp_path / "books") in out.parents
    assert xsd._schema_errors(etree.fromstring(out.read_bytes())) == []
    assert item["status"] == "done"
    assert not work_p.exists()  # при сохранении в FB2 лишняя рабочая копия убирается
    entry = bridge._library.get_entry(item["library_id"])
    assert entry["out_format"] == "fb2"


def test_service_retry_item_save_missing_work_copy(bridge, tmp_path, monkeypatch):
    item_id, item, _src = _prepare_failed_export_item(bridge, tmp_path, monkeypatch, fmt="epub")
    Path(item["work_path"]).unlink()
    q_item = next(q for q in bridge._serialize_queue() if q["id"] == item_id)
    assert q_item["can_retry_save"] is False
    res = bridge.retry_item_save(item_id)
    assert res["ok"] is False and res["code"] == "no_work_copy"


def test_retry_save_route_dispatch(bridge, tmp_path, monkeypatch):
    from app.server import routes

    item_id, _item, _src = _prepare_failed_export_item(bridge, tmp_path, monkeypatch, fmt="epub")
    monkeypatch.undo()
    status, payload = routes.dispatch(bridge, "POST", f"/api/items/{item_id}/retry-save")
    assert status == 200 and payload["ok"] is True
    assert list((tmp_path / "books").rglob("*.epub"))
