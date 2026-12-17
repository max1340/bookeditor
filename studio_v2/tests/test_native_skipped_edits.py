# -*- coding: utf-8 -*-
"""Регрессионные тесты раздела G: привязка n:ref, причины пропуска и восстановление."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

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

    # Ручная замена цифры сноски 1 -> 2 блокирует сохранение и возвращает native_skipped с reason_text.
    modified = item["editor_xml"].replace("сноской1", "сноской2")
    assert modified != item["editor_xml"]
    res = bridge.save_item_edits(iid, modified, "sidecar")
    assert res["ok"] is False
    assert res.get("native_skipped")
    skip = res["native_skipped"][0]
    assert skip["reason"] == "protected"
    assert "ссылки" in skip["reason_text"] or "сноски" in skip["reason_text"]
    assert "сноской2" in item["editor_xml"]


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


def test_revert_unmappable_preserves_other_manual_edits(bridge, epub):
    iid, item = _process(bridge, epub)
    # Одно изменение в обычном тексте, другое — в защищённой сноске.
    modified = item["editor_xml"].replace("Обычный абзац.", "Исправленный абзац.").replace("ушёл1", "ушёл2")
    res_fail = bridge.save_item_edits(iid, modified, "sidecar")
    assert res_fail["ok"] is False
    assert res_fail.get("native_skipped")

    res_rev = bridge.revert_unmappable_edits(iid)
    assert res_rev["ok"] is True
    assert res_rev["reverted"] == 1
    assert "Исправленный абзац." in item["editor_xml"]
    assert "ушёл1" in item["editor_xml"]
    assert "ушёл2" not in item["editor_xml"]

    res_ok = bridge.save_item_edits(iid, None, "sidecar")
    assert res_ok["ok"] is True
    with zipfile.ZipFile(res_ok["path"], "r") as zf:
        xhtmls = [n for n in zf.namelist() if n.endswith(".xhtml") or n.endswith(".html")]
        ch_bytes = "\n".join(zf.read(n).decode("utf-8", "replace") for n in xhtmls)
        assert "Исправленный абзац." in ch_bytes
