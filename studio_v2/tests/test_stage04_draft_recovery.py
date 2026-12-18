# -*- coding: utf-8 -*-
"""Этап 04: восстановление черновиков после перезапуска, повторной обработки и пакетного паспорта.

Только синтетические книги во временных папках; без сети и ключей.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core.formats import output as fmt_output  # noqa: E402
from app.core.formats import registry as fmt_registry  # noqa: E402
from test_draft_and_finalize_lifecycle import _bridge, _fb2, _files_under, _process  # noqa: E402
from test_epub_native import CH1, make_epub  # noqa: E402


@pytest.fixture()
def books_dir(tmp_path):
    return tmp_path / "Books"


@pytest.fixture()
def bridge(tmp_path, books_dir):
    b = _bridge(tmp_path, books_dir)
    yield b
    b._cancel_all_lib_sync_timers(flush=False)


def _ch2_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        return archive.read("OEBPS/text/ch2.xhtml").decode("utf-8")


# --- 1. native EPUB: live_edit_xml → flush → новый сервис → открыть → финализировать --------


def test_native_live_xml_edit_survives_restart_and_finalize(tmp_path, books_dir, bridge):
    epub = make_epub(tmp_path / "Книга.epub", ch1=CH1)
    item_id, item = _process(bridge, epub)
    assert item["pipeline_mode"] == fmt_registry.PIPELINE_NATIVE_EPUB
    lib_id = item["library_id"]
    edited = item["editor_xml"].replace("Обычный абзац.", "Живая правка XML.")
    assert edited != item["editor_xml"]
    res = bridge.live_edit_xml(item_id, edited)
    assert res.get("ok", True) is not False, res
    bridge._cancel_all_lib_sync_timers(flush=True)
    bridge._flush_pending_session(lib_id)

    again = _bridge(tmp_path, books_dir)
    opened = again.open_from_library(lib_id)
    assert opened["ok"], opened
    new_id = opened["active_id"]
    new_item = again._items_by_id[new_id]
    assert "Живая правка XML." in new_item["editor_xml"]
    fin = again.finalize_item(new_id)
    assert fin["ok"], fin
    assert "<p>Живая правка XML.</p>" in _ch2_text(Path(fin["path"]))
    again.flush_background_writes()


def test_session_stamp_marks_which_of_session_and_draft_is_newer(tmp_path, books_dir, bridge):
    epub = make_epub(tmp_path / "Книга.epub", ch1=CH1)
    _iid, item = _process(bridge, epub)
    lib_id = item["library_id"]
    lib = bridge._library
    draft = lib.draft_copy_path(lib_id)
    assert draft.is_file()
    sess = lib.load_session(lib_id)
    assert sess["draft_sha256"] == lib.draft_sha256(lib_id)
    assert lib.session_supersedes_draft(lib_id, sess)
    # Аварийный снимок, записанный после сессии (сбой посреди «Сохранить»), новее неё.
    draft.write_text(draft.read_text(encoding="utf-8").replace("Обычный абзац.", "Снимок новее."),
                     encoding="utf-8")
    assert not lib.session_supersedes_draft(lib_id, sess)
    again = _bridge(tmp_path, books_dir)
    opened = again.open_from_library(lib_id)
    assert opened["ok"], opened
    assert "Снимок новее." in again._items_by_id[opened["active_id"]]["editor_xml"]
    # Старая сессия без метки: решает время изменения файлов.
    legacy = {k: v for k, v in sess.items() if k != "draft_sha256"}
    assert lib.session_supersedes_draft(lib_id, legacy) is False
    assert lib.session_supersedes_draft(lib_id, {"edits": []}) is False


def test_native_failed_finalize_then_restart_keeps_edit_and_retry_works(tmp_path, books_dir, bridge, monkeypatch):
    epub = make_epub(tmp_path / "Книга.epub", ch1=CH1)
    item_id, item = _process(bridge, epub)
    lib_id = item["library_id"]
    assert bridge.live_edit_xml(item_id, item["editor_xml"].replace("Обычный абзац.", "Правка до сбоя."))
    from app.core.formats.epub_native import writer as native_writer

    real_replace = native_writer.replace_epub

    def fail_final_replace(part, target, *a, **k):
        # Сборка во временный .part проходит; срывается только замена итогового файла в библиотеке.
        if Path(str(target)).suffix.lower() == ".epub":
            return False
        return real_replace(part, target, *a, **k)

    monkeypatch.setattr(native_writer, "replace_epub", fail_final_replace)
    res = bridge.finalize_item(item_id)
    assert res["ok"] is False, res
    draft = bridge._library.draft_copy_path(lib_id)
    assert res.get("message"), res
    assert draft.is_file() and "Правка до сбоя." in draft.read_text(encoding="utf-8")
    monkeypatch.setattr(native_writer, "replace_epub", real_replace)
    # Правка после сбоя: сессия снова новее аварийного снимка.
    assert bridge.live_edit_xml(item_id, item["editor_xml"].replace("Правка до сбоя.", "Правка после сбоя."))
    bridge.flush_background_writes()

    again = _bridge(tmp_path, books_dir)
    opened = again.open_from_library(lib_id)
    assert opened["ok"], opened
    new_id = opened["active_id"]
    assert "Правка после сбоя." in again._items_by_id[new_id]["editor_xml"]
    retry = again.retry_item_save(new_id)
    assert retry["ok"], retry
    assert "<p>Правка после сбоя.</p>" in _ch2_text(Path(retry["path"]))
    again.flush_background_writes()


def test_native_passport_revert_survives_restart(tmp_path, books_dir, bridge):
    epub = make_epub(tmp_path / "Книга.epub", ch1=CH1)
    item_id, item = _process(bridge, epub)
    lib_id = item["library_id"]
    orig_title = bridge._library.get_entry(lib_id)["title"]
    assert bridge.live_edit_xml(item_id, item["editor_xml"].replace("Обычный абзац.", "Живая правка XML."))
    res = bridge.edit_library_book_metadata(lib_id, {"title": "Исправленный паспорт"})
    assert res["ok"], res
    rev = bridge.revert_metadata_fix(lib_id)
    assert rev["ok"], rev
    bridge.flush_background_writes()
    draft = bridge._library.draft_copy_path(lib_id)
    assert "Исправленный паспорт" not in draft.read_text(encoding="utf-8")

    again = _bridge(tmp_path, books_dir)
    assert again._library.get_entry(lib_id)["title"] == orig_title
    opened = again.open_from_library(lib_id)
    assert opened["ok"], opened
    new_id = opened["active_id"]
    xml = again._items_by_id[new_id]["editor_xml"]
    assert "Исправленный паспорт" not in xml and "Живая правка XML." in xml
    fin = again.finalize_item(new_id)
    assert fin["ok"], fin
    with zipfile.ZipFile(fin["path"]) as archive:
        opf = next(archive.read(n).decode("utf-8") for n in archive.namelist() if n.endswith(".opf"))
    assert "Исправленный паспорт" not in opf
    assert "<p>Живая правка XML.</p>" in _ch2_text(Path(fin["path"]))
    again.flush_background_writes()


# --- 2. повторная обработка финализированной книги без сохранения -------------------------------


def _rerun(bridge, item_id):
    import time

    res = bridge.start_processing({"use_ai": False, "save_mode": "library", "item_id": item_id})
    assert res["ok"], res
    deadline = time.time() + 60
    while bridge._running and time.time() < deadline:
        time.sleep(0.02)
    assert not bridge._running
    assert bridge._items_by_id[item_id]["status"] == "done"


@pytest.mark.parametrize("reopen", [False, True])
def test_output_path_survives_repeated_reprocessing_without_save(tmp_path, books_dir, bridge, reopen):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    fin = bridge.finalize_item(item_id)
    assert fin["ok"], fin
    out = Path(fin["path"])
    lib_id = item["library_id"]
    if reopen:
        bridge.flush_background_writes()
        bridge.remove_item(item_id)
        bridge = _bridge(tmp_path, books_dir)
        opened = bridge.open_from_library(lib_id)
        assert opened["ok"], opened
        item_id = opened["active_id"]
    for _ in range(3):
        _rerun(bridge, item_id)
        it = bridge._items_by_id[item_id]
        assert it["finalized"] is False
        assert Path(it["save_target"]) == out
        entry = bridge._library.get_entry(lib_id)
        assert entry["output_path"] == str(out), entry
        assert entry["finalized"] is False and entry["unsaved"] is True
    assert out.is_file()
    again = bridge.finalize_item(item_id)
    assert again["ok"], again
    assert Path(again["path"]) == out
    assert [p for p in _files_under(books_dir) if p.suffix == ".fb2" and "backup" not in p.parts] == [out]
    bridge.flush_background_writes()


def test_never_saved_book_has_no_output_after_reprocessing(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    _rerun(bridge, item_id)
    assert bridge._items_by_id[item_id]["save_target"] == ""
    assert bridge._library.get_entry(item["library_id"])["output_path"] == ""
    bridge.flush_background_writes()


# --- 3. «Паспорт пачки» + «Сохранить» в режиме «всегда» -----------------------------------------


def test_batch_passport_finalize_in_always_mode_saves_confirmed_books_once(tmp_path, books_dir):
    import time

    b = _bridge(tmp_path, books_dir, metadata_review_on_save="always", auto_audit_queue_metadata=False)
    srcs = []
    for name, title in (("a.fb2", "Первая книга"), ("b.fb2", "Вторая книга")):
        p = tmp_path / name
        p.write_text(_fb2(title=title), encoding="utf-8")
        srcs.append(p)
    added = b.add_paths([str(p) for p in srcs])
    ids = list(added["added_ids"])
    assert len(ids) == 2
    b.start_processing({"use_ai": False, "save_mode": "library"})
    deadline = time.time() + 60
    while b._running and time.time() < deadline:
        time.sleep(0.02)
    assert all(b._items_by_id[i]["status"] == "done" for i in ids)

    first = b.finalize_all_ready("library")
    assert first["saved"] == 0
    assert sorted(r["item_id"] for r in first["needs_passport"]) == sorted(ids)

    good, bad = ids
    out = b.apply_queue_metadata_audit(
        [{"item_id": good, "title": "Первая книга", "author": "Хью Хауи"},
         {"item_id": bad, "title": "", "author": "Хью Хауи"}],  # пустое название — строка не применится
        finalize=True, save_mode="library",
    )
    assert out["applied"] == 1 and out["failed"] == 1, out["results"]
    fin = out["finalize"]
    assert fin["saved"] == 1, fin
    saved_ids = [r["item_id"] for r in fin["results"] if r.get("ok")]
    assert saved_ids == [good]
    # неуспешная строка подтверждением не считается: книга снова идёт в «Паспорт пачки»
    assert [r["item_id"] for r in fin["needs_passport"]] == [bad]
    assert b._library.get_entry(b._items_by_id[good]["library_id"])["finalized"] is True

    # подтверждение одноразовое: следующее «Сохранить» в режиме «всегда» снова спрашивает
    b.edit_paragraph(good, 2, "Новая правка уже после сохранения книги.")
    prop = b.get_metadata_proposal(good)
    assert prop["ok"] and prop["needs_review"] is True
    again = b.finalize_all_ready("library")
    assert good in [r["item_id"] for r in again["needs_passport"]]
    b.flush_background_writes()


# --- 4. фоновые записи библиотеки завершаются до очистки ------------------------------------------


def test_flush_background_writes_cancels_pending_timer(tmp_path, books_dir, bridge):
    import shutil
    import time

    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    bridge._schedule_lib_sync(item, delay=0.3)
    assert bridge.flush_background_writes() is True
    lib_dir = bridge._library.data_dir
    shutil.rmtree(lib_dir)
    time.sleep(0.6)
    assert not (lib_dir / "library.json").exists()


def test_flush_background_writes_waits_for_running_timer(tmp_path, books_dir, bridge, monkeypatch):
    import threading
    import time

    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    _item_id, item = _process(bridge, src)
    started = threading.Event()
    finished = threading.Event()
    real_sync = bridge._sync_library_if_tracked

    def slow_sync(it, **kw):
        started.set()
        time.sleep(0.4)
        try:
            return real_sync(it, **kw)
        finally:
            finished.set()

    monkeypatch.setattr(bridge, "_sync_library_if_tracked", slow_sync)
    bridge._schedule_lib_sync(item, delay=0.01)
    assert started.wait(5)
    assert bridge.flush_background_writes() is True
    assert finished.is_set()
