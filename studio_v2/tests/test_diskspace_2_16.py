# -*- coding: utf-8 -*-
"""Этап 16 (2.16): оценка и проверка свободного места, реальный ENOSPC, недоступные тома, отмена.

Диск не заполняется: ``shutil.disk_usage`` подменяется, а ``OSError(ENOSPC)`` вбрасывается в точки
записи. Только синтетические книги во временных папках.
"""

from __future__ import annotations

import errno
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import diskspace  # noqa: E402
from app.core import i18n  # noqa: E402
from app.core import library as lib_store  # noqa: E402
from app.core.formats import xsd as fbs  # noqa: E402
from app.core.pipeline import engine as bc  # noqa: E402
from app.server.routes import dispatch  # noqa: E402
from test_draft_and_finalize_lifecycle import (  # noqa: E402,F401
    NO_AI, _bridge, _fb2, _files_under, _process, books_dir, bridge,
)
from test_library_copy_export import make_epub, service  # noqa: E402,F401

MB = 1024 * 1024
GB = 1024 * MB


@pytest.fixture()
def disk(monkeypatch):
    """Подмена свободного места: ``disk.free`` и ``disk.error`` меняются прямо в тесте."""
    state = SimpleNamespace(free=500 * GB, error=None, calls=0)

    def usage(probe):
        state.calls += 1
        if state.error is not None:
            raise state.error
        return SimpleNamespace(total=state.free * 2, used=state.free, free=state.free)

    monkeypatch.setattr(diskspace, "_disk_usage", usage)
    return state


def _enospc(path: str | None = None) -> OSError:
    return OSError(errno.ENOSPC, "No space left on device", path)


def _leftovers(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file() and (p.suffix in (".tmp", ".part") or p.name.endswith(".gz.tmp"))]


# --- чистый модуль ---------------------------------------------------------------------


def test_is_no_space_recognises_errno_chain_and_winerror():
    assert diskspace.is_no_space(_enospc())
    try:
        try:
            raise _enospc()
        except OSError as inner:
            raise RuntimeError("wrapper") from inner
    except RuntimeError as outer:
        assert diskspace.error_kind(outer) == "no_space"
    assert not diskspace.is_no_space(PermissionError(errno.EACCES, "denied"))
    assert diskspace.error_kind(FileNotFoundError(errno.ENOENT, "missing")) == ""
    if os.name == "nt":
        assert diskspace.is_no_space(OSError(0, "disk full", None, 112))
        assert diskspace.is_no_space(OSError(0, "handle disk full", None, 39))
        assert diskspace.error_kind(OSError(0, "network name", None, 53)) == "unavailable"
        assert diskspace.error_kind(OSError(0, "network", None, 1231)) == "unavailable"


def test_format_bytes_ru_en():
    assert diskspace.format_bytes(300 * MB, "ru") == "300 МБ"
    assert diskspace.format_bytes(int(1.2 * GB), "ru") == "1,2 ГБ"
    assert diskspace.format_bytes(int(1.2 * GB), "en") == "1.2 GB"
    assert diskspace.format_bytes(0, "en") == "0 B"
    assert diskspace.format_bytes(15 * 1024, "en") == "15 KB"


def test_estimate_counts_each_path_once_and_applies_margin(tmp_path):
    plan = diskspace.SpacePlan()
    a = plan.book("a")
    a.add(tmp_path / "out.fb2", 100 * MB)
    a.add(tmp_path / "out.fb2", 100 * MB)  # тот же файл в той же книге — один раз
    b = plan.book("b")
    b.add(tmp_path / "out.fb2", 100 * MB)  # и в другой книге плана — тот же путь, не удваивается
    (_, need), = diskspace.estimate(plan).values()
    assert need == 100 * MB + 16 * MB  # запас max(10 %, 16 МБ)
    big = diskspace.SpacePlan()
    big.book("x").add(tmp_path / "big.fb2", 1000 * MB)
    (_, need_big), = diskspace.estimate(big).values()
    assert need_big == 1100 * MB  # 10 % > 16 МБ


def test_estimate_temp_files_count_only_for_concurrent_books(tmp_path):
    plan = diskspace.SpacePlan()
    for i, mb in enumerate((10, 40, 30)):
        book = plan.book(str(i))
        book.add(tmp_path / f"r{i}.fb2", mb * MB)  # готовые накапливаются
        book.add(tmp_path / f"r{i}.fb2", mb * MB, temp=True)  # .part освобождается
    one = next(iter(diskspace.estimate(plan, workers=1, margin=False).values()))[1]
    two = next(iter(diskspace.estimate(plan, workers=2, margin=False).values()))[1]
    assert one == (10 + 40 + 30 + 40) * MB
    assert two == (10 + 40 + 30 + 40 + 30) * MB


def test_estimate_splits_volumes_and_check_reports_the_short_one(tmp_path, monkeypatch, disk):
    other = tmp_path / "other"
    other.mkdir()

    def fake_volume(path):
        inside = str(path).startswith(str(other))
        return diskspace.VolumeRef(key="B" if inside else "A", label="E:" if inside else "D:", probe=str(tmp_path))

    monkeypatch.setattr(diskspace, "_volume_of", fake_volume)
    plan = diskspace.SpacePlan()
    book = plan.book("x")
    book.add(tmp_path / "result.fb2", 100 * MB)
    book.add(other / "work.fb2", 200 * MB)
    needs = {ref.label: need for ref, need in diskspace.estimate(plan).values()}
    assert set(needs) == {"D:", "E:"} and needs["E:"] > needs["D:"]

    free = {"D:": 10 * GB, "E:": 100 * MB}
    monkeypatch.setattr(diskspace, "_disk_usage", lambda probe: SimpleNamespace(free=free["E:"]))
    verdict = diskspace.check(plan)
    assert verdict.status == "not_enough" and verdict.volume in ("D:", "E:")
    assert verdict.need > verdict.free


def test_check_unavailable_volume_and_cancel(tmp_path, disk):
    plan = diskspace.SpacePlan()
    plan.book("x").add(tmp_path / "a.fb2", MB)
    disk.error = OSError(errno.ENODEV, "device gone")
    verdict = diskspace.check(plan)
    assert verdict.status == "unavailable" and verdict.unavailable_keys()
    disk.error = None
    calls = disk.calls
    cancelled = diskspace.check(plan, cancel=lambda: True)
    assert cancelled.status == "cancelled" and disk.calls == calls  # отмена: ни одного обращения к диску


def test_missing_ancestor_is_found_not_reported_unavailable(tmp_path, disk):
    plan = diskspace.SpacePlan()
    plan.book("x").add(tmp_path / "no" / "such" / "dir" / "a.fb2", MB)
    assert diskspace.check(plan).ok  # свободное место берётся у ближайшего существующего предка


def test_reservation_prevents_two_writers_from_sharing_the_same_free_space(tmp_path, disk):
    disk.free = 120 * MB
    plan = diskspace.SpacePlan()
    plan.book("a").add(tmp_path / "a.fb2", 60 * MB)
    first = diskspace.reserve(plan)
    second = diskspace.reserve(plan)  # вместе 2 × (60 + 16) МБ не помещаются
    try:
        assert first.ok and not second.ok and second.verdict.status == "not_enough"
    finally:
        first.release()
        second.release()
    third = diskspace.reserve(plan)
    assert third.ok  # после освобождения место снова доступно
    third.release()
    third.release()  # повторное освобождение безопасно


def test_reservation_is_thread_safe(tmp_path, disk):
    disk.free = 200 * MB
    plan = diskspace.SpacePlan()
    plan.book("a").add(tmp_path / "a.fb2", 60 * MB)  # на каждую запись нужно ≈ 76 МБ
    holds, barrier = [], threading.Barrier(6)

    def worker():
        barrier.wait()
        holds.append(diskspace.reserve(plan))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    try:
        assert sum(1 for h in holds if h.ok) == 2  # 200 // 76
    finally:
        [h.release() for h in holds]


def test_messages_carry_volume_need_and_free_in_both_languages(tmp_path, disk):
    verdict = diskspace.SpaceVerdict(status="not_enough", volume="D:", need=int(1.2 * GB), free=300 * MB)
    ru = diskspace.verdict_payload(verdict, "ru")
    en = diskspace.verdict_payload(verdict, "en")
    assert ru["code"] == en["code"] == "no_space" and ru["need"] == int(1.2 * GB) and ru["volume"] == "D:"
    assert "D:" in ru["message"] and "1,2 ГБ" in ru["message"] and "300 МБ" in ru["message"]
    assert "D:" in en["message"] and "1.2 GB" in en["message"] and "300 MB" in en["message"]
    gone = diskspace.verdict_payload(diskspace.SpaceVerdict(status="unavailable", volume="Z:"), "en")
    assert gone["code"] == "volume_unavailable" and "Z:" in gone["message"]
    disk.free = 7 * MB
    race = diskspace.exception_payload(_enospc(str(tmp_path / "x.fb2")), None, "en")
    assert race["code"] == "no_space" and "7 MB" in race["message"] and race["volume"]
    assert diskspace.exception_payload(ValueError("x")) is None


def test_space_keys_exist_in_both_languages():
    keys = [k for k in i18n._STRINGS["ru"] if k.startswith("space.")]
    assert keys and set(keys) == {k for k in i18n._STRINGS["en"] if k.startswith("space.")}
    for lang in ("ru", "en"):
        for key in keys:
            assert i18n.tr(key, lang) != key


# --- запись на диск: чистка и сохранность ----------------------------------------------


def test_source_backup_leaves_no_partial_copy_on_enospc(tmp_path, monkeypatch):
    import shutil

    src = tmp_path / "src.fb2"
    src.write_bytes(b"original")
    bak = tmp_path / "backup" / "src.fb2"

    def partial_copy(source, dest, **kw):
        Path(dest).write_bytes(b"orig")  # недописанная копия, затем нехватка места
        raise _enospc(str(dest))

    monkeypatch.setattr(shutil, "copy2", partial_copy)
    with pytest.raises(OSError) as err:
        lib_store.ensure_source_backup(src, bak)
    assert diskspace.is_no_space(err.value)
    assert not bak.exists() and src.read_bytes() == b"original"


def test_index_and_session_write_failure_keeps_previous_files(tmp_path, monkeypatch):
    store = lib_store.LibraryStore(tmp_path / "lib")
    store.upsert_entry({"id": "book", "title": "T", "status": "done"})
    before = store.index_path.read_bytes()
    real_replace = os.replace

    def failing_replace(src, dst, *a, **kw):
        raise _enospc(str(dst))

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(OSError):
        store.upsert_entry({"id": "book2", "title": "T2", "status": "done"})
    with pytest.raises(OSError):
        with store._lock:
            store._write_session_unlocked("book", {"editor_xml": "<x/>"})
    monkeypatch.setattr(os, "replace", real_replace)
    assert store.index_path.read_bytes() == before
    assert not _leftovers(tmp_path / "lib")
    assert [e["id"] for e in store.list_entries()] == ["book"]


def test_fb2_write_enospc_cleans_temp_and_keeps_old_book(tmp_path, monkeypatch):
    target = tmp_path / "book.fb2"
    target.write_text(_fb2("Старая"), encoding="utf-8")
    old = target.read_bytes()

    def no_space(fd):
        raise _enospc()

    monkeypatch.setattr(os, "fsync", no_space)
    result = fbs.write_fb2_file(_fb2("Новая"), target, fallback_title="x")
    assert not result.ok and result.error_kind == "no_space"
    assert target.read_bytes() == old and not _leftovers(tmp_path)


# --- движок ----------------------------------------------------------------------------


def test_engine_refuses_before_writing_when_there_is_no_room(tmp_path, books_dir, disk):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    original = src.read_bytes()
    disk.free = 4 * MB
    work_dir = tmp_path / "lib" / "work"
    stats = bc.FB2RepairEngineV2(ui_lang="en").process_file(
        src, library_dir=books_dir, work_dir=work_dir,
        checkpoint_dir=tmp_path / "ckpt", write_output=False, **NO_AI,
    )
    assert stats["status"] == "error" and stats["error_code"] == "no_space"
    assert "Not enough space" in stats["error"] and "MB" in stats["error"]
    assert src.read_bytes() == original and not _files_under(work_dir) and not _files_under(books_dir)
    disk.free = 500 * GB  # место освободили — тот же вызов проходит
    again = bc.FB2RepairEngineV2().process_file(
        src, library_dir=books_dir, work_dir=work_dir,
        checkpoint_dir=tmp_path / "ckpt", write_output=False, **NO_AI,
    )
    assert again["status"] == "done" and Path(again["work_path"]).is_file()


def test_engine_library_race_enospc_keeps_source_and_leaves_no_temp(tmp_path, disk, monkeypatch):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    original = src.read_bytes()
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(_enospc()))  # гонка: место ушло после проверки
    stats = bc.FB2RepairEngineV2().process_file(
        src, library_dir=tmp_path / "books", work_dir=tmp_path / "work", checkpoint_dir=tmp_path / "ckpt", **NO_AI,
    )
    assert stats["status"] == "error" and stats["error_code"] == "no_space"
    assert "Не хватает" not in stats["error"] and "Закончилось место" in stats["error"]
    assert src.read_bytes() == original
    assert not _leftovers(tmp_path) and not list(tmp_path.rglob("*_fixed*"))


def test_engine_backup_failure_in_library_mode_leaves_source_intact(tmp_path, disk, monkeypatch):
    import shutil

    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    original = src.read_bytes()

    def partial(source, dest, **kw):
        Path(dest).write_bytes(b"x")
        raise _enospc(str(dest))

    monkeypatch.setattr(shutil, "copy2", partial)
    stats = bc.FB2RepairEngineV2().process_file(
        src, library_dir=tmp_path / "books", work_dir=tmp_path / "work", checkpoint_dir=tmp_path / "ckpt", **NO_AI,
    )
    assert stats["status"] == "error" and stats["error_code"] == "no_space"
    assert src.read_bytes() == original and not (tmp_path / "book.fb2.bak").exists()
    assert not _files_under(tmp_path / "books")  # недописанная копия исходника убрана, итоговый файл не создан


# --- сервис ----------------------------------------------------------------------------


def test_finalize_refuses_without_room_then_succeeds_after_space_is_freed(tmp_path, books_dir, bridge, disk):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    work = bridge._item_work_path(item)
    draft_bytes = work.read_bytes()
    disk.free = 5 * MB
    res = bridge.finalize_item(item_id)
    assert not res["ok"] and res["code"] == "no_space" and res["need"] > res["free"]
    assert "Не хватает места на диске" in res["message"] and res["volume"]
    assert not _files_under(books_dir)  # в библиотеку ничего не попало
    assert item["status"] == "done" and item["_unsaved"] is True and item["finalized"] is False
    assert work.read_bytes() == draft_bytes and src.is_file()  # черновик и исходник целы
    disk.free = 500 * GB
    retry = bridge.finalize_item(item_id)
    assert retry["ok"] and Path(retry["path"]).is_file()


def test_finalize_race_enospc_keeps_draft_and_allows_retry(tmp_path, books_dir, bridge, disk, monkeypatch):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(_enospc()))
    res = bridge.finalize_item(item_id)
    assert not res["ok"] and res["code"] == "no_space" and "Закончилось место" in res["message"]
    assert item["_unsaved"] is True and item["status"] == "done"
    # итоговой книги нет; копия исходника в backup/ — целая (это не потеря, а страховка)
    assert not [p for p in _files_under(books_dir) if p.parent.name != "backup"]
    assert [p.read_bytes() for p in _files_under(books_dir)] == [src.read_bytes()]
    assert not _leftovers(books_dir)
    monkeypatch.setattr(os, "fsync", real_fsync)
    assert bridge.finalize_item(item_id)["ok"]


def test_finalize_unavailable_volume_is_reported_and_book_is_kept(tmp_path, books_dir, bridge, disk):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    disk.error = OSError(errno.ENODEV, "drive removed")
    res = bridge.finalize_item(item_id)
    assert not res["ok"] and res["code"] == "volume_unavailable" and item["_unsaved"] is True
    disk.error = None
    assert bridge.finalize_item(item_id)["ok"]


def test_finalize_all_ready_checks_the_whole_batch_before_any_write(tmp_path, books_dir, bridge, disk):
    ids = []
    for i in range(3):
        src = tmp_path / f"book{i}.fb2"
        src.write_text(_fb2(f"Книга {i}", "Автор", f"Номер{i}"), encoding="utf-8")
        ids.append(_process(bridge, src)[0])
    disk.free = 3 * MB
    res = bridge.finalize_all_ready()
    assert not res["ok"] and res["code"] == "no_space" and res["saved"] == 0 and res["results"] == []
    assert not _files_under(books_dir)
    assert all(bridge._items_by_id[i]["_unsaved"] for i in ids)
    disk.free = 500 * GB
    ok = bridge.finalize_all_ready()
    assert ok["ok"] and ok["saved"] == 3


def test_start_processing_is_refused_with_a_clear_message_when_there_is_no_room(tmp_path, books_dir, bridge, disk):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    added = bridge.add_paths([str(src)])
    disk.free = 2 * MB
    res = bridge.start_processing({"use_ai": False, "save_mode": "library"})
    assert not res["ok"] and res["code"] == "no_space" and not bridge._running
    assert "Не хватает места" in res["message"]
    assert [q["id"] for q in bridge._serialize_queue()] == [q["id"] for q in added["queue"]]
    disk.free = 500 * GB
    assert bridge.start_processing({"use_ai": False, "save_mode": "library"})["ok"]
    import time

    deadline = time.time() + 60
    while bridge._running and time.time() < deadline:
        time.sleep(0.02)
    assert not bridge._running


def test_passports_precheck_blocks_batch_without_room(tmp_path, books_dir, bridge, disk):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    out = Path(bridge.finalize_item(item_id)["path"])
    entry = bridge._library.get_entry(item["library_id"])
    assert bridge._passports_space_precheck([entry]) is None
    before = out.read_bytes()
    disk.free = 2 * MB
    blocked = bridge._passports_space_precheck([entry])
    assert blocked and blocked["code"] == "no_space" and out.read_bytes() == before
    # одиночная правка паспорта: файл не трогается, причина — в ответе
    res = bridge._apply_book_metadata_locked(
        entry["id"], {"title": "Другое название", "first_name": "Хью", "last_name": "Хауи"},
    )
    moved_to = Path(bridge._library.get_entry(entry["id"])["output_path"])  # папка может переехать, файл — нет
    assert moved_to.read_bytes() == before and not res.get("file_written")
    assert "не хватает места" in str(res.get("message") or "")


def test_add_format_and_convert_refuse_without_room_and_change_nothing(service, tmp_path, disk):
    root = Path(service._settings["library_dir"])
    source = make_epub(tmp_path / "finished.epub")
    original = source.read_bytes()
    service._library.upsert_entry(dict(id="old", title="Title", author="Author", status="done",
                                       output_path=str(source), pipeline_mode="native_epub"))
    disk.free = 3 * MB
    status, res = dispatch(service, "POST", "/api/library/old/add-format", {"format": "fb2"})
    assert status == 200 and res["code"] == "no_space" and "Не хватает места" in res["message"]
    assert [e["id"] for e in service._library.list_entries()] == ["old"]
    assert not _files_under(root) and not _files_under(service._library.work_dir)
    disk.free = 500 * GB
    first = dispatch(service, "POST", "/api/library/old/add-format", {"format": "fb2"})[1]
    assert first["ok"], first
    fb2_path = Path(first["path"])
    fb2_bytes = fb2_path.read_bytes()
    disk.free = 3 * MB
    res = service.convert_library_entry(first["entry_id"], "epub")
    assert res["code"] == "no_space" and fb2_path.read_bytes() == fb2_bytes
    assert not list(fb2_path.parent.glob("*.epub")) and not _leftovers(root)
    assert source.read_bytes() == original


def test_export_copy_to_user_path_refuses_without_room(service, tmp_path, disk):
    source = make_epub(tmp_path / "finished.epub")
    service._library.upsert_entry(dict(id="old", title="Title", author="Author", status="done", finalized=True,
                                       output_path=str(source), out_format="epub", pipeline_mode="native_epub"))
    dest = tmp_path / "out" / "copy.fb2"
    dest.parent.mkdir()
    disk.free = 3 * MB
    res = service.export_library_copy("old", "fb2", str(dest))
    assert not res["ok"] and res["code"] == "no_space" and not dest.exists() and not _leftovers(tmp_path)
    disk.free = 500 * GB
    assert service.export_library_copy("old", "fb2", str(dest))["ok"] and dest.is_file()


def test_route_turns_unexpected_enospc_into_a_readable_response(tmp_path, books_dir, bridge, monkeypatch, disk):
    def boom(*_a, **_k):
        raise _enospc(str(tmp_path / "somewhere.fb2"))

    monkeypatch.setattr(bridge, "finalize_all_ready", boom)
    status, body = dispatch(bridge, "POST", "/api/library/finalize-all", {})
    assert status == 507 and body["code"] == "no_space" and body["ok"] is False and body["message"]
    monkeypatch.setattr(bridge, "finalize_all_ready", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    status, body = dispatch(bridge, "POST", "/api/library/finalize-all", {})
    assert status == 500 and body["code"] == "internal"
