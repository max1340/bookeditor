"""Корзина полки: копирование до удаления и восстановление без замены новых файлов."""
import errno
from pathlib import Path

import pytest

from test_draft_and_finalize_lifecycle import _bridge, _process, _fb2, make_epub, CH1
from app.core import durable
from app.server.routes import dispatch


@pytest.fixture
def studio(tmp_path):
    svc = _bridge(tmp_path, tmp_path / "Books")
    yield svc
    svc._cancel_all_lib_sync_timers(flush=False)


def book(svc, tmp_path, name):
    src = tmp_path / name
    if src.suffix == ".epub":
        make_epub(src, ch1=CH1)
    else:
        src.write_text(_fb2(name), encoding="utf-8")
    iid, item = _process(svc, src)
    result = svc.finalize_item(iid)
    assert result["ok"], result
    return item["library_id"], Path(result["path"])


def route(svc, token=None, action="restore"):
    method, path = ("GET", "/api/library/trash") if token is None else (
        "POST", f"/api/library/trash/{token}/{action}")
    status, data = dispatch(svc, method, path)
    assert status == 200, data
    return data


@pytest.mark.parametrize("name", ["story.fb2", "story.epub"])
@pytest.mark.parametrize("clear", [True, False])
def test_restore_after_restart(studio, tmp_path, name, clear):
    eid, output = book(studio, tmp_path, name)
    content = output.read_bytes()
    store = studio._library
    session = store.load_session(eid)
    assert session
    result = studio.clear_library() if clear else studio.remove_library_entry(eid)
    assert result["ok"] and not result["library"]
    assert not store.load_session(eid)
    assert output.read_bytes() == content
    again = _bridge(tmp_path, tmp_path / "Books")
    token = route(again)["items"][0]["token"]
    assert route(again, token)["ok"]
    assert not route(again)["items"]
    assert again._library.load_session(eid) == session
    if name.endswith(".epub"):
        assert again._library.baseline_path(eid).is_file()
    assert again.open_from_library(eid)["ok"]
    assert output.read_bytes() == content


def test_failed_snapshot_keeps_entire_shelf(studio, tmp_path, monkeypatch):
    ids = [book(studio, tmp_path, f"{n}.fb2")[0] for n in (1, 2)]
    original = durable.copy_verified
    calls = []

    def full(src, *args, **kwargs):
        calls.append(src)
        if len(calls) == 2:
            raise OSError(errno.ENOSPC, "full")
        return original(src, *args, **kwargs)

    monkeypatch.setattr(durable, "copy_verified", full)
    assert not studio.clear_library()["ok"]
    assert len(calls) == 2
    assert not route(studio)["items"]
    for eid in ids:
        assert studio._library.get_entry(eid) and studio._library.load_session(eid)


def test_conflict_and_permanent_discard_preserve_new_version(studio, tmp_path):
    eid, output = book(studio, tmp_path, "novel.fb2")
    assert studio.remove_library_entry(eid)["ok"]
    token = route(studio)["items"][0]["token"]
    studio._library.upsert_entry({"id": eid, "title": "New"}, {"editor_xml": "New"})
    assert route(studio, token)["code"] == "trash_conflict"
    assert route(studio)["items"]
    assert route(studio, token, "discard")["ok"]
    assert not route(studio)["items"]
    assert studio._library.load_session(eid)["editor_xml"] == "New"
    assert output.is_file()


def test_corruption_or_index_failure_retains_trash(studio, tmp_path, monkeypatch):
    eid, _ = book(studio, tmp_path, "story.epub")
    assert studio.remove_library_entry(eid)["ok"]
    store = studio._library
    token = route(studio)["items"][0]["token"]
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("read-only")
        patch.setattr(store, "_write_index_unlocked", fail)
        assert not route(studio, token)["ok"]
    assert not store.get_entry(eid) and not store.load_session(eid)
    (store.trash.root / token / "baseline").write_bytes(b"bad")
    assert not route(studio, token)["ok"]
    assert not store.baseline_path(eid).exists()
    assert not store.load_session(eid)
    assert route(studio)["items"]


def test_permanent_removal_bypasses_trash(studio, tmp_path):
    eid, output = book(studio, tmp_path, "gone.fb2")
    assert studio.remove_library_entry(eid, True)["ok"]
    assert not output.exists()
    assert not route(studio)["items"]
    assert not studio.library_trash("discard", "..")["ok"]
