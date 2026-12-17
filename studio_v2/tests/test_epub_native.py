# -*- coding: utf-8 -*-
"""Нативный контур EPUB → EPUB: архив, OPF, XHTML-патч, проекция, сборка (см. PLAN-native-epub.md)."""

from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

import pytest
from lxml import etree

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.formats.epub_native import (  # noqa: E402
    ATTR_MERGED, ATTR_REF, EpubArchive, NativeEpubDocument, NativeEpubError, find_baseline,
    parse_opf, patch_opf_metadata, write_native_epub,
)
from app.core.formats.epub_native import xhtml as X  # noqa: E402
from app.core.formats.fb2 import F  # noqa: E402

CH1 = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
    '<head><title>Гл. 1</title><link rel="stylesheet" href="../css/style.css"/></head>'
    '<body><h1 id="c1">Глава первая</h1>\n'
    '<p class="first">Он сказал -- «привет»  и ушёл<a epub:type="noteref" href="#n1"><sup>1</sup></a>, '
    'но <em>вернулся</em> позже.<br/>Конец &amp; начало.</p>\n'
    '<p>Вторая   строка\n  с переносом.</p>\n'
    '<aside id="n1" epub:type="footnote"><p>Примечание автора.</p></aside>\n'
    '<!-- комментарий -->\n'
    '</body></html>'
)
CH2 = (
    '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Гл. 2</title></head>'
    '<body><h1>Глава вторая</h1>'
    '<p>Это предложение разор-</p><p>вано на два абзаца.</p><p>Обычный абзац.</p></body></html>'
)
NAV = (
    '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body>'
    '<nav epub:type="toc"><ol><li><a href="text/ch1.xhtml">Первая</a></li>'
    '<li><a href="text/ch2.xhtml">Вторая</a></li></ol></nav></body></html>'
)
NCX = (
    '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><navMap>'
    '<navPoint id="a"><navLabel><text>Первая</text></navLabel><content src="text/ch1.xhtml"/></navPoint>'
    '</navMap></ncx>'
)


def _opf(title="Тестовая книга", creator="Иван Петров", extra=""):
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">\n'
        '  <dc:identifier id="id">urn:uuid:1</dc:identifier>\n'
        f'  <dc:title>{title}</dc:title>\n'
        f'  <dc:creator opf:file-as="Петров, Иван">{creator}</dc:creator>\n'
        '  <dc:language>ru</dc:language>\n'
        '  <meta name="cover" content="cover"/>\n'
        f'{extra}</metadata>'
        '<manifest>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
        '<item id="c1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="c2" href="text/ch2.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="css" href="css/style.css" media-type="text/css"/>'
        '<item id="cover" href="img/cover.png" media-type="image/png" properties="cover-image"/>'
        '<item id="font" href="fonts/f.otf" media-type="application/vnd.ms-opentype"/>'
        '</manifest><spine toc="ncx"><itemref idref="c1"/><itemref idref="c2"/></spine></package>'
    )


def _png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 6), "blue").save(buf, format="PNG")
    return buf.getvalue()


FONT = bytes(range(256)) * 8


def make_epub(path: Path, *, opf: str | None = None, ch1: str = CH1, ch2: str = CH2,
              container: str | None = None, extra: dict | None = None, mimetype_first=True) -> Path:
    files = {
        "META-INF/container.xml": container if container is not None else (
            '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
            '</rootfiles></container>'),
        "OEBPS/content.opf": opf if opf is not None else _opf(),
        "OEBPS/nav.xhtml": NAV, "OEBPS/toc.ncx": NCX,
        "OEBPS/text/ch1.xhtml": ch1, "OEBPS/text/ch2.xhtml": ch2,
        "OEBPS/css/style.css": "p.first{text-indent:1em}",
        "OEBPS/img/cover.png": _png(), "OEBPS/fonts/f.otf": FONT,
    }
    files.update(extra or {})
    with zipfile.ZipFile(path, "w") as z:
        if mimetype_first:
            zi = zipfile.ZipInfo("mimetype")
            zi.compress_type = zipfile.ZIP_STORED
            z.writestr(zi, b"application/epub+zip")
        for name, data in files.items():
            z.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
    return path


def _proj(epub: Path):
    doc = NativeEpubDocument.load(epub)
    return doc, doc.projection.tree.getroot()


def _ps(root):
    return {p.get(ATTR_REF): p for p in root.iter(f"{F}p") if p.get(ATTR_REF)}


# ---------------------------------------------------------------------------
# XHTML: токенизатор и точечный патч
# ---------------------------------------------------------------------------

def test_blocks_skip_nav_and_notes_footnote_link_is_protected():
    blocks = X.extract_blocks(CH1)
    texts = [b.text for b in blocks]
    assert texts[0] == "Глава первая"
    assert "Он сказал -- «привет» и ушёл1, но вернулся позже.\nКонец & начало." == texts[1]
    assert texts[2] == "Вторая строка с переносом."          # пробелы и переводы строк свёрнуты
    assert [s.protected for s in blocks[1].slots][1] is True    # «1» внутри <a>
    assert X.extract_blocks(NAV) == []                           # nav epub:type=toc не правится


def test_patch_keeps_markup_entities_and_formatting_byte_for_byte():
    b = X.extract_blocks(CH1)[1]
    plan = X.plan_patch(b, b.text.replace(" -- ", " — ").replace("«привет»  ", "«привет» "))
    assert plan.ok
    new = X.apply_patches(CH1, plan.patches)
    assert X.tag_skeleton(new) == X.tag_skeleton(CH1)
    assert 'class="first"' in new and "&amp; начало" in new and "<!-- комментарий -->" in new
    assert " — «привет»" in new
    p2 = X.extract_blocks(CH1)[2]
    assert "Вторая   строка\n  с переносом." in new           # нетронутый блок не переформатирован


def test_patch_inside_footnote_link_or_across_markup_is_refused():
    b = X.extract_blocks(CH1)[1]
    assert X.plan_patch(b, b.text.replace("1,", "2,")).reason == "protected"
    crossing = b.text.replace("ся по", "ЩЮ")           # один hunk через границу <em>…</em>
    assert X.plan_patch(b, crossing).reason == "crosses_markup"


def test_non_utf_document_uses_numeric_refs_for_unencodable_chars():
    raw = '<html><body><p>Цена - 5 рублей</p></body></html>'.encode("cp1251")
    text, enc, _ = X.decode_document(raw)
    assert enc == "cp1251"
    b = X.extract_blocks(text)[0]
    plan = X.plan_patch(b, "Цена — 5 рублей ✓", encoding=enc)
    out = X.apply_patches(text, plan.patches)
    out.encode(enc)  # не падает
    assert "&#x2713;" in out


# ---------------------------------------------------------------------------
# Архив и OPF
# ---------------------------------------------------------------------------

def test_container_lookup_is_case_insensitive_and_falls_back_to_any_opf(tmp_path):
    p = make_epub(tmp_path / "a.epub")
    with zipfile.ZipFile(p) as z:
        data = {i.filename: z.read(i) for i in z.infolist()}
    data["meta-inf/container.xml"] = data.pop("META-INF/container.xml")
    q = tmp_path / "b.epub"
    with zipfile.ZipFile(q, "w") as z:
        for k, v in data.items():
            z.writestr(k, v)
    with EpubArchive.open(q) as arch:
        assert arch.opf_member == "OEBPS/content.opf"
    r = make_epub(tmp_path / "c.epub", container="<broken")
    with EpubArchive.open(r) as arch:
        assert arch.opf_member == "OEBPS/content.opf"
        assert any(i.code == "container_fallback" for i in arch.issues)


def test_opf_parses_manifest_spine_cover_and_survives_broken_items(tmp_path):
    bad = _opf(extra="").replace('<itemref idref="c2"/>', '<itemref idref="c2"/><itemref idref="ghost"/>')
    bad = bad.replace('</manifest>', '<item id="gone" href="../../etc/x.xhtml" media-type="application/xhtml+xml"/></manifest>')
    bad = bad.replace('<itemref idref="ghost"/>', '<itemref idref="ghost"/><itemref idref="gone"/>')
    p = make_epub(tmp_path / "x.epub", opf=bad)
    with EpubArchive.open(p) as arch:
        opf = parse_opf(arch)
    assert [i.member for i in opf.spine] == ["OEBPS/text/ch1.xhtml", "OEBPS/text/ch2.xhtml"]
    assert opf.cover_member == "OEBPS/img/cover.png"
    assert opf.nav_member == "OEBPS/nav.xhtml" and opf.ncx_member == "OEBPS/toc.ncx"
    assert {i.code for i in opf.issues} == {"spine_item_missing"}


def test_unsafe_hrefs_never_resolve_outside_archive(tmp_path):
    p = make_epub(tmp_path / "x.epub", extra={"../evil.txt": "x"})
    with EpubArchive.open(p) as arch:
        assert arch.resolve("OEBPS", "../../evil.txt") is None
        assert arch.resolve("OEBPS", "text/ch1.xhtml#a") == "OEBPS/text/ch1.xhtml"
        assert any(i.code == "unsafe_path" for i in arch.issues)


def test_not_zip_and_drm_are_import_errors_but_font_obfuscation_is_fine(tmp_path):
    junk = tmp_path / "j.epub"
    junk.write_bytes(b"not a zip")
    with pytest.raises(NativeEpubError) as e:
        EpubArchive.open(junk)
    assert e.value.code == "not_zip"

    enc = ('<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
           'xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData>'
           '<enc:EncryptionMethod Algorithm="{alg}"/></enc:EncryptedData></encryption>')
    ok = make_epub(tmp_path / "f.epub", extra={"META-INF/encryption.xml": enc.format(alg="http://www.idpf.org/2008/embedding")})
    EpubArchive.open(ok).close()
    drm = make_epub(tmp_path / "d.epub", extra={"META-INF/encryption.xml": enc.format(alg="http://www.w3.org/2001/04/xmlenc#aes128-cbc")})
    with pytest.raises(NativeEpubError) as e2:
        EpubArchive.open(drm)
    assert e2.value.code == "drm"


def test_opf_patch_only_touches_changed_fields_and_ignores_placeholders():
    raw = _opf().encode("utf-8")
    new, written = patch_opf_metadata(raw, {"title": "Новое &amp; имя"}, creators=["Пётр Сидоров"])
    s = new.decode("utf-8")
    assert written == ["title", "author"]
    assert "<dc:title>Новое &amp;amp; имя</dc:title>" in s
    assert 'opf:file-as="Сидоров, Пётр">Пётр Сидоров</dc:creator>' in s
    assert s.replace("Новое &amp;amp; имя", "Тестовая книга").replace("Пётр Сидоров", "Иван Петров") \
        .replace("Сидоров, Пётр", "Петров, Иван") == raw.decode("utf-8")
    same, none = patch_opf_metadata(raw, {"title": "Unknown", "description": ""}, creators=["Неизвестен"])
    assert same == raw and none == []
    inserted, w = patch_opf_metadata(raw, {"description": "Аннотация"})
    assert w == ["description"] and b"<dc:description>" in inserted


# ---------------------------------------------------------------------------
# Проекция и сборка
# ---------------------------------------------------------------------------

def test_projection_has_refs_chapters_cover_and_metadata(tmp_path):
    doc, root = _proj(make_epub(tmp_path / "a.epub"))
    refs = _ps(root)
    assert "0.1" in refs and refs["0.1"].text.startswith("Он сказал")
    titles = [" ".join(t.itertext()) for t in root.iter(f"{F}title")]
    assert "Первая" in titles and "Вторая" in titles       # подписи из NCX/nav
    assert root.find(f".//{F}binary") is not None            # обложка для библиотеки
    assert doc.metadata()["title"] == "Тестовая книга"
    assert doc.metadata()["last_name"] == "Петров"


def test_unchanged_projection_reproduces_identical_epub_members(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    doc = NativeEpubDocument.load(src)
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub", fallback_title="a")
    assert res.ok and res.changed_blocks == 0 and not res.metadata_written
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(tmp_path / "out.epub") as b:
        assert b.namelist()[0] == "mimetype"
        assert b.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        assert sorted(a.namelist()) == sorted(b.namelist())
        for n in a.namelist():
            assert a.read(n) == b.read(n), n


def test_edit_is_written_into_chapter_only_and_resources_stay_identical(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    doc, root = _proj(src)
    p = _ps(root)["0.1"]
    p.text = p.text.replace(" -- ", " — ")
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub", fallback_title="a")
    assert res.ok and res.changed_blocks == 1
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(tmp_path / "out.epub") as b:
        changed = [n for n in a.namelist() if a.read(n) != b.read(n)]
        assert changed == ["OEBPS/text/ch1.xhtml"]
        new = b.read("OEBPS/text/ch1.xhtml").decode()
        assert X.tag_skeleton(new) == X.tag_skeleton(CH1)
        assert 'epub:type="noteref" href="#n1"><sup>1</sup></a>' in new
        assert "ушёл" in new and " — «привет»" in new


def test_unmappable_edit_is_skipped_and_reported(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    doc, root = _proj(src)
    p = _ps(root)["0.1"]
    p.text = p.text.replace("ушёл1,", "ушёл2,")        # правка внутри сноски
    ok = _ps(root)["0.2"]
    ok.text = ok.text.replace("переносом", "переводом")
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    assert res.ok and res.changed_blocks == 1
    assert [s.reason for s in res.skipped] == ["protected"]
    with zipfile.ZipFile(tmp_path / "out.epub") as z:
        s = z.read("OEBPS/text/ch1.xhtml").decode()
    assert "<sup>1</sup>" in s and "переводом" in s


def test_metadata_written_only_when_changed_and_not_placeholder(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    doc, root = _proj(src)
    root.find(f".//{F}book-title").text = "Другое название"
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "o1.epub")
    assert res.metadata_written == ("title",)
    with zipfile.ZipFile(tmp_path / "o1.epub") as z:
        assert "<dc:title>Другое название</dc:title>" in z.read("OEBPS/content.opf").decode()
    doc, root = _proj(src)
    root.find(f".//{F}book-title").text = "Unknown"
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "o2.epub")
    assert res.metadata_written == ()


def test_hyphen_merge_removes_right_block_only_when_safe(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    doc, root = _proj(src)
    ps = _ps(root)
    left, right = ps["1.1"], ps["1.2"]
    left.text = "Это предложение разорвано на два абзаца."
    left.set(ATTR_MERGED, "1.2")
    right.getparent().remove(right)
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    assert res.ok and res.merged_blocks == 1 and not res.skipped
    with zipfile.ZipFile(tmp_path / "out.epub") as z:
        s = z.read("OEBPS/text/ch2.xhtml").decode()
    assert "<p>Это предложение разорвано на два абзаца.</p><p>Обычный абзац.</p>" in s

    # правый блок с атрибутом id склеивать нельзя: остаётся как был, правка откатывается
    ch2 = CH2.replace("<p>вано на два абзаца.</p>", '<p id="x">вано на два абзаца.</p>')
    src2 = make_epub(tmp_path / "b.epub", ch2=ch2)
    doc, root = _proj(src2)
    ps = _ps(root)
    ps["1.1"].text = "Это предложение разорвано на два абзаца."
    ps["1.1"].set(ATTR_MERGED, "1.2")
    ps["1.2"].getparent().remove(ps["1.2"])
    res = write_native_epub(src2, doc.projection_xml(), tmp_path / "out2.epub")
    assert [s.reason for s in res.skipped] == ["merge_unsafe"]
    from app.core.formats.epub_native import revert_skipped
    assert revert_skipped(root, list(res.skipped)) == 1
    assert _ps(root)["1.1"].text == "Это предложение разор-" and "1.2" in _ps(root)


def test_failed_build_never_touches_existing_target(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    target = tmp_path / "keep.epub"
    target.write_bytes(b"previous result")
    res = write_native_epub(tmp_path / "missing.epub", "<x/>", target)
    assert not res.ok
    assert target.read_bytes() == b"previous result"
    assert not (tmp_path / "keep.epub.part").exists()


def test_mimetype_is_repaired_and_reported(tmp_path):
    src = make_epub(tmp_path / "a.epub", mimetype_first=False)
    doc = NativeEpubDocument.load(src)
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    assert res.ok and any(i.code == "mimetype_fixed" for i in res.issues)
    with zipfile.ZipFile(tmp_path / "out.epub") as z:
        assert z.namelist()[0] == "mimetype" and z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED


def test_find_baseline_matches_by_sha(tmp_path):
    from app.core.formats.epub_native import file_sha256

    a = make_epub(tmp_path / "a.epub")
    b = tmp_path / "b.epub"
    b.write_bytes(b"other")
    assert find_baseline([b, a], file_sha256(a)) == a
    assert find_baseline([b], file_sha256(a)) is None


# ---------------------------------------------------------------------------
# Находки ревью (Opus): имена, кодировка, структура проекции, подпись
# ---------------------------------------------------------------------------

def _clear_utf8_flag(path: Path) -> None:
    """Имитирует ZIP, где имена в UTF-8, но флаг 0x800 не выставлен (так пишут многие утилиты)."""
    data = bytearray(path.read_bytes())
    for sig, off in ((b"PK\x03\x04", 7), (b"PK\x01\x02", 9)):
        i = data.find(sig)
        while i != -1:
            data[i + off] &= ~0x08 & 0xFF
            i = data.find(sig, i + 4)
    path.write_bytes(bytes(data))


def test_utf8_member_names_without_flag_survive_the_round_trip(tmp_path):
    src = make_epub(tmp_path / "a.epub", extra={"OEBPS/img/обложка.png": _png_bytes()})
    _clear_utf8_flag(src)
    doc, root = _proj(src)
    p = _ps(root)["0.2"]
    p.text = p.text.replace("переносом", "переводом")
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    assert res.ok, res.message
    with zipfile.ZipFile(tmp_path / "out.epub") as z:
        assert "OEBPS/img/обложка.png" in z.namelist()


def _png_bytes() -> bytes:
    from test_epub_native import _png
    return _png()


def test_lying_meta_charset_does_not_corrupt_utf8_chapter(tmp_path):
    ch = ('<html xmlns="http://www.w3.org/1999/xhtml"><head><meta charset="iso-8859-1"/></head>'
          '<body><p>Привет, "мир" и ещё текст.</p></body></html>').encode("utf-8")
    text, enc, _ = X.decode_document(ch)
    assert enc == "utf-8" and "Привет" in text
    src = make_epub(tmp_path / "a.epub", ch1=ch.decode("utf-8"))
    doc, root = _proj(src)
    p = _ps(root)["0.0"]
    p.text = p.text.replace('"мир"', "«мир»")
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    assert res.ok
    with zipfile.ZipFile(tmp_path / "out.epub") as z:
        assert "«мир»" in z.read("OEBPS/text/ch1.xhtml").decode("utf-8")


def test_broken_projection_is_refused_not_silently_merged(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    # продублированный абзац
    doc, root = _proj(src)
    p = _ps(root)["0.1"]
    import copy
    p.addnext(copy.deepcopy(p))
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out1.epub")
    assert not res.ok and "projection_broken" in res.errors and not (tmp_path / "out1.epub").exists()
    # абзац без привязки (разделили абзац в редакторе)
    doc, root = _proj(src)
    p = _ps(root)["0.1"]
    extra = etree.Element(f"{F}p")
    extra.text = "Вторая половина."
    p.addnext(extra)
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out2.epub")
    assert not res.ok and "projection_broken" in res.errors


def test_deleted_paragraph_stays_in_file_and_comes_back_on_screen(tmp_path):
    from app.core.formats.epub_native import revert_skipped
    src = make_epub(tmp_path / "a.epub")
    doc, root = _proj(src)
    gone = _ps(root)["1.3"]
    gone.getparent().remove(gone)
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    assert res.ok and [s.reason for s in res.skipped] == ["removed"]
    with zipfile.ZipFile(tmp_path / "out.epub") as z:
        assert "Обычный абзац." in z.read("OEBPS/text/ch2.xhtml").decode("utf-8")
    assert revert_skipped(root, list(res.skipped)) == 1
    assert "1.3" in _ps(root) and _ps(root)["1.3"].text == "Обычный абзац."


def test_stale_projection_signature_is_refused(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    doc, root = _proj(src)
    root.set(f"{{{ATTR_REF.split('}')[0][1:]}}}sig", "deadbeef")
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    assert not res.ok and "projection_stale" in res.errors


def test_deleting_text_after_br_is_not_swallowed_as_a_line_break_change():
    doc = '<p>foo<br/>bar baz</p>'
    b = X.extract_blocks(doc)[0]
    assert b.text == "foo\nbar baz"
    plan = X.plan_patch(b, "foo baz")
    assert not plan.ok or any(r != "" for _s, _e, r in plan.patches) or plan.patches
    # чистая замена переноса пробелом — не правка текста
    assert X.plan_patch(b, "foo bar baz").patches == []


def test_edit_cutting_through_two_char_entity_is_refused():
    doc = "<p>a&NotEqualTilde;b и текст</p>"
    b = X.extract_blocks(doc)[0]
    plan = X.plan_patch(b, b.text.replace("\u0338", "X"))
    assert not plan.ok and plan.reason == "crosses_markup"
    # префикс html5 — не сущность
    b2 = X.extract_blocks("<p>x &copyright; y</p>")[0]
    assert b2.text == "x &copyright; y"


def test_huge_archive_is_refused(tmp_path, monkeypatch):
    from app.core.formats.epub_native import archive as A
    src = make_epub(tmp_path / "a.epub")
    monkeypatch.setattr(A, "MAX_TOTAL_BYTES", 100)
    with pytest.raises(NativeEpubError) as ei:
        EpubArchive.open(src)
    assert ei.value.code == "too_big"


def test_chapter_title_labels_are_not_file_content(tmp_path):
    """<title><p> — подпись главы из оглавления; её правка ничего не пишет в файл и не ломает сохранение,
    а настоящий заголовок главы (h1) — обычный блок с привязкой и правится как текст."""
    src = make_epub(tmp_path / "a.epub")
    doc, root = _proj(src)
    t = root.find(f".//{F}section/{F}title/{F}p")
    t.text = "Совсем другая подпись"
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    assert res.ok and res.changed_blocks == 0 and not res.skipped
    h1 = _ps(root)["0.0"]
    assert h1.text == "Глава первая"
    h1.text = "Глава первая."
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out2.epub")
    assert res.ok and res.changed_blocks == 1


def test_duplicate_archive_members_are_refused_for_native_mode(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("OEBPS/css/style.css", "p{color:red}")
    with pytest.raises(NativeEpubError) as ei:
        EpubArchive.open(src)
    assert ei.value.code == "duplicate_member"


# ---------------------------------------------------------------------------
# Серия и метаданные OPF (находка №10)
# ---------------------------------------------------------------------------

def _opf_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        return z.read("OEBPS/content.opf").decode("utf-8")


def _set_series(root, name: str, number: str = "") -> None:
    ti = next(iter(root.iter(f"{F}title-info")))
    seq = ti.find(f"{F}sequence")
    if seq is None:
        seq = etree.SubElement(ti, f"{F}sequence")
    seq.set("name", name)
    if number:
        seq.set("number", number)


def test_series_is_added_to_opf_as_calibre_pair(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    doc, root = _proj(src)
    _set_series(root, "Зона дремлет", "9")
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    assert res.ok and "series" in res.metadata_written
    opf = _opf_text(tmp_path / "out.epub")
    assert 'name="calibre:series" content="Зона дремлет"' in opf
    assert 'name="calibre:series_index" content="9.0"' in opf
    doc2, root2 = _proj(tmp_path / "out.epub")           # после повторного открытия серия видна
    seq = next(iter(root2.iter(f"{F}sequence")))
    assert seq.get("name") == "Зона дремлет" and seq.get("number") == "9"


def test_existing_calibre_series_is_updated_in_place(tmp_path):
    extra = '  <meta name="calibre:series" content="Старая"/>\n  <meta name="calibre:series_index" content="1.0"/>\n'
    src = make_epub(tmp_path / "a.epub", opf=_opf(extra=extra))
    doc, root = _proj(src)
    seq = next(iter(root.iter(f"{F}sequence")))
    assert (seq.get("name"), seq.get("number")) == ("Старая", "1")
    seq.set("name", "Новая"); seq.set("number", "3")
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    opf = _opf_text(tmp_path / "out.epub")
    assert res.ok and opf.count("calibre:series\"") == 1
    assert 'content="Новая"' in opf and 'content="3.0"' in opf and "Старая" not in opf


def test_epub3_collection_series_is_updated(tmp_path):
    extra = ('  <meta property="belongs-to-collection" id="c1">Старая</meta>\n'
             '  <meta refines="#c1" property="collection-type">series</meta>\n'
             '  <meta refines="#c1" property="group-position">2</meta>\n')
    src = make_epub(tmp_path / "a.epub", opf=_opf(extra=extra))
    doc, root = _proj(src)
    seq = next(iter(root.iter(f"{F}sequence")))
    assert (seq.get("name"), seq.get("number")) == ("Старая", "2")
    seq.set("name", "Новая"); seq.set("number", "5")
    write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    opf = _opf_text(tmp_path / "out.epub")
    assert ">Новая</meta>" in opf and ">5</meta>" in opf and "Старая" not in opf and "calibre:series" not in opf


def test_unchanged_series_leaves_opf_byte_identical(tmp_path):
    extra = '  <meta name="calibre:series" content="Серия"/>\n  <meta name="calibre:series_index" content="1.0"/>\n'
    src = make_epub(tmp_path / "a.epub", opf=_opf(extra=extra))
    doc, root = _proj(src)
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(tmp_path / "out.epub") as b:
        assert a.read("OEBPS/content.opf") == b.read("OEBPS/content.opf")
    assert not res.metadata_written


def test_empty_dc_creator_does_not_shift_author_index(tmp_path):
    opf = _opf().replace('  <dc:language>', '  <dc:creator></dc:creator>\n  <dc:language>')
    src = make_epub(tmp_path / "a.epub", opf=opf)
    doc, root = _proj(src)
    au = next(iter(root.iter(f"{F}author")))
    au.find(f"{F}last-name").text = "Сидоров"
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    out = _opf_text(tmp_path / "out.epub")
    assert res.ok and "Сидоров" in out and out.count("<dc:creator") == 2


def test_self_closing_dc_title_does_not_swallow_following_elements(tmp_path):
    opf = _opf().replace("<dc:title>Тестовая книга</dc:title>", '<dc:title xml:lang="ru"/>')
    src = make_epub(tmp_path / "a.epub", opf=opf)
    doc, root = _proj(src)
    next(iter(root.iter(f"{F}book-title"))).text = "Новое название"
    res = write_native_epub(src, doc.projection_xml(), tmp_path / "out.epub")
    out = _opf_text(tmp_path / "out.epub")
    assert res.ok and "<dc:creator" in out and "<dc:language>ru</dc:language>" in out
    from lxml import etree as _e
    _e.fromstring(out.encode("utf-8"))                      # файл остался корректным XML
