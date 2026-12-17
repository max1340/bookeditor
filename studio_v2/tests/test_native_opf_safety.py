"""Изменения OPF локальны даже при нестандартном оформлении XML."""

import sys
from pathlib import Path

import pytest
from lxml import etree

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (1, 0)]
from test_epub_native import F, _opf, _proj, make_epub, patch_opf_metadata


def _raw(body):
    return ('\ufeff<p:package xmlns:p="http://www.idpf.org/2007/opf" '
            'xmlns:d="http://purl.org/dc/elements/1.1/" xmlns:x="urn:foreign">'
            f'<p:metadata>{body}</p:metadata></p:package>').encode()


def test_only_real_dc_elements_change():
    other = ('<!-- <d:title>fake</d:title><d:creator/> -->'
             '<d:description><![CDATA[<d:title>fake</d:title></p:metadata>]]></d:description>'
             '<x:title>foreign</x:title><d:creator/>')
    raw = _raw(other + """<d:title x:t="a>b"><![CDATA[old]]></d:title>"""
               """<d:creator x:file-as="foreign" p:file-as='old'>old</d:creator>""")
    out, written = patch_opf_metadata(raw, {"title": "a & b"}, creators=["", "O'Neil"])
    assert written == ["title", "author2"]
    assert out == raw.replace(b"[old]", b"[a & b]").replace(b"'old'>old", b"'O&apos;Neil'>O'Neil")


def test_empty_creator_and_refinement():
    raw = _raw('<d:creator id="a"/><d:creator>other</d:creator>'
               '<p:meta refines="#a" property="file-as">old</p:meta>')
    out, written = patch_opf_metadata(raw, {}, creators=["A B"])
    assert written == ["author"]
    assert out == raw.replace(b'"a"/>', b'"a">A B</d:creator>').replace(b"old", b"B, A")


OTHER = ('<p:meta property="belongs-to-collection" id="c">Set</p:meta>'
         '<p:meta property="collection-type" refines="#c">set</p:meta>'
         '<p:meta property="group-position" refines="#c">3</p:meta>')
SERIES = ('<p:meta property="belongs-to-collection" id="s">Cycle</p:meta>'
          '<p:meta property="collection-type" refines="#s">series</p:meta>')


def test_edit_only_selected_collection():
    raw = _raw(OTHER + SERIES + SERIES.replace('"s"', '"z"').replace('#s', '#z'))
    out, written = patch_opf_metadata(raw, {"series": ("New", "1,5")})
    assert written == ["series"]
    assert out == raw.replace(b"Cycle", b"New", 1).replace(
        b"</p:metadata>", b'<p:meta refines="#s" property="group-position">1.5</p:meta>\n  </p:metadata>')
    out, _ = patch_opf_metadata(out, {"series": ("New", "")})
    assert out == raw.replace(b"Cycle", b"New", 1).replace(b"</p:metadata>", b"\n  </p:metadata>")
    assert patch_opf_metadata(out, {"series": ("", "")})[0] == out.replace(
        SERIES.replace("Cycle", "New").encode(), b"")


def test_calibre_quotes_index_and_removal():
    raw = _raw(OTHER + """<p:meta name="calibre:series" x:a=">" content='Old'/>""")
    out, _ = patch_opf_metadata(raw, {"series": ("""O'Neil "1" """, "2")})
    assert b"content='O&apos;Neil &quot;1&quot;'" in out
    assert b'<p:meta name="calibre:series_index" content="2.0"/>' in out
    assert OTHER.encode() in out
    assert b"series_index" not in patch_opf_metadata(out, {"series": ("Name", "")})[0]
    assert patch_opf_metadata(out, {"series": ("", "")})[0] == _raw(OTHER + "\n  ")


def test_new_group_position_gets_unique_reference():
    raw = _raw('<d:title id="series0">A</d:title><p:meta property="belongs-to-collection">B</p:meta>')
    out, _ = patch_opf_metadata(raw, {"series": ("B", "2")})
    title, coll, pos = etree.fromstring(out)[0]
    assert coll.get("id") != title.get("id")
    assert pos.get("refines") == "#" + coll.get("id")


def test_explicit_series_takes_precedence_over_untyped_collection():
    raw = _raw('<p:meta property="belongs-to-collection">Set</p:meta>' + SERIES)
    out, _ = patch_opf_metadata(raw, {"series": ("New", "")})
    assert out == raw.replace(b"Cycle", b"New")


def test_ambiguous_reference_is_not_edited():
    raw = _raw(SERIES + SERIES)
    assert patch_opf_metadata(raw, {"series": ("New", "3")}) == (raw, [])


@pytest.mark.parametrize("body", ["text<!--more-->tail", "<x:b>text</x:b>"])
def test_mixed_content_is_not_destroyed(body):
    raw = _raw(f"<d:title>{body}</d:title>")
    assert patch_opf_metadata(raw, {"title": "New"}) == (raw, [])


def test_fractional_projection(tmp_path):
    extra = '<meta name="calibre:series" content="S"/><meta name="calibre:series_index" content="2.50"/>'
    _, root = _proj(make_epub(tmp_path / "book.epub", opf=_opf(extra=extra)))
    assert next(root.iter(f"{F}sequence")).get("number") == "2.5"


def test_mixed_series_schemas_update_and_delete():
    raw = _raw(
        OTHER
        + SERIES
        + '<p:meta refines="#s" property="group-position">1</p:meta>'
        + '<p:meta name="calibre:series" content="Cycle"/>'
        + '<p:meta name="calibre:series_index" content="1.0"/>'
    )
    out, written = patch_opf_metadata(raw, {"series": ("New Cycle", "2,5")})
    assert written == ["series"]
    assert b"New Cycle" in out
    assert b">2.5<" in out
    assert b'content="2.5"' in out
    assert b">Cycle<" not in out
    assert b'content="Cycle"' not in out
    # Удаление номера убирает и group-position, и calibre:series_index
    out_no_num, _ = patch_opf_metadata(out, {"series": ("New Cycle", "")})
    assert b"group-position" in out_no_num  # из OTHER
    assert b'refines="#s" property="group-position"' not in out_no_num
    assert b"calibre:series_index" not in out_no_num
    assert OTHER.encode() in out_no_num
    # Явная очистка удаляет обе схемы серии, сохраняя чужой набор OTHER
    cleared, _ = patch_opf_metadata(out_no_num, {"series": ("", "")})
    assert b"New Cycle" not in cleared
    assert b"calibre:series" not in cleared
    assert OTHER.encode() in cleared


def test_explicit_clear_vs_missing_data_and_pseudonym_file_as():
    raw = _raw('<d:creator id="c" p:file-as="Old">Old</d:creator>'
               '<p:meta refines="#c" property="file-as">Old</p:meta>'
               '<p:meta name="calibre:series" content="Keep"/>')
    # Отсутствие series в changes или placeholder не трогают серию
    out_same, w1 = patch_opf_metadata(raw, {}, creators=["Madonna"])
    assert w1 == ["author"]
    assert b'content="Keep"' in out_same
    assert b'file-as="Madonna"' in out_same
    assert b'property="file-as">Madonna<' in out_same


def test_nickname_fallback_in_root_meta_view(tmp_path):
    from app.core.formats.epub_native.projection import root_meta_view

    fb2_root = etree.fromstring(
        f'<FictionBook xmlns="{F[1:-1]}"><description><title-info>'
        f'<book-title>T</book-title><author><nickname>Nick</nickname></author>'
        f'<sequence name="Ser" number="2,5"/></title-info></description><body/></FictionBook>'.encode()
    )
    meta = root_meta_view(fb2_root)
    assert meta["title"] == "T"
    assert meta["series"] == ("Ser", "2.5")
    assert meta["authors"] == ["Nick"]


def test_confirm_metadata_and_revert_after_restart_native_epub(tmp_path, monkeypatch):
    from app.core.formats import fb2_meta
    from app.core.formats.epub_native import EpubArchive, parse_opf
    from app.server.state import StudioService

    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FB2_STUDIO_NO_WEB", "1")
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    src = make_epub(
        tmp_path / "9_Zona_dremlet.epub",
        opf=_opf(title="9_Zona_dremlet", creator="Иван Петров",
                 extra='<meta name="calibre:series" content="Старая"/><meta name="calibre:series_index" content="1.0"/>'),
    )
    import time

    svc = StudioService()
    svc.save_settings({"library_dir": str(lib_dir), "epub_native": True, "output_format": "epub", "metadata_review_on_save": "ask"})
    res_add = svc.add_paths([str(src)])
    item_id = res_add["added_ids"][0]
    svc.start_processing({"fix_encoding": True, "fix_structure": True, "fix_typography": True, "use_ai": False, "save_mode": "sidecar"})
    deadline = time.monotonic() + 15.0
    while svc._running and time.monotonic() < deadline:
        time.sleep(0.05)
    prop = svc.get_metadata_proposal(item_id)
    assert prop["needs_review"] is True
    out = svc.confirm_metadata_and_save(
        item_id, prop["token"],
        {"title": "Зона дремлет", "author": "Пётр Сидоров", "series": "Новая", "series_no": 4},
        "sidecar",
    )
    assert out["ok"] is True
    assert out["metadata"]["file_written"] is True
    out_epub = Path(out["path"])
    with EpubArchive.open(out_epub) as arch:
        md = parse_opf(arch).metadata
        assert md.title == "Зона дремлет"
        assert md.creators[0].text == "Пётр Сидоров"
        assert md.series == "Новая"
        assert md.series_index in ("4", "4.0")

    # Имитируем перезапуск и вызываем «Вернуть исходные»
    svc2 = StudioService()
    svc2.save_settings({"library_dir": str(lib_dir), "epub_native": True, "output_format": "epub"})
    entry_id = svc2._library.list_entries()[0]["id"]
    rev = svc2.revert_metadata_fix(entry_id)
    assert rev["ok"] is True
    entry = svc2._library.get_entry(entry_id)
    assert entry.get("unsaved") is True
    opened = svc2.open_from_library(entry_id)
    assert opened["ok"] is True
    assert svc2._items_by_id[opened["active_id"]]["_unsaved"] is True
    # Повторное сохранение переписывает OPF обратно к исходным метаданным и снимает unsaved
    saved = svc2.save_item_edits(opened["active_id"], None, "sidecar")
    assert saved["ok"] is True, saved
    with EpubArchive.open(out_epub) as arch:
        md2 = parse_opf(arch).metadata
        assert md2.title == "9_Zona_dremlet"
        assert md2.creators[0].text == "Иван Петров"
        assert md2.series == "Старая"
    assert not svc2._library.get_entry(entry_id).get("unsaved")
