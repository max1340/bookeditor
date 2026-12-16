# -*- coding: utf-8 -*-
"""Тесты безопасного удаления книг и очистки библиотеки."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.library import LibraryStore, resolve_library_book_paths
from app.server.routes import dispatch
from app.server.state import StudioService


def _make_book(lib_root: Path, src_dir: Path, *, eid: str, author: str, title: str, fname: str) -> dict:
    src = src_dir / fname
    src.write_text("<FictionBook>source</FictionBook>", encoding="utf-8")
    book_dir, out_p, bak_p = resolve_library_book_paths(
        lib_root, author=author, title=title, source_path=src
    )
    book_dir.mkdir(parents=True, exist_ok=True)
    bak_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text("<FictionBook>fixed</FictionBook>", encoding="utf-8")
    bak_p.write_text("<FictionBook>backup</FictionBook>", encoding="utf-8")
    return {
        "id": eid,
        "title": title,
        "author": author,
        "filename": fname,
        "source_path": str(src),
        "book_dir": str(book_dir),
        "output_path": str(out_p),
        "backup_path": str(bak_p),
        "status": "done",
    }


def test_delete_entry_list_only_keeps_files(tmp_path: Path):
    data_dir = tmp_path / "data"
    lib_root = tmp_path / "Documents" / "FB2 Repair Library"
    src_dir = tmp_path / "Downloads"
    src_dir.mkdir(parents=True)

    store = LibraryStore(data_dir)
    entry = _make_book(lib_root, src_dir, eid="lib_1", author="Иван Иванов", title="Книга 1", fname="book1.fb2")
    store.upsert_entry(entry, session_payload={"edits": []})

    res = store.delete_entry("lib_1", delete_files=False, library_dir=lib_root)
    assert res["removed"] is True
    assert res["deleted_files"] == []
    assert res["deleted_dirs"] == []
    assert store.list_entries() == []
    assert not (store.sessions_dir / "lib_1.json.gz").exists()
    assert Path(entry["output_path"]).is_file()
    assert Path(entry["backup_path"]).is_file()
    assert Path(entry["source_path"]).is_file()


def test_delete_entry_with_files_prunes_empty_author_dir_and_keeps_source(tmp_path: Path):
    data_dir = tmp_path / "data"
    lib_root = tmp_path / "Documents" / "FB2 Repair Library"
    src_dir = tmp_path / "Downloads"
    src_dir.mkdir(parents=True)

    store = LibraryStore(data_dir)
    e1 = _make_book(lib_root, src_dir, eid="lib_1", author="Иван Иванов", title="Книга 1", fname="book1.fb2")
    e2 = _make_book(lib_root, src_dir, eid="lib_2", author="Иван Иванов", title="Книга 2", fname="book2.fb2")
    store.upsert_entry(e1, session_payload={"edits": []})
    store.upsert_entry(e2, session_payload={"edits": []})

    author_dir = Path(e1["book_dir"]).parent
    assert author_dir.is_dir()

    # Удаляем первую книгу — папка автора и вторая книга должны остаться
    res1 = store.delete_entry("lib_1", delete_files=True, library_dir=lib_root)
    assert res1["removed"] is True
    assert not Path(e1["book_dir"]).exists()
    assert not Path(e1["output_path"]).exists()
    assert not Path(e1["backup_path"]).exists()
    assert Path(e1["source_path"]).is_file()
    assert author_dir.is_dir()
    assert Path(e2["output_path"]).is_file()

    # Удаляем вторую книгу — теперь пустая папка автора тоже удаляется, а lib_root остаётся
    res2 = store.delete_entry("lib_2", delete_files=True, library_dir=lib_root)
    assert res2["removed"] is True
    assert not Path(e2["book_dir"]).exists()
    assert not author_dir.exists()
    assert lib_root.is_dir()
    assert Path(e2["source_path"]).is_file()


def test_delete_entry_blocks_path_traversal_outside_library_dir(tmp_path: Path):
    data_dir = tmp_path / "data"
    lib_root = tmp_path / "Documents" / "FB2 Repair Library"
    lib_root.mkdir(parents=True)
    outside_dir = tmp_path / "OutsideSecret"
    outside_dir.mkdir(parents=True)
    outside_file = outside_dir / "important.fb2"
    outside_file.write_text("keep me", encoding="utf-8")
    outside_bak = outside_dir / "important_bak.fb2"
    outside_bak.write_text("keep bak", encoding="utf-8")

    store = LibraryStore(data_dir)
    store.upsert_entry({
        "id": "lib_evil",
        "title": "Evil",
        "author": "Evil",
        "filename": "important.fb2",
        "source_path": str(outside_file),
        "book_dir": str(lib_root / ".." / ".." / "OutsideSecret"),
        "output_path": str(outside_file),
        "backup_path": str(lib_root / ".." / ".." / "OutsideSecret" / "important_bak.fb2"),
        "status": "done",
    })

    res = store.delete_entry("lib_evil", delete_files=True, library_dir=lib_root)
    assert res["removed"] is True
    assert len(res["skipped_outside"]) >= 2
    assert outside_dir.is_dir()
    assert outside_file.is_file()
    assert outside_bak.is_file()
    assert lib_root.is_dir()


def test_delete_entry_never_deletes_library_root_itself(tmp_path: Path):
    data_dir = tmp_path / "data"
    lib_root = tmp_path / "Documents" / "FB2 Repair Library"
    lib_root.mkdir(parents=True)
    unrelated = lib_root / "unrelated.txt"
    unrelated.write_text("keep", encoding="utf-8")

    store = LibraryStore(data_dir)
    store.upsert_entry({
        "id": "lib_root_target",
        "title": "Root",
        "author": "Root",
        "filename": "root.fb2",
        "book_dir": str(lib_root),
        "output_path": "",
        "backup_path": "",
        "status": "done",
    })

    res = store.delete_entry("lib_root_target", delete_files=True, library_dir=lib_root)
    assert res["removed"] is True
    assert str(lib_root) in res["skipped_outside"]
    assert lib_root.is_dir()
    assert unrelated.is_file()


def test_clear_library_list_only_and_with_files(tmp_path: Path):
    data_dir = tmp_path / "data"
    lib_root = tmp_path / "Documents" / "FB2 Repair Library"
    src_dir = tmp_path / "Downloads"
    src_dir.mkdir(parents=True)

    store = LibraryStore(data_dir)
    e1 = _make_book(lib_root, src_dir, eid="lib_1", author="Автор А", title="Книга А", fname="a.fb2")
    e2 = _make_book(lib_root, src_dir, eid="lib_2", author="Автор Б", title="Книга Б", fname="b.fb2")
    store.upsert_entry(e1, session_payload={"edits": [1]})
    store.upsert_entry(e2, session_payload={"edits": [2]})

    # 1. Только список
    res_list = store.clear_library(delete_files=False, library_dir=lib_root)
    assert res_list["removed_count"] == 2
    assert store.list_entries() == []
    assert not (store.sessions_dir / "lib_1.json.gz").exists()
    assert Path(e1["output_path"]).is_file()
    assert Path(e2["output_path"]).is_file()

    # 2. Полная очистка с файлами
    store.upsert_entry(e1, session_payload={"edits": [1]})
    store.upsert_entry(e2, session_payload={"edits": [2]})
    res_files = store.clear_library(delete_files=True, library_dir=lib_root)
    assert res_files["removed_count"] == 2
    assert store.list_entries() == []
    assert not Path(e1["book_dir"]).exists()
    assert not Path(e2["book_dir"]).exists()
    assert not Path(e1["book_dir"]).parent.exists()
    assert not Path(e2["book_dir"]).parent.exists()
    assert lib_root.is_dir()
    assert Path(e1["source_path"]).is_file()
    assert Path(e2["source_path"]).is_file()


def test_service_and_routes_delete_and_clear(tmp_path: Path):
    cfg_path = tmp_path / "cfg" / "settings.json"
    lib_data = tmp_path / "cfg" / "library"
    lib_root = tmp_path / "Documents" / "FB2 Repair Library"
    src_dir = tmp_path / "Downloads"
    src_dir.mkdir(parents=True)

    service = StudioService(config_path=cfg_path, library_data_dir=lib_data)
    service._settings = service._store.save({"library_dir": str(lib_root)})

    e1 = _make_book(lib_root, src_dir, eid="lib_1", author="Автор 1", title="Книга 1", fname="1.fb2")
    e2 = _make_book(lib_root, src_dir, eid="lib_2", author="Автор 2", title="Книга 2", fname="2.fb2")
    service._library.upsert_entry(e1, session_payload={"edits": []})
    service._library.upsert_entry(e2, session_payload={"edits": []})
    service._items_by_id["q1"] = {"id": "q1", "path": e1["source_path"], "library_id": "lib_1"}

    # Блокировка очистки во время обработки
    service._running = True
    blocked = service.clear_library(delete_files=True)
    assert blocked["ok"] is False
    service._running = False

    # Удаление одной книги через маршрут с delete_files=True
    code, body = dispatch(
        service,
        "POST",
        "/api/library/lib_1/remove",
        {"delete_files": True},
    )
    assert code == 200
    assert body["ok"] is True
    assert body["removed"] is True
    assert body["delete_files"] is True
    assert not Path(e1["output_path"]).exists()
    assert "library_id" not in service._items_by_id["q1"]
    assert len(body["library"]) == 1

    # Полная очистка через маршрут с delete_files=True
    code2, body2 = dispatch(
        service,
        "POST",
        "/api/library/clear",
        {"delete_files": True},
    )
    assert code2 == 200
    assert body2["ok"] is True
    assert body2["removed_count"] == 1
    assert body2["library"] == []
    assert not Path(e2["output_path"]).exists()
    assert lib_root.is_dir()
