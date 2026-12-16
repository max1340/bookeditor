# -*- coding: utf-8 -*-
"""Этап A мультиформатности: реестр форматов, настройка output_format, пути библиотеки."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import DEFAULT_SETTINGS_V2, SettingsStoreV2
from app.core.formats import registry as reg
from app.core.library import LibraryStore, resolve_library_book_paths
from app.core.schemas import JobConfig


def test_registry_ids_and_extensions():
    assert reg.OUTPUT_FORMATS == ("fb2", "epub", "azw3")
    assert reg.output_ext("fb2") == ".fb2"
    assert reg.output_ext("EPUB") == ".epub"
    assert reg.output_ext(".azw3") == ".azw3"
    assert reg.output_label("azw3") == "AZW3"


def test_normalize_output_format_garbage_falls_back():
    assert reg.normalize_output_format(None) == "fb2"
    assert reg.normalize_output_format("") == "fb2"
    assert reg.normalize_output_format("mobi") == "fb2"
    assert reg.normalize_output_format("pdf", default="epub") == "epub"
    assert reg.normalize_output_format("  Epub ") == "epub"
    assert reg.normalize_output_format(".AZW3") == "azw3"
    assert reg.normalize_output_format(42) == "fb2"


def test_source_format_and_overwrite_rule():
    assert reg.source_format_of("a/b/книга.FB2") == "fb2"
    assert reg.source_format_of("книга.epub") == "epub"
    assert reg.source_format_of("книга.fb2.zip") == ""
    assert reg.source_format_of("книга.docx") == ""
    assert reg.can_overwrite_source("книга.fb2", "fb2")
    assert reg.can_overwrite_source("книга.epub", "epub")
    assert not reg.can_overwrite_source("книга.epub", "azw3")
    assert not reg.can_overwrite_source("книга.fb2.zip", "fb2")
    assert not reg.can_overwrite_source("книга.txt", "epub")


def test_result_name():
    assert reg.result_name("Книга", "fb2") == "Книга_fixed.fb2"
    assert reg.result_name("Книга", "epub") == "Книга_fixed.epub"
    assert reg.result_name("Книга", "azw3", suffix="") == "Книга.azw3"


def test_format_from_output_path_defaults_to_fb2():
    assert reg.format_from_output_path(None) == "fb2"
    assert reg.format_from_output_path("") == "fb2"
    assert reg.format_from_output_path("x/y_fixed.epub") == "epub"
    assert reg.format_from_output_path("x/y.unknown") == "fb2"


def test_settings_default_and_sanitize():
    assert DEFAULT_SETTINGS_V2["output_format"] == "fb2"
    assert SettingsStoreV2._sanitize({})["output_format"] == "fb2"
    assert SettingsStoreV2._sanitize({"output_format": "epub"})["output_format"] == "epub"
    assert SettingsStoreV2._sanitize({"output_format": "AZW3"})["output_format"] == "azw3"
    assert SettingsStoreV2._sanitize({"output_format": "pdf"})["output_format"] == "fb2"
    assert SettingsStoreV2._sanitize({"output_format": None})["output_format"] == "fb2"
    assert SettingsStoreV2._sanitize("мусор")["output_format"] == "fb2"


def test_settings_roundtrip_in_memory():
    store = SettingsStoreV2(None)
    saved = store.save({"output_format": "azw3"})
    assert saved["output_format"] == "azw3"
    assert store.save({"output_format": "nope"})["output_format"] == "fb2"


def test_job_config_carries_output_format():
    assert JobConfig().output_format == "fb2"
    cfg = JobConfig.from_dict({"output_format": "epub", "save_mode": "sidecar"})
    assert cfg.output_format == "epub"
    assert cfg.to_dict()["output_format"] == "epub"
    # Старый словарь без поля читается как fb2
    assert JobConfig.from_dict({"save_mode": "library"}).output_format == "fb2"


def test_library_paths_default_ext_unchanged(tmp_path):
    src = tmp_path / "src" / "book.fb2"
    src.parent.mkdir()
    src.write_text("x", encoding="utf-8")
    book_dir, out_p, bak_p = resolve_library_book_paths(
        tmp_path / "lib", author="Автор", title="Название", source_path=src
    )
    assert out_p == book_dir / "Название_fixed.fb2"
    assert bak_p == book_dir / "backup" / "book.fb2"


def test_library_paths_ext_param_keeps_book_dir(tmp_path):
    src = tmp_path / "src" / "book.docx"
    src.parent.mkdir()
    src.write_text("x", encoding="utf-8")
    lib = tmp_path / "lib"
    d_fb2, o_fb2, _ = resolve_library_book_paths(lib, author="А", title="Т", source_path=src)
    d_epub, o_epub, _ = resolve_library_book_paths(lib, author="А", title="Т", source_path=src, ext=".epub")
    d_azw3, o_azw3, _ = resolve_library_book_paths(lib, author="А", title="Т", source_path=src, ext="azw3")
    assert d_fb2 == d_epub == d_azw3
    assert o_epub.suffix == ".epub" and o_azw3.suffix == ".azw3"
    assert o_fb2.stem == o_epub.stem == o_azw3.stem


def test_library_entry_out_format_derived_for_old_records(tmp_path):
    store = LibraryStore(tmp_path / "data")
    old = tmp_path / "lib" / "a_fixed.fb2"
    new = tmp_path / "lib" / "b_fixed.epub"
    old.parent.mkdir(parents=True)
    old.write_text("x", encoding="utf-8")
    new.write_text("x", encoding="utf-8")
    # Запись без поля out_format (как в индексе до мультиформатности)
    store.upsert_entry({"id": "lib_old", "output_path": str(old), "status": "done"})
    store.upsert_entry({"id": "lib_new", "output_path": str(new), "out_format": "epub", "status": "done"})
    store.upsert_entry({"id": "lib_empty", "status": "done"})
    by_id = {e["id"]: e for e in store.list_entries()}
    assert by_id["lib_old"]["out_format"] == "fb2"
    assert by_id["lib_new"]["out_format"] == "epub"
    assert by_id["lib_empty"]["out_format"] == "fb2"


def test_library_entry_work_exists_flag(tmp_path):
    store = LibraryStore(tmp_path / "data")
    work = store.work_copy_path("lib_x")
    assert work.parent == tmp_path / "data" / "work"
    assert work.name == "lib_x.fb2"
    store.upsert_entry({"id": "lib_x", "work_path": str(work), "status": "done"})
    assert store.get_entry("lib_x")["work_exists"] is False
    work.parent.mkdir(parents=True)
    work.write_text("<FictionBook/>", encoding="utf-8")
    assert store.get_entry("lib_x")["work_exists"] is True


def test_work_copy_path_is_sanitized(tmp_path):
    store = LibraryStore(tmp_path / "data")
    p = store.work_copy_path("..\\..\\evil/id")
    assert p.parent == tmp_path / "data" / "work"
    assert ".." not in p.name and "/" not in p.name and "\\" not in p.name
