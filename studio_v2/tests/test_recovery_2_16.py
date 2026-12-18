# -*- coding: utf-8 -*-
"""Этап 18 (2.16): аварийное восстановление — журнал намерений, классификация, повтор после обрыва.

Только синтетические книги во временных профилях. «Обрыв» воспроизводится двумя способами:
состояние диска собирается руками (как его оставил бы убитый процесс) либо точка обрыва
``durable.crash_point`` поднимает ``BaseException`` — и затем создаётся новый сервис на том же
профиле, как при повторном запуске приложения.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
import threading
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
TESTS_DIR = Path(__file__).resolve().parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import durable  # noqa: E402
from app.core import integrity  # noqa: E402
from app.core import library as lib_store  # noqa: E402
from app.core import recovery as rec  # noqa: E402
from app.server.state import StudioService  # noqa: E402
from test_draft_and_finalize_lifecycle import (  # noqa: E402,F401
    _bridge, _fb2, _files_under, _process, books_dir, bridge,
)


class SimulatedCrash(BaseException):
    """Не ``Exception``: обычные обработчики ошибок её не гасят, как и настоящий обрыв."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _arm(monkeypatch, name: str) -> None:
    def die():
        raise SimulatedCrash(name)

    monkeypatch.setattr(durable, "_die", die)
    monkeypatch.setattr(durable, "_crash_name", name)


def _disarm(monkeypatch) -> None:
    monkeypatch.setattr(durable, "_crash_name", "")


def _intent_files(lib_dir: Path) -> list[Path]:
    d = lib_dir / "recovery"
    return sorted(d.glob("op-*.json")) if d.is_dir() else []


def _restart(tmp_path, books_dir):
    """Повторный запуск приложения на том же профиле: восстановление идёт в фоне при создании сервиса."""
    b = _bridge(tmp_path, books_dir)
    assert b.wait_recovery(30), "восстановление не завершилось"
    return b


def _file(path, role, before, after, size=0) -> dict:
    return {"role": role, "path": str(path), "before_sha": before, "after_sha": after, "size": size}


def _doc(op="finalize", **kw) -> dict:
    d = {"version": 1, "op": op, "op_id": "t1", "entry_id": "e1", "state": "planned", "attempts": 0,
         "files": [], "moves": [], "args": {}}
    d.update(kw)
    return d


# ------------------------------------------------------------------ durable


def test_durable_write_bytes_is_atomic_and_keeps_old_file_on_failure(tmp_path, monkeypatch):
    target = tmp_path / "a.bin"
    target.write_bytes(b"old")
    assert durable.write_bytes(target, b"new") == _sha(b"new")
    assert target.read_bytes() == b"new"

    def no_space(fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", no_space)
    with pytest.raises(OSError):
        durable.write_bytes(target, b"newer")
    monkeypatch.undo()
    assert target.read_bytes() == b"new"
    assert not [p for p in tmp_path.iterdir() if p.suffix in (".part", ".tmp")]


def test_durable_copy_verified_leaves_no_partial_target(tmp_path, monkeypatch):
    import shutil

    src = tmp_path / "src.bin"
    src.write_bytes(b"x" * 1000)
    dst = tmp_path / "dir" / "dst.bin"
    assert durable.copy_verified(src, dst, _sha(b"x" * 1000)) == _sha(b"x" * 1000)
    assert dst.read_bytes() == src.read_bytes()

    dst2 = tmp_path / "dst2.bin"
    with pytest.raises(OSError):
        durable.copy_verified(src, dst2, "0" * 64)  # хеш источника не тот
    assert not dst2.exists() and not [p for p in tmp_path.rglob("*.part")]

    def partial(source, dest, **kw):
        Path(dest).write_bytes(b"x")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shutil, "copy2", partial)
    with pytest.raises(OSError):
        durable.copy_verified(src, dst2)
    assert not dst2.exists() and not [p for p in tmp_path.rglob("*.part")]


def test_crash_point_is_noop_without_both_env_vars(monkeypatch):
    fired = []
    monkeypatch.setattr(durable, "_die", lambda: fired.append(1))
    monkeypatch.setattr(durable, "_crash_name", durable._UNSET)
    monkeypatch.delenv("FB2RS_TEST_PROFILE", raising=False)
    monkeypatch.setenv("FB2RS_CRASH_POINT", "finalize.after_replace")
    durable.crash_point("finalize.after_replace")
    assert fired == []  # без профиля — ничего

    monkeypatch.setattr(durable, "_crash_name", durable._UNSET)
    monkeypatch.setenv("FB2RS_TEST_PROFILE", "x")
    durable.crash_point("finalize.before_replace")
    assert fired == []  # другая точка
    durable.crash_point("finalize.after_replace")
    assert fired == [1]


# ------------------------------------------------------------------ журнал


def test_journal_begin_pending_done_and_bad_files(tmp_path):
    j = rec.RecoveryJournal(tmp_path)
    it = j.begin("finalize", "e1", args={"x": 1})
    assert it.state == "planned" and it.path.is_file() and it.path.name.startswith("op-")
    it.record_file(tmp_path / "f.fb2", "", "abc", 3, "output")
    it.applied()
    (tmp_path / "recovery" / "op-20200101T000000-bad.json").write_text("{broken", encoding="utf-8")
    pending = j.pending()
    assert [p.op_id for p in pending] == [it.op_id]
    assert pending[0].state == "applied" and pending[0].files[0]["after_sha"] == "abc"
    assert (tmp_path / "recovery" / "bad" / "op-20200101T000000-bad.json").is_file()  # не удалён, а убран
    it.done()
    it.done()  # повтор безопасен
    assert j.pending() == []


def test_journal_lock_is_exclusive_between_instances(tmp_path):
    a, b = rec.RecoveryJournal(tmp_path), rec.RecoveryJournal(tmp_path)
    assert a.acquire() and a.acquire()
    assert b.acquire() is False  # другой экземпляр: журнал только читаем
    a.release()
    assert b.acquire() is True
    b.release()


# ------------------------------------------------------------------ классификация


def test_classify_finalize_before_and_after_replace_and_external_change(tmp_path):
    out = tmp_path / "b.fb2"
    old, new = b"old", b"new"
    assert rec.classify(_doc()).kind == "roll_back"  # F1: заменить ещё ничего не успели

    out.write_bytes(old)
    files = [_file(out, "output", _sha(old), _sha(new))]
    assert rec.classify(_doc(files=files)).kind == "roll_back"  # намерение записано, файл прежний
    out.write_bytes(new)
    assert rec.classify(_doc(files=files)).kind == "roll_forward"  # F2: файл заменён, индекс прежний
    out.write_bytes(b"changed by someone")
    v = rec.classify(_doc(files=files))
    assert v.kind == "conflict" and v.reason == "changed_externally"  # чужое изменение — не повод восстанавливать
    out.unlink()
    assert rec.classify(_doc(files=files)).kind == "defer"  # исчез: ничего не доказано хешем

    fresh = [_file(out, "output", "", _sha(new))]  # новый файл (раньше не было)
    assert rec.classify(_doc(files=fresh)).kind == "roll_back"
    out.write_bytes(new)
    assert rec.classify(_doc(files=fresh)).kind == "roll_forward"
    out.write_bytes(b"someone else's file with this name")
    assert rec.classify(_doc(files=fresh)).kind == "conflict"


def test_classify_unavailable_path_defers_and_unknown_state_never_changes_anything(tmp_path):
    out = tmp_path / "b.fb2"
    out.write_bytes(b"new")

    class Down(rec.DiskProbe):
        def available(self, path):
            return False

    files = [_file(out, "output", _sha(b"old"), _sha(b"new"))]
    assert rec.classify(_doc(files=files), Down()).kind == "defer"
    assert rec.classify(_doc(files=files, version=99)).kind == "defer"
    assert rec.classify(_doc(files=files, state="done")).kind == "done"
    assert rec.classify(_doc(files=files, state="conflict")).kind == "conflict"
    assert rec.classify(_doc(files=files, attempts=rec.MAX_ATTEMPTS)).kind == "conflict"
    # integrity вызывает classify с обычным словарём и своим read-only probe
    assert str(rec.classify(_doc(files=files), integrity.ReadOnlyProbe())) == "roll_forward"


def test_classify_mixed_roles_native_and_derived_output(tmp_path):
    out, work, draft = tmp_path / "b.epub", tmp_path / "w.fb2", tmp_path / "w.draft.fb2"
    out.write_bytes(b"o1")
    draft.write_bytes(b"d1")
    n1 = [_file(draft, "draft", "", _sha(b"d1"))]
    assert rec.classify(_doc(files=n1)).kind == "roll_back"  # N1: EPUB не заменён — черновик остаётся черновиком
    n1b = n1 + [_file(out, "output", _sha(b"o1"), _sha(b"o2"))]
    assert rec.classify(_doc(files=n1b)).kind == "roll_back"
    out.write_bytes(b"o2")
    assert rec.classify(_doc(files=n1b)).kind == "roll_forward"  # N2: EPUB заменён, черновик ещё не перенесён

    work.write_bytes(b"w1")
    f3 = [_file(work, "work", _sha(b"w0"), _sha(b"w1"))]
    assert rec.classify(_doc(files=f3)).kind == "roll_back"
    assert rec.classify(_doc(files=f3, args={"derive_output": True})).kind == "roll_forward"  # F3: пересобрать из work


def test_classify_relocate_states(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    moves = [{"src": str(old), "dst": str(new)}]
    old.mkdir()
    assert rec.classify(_doc("relocate", moves=moves)).kind == "roll_back"
    old.rename(new)
    assert rec.classify(_doc("relocate", moves=moves)).kind == "roll_forward"
    old.mkdir()
    assert rec.classify(_doc("relocate", moves=moves)).kind == "conflict"  # R3: каталог в обоих местах
    old.rmdir()

    a_src, a_dst, b_src, b_dst = (tmp_path / n for n in ("a1", "a2", "b1", "b2"))
    a_dst.write_bytes(b"a")
    b_src.write_bytes(b"b")
    pairs = [{"src": str(a_src), "dst": str(a_dst)}, {"src": str(b_src), "dst": str(b_dst)}]
    assert rec.classify(_doc("relocate", moves=pairs)).kind == "roll_forward"  # R2: довести недостающее
    assert rec.classify(_doc("relocate", moves=[])).kind == "roll_back"


def test_classify_add_format_and_author_merge(tmp_path):
    out = tmp_path / "copy.epub"
    files = [_file(out, "output", "", _sha(b"e"))]
    args = {"new_id": "lib_x"}

    class Known(rec.DiskProbe):
        def entry_exists(self, entry_id):
            return True

    assert rec.classify(_doc("add_format", files=files, args=args), Known()).kind == "done"
    assert rec.classify(_doc("add_format", files=files, args=args)).kind == "roll_back"  # V1: файл не готов
    out.write_bytes(b"e")
    assert rec.classify(_doc("add_format", files=files, args=args)).kind == "roll_forward"  # V2
    assert rec.classify(_doc("author_merge")).kind == "roll_forward"


# ------------------------------------------------------------------ индекс библиотеки


def test_damaged_index_is_restored_from_prev_and_corrupt_copy_is_kept(tmp_path):
    store = lib_store.LibraryStore(tmp_path / "lib")
    store.upsert_entry({"id": "a", "title": "A", "status": "done"})
    store.upsert_entry({"id": "b", "title": "B", "status": "done"})
    store._prev_written_at = None  # не ждать десять минут: следующий индекс снова сохранит .prev
    store.upsert_entry({"id": "c", "title": "C", "status": "done"})
    assert store.index_prev_path.is_file()
    store.index_path.write_text("{broken", encoding="utf-8")

    ids = {e["id"] for e in store.list_entries()}
    assert ids == {"a", "b"}  # из .prev; остальные записи не пропали «до пустого списка»
    assert [p.read_text(encoding="utf-8") for p in store.data_dir.glob("library.corrupt-*.json")] == ["{broken"]
    store.upsert_entry({"id": "d", "title": "D", "status": "done"})
    assert {e["id"] for e in store.list_entries()} == {"a", "b", "d"}
    assert len(list(store.data_dir.glob("library.corrupt-*.json"))) == 1  # карантин не плодится при каждом чтении


def test_damaged_index_without_prev_is_rebuilt_from_sessions_and_work_copies(tmp_path):
    store = lib_store.LibraryStore(tmp_path / "lib")
    with store._lock:
        store._write_session_unlocked("s1", {"editor_xml": "<x/>", "stats": {"book_title": "Из сессии", "book_author": "Автор"}})
    store.work_dir.mkdir(parents=True)
    store.work_copy_path("w1").write_text("<FictionBook/>", encoding="utf-8")
    store.index_path.write_text("не json", encoding="utf-8")

    by_id = {e["id"]: e for e in store.list_entries()}
    assert set(by_id) == {"s1", "w1"}
    assert by_id["s1"]["title"] == "Из сессии" and by_id["s1"]["unsaved"] is True  # «нужно проверить»
    assert by_id["s1"]["recovered_from"] == "session" and by_id["w1"]["recovered_from"] == "work"
    assert store.work_copy_path("w1").is_file()  # файлы книг не тронуты


def test_write_is_refused_while_index_is_damaged_and_not_restored(tmp_path, monkeypatch):
    store = lib_store.LibraryStore(tmp_path / "lib")
    store.upsert_entry({"id": "a", "title": "A", "status": "done"})
    store.index_path.write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(store, "_quarantine_corrupt_index", lambda exc: None)  # копию сделать не удалось
    store.list_entries()
    with pytest.raises(lib_store.IndexDamagedError):
        store.upsert_entry({"id": "b", "title": "B", "status": "done"})
    assert store.index_path.read_text(encoding="utf-8") == "{broken"  # повреждённый индекс не затёрт


def test_index_and_session_writes_are_fsynced_and_use_part_files(tmp_path, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    store = lib_store.LibraryStore(tmp_path / "lib")
    store.upsert_entry({"id": "a", "title": "A", "status": "done"}, session_payload={"editor_xml": "<x/>"})
    assert len(synced) >= 2  # индекс и сессия
    assert not [p for p in (tmp_path / "lib").rglob("*") if p.suffix in (".tmp", ".part")]
    with gzip.open(store.sessions_dir / "a.json.gz", "rb") as gz:
        assert json.loads(gz.read().decode("utf-8"))["editor_xml"] == "<x/>"


def test_output_fingerprint_survives_resave_only_while_file_is_unchanged(tmp_path):
    store = lib_store.LibraryStore(tmp_path / "lib")
    out = tmp_path / "book.fb2"
    out.write_bytes(b"12345")
    store.upsert_entry({"id": "a", "title": "A", "output_path": str(out), "output_sha256": _sha(b"12345"),
                        "output_size": 5, "status": "done"})
    store.upsert_entry({"id": "a", "title": "A2", "output_path": str(out), "status": "done"})
    assert store.get_entry("a")["output_sha256"] == _sha(b"12345")  # файл прежний — хеш сохранён
    out.write_bytes(b"1234567")  # файл переписан неосведомлённым писателем
    store.upsert_entry({"id": "a", "title": "A3", "output_path": str(out), "status": "done"})
    assert not store.get_entry("a").get("output_sha256")  # устаревший хеш не даёт ложных тревог


# ------------------------------------------------------------------ сервис: финализация


def _library_dir(tmp_path) -> Path:
    return tmp_path / "lib"


def _finalize_with_crash(tmp_path, books_dir, bridge, monkeypatch, point):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    _arm(monkeypatch, point)
    with pytest.raises(SimulatedCrash):
        bridge.finalize_item(item_id)
    _disarm(monkeypatch)
    return item["library_id"]


def _crashed_output(tmp_path) -> Path:
    """Готовый файл, который собирались записать: путь лежит в намерении, оставленном «убитым» процессом."""
    files = _intent_files(_library_dir(tmp_path))
    assert len(files) == 1
    return Path(json.loads(files[0].read_text(encoding="utf-8"))["args"]["output_path"])


def test_crash_after_replace_before_index_is_rolled_forward_once(tmp_path, books_dir, bridge, monkeypatch):
    lid = _finalize_with_crash(tmp_path, books_dir, bridge, monkeypatch, "finalize.after_replace")
    out = _crashed_output(tmp_path)
    assert bridge._library.get_entry(lid)["finalized"] is False  # индекс ещё прежний, а файл книги уже записан
    assert out.is_file()
    content = out.read_bytes()

    b2 = _restart(tmp_path, books_dir)
    entry = b2._library.get_entry(lid)
    assert entry["finalized"] is True and entry["output_exists"] is True and not entry.get("unsaved")
    assert entry["output_sha256"] == _sha(content) and Path(entry["output_path"]).read_bytes() == content
    assert _intent_files(_library_dir(tmp_path)) == []

    # повторный запуск ничего не повторяет и не меняет
    b3 = _restart(tmp_path, books_dir)
    assert b3._library.get_entry(lid)["updated_at"] == entry["updated_at"]
    assert out.read_bytes() == content


def test_crash_before_replace_rolls_back_and_removes_leftover_part(tmp_path, books_dir, bridge, monkeypatch):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    lid = item["library_id"]
    _arm(monkeypatch, "finalize.before_replace")
    with pytest.raises(SimulatedCrash):
        bridge.finalize_item(item_id)
    _disarm(monkeypatch)
    # заменить ничего не успели: намерению нечего восстанавливать, книга осталась черновиком
    assert _intent_files(_library_dir(tmp_path)) == []
    entry = bridge._library.get_entry(lid)
    assert entry["finalized"] is False and entry["is_draft"] is True

    # то же, как его оставил бы по-настоящему убитый процесс: намерение и недописанный .part на месте
    out_dir = books_dir / "Хью Хауи" / "Песок"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "Песок_fixed.fb2"
    bridge._recovery.begin("finalize", lid, args={"output_path": str(out), "targets": [[str(out), "output"]]})
    leftover = out_dir / ".studio-killed.part"
    leftover.write_bytes(b"partial")

    b2 = _restart(tmp_path, books_dir)
    entry = b2._library.get_entry(lid)
    assert entry["finalized"] is False and entry["is_draft"] is True  # черновик цел, «Не сохранено»
    assert not leftover.exists() and not out.exists()
    assert _intent_files(_library_dir(tmp_path)) == []
    assert entry["missing_files"] is False  # рабочая копия черновика на месте


def test_external_change_after_crash_is_a_conflict_with_explicit_choice(tmp_path, books_dir, bridge, monkeypatch):
    lid = _finalize_with_crash(tmp_path, books_dir, bridge, monkeypatch, "finalize.after_replace")
    out = _crashed_output(tmp_path)
    out.write_bytes(out.read_bytes() + "\n<!-- правка другой программы -->".encode("utf-8"))
    edited = out.read_bytes()

    b2 = _restart(tmp_path, books_dir)
    assert out.read_bytes() == edited  # чужое изменение не затёрто
    conflicts = b2.recovery_conflicts()["conflicts"]
    assert len(conflicts) == 1 and conflicts[0]["entry_id"] == lid
    variants = [Path(v) for v in conflicts[0]["variants"]]
    assert variants and variants[0].read_bytes() == edited  # вариант сохранён до выбора
    assert b2.recovery_status()["conflicts"] == 1
    assert b2._library.get_entry(lid)["finalized"] is False  # индекс не тронут до решения

    # повторный запуск не плодит конфликты и снова ничего не пишет
    b3 = _restart(tmp_path, books_dir)
    assert len(b3.recovery_conflicts()["conflicts"]) == 1 and out.read_bytes() == edited

    res = b3.recovery_resolve(conflicts[0]["op_id"], "keep_disk")
    assert res["ok"] and res["conflicts"] == []
    assert out.read_bytes() == edited
    entry = b3._library.get_entry(lid)
    assert entry["unsaved"] is True and entry["output_sha256"] == _sha(edited)  # правки остались ждать сохранения
    assert _intent_files(_library_dir(tmp_path)) == []
    assert not any(v.exists() for v in variants)
    again = b3.recovery_resolve(conflicts[0]["op_id"], "keep_disk")  # повтор с тем же выбором идемпотентен
    assert again["ok"] and again.get("already")
    assert b3.recovery_resolve("nope", "bad")["ok"] is False


def test_use_saved_choice_keeps_disk_copy_as_variant(tmp_path, books_dir, bridge, monkeypatch):
    lid = _finalize_with_crash(tmp_path, books_dir, bridge, monkeypatch, "finalize.after_replace")
    out = _crashed_output(tmp_path)
    out.write_bytes(out.read_bytes() + "\n<!-- чужая правка -->".encode("utf-8"))
    edited = out.read_bytes()
    b2 = _restart(tmp_path, books_dir)
    c = b2.recovery_conflicts()["conflicts"][0]
    assert b2.recovery_resolve(c["op_id"], "use_saved")["ok"]
    assert b2._library.get_entry(lid)["unsaved"] is True
    kept = list((_library_dir(tmp_path) / "recovery" / "variants" / c["op_id"]).glob("output.*"))
    assert len(kept) == 1 and kept[0].read_bytes() == edited  # файл с диска остаётся копией до следующего «Сохранить»


# ------------------------------------------------------------------ сервис: паспорт и перенос


PASSPORT = {"title": "Новое название", "first_name": "Хью", "last_name": "Хауи", "exact": True,
            "author_parts": ("Хью", "", "Хауи"), "method": "manual"}


def _finalized(tmp_path, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    out = Path(bridge.finalize_item(item_id)["path"])
    return item["library_id"], out


def test_passport_crash_after_file_write_is_completed_on_restart(tmp_path, books_dir, bridge, monkeypatch):
    lid, out = _finalized(tmp_path, bridge)
    _arm(monkeypatch, "passport.after_file")
    with pytest.raises(SimulatedCrash):
        with bridge._book_save_lock:
            bridge._apply_book_metadata_locked(lid, dict(PASSPORT))
    _disarm(monkeypatch)
    assert "Новое название" in out.read_text(encoding="utf-8")  # файл уже с новым паспортом
    assert bridge._library.get_entry(lid)["title"] != "Новое название"  # индекс ещё прежний
    assert len(_intent_files(_library_dir(tmp_path))) == 1

    b2 = _restart(tmp_path, books_dir)
    entry = b2._library.get_entry(lid)
    assert entry["title"] == "Новое название" and entry["output_exists"] is True
    assert Path(entry["output_path"]).parent.name == "Новое название"  # папка книги следует паспорту
    assert "Новое название" in Path(entry["output_path"]).read_text(encoding="utf-8")
    assert _intent_files(_library_dir(tmp_path)) == []
    b3 = _restart(tmp_path, books_dir)
    assert b3._library.get_entry(lid)["output_path"] == entry["output_path"]


def test_crash_after_folder_move_before_index_updates_paths(tmp_path, books_dir, bridge, monkeypatch):
    lid, out = _finalized(tmp_path, bridge)
    old_dir = out.parent
    _arm(monkeypatch, "relocate.after_move")
    with pytest.raises(SimulatedCrash):
        with bridge._book_save_lock:
            bridge._apply_book_metadata_locked(lid, dict(PASSPORT))
    _disarm(monkeypatch)
    assert not old_dir.exists()  # каталог уже переехал, а индекс указывает на старый путь
    assert bridge._library.get_entry(lid)["output_exists"] is False

    b2 = _restart(tmp_path, books_dir)
    entry = b2._library.get_entry(lid)
    assert entry["output_exists"] is True and Path(entry["output_path"]).is_file()
    assert Path(entry["output_path"]).parent.name == "Новое название" and entry["title"] == "Новое название"
    assert _intent_files(_library_dir(tmp_path)) == []


def test_relocate_intent_recorded_by_hand_is_rolled_forward_or_back(tmp_path, books_dir):
    b = _bridge(tmp_path, books_dir)
    lib_root = tmp_path / "Books"
    old, new = lib_root / "Автор" / "Старое", lib_root / "Автор" / "Новое"
    old.mkdir(parents=True)
    out = old / "Старое_fixed.fb2"
    out.write_bytes(b"book")
    b._library.upsert_entry({"id": "r1", "title": "Старое", "status": "done", "finalized": True,
                             "output_path": str(out), "book_dir": str(old), "source_path": str(out)})
    b._recovery.begin("relocate", "r1", moves=[[str(old), str(new)]],
                      args={"old": str(old), "new": str(new), "case_only": False, "shared": False, "tmp": ""})
    old.rename(new)  # процесс убит сразу после переименования каталога

    b2 = _restart(tmp_path, books_dir)
    entry = b2._library.get_entry("r1")
    assert entry["book_dir"] == str(new) and Path(entry["output_path"]).parent == new and Path(entry["output_path"]).is_file()
    assert _intent_files(_library_dir(tmp_path)) == []

    # обрыв до переименования: каталог на месте — откат без изменений
    b2._recovery.begin("relocate", "r1", moves=[[str(new), str(old)]],
                       args={"old": str(new), "new": str(old), "case_only": False, "shared": False, "tmp": ""})
    b3 = _restart(tmp_path, books_dir)
    assert b3._library.get_entry("r1")["book_dir"] == str(new) and new.is_dir() and not old.exists()
    assert _intent_files(_library_dir(tmp_path)) == []


# ------------------------------------------------------------------ сервис: пакетное слияние авторов


def test_merge_interrupted_after_a_book_is_completed_without_repeating(tmp_path, monkeypatch):
    root = tmp_path
    lib_dir = root / "lib"
    svc1 = StudioService(config_path=root / "settings.json", library_data_dir=lib_dir)
    svc1._library.upsert_entry({"id": "b1", "title": "К1", "author": "Стивен Кинг", "status": "done"})
    svc1._library.upsert_entry({"id": "b2", "title": "К2", "author": "Stephen King", "status": "done"})
    _arm(monkeypatch, "merge.after_book_0")
    with pytest.raises(SimulatedCrash):
        svc1.merge_authors(["Stephen King"], "Стивен Кинг")
    _disarm(monkeypatch)
    assert svc1._library.get_entry("b2")["author"] == "Стивен Кинг"  # книга применена
    assert svc1._library.author_aliases.aliases() == {}  # правило и история ещё не записаны
    assert len(_intent_files(lib_dir)) >= 1

    svc2 = StudioService(config_path=root / "settings.json", library_data_dir=lib_dir)
    assert svc2.wait_recovery(30)
    assert svc2._library.author_aliases.aliases()  # правило на будущее записано
    batches = svc2._library.author_aliases.batches()
    assert len(batches) == 1 and [b["entry_id"] for b in batches[0]["books"]] == ["b2"]
    assert svc2._library.get_entry("b1")["author"] == "Стивен Кинг"
    assert _intent_files(lib_dir) == []

    svc3 = StudioService(config_path=root / "settings.json", library_data_dir=lib_dir)
    assert svc3.wait_recovery(30)
    assert len(svc3._library.author_aliases.batches()) == 1  # повтор запуска не дублирует историю


def test_record_batch_with_same_id_is_not_duplicated(tmp_path):
    from app.core.author_merge import AuthorAliasStore

    store = AuthorAliasStore(tmp_path)
    book1 = {"entry_id": "a", "prev_author": "X", "new_author": "Y"}
    book2 = {"entry_id": "b", "prev_author": "X", "new_author": "Y"}
    store.record_batch(["X"], "Y", [book1], batch_id="op1")
    store.record_batch(["X"], "Y", [book1, book2], batch_id="op1")
    batches = store.batches()
    assert len(batches) == 1 and [b["entry_id"] for b in batches[0]["books"]] == ["a", "b"]


# ------------------------------------------------------------------ закрытие, обновление, запись при восстановлении


def test_quiesce_waits_for_active_write_and_flushes_timers(tmp_path, books_dir, bridge):
    assert bridge.flush_background_writes(timeout=None) is True
    assert bridge._quiesce_writes(timeout=1.0) is True
    started, release = threading.Event(), threading.Event()

    def hold():
        with bridge._book_save_lock:
            started.set()
            release.wait(10)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    assert started.wait(5)
    assert bridge._quiesce_writes(timeout=0.2) is False  # идёт запись книги: установщик не стартует
    release.set()
    t.join(5)
    assert bridge._quiesce_writes(timeout=5.0) is True


def test_flush_with_active_lib_sync_timer_writes_session_before_return(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    item_id, item = _process(bridge, src)
    lid = item["library_id"]
    bridge._schedule_lib_sync(item, delay=30.0)  # отложенная запись, которая не успела бы сработать
    assert bridge.flush_background_writes(timeout=None) is True
    assert not bridge._lib_sync_active
    assert bridge._library.load_session(lid) is not None


def test_writes_wait_for_recovery_and_report_busy_on_timeout(tmp_path, books_dir):
    b = _bridge(tmp_path, books_dir)
    b._recovery_ready.clear()  # восстановление ещё идёт
    b.RECOVERY_GATE_TIMEOUT_SEC = 0.1
    res = b.merge_authors(["A B"], "A C")
    assert res["ok"] is False and res["code"] == "recovery_busy" and "проверка" in res["message"].lower()
    b._recovery_ready.set()
    assert b._recovery_gate() is None


def test_update_install_postponed_while_book_is_being_written(tmp_path, books_dir, bridge, monkeypatch):
    calls = []
    monkeypatch.setattr(bridge, "_quiesce_writes", lambda timeout=30.0: calls.append(timeout) or False)
    bridge._update_state.update(install_on_exit=True, ready_to_install=True, downloaded_path=str(tmp_path / "setup.exe"))
    (tmp_path / "setup.exe").write_bytes(b"MZ")
    res = bridge.run_install_on_exit()
    assert res == {"ok": False, "skipped": True} and calls  # установщик не запущен


def test_old_data_without_intents_is_untouched(tmp_path, books_dir, bridge):
    src = tmp_path / "book.fb2"
    src.write_text(_fb2(), encoding="utf-8")
    _process(bridge, src)
    assert bridge.flush_background_writes(timeout=None)  # отложенные записи первого сервиса не должны мешать сравнению
    lib_dir = _library_dir(tmp_path)
    before = {p: p.read_bytes() for p in lib_dir.rglob("*") if p.is_file()}
    b2 = _restart(tmp_path, books_dir)
    assert b2.recovery_status()["report"]["recovered"] == 0
    assert not (lib_dir / "recovery").exists()
    for p, data in before.items():
        assert p.read_bytes() == data
