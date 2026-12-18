"""Смена автора не должна стирать серию из книги, даже если старый индекс неполон."""

import json
import sys
from pathlib import Path

import pytest

TESTS_DIR = str(Path(__file__).resolve().parent)
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)
from test_draft_and_finalize_lifecycle import _bridge, _fb2, _process
from test_epub_native import _opf, make_epub
from test_native_epub_meta_only import _meta

from app.core.formats import fb2_meta, xsd
from app.core.formats.epub_native import write_metadata_only_epub

AUTHOR = "Иван Петров"
TARGET = "Иван Петровский"
SERIES = "Песчаные хроники"


def _book(tmp_path, fmt="epub"):
    svc = _bridge(tmp_path, tmp_path / "Books")
    src = tmp_path / f"book.{fmt}"
    if fmt == "epub":
        make_epub(src, opf=_opf(extra=(
            f'<meta name="calibre:series" content="{SERIES}"/>'
            '<meta name="calibre:series_index" content="2.5"/>'
        )))
    else:
        src.write_text(_fb2(first="Иван", last="Петров").replace(
            "</title-info>", f'<sequence name="{SERIES}" number="2"/></title-info>'
        ), encoding="utf-8")
    iid, item = _process(svc, src)
    return svc, iid, item["library_id"]


def _old_index(svc, fields):
    # upsert_entry сохраняет старые поля, поэтому моделируем предыдущую версию на диске.
    path = svc._library.index_path
    data = json.loads(path.read_text(encoding="utf-8"))
    entry, = data["entries"]
    entry.pop("series", None)
    entry.pop("series_no", None)
    entry.update(fields)
    path.write_text(json.dumps(data), encoding="utf-8")


def _assert_book(svc, eid, author, series=SERIES, number=2.5):
    entry = svc._library.get_entry(eid)
    out = Path(entry["output_path"])
    if out.suffix == ".epub":
        meta = _meta(out)
        assert meta.creators[0].text == author
        assert meta.series == series
        assert (float(meta.series_index) if meta.series_index else None) == number
    else:
        info = fb2_meta.read_title_info(xsd.parse_xml_text(out.read_text(encoding="utf-8")))
        assert (info["author"], info["series"], info["series_no"]) == (author, series, number)
    assert (entry["author"], entry["series"], entry["series_no"]) == (author, series, number)
    session = svc._library.load_session(eid)
    info = fb2_meta.read_title_info(xsd.parse_xml_text(session["editor_xml"]))
    assert (info["series"], info["series_no"]) == (series, number)


def test_first_draft_and_final_index(tmp_path):
    svc, iid, eid = _book(tmp_path)
    entry = svc._library.get_entry(eid)
    assert (entry.get("series"), entry.get("series_no")) == (SERIES, 2.5)
    assert svc.finalize_item(iid)["ok"]
    _assert_book(svc, eid, AUTHOR)


@pytest.mark.parametrize("fmt, fields, number", [
    ("epub", {}, 2.5),
    ("epub", {"series": SERIES, "series_no": None}, 2.5),
    ("epub", {"series": "", "series_no": 2.5}, 2.5),
    ("fb2", {}, 2),
])
def test_merge_undo_and_resave_old_index(tmp_path, fmt, fields, number):
    svc, iid, eid = _book(tmp_path, fmt)
    assert svc.finalize_item(iid)["ok"]
    _old_index(svc, fields)
    merged = svc.merge_authors([AUTHOR], TARGET)
    assert merged["ok"] and merged["updated_books"] == 1, merged
    _assert_book(svc, eid, TARGET, number=number)
    _old_index(svc, fields)
    again = _bridge(tmp_path, tmp_path / "Books")
    restored = again.unmerge_author(TARGET)
    assert restored["ok"] and restored["restored_books"] == 1, restored
    _assert_book(again, eid, AUTHOR, number=number)
    opened = again.open_from_library(eid)
    assert opened["ok"], opened
    rid = opened["active_id"]
    xml = again._items_by_id[rid]["editor_xml"].replace("Обычный абзац", "Изменённый абзац")
    saved = again.save_item_edits(rid, xml, "library")
    assert saved["ok"], saved
    _assert_book(again, eid, AUTHOR, number=number)


@pytest.mark.parametrize("restart", [False, True])
def test_old_draft_merge_before_first_finalize(tmp_path, restart):
    svc, iid, eid = _book(tmp_path)
    _old_index(svc, {})
    if restart:
        svc = _bridge(tmp_path, tmp_path / "Books")
    assert svc.merge_authors([AUTHOR], TARGET)["updated_books"] == 1
    if restart:
        iid = svc.open_from_library(eid)["active_id"]
    assert svc.finalize_item(iid)["ok"]
    _assert_book(svc, eid, TARGET)


def test_old_index_uses_current_opf_even_when_session_is_stale(tmp_path):
    svc, iid, eid = _book(tmp_path)
    assert svc.finalize_item(iid)["ok"]
    out = Path(svc._library.get_entry(eid)["output_path"])
    assert write_metadata_only_epub(out, series="Новая серия", series_no=3)["ok"]
    _old_index(svc, {"series": SERIES, "series_no": ""})
    assert svc.merge_authors([AUTHOR], TARGET)["updated_books"] == 1
    _assert_book(svc, eid, TARGET, "Новая серия", 3)
    original = svc._library.get_entry(eid)["metadata_fix"]["original"]
    assert (original["series"], original["series_no"]) == ("Новая серия", 3)


@pytest.mark.parametrize("position", ["0", "1.2345678"])
def test_epub3_position_survives_alias_and_resave(tmp_path, position):
    svc = _bridge(tmp_path, tmp_path / "Books")
    src = make_epub(tmp_path / "prequel.epub", opf=_opf(extra=(
        f'<meta property="belongs-to-collection" id="s">{SERIES}</meta>'
        '<meta refines="#s" property="collection-type">series</meta>'
        f'<meta refines="#s" property="group-position">{position}</meta>'
    )))
    iid, item = _process(svc, src)
    eid = item["library_id"]
    assert svc._library.get_entry(eid)["series_no"] == float(position)
    svc._library.author_aliases.merge([AUTHOR], TARGET)
    assert svc._apply_author_alias_after_run(item)
    assert svc.finalize_item(iid)["ok"]
    xml = item["editor_xml"].replace("Обычный абзац.", "Изменённый абзац.")
    assert svc.save_item_edits(iid, xml, "library")["ok"]
    meta = _meta(Path(item["save_target"]))
    assert meta.creators[0].text == TARGET
    assert (meta.series, meta.series_index) == (SERIES, position)
    assert svc._library.get_entry(eid)["series_no"] == float(position)


@pytest.mark.parametrize("series", [SERIES, ""])
def test_explicit_clear_survives_merge_and_undo(tmp_path, series):
    svc, iid, eid = _book(tmp_path)
    assert svc.finalize_item(iid)["ok"]
    result = svc.edit_library_book_metadata(eid, {
        "title": "Тестовая книга", "author": AUTHOR, "series": series, "series_no": "",
    })
    assert result["ok"] and result["file_written"], result
    assert svc.merge_authors([AUTHOR], TARGET)["updated_books"] == 1
    assert svc.unmerge_author(TARGET)["restored_books"] == 1
    _assert_book(svc, eid, AUTHOR, series, None)
