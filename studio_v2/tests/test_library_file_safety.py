"""Regression tests for deleting entries with shared or redirected paths."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.library import LibraryStore


def _remove(store, root, clear):
    if clear:
        return store.clear_library(delete_files=True, library_dir=root)
    return store.delete_entry("a", delete_files=True, library_dir=root)


@pytest.mark.parametrize("clear", [True, False])
@pytest.mark.parametrize("overwrite", [True, False])
def test_shared_input_directory(tmp_path, clear, overwrite):
    store = LibraryStore(tmp_path / "data")
    root = tmp_path / "library"
    folder = root / "incoming"
    folder.mkdir(parents=True)
    source = folder / "a.epub"
    other = folder / "b.epub"
    output = source if overwrite else folder / "a_fixed.epub"
    backup = folder / "a.epub.bak"
    source.write_bytes(b"source")
    other.write_bytes(b"other")
    if overwrite:
        backup.write_bytes(b"backup")
    else:
        output.write_bytes(b"fixed")
    store.upsert_entry({
        "id": "a", "source_path": str(source), "book_dir": str(folder),
        "output_path": str(output), "backup_path": str(backup) if overwrite else "",
    })
    result = _remove(store, root, clear)
    assert result["deleted_files"] == [str(backup if overwrite else output)]
    assert source.read_bytes() == b"source"
    assert other.read_bytes() == b"other"
    assert not backup.exists()
    assert overwrite or not output.exists()


@pytest.mark.parametrize("clear", [True, False])
def test_legacy_result_used_as_another_source(tmp_path, clear):
    root = tmp_path / "library"
    root.mkdir()
    store = LibraryStore(tmp_path / "data")
    shared = root / "a_fixed.fb2"
    shared.write_bytes(b"shared")
    store.upsert_entry({"id": "a", "source_path": str(root / "a.fb2"), "output_path": str(shared)})
    store.upsert_entry({"id": "b", "source_path": str(shared)})
    _remove(store, root, clear)
    assert shared.read_bytes() == b"shared"


def test_missing_source_and_unrelated_paths(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    store = LibraryStore(tmp_path / "data")
    unrelated = root / "another.fb2"
    unrelated.write_bytes(b"keep")
    output = root / "a_fixed.fb2"
    output.write_bytes(b"unknown")
    store.upsert_entry({"id": "a", "output_path": str(output)})
    store.upsert_entry({"id": "b", "source_path": str(root / "b.fb2"),
                        "output_path": str(unrelated), "backup_path": str(unrelated)})
    assert not _remove(store, root, True)["deleted_files"]
    assert unrelated.exists() and output.exists()


@pytest.mark.parametrize("outside", [True, False])
def test_redirected_parent(tmp_path, outside):
    root = tmp_path / "library"
    root.mkdir()
    real = (tmp_path if outside else root) / "real"
    real.mkdir()
    target = real / "a_fixed.fb2"
    target.write_bytes(b"keep")
    link = root / "incoming"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError as exc:
        if sys.platform != "win32" or exc.winerror != 1314:
            raise
        # Windows без привилегии создания symlink позволяет создать junction.
        import _winapi
        _winapi.CreateJunction(str(real), str(link))
    store = LibraryStore(tmp_path / "data")
    store.upsert_entry({"id": "a", "book_dir": str(link), "source_path": str(link / "a.fb2"),
                        "output_path": str(link / target.name)})
    _remove(store, root, False)
    assert target.read_bytes() == b"keep"
