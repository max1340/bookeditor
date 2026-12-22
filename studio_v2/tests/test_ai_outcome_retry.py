# -*- coding: utf-8 -*-
"""Честный итоговый статус ИИ, лимиты провайдера (429) и «Повторить с ИИ»."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (1, 0)]

from app.core import ai_outcome as oc
from app.core.pipeline import checkpoints as ckpt, engine as eng_mod
from app.server.state import StudioService


# ---------------------------------------------------------------- чистая функция статуса


def _stats(**kw) -> dict:
    base = {"status": "done", "used_ai": True, "ai_degraded": False, "ai_requested": True,
            "proofread_batches_ok": 5, "proofread_unverified_paragraphs": 0,
            "proofread_incomplete": False, "ai_failure": ""}
    base.update(kw)
    return base


def test_outcome_done_when_ai_finished():
    r = oc.compute_ai_outcome(_stats())
    assert r["state"] == oc.DONE and not r["can_retry_ai"]


def test_outcome_done_when_ai_not_requested():
    r = oc.compute_ai_outcome(_stats(ai_requested=False, used_ai=False, proofread_batches_ok=0))
    assert r["state"] == oc.DONE and not r["can_retry_ai"]


def test_outcome_done_no_ai_when_rate_limited_before_any_batch():
    r = oc.compute_ai_outcome(_stats(ai_degraded=True, proofread_incomplete=True,
                                     proofread_batches_ok=0, ai_failure="rate_limit"))
    assert (r["state"], r["reason"], r["can_retry_ai"]) == (oc.DONE_NO_AI, "rate_limit", True)


def test_outcome_done_no_ai_when_used_ai_flag_true_but_nothing_proofread():
    # Сервер на миг ответил (used_ai=True), но ни одной порции не вычитано.
    r = oc.compute_ai_outcome(_stats(ai_degraded=True, proofread_batches_ok=0, ai_failure="offline"))
    assert r["state"] == oc.DONE_NO_AI


def test_outcome_partial_after_interruption():
    r = oc.compute_ai_outcome(_stats(ai_degraded=True, proofread_incomplete=True,
                                     proofread_batches_ok=3, ai_failure="rate_limit"))
    assert (r["state"], r["reason"], r["can_retry_ai"]) == (oc.PARTIAL, "rate_limit", True)


def test_outcome_partial_with_unverified_paragraphs():
    r = oc.compute_ai_outcome(_stats(proofread_unverified_paragraphs=7))
    assert (r["state"], r["unverified"], r["reason"]) == (oc.PARTIAL, 7, "invalid_response")
    assert r["can_retry_ai"]


def test_outcome_error_is_not_retryable_as_ai():
    r = oc.compute_ai_outcome(_stats(status="error"))
    assert r["state"] == oc.ERROR and not r["can_retry_ai"]


def test_outcome_requested_but_never_used_is_done_no_ai():
    r = oc.compute_ai_outcome(_stats(used_ai=False, proofread_batches_ok=0))
    assert r["state"] == oc.DONE_NO_AI


def test_worst_outcome_picks_most_severe():
    worst = oc.worst_outcome([{"state": oc.DONE}, {"state": oc.PARTIAL}, {"state": oc.DONE_NO_AI}])
    assert worst["state"] == oc.PARTIAL
    assert oc.worst_outcome([])["state"] == oc.DONE


def test_final_stage_states_never_leave_active_on_finished_book():
    partial = {"state": oc.PARTIAL}
    out = oc.final_stage_states({"structure": "done", "proofread": "active"}, partial, status="done")
    assert out["proofread"] == "partial"
    no_ai = oc.final_stage_states({"proofread": "active"}, {"state": oc.DONE_NO_AI}, status="done")
    assert no_ai["proofread"] == "skipped"
    fine = oc.final_stage_states({"proofread": "active", "save": "active"}, {"state": oc.DONE}, status="done")
    assert set(fine.values()) == {"done"}
    # Даже «done» от движка не должен скрывать недовычитку.
    assert oc.final_stage_states({"proofread": "done"}, partial, status="done")["proofread"] == "partial"
    assert "active" not in oc.final_stage_states({"x": "active"}, partial, status="error").values()


# ---------------------------------------------------------------- 429: движок


class _Http429(Exception):
    def __init__(self):
        super().__init__("HTTP 429")
        self.status_code = 429
        self.response = SimpleNamespace(status_code=429, headers={})


def test_429_uses_longer_retry_schedule_than_plain_network_errors():
    assert eng_mod.network_retry_budget(_Http429()) == len(eng_mod._RATE_LIMIT_RETRY_DELAYS)
    assert eng_mod.network_retry_budget(TimeoutError()) == len(eng_mod._NETWORK_RETRY_DELAYS)
    assert eng_mod.network_retry_budget(_Http429()) > eng_mod.network_retry_budget(TimeoutError())
    assert eng_mod.network_retry_delay(_Http429(), 0) >= 5.0
    assert eng_mod.network_retry_delay(_Http429(), 99) == eng_mod._RATE_LIMIT_RETRY_DELAYS[-1]


def test_gate_halves_concurrency_on_429_and_recovers():
    from app.core.providers.http_runtime import AdaptiveRequestGate

    gate = AdaptiveRequestGate(initial_limit=4, hard_cap=4, retry_delays=(0.0,))
    gate.report_rate_limit()
    assert gate.limit == 2
    gate.report_rate_limit(retry_after=0.0)
    assert gate.limit == 1
    for _ in range(4):
        gate.report_success()
    assert gate.limit == 2


def _book(path: Path, n: int = 8) -> Path:
    body = "".join(f"<p>On page {i} the old house near the river was quiet and empty.</p>" for i in range(n))
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info><genre>sf</genre><author><nickname>Jane Smith</nickname></author>'
        '<book-title>The diary</book-title><lang>en-US</lang></title-info>'
        '<document-info><author><nickname>Test</nickname></author><date>2026-01-01</date>'
        '<id>diary</id><version>1.0</version></document-info></description>'
        f'<body><section>{body}</section></body></FictionBook>', encoding="utf-8",
    )
    return path


def _client(plan):
    """plan(call_no) -> None (успех) либо исключение."""
    calls = []

    def create(**_kw):
        calls.append(len(calls) + 1)
        err = plan(len(calls))
        if err is not None:
            raise err
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"edits": []})))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        models=SimpleNamespace(list=lambda: [SimpleNamespace(id="free-model")]),
    )
    return client, calls


def _run(tmp_path, monkeypatch, plan, source=None, events=None):
    monkeypatch.setattr(eng_mod, "_RATE_LIMIT_RETRY_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(eng_mod, "_NETWORK_RETRY_DELAYS", (0.0, 0.0))
    client, calls = _client(plan)
    monkeypatch.setattr(eng_mod.FB2RepairEngineV2, "make_client", lambda self, *a, **k: client)
    source = source or _book(tmp_path / "diary.fb2")
    ckdir = tmp_path / "ck"
    ckdir.mkdir(exist_ok=True)
    engine = eng_mod.FB2RepairEngineV2(on_event=(events.append if events is not None else None))
    stats = engine.process_file(
        source, output_format="fb2", pipeline_mode="fb2_pipeline", work_dir=tmp_path / "work",
        checkpoint_dir=ckdir, library_dir=tmp_path / "lib", use_ai=True, ai_metadata=False, ai_ocr=False,
        ai_headings=False, ai_proofread=True, model="free-model", api_key="k",
        proofread_mode="full", batch_size=2, ai_arbiter_enabled=False, verify_review_edits=False,
    )
    return stats, calls, source, ckdir


def test_all_requests_rate_limited_book_is_done_without_ai_and_retryable(tmp_path, monkeypatch):
    events: list = []
    stats, calls, source, ckdir = _run(tmp_path, monkeypatch, lambda n: _Http429(), events=events)
    assert stats["status"] == "done"
    assert stats["ai_degraded"] is True
    assert stats["ai_failure"] == "rate_limit"
    assert stats["proofread_batches_ok"] == 0
    assert stats["ai_outcome"]["state"] == oc.DONE_NO_AI
    assert stats["ai_outcome"]["reason"] == "rate_limit" and stats["ai_outcome"]["can_retry_ai"]
    # Вычитка не «активна» и не «готова»: она пропущена; сообщение — про лимиты.
    stage = [e for e in events if e.get("type") == "stage" and e.get("stage_id") == "proofread"]
    assert stage[-1]["state"] == "skipped"
    deg = [e for e in events if e.get("type") == "ai_degraded"]
    assert deg and deg[-1]["reason"] == "rate_limit" and deg[-1]["code"] == "ai_degraded_rate_limit"
    # Чекпоинт сохранён для повтора.
    assert ckpt.has_proofread_checkpoint(source, checkpoint_dir=ckdir)


def test_rate_limit_midway_gives_partial_then_retry_resumes_and_completes(tmp_path, monkeypatch):
    events: list = []
    # 2 порции прошли, дальше провайдер упёрся в лимит насовсем.
    stats, calls, source, ckdir = _run(
        tmp_path, monkeypatch, lambda n: None if n <= 2 else _Http429(), events=events)
    assert stats["status"] == "done"
    assert stats["ai_outcome"]["state"] == oc.PARTIAL
    assert stats["proofread_batches_ok"] == 2
    stage = [e for e in events if e.get("type") == "stage" and e.get("stage_id") == "proofread"]
    assert stage[-1]["state"] == "partial"
    assert ckpt.has_proofread_checkpoint(source, checkpoint_dir=ckdir)
    info = ckpt.get_proofread_checkpoint_info(source, checkpoint_dir=ckdir)
    assert info and info["completed_batches"] >= 2

    # Повтор: провайдер отдохнул. Должны дойти только недостающие порции (всего их 4).
    stats2, calls2, _, _ = _run(tmp_path, monkeypatch, lambda n: None, source=source)
    assert stats2["status"] == "done"
    assert stats2["ai_outcome"]["state"] == oc.DONE
    assert 0 < len(calls2) < 4
    assert not ckpt.has_proofread_checkpoint(source, checkpoint_dir=ckdir)


def test_connection_restored_clears_degraded_state(tmp_path, monkeypatch):
    stats, _, source, ckdir = _run(tmp_path, monkeypatch, lambda n: ConnectionError("down"))
    assert stats["ai_outcome"]["state"] == oc.DONE_NO_AI and stats["ai_outcome"]["reason"] == "offline"
    stats2, _, _, _ = _run(tmp_path, monkeypatch, lambda n: None, source=source)
    assert stats2["ai_outcome"]["state"] == oc.DONE
    assert stats2["ai_degraded"] is False


# ---------------------------------------------------------------- сервис: повтор


def _service(tmp_path) -> StudioService:
    return StudioService(config_path=tmp_path / "settings.json", library_data_dir=tmp_path / "lib")


def _item(iid: str, state: str, **extra) -> dict:
    it = {"id": iid, "name": f"{iid}.fb2", "path": f"/x/{iid}.fb2", "ext": "FB2", "status": "done",
          "status_label": "Готово", "stage_detail": "", "encoding": "utf-8", "stats": {},
          "ai_outcome": {"state": state, "reason": "rate_limit", "unverified": 0,
                         "can_retry_ai": state in oc.RETRYABLE_STATES}}
    it.update(extra)
    return it


def test_serialize_exposes_outcome_and_retry_flag(tmp_path):
    svc = _service(tmp_path)
    out = svc._serialize_queue_item(_item("a", oc.PARTIAL))
    assert out["ai_outcome"]["state"] == oc.PARTIAL and out["can_retry_ai"] is True
    ok = svc._serialize_queue_item(_item("b", oc.DONE))
    assert ok["can_retry_ai"] is False


def test_outcome_is_derived_from_saved_stats_when_missing(tmp_path):
    it = _item("c", oc.DONE)
    it.pop("ai_outcome")
    it["stats"] = {"used_ai": True, "ai_degraded": True, "proofread_batches_ok": 0,
                   "ai_failure": "offline", "ai_requested": True}
    assert StudioService._item_ai_outcome(it)["state"] == oc.DONE_NO_AI


def test_retry_ai_starts_only_incomplete_books_and_keeps_decisions(tmp_path):
    svc = _service(tmp_path)
    partial = _item("p1", oc.PARTIAL, edits=[
        {"id": "e1", "kind": "text", "p_idx": 1, "span_before": "a", "span_after": "b", "decision": "rejected"},
        {"id": "e2", "kind": "text", "p_idx": 2, "span_before": "c", "span_after": "d", "decision": "accepted"},
    ])
    fine = _item("ok1", oc.DONE)
    no_ai = _item("n1", oc.DONE_NO_AI)
    for it in (partial, fine, no_ai):
        svc._queue.append(it)
        svc._items_by_id[it["id"]] = it
    with mock.patch.object(StudioService, "start_processing", return_value={"ok": True}) as sp:
        res = svc.retry_ai({})
    assert res["ok"] and sorted(res["retried"]) == ["n1", "p1"]
    opts = sp.call_args[0][0]
    assert sorted(opts["item_ids"]) == ["n1", "p1"]
    assert opts["checkpoint_action"] == "resume" and opts["use_ai"] and opts["ai_proofread"]
    snap = partial["_retry_decisions"]
    assert sorted(snap.values()) == ["accepted", "rejected"]

    # После повторной обработки прежнее решение возвращается по ключу правки.
    partial["edits"] = [
        {"id": "n1", "kind": "text", "p_idx": 1, "span_before": "a", "span_after": "b"},
        {"id": "n2", "kind": "text", "p_idx": 2, "span_before": "c", "span_after": "d"},
    ]
    svc._reapply_retry_decisions(partial)
    assert [e.get("decision") for e in partial["edits"]] == ["rejected", None]
    assert "_retry_decisions" not in partial


def test_user_edits_return_to_the_text_after_resume(tmp_path):
    """Продолжение собирает книгу заново: отклонённое снова принято, ручных правок в тексте нет."""
    svc = _service(tmp_path)
    old = "Высокий дом стоял у самой реки."
    texts = ["Он вышел из-за угла.", "Она вышла из-за дома.", "Высокий дом стоял у самой тихой реки.", "Совсем другой абзац."]
    body = "".join(f"<p>{t}</p>" for t in texts)
    it = _item("r1", oc.DONE, resumed=True, bin_map={}, editor_xml=(
        '<?xml version="1.0" encoding="utf-8"?>\n<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        f"<description/><body><section>{body}</section></body></FictionBook>"))
    base = {"kind": "proofread", "revertible": True, "confidence": "confident"}
    hand = {"kind": "manual", "revertible": True, "decision": "accepted"}
    it["edits"] = [
        {**base, "id": "e1", "p_idx": 0, "span_before": "из за", "span_after": "из-за", "decision": "rejected"},
        {**base, "id": "e2", "p_idx": 1, "span_before": "из за", "span_after": "из-за", "decision": "accepted"},
        {**hand, "id": "e3", "p_idx": 1, "before": texts[1], "after": "Она вышла из старого дома."},
        # ИИ успел поправить этот абзац сам: важнее текст человека.
        {**hand, "id": "e4", "p_idx": 2, "before": old, "after": "Высокий дом стоял у реки."},
        {**hand, "id": "e5", "p_idx": 3, "before": "Исчезнувшая строка", "after": "Исчезнувшая строка!"},
    ]
    it["current_full_xml"] = it["editor_xml"]
    it["_applied_decisions"] = {e["id"]: e["decision"] for e in it["edits"]}
    svc._items_by_id[it["id"]] = it
    svc._restore_user_edits_after_resume(it)
    xml = it["editor_xml"]
    assert "Он вышел из за угла." in xml and "Она вышла из старого дома." in xml
    assert "Высокий дом стоял у реки." in xml and "Совсем другой абзац." in xml
    assert it["edits"][-1]["decision"] == "rejected"  # такого абзаца нет, и карточка это признаёт
    svc._restore_user_edits_after_resume(it)
    assert it["editor_xml"] == xml


def test_retry_ai_single_book_and_nothing_to_retry(tmp_path):
    svc = _service(tmp_path)
    a, b = _item("a", oc.PARTIAL), _item("b", oc.PARTIAL)
    for it in (a, b):
        svc._queue.append(it)
        svc._items_by_id[it["id"]] = it
    with mock.patch.object(StudioService, "start_processing", return_value={"ok": True}) as sp:
        assert svc.retry_ai({"item_ids": ["b"]})["retried"] == ["b"]
        assert sp.call_args[0][0]["item_ids"] == ["b"]
    svc2 = _service(tmp_path / "other") if (tmp_path / "other").mkdir() is None else None
    res = svc2.retry_ai({})
    assert res["ok"] is False and res["message"]


def test_retry_ai_failure_to_start_drops_snapshot(tmp_path):
    svc = _service(tmp_path)
    a = _item("a", oc.PARTIAL, edits=[{"id": "e", "p_idx": 1, "decision": "rejected"}])
    svc._queue.append(a)
    svc._items_by_id["a"] = a
    with mock.patch.object(StudioService, "start_processing", return_value={"ok": False, "message": "busy"}):
        res = svc.retry_ai({})
    assert res["ok"] is False and "_retry_decisions" not in a


def test_retry_rejected_while_running(tmp_path):
    svc = _service(tmp_path)
    svc._running = True
    assert svc.retry_ai({})["ok"] is False
    svc._running = False


# ---------------------------------------------------------------- очередь повторов во время работы


def _svc_with(tmp_path, *states):
    svc = _service(tmp_path)
    items = []
    for i, st in enumerate(states):
        it = _item(f"b{i}", st, edits=[{"id": f"e{i}", "kind": "text", "p_idx": 1,
                                         "span_before": "a", "span_after": "b", "decision": "rejected"}])
        svc._queue.append(it)
        svc._items_by_id[it["id"]] = it
        items.append(it)
    return svc, items


def test_retry_clicks_while_running_are_queued_without_second_runner(tmp_path):
    svc, items = _svc_with(tmp_path, oc.PARTIAL, oc.PARTIAL, oc.DONE_NO_AI)
    svc._running = True
    with mock.patch.object(StudioService, "start_processing") as sp:
        r1 = svc.retry_ai({"item_ids": ["b0"]})
        r2 = svc.retry_ai({"item_ids": ["b1"]})
        r3 = svc.retry_ai({"item_ids": ["b0", "b2"]})  # b0 уже в очереди — дубль
    sp.assert_not_called()
    assert r1["ok"] and r1["queued"] == ["b0"] and r2["queued"] == ["b1"]
    assert r3["queued"] == ["b2"] and r3["already_queued"] == ["b0"]
    assert svc._retry_queue == ["b0", "b1", "b2"]
    assert svc._serialize_queue_item(items[0])["retry_queued"] is True
    assert items[0]["_retry_decisions"]  # решения сохранены до автозапуска


def test_book_currently_in_run_is_not_queued(tmp_path):
    svc, items = _svc_with(tmp_path, oc.PARTIAL)
    svc._running = True
    svc._run_item_ids.add("b0")
    assert svc.retry_ai({"item_ids": ["b0"]})["ok"] is False
    assert svc._retry_queue == []


def test_cancel_removes_from_queue(tmp_path):
    svc, items = _svc_with(tmp_path, oc.PARTIAL, oc.PARTIAL)
    svc._running = True
    svc.retry_ai({})
    res = svc.cancel_retry_ai({"item_ids": ["b0"]})
    assert res["removed"] == ["b0"] and svc._retry_queue == ["b1"]
    assert "_retry_decisions" not in items[0] and items[0]["_retry_queued"] is False
    assert svc.cancel_retry_ai({})["removed"] == ["b1"] and svc._retry_queue == []


def test_stop_clears_retry_queue_with_notification(tmp_path):
    svc, items = _svc_with(tmp_path, oc.PARTIAL, oc.PARTIAL)
    svc._running = True
    svc.retry_ai({})
    with mock.patch.object(StudioService, "_push_event") as push:
        assert svc.stop_processing()["ok"]
    assert svc._retry_queue == []
    ev = [c.args[0] for c in push.call_args_list if c.args and c.args[0].get("type") == "retry_queue"]
    assert ev and ev[-1]["cancelled"] == "stopped" and ev[-1]["ids"] == []
    assert all("_retry_decisions" not in it for it in items)


def test_next_batch_autostarts_after_run_with_same_resume_options(tmp_path):
    svc, items = _svc_with(tmp_path, oc.PARTIAL, oc.PARTIAL)
    svc._running = True
    svc.retry_ai({"item_ids": ["b0"]})
    svc.retry_ai({"item_ids": ["b1"]})
    svc._running = False  # текущий запуск завершился
    with mock.patch.object(StudioService, "start_processing", return_value={"ok": True}) as sp:
        svc._drain_retry_queue()
    opts = sp.call_args[0][0]
    assert opts["item_ids"] == ["b0", "b1"]
    assert opts["checkpoint_action"] == "resume" and opts["ai_proofread"] and opts["use_ai"]
    assert svc._retry_queue == []
    assert all(it["_retry_decisions"] for it in items)


def test_drain_skips_books_no_longer_retryable_and_never_runs_twice(tmp_path):
    svc, items = _svc_with(tmp_path, oc.PARTIAL, oc.PARTIAL)
    svc._running = True
    svc.retry_ai({})
    items[0]["ai_outcome"] = {"state": oc.DONE, "can_retry_ai": False}  # успели вычитать иначе
    svc._running = False
    with mock.patch.object(StudioService, "start_processing", return_value={"ok": True}) as sp:
        svc._drain_retry_queue()
        svc._drain_retry_queue()  # второй вызов — очередь уже пуста
    assert sp.call_count == 1 and sp.call_args[0][0]["item_ids"] == ["b1"]


def test_drain_does_nothing_while_runner_is_busy(tmp_path):
    svc, _ = _svc_with(tmp_path, oc.PARTIAL)
    svc._running = True
    svc.retry_ai({})
    with mock.patch.object(StudioService, "start_processing") as sp:
        svc._drain_retry_queue()
    sp.assert_not_called()
    assert svc._retry_queue == ["b0"]
