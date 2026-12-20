# -*- coding: utf-8 -*-
"""Регрессионные тесты раздела G: привязка n:ref, причины пропуска и восстановление."""

from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core.formats import epub_native  # noqa: E402
from test_epub_native_pipeline import _process, bridge, epub, make_epub  # noqa: E402


def test_footnote_digit_protection_and_localized_reason(bridge, epub):
    ch1 = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<body><p>Текст со сноской<a epub:type="noteref" href="#n1">1</a> и  пробелом.</p></body></html>'
    )
    make_epub(epub, ch1=ch1)
    iid, item = _process(bridge, epub)
    assert item["status"] == "done"

    # Ручная замена цифры сноски 1 -> 2 остаётся в истории как native_skipped с reason_text.
    modified = item["editor_xml"].replace("сноской1", "сноской2")
    assert modified != item["editor_xml"]
    res = bridge.save_item_edits(iid, modified)
    assert res["ok"] is True
    assert res.get("native_skipped")
    skip = res["native_skipped"][0]
    assert skip["reason"] == "protected"
    assert "ссылки" in skip["reason_text"] or "сноски" in skip["reason_text"]
    assert "сноской1" in item["editor_xml"]


def test_native_ref_survives_p_idx_shift_and_pending_card_is_rejected(bridge, epub):
    from test_epub_native import CH1

    make_epub(epub, ch1=CH1.replace("Вторая   строка", '<a href="#n1">Он сказал "привет" ...</a>'))
    iid, item = _process(bridge, epub)
    # Имитируем сдвиг p_idx после склейки (p_idx больше не совпадает, но native_ref остался).
    card = next(c for c in item["edits"] if c.get("native_skipped"))
    assert card["native_ref"]
    card["p_idx"] = 9999
    card["decision"] = "pending"
    card.pop("native_skipped", None)

    applied = bridge._apply_native_skipped_to_item(
        item,
        [{"ref": card["native_ref"], "chapter": card["chapter"], "reason": "protected", "p_idx": 1}],
    )
    assert applied == 1
    assert card["decision"] == "rejected"
    assert card["revertible"] is False
    assert card["native_skipped"]["reason"] == "protected"
    assert card["native_skipped"]["reason_text"]


def test_save_preserves_other_manual_edits(bridge, epub):
    iid, item = _process(bridge, epub)
    # Одно изменение в обычном тексте, другое — в защищённой сноске.
    modified = item["editor_xml"].replace("Обычный абзац.", "Исправленный абзац.").replace("ушёл1", "ушёл2")
    res = bridge.save_item_edits(iid, modified)
    assert res["ok"] and res["native_skipped"]
    assert "Исправленный абзац." in item["editor_xml"]
    assert "ушёл1" in item["editor_xml"]
    assert "ушёл2" not in item["editor_xml"]

    res_ok = bridge.save_item_edits(iid, None)
    assert res_ok["ok"] is True
    with zipfile.ZipFile(res_ok["path"], "r") as zf:
        xhtmls = [n for n in zf.namelist() if n.endswith(".xhtml") or n.endswith(".html")]
        ch_bytes = "\n".join(zf.read(n).decode("utf-8", "replace") for n in xhtmls)
        assert "Исправленный абзац." in ch_bytes


def test_dracula_ellipsis_preserves_italic_period():
    from app.core.formats.epub_native.xhtml import extract_blocks, plan_patch, apply_patches

    doc = "<p><i>29 September, morning.</i>.... Last night, at a little before ten.</p>"
    block, = extract_blocks(doc)
    plan = plan_patch(block, block.text.replace(".....", "..."))
    assert plan.ok
    assert apply_patches(doc, plan.patches) == doc.replace("</i>....", "</i>..")

    protected, = extract_blocks(doc.replace("<i>", '<a href="#note">').replace("</i>", "</a>"))
    assert not plan_patch(protected, protected.text.replace(".....", "...")).ok


def test_transfer_inside_styled_word_and_protect_link():
    from app.core.formats.epub_native.xhtml import extract_blocks, plan_patch, apply_patches

    doc = '<p>ab<i>cd</i>ef <a href="#n">123</a> last</p>'
    block, = extract_blocks(doc)
    plan = plan_patch(block, "aXYdef 456 next")
    assert plan.reason == "protected"
    assert plan.retained == "aXYdef 123 next"
    assert apply_patches(doc, plan.patches) == '<p>aX<i>Yd</i>ef <a href="#n">123</a> next</p>'


def test_preflight_only_rejects_protected_card(bridge, epub):
    from app.core.formats.epub_native.writer import _parse_projection
    iid, item = _process(bridge, epub, finalize=False)
    para = next(p for p in _parse_projection(item["editor_xml"]).iter() if "ушёл1" in (p.text or ""))
    ref = para.get(epub_native.ATTR_REF)
    edits = []
    for cid, src, dst in [("safe", "вернулся", "прибыл"), ("link", "ушёл1", "ушёл2")]:
        edits.append(dict(id=cid, before=para.text, after=para.text.replace(src, dst),
                          native_ref=ref, p_idx=1, span_before=src, span_after=dst,
                          decision="pending", revertible=True))
        item["_applied_decisions"][cid] = "pending"
    item["edits"].extend(edits)
    bridge._preflight_native_cards(item)
    assert edits[0]["decision"] == "pending"
    assert edits[1]["decision"] == "rejected" and edits[1]["native_skipped"]["reason"] == "protected"
    assert bridge.accept_edits_batch(iid, ["safe", "link"])["updated"] == 1
    result = bridge.finalize_item(iid)
    assert result["ok"] and result["native_skipped"]
    with zipfile.ZipFile(result["path"]) as z:
        chapter = z.read("OEBPS/text/ch1.xhtml").decode()
    assert "<em>прибыл</em>" in chapter and "<sup>1</sup>" in chapter


def test_same_paragraph_conflict_batch_and_reopen(bridge, epub):
    iid, item = _process(bridge, epub, finalize=False)
    xml = item["editor_xml"].replace("ушёл1", "ушёл2").replace("вернулся", "прибыл")
    assert bridge.live_edit_xml(iid, xml)["ok"]
    result = bridge.finalize_all_ready(only_ids={iid})
    assert result["saved"] == 1 and result["failed"] == 0
    assert result["results"][0]["native_skipped_count"] == 1
    with zipfile.ZipFile(item["save_target"]) as z:
        chapter = z.read("OEBPS/text/ch1.xhtml").decode()
    assert "<em>прибыл</em>" in chapter and "<sup>1</sup>" in chapter
    bridge.remove_item(iid)
    reopened = bridge.open_from_library(item["library_id"])
    other = bridge._items_by_id[reopened["review_item"]["id"]]
    assert "ушёл1" in other["editor_xml"] and "прибыл" in other["editor_xml"]
    assert any(c.get("native_skipped") and "ушёл2" in c["after"] for c in other["edits"])


@pytest.mark.parametrize("name", ["en_dracula", "en_moby_dick", "en_sherlock_holmes_adventures"])
def test_real_epub_same_paragraph(bridge, tmp_path, name):
    source = STUDIO_DIR.parent / "test_books" / "real" / (name + ".epub")
    if not source.exists():
        pytest.skip("Optional Gutenberg fixtures")
    copy = Path(shutil.copy(source, tmp_path))
    iid, item = _process(bridge, copy, finalize=False)
    xml = item["editor_xml"]
    assert "www.gutenberg.org" in xml and "This eBook is" in xml
    xml = xml.replace("This eBook is", "This edition is", 1).replace("www.gutenberg.org", "www.gutenberg.xyz", 1)
    xml = xml.replace("morning.....", "morning...")
    result = bridge.save_item_edits(iid, xml)
    assert result["ok"] and result["native_skipped"]
    assert "This edition is" in item["editor_xml"] and "www.gutenberg.xyz" not in item["editor_xml"]
    with zipfile.ZipFile(copy) as orig, zipfile.ZipFile(result["path"]) as saved:
        assert saved.testzip() is None
        first = next(n for n in orig.namelist() if n.endswith(".html") and b"This eBook is" in orig.read(n))
        assert b"This edition is" in saved.read(first)
        assert b"www.gutenberg.org" in saved.read(first) and b"www.gutenberg.xyz" not in saved.read(first)
        for n in orig.namelist():
            if n.endswith((".html", ".xhtml")):
                from app.core.formats.epub_native.xhtml import tag_skeleton
                assert tag_skeleton(orig.read(n).decode()) == tag_skeleton(saved.read(n).decode())
        if name == "en_dracula":
            assert any(b"morning.</i>.. Last" in saved.read(n) for n in saved.namelist())
    assert source.read_bytes() == copy.read_bytes()


def test_mixed_card_keeps_safe_part_for_review(bridge, epub):
    from app.core.formats.epub_native.writer import _parse_projection
    iid, item = _process(bridge, epub, finalize=False)
    para = next(p for p in _parse_projection(item["editor_xml"]).iter() if "ушёл1" in (p.text or ""))
    proposed = para.text.replace("ушёл1", "ушёл2").replace("вернулся", "прибыл")
    card = dict(id="mixed", before=para.text, after=proposed, span_before=para.text,
                span_after=proposed, native_ref=para.get(epub_native.ATTR_REF),
                p_idx=1, decision="pending", revertible=True)
    item["edits"].append(card)
    item["_applied_decisions"]["mixed"] = "pending"
    bridge._preflight_native_cards(item)
    assert card["decision"] == "pending" and "ушёл1" in card["after"] and "прибыл" in card["after"]
    assert any(c.get("native_skipped") and c["after"] == proposed for c in item["edits"])
    result = bridge.finalize_item(iid, pending_action="accept")
    assert result["ok"]
    with zipfile.ZipFile(result["path"]) as z:
        chapter = z.read("OEBPS/text/ch1.xhtml").decode()
    assert "<em>прибыл</em>" in chapter and "<sup>1</sup>" in chapter


def test_conflicting_replacement_cannot_leave_half_a_word():
    from app.core.formats.epub_native.xhtml import extract_blocks, plan_patch, apply_patches

    doc = '<p>First <em>mis</em>take last.</p>'
    block, = extract_blocks(doc)
    plan = plan_patch(block, 'Next correction end.')
    assert plan.reason == "crosses_markup"
    assert plan.retained == "Next mistake end."
    assert apply_patches(doc, plan.patches) == '<p>Next <em>mis</em>take end.</p>'
