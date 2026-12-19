# -*- coding: utf-8 -*-
"""Этап 1 паспорта книги: запись только метаданных в готовый нативный EPUB (content.opf).

Проверяется контракт ``write_metadata_only_epub``: точечная правка OPF, остальные члены архива
с тем же содержимым (CRC), ``mimetype`` первым без сжатия, атомарная замена, откат копии при
ошибке; и путь через сервис — правка из библиотеки пишет OPF, сессию и переносит папку.
"""

from __future__ import annotations

import os
import sys
import time
import zipfile
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from app.core.formats.epub_native import EpubArchive, parse_opf, write_metadata_only_epub  # noqa: E402
from app.core.formats.epub_native import writer as native_writer  # noqa: E402
from test_epub_native import _opf, make_epub  # noqa: E402

OPF = "OEBPS/content.opf"


def _infos(path: Path) -> dict[str, zipfile.ZipInfo]:
    with zipfile.ZipFile(path) as z:
        return {i.filename: i for i in z.infolist()}


def _meta(path: Path):
    with EpubArchive.open(path) as arch:
        return parse_opf(arch).metadata


def test_title_author_series_written_other_members_identical(tmp_path):
    src = make_epub(tmp_path / "b.epub")
    before = _infos(src)
    res = write_metadata_only_epub(src, title="Зона дремлет", authors=["Николай Грошев"],
                                   series="Новый вектор", series_no=9)
    assert res["ok"] and res["changed"], res
    assert set(res["written"]) >= {"title", "author", "series"}
    md = _meta(src)
    assert md.title == "Зона дремлет"
    assert md.creators[0].text == "Николай Грошев"
    assert md.creators[0].file_as == "Грошев, Николай"
    assert md.series == "Новый вектор" and md.series_index in ("9", "9.0")
    after = _infos(src)
    assert list(after)[0] == "mimetype"
    assert after["mimetype"].compress_type == zipfile.ZIP_STORED
    assert sorted(after) == sorted(before)
    for name, info in before.items():
        if name != OPF:
            assert after[name].CRC == info.CRC, name
    assert after[OPF].CRC != before[OPF].CRC
    with zipfile.ZipFile(src) as z:
        opf = z.read(OPF).decode("utf-8")
    assert "<dc:language>ru</dc:language>" in opf          # остальное OPF не тронуто
    assert '<meta name="cover" content="cover"/>' in opf
    assert res["sha256_after"] and res["sha256_after"] != res["sha256_before"]


def test_none_fields_untouched_and_noop_does_not_rewrite(tmp_path):
    src = make_epub(tmp_path / "b.epub")
    raw = src.read_bytes()
    res = write_metadata_only_epub(src, title="Тестовая книга", authors=["Иван Петров"])
    assert res["ok"] and not res["changed"], res
    assert src.read_bytes() == raw
    res = write_metadata_only_epub(src, title="Новое")
    assert res["ok"] and res["changed"]
    md = _meta(src)
    assert md.title == "Новое" and md.creators[0].text == "Иван Петров"


def test_series_removed_by_empty_string_and_number_cleared(tmp_path):
    extra = '  <meta name="calibre:series" content="Старая"/>\n  <meta name="calibre:series_index" content="3.0"/>\n'
    src = make_epub(tmp_path / "b.epub", opf=_opf(extra=extra))
    res = write_metadata_only_epub(src, series="Старая", series_no=None)
    assert res["ok"] and res["changed"], res
    md = _meta(src)
    assert md.series == "Старая" and md.series_index == ""
    res = write_metadata_only_epub(src, series="")
    assert res["ok"] and res["changed"], res
    assert _meta(src).series == ""
    with zipfile.ZipFile(src) as z:
        assert "calibre:series" not in z.read(OPF).decode("utf-8")


def test_mimetype_fixed_to_first_and_stored(tmp_path):
    src = make_epub(tmp_path / "b.epub", mimetype_first=False)
    res = write_metadata_only_epub(src, title="Другое")
    assert res["ok"] and res["changed"], res
    infos = _infos(src)
    assert list(infos)[0] == "mimetype" and infos["mimetype"].compress_type == zipfile.ZIP_STORED
    with zipfile.ZipFile(src) as z:
        assert z.read("mimetype") == b"application/epub+zip"


def test_backup_created_once_and_keeps_first_original(tmp_path):
    src = make_epub(tmp_path / "b.epub")
    original = src.read_bytes()
    bak = tmp_path / "bak" / "b.epub"
    assert write_metadata_only_epub(src, title="Первое", backup_path=bak)["backup_created"] is True
    assert bak.read_bytes() == original
    res = write_metadata_only_epub(src, title="Второе", backup_path=bak)
    assert res["ok"] and res["backup_created"] is False
    assert bak.read_bytes() == original


def test_locked_target_keeps_file_and_rolls_back_backup(tmp_path, monkeypatch):
    src = make_epub(tmp_path / "b.epub")
    raw = src.read_bytes()
    bak = tmp_path / "bak" / "b.epub"
    real_replace = os.replace

    def locked(a, b):
        if Path(b).name == src.name and Path(b).parent == src.parent:   # книга открыта в читалке
            raise PermissionError(32, "Процесс не может получить доступ к файлу")
        return real_replace(a, b)

    monkeypatch.setattr(native_writer.os, "replace", locked)
    res = write_metadata_only_epub(src, title="Новое", backup_path=bak)
    assert res["ok"] is False and res["changed"] is False
    assert res["message"]
    assert src.read_bytes() == raw
    assert not bak.exists()                                  # копия этого вызова убрана
    assert not [p for p in tmp_path.iterdir() if p.suffix == ".part"]


def test_expected_sha_mismatch_refuses(tmp_path):
    src = make_epub(tmp_path / "b.epub")
    raw = src.read_bytes()
    res = write_metadata_only_epub(src, title="Новое", expected_sha256="0" * 64)
    assert res["ok"] is False and src.read_bytes() == raw


def test_unsafe_opf_is_not_written(tmp_path, monkeypatch):
    src = make_epub(tmp_path / "b.epub")
    raw = src.read_bytes()
    # patch_opf_metadata не смог применить правку (например, неоднозначные id) — отказ без записи
    monkeypatch.setattr(native_writer, "patch_opf_metadata", lambda data, changes, creators=None: (data, []))
    res = write_metadata_only_epub(src, title="Новое")
    assert res["ok"] is False and src.read_bytes() == raw


def test_long_windows_path(tmp_path):
    from app.core.formats._staging import win_long_path

    deep = tmp_path
    while len(str(deep)) < 280:
        deep = deep / ("папка_" + "x" * 40)
    os.makedirs(win_long_path(deep))
    target = deep / "книга.epub"
    os.replace(make_epub(tmp_path / "short.epub"), win_long_path(target))
    res = write_metadata_only_epub(target, title="Длинный путь", authors=["Пётр Сидоров"])
    assert res["ok"] and res["changed"], res
    with EpubArchive.open(win_long_path(target)) as arch:
        md = parse_opf(arch).metadata
    assert md.title == "Длинный путь" and md.creators[0].text == "Пётр Сидоров"


# --- через сервис: правка из библиотеки для нативной книги ---------------------------------


@pytest.fixture()
def bridge(tmp_path):
    import web_ui as wu

    return wu.WebBridge(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "lib")


def _process(bridge, src: Path, **opts):
    added = bridge.add_paths([str(src)])
    item_id = next(q["id"] for q in added["queue"] if bridge._items_by_id[q["id"]]["path"] == str(src))
    if src.suffix.lower() == ".epub":
        bridge.set_item_output_format(item_id, "epub")
    res = bridge.start_processing({"use_ai": False, "item_id": item_id, **opts})
    assert res["ok"], res
    deadline = time.time() + 60
    while bridge._running and time.time() < deadline:
        time.sleep(0.02)
    assert not bridge._running
    item = bridge._items_by_id[item_id]
    assert item["status"] == "done", item.get("error_detail")
    return item_id, item


def test_service_library_edit_writes_opf_session_and_moves_folder(bridge, tmp_path):
    lib_root = tmp_path / "Библиотека"
    bridge._settings = bridge._store.save({"library_dir": str(lib_root)})
    src = make_epub(tmp_path / "11_Novyj_vektor.epub", opf=_opf(title="11_Novyj_vektor", creator="Велес"))
    item_id, item = _process(bridge, src, save_mode="library")
    lib_id = item["library_id"]
    # Этап 2: обработка даёт черновик, в папку библиотеки книга попадает по «Сохранить книгу»
    assert bridge.finalize_item(item_id)["ok"]
    entry = bridge._library.get_entry(lib_id)
    assert entry["pipeline_mode"] == "native_epub"
    old_out = Path(entry["output_path"])
    assert old_out.is_file() and old_out.is_relative_to(lib_root)
    native_sha = entry["native_sha256"]

    res = bridge.edit_library_book_metadata(lib_id, {
        "title": "Новый вектор. Часть 2", "author": "Николай Грошев", "series": "Новый вектор", "series_no": 11,
    })
    assert res["ok"] and res["changed"] and res["file_written"], res
    entry = bridge._library.get_entry(lib_id)
    new_out = Path(entry["output_path"])
    assert new_out == lib_root / "Николай Грошев" / "Новый вектор. Часть 2" / "Новый вектор. Часть 2_fixed.epub"
    assert new_out.is_file() and not old_out.exists()
    assert not old_out.parent.exists()
    md = _meta(new_out)
    assert md.title == "Новый вектор. Часть 2"
    assert md.creators[0].text == "Николай Грошев"
    assert md.series == "Новый вектор" and md.series_index in ("11", "11.0")
    # основа для будущих сохранений не потеряна, отпечаток исходника прежний
    assert entry["native_sha256"] == native_sha
    assert Path(entry["backup_path"]).is_file()
    # editor_xml открытой книги и сохранённая сессия — с тем же паспортом
    assert "Новый вектор. Часть 2" in item["editor_xml"]
    assert "Грошев" in item["editor_xml"]
    sess = bridge._library.load_session(lib_id)
    assert "Новый вектор. Часть 2" in sess["editor_xml"]
    assert Path(item["save_target"]) == new_out
    assert entry["metadata_verified"] is True and entry["metadata_fix"]["file_written"] is True
    assert not entry.get("unsaved")
    # обычное сохранение после правки собирает EPUB из исходника в ту же папку с тем же паспортом
    item["editor_xml"] = item["editor_xml"].replace("Обычный абзац.", "Правка после паспорта.")
    item["_unsaved"] = True
    saved = bridge.save_item_edits(item_id, None, "library")
    assert saved["ok"], saved
    assert Path(saved["path"]) == new_out
    md2 = _meta(new_out)
    assert md2.title == "Новый вектор. Часть 2" and md2.creators[0].text == "Николай Грошев"
    assert sorted(p.name for p in lib_root.iterdir()) == ["Николай Грошев"]
