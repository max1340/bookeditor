"""Проверки привязок проекции к исходному XHTML."""
import zipfile

import pytest
from lxml import etree

from test_epub_native import ATTR_MERGED, ATTR_REF, CH2, X, _proj, _ps, make_epub, write_native_epub
from app.core.formats.epub_native import revert_skipped


@pytest.mark.parametrize("case", ["foreign", "order", "1.2", "1.3", "0.1", "1.2,1.2", "1.2,", "1.3,1.2"])
def test_invalid_mapping_never_writes(tmp_path, case):
    src = make_epub(tmp_path / "a.epub")
    doc, root = _proj(src)
    ps = _ps(root)
    left, right = ps["1.1"], ps["1.2"]
    if case == "foreign":
        left.set(ATTR_REF, "7.1")
    elif case == "order":
        left.addprevious(right)
    else:
        left.set(ATTR_MERGED, case)
        if case != "1.2":
            for ref in ("1.2", "1.3"):
                ps[ref].getparent().remove(ps[ref])
    out = tmp_path / "out.epub"
    res = write_native_epub(src, doc.projection_xml(), out)
    assert not res.ok and "projection_broken" in res.errors and not out.exists()


def test_chain_survives_serialization(tmp_path):
    src = make_epub(tmp_path / "a.epub")
    doc, root = _proj(src)
    ps = _ps(root)
    ps["1.1"].set(ATTR_MERGED, "1.2,1.3")
    ps["1.1"].text = "Это предложение разорвано на два абзаца. Обычный абзац."
    for ref in ("1.2", "1.3"):
        ps[ref].getparent().remove(ps[ref])
    out = tmp_path / "out.epub"
    res = write_native_epub(src, doc.projection_xml(), out)
    assert res.ok and res.merged_blocks == 2
    with zipfile.ZipFile(out) as z:
        chapter = etree.fromstring(z.read("OEBPS/text/ch2.xhtml"))
    assert [p.text for p in chapter.iter("{*}p")] == [ps["1.1"].text]


@pytest.mark.parametrize("empty", [True, False])
def test_restore_original_order_and_xml_id(tmp_path, empty):
    chapter = CH2.replace("<p>вано", '<p xml:id="anchor">вано')
    src = make_epub(tmp_path / "a.epub", ch2=chapter)
    doc, root = _proj(src)
    ps = _ps(root)
    original = [(r, p.text) for r, p in ps.items()]
    if not empty:
        ps["1.1"].set(ATTR_MERGED, "1.2")
        ps["1.1"].text = "Склейка"
    for ref, p in ps.items():
        if ref.startswith("1.") and (empty or ref in ("1.2", "1.3")):
            p.getparent().remove(p)
    out = tmp_path / "out.epub"
    res = write_native_epub(src, doc.projection_xml(), out)
    assert res.ok and not res.merged_blocks
    revert_skipped(root, res.skipped)
    assert [(r, p.text) for r, p in _ps(root).items()] == original
    with zipfile.ZipFile(out) as z:
        assert z.read("OEBPS/text/ch2.xhtml") == chapter.encode()


def test_inherited_protection_unknown_entity_and_cdata():
    raw = '<a href="#x"><p>Ссылка</p></a><p>До &unknown; <![CDATA[<q>]]>после</p>'
    a, b = X.extract_blocks(raw)
    assert X.plan_patch(a, "Ссылки").reason == "protected"
    assert not X.plan_patch(b, b.text.replace("unknown", "unknownX")).ok
    patch = X.plan_patch(b, b.text.replace("после", "затем"))
    assert X.apply_patches(raw, patch.patches) == raw.replace("после", "затем")


def test_utf16be_edited_chapter_keeps_bom(tmp_path):
    raw = ("\ufeff" + CH2).encode("utf-16-be")
    src = make_epub(tmp_path / "a.epub", extra={"OEBPS/text/ch2.xhtml": raw})
    doc, root = _proj(src)
    _ps(root)["1.3"].text = "Абзац."
    out = tmp_path / "out.epub"
    assert write_native_epub(src, doc.projection_xml(), out).ok
    with zipfile.ZipFile(out) as z:
        data = z.read("OEBPS/text/ch2.xhtml")
    etree.fromstring(data)
    assert data == ("\ufeff" + CH2.replace("Обычный абзац.", "Абзац.")).encode("utf-16-be")


def test_long_repeat_and_patch_order():
    raw = "<p>" + "а" * 8000 + "</p>"
    block, = X.extract_blocks(raw)
    plan = X.plan_patch(block, block.text + "!")
    assert plan.patches == [(8003, 8003, "!")]
    assert X.apply_patches("abc", [(2, 3, "C"), (0, 1, "A"), (0, 0, "-")]) == "-AbC"
    with pytest.raises(ValueError):
        X.apply_patches("abc", [(0, 2, ""), (1, 2, "X")])
