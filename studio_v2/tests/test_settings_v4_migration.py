# -*- coding: utf-8 -*-
"""Настройки v4: режимы «Рядом» / «Заменить» и ``epub_native`` удалены.

Старые настройки читаются без ошибок, старые записи библиотеки (файл рядом с книгой или на месте
исходника) не трогаются и переходят в библиотеку при следующем «Сохранить».
"""

from __future__ import annotations

import hashlib
import inspect
import json
import sys
import time
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import config  # noqa: E402
from app.core import library as lib_store  # noqa: E402
from app.core import recovery as rec  # noqa: E402
from app.core.formats import registry as fmt_registry  # noqa: E402
from app.server.state import StudioService  # noqa: E402
from test_draft_and_finalize_lifecycle import (  # noqa: E402,F401
    _bridge, _fb2, _files_under, _process, books_dir, bridge, make_epub, CH1,
)
from test_recovery_2_16 import (  # noqa: E402
    _doc, _file, _intent_files, _library_dir, _restart, _sha,
)


def _write_settings(path: Path, **raw) -> None:
    path.write_text(json.dumps({"settings_version": 3, **raw}, ensure_ascii=False), encoding="utf-8")


# ----------------------------------------------------------- 1-2. файл настроек


@pytest.mark.parametrize("save_mode", ["sidecar", "overwrite", "SIDECAR ", 123, None])
@pytest.mark.parametrize("epub_native", [False, "0", True])
def test_v3_settings_file_drops_removed_keys_and_keeps_the_rest(tmp_path, save_mode, epub_native):
    cfg = tmp_path / "settings.json"
    _write_settings(
        cfg, save_mode=save_mode, epub_native=epub_native, api_key="sk-keep-me",
        library_dir=str(tmp_path / "MyBooks"), custom_dictionary=["Велес", "Аномалкс"],
        output_format="epub", ui_lang="en",
    )
    loaded = config.SettingsStoreV2(cfg).load()
    assert "save_mode" not in loaded and "epub_native" not in loaded
    assert loaded["settings_version"] == 4 == config.CURRENT_SETTINGS_VERSION
    assert loaded["api_key"] == "sk-keep-me"
    assert loaded["library_dir"] == str(tmp_path / "MyBooks")
    assert loaded["custom_dictionary"] == ["Велес", "Аномалкс"]
    assert loaded["output_format"] == "epub" and loaded["ui_lang"] == "en"


def test_save_never_writes_removed_keys_to_disk(tmp_path):
    cfg = tmp_path / "settings.json"
    _write_settings(cfg, save_mode="overwrite", epub_native=False, timeout=200)
    store = config.SettingsStoreV2(cfg)
    store.load()
    saved = store.save({"save_mode": "overwrite", "epub_native": False})
    assert "save_mode" not in saved and "epub_native" not in saved
    on_disk = json.loads(cfg.read_text(encoding="utf-8"))
    assert "save_mode" not in on_disk and "epub_native" not in on_disk
    assert on_disk["settings_version"] == 4 and on_disk["timeout"] == 200


# ----------------------------------------------------------- 3. EPUB → EPUB всегда нативно


def _wait_idle(svc, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    while svc._running and time.time() < deadline:
        time.sleep(0.02)
    assert not svc._running


def test_old_epub_native_off_still_runs_native_and_finalizes_into_library(tmp_path, books_dir):
    import web_ui as wu

    _write_settings(
        tmp_path / "cfg.json", epub_native=False, save_mode="sidecar", output_format="epub",
        library_dir=str(books_dir), metadata_review_on_save="off",
    )
    svc = wu.WebBridge(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "lib")
    assert "epub_native" not in svc._settings and "save_mode" not in svc._settings
    epub = make_epub(tmp_path / "Книга.epub", ch1=CH1)
    before = epub.read_bytes()
    added = svc.add_paths([str(epub)])
    assert added["added"] == 1
    assert added["queue"][0]["pipeline_mode"] == fmt_registry.PIPELINE_NATIVE_EPUB
    iid = added["queue"][0]["id"]
    assert svc.start_processing({"use_ai": False, "item_id": iid})["ok"]
    _wait_idle(svc)
    item = svc._items_by_id[iid]
    assert item["status"] == "done", item.get("error_detail")
    assert not books_dir.exists() or not _files_under(books_dir)  # после обработки — только черновик
    assert not list(tmp_path.glob("*_fixed*"))
    res = svc.finalize_item(iid)
    assert res["ok"], res
    out = Path(res["path"])
    assert out.suffix == ".epub" and out.is_file()
    assert out.resolve().is_relative_to(books_dir.resolve())
    assert epub.read_bytes() == before
    assert svc._items_by_id[iid]["pipeline_mode"] == fmt_registry.PIPELINE_NATIVE_EPUB
    assert out.name in item["stage_detail"]


# ----------------------------------------------------------- 4-5. старые записи библиотеки


def _legacy_entry(bridge, item, *, mode: str, output: Path, backup: Path | None = None) -> str:
    """Превращает запись обработанной книги в «старую»: файл результата вне библиотеки."""
    eid = item["library_id"]
    fields = {"save_mode": mode, "output_path": str(output), "book_dir": str(output.parent),
              "status": "done", "finalized": True}
    if backup is not None:
        fields["backup_path"] = str(backup)
    bridge.flush_background_writes()
    bridge._library.patch_entry(eid, {**fields, "file_saved": True, "saved_current": True, "unsaved": False})
    assert bridge._library.get_entry(eid)["source_path"] == item["path"]
    return eid


@pytest.mark.parametrize("mode", ["overwrite", "sidecar", "library"])
@pytest.mark.parametrize("native", [False, True])
def test_passport_never_writes_legacy_file(tmp_path, books_dir, bridge, mode, native):
    src = tmp_path / "sample.fb2"
    if native:
        src = make_epub(tmp_path / "sample.epub", ch1=CH1)
    else:
        src.write_text(_fb2(), encoding="utf-8")
    iid, item = _process(bridge, src)
    saved = bridge.finalize_item(iid)
    assert saved["ok"], saved
    old = src.with_stem("sample_fixed") if mode == "sidecar" else src
    if not native or old != src:
        old.write_bytes(Path(saved["path"]).read_bytes())
    bak = Path(str(src) + ".bak")
    bak.write_bytes(b"existing backup")
    eid = _legacy_entry(bridge, item, mode=mode, output=old, backup=bak)
    before = {p: p.read_bytes() for p in (src, old, bak)}
    again = _bridge(tmp_path, books_dir)
    result = again.edit_library_book_metadata(eid, {"title": "Новый паспорт", "author": "Иван Петров"})
    assert result["ok"] and not result["file_written"], result
    assert again._library.get_entry(eid)["unsaved"]
    assert all(p.read_bytes() == data for p, data in before.items())
    rid = again.open_from_library(eid)["active_id"]
    assert "Новый паспорт" in again._items_by_id[rid]["editor_xml"]
    res = again.finalize_item(rid)
    assert res["ok"], res
    assert Path(res["path"]).is_relative_to(books_dir)
    assert all(p.read_bytes() == data for p, data in before.items())


@pytest.mark.parametrize("mode", ["sidecar", "library"])
def test_sidecar_in_library_survives_draft_sync(tmp_path, books_dir, bridge, mode):
    src = books_dir / "Хью Хауи" / "Песок" / "sample.fb2"
    src.parent.mkdir(parents=True)
    src.write_text(_fb2(), encoding="utf-8")
    _, item = _process(bridge, src)
    old = src.with_stem("sample_fixed")
    before = src.read_bytes()
    old.write_bytes(before)
    eid = _legacy_entry(bridge, item, mode=mode, output=old)
    again = _bridge(tmp_path, books_dir)
    rid = again.open_from_library(eid)["active_id"]
    xml = again._items_by_id[rid]["editor_xml"].replace("номер", "ПРАВКА")
    assert again.live_edit_xml(rid, xml)["ok"]
    again.flush_background_writes()
    entry = again._library.get_entry(eid)
    assert entry["save_mode"] == mode and entry["unsaved"]
    res = again.finalize_item(rid)
    assert res["ok"] and Path(res["path"]) != old
    assert again._library.get_entry(eid)["save_mode"] == "library"
    assert old.read_bytes() == src.read_bytes() == before


def test_legacy_sidecar_survives_conversion_and_passport_revert(tmp_path, books_dir, bridge):
    src = tmp_path / "sample.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    iid, item = _process(bridge, src)
    saved = bridge.finalize_item(iid)
    assert saved["ok"]
    eid = item["library_id"]
    assert bridge.edit_library_book_metadata(eid, {"title": "Правка"})["file_written"]
    old = src.with_stem("sample_fixed")
    before = Path(bridge._library.get_entry(eid)["output_path"]).read_bytes()
    old.write_bytes(before)
    _legacy_entry(bridge, item, mode="sidecar", output=old)
    other = _bridge(tmp_path, books_dir)
    assert other.revert_metadata_fix(eid)["ok"]
    assert old.read_bytes() == before
    other._library.patch_entry(eid, {"unsaved": False})
    assert other.convert_library_entry(eid, "epub")["ok"]
    assert old.read_bytes() == before


def test_old_sidecar_entry_is_saved_into_library_and_old_files_stay(tmp_path, books_dir, bridge):
    src = tmp_path / "sample.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    iid, item = _process(bridge, src)
    old_fixed = tmp_path / "sample_fixed.fb2"
    old_fixed.write_text(_fb2("Старый результат"), encoding="utf-8")
    eid = _legacy_entry(bridge, item, mode="sidecar", output=old_fixed)
    src_before, fixed_before = src.read_bytes(), old_fixed.read_bytes()
    bridge._cancel_all_lib_sync_timers(flush=True)

    again = _bridge(tmp_path, books_dir)
    opened = again.open_from_library(eid)
    assert opened["ok"], opened
    rid = opened["active_id"]
    xml = again._items_by_id[rid]["editor_xml"].replace("номер", "ПРАВКА")
    assert again.live_edit_xml(rid, xml)["ok"]
    res = again.finalize_item(rid)
    assert res["ok"], res
    out = Path(res["path"])
    assert out.resolve().is_relative_to(books_dir.resolve())
    assert "ПРАВКА" in out.read_text(encoding="utf-8")
    assert src.read_bytes() == src_before and old_fixed.read_bytes() == fixed_before
    entry = again._library.get_entry(eid)
    assert entry["save_mode"] == "library"
    assert Path(entry["output_path"]) == out


def test_old_overwrite_entry_keeps_source_and_bak(tmp_path, books_dir, bridge):
    src = tmp_path / "sample.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    iid, item = _process(bridge, src)
    bak = Path(str(src) + ".bak")
    bak.write_bytes(b"OLD BACKUP OF THE ORIGINAL")
    eid = _legacy_entry(bridge, item, mode="overwrite", output=src, backup=bak)
    src_before, bak_before = src.read_bytes(), bak.read_bytes()
    bridge._cancel_all_lib_sync_timers(flush=True)

    again = _bridge(tmp_path, books_dir)
    opened = again.open_from_library(eid)
    assert opened["ok"], opened
    rid = opened["active_id"]
    assert again.live_edit_xml(rid, again._items_by_id[rid]["editor_xml"].replace("номер", "ПРАВКА"))["ok"]
    res = again.finalize_item(rid)
    assert res["ok"], res
    out = Path(res["path"])
    assert out != src and out.resolve().is_relative_to(books_dir.resolve())
    assert src.read_bytes() == src_before and bak.read_bytes() == bak_before
    assert again._library.get_entry(eid)["save_mode"] == "library"


def test_old_overwrite_native_epub_entry_keeps_source_and_bak(tmp_path, books_dir, bridge):
    epub = make_epub(tmp_path / "Книга.epub", ch1=CH1)
    iid, item = _process(bridge, epub)
    bak = Path(str(epub) + ".bak")
    bak.write_bytes(b"OLD BACKUP OF THE ORIGINAL EPUB")
    eid = _legacy_entry(bridge, item, mode="overwrite", output=epub, backup=bak)
    src_before, bak_before = epub.read_bytes(), bak.read_bytes()
    bridge._cancel_all_lib_sync_timers(flush=True)

    again = _bridge(tmp_path, books_dir)
    opened = again.open_from_library(eid)
    assert opened["ok"], opened
    res = again.finalize_item(opened["active_id"])
    assert res["ok"], res
    out = Path(res["path"])
    assert out != epub and out.suffix == ".epub" and out.resolve().is_relative_to(books_dir.resolve())
    assert epub.read_bytes() == src_before and bak.read_bytes() == bak_before


# ----------------------------------------------------------- 6. «Удалить навсегда»


@pytest.mark.parametrize("clear", [True, False])
def test_delete_forever_of_old_sidecar_entry_removes_only_generated_files(tmp_path, clear):
    store = lib_store.LibraryStore(tmp_path / "data")
    root = tmp_path / "library"
    folder = root / "incoming"
    folder.mkdir(parents=True)
    source, other = folder / "a.fb2", folder / "b.fb2"
    output = folder / "a_fixed.fb2"
    for p, data in ((source, b"source"), (other, b"other"), (output, b"fixed")):
        p.write_bytes(data)
    store.upsert_entry({"id": "a", "source_path": str(source), "book_dir": str(folder),
                        "output_path": str(output), "save_mode": "sidecar"})
    if clear:
        result = store.clear_library(delete_files=True, library_dir=root)
    else:
        result = store.delete_entry("a", delete_files=True, library_dir=root)
    assert result["deleted_files"] == [str(output)]
    assert not output.exists()
    assert source.read_bytes() == b"source" and other.read_bytes() == b"other"


# ----------------------------------------------------------- 7. восстановление «рядом»


def test_classify_finalize_with_target_outside_library_works_as_before(tmp_path):
    out = tmp_path / "next_to_book_fixed.fb2"  # путь «рядом»: вне библиотеки
    old, new = b"old", b"new"
    files = [_file(out, "output", _sha(old), _sha(new))]
    out.write_bytes(old)
    assert rec.classify(_doc(files=files)).kind == "roll_back"
    out.write_bytes(new)
    assert rec.classify(_doc(files=files)).kind == "roll_forward"
    out.write_bytes(b"changed by someone")
    verdict = rec.classify(_doc(files=files))
    assert verdict.kind == "conflict" and verdict.reason == "changed_externally"


def test_unfinished_old_sidecar_intent_is_rolled_back_on_restart(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    iid, item = _process(bridge, src)
    lid = item["library_id"]
    out = tmp_path / "book_fixed.fb2"  # старое намерение «Рядом»: цель рядом с исходником
    bridge._recovery.begin("finalize", lid, args={"output_path": str(out), "targets": [[str(out), "output"]]})
    leftover = tmp_path / ".studio-killed.part"
    leftover.write_bytes(b"partial")
    src_before = src.read_bytes()

    b2 = _restart(tmp_path, books_dir)
    entry = b2._library.get_entry(lid)
    assert entry["finalized"] is False and entry["is_draft"] is True  # черновик цел
    assert not out.exists() and not leftover.exists()
    assert src.read_bytes() == src_before
    assert _intent_files(_library_dir(tmp_path)) == []


# ----------------------------------------------------------- 8. сигнатуры


def test_old_save_mode_arguments_are_rejected(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    iid, _item = _process(bridge, src)
    with pytest.raises(TypeError):
        bridge.save_item_edits(iid, None, "sidecar")
    with pytest.raises(TypeError):
        bridge.finalize_item(iid, save_mode="x")
    with pytest.raises(TypeError):
        bridge.finalize_all_ready("library")
    assert "save_mode" not in inspect.signature(StudioService.finalize_item).parameters
    assert "save_mode" not in inspect.signature(StudioService.save_item_edits).parameters
