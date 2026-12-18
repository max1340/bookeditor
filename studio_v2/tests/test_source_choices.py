"""Source choices operate on synthetic imports and leave files and queue entries intact."""
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from test_epub_native import _opf, make_epub
from test_metadata_batch_audit import _bridge, _fb2


def books(tmp_path):
    svc = _bridge(tmp_path, use_ai=False)
    fb2 = tmp_path / "source.fb2"
    fb2.write_text(_fb2(first="Иван", last="Петров"), encoding="utf-8")
    epub = make_epub(tmp_path / "other.epub", opf=_opf("Песок"))
    ids = svc.add_paths([str(fb2), str(epub)])["added_ids"]
    assert len(ids) == 2
    return svc, ids


def test_start_waits_for_choice_and_defers_other_source(tmp_path):
    svc, ids = books(tmp_path)
    svc.set_queue_output_format(ids, "epub")
    opts = {"item_ids": ids, "use_ai": False, "save_mode": "library"}
    result = svc.start_processing(opts)
    group, = result["groups"]
    assert result["reason"] == "source_choices" and group["same_output"] and group["can_link"]
    assert all(it["status"] == "pending" and "work_id" not in it for it in svc._queue)
    before = {i["path"]: Path(i["path"]).read_bytes() for i in svc._queue}
    opts["source_choices"] = {group["id"]: ids[1]}
    assert svc.start_processing(opts)["ok"]
    deadline = time.monotonic() + 30
    while svc._running and time.monotonic() < deadline:
        time.sleep(.05)
    assert not svc._running and svc._items_by_id[ids[0]]["status"] == "pending"
    assert len(svc.get_library()["library"]) == 1
    assert all(Path(path).read_bytes() == data for path, data in before.items())
    assert all(i["_preserve_version_outputs"] for i in svc._queue)
    assert len({i["work_id"] for i in svc._queue}) == 1
    svc.flush_background_writes()


def test_format_change_invalidates_source_choice(tmp_path):
    svc, ids = books(tmp_path)
    opts = {"item_ids": ids, "use_ai": False}
    svc.set_queue_output_format(ids, "epub")
    first, = svc.start_processing(opts)["groups"]
    svc.set_item_output_format(ids[0], "fb2")
    opts["source_choices"] = {first["id"]: ids[0]}
    changed, = svc.start_processing(opts)["groups"]
    assert changed["id"] != first["id"] and not changed["same_output"]
    assert all(i["status"] == "pending" for i in svc._queue)


def test_confirmed_different_outputs_persist_as_one_work(tmp_path):
    svc, ids = books(tmp_path)
    svc.set_item_output_format(ids[0], "fb2")
    svc.set_item_output_format(ids[1], "epub")
    opts = {"item_ids": ids, "use_ai": False, "save_mode": "library"}
    group, = svc.start_processing(opts)["groups"]
    assert not group["same_output"]
    opts["source_choices"] = {group["id"]: "group"}
    assert svc.start_processing(opts)["ok"]
    deadline = time.monotonic() + 30
    while svc._running and time.monotonic() < deadline:
        time.sleep(.05)
    assert not svc._running
    svc.flush_background_writes()
    for service in (svc, _bridge(tmp_path, use_ai=False)):
        entries = service.get_library()["library"]
        assert len(entries) == 2 and len({entry["work_id"] for entry in entries}) == 1
        assert {entry["out_format"] for entry in entries} == {"epub", "fb2"}


def test_separate_editions_and_running_choices(tmp_path):
    from app.server.source_choices import choose_sources
    svc, ids = books(tmp_path)
    a, b = svc._queue
    fmt = lambda it: "epub"
    b["book_series"] = "Другая серия"
    selected, prompt = choose_sources([a, b], fmt, None)
    assert selected == [a, b] and not prompt
    b["book_series"] = a["book_series"]
    group, = choose_sources([a, b], fmt, None)[1]["groups"]
    assert choose_sources([a, b], fmt, {group["id"]: "separate"}) == ([a, b], None)
    assert a["work_id"] != b["work_id"]
    group, = choose_sources([b], fmt, None, running=[a])[1]["groups"]
    assert not group["can_link"]
    assert choose_sources([b], fmt, {group["id"]: "active"}, running=[a]) == ([], None)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_source_choice_dialog_cancellation():
    subprocess.run(["node", str(Path(__file__).with_name("source_choices.mjs"))], check=True)
