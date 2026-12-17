import os
from pathlib import Path
import zipfile

import pytest

from app.core.formats import output
from app.core.formats.epub_native import write_native_epub
from test_epub_native_pipeline import _process, _run, bc, bridge, epub, make_epub


def test_existing_part_is_never_removed(epub, tmp_path):
    target = tmp_path / "out.epub"
    part = tmp_path / "out.epub.part"
    part.write_bytes(b"unrelated")
    assert not write_native_epub(epub, "broken", target).ok
    assert part.read_bytes() == b"unrelated"


def test_locked_target_retry_keeps_epub(bridge, epub, monkeypatch):
    bridge._settings["output_format"] = "fb2"
    target = epub.with_name(epub.stem + "_fixed.epub")
    target.write_bytes(b"old")
    replace = os.replace

    def locked(src, dst):
        if Path(dst) == target:
            raise PermissionError("busy")
        replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", locked)
        iid, item = _process(bridge, epub)
    assert item["export_failed"] and target.read_bytes() == b"old"
    result = bridge.retry_item_save(iid)
    assert result["ok"] and result["format"] == "epub"
    assert zipfile.is_zipfile(target) and Path(item["work_path"]).exists()
    bridge.remove_item(iid)
    assert bridge.open_from_library(item["library_id"])["ok"]


def test_first_overwrite_preserves_old_backup(epub, tmp_path):
    bak = Path(str(epub) + ".bak")
    bak.write_bytes(b"other")
    old = epub.read_bytes()
    stats, _ = _run(epub, tmp_path, save_mode="overwrite")
    assert stats["status"] == "done"
    assert bak.read_bytes() == b"other"
    assert Path(stats["backup_path"]).read_bytes() == old


def test_library_backup_never_authorizes_replacing_new_source(bridge, epub):
    iid, _ = _process(bridge, epub, save_mode="library")
    make_epub(epub, ch1="<html><body><p>Другая книга</p></body></html>")
    replaced = epub.read_bytes()
    assert not bridge.save_item_edits(iid, None, "overwrite")["ok"]
    assert epub.read_bytes() == replaced


def test_overwrite_reopen_switch_modes(bridge, epub):
    original = epub.read_bytes()
    iid, item = _process(bridge, epub, save_mode="overwrite")
    bridge.remove_item(iid)
    opened = bridge.open_from_library(item["library_id"])
    iid = opened["review_item"]["id"]
    assert bridge.save_item_edits(iid, None, "overwrite")["ok"]
    saved = epub.read_bytes()
    adjacent = bridge.save_item_edits(iid, None, "sidecar")
    assert adjacent["ok"] and Path(adjacent["path"]) != epub
    assert bridge.save_item_edits(iid, None, "library")["ok"]
    assert epub.read_bytes() == saved
    assert Path(str(epub) + ".bak").read_bytes() == original


def test_stop_and_reopen_preserves_native_checkpoint(bridge, epub, monkeypatch):
    def stop(*args):
        raise bc.core.StopRequested()
    monkeypatch.setattr(bc.FB2RepairEngineV2, "fix_typography_pass", stop)
    # Checkpoints are shared by content hash, even across different tmp_path fixtures.
    with zipfile.ZipFile(epub, "a") as archive:
        archive.comment = b"stop-and-reopen"
    iid, item = _process(bridge, epub, checkpoint_action="restart")
    assert item["status"] == "stopped"
    bridge.remove_item(iid)
    opened = bridge.open_from_library(item["library_id"])
    assert opened["open_mode"] == "resume" and 'n:ref=' in opened["preview"]["editor_xml"]
    assert opened["review_item"]["out_format"] == "epub"
    assert bc.has_proofread_checkpoint(epub)
    result = bridge.save_item_edits(opened["review_item"]["id"], None, "sidecar")
    assert result["ok"] and zipfile.is_zipfile(result["path"])
    assert bc.has_proofread_checkpoint(epub)


def test_converter_checks_archive_limits_before_reading(epub, monkeypatch):
    from app.core.formats import fb2
    from app.core.formats.epub_native import archive

    monkeypatch.setattr(archive, "MAX_MEMBER_BYTES", 1)
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda *a: pytest.fail("member read before size check"))
    with pytest.raises(archive.NativeEpubError) as exc:
        fb2._epub_to_fb2_v2(epub.read_bytes())
    assert exc.value.code == "too_big"


def test_work_write_error_does_not_publish(bridge, epub, monkeypatch):
    iid, item = _process(bridge, epub)
    target = Path(item["save_target"])
    old = target.read_bytes()
    monkeypatch.setattr(output, "save_projection", lambda *a: False)
    modified = item["editor_xml"].replace("Обычный абзац.", "Новый текст.")
    assert not bridge.save_item_edits(iid, modified, "sidecar")["ok"]
    assert item["_unsaved"] and target.read_bytes() == old


def test_protected_edit_stays_available_for_correction(bridge, epub):
    iid, item = _process(bridge, epub)
    modified = item["editor_xml"].replace("ушёл1", "ушёл2")
    assert modified != item["editor_xml"]
    result = bridge.save_item_edits(iid, modified, "sidecar")
    assert not result["ok"] and item["_unsaved"]
    assert "ушёл2" in item["editor_xml"]


def test_skipped_link_typography_cannot_be_accepted(bridge, epub):
    from test_epub_native import CH1

    make_epub(epub, ch1=CH1.replace("Вторая   строка", '<a href="#n1">Он сказал "привет" ...</a>'))
    iid, item = _process(bridge, epub)
    assert item["status"] == "done"
    card = next(c for c in item["edits"] if c.get("native_skipped"))
    assert card["decision"] == "rejected" and not card["revertible"]
    cid = card["id"]
    assert not bridge.set_edit_decision(iid, cid, "accepted")["ok"]
    assert not bridge.accept_edits_batch(iid, [cid])["updated"]
    assert not bridge.set_edits_decision_bulk(iid, [cid], "accepted")["updated"]
    bridge.remove_item(iid)
    opened = bridge.open_from_library(item["library_id"])
    cards = bridge._items_by_id[opened["review_item"]["id"]]["edits"]
    assert any(c.get("native_skipped") and c["decision"] == "rejected" for c in cards)


def test_reopen_preserves_comparison_and_size(bridge, epub):
    iid, item = _process(bridge, epub)
    saved = bridge.save_item_edits(iid, None, "sidecar")
    assert saved["ok"] and saved["preview"]["compare_changed"] > 0
    bridge.remove_item(iid)
    reopened = bridge.open_from_library(item["library_id"])
    assert reopened["review_item"]["size_bytes"] == epub.stat().st_size
    assert reopened["preview"]["compare_changed"] == saved["preview"]["compare_changed"]
