"""Согласованность удаления с таймерами, рабочими копиями и отчётом UI."""
import threading
from pathlib import Path

import pytest

from test_draft_and_finalize_lifecycle import _bridge, _process, _fb2, make_epub, CH1


@pytest.fixture
def studio(tmp_path):
    svc = _bridge(tmp_path, tmp_path / "Books")
    yield svc
    svc._cancel_all_lib_sync_timers(flush=False)


def remove(svc, eid, clear, files=True):
    return svc.clear_library(files) if clear else svc.remove_library_entry(eid, files)


@pytest.mark.parametrize("clear", [True, False])
@pytest.mark.parametrize("running", [True, False])
def test_deletion_wins_over_pending_or_running_sync(studio, tmp_path, clear, running, monkeypatch):
    iid, item = _process(studio, make_epub(tmp_path / "book.epub", ch1=CH1))
    eid = item["library_id"]
    store = studio._library
    baseline = store.baseline_path(eid)
    assert baseline.is_file()
    studio._sync_library_index_if_tracked(item)
    entered, resume = threading.Event(), threading.Event()
    sync = studio._sync_library_if_tracked

    def pause(it, **kwargs):
        entered.set()
        resume.wait(10)
        return sync(it, **kwargs)

    monkeypatch.setattr(studio, "_sync_library_if_tracked", pause)
    studio._schedule_lib_sync(item, delay=0 if running else 60)
    try:
        if running:
            assert entered.wait(5)
        result = remove(studio, eid, clear)
        assert result["ok"], result
        assert iid not in studio._lib_sync_timers
        assert not baseline.exists()
    finally:
        resume.set()
    assert studio.flush_background_writes()
    studio._flush_pending_session(eid)
    assert not store.get_entry(eid)
    assert not store.load_session(eid)
    assert not store.work_copy_path(eid).exists()
    assert not store.draft_copy_path(eid).exists()
    assert Path(item["path"]).is_file()


@pytest.mark.parametrize("clear", [True, False])
@pytest.mark.parametrize("exists", [True, False])
def test_changed_library_folder_reports_preserved_files(studio, tmp_path, clear, exists):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    iid, item = _process(studio, src)
    saved = studio.finalize_item(iid)
    assert saved["ok"]
    output = Path(saved["path"])
    before = output.read_bytes()
    other = tmp_path / "Other"
    if exists:
        other.mkdir()
    studio._settings["library_dir"] = str(other)
    result = remove(studio, item["library_id"], clear)
    assert result["ok"] and not result["deleted_files"]
    assert str(output) in result["skipped_outside"]
    assert output.read_bytes() == before


def test_failed_cleanup_reports_error_and_preserves_unindexed_data(studio, tmp_path, monkeypatch):
    _, item = _process(studio, make_epub(tmp_path / "test.epub", ch1=CH1))
    store = studio._library
    locked = store.baseline_path(item["library_id"])
    orphan = store.baseline_path("unindexed")
    orphan.write_bytes(b"recoverable")
    unlink = Path.unlink

    def deny(path, *args, **kwargs):
        if path == locked:
            raise PermissionError("locked")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", deny)
    result = studio.clear_library(True)
    assert any(str(locked) in e for e in result["errors"])
    assert locked.exists() and orphan.read_bytes() == b"recoverable"


def test_list_only_does_not_cancel_draft_sync_and_explicit_save_can_restore(studio, tmp_path):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    iid, item = _process(studio, src)
    eid = item["library_id"]
    studio._schedule_lib_sync(item, delay=60)
    assert studio.clear_library(False)["code"] == "draft_protected"
    assert iid in studio._lib_sync_timers
    assert studio.flush_background_writes()
    assert studio.finalize_item(iid)["ok"]
    assert studio.remove_library_entry(eid, False)["removed"]
    assert not studio._library.get_entry(eid)
    assert studio.save_item_edits(iid, None, "sidecar")["ok"]
    assert studio._library.get_entry(eid)


def test_fresh_edit_after_removal_is_autosaved(studio, tmp_path):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    iid, item = _process(studio, src)
    eid = item["library_id"]
    result = studio.finalize_item(iid)
    output = Path(result["path"])
    assert result["preview"]["output_modified_ms"] == int(output.stat().st_mtime * 1000)
    assert studio.remove_library_entry(eid, False)["removed"]
    xml = item["editor_xml"].replace("номер", "NEWEDIT")
    assert studio.live_edit_xml(iid, xml)["ok"]
    assert studio.flush_background_writes()
    assert "NEWEDIT" in studio._library.load_session(eid)["editor_xml"]
    assert b"NEWEDIT" not in output.read_bytes()
