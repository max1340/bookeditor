# -*- coding: utf-8 -*-
"""Тесты быстрого импорта (N): события, ленивая загрузка и фоновые миниатюры."""

from __future__ import annotations

import io
import sys
import time
import zipfile
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.server.state import StudioService  # noqa: E402
from test_import_audit import _epub_bytes, _write_fb2  # noqa: E402


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    return StudioService(
        config_path=tmp_path / "cfg.json",
        library_data_dir=tmp_path / "lib",
    )


def test_import_emits_start_batch_and_lazy_loads(service, tmp_path):
    files = []
    for i in range(15):
        if i % 2 == 0:
            p = _write_fb2(tmp_path / f"book_{i:02d}.fb2", title=f"Книга {i}")
        else:
            p = tmp_path / f"book_{i:02d}.epub"
            p.write_bytes(_epub_bytes(title=f"EPUB {i}"))
        files.append(str(p))

    res = service.add_paths(files, source="drop")
    assert res["ok"] is True
    assert res["added"] == 15
    assert res.get("batch_id")

    events = service.poll_events()
    types = [e.get("type") for e in events]
    assert types[0] == "import_start"
    assert "import_batch" in types
    assert "queue_dropped" in types

    # Только активная книга загружена полностью, остальные лениво ждут выбора.
    active_id = res["active_id"]
    for it in service._queue:
        assert it["book_title"]
        if it["id"] == active_id:
            assert it["current_full_xml"]
        else:
            assert it["current_full_xml"] == ""

    # Выбор другой книги подгружает её по требованию.
    second_id = res["added_ids"][1]
    pv = service.select_item(second_id)
    assert pv["ok"] is True
    assert service._items_by_id[second_id]["current_full_xml"]


def test_import_zero_added_emits_import_done(service, tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4")
    res = service.add_paths([str(bad)])
    assert res["added"] == 0
    events = service.poll_events()
    types = [e.get("type") for e in events]
    assert types[0] == "import_start"
    assert "import_done" in types
    assert "queue_dropped" not in types


def test_background_cover_does_not_resurrect_removed_item(service, tmp_path):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (40, 60), (20, 40, 60)).save(buf, format="PNG")
    cov_bytes = buf.getvalue()

    epub_p = tmp_path / "with_cover.epub"
    epub_p.write_bytes(
        _epub_bytes(
            title="С обложкой",
            extra_files={"OPS/cover.png": cov_bytes},
        )
    )
    # Добавляем две книги, чтобы вторая пошла в фон за обложкой, и сразу удаляем её.
    first = _write_fb2(tmp_path / "first.fb2", title="Первая")
    res = service.add_paths([str(first), str(epub_p)])
    second_id = res["added_ids"][1]
    service.remove_item(second_id)

    # Ждём завершения пула обложек и проверяем, что книга не вернулась в очередь.
    service._bg_meta_pool.shutdown(wait=True)
    assert second_id not in service._items_by_id
    assert all(it["id"] != second_id for it in service._queue)
    events = service.poll_events()
    assert not any(
        e.get("type") == "queue_item_meta" and e.get("item_id") == second_id
        for e in events
    )


def test_pick_folder_emits_import_start_before_scan(service, tmp_path):
    folder = tmp_path / "dir"
    folder.mkdir()
    _write_fb2(folder / "a.fb2", title="Книга А")

    class _Bridge:
        def pick_folder(self):
            return [str(folder)]

    service.attach_native_bridge(_Bridge())
    res = service.pick_folder()
    assert res["ok"] is True
    assert res["added"] == 1
    events = service.poll_events()
    assert events[0]["type"] == "import_start"
    assert events[0]["phase"] == "scanning"
