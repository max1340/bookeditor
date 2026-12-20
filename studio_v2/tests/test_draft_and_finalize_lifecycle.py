# -*- coding: utf-8 -*-
"""Этап 2: честный цикл «Черновик → Финализация» и единая кнопка сохранения.

Обработка в режиме «Библиотека» даёт черновик в служебной папке приложения (work/, sessions/,
baselines/), а в папку библиотеки книга попадает только по «Сохранить книгу» / «Сохранить все
готовые». Прежние режимы («рядом», «заменить») и низкоуровневый движок с ``write_output=True``
ведут себя как раньше.
"""

from __future__ import annotations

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

from app.core import library as lib_store  # noqa: E402
from app.core.formats import output as fmt_output  # noqa: E402
from app.core.formats import registry as fmt_registry  # noqa: E402
from app.core.formats import xsd as fbs  # noqa: E402
from app.core.pipeline import engine as bc  # noqa: E402
from test_epub_native import CH1, make_epub  # noqa: E402

NO_AI = dict(use_ai=False, ai_metadata=False, ai_headings=True, ai_ocr=False, ai_proofread=False)


def _fb2(title: str = "Песок", first: str = "Хью", last: str = "Хауи") -> str:
    paras = "".join(
        f"<p>Обычный абзац номер {i} книги с достаточным количеством слов для проверки.</p>" for i in range(6)
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
        f"  <description><title-info><book-title>{title}</book-title>"
        f"<author><first-name>{first}</first-name><last-name>{last}</last-name></author>"
        "<lang>ru</lang></title-info></description>\n"
        f"  <body><section><title><p>Глава 1</p></title>{paras}</section></body>\n"
        "</FictionBook>\n"
    )


def _pending_card(card_id: str = "pend_1") -> dict:
    return {
        "id": card_id, "kind": "proofread", "decision": "pending", "revertible": True, "p_idx": 1,
        "span_before": "номер 0", "span_after": "номер ноль",
        "before": "Обычный абзац номер 0 книги с достаточным количеством слов для проверки.",
        "after": "Обычный абзац номер ноль книги с достаточным количеством слов для проверки.",
        "chapter": "Глава 1", "reason": "Спорная правка",
    }


@pytest.fixture()
def books_dir(tmp_path):
    return tmp_path / "Books"


def _bridge(tmp_path, books_dir, **settings):
    import web_ui as wu

    b = wu.WebBridge(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "lib")
    b._settings = b._store.save({"library_dir": str(books_dir), "metadata_review_on_save": "off", **settings})
    return b


@pytest.fixture()
def bridge(tmp_path, books_dir):
    return _bridge(tmp_path, books_dir)


def _process(bridge, src: Path, save_mode: str = "library"):
    added = bridge.add_paths([str(src)])
    item_id = next(q["id"] for q in added["queue"] if bridge._items_by_id[q["id"]]["path"] == str(src))
    if src.suffix.lower() == ".epub":
        bridge.set_item_output_format(item_id, "epub")  # нативный EPUB → EPUB: выбор формата книги
    res = bridge.start_processing({"use_ai": False, "save_mode": save_mode, "item_id": item_id})
    assert res["ok"], res
    deadline = time.time() + 60
    while bridge._running and time.time() < deadline:
        time.sleep(0.02)
    assert not bridge._running
    item = bridge._items_by_id[item_id]
    assert item["status"] == "done", item.get("error_detail")
    return item_id, item


def _files_under(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


# --- движок ---------------------------------------------------------------------------


def test_english_author_check_and_passport_errors(tmp_path, books_dir):
    bridge = _bridge(tmp_path, books_dir, ui_lang="en", use_ai=False)
    assert "Select a model" in bridge.start_author_ai_check()["message"]
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    iid, item = _process(bridge, src)
    invalid = {"title": ""}
    proposal = bridge.get_metadata_proposal(iid, force=True)
    assert proposal["ok"]
    for result in (
        bridge.confirm_metadata_and_save(iid, item["_meta_proposal"]["token"], invalid, "library"),
        bridge.update_item_passport(iid, invalid),
        bridge.edit_library_book_metadata(item["library_id"], invalid),
    ):
        assert result["code"] == "invalid_values"
        assert result["message"] == "Check the fields"
        assert result["errors"]["title"] == "Title cannot be empty"


def test_engine_default_still_writes_output(tmp_path):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    stats = bc.FB2RepairEngineV2().process_file(
        src, save_mode="sidecar", work_dir=tmp_path / "work", checkpoint_dir=tmp_path / "ckpt", **NO_AI,
    )
    assert stats["status"] == "done"
    assert stats["fixed_path"] and Path(stats["fixed_path"]).is_file()
    assert stats.get("draft") is False


def test_engine_draft_writes_only_work_copy(tmp_path, books_dir):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    work_dir = tmp_path / "lib" / "work"
    stats = bc.FB2RepairEngineV2().process_file(
        src, save_mode="library", library_dir=books_dir, work_dir=work_dir,
        checkpoint_dir=tmp_path / "ckpt", write_output=False, **NO_AI,
    )
    assert stats["status"] == "done", stats.get("error_detail")
    assert stats["draft"] is True and stats["fixed_path"] is None
    assert not books_dir.exists(), "черновик не создаёт папку в библиотеке"
    work = Path(stats["work_path"])
    assert work.is_file() and work.parent == work_dir
    assert fbs.validate_or_fix_xml(work.read_text(encoding="utf-8"))[0]
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["book.fb2"]  # и рядом ничего


def test_engine_native_draft_keeps_baseline_and_projection(tmp_path, books_dir):
    epub = make_epub(tmp_path / "Книга.epub", ch1=CH1)
    data_dir = tmp_path / "lib"
    stats = bc.FB2RepairEngineV2().process_file(
        epub, save_mode="library", library_dir=books_dir, work_dir=data_dir / "work",
        checkpoint_dir=tmp_path / "ckpt", write_output=False, output_format="epub",
        pipeline_mode=fmt_registry.PIPELINE_NATIVE_EPUB, **NO_AI,
    )
    assert stats["status"] == "done", stats.get("error_detail")
    assert stats["draft"] is True and stats["fixed_path"] is None
    assert not books_dir.exists()
    assert not list(tmp_path.glob("*_fixed.epub"))
    work = Path(stats["work_path"])
    assert fmt_output.draft_projection_path(work).is_file()
    baseline = lib_store.native_baseline_path(data_dir, lib_store.make_entry_id(epub))
    assert baseline.is_file() and baseline.read_bytes() == epub.read_bytes()
    assert stats["native_skipped"] == []


# --- сервис: черновик -----------------------------------------------------------------


def test_library_run_is_a_draft_without_files_in_library(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    assert not books_dir.exists() or not _files_under(books_dir)
    assert item["finalized"] is False and item["_unsaved"] is True
    pv = bridge._build_preview_payload(item)
    assert pv["finalized"] is False and pv["saved_current"] is False and pv["is_draft"] is True
    assert pv["passport"]["title"] == "Песок" and pv["passport"]["author"] == "Хью Хауи"
    assert pv["passport"]["format"] == "fb2"
    entry = bridge._library.get_entry(item["library_id"])
    assert entry["finalized"] is False and entry["saved_current"] is False and entry["is_draft"] is True
    assert entry["unsaved"] is True and entry["output_path"] == ""
    assert Path(entry["work_path"]).is_file()
    q = next(x for x in bridge._serialize_queue() if x["id"] == item_id)
    assert q["finalized"] is False and q["unsaved"] is True


def test_finalize_writes_by_passport_and_marks_saved(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    res = bridge.finalize_item(item_id)
    assert res["ok"], res
    out = Path(res["path"])
    assert out.is_file() and out.parent.parent.name == "Хью Хауи" and out.parent.name == "Песок"
    assert books_dir in out.parents
    assert res["preview"]["saved_current"] is True and res["preview"]["finalized"] is True
    entry = bridge._library.get_entry(item["library_id"])
    assert entry["finalized"] is True and entry["saved_current"] is True and entry["is_draft"] is False
    # рабочая копия FB2-черновика своё отслужила
    assert not bridge._library.work_copy_path(item["library_id"]).exists()


def test_finalize_asks_about_pending_edits(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    item["edits"].append(_pending_card())
    item.setdefault("_applied_decisions", {})["pend_1"] = "pending"
    bridge._bump_edits_version(item)

    res = bridge.finalize_item(item_id)
    assert res["ok"] is False and res["code"] == "pending_review" and res["pending"] == 1
    assert not _files_under(books_dir)

    res = bridge.finalize_item(item_id, "reject")
    assert res["ok"], res
    text = Path(res["path"]).read_text(encoding="utf-8")
    assert "номер 0 книги" in text and "номер ноль" not in text
    assert res["preview"]["pending_review_count"] == 0 and res["preview"]["saved_current"] is True


def test_finalize_accept_remaining(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    item["edits"].append(_pending_card())
    item.setdefault("_applied_decisions", {})["pend_1"] = "pending"
    bridge._bump_edits_version(item)
    res = bridge.finalize_item(item_id, "accept")
    assert res["ok"], res
    assert "номер ноль" in Path(res["path"]).read_text(encoding="utf-8")


def test_edit_after_finalize_is_unsaved_again(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    assert bridge.finalize_item(item_id)["ok"]
    res = bridge.edit_paragraph(item_id, 2, "Новая ручная правка абзаца после сохранения книги.")
    assert res["ok"]
    pv = bridge._build_preview_payload(item)
    assert pv["finalized"] is True and pv["unsaved"] is True and pv["saved_current"] is False


def test_draft_survives_restart_and_can_be_finalized(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    bridge.edit_paragraph(item_id, 3, "Ручная правка черновика до перезапуска приложения.")
    lib_id = item["library_id"]
    bridge._cancel_all_lib_sync_timers(flush=True)
    bridge._flush_pending_session(lib_id)

    again = _bridge(tmp_path, books_dir)  # «перезапуск»: новое состояние, те же данные в %APPDATA%
    entry = again._library.get_entry(lib_id)
    assert entry["is_draft"] is True and entry["missing_files"] is False
    opened = again.open_from_library(lib_id)
    assert opened["ok"], opened
    new_id = opened["active_id"]
    new_item = again._items_by_id[new_id]
    assert new_item["finalized"] is False and new_item["_unsaved"] is True
    assert new_item["save_target"] == ""
    assert opened["preview"]["is_draft"] is True and opened["preview"]["saved_current"] is False
    assert "Ручная правка черновика до перезапуска" in new_item["editor_xml"]
    res = again.finalize_item(new_id)
    assert res["ok"], res
    assert "Ручная правка черновика до перезапуска" in Path(res["path"]).read_text(encoding="utf-8")
    assert again._library.get_entry(lib_id)["saved_current"] is True


def test_persisted_draft_does_not_block_update_but_edits_are_flushed_first(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    assert item["_unsaved"] is True
    assert bridge._has_unsaved_changes() is False  # черновик целиком в sessions/ + work/
    item["edits"].append(_pending_card())
    item.setdefault("_applied_decisions", {})["pend_1"] = "pending"
    assert bridge.resolve_pending_edits(item_id, "reject")["ok"]
    assert bridge._has_unsaved_changes() is True   # отложенная запись сессии ещё не выполнена
    bridge._cancel_all_lib_sync_timers(flush=True)  # так делают закрытие окна и установка обновления
    assert bridge._has_unsaved_changes() is False
    sess = bridge._library.load_session(item["library_id"])
    assert any(c.get("id") == "pend_1" and c.get("decision") == "rejected" for c in sess["edits"])
    # правки после сохранения книги по-прежнему держат обновление, пока их не сохранят
    assert bridge.finalize_item(item_id)["ok"]
    bridge.edit_paragraph(item_id, 4, "Ещё одна правка уже после сохранения книги в библиотеку.")
    bridge._cancel_all_lib_sync_timers(flush=True)
    assert bridge._has_unsaved_changes() is True


def test_draft_survives_source_removal(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    _item_id, item = _process(bridge, src)
    lib_id = item["library_id"]
    src.unlink()
    again = _bridge(tmp_path, books_dir)
    assert again._library.get_entry(lib_id)["missing_files"] is False
    opened = again.open_from_library(lib_id)
    assert opened["ok"], opened
    assert again.finalize_item(opened["active_id"])["ok"]


def test_failed_finalize_keeps_draft_and_can_be_retried(tmp_path, books_dir, bridge, monkeypatch):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    real = fmt_output.write_book

    def broken(xml_data, target, **kw):
        return fbs.Fb2SaveResult(ok=False, valid=True, path=None, target_path=Path(target),
                                 errors=("disk full",), message="Не удалось записать")

    monkeypatch.setattr(fmt_output, "write_book", broken)
    res = bridge.finalize_item(item_id)
    assert res["ok"] is False
    assert item["finalized"] is False and item["_unsaved"] is True and item["status"] == "done"
    assert bridge._library.work_copy_path(item["library_id"]).is_file()
    monkeypatch.setattr(fmt_output, "write_book", real)
    res = bridge.finalize_item(item_id)
    assert res["ok"], res
    assert bridge._library.get_entry(item["library_id"])["finalized"] is True


def test_stopped_book_is_not_finalized(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    added = bridge.add_paths([str(src)])
    item = bridge._items_by_id[added["active_id"]]
    item["status"] = "stopped"
    bridge._save_item_to_library(item, save_mode="library")
    entry = bridge._library.get_entry(item["library_id"])
    assert entry["finalized"] is False and entry["saved_current"] is False and entry["is_draft"] is False
    assert entry["output_path"] in ("", str(src))  # прежнее поведение: путь исходника, не новый файл
    assert not books_dir.exists()
    assert bridge.finalize_item(item["id"])["code"] == "not_ready"


def test_sidecar_mode_keeps_old_behavior(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src, save_mode="sidecar")
    assert item["finalized"] is True and item["_unsaved"] is False
    out = Path(item["save_target"])
    assert out.is_file() and out.parent == tmp_path
    entry = bridge._library.get_entry(item["library_id"])
    assert entry["finalized"] is True and entry["saved_current"] is True


def test_old_entries_without_finalized_field(tmp_path):
    store = lib_store.LibraryStore(tmp_path / "lib")
    out = tmp_path / "out.fb2"
    out.write_text(_fb2(), encoding="utf-8")
    store.upsert_entry({"id": "lib_old", "source_path": "", "output_path": str(out), "status": "done"})
    store.upsert_entry({"id": "lib_gone", "source_path": "", "output_path": str(tmp_path / "x.fb2"),
                        "status": "done"})
    store.upsert_entry({"id": "lib_draft", "source_path": "", "output_path": str(out), "status": "done",
                        "finalized": False, "unsaved": True})
    rows = {e["id"]: e for e in store.list_entries()}
    assert rows["lib_old"]["finalized"] is True and rows["lib_old"]["saved_current"] is True
    assert rows["lib_gone"]["finalized"] is False
    # прежний файл есть, но книга после него обработана заново и не сохранена
    assert rows["lib_draft"]["saved_current"] is False and rows["lib_draft"]["is_draft"] is True


def test_passport_change_on_draft_does_not_touch_files(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(title="11_Novyj_vektor"), encoding="utf-8")
    item_id, item = _process(bridge, src)
    lib_id = item["library_id"]
    with bridge._book_save_lock:
        res = bridge._apply_book_metadata_locked(
            lib_id, {"title": "Новый вектор", "first_name": "Николай", "last_name": "Грошев", "exact": True,
                     "author_parts": ("Николай", "", "Грошев")},
        )
    assert res["ok"] and not res["message"], res  # черновик: не ошибка, что файла ещё нет
    assert not _files_under(books_dir)
    assert "Новый вектор" in item["editor_xml"]
    out = Path(bridge.finalize_item(item_id)["path"])
    assert out.parent.name == "Новый вектор" and out.parent.parent.name == "Николай Грошев"


def test_resave_after_passport_change_moves_folder(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    first = Path(bridge.finalize_item(item_id)["path"])
    assert first.parent.name == "Песок"
    res = bridge.apply_metadata(item_id, "Бункер", "Хью", "Хауи")
    assert res.get("ok", True)
    second = Path(bridge.finalize_item(item_id)["path"])
    assert second.parent.name == "Бункер" and second.is_file()
    assert not first.parent.exists(), "старая папка книги переехала, а не осталась рядом"


@pytest.mark.parametrize("backup", [True, False])
def test_batch_same_passport_and_filename_keep_distinct_owners(tmp_path, books_dir, bridge, backup):
    bridge._settings["backup_source"] = backup
    books = []
    for n in ("Первая", "Вторая"):
        src = tmp_path / n / "book.fb2"
        src.parent.mkdir()
        src.write_text(_fb2().replace("Обычный", n), encoding="utf-8")
        books.append(_process(bridge, src))
    result = bridge.finalize_all_ready()
    assert result["saved"] == 2, result
    paths = [Path(item["save_target"]) for _, item in books]
    assert paths[0].parent != paths[1].parent
    for (iid, item), path in zip(books, paths):
        src = Path(item["path"])
        assert src.parent.name in path.read_text(encoding="utf-8")
        assert bridge._library.get_entry(item["library_id"])["output_path"] == str(path)
        bak = path.parent / "backup" / src.name
        assert bak.exists() == backup
        if backup:
            assert bak.read_bytes() == src.read_bytes()
        assert Path(bridge.save_item_edits(iid, None, "library")["path"]) == path
    first = paths[0].read_bytes()
    iid, item = books[1]
    for title in ("Бункер", "Песок"):
        bridge.apply_metadata(iid, title, "Хью", "Хауи")
        saved = Path(bridge.finalize_item(iid)["path"])
        assert saved == Path(item["save_target"]) != paths[0]
        assert Path(bridge._library.get_entry(item["library_id"])["output_path"]) == saved
        assert paths[0].read_bytes() == first
        assert set(books_dir.rglob("*_fixed.fb2")) == {paths[0], saved}


@pytest.mark.parametrize("backup", [True, False])
def test_first_save_refuses_author_junction(tmp_path, books_dir, bridge, backup):
    from test_book_relocation import _make_junction

    bridge._settings["backup_source"] = backup
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    iid, item = _process(bridge, src)
    outside = tmp_path / "outside"
    outside.mkdir()
    books_dir.mkdir(exist_ok=True)
    if not _make_junction(books_dir / "Хью Хауи", outside):
        pytest.skip("junction недоступен")
    result = bridge.finalize_item(iid)
    assert not result["ok"] and not item["finalized"]
    assert not list(outside.iterdir())


def test_queue_finalization_keeps_scope_through_passport(tmp_path, books_dir):
    from app.server.routes import _finalize_all

    br = _bridge(tmp_path, books_dir, metadata_review_on_save="always")
    a, b = tmp_path / "a.fb2", tmp_path / "b.fb2"
    a.write_text(_fb2(title="Первая"), encoding="utf-8")
    b.write_text(_fb2(title="Вторая"), encoding="utf-8")
    aid, first = _process(br, a)
    _, second = _process(br, b)
    assert not _finalize_all(br, {}, {"item_ids": []}, {})["results"]
    res = _finalize_all(br, {}, {"item_ids": [aid]}, {})
    assert [r["item_id"] for r in res["needs_passport"]] == [aid]
    saved = br.apply_queue_metadata_audit([{"item_id": aid}], finalize=True)["finalize"]
    assert saved["saved"] == 1 and not saved["needs_passport"]
    assert first["finalized"] and not second["finalized"]


def test_finalize_all_ready_skips_books_needing_review(tmp_path, books_dir, bridge):
    a = tmp_path / "a.fb2"
    a.write_text(_fb2(title="Первая"), encoding="utf-8")
    b = tmp_path / "b.fb2"
    b.write_text(_fb2(title="Вторая"), encoding="utf-8")
    a_id, a_item = _process(bridge, a)
    b_id, b_item = _process(bridge, b)
    b_item["edits"].append(_pending_card())
    b_item.setdefault("_applied_decisions", {})["pend_1"] = "pending"
    bridge._bump_edits_version(b_item)

    res = bridge.finalize_all_ready()
    assert res["ok"] and res["saved"] == 1 and res["needs_review"] == 1, res
    assert a_item["finalized"] is True and b_item["finalized"] is False
    codes = {r.get("item_id"): r.get("code") for r in res["results"]}
    assert codes[b_id] == "pending_review"
    # повторный вызов ничего не пишет заново
    again = bridge.finalize_all_ready()
    assert again["saved"] == 0


def test_finalize_all_ready_respects_metadata_review(tmp_path, books_dir):
    br = _bridge(tmp_path, books_dir, metadata_review_on_save="always")
    a = tmp_path / "a.fb2"
    a.write_text(_fb2(title="Первая"), encoding="utf-8")
    _a_id, a_item = _process(br, a)
    res = br.finalize_all_ready()
    assert res["saved"] == 0 and res["needs_review"] == 1
    assert a_item["finalized"] is False and not _files_under(books_dir)


def test_finalize_all_ready_includes_library_drafts_not_in_queue(tmp_path, books_dir, bridge):
    a = tmp_path / "a.fb2"
    a.write_text(_fb2(title="Первая"), encoding="utf-8")
    a_id, a_item = _process(bridge, a)
    lib_id = a_item["library_id"]
    bridge._cancel_all_lib_sync_timers(flush=True)
    again = _bridge(tmp_path, books_dir)
    res = again.finalize_all_ready()
    assert res["saved"] == 1, res
    entry = again._library.get_entry(lib_id)
    assert entry["finalized"] is True and Path(entry["output_path"]).is_file()
    assert not any(it.get("library_id") == lib_id for it in again._items_by_id.values())


def test_native_epub_draft_and_finalize_from_app_baseline(tmp_path, books_dir, bridge):
    epub = make_epub(tmp_path / "Книга.epub", ch1=CH1)
    item_id, item = _process(bridge, epub)
    assert item["pipeline_mode"] == fmt_registry.PIPELINE_NATIVE_EPUB
    assert item["finalized"] is False and not _files_under(books_dir)
    assert not list(tmp_path.glob("*_fixed.epub"))
    lib_id = item["library_id"]
    assert bridge._library.baseline_path(lib_id).is_file()
    original = epub.read_bytes()
    epub.unlink()  # исходник пользователя пропал, пока книга была черновиком
    item["editor_xml"] = item["editor_xml"].replace("Обычный абзац.", "Правка черновика.")
    bridge._mark_unsaved(item)
    res = bridge.finalize_item(item_id)
    assert res["ok"], res
    out = Path(res["path"])
    assert out.suffix == ".epub" and books_dir in out.parents
    with zipfile.ZipFile(out) as archive:
        assert "<p>Правка черновика.</p>" in archive.read("OEBPS/text/ch2.xhtml").decode("utf-8")
    assert bridge._library.get_entry(lib_id)["saved_current"] is True
    # резервная копия исходника в папке книги — тот самый исходный EPUB
    assert any(p.read_bytes() == original for p in (out.parent / "backup").glob("*.epub"))


def test_native_passport_uses_app_baseline_without_source_or_backup(tmp_path, bridge):
    bridge._settings["backup_source"] = False
    epub = make_epub(tmp_path / "book.epub", ch1=CH1)
    iid, item = _process(bridge, epub)
    epub.unlink()
    assert bridge.finalize_item(iid)["ok"]
    assert not item.get("backup_path")
    res = bridge.edit_library_book_metadata(item["library_id"], {"title": "Новый паспорт"})
    assert res["file_written"], res
    with zipfile.ZipFile(item["save_target"]) as archive:
        assert any("Новый паспорт" in archive.read(n).decode() for n in archive.namelist() if n.endswith(".opf"))


@pytest.mark.parametrize("stale_session", [False, True])
def test_reopen_after_relocation_preserves_paths_and_does_not_steal_old_slot(
    tmp_path, books_dir, bridge, stale_session
):
    # Книга 1 — «Песок», книга 2 — «Бункер». Книга 1 переезжает в «Бункер» (с коллизией),
    # затем новая книга 3 занимает освободившуюся папку «Песок». После перезапуска и
    # повторного открытия книга 1 должна остаться на своём перенесённом пути и не трогать книги 2 и 3.
    src1 = tmp_path / "one" / "book.fb2"
    src2 = tmp_path / "two" / "book.fb2"
    src3 = tmp_path / "three" / "book.fb2"
    for p, title, marker in (
        (src1, "Песок", "Первая"),
        (src2, "Бункер", "Вторая"),
        (src3, "Песок", "Третья"),
    ):
        p.parent.mkdir()
        p.write_text(_fb2(title=title).replace("Обычный", marker), encoding="utf-8")

    iid1, it1 = _process(bridge, src1)
    iid2, it2 = _process(bridge, src2)
    assert bridge.finalize_all_ready()["saved"] == 2
    old_path1 = Path(it1["save_target"])
    path2 = Path(it2["save_target"])
    eid1, eid2 = it1["library_id"], it2["library_id"]
    bridge.remove_item(iid1)

    res_move = bridge.edit_library_book_metadata(eid1, {"title": "Бункер"})
    assert res_move["ok"] and res_move["relocated"], res_move
    moved_path1 = Path(bridge._library.get_entry(eid1)["output_path"])
    assert moved_path1.is_file() and moved_path1 != old_path1 and moved_path1 != path2
    assert not old_path1.exists()

    # Книга 3 занимает освободившийся путь «Песок».
    iid3, it3 = _process(bridge, src3)
    assert bridge.finalize_item(iid3)["ok"]
    path3 = Path(it3["save_target"])
    eid3 = it3["library_id"]
    assert path3 == old_path1

    if stale_session:
        # Имитация старой сессии на диске, где stats.fixed_path ещё помнит путь до переноса.
        sess = bridge._library.load_session(eid1)
        assert sess is not None
        sess.setdefault("stats", {})["fixed_path"] = str(old_path1)
        sess["stats"]["book_dir"] = str(old_path1.parent)
        bridge._library.patch_entry(eid1, {}, session_payload=sess)

    again = _bridge(tmp_path, books_dir)
    opened = again.open_from_library(eid1)
    assert opened["ok"], opened
    rid = opened["active_id"]
    reopened = again._items_by_id[rid]
    assert Path(reopened["save_target"]) == moved_path1
    assert Path(reopened["stats"]["fixed_path"]) == moved_path1
    assert Path(reopened["stats"]["book_dir"]) == moved_path1.parent

    # Правка в ревью синхронизирует индекс библиотеки — старый путь не должен вернуться.
    edit_res = again.edit_paragraph(rid, 1, "Правка после повторного открытия.")
    assert edit_res["ok"], edit_res
    again._cancel_all_lib_sync_timers(flush=True)
    assert Path(again._library.get_entry(eid1)["output_path"]) == moved_path1
    assert again._library.exclusive_output(eid1) == moved_path1
    assert again._library.exclusive_output(eid3) == path3

    saved = again.save_item_edits(rid, None, "library")
    assert saved["ok"], saved
    assert Path(saved["path"]) == moved_path1
    assert "Правка после повторного открытия." in moved_path1.read_text(encoding="utf-8")
    assert "Вторая абзац" in path2.read_text(encoding="utf-8")
    assert "Третья абзац" in path3.read_text(encoding="utf-8")
    assert set(books_dir.rglob("*_fixed.fb2")) == {moved_path1, path2, path3}


def test_native_epub_reopen_after_relocation_and_resave(tmp_path, books_dir, bridge):
    bridge._settings["backup_source"] = False
    epub = make_epub(tmp_path / "native.epub", ch1=CH1)
    iid, item = _process(bridge, epub)
    eid = item["library_id"]
    epub.unlink()
    assert bridge.finalize_item(iid)["ok"]
    old_out = Path(item["save_target"])
    bridge.remove_item(iid)

    moved_res = bridge.edit_library_book_metadata(eid, {"title": "Переехавший EPUB", "author": "Новый Автор"})
    assert moved_res["ok"] and moved_res["relocated"] and moved_res["file_written"], moved_res
    new_out = Path(bridge._library.get_entry(eid)["output_path"])
    assert new_out.is_file() and new_out != old_out and not old_out.exists()

    again = _bridge(tmp_path, books_dir)
    opened = again.open_from_library(eid)
    assert opened["ok"], opened
    rid = opened["active_id"]
    reopened = again._items_by_id[rid]
    assert Path(reopened["save_target"]) == new_out
    assert Path(reopened["stats"]["fixed_path"]) == new_out
    assert Path(reopened["stats"]["book_dir"]) == new_out.parent

    modified = reopened["editor_xml"].replace("Обычный абзац.", "После переноса и открытия.")
    res = again.save_item_edits(rid, modified, "library")
    assert res["ok"], res
    assert Path(res["path"]) == new_out
    assert not old_out.parent.exists()
    with zipfile.ZipFile(new_out, "r") as archive:
        assert "После переноса и открытия." in archive.read("OEBPS/text/ch2.xhtml").decode("utf-8")
        assert any("Переехавший EPUB" in archive.read(n).decode("utf-8")
                   for n in archive.namelist() if n.endswith(".opf"))


def test_revert_metadata_fix_refuses_shared_output_path(tmp_path, books_dir, bridge):
    src1 = tmp_path / "a" / "book.fb2"
    src2 = tmp_path / "b" / "book.fb2"
    for p, marker in ((src1, "Первая"), (src2, "Вторая")):
        p.parent.mkdir()
        p.write_text(_fb2().replace("Обычный", marker), encoding="utf-8")
    iid1, it1 = _process(bridge, src1)
    iid2, it2 = _process(bridge, src2)
    assert bridge.finalize_all_ready()["saved"] == 2
    eid1, eid2 = it1["library_id"], it2["library_id"]
    assert bridge.edit_library_book_metadata(eid1, {"title": "Исправленная"})["file_written"]
    out1 = Path(bridge._library.get_entry(eid1)["output_path"])
    before = out1.read_bytes()
    # Имитация старого индекса, где вторая запись указывает на тот же файл.
    bridge._library.patch_entry(eid2, {"output_path": str(out1)})
    res = bridge.revert_metadata_fix(eid1)
    assert res["ok"] and res["message"]
    assert out1.read_bytes() == before


def test_frontend_contract_single_save_button():
    html = (STUDIO_DIR / "frontend" / "index.html").read_text(encoding="utf-8")
    main = (STUDIO_DIR / "frontend" / "js" / "main.js").read_text(encoding="utf-8")
    review = (STUDIO_DIR / "frontend" / "js" / "review.js").read_text(encoding="utf-8")
    api = (STUDIO_DIR / "frontend" / "js" / "api.js").read_text(encoding="utf-8")
    routes = (STUDIO_DIR / "app" / "server" / "routes.py").read_text(encoding="utf-8")
    assert "btn-save-now" not in html and "btn-save-now" not in main
    for el in ("btn-save-book", "btn-passport-chip", "btn-save-all-ready"):
        assert f'id="{el}"' in html
    for token in ("askPendingBeforeSave", "finalize_all_ready", "resolve_pending_edits", "pv.finalized",
                  "rev.saveBook", "editActiveBookPassport"):
        assert token in main
    assert "export function askPendingBeforeSave" in review
    for token in ("rev.pendingAccept", "rev.pendingReject", "rev.pendingCancel"):
        assert token in review
    for token in ("finalize_all_ready", "finalize_item", "resolve_pending_edits"):
        assert token in api
    assert "/api/library/finalize-all" in routes
    for loc in ("ru", "en"):
        text = (STUDIO_DIR / "frontend" / "js" / "locales" / f"{loc}.js").read_text(encoding="utf-8")
        for key in ("rev.saveBook", "rev.pendingAccept", "rev.pendingReject", "rev.pendingCancel",
                    "sidebar.saveAllReady", "rev.passportTitle"):
            assert f'"{key}"' in text

def test_resume_library_review_after_restart(tmp_path, books_dir, bridge):
    entries = []
    for name in ("one", "two"):
        src = tmp_path / f"{name}.fb2"
        src.write_text(_fb2(title=name), encoding="utf-8")
        iid, item = _process(bridge, src)
        entries.append(item["library_id"])
        item["edits"].extend([_pending_card("first"), _pending_card("second")])
        item.setdefault("_applied_decisions", {}).update(first="pending", second="pending")
        bridge._bump_edits_version(item)
        assert bridge.accept_edits_batch(iid, ["first"], "rejected")["ok"]
    bridge.flush_background_writes()
    again = _bridge(tmp_path, books_dir)
    assert all(again._library.get_entry(e)["pending_review_count"] == 1 for e in entries)
    resumed = again.resume_library_review(entries + ["missing"])
    assert resumed["failed"] == 1
    assert len(resumed["queue"]) == len(resumed["item_ids"]) == 2
    assert again.resume_library_review(entries)["queue"] == resumed["queue"]
    for iid in resumed["item_ids"]:
        assert [e["id"] for e in again.review_stream_edits(iid)["edits"]] == ["second"]
        assert again.accept_edits_batch(iid, ["second"], "rejected")["ok"]
    saved = again.finalize_all_ready()
    assert saved["saved"] == 2
    assert saved["preview"]["saved_current"] and not saved["preview"]["unsaved"]
    assert not again.resume_library_review(entries)["item_ids"]
    again.flush_background_writes()
