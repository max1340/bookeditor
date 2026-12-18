"""Добавление формата через HTTP с временной библиотекой."""
from pathlib import Path

from test_library_copy_export import StudioService, dispatch, make_epub, service


def add_format(service, entry_id, fmt):
    status, result = dispatch(service, "POST", f"/api/library/{entry_id}/add-format", {"format": fmt})
    assert status == 200
    return result


def test_add_format_restart_collision_and_independent_review(service, tmp_path):
    root = Path(service._settings["library_dir"])
    occupied = root / "Author" / "Title" / "Title_fixed.fb2"
    occupied.parent.mkdir(parents=True)
    occupied.write_bytes(b"another edition")
    source = make_epub(tmp_path / "finished.epub")
    original = source.read_bytes()
    service._library.upsert_entry(dict(id="old", title="Title", author="Author", status="done",
                                       output_path=str(source), pipeline_mode="native_epub"))
    first = add_format(service, "old", "fb2")
    assert first["ok"], first
    assert Path(first["path"]).is_file() and occupied.read_bytes() == b"another edition"
    second = add_format(service, first["entry_id"], "epub")
    assert second["ok"], second
    restarted = StudioService(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "data")
    try:
        entries = {e["id"]: e for e in restarted.get_library()["library"]}
        fb2, epub = entries[first["entry_id"]], entries[second["entry_id"]]
        assert fb2["work_id"] == epub["work_id"] == "old"
        assert Path(epub["work_path"]).read_bytes() == Path(fb2["output_path"]).read_bytes()
        assert restarted.open_from_library(fb2["id"], review_only=True)["ok"]
        assert restarted.open_from_library(epub["id"], review_only=True)["ok"]
        assert len(restarted._items_by_id) == 2
        assert source.read_bytes() == original
    finally:
        restarted.flush_background_writes()


def test_failed_index_rolls_back_only_managed_copy(service, tmp_path, monkeypatch):
    source = make_epub(tmp_path / "finished.epub")
    service._library.upsert_entry(dict(id="book", status="done", output_path=str(source)))
    def disk_full(*_):
        raise OSError("disk full")

    monkeypatch.setattr(service._library, "_write_index_unlocked", disk_full)
    result = add_format(service, "book", "fb2")
    assert not result["ok"]
    assert source.is_file() and not list(Path(service._settings["library_dir"]).rglob("*.fb2"))
    assert [e["id"] for e in service._library.list_entries()] == ["book"]
