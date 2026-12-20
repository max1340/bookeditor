"""Регрессии сохранения. Только синтетические файлы и локальная библиотека."""
from pathlib import Path

import pytest

from test_draft_and_finalize_lifecycle import _bridge, _fb2, _process, make_epub, CH1


@pytest.fixture
def studio(tmp_path):
    service = _bridge(tmp_path, tmp_path / "Books")
    yield service
    service._cancel_all_lib_sync_timers(flush=False)


def book(studio, tmp_path):
    src = tmp_path / "sample.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    return _process(studio, src)


def test_sidecar_keeps_custom_name_for_equivalent_directory(studio, tmp_path):
    iid, item = book(studio, tmp_path)
    src = Path(item["path"])
    before = src.read_bytes()
    # Две записи одного каталога, как RUNNER~1 и длинное имя профиля на Windows.
    alias = tmp_path / "nested"
    alias.mkdir()
    item["save_target"] = str(alias / ".." / "out.fb2")
    item["save_mode"] = "sidecar"
    result = studio.save_item_edits(iid, None, "sidecar")
    assert result["ok"], result
    assert (tmp_path / "out.fb2").is_file()
    assert src.read_bytes() == before


def test_sidecar_after_overwrite_preserves_original(studio, tmp_path):
    iid, item = book(studio, tmp_path)
    src = Path(item["path"])
    assert studio.finalize_item(iid, save_mode="overwrite")["ok"]
    before = src.read_bytes()
    xml = item["editor_xml"].replace("номер", "SIDECARONLY")
    result = studio.save_item_edits(iid, xml, "sidecar")
    assert result["ok"], result
    assert Path(result["path"]) == tmp_path / "sample_fixed.fb2"
    assert b"SIDECARONLY" in Path(result["path"]).read_bytes()
    assert src.read_bytes() == before


@pytest.mark.parametrize("mode", ["overwrite", "library", "sidecar"])
@pytest.mark.parametrize("same_size", [True, False])
def test_external_change_survives_resave(studio, tmp_path, mode, same_size):
    iid, item = book(studio, tmp_path)
    first = studio.finalize_item(iid, save_mode=mode)
    assert first["ok"], first
    target = Path(first["path"])
    original = target.read_bytes()
    changed = original.replace(b" 0 ", b" 8 " if same_size else b" 888 ")
    assert original != changed
    target.write_bytes(changed)
    assert studio.live_edit_xml(iid, item["editor_xml"].replace("номер", "TESTCHANGE"))["ok"]
    result = studio.finalize_item(iid, save_mode=mode)
    assert not result["ok"] and result["code"] == "output_changed", result
    assert target.read_bytes() == changed
    target.write_bytes(original)
    assert studio.finalize_item(iid, save_mode=mode)["ok"]
    assert b"TESTCHANGE" in target.read_bytes()


@pytest.mark.parametrize("clear", [True, False])
@pytest.mark.parametrize("native", [True, False])
def test_list_only_preserves_draft_after_restart(studio, tmp_path, clear, native):
    iid, item = (_process(studio, make_epub(tmp_path / "test.epub", ch1=CH1))
                 if native else book(studio, tmp_path))
    eid = item["library_id"]
    xml = item["editor_xml"].replace("Обычный", "TESTCHANGE")
    assert studio.live_edit_xml(iid, xml)["ok"]
    result = studio.clear_library(False) if clear else studio.remove_library_entry(eid, False)
    assert not result["ok"] and result["code"] == "draft_protected"
    again = _bridge(tmp_path, tmp_path / "Books")
    opened = again.open_from_library(eid)
    assert opened["ok"], opened
    assert "TESTCHANGE" in again._items_by_id[opened["active_id"]]["editor_xml"]
    assert again.finalize_item(opened["active_id"])["ok"]


def test_failed_session_is_dirty_until_retry(studio, tmp_path, monkeypatch):
    iid, item = book(studio, tmp_path)
    eid = item["library_id"]
    xml = item["editor_xml"].replace("номер", "TESTCHANGE")

    def fail(*args):
        raise OSError("simulated session failure")

    with monkeypatch.context() as patch:
        patch.setattr(studio._library, "_write_session_unlocked", fail)
        result = studio.live_edit_xml(iid, xml)
        assert not result["ok"] and result["code"] == "library_save_failed"
        assert not studio.flush_background_writes()
        assert studio._has_unsaved_changes()
        assert not studio._quiesce_writes()
        assert not studio.remove_item(iid)["ok"]
        assert not studio.clear_queue()["ok"]
        assert studio._items_by_id[iid]["editor_xml"] == xml
        assert "TESTCHANGE" not in str(studio._library.load_session(eid))
    assert studio.flush_background_writes()
    assert not studio._has_unsaved_changes()
    again = _bridge(tmp_path, tmp_path / "Books")
    opened = again.open_from_library(eid)
    assert opened["ok"], opened
    assert "TESTCHANGE" in again._items_by_id[opened["active_id"]]["editor_xml"]


def test_first_overwrite_checks_source_after_processing(studio, tmp_path):
    iid, item = book(studio, tmp_path)
    source = Path(item["path"])
    external = _fb2("EXTERNAL").encode()
    source.write_bytes(external)
    result = studio.finalize_item(iid, save_mode="overwrite")
    assert not result["ok"] and result["code"] == "output_changed"
    assert source.read_bytes() == external
