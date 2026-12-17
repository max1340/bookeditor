# -*- coding: utf-8 -*-
"""Этап 1 паспорта книги: безопасный перенос папки книги внутри библиотеки (relocate_book_dir)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core import library as lib_store  # noqa: E402
from app.core.formats._staging import win_long_path  # noqa: E402

relocate = lib_store.relocate_book_dir


def _book(root: Path, author: str, title: str, *, src_name: str = "src.fb2", ext: str = ".fb2"):
    d = root / author / title
    (d / "backup").mkdir(parents=True)
    out = d / f"{title}_fixed{ext}"
    out.write_text("book", encoding="utf-8")
    bak = d / "backup" / src_name
    bak.write_text("original", encoding="utf-8")
    return d, out, bak


@pytest.fixture()
def root(tmp_path):
    r = tmp_path / "Библиотека"
    r.mkdir()
    return r


def test_move_renames_output_and_prunes_old_author(root):
    d, out, bak = _book(root, "Unknown Unknown", "9_Zona_dremlet")
    new = root / "Николай Грошев" / "Зона дремлет"
    res = relocate(root, d, new, output_path=out, backup_path=bak)
    assert res["ok"] and res["moved"], res
    assert Path(res["book_dir"]) == new
    assert Path(res["output_path"]) == new / "Зона дремлет_fixed.fb2"
    assert Path(res["backup_path"]) == new / "backup" / "src.fb2"
    assert Path(res["output_path"]).read_text(encoding="utf-8") == "book"
    assert Path(res["backup_path"]).read_text(encoding="utf-8") == "original"
    assert not d.exists() and not (root / "Unknown Unknown").exists()
    assert str(root / "Unknown Unknown") in res["removed_dirs"]
    assert root.is_dir()


def test_same_dir_is_noop(root):
    d, out, bak = _book(root, "А Б", "Книга")
    res = relocate(root, d, d, output_path=out, backup_path=bak)
    assert res["ok"] and not res["moved"]
    assert out.is_file()


def test_collision_gets_suffix_and_never_merges(root):
    d, out, bak = _book(root, "Old", "Книга")
    other, other_out, _ = _book(root, "Автор", "Название", src_name="other.fb2")
    res = relocate(root, d, other, output_path=out, backup_path=bak)
    assert res["ok"] and res["moved"], res
    assert Path(res["book_dir"]) == root / "Автор" / "Название_2"
    assert other_out.read_text(encoding="utf-8") == "book"           # чужая папка не тронута
    assert sorted(p.name for p in other.iterdir()) == ["backup", "Название_fixed.fb2"]
    assert Path(res["output_path"]) == root / "Автор" / "Название_2" / "Название_2_fixed.fb2"


def test_refuses_outside_library(root, tmp_path):
    d, out, bak = _book(root, "А", "Книга")
    outside = tmp_path / "elsewhere" / "Книга"
    res = relocate(root, d, outside, output_path=out, backup_path=bak)
    assert not res["ok"] and res["code"] == "outside"
    res = relocate(root, d, root / ".." / "escape", output_path=out, backup_path=bak)
    assert not res["ok"] and res["code"] == "outside"
    res = relocate(root, d, root, output_path=out, backup_path=bak)
    assert not res["ok"]
    assert out.is_file() and bak.is_file()


def test_refuses_source_outside_library(root, tmp_path):
    foreign = tmp_path / "Мои книги" / "Книга"
    foreign.mkdir(parents=True)
    (foreign / "a.fb2").write_text("x", encoding="utf-8")
    res = relocate(root, foreign, root / "А" / "Книга")
    assert not res["ok"] and res["code"] == "outside"
    assert (foreign / "a.fb2").is_file()


def test_refuses_nested_target(root):
    d, out, bak = _book(root, "А", "Книга")
    res = relocate(root, d, d / "inner", output_path=out, backup_path=bak)
    assert not res["ok"] and res["code"] == "nested"


def _make_junction(link: Path, target: Path) -> bool:
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, AttributeError, NotImplementedError):
        return False


def test_refuses_junction_or_symlink_source_and_target(root, tmp_path):
    real = tmp_path / "real_books" / "Книга"
    real.mkdir(parents=True)
    (real / "Книга_fixed.fb2").write_text("x", encoding="utf-8")
    link_author = root / "Ссылка"
    if not _make_junction(link_author, real.parent):
        pytest.skip("ссылки/junction недоступны")
    res = relocate(root, link_author / "Книга", root / "Автор" / "Книга")
    assert not res["ok"] and res["code"] in ("bad_source", "outside")
    assert (real / "Книга_fixed.fb2").is_file()
    d, out, bak = _book(root, "А", "Книга2")
    res = relocate(root, d, link_author / "Новая", output_path=out, backup_path=bak)
    assert not res["ok"]
    assert out.is_file() and not (real.parent / "Новая").exists()


def test_shared_folder_moves_only_own_files(root):
    d, out, bak = _book(root, "А", "Книга")
    foreign = d / "Чужая_fixed.fb2"
    foreign.write_text("other book", encoding="utf-8")
    new = root / "Б" / "Книга"
    res = relocate(root, d, new, output_path=out, backup_path=bak, protected_paths=[str(foreign)])
    assert res["ok"] and res["moved"], res
    assert foreign.is_file()                                   # чужой файл на месте
    assert d.is_dir() and not (d / "backup").exists()          # опустевшая backup/ удалена
    assert Path(res["output_path"]).parent == new and Path(res["output_path"]).is_file()
    assert Path(res["backup_path"]) == new / "backup" / "src.fb2"


def test_source_inside_folder_is_protected(root):
    d, out, bak = _book(root, "А", "Книга")
    source = d / "исходник.fb2"
    source.write_text("user source", encoding="utf-8")
    res = relocate(root, d, root / "Б" / "Книга", output_path=out, backup_path=bak,
                   protected_paths=[str(source)])
    assert res["ok"] and res["moved"]
    assert source.read_text(encoding="utf-8") == "user source"


def test_locked_file_rolls_back(root, monkeypatch):
    d, out, bak = _book(root, "А", "Книга")
    real_rename = os.rename

    def locked(a, b):
        raise PermissionError(32, "Файл занят другим процессом")

    monkeypatch.setattr(lib_store.os, "rename", locked)
    res = relocate(root, d, root / "Новый автор" / "Книга", output_path=out, backup_path=bak)
    monkeypatch.setattr(lib_store.os, "rename", real_rename)
    assert not res["ok"] and res["code"] == "locked"
    assert out.is_file() and bak.is_file()
    assert not (root / "Новый автор").exists()                 # созданные родители убраны
    assert res["output_path"] == str(out)


def test_locked_shared_move_restores_moved_files(root, monkeypatch):
    d, out, bak = _book(root, "А", "Книга")
    foreign = d / "Чужая_fixed.fb2"
    foreign.write_text("other", encoding="utf-8")
    real_rename = os.rename
    calls = {"n": 0}

    def flaky(a, b):
        calls["n"] += 1
        if calls["n"] == 2:                                   # первый файл перенесён, второй занят
            raise PermissionError(32, "busy")
        return real_rename(a, b)

    monkeypatch.setattr(lib_store.os, "rename", flaky)
    res = relocate(root, d, root / "Б" / "Книга", output_path=out, backup_path=bak,
                   protected_paths=[str(foreign)])
    monkeypatch.setattr(lib_store.os, "rename", real_rename)
    assert not res["ok"]
    assert out.is_file() and bak.is_file() and foreign.is_file()
    assert not (root / "Б").exists()


def test_case_only_rename(root):
    d, out, bak = _book(root, "А", "книга")
    res = relocate(root, d, root / "А" / "Книга", output_path=out, backup_path=bak)
    assert res["ok"], res
    names = [p.name for p in (root / "А").iterdir()]
    assert names == ["Книга"]
    assert Path(res["output_path"]).is_file()


def test_long_paths(root):
    d, out, bak = _book(root, "А", "Книга")
    long_author = "Очень длинное имя автора " + "x" * 70
    long_title = "Очень длинное название книги " + "y" * 70
    new = root / long_author / long_title / ("z" * 60)
    res = relocate(root, d, new, output_path=out, backup_path=bak)
    assert res["ok"] and res["moved"], res
    assert os.path.isfile(win_long_path(Path(res["output_path"])))


def test_old_library_entries_get_finalized_and_verified_defaults(tmp_path):
    store = lib_store.LibraryStore(tmp_path / "data")
    out = tmp_path / "book_fixed.fb2"
    out.write_text("x", encoding="utf-8")
    store.upsert_entry({"id": "lib_a", "title": "A", "output_path": str(out), "status": "done"})
    store.upsert_entry({"id": "lib_b", "title": "B", "output_path": str(tmp_path / "gone.fb2"), "status": "done"})
    a, b = store.get_entry("lib_a"), store.get_entry("lib_b")
    assert a["finalized"] is True and b["finalized"] is False
    assert a["metadata_verified"] is False and a["metadata_verified_at"] is None
    assert a["out_format"] == "fb2"
    # явное значение поля важнее вывода по файлу; подтверждение переживает повторное сохранение
    store.patch_entry("lib_a", {"finalized": False, "metadata_verified": True, "metadata_verified_at": 1_700_000_000_000})
    store.upsert_entry({"id": "lib_a", "title": "A2", "output_path": str(out), "status": "done"})
    a = store.get_entry("lib_a")
    assert a["metadata_verified"] is True and a["metadata_verified_at"] == 1_700_000_000_000
    import json

    raw = json.loads(store.index_path.read_text(encoding="utf-8"))["entries"]
    assert all("author_display" in e for e in raw)            # формат library.json прежний (version 1)
    assert json.loads(store.index_path.read_text(encoding="utf-8"))["version"] == 1
