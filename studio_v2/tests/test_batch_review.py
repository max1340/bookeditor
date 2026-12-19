# -*- coding: utf-8 -*-
"""Пакетное «принять уверенные правки и сохранить» по нескольким книгам очереди."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
STUDIO_DIR = TESTS_DIR.parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_draft_and_finalize_lifecycle import (  # noqa: E402,F401
    _bridge, _files_under, _fb2, _pending_card, _process, books_dir, bridge,
)


def _book(bridge, tmp_path, name, *, review=0, confident=0, rejected=0, **flags):
    src = tmp_path / f"{name}.fb2"
    src.write_text(_fb2(title=name), encoding="utf-8")
    iid, item = _process(bridge, src)
    applied = item.setdefault("_applied_decisions", {})
    for i in range(review):
        c = _pending_card(f"{name}_rev{i}")
        c["confidence"] = "review"
        item["edits"].append(c)
        applied[c["id"]] = "pending"
    for i in range(confident):
        c = _pending_card(f"{name}_conf{i}")
        c.update(confidence="confident", revertible=False, p_idx=None)
        item["edits"].append(c)
        applied[c["id"]] = "pending"
    for i in range(rejected):
        c = _pending_card(f"{name}_rej{i}")
        c.update(confidence="confident", decision="rejected", revertible=False, p_idx=None)
        item["edits"].append(c)
    item.update(flags)
    bridge._bump_edits_version(item)
    return iid, item


def _by_id(res):
    return {r["item_id"]: r for r in res["books"]}


def test_plan_counts_and_changes_nothing(tmp_path, books_dir, bridge):
    a, _ = _book(bridge, tmp_path, "a", confident=2)
    b, bi = _book(bridge, tmp_path, "b", review=1, confident=1)
    c, _ = _book(bridge, tmp_path, "c", ai_degraded=True)
    plan = bridge.batch_review_plan()
    rows = _by_id(plan)
    assert rows[a]["confident"] == 2 and rows[a]["review"] == 0
    assert rows[b]["confident"] == 1 and rows[b]["review"] == 1
    assert rows[c]["risk"] == "ai_failed"
    assert plan["confident"] == 3 and plan["ready"] == 1 and plan["needs_review"] == 1 and plan["risky"] == 1
    assert bridge._get_decision_counts(bi)["pending"] == 2  # план ничего не принимает


def test_accept_and_save_never_accepts_review_edits(tmp_path, books_dir, bridge):
    a, ai = _book(bridge, tmp_path, "a", confident=2)
    b, bi = _book(bridge, tmp_path, "b", review=1, confident=1)
    res = bridge.batch_accept_confident(save=True)
    rows = _by_id(res)
    assert res["accepted"] == 3 and res["saved"] == 1, res
    assert ai["finalized"] is True and bi["finalized"] is False
    assert rows[a]["saved"] is True
    assert rows[b]["code"] == "pending_review" and rows[b]["accepted"] == 1 and rows[b]["remaining_review"] == 1
    card = next(c for c in bi["edits"] if c["id"] == "b_rev0")
    assert card["decision"] == "pending"
    assert res["needs_review"] == 1 and res["skipped"] == 1


def test_rejected_by_user_stays_rejected(tmp_path, books_dir, bridge):
    a, ai = _book(bridge, tmp_path, "a", confident=1, rejected=1)
    res = bridge.batch_accept_confident(save=False)
    assert res["accepted"] == 1 and res["saved"] == 0
    assert next(c for c in ai["edits"] if c["id"] == "a_rej0")["decision"] == "rejected"
    assert ai["finalized"] is False


def test_subset_selection_only_touches_selected(tmp_path, books_dir, bridge):
    a, ai = _book(bridge, tmp_path, "a", confident=1)
    b, bi = _book(bridge, tmp_path, "b", confident=1)
    res = bridge.batch_accept_confident([a], save=True)
    assert res["saved"] == 1 and [r["item_id"] for r in res["books"]] == [a]
    assert ai["finalized"] is True and bi["finalized"] is False
    assert bridge._get_decision_counts(bi)["pending"] == 1


def test_risky_books_need_explicit_confirmation(tmp_path, books_dir, bridge):
    a, ai = _book(bridge, tmp_path, "a", ai_degraded=True)
    b, bi = _book(bridge, tmp_path, "b", proofread_unverified=4)
    res = bridge.batch_accept_confident(save=True)
    rows = _by_id(res)
    assert res["saved"] == 0 and res["needs_confirm"] == 2
    assert rows[a]["code"] == "ai_failed" and rows[b]["code"] == "ai_partial"
    assert not ai["finalized"] and not bi["finalized"] and not _files_under(books_dir)
    again = bridge.batch_accept_confident(save=True, confirm_risky_ids=[a])
    assert again["saved"] == 1 and ai["finalized"] is True and bi["finalized"] is False


def test_not_ready_and_error_books_are_skipped(tmp_path, books_dir, bridge):
    a, ai = _book(bridge, tmp_path, "a", confident=1)
    b, bi = _book(bridge, tmp_path, "b", confident=1)
    bi["status"] = "error"
    res = bridge.batch_accept_confident(save=True)
    rows = _by_id(res)
    assert rows[b]["code"] == "not_ready" and rows[b]["accepted"] == 0
    assert res["saved"] == 1 and bi["edits"][-1]["decision"] == "pending"


def test_native_skipped_never_accepted(tmp_path, books_dir, bridge):
    a, ai = _book(bridge, tmp_path, "a", confident=1)
    next(c for c in ai["edits"] if c["id"] == "a_conf0")["native_skipped"] = True
    bridge._bump_edits_version(ai)
    res = bridge.batch_accept_confident(save=False)
    assert res["accepted"] == 0
    assert next(c for c in ai["edits"] if c["id"] == "a_conf0")["decision"] == "pending"


def test_no_space_keeps_accepts_and_saves_nothing(tmp_path, books_dir, bridge, monkeypatch):
    a, ai = _book(bridge, tmp_path, "a", confident=1)
    b, bi = _book(bridge, tmp_path, "b", confident=1)
    monkeypatch.setattr(
        bridge, "_finalize_space_precheck",
        lambda *a, **k: {"ok": False, "code": "no_space", "message": "Недостаточно места"},
    )
    res = bridge.batch_accept_confident(save=True)
    assert res["accepted"] == 2 and res["saved"] == 0 and res["failed"] == 2
    assert res["no_space"]["code"] == "no_space"
    assert not ai["finalized"] and not bi["finalized"] and not _files_under(books_dir)
    assert all(r["code"] == "save_failed" for r in res["books"])


def test_undo_restores_batch_accepted_edits(tmp_path, books_dir, bridge):
    a, ai = _book(bridge, tmp_path, "a", confident=2)
    prev = bridge.accept_edits_batch(a, ["a_conf0", "a_conf1"], "accepted")["prev_decisions"]
    assert prev
    bridge.restore_decisions_batch(a, prev)
    assert all(c["decision"] == "pending" for c in ai["edits"] if c["id"].startswith("a_conf"))
    res = bridge.batch_accept_confident([a], save=False)
    assert res["accepted"] == 2


def test_route_and_frontend_contract(tmp_path, books_dir, bridge):
    from app.server.routes import dispatch

    a, _ = _book(bridge, tmp_path, "a", confident=1)
    status, body = dispatch(bridge, "POST", "/api/queue/batch-review/plan", {"item_ids": [a]})
    assert status == 200 and body["confident"] == 1
    status, body = dispatch(bridge, "POST", "/api/queue/batch-review/run", {"item_ids": [a], "save": True})
    assert status == 200 and body["saved"] == 1
    api = (STUDIO_DIR / "frontend" / "js" / "api.js").read_text(encoding="utf-8")
    assert "batch_review_plan" in api and "batch_review_run" in api
