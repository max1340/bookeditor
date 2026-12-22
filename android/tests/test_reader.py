# -*- coding: utf-8 -*-
"""Текст книги для экрана чтения: начертание, содержание, сноски и картинки из FB2 и EPUB."""

import base64
import io
import zipfile

import pytest
from lxml import etree
from PIL import Image

from test_mobile_bridge import _call, _decide, _pending, _repair, ai, book, boot, epub, reviewed  # noqa: F401


def _png(width=40, height=30, color="red"):
    out = io.BytesIO()
    Image.new("RGB", (width, height), color).save(out, "PNG")
    return out.getvalue()


def _fb2(tmp, body, extra=""):
    import reader

    root = etree.fromstring(
        f"""<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
        <description><title-info><book-title>Песок</book-title><lang>ru</lang></title-info></description>
        {body}{extra}</FictionBook>""")
    return reader.from_fb2(root, tmp)


def _part(block, span):
    raw = block["t"].encode("utf-16-le")
    return raw[span[0] * 2:span[1] * 2].decode("utf-16-le")


def test_fb2_marks_survive_and_count_in_utf16(tmp_path):
    r = _fb2(tmp_path, "<body><section><p>\u00a0 Он\n сказал 😀 <emphasis>тихо и <strong>твёрдо</strong> </emphasis> и ушёл.</p>"
                       "</section></body>")
    block = r["blocks"][0]
    assert block["t"] == "Он сказал 😀 тихо и твёрдо и ушёл."
    assert [(s[2], _part(block, s).strip()) for s in block["s"]] == [("i", "тихо и твёрдо"), ("b", "твёрдо")]
    assert (r["title"], r["lang"]) == ("Песок", "ru")


def test_fb2_contents_and_page_starts(tmp_path):
    r = _fb2(tmp_path, """<body><title><p>Хью Хауи</p><p>Песок</p></title>
        <section><title><p>Часть 1</p></title>
          <section><title><p>Глава 1</p><p>Долина</p></title><p>Раз.</p></section>
          <section><title><p>Глава 2</p></title><p>Два.</p></section></section></body>""")
    assert [b["t"] for b in r["blocks"]] == ["Хью Хауи\nПесок", "Часть 1", "Глава 1\nДолина", "Раз.", "Глава 2", "Два."]
    assert r["toc"] == [["Часть 1", 0, 1], ["Глава 1. Долина", 1, 2], ["Глава 2", 1, 4]]
    # Название части и её первая глава остаются на одной странице.
    assert r["starts"] == [0, 1, 4]


def test_fb2_note_is_a_range_and_not_a_part_of_the_text(tmp_path):
    r = _fb2(tmp_path, """<body><section><p>Начерпь<a l:href="#n1" type="note">[1]</a> и <a l:href="#nope">пусто</a>.</p>
        </section></body><body name="notes"><section id="n1"><title><p>1</p></title><p>Песок в ботинках.</p><p>Много.</p>
        </section><section id="n2"><p>Другая.</p></section></body>""")
    assert r["blocks"][0]["s"] == [[7, 10, "n", "n1"]]
    a, b = r["notes"]["n1"]
    assert [x["t"] for x in r["blocks"][a:b]] == ["1", "Песок в ботинках.", "Много."]
    assert r["main"] == 1 and r["toc"] == [["", 0, 1]]


def test_fb2_verse_quote_and_table(tmp_path):
    r = _fb2(tmp_path, """<body><section><epigraph><p>Эпиграф</p><text-author>Автор</text-author></epigraph>
        <poem><stanza><v>Строка</v><v>Вторая</v></stanza><stanza><v>Третья</v></stanza></poem><empty-line/>
        <cite><p>Цитата</p></cite><table><tr><th>А</th><td>Б</td></tr></table></section></body>""")
    assert [(b["k"], b.get("t")) for b in r["blocks"]] == [
        ("epi", "Эпиграф"), ("by", "Автор"), ("e", None), ("v", "Строка"), ("v", "Вторая"), ("e", None),
        ("v", "Третья"), ("e", None), ("cite", "Цитата"), ("row", "А | Б")]


def test_pictures_are_stored_once_and_old_ones_removed(tmp_path):
    folder = tmp_path / "img"
    folder.mkdir()
    (folder / "old").write_bytes(b"1")
    pic = base64.b64encode(_png()).decode()
    r = _fb2(folder, """<body><section><image l:href="#a"/><p>До <image l:href="#a"/> после</p><image l:href="#bad"/>
        <image l:href="#none"/></section></body>""",
             f'<binary id="a" content-type="image/png">{pic}</binary><binary id="bad" content-type="image/png">AAAA</binary>')
    assert [b["k"] for b in r["blocks"]] == ["img", "p"]
    assert (r["blocks"][0]["w"], r["blocks"][0]["h"]) == (40, 30)
    assert r["blocks"][1]["t"] == "До \ufffc после" and r["blocks"][1]["s"][0][3]["f"] == r["blocks"][0]["f"]
    assert [str(p) for p in folder.iterdir()] == [r["blocks"][0]["f"]]


def test_long_text_without_chapters_is_split(tmp_path):
    r = _fb2(tmp_path, "<body><section>" + f"<p>{'слово ' * 2000}</p>" * 30 + "</section></body>")
    assert len(r["starts"]) == 3 and r["toc"] == []


CSS = """/* .no{font-style:italic} */ .it, .x { font-style: italic } p.big{font-weight:bold;text-align:center}
.off{display:none} @media print { .plain { font-weight: bold } }"""
CH1 = """<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>x</title>
<link rel="stylesheet" type="text/css" href="../s.css"/></head><body>
<h1 id="c1"><a id="top"/>Глава&nbsp;1</h1>
<p>Он <span class="it">тихо</span> сказал<sup><a epub:type="noteref" href="notes.xhtml#n1">1</a></sup> и
<a href="ch2.xhtml#c2">дальше</a>.<br/>Строка <a href="https://example.org/">сайт</a></p>
<p class="big plain">Середина</p><p class="off">Скрыто</p><p class="plain">Обычный</p>
<ul><li>Один<ul><li>Вложен</li></ul></li></ul><ol start="3"><li>Три</li></ol>
<div><img src="../i.png" alt=""/></div><blockquote><p>Цитата</p></blockquote></body></html>"""
CH2 = """<html xmlns="http://www.w3.org/1999/xhtml"><head><title/></head><body><p>Вступление.</p><h2 id="c2">Глава 2</h2>
<p>Незакрытый <b>тег</b><p>Ещё <i>абзац</i></p></body></html>"""
NOTES = """<html xmlns="http://www.w3.org/1999/xhtml"><head><title/></head><body><p id="n1">1. Сноска.</p><p>Продолжение.</p>
<h3>Прочее</h3><p id="n2">2. Другая.</p></body></html>"""
NAV = """<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc"><ol>
<li><a href="t/ch1.xhtml">Глава 1</a><ol><li><a href="t/ch2.xhtml#c2">Глава 2</a></li></ol></li></ol></nav></body></html>"""
OPF = """<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="i">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="i">1</dc:identifier><dc:title>Песок</dc:title>
<dc:creator>Хью Хауи</dc:creator><dc:language>ru</dc:language></metadata><manifest>
<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="a" href="t/ch1.xhtml" media-type="application/xhtml+xml"/><item id="b" href="t/ch2.xhtml" media-type="application/xhtml+xml"/>
<item id="n" href="t/notes.xhtml" media-type="application/xhtml+xml"/><item id="c" href="s.css" media-type="text/css"/>
<item id="p" href="i.png" media-type="image/png"/></manifest>
<spine><itemref idref="nav"/><itemref idref="a"/><itemref idref="b"/><itemref idref="n"/></spine></package>"""


@pytest.fixture()
def rich(tmp_path):
    path = tmp_path / "rich.epub"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", """<?xml version="1.0"?><container version="1.0"
            xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="O/c.opf"
            media-type="application/oebps-package+xml"/></rootfiles></container>""")
        for name, data in {"c.opf": OPF, "nav.xhtml": NAV, "t/ch1.xhtml": CH1, "t/ch2.xhtml": CH2, "t/notes.xhtml": NOTES,
                           "s.css": CSS, "i.png": _png()}.items():
            z.writestr("O/" + name, data)
    return path


def test_epub_keeps_formatting(rich, tmp_path):
    import reader

    r = reader.from_epub(rich, tmp_path / "img")
    assert [(b["k"], b.get("t")) for b in r["blocks"]] == [
        ("h", "Глава\u00a01"), ("p", "Он тихо сказал1 и дальше.\nСтрока сайт"), ("p", "Середина"), ("p", "Обычный"),
        ("li", "•\u00a0Один"), ("li", "•\u00a0Вложен"), ("li", "3.\u00a0Три"), ("img", None), ("cite", "Цитата"),
        ("p", "Вступление."), ("h", "Глава 2"), ("p", "Незакрытый тег"), ("p", "Ещё абзац"),
        ("p", "1. Сноска."), ("p", "Продолжение."), ("h", "Прочее"), ("p", "2. Другая.")]
    marks = {(s[2], _part(r["blocks"][1], s)) for s in r["blocks"][1]["s"]}
    assert marks == {("i", "тихо"), ("sup", "1"), ("n", "1"), ("a", "дальше"), ("u", "сайт")}
    assert r["blocks"][2]["a"] == "c" and r["blocks"][2]["s"] == [[0, 8, "b"]] and "s" not in r["blocks"][3]
    assert [b["l"] for b in r["blocks"][4:7]] == [1, 2, 1]


def test_epub_contents_links_and_notes(rich, tmp_path):
    import reader

    r = reader.from_epub(rich, tmp_path / "img")
    assert r["toc"] == [["Глава 1", 0, 0], ["Глава 2", 1, 10]]
    assert r["targets"] == {"O/t/ch2.xhtml#c2": 10}
    assert r["notes"] == {"O/t/notes.xhtml#n1": [13, 15]}
    assert r["starts"] == [0, 9, 10, 13]


def test_epub_shows_accepted_edits(rich, tmp_path):
    import reader
    from app.core.formats.epub_native import NativeEpubDocument

    xml = NativeEpubDocument.load(rich).projection_xml().replace("Он тихо сказал", "Она тихо сказала")
    block = reader.from_epub(rich, tmp_path / "img", xml)["blocks"][1]
    assert block["t"].startswith("Она тихо сказала1 и")
    assert ("i", "тихо") in {(s[2], _part(block, s)) for s in block["s"]}


def _read(mod, entry, tmp_path):
    return _call(mod, "POST", f"/api/mobile/books/{entry['id']}/read", {"dir": str(tmp_path / "img")})


def test_decision_is_visible_in_the_text(reviewed, tmp_path):
    mod, entry = reviewed, {"id": reviewed.entry}
    before = _read(mod, entry, tmp_path)["blocks"]
    _decide(mod, reviewed.entry, **{_pending(mod, reviewed.entry)[0]: "accepted"})
    after = _read(mod, entry, tmp_path)["blocks"]
    assert len(before) == len(after) and before != after


@pytest.mark.parametrize("fmt", ["fb2", "epub"])
def test_ready_book_opens_after_restart(boot, request, tmp_path, fmt):
    mod = boot()
    entry = _repair(mod, request.getfixturevalue("book" if fmt == "fb2" else "epub"), fmt)
    _call(mod, "POST", f"/api/mobile/books/{entry['id']}/save", {})
    mod = boot()
    r = _read(mod, entry, tmp_path)
    assert r["ok"] and len(r["blocks"]) > 1
    assert not mod._service._items_by_id  # закрытая книга не остаётся в памяти


def test_missing_book_is_reported(boot, tmp_path):
    r = _read(boot(), {"id": "nope"}, tmp_path)
    assert r["ok"] is False and r["message"]
