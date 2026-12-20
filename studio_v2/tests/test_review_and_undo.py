# -*- coding: utf-8 -*-
"""Регрессионные тесты раздела K: экран проверки, Undo, счётчики, локализация и очередь."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

STUDIO_DIR = Path(__file__).resolve().parent.parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from app.core.formats import registry as fmt_registry  # noqa: E402
from app.server.state import StudioService  # noqa: E402
from test_epub_native_pipeline import _process, bridge, epub  # noqa: E402


def test_make_edit_card_without_chapter_uses_lang():
    card_ru = StudioService._make_edit_card({"kind": "edit"}, "ed_1", lang="ru")
    card_en = StudioService._make_edit_card({"kind": "edit"}, "ed_2", lang="en")
    assert card_ru["chapter"] == "Общее"
    assert card_en["chapter"] == "General"


def test_save_settings_output_format_refreshes_pending_queue(bridge, epub):
    res = bridge.add_paths([str(epub)])
    assert res["added"] == 1
    assert res["queue"][0]["pipeline_mode"] == fmt_registry.PIPELINE_NATIVE_EPUB

    bridge.poll_events()
    s1 = bridge.save_settings({"output_format": "fb2"})
    assert s1["ok"] is True
    assert s1["queue"][0]["pipeline_mode"] == fmt_registry.PIPELINE_FB2
    events = bridge.poll_events()
    assert any(e.get("type") == "queue_updated" and e["queue"][0]["pipeline_mode"] == fmt_registry.PIPELINE_FB2 for e in events)

    s2 = bridge.save_settings({"output_format": "epub"})
    assert s2["queue"][0]["pipeline_mode"] == fmt_registry.PIPELINE_NATIVE_EPUB


def test_empty_decision_operations_do_not_mark_dirty(bridge, epub):
    iid, item = _process(bridge, epub)
    assert not item.get("_unsaved")

    # Повтор того же решения не должен делать книгу несохранённой.
    card = next(c for c in item["edits"] if c.get("revertible"))
    cur_dec = card["decision"]
    r_same = bridge.set_edit_decision(iid, card["id"], cur_dec)
    assert r_same["ok"] is True and r_same.get("unchanged") is True
    assert not item.get("_unsaved")

    # Неоткатываемое отклонение структурной правки не помечает книгу dirty.
    item["edits"].append({
        "id": "struct_1", "kind": "structure", "decision": "accepted",
        "revertible": False, "p_idx": None, "reason": "struct", "summary": "struct",
    })
    r_struct = bridge.set_edit_decision(iid, "struct_1", "rejected")
    assert r_struct["ok"] is False
    assert not item.get("_unsaved")

    # Пустой batch/bulk не помечают dirty; повторный revert без изменений тоже.
    assert bridge.accept_edits_batch(iid, [], "accepted")["updated"] == 0
    assert not item.get("_unsaved")
    assert bridge.set_edits_decision_bulk(iid, [], "accepted")["updated"] == 0
    assert not item.get("_unsaved")
    bridge.revert_item_edits(iid)
    assert item.get("_unsaved") is True
    item["_unsaved"] = False
    bridge.revert_item_edits(iid)
    assert not item.get("_unsaved")


def test_review_click_reuses_shelf_checkpoint_status(bridge, epub, monkeypatch):
    from app.server import state

    iid, item = _process(bridge, epub, finalize=False)
    calls = []
    monkeypatch.setattr(state.bc, "get_proofread_checkpoint_pct", lambda path: calls.append(path))
    bridge._list_library()
    assert calls
    calls.clear()
    card = next(c for c in item["edits"] if c.get("revertible"))
    result = bridge.accept_edits_batch(iid, [card["id"]], "rejected")
    assert result["updated"] == 1 and result["library"]
    assert not calls
    bridge.flush_background_writes()


def test_undo_after_save_marks_unsaved_and_exposes_decision_counts(bridge, epub):
    iid, item = _process(bridge, epub)
    saved = bridge.save_item_edits(iid, None)
    assert saved["ok"] is True
    assert not item.get("_unsaved")

    pv = saved["preview"]
    assert "decision_counts" in pv
    assert pv["compare_changed"] > 0

    card = next(c for c in item["edits"] if c.get("revertible"))
    r_rej = bridge.set_edit_decision(iid, card["id"], "rejected")
    assert r_rej["ok"] is True
    assert r_rej["prev_decisions"] == {card["id"]: "accepted"}
    assert item.get("_unsaved") is True

    r_undo = bridge.restore_decisions_batch(iid, r_rej["prev_decisions"])
    assert r_undo["ok"] is True and r_undo["updated"] == 1
    assert item.get("_unsaved") is True


def test_stage_detail_respects_en_locale(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    svc = StudioService(config_path=tmp_path / "cfg.json", library_data_dir=tmp_path / "lib")
    svc.save_settings({"ui_lang": "en"})
    from test_import_audit import _epub_bytes
    ep = tmp_path / "en_book.epub"
    ep.write_bytes(_epub_bytes(title="English Book"))
    iid, item = _process(svc, ep, finalize=False)
    assert item["status"] == "done"
    assert not item["finalized"]
    assert item["stage_detail"].startswith("Draft ready")
    fin = svc.finalize_item(iid)
    assert fin["ok"], fin
    assert fin["message"].startswith("Saved to ")
    assert item["finalized"]
    assert item["stage_detail"] == f"Saved → {Path(fin['path']).name}"


def test_frontend_k_undo_and_settings_queue_refresh():
    frontend = STUDIO_DIR / "frontend"
    settings_js = (frontend / "js" / "settings.js").read_text(encoding="utf-8")
    review_js = (frontend / "js" / "review.js").read_text(encoding="utf-8")
    assert "renderQueue" in settings_js
    assert "Array.isArray(res.queue)" in settings_js
    assert "undoToastAction" in review_js
    assert "pv.unsaved = true" in review_js
    assert "state.activeId !== itemId" in review_js
