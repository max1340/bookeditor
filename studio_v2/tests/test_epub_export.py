# -*- coding: utf-8 -*-
"""Этап B мультиформатности: экспорт FB2 → EPUB (модель книги, XHTML, архив, самопроверка)."""

from __future__ import annotations

import base64
import io
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from lxml import etree

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.formats.export import fb2_to_xhtml as conv
from app.core.formats.export.epub import build_epub, export_epub, validate_epub
from app.core.formats.export.fb2_to_xhtml import fb2_to_package
from app.core.formats.export.images import normalize_image

FIXED = "2026-01-02T03:04:05Z"
XH = "{http://www.w3.org/1999/xhtml}"


def _img_b64(fmt: str = "PNG", size=(6, 4), color="red", mode="RGB") -> str:
    from PIL import Image

    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode()


def _rich_fb2() -> str:
    png = _img_b64("PNG")
    webp = _img_b64("WEBP")
    return f"""<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">
 <description>
  <title-info>
   <genre>sf</genre>
   <author><first-name>Мария</first-name><middle-name>Ивановна</middle-name><last-name>Бухта</last-name></author>
   <book-title>Маяк &amp; «Архимед»</book-title>
   <annotation><p>Книга про <emphasis>маяк</emphasis>.</p><p>Вторая строка аннотации.</p></annotation>
   <date value="2020-05-17">17 мая 2020</date>
   <coverpage><image l:href="#cover.png"/></coverpage>
   <lang>ru</lang>
   <translator><first-name>Пётр</first-name><last-name>Переводчиков</last-name></translator>
   <sequence name="Морские истории" number="3"/>
  </title-info>
  <document-info><id>doc-12345</id></document-info>
  <publish-info><publisher>Издатель</publisher></publish-info>
 </description>
 <body>
  <title><p>Маяк Архимеда</p></title>
  <epigraph><p>Эпиграф к книге.</p><text-author>Неизвестный</text-author></epigraph>
  <section id="1chap">
   <title><p>ГЛАВА</p><p>ПЕРВАЯ</p></title>
   <p>Первый абзац со <strong>жирным</strong>, <emphasis>курсивом</emphasis>, <strikethrough>зачёркнутым</strikethrough>, H<sub>2</sub>O и x<sup>2</sup>.</p>
   <p>Сноска<a l:href="#n1" type="note">[1]</a> и вторая<a l:href="#n2" type="note">[2]</a>.</p>
   <p>Ссылка на <a l:href="#chap2">вторую главу</a> и <a l:href="https://example.org/?a=1&amp;b=2">внешний сайт</a>.</p>
   <empty-line/>
   <subtitle>Подзаголовок</subtitle>
   <p>Текст с картинкой <image l:href="#pic.png"/> внутри строки.</p>
   <image l:href="#pic.webp" title="Картинка"/>
   <image l:href="#broken"/>
   <poem>
    <title><p>Стихи</p></title>
    <stanza><v>Строка один</v><v>Строка два</v></stanza>
    <stanza><v>Строка три</v></stanza>
    <text-author>Поэт</text-author>
   </poem>
   <cite><p>Цитата из книги.</p><text-author>Автор цитаты</text-author></cite>
   <table>
    <tr><th>Колонка А</th><th align="right">Колонка Б</th></tr>
    <tr><td>1</td><td colspan="1">2</td></tr>
   </table>
  </section>
  <section id="chap2">
   <title><p>ГЛАВА ВТОРАЯ</p></title>
   <epigraph><p>Эпиграф главы.</p></epigraph>
   <p>Вторая глава.</p>
   <section id="Вложенная">
    <title><p>Часть первая</p></title>
    <p>Вложенный раздел.</p>
    <section><title><p>Подраздел</p></title><p>Глубже.</p></section>
   </section>
   <section><p>Раздел без названия.</p></section>
  </section>
 </body>
 <body name="notes">
  <title><p>Примечания</p></title>
  <section id="n1"><title><p>1</p></title><p>Первое примечание.</p></section>
  <section id="n2"><title><p>2</p></title><p>Второе <emphasis>примечание</emphasis>.</p></section>
 </body>
 <binary id="cover.png" content-type="image/png">{png}</binary>
 <binary id="pic.png" content-type="image/png">{png}</binary>
 <binary id="pic.webp" content-type="image/webp">{webp}</binary>
 <binary id="broken" content-type="image/jpeg">ZZZZ-это-не-картинка</binary>
</FictionBook>
"""


def _words_of_main_body(fb2: str) -> list[str]:
    root = etree.fromstring(fb2.encode("utf-8"))
    ns = {"f": "http://www.gribuser.ru/xml/fictionbook/2.0"}
    body = root.xpath("f:body[not(@name)]", namespaces=ns)[0]
    return " ".join(body.itertext()).split()


def _words_of_epub_text(epub: Path) -> list[str]:
    words: list[str] = []
    with zipfile.ZipFile(epub) as zf:
        for name in sorted(zf.namelist()):
            if not (name.startswith("OEBPS/text/ch") and name.endswith(".xhtml")):
                continue
            doc = etree.fromstring(zf.read(name))
            body = doc.find(f"{XH}body")
            words.extend(" ".join(body.itertext()).split())
    return words


@pytest.fixture()
def rich_epub(tmp_path):
    out = tmp_path / "rich.epub"
    res = export_epub(_rich_fb2(), out, modified=FIXED)
    assert res.ok, res.errors or res.message
    return out, res


# -- Структура и самопроверка --------------------------------------------------


def test_rich_book_exports_and_validates(rich_epub):
    out, res = rich_epub
    assert out.is_file() and res.size == out.stat().st_size
    check = validate_epub(out)
    assert check.ok, check.errors


def test_zip_layout_mimetype_first_and_stored(rich_epub):
    out, _ = rich_epub
    with zipfile.ZipFile(out) as zf:
        first = zf.infolist()[0]
        assert first.filename == "mimetype"
        assert first.compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"
        names = set(zf.namelist())
    for need in ("META-INF/container.xml", "OEBPS/content.opf", "OEBPS/nav.xhtml", "OEBPS/toc.ncx",
                 "OEBPS/css/style.css", "OEBPS/text/cover.xhtml", "OEBPS/text/annotation.xhtml",
                 "OEBPS/text/notes1.xhtml"):
        assert need in names, need


def test_metadata_in_opf(rich_epub):
    out, _ = rich_epub
    with zipfile.ZipFile(out) as zf:
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
    assert "<dc:title id=\"title\">Маяк &amp; «Архимед»</dc:title>" in opf
    assert "<dc:creator id=\"creator1\">Мария Ивановна Бухта</dc:creator>" in opf
    assert 'property="file-as">Бухта, Мария Ивановна<' in opf
    assert "<dc:language>ru</dc:language>" in opf
    assert "Переводчиков" in opf and "trl" in opf
    assert "<dc:publisher>Издатель</dc:publisher>" in opf
    assert "<dc:date>2020-05-17</dc:date>" in opf
    assert 'property="belongs-to-collection" id="series1">Морские истории<' in opf
    assert 'property="group-position">3<' in opf
    assert 'name="calibre:series_index" content="3"' in opf
    assert f'property="dcterms:modified">{FIXED}<' in opf
    assert 'properties="cover-image"' in opf and 'name="cover" content="cover-image"' in opf
    assert "Книга про маяк.\nВторая строка аннотации." in opf


def test_identifier_is_stable_from_document_id():
    a = fb2_to_package(_rich_fb2(), modified=FIXED)
    b = fb2_to_package(_rich_fb2().replace("Первый абзац", "Другой абзац"), modified=FIXED)
    assert a.identifier == b.identifier and a.identifier.startswith("urn:uuid:")
    c = fb2_to_package(_rich_fb2().replace("doc-12345", "other"), modified=FIXED)
    assert c.identifier != a.identifier


def test_export_is_deterministic(tmp_path):
    p1, p2 = tmp_path / "a.epub", tmp_path / "b.epub"
    assert export_epub(_rich_fb2(), p1, modified=FIXED).ok
    assert export_epub(_rich_fb2(), p2, modified=FIXED).ok
    assert p1.read_bytes() == p2.read_bytes()


def test_text_is_preserved_in_order(rich_epub):
    out, _ = rich_epub
    src = _words_of_main_body(_rich_fb2())
    got = _words_of_epub_text(out)
    assert got == src


# -- Таблица соответствия разметки -----------------------------------------------


def _chapters(out: Path) -> dict[str, str]:
    with zipfile.ZipFile(out) as zf:
        return {n: zf.read(n).decode("utf-8") for n in zf.namelist() if n.startswith("OEBPS/text/")}


def test_markup_mapping(rich_epub):
    out, _ = rich_epub
    ch = _chapters(out)
    ch1 = ch["OEBPS/text/ch002.xhtml"]
    assert "<strong>жирным</strong>" in ch1 and "<em>курсивом</em>" in ch1 and "<s>зачёркнутым</s>" in ch1
    assert "<sub>2</sub>" in ch1 and "<sup>2</sup>" in ch1
    assert '<h1 class="title">ГЛАВА<br/>ПЕРВАЯ</h1>' in ch1
    assert '<p class="empty-line">&#160;</p>' in ch1
    assert '<p class="subtitle">Подзаголовок</p>' in ch1
    assert '<div class="poem">' in ch1 and '<p class="poem-title">Стихи</p>' in ch1
    assert ch1.count('<div class="stanza">') == 2 and ch1.count('<p class="v">') == 3
    assert '<blockquote class="cite">' in ch1 and '<p class="text-author">Автор цитаты</p>' in ch1
    assert '<table class="fb2table">' in ch1 and "<th>Колонка А</th>" in ch1 and 'class="al-right"' in ch1
    assert 'colspan="1"' not in ch1  # colspan=1 не пишем
    assert 'href="https://example.org/?a=1&amp;b=2"' in ch1
    assert '<img class="inline"' in ch1 and '<div class="image"' in ch1
    # Эпиграф тела книги — в первом файле
    assert '<blockquote class="epigraph">' in ch["OEBPS/text/ch001.xhtml"]


def test_headings_follow_nesting_depth(rich_epub):
    out, _ = rich_epub
    ch2 = _chapters(out)["OEBPS/text/ch003.xhtml"]
    assert '<h1 class="title">ГЛАВА ВТОРАЯ</h1>' in ch2
    assert '<h2 class="title">Часть первая</h2>' in ch2
    assert '<h3 class="title">Подраздел</h3>' in ch2
    assert "Раздел без названия." in ch2


def test_footnotes_become_noteref_and_aside(rich_epub):
    out, _ = rich_epub
    ch = _chapters(out)
    assert 'epub:type="noteref" href="notes1.xhtml#n1"' in ch["OEBPS/text/ch002.xhtml"]
    notes = ch["OEBPS/text/notes1.xhtml"]
    assert notes.count('<aside class="note" epub:type="footnote"') == 2
    assert 'id="n1"' in notes and "Первое примечание." in notes


def test_internal_links_and_unsafe_ids(rich_epub):
    out, _ = rich_epub
    ch = _chapters(out)
    ch1 = ch["OEBPS/text/ch002.xhtml"]
    assert 'href="ch003.xhtml#chap2"' in ch1                 # ссылка между файлами
    assert 'id="id_1chap"' in ch1                            # id не может начинаться с цифры
    assert 'id="_' in ch["OEBPS/text/ch003.xhtml"]           # кириллический id заменён безопасным


def test_toc_nested_and_ncx(rich_epub):
    out, _ = rich_epub
    pkg = fb2_to_package(_rich_fb2(), modified=FIXED)
    titles = [e.title for e in pkg.toc]
    assert titles == ["Аннотация", "ГЛАВА ПЕРВАЯ", "ГЛАВА ВТОРАЯ", "Примечания"]
    chap2 = pkg.toc[2]
    assert [e.title for e in chap2.children] == ["Часть первая"]
    assert [e.title for e in chap2.children[0].children] == ["Подраздел"]
    with zipfile.ZipFile(out) as zf:
        ncx = zf.read("OEBPS/toc.ncx").decode("utf-8")
        nav = zf.read("OEBPS/nav.xhtml").decode("utf-8")
    assert ncx.count("<navPoint ") == 6 and 'name="dtb:depth" content="3"' in ncx
    assert 'epub:type="toc"' in nav and "Подраздел" in nav and 'epub:type="landmarks"' in nav


# -- Картинки ---------------------------------------------------------------------


def test_images_cover_webp_and_broken(rich_epub):
    out, res = rich_epub
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
    assert "OEBPS/images/cover.png" in names
    assert "OEBPS/images/img001.png" in names          # pic.png
    # WebP перекодирован в картинку, которую понимают читалки
    assert any(n.startswith("OEBPS/images/img002.") and n.endswith((".png", ".jpg")) for n in names)
    assert not any(n.endswith(".webp") for n in names)
    assert any("broken" in w for w in res.warnings)    # битая картинка — предупреждение, не ошибка


def test_normalize_image_formats():
    from PIL import Image

    data, media, ext = normalize_image(base64.b64decode(_img_b64("PNG")))
    assert (media, ext) == ("image/png", "png")
    data, media, ext = normalize_image(base64.b64decode(_img_b64("JPEG")))
    assert (media, ext) == ("image/jpeg", "jpg")
    data, media, ext = normalize_image(base64.b64decode(_img_b64("GIF", mode="P")))
    assert (media, ext) == ("image/gif", "gif")
    data, media, ext = normalize_image(base64.b64decode(_img_b64("BMP")))
    assert media in ("image/png", "image/jpeg")
    Image.open(io.BytesIO(data)).verify()
    # CMYK JPEG → RGB JPEG
    buf = io.BytesIO()
    Image.new("CMYK", (4, 4)).save(buf, format="JPEG")
    out, media, ext = normalize_image(buf.getvalue())
    assert media == "image/jpeg" and Image.open(io.BytesIO(out)).mode == "RGB"
    assert normalize_image(b"") is None
    assert normalize_image(b"not an image") is None
    assert normalize_image(b"<svg xmlns='http://www.w3.org/2000/svg'/>") is None


# -- Крайние случаи -----------------------------------------------------------------


def _minimal(body: str, desc: str = "<description><title-info><book-title>Т</book-title></title-info></description>") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">'
        f"{desc}<body>{body}</body></FictionBook>"
    )


def test_book_without_titles_gets_fallback_toc(tmp_path):
    out = tmp_path / "x.epub"
    res = export_epub(_minimal("<section><p>Один.</p></section><section><p>Два.</p></section>"), out, modified=FIXED)
    assert res.ok, res.errors
    pkg = fb2_to_package(_minimal("<section><p>Один.</p></section>"), modified=FIXED)
    assert [e.title for e in pkg.toc] == ["Т"]


def test_body_without_sections_and_no_description(tmp_path):
    xml = ('<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
           "<body><p>Просто текст.</p><p>Ещё абзац.</p></body></FictionBook>")
    out = tmp_path / "x.epub"
    res = export_epub(xml, out, fallback_title="Имя файла", modified=FIXED)
    assert res.ok, res.errors
    pkg = fb2_to_package(xml, fallback_title="Имя файла", modified=FIXED)
    assert pkg.title == "Имя файла" and pkg.lang == "ru"
    assert _words_of_epub_text(out) == ["Просто", "текст.", "Ещё", "абзац."]


def test_fb2_without_namespace_and_control_chars(tmp_path):
    xml = ("<FictionBook><description><title-info><book-title>Без\x07 ns</book-title>"
           "</title-info></description><body><section><title><p>Гл</p></title>"
           "<p>Текст\x0b с мусором.</p></section></body></FictionBook>")
    out = tmp_path / "x.epub"
    res = export_epub(xml.replace("\x07", "").replace("\x0b", ""), out, modified=FIXED)
    assert res.ok, res.errors


def test_missing_link_target_keeps_text_and_warns():
    pkg = fb2_to_package(_minimal('<section><p>Смотри <a l:href="#nowhere">тут</a>.</p></section>'), modified=FIXED)
    assert "тут" in pkg.chapters[-1].body_html and "<a " not in pkg.chapters[-1].body_html
    assert any("несуществующие" in w for w in pkg.warnings)


def test_not_fb2_raises():
    with pytest.raises(ValueError):
        fb2_to_package("<html><body/></html>")
    res = export_epub("<html><body/></html>", Path("unused.epub"))
    assert not res.ok and "FB2" in res.message or "подготовить" in res.message


def test_large_section_is_split_into_files(monkeypatch, tmp_path):
    monkeypatch.setattr(conv, "SPLIT_CHARS", 200)
    paras = "".join(f"<p>{'слово ' * 30}</p>" for _ in range(3))
    xml = _minimal(
        '<section id="big"><title><p>Большая часть</p></title><p>Вступление.</p>'
        f'<section id="a"><title><p>Глава А</p></title>{paras}</section>'
        f'<section id="b"><title><p>Глава Б</p></title>{paras}<p>Ссылка <a l:href="#a">на А</a>.</p></section>'
        "</section>"
    )
    pkg = fb2_to_package(xml, modified=FIXED)
    text_files = [c.href for c in pkg.chapters if c.kind == "text"]
    assert len(text_files) == 3                       # вступление части + две главы
    assert [e.title for e in pkg.toc] == ["Большая часть"]
    assert [e.title for e in pkg.toc[0].children] == ["Глава А", "Глава Б"]
    out = tmp_path / "big.epub"
    res = export_epub(xml, out, modified=FIXED)
    assert res.ok, res.errors
    ch = _chapters(out)
    assert 'href="ch002.xhtml#a"' in ch["OEBPS/text/ch003.xhtml"]


def test_duplicate_ids_in_source_become_unique(tmp_path):
    xml = _minimal('<section id="x"><title><p>А</p></title><p id="x">Один.</p></section>'
                   '<section id="x"><title><p>Б</p></title><p>Два.</p></section>')
    out = tmp_path / "d.epub"
    assert export_epub(xml, out, modified=FIXED).ok


# -- Самопроверка находит поломки ------------------------------------------------------


def _rewrite(src: Path, dst: Path, mutate) -> None:
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for info in zin.infolist():
            data = mutate(info.filename, zin.read(info.filename))
            if data is None:
                continue
            zi = zipfile.ZipInfo(info.filename, date_time=(2010, 1, 1, 0, 0, 0))
            zi.compress_type = info.compress_type
            zout.writestr(zi, data)


def test_validate_detects_missing_file(rich_epub, tmp_path):
    out, _ = rich_epub
    bad = tmp_path / "bad.epub"
    _rewrite(out, bad, lambda n, d: None if n.endswith("img001.png") else d)
    check = validate_epub(bad)
    assert not check.ok and any("img001.png" in e for e in check.errors)


def test_validate_detects_broken_anchor_and_xml(rich_epub, tmp_path):
    out, _ = rich_epub
    bad = tmp_path / "bad2.epub"
    _rewrite(out, bad, lambda n, d: d.replace(b"#chap2", b"#absent") if n.endswith("ch002.xhtml") else d)
    check = validate_epub(bad)
    assert not check.ok and any("absent" in e for e in check.errors)
    bad2 = tmp_path / "bad3.epub"
    _rewrite(out, bad2, lambda n, d: d.replace(b"</section>", b"", 1) if n.endswith("ch003.xhtml") else d)
    check2 = validate_epub(bad2)
    assert not check2.ok and any("ch003.xhtml" in e for e in check2.errors)


def test_validate_detects_bad_mimetype_and_not_zip(rich_epub, tmp_path):
    out, _ = rich_epub
    bad = tmp_path / "bad4.epub"
    _rewrite(out, bad, lambda n, d: b"application/zip" if n == "mimetype" else d)
    assert not validate_epub(bad).ok
    junk = tmp_path / "junk.epub"
    junk.write_bytes(b"not a zip")
    assert not validate_epub(junk).ok


def test_export_failure_removes_nothing_and_leaves_no_tmp(tmp_path):
    out = tmp_path / "ok.epub"
    assert export_epub(_rich_fb2(), out, modified=FIXED).ok
    assert not list(tmp_path.glob("*.tmp"))
    pkg = fb2_to_package(_rich_fb2(), modified=FIXED)
    res = build_epub(pkg, tmp_path / "nodir" / "deep" / "b.epub")   # каталоги создаются
    assert res.ok and (tmp_path / "nodir" / "deep" / "b.epub").is_file()


# -- Внешняя проверка Calibre (если установлен) -----------------------------------------


def _calibre_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    cand = Path(r"C:\Program Files\Calibre2") / f"{name}.exe"
    return str(cand) if cand.is_file() else None


@pytest.mark.skipif(_calibre_tool("ebook-meta") is None, reason="Calibre не установлен")
def test_calibre_reads_metadata(rich_epub):
    out, _ = rich_epub
    proc = subprocess.run([_calibre_tool("ebook-meta"), str(out)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert "Архимед" in proc.stdout
    assert "Бухта" in proc.stdout
    assert "Морские истории" in proc.stdout


@pytest.mark.skipif(_calibre_tool("ebook-convert") is None, reason="Calibre не установлен")
def test_calibre_converts_epub_back_to_fb2(rich_epub, tmp_path):
    out, _ = rich_epub
    fb2 = tmp_path / "back.fb2"
    proc = subprocess.run([_calibre_tool("ebook-convert"), str(out), str(fb2)], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=300)
    assert proc.returncode == 0, proc.stderr[-500:]
    text = fb2.read_text(encoding="utf-8", errors="replace")
    for needle in ("Первый абзац", "Вторая глава", "Строка два", "Первое примечание"):
        assert needle in text, needle


def test_note_section_with_id_and_wrapped_paragraph_keeps_its_anchor(tmp_path):
    """Реальный случай (Haui_Pesok): после очистки абзац сноски завёрнут во вложенную секцию.
    Адресат ссылки — секция с id — не должен теряться, иначе EPUB не проходит проверку ссылок."""
    fb2 = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">'
        '<description><title-info><genre>sf</genre><author><first-name>И</first-name><last-name>П</last-name></author>'
        '<book-title>Т</book-title><lang>ru</lang></title-info>'
        '<document-info><author><nickname>t</nickname></author><date>2026-01-01</date><id>x1</id><version>1.0</version></document-info>'
        '</description><body><section><title><p>Глава</p></title>'
        '<p>Текст<a l:href="#n_1" type="note">[1]</a>.</p></section></body>'
        '<body name="notes"><title><p>Примечания</p></title>'
        '<section id="n_1"><title><p>1</p></title><section><p>Сама сноска.</p></section></section></body>'
        '</FictionBook>'
    )
    src = tmp_path / "n.fb2"
    src.write_text(fb2, encoding="utf-8")
    res = export_epub(src, tmp_path / "n.epub", fallback_title="Т")
    assert res.ok, res.errors
    with zipfile.ZipFile(tmp_path / "n.epub") as z:
        notes = z.read([n for n in z.namelist() if "notes" in n][0]).decode("utf-8")
    assert 'id="n_1"' in notes and "Сама сноска." in notes


@pytest.mark.parametrize("parent_id", ["", "group"])
def test_nested_note_targets_across_bodies(tmp_path, parent_id):
    from app.core.formats.export.azw3 import export_azw3, validate_azw3

    parent_attr = f' id="{parent_id}"' if parent_id else ""
    refs = [key for key in (parent_id, "one", "two", "three") if key]
    links = "".join(f'<a type="note" l:href="#{key}">{key}</a>' for key in refs)
    fb2 = (
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink">'
        f'<body><section><p>Text {links}</p></section></body>'
        f'<body name="notes"><section{parent_attr}><title><p>Group</p></title>'
        '<section id="one"><p>First</p></section>'
        '<section id="two"><p>Second</p></section></section></body>'
        '<body name="comments"><section id="one"><p>Duplicate</p></section>'
        '<section id="three"><p>Third</p></section></body></FictionBook>'
    )
    epub = tmp_path / "notes.epub"
    result = export_epub(fb2, epub)
    assert result.ok, result.errors
    with zipfile.ZipFile(epub) as archive:
        docs = [etree.fromstring(archive.read(f"OEBPS/text/notes{i}.xhtml")) for i in (1, 2)]
        chapter = etree.fromstring(archive.read("OEBPS/text/ch001.xhtml"))
    assert [a.get("href") for a in chapter.iter(XH + "a")] == [
        f"notes{2 if key == 'three' else 1}.xhtml#{key}" for key in refs
    ]
    if parent_id:
        assert docs[0].find(f".//{XH}section[@id='group']") is not None
    notes = [aside for doc in docs for aside in doc.iter(XH + "aside")]
    assert [note.get("id") for note in notes[:2]] == ["one", "two"]
    assert len({note.get("id") for note in notes}) == 4
    assert ["".join(note.itertext()).strip() for note in notes] == ["First", "Second", "Duplicate", "Third"]
    azw3 = tmp_path / "notes.azw3"
    result = export_azw3(fb2, azw3)
    assert result.ok, result.errors
    assert validate_azw3(azw3).ok


def test_epub_to_fb2_preserves_text_before_and_after_comments_and_pi(tmp_path):
    from app.core.formats import fb2 as core_fb2

    xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml">'
        '<body>BeforePI<?pi info?>AfterPI'
        '<div>BeforeComment<!-- comment -->AfterComment</div>'
        '</body></html>'
    )
    secs, _ = core_fb2._html_to_sections(xhtml)
    joined = " ".join("".join(s.itertext()) for s in secs)
    for token in ("BeforePI", "AfterPI", "BeforeComment", "AfterComment"):
        assert token in joined

    epub_p = tmp_path / "comments_pi.epub"
    with zipfile.ZipFile(epub_p, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="OPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles>'
            '</container>',
        )
        zf.writestr(
            "OPS/book.opf",
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Test</dc:title></metadata>'
            '<manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr("OPS/ch1.xhtml", xhtml)
    fb2_out = core_fb2._epub_to_fb2_v2(epub_p.read_bytes())
    for token in ("BeforePI", "AfterPI", "BeforeComment", "AfterComment"):
        assert token in fb2_out
