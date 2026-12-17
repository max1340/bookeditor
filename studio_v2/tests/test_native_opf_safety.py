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
