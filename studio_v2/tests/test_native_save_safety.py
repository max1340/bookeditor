import os
from pathlib import Path
import zipfile

import pytest

from app.core.formats import output
from app.core.formats._staging import win_long_path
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
        if win_long_path(dst) == win_long_path(target):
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


def test_passport_cannot_authorize_overwrite_of_substituted_epub(bridge, epub):
    original = epub.read_bytes()
    iid, item = _process(bridge, epub, save_mode="overwrite")
    eid = item["library_id"]
    trusted = item["native_overwrite_sha256"]
    make_epub(epub, ch1="<html><body><p>Чужая книга</p></body></html>")
    foreign = epub.read_bytes()
    res = bridge.edit_library_book_metadata(eid, {"title": "Новый паспорт"})
    assert res["ok"] and not res["file_written"] and res["message"]
    assert item["native_overwrite_sha256"] == trusted
    assert bridge._library.get_entry(eid)["native_overwrite_sha256"] == trusted
    assert not bridge.save_item_edits(iid, None, "overwrite")["ok"]
    assert epub.read_bytes() == foreign
    assert Path(str(epub) + ".bak").read_bytes() == original


@pytest.mark.parametrize("substitute", [False, True])
def test_final_replace_rechecks_sha_on_retry(bridge, epub, monkeypatch, substitute):
    iid, item = _process(bridge, epub)
    real_replace = os.replace
    attempts = []

    def busy_once(src, dst):
        if win_long_path(dst) == win_long_path(epub):
            attempts.append(dst)
            if len(attempts) == 1:
                if substitute:
                    epub.write_bytes(b"foreign")
                raise PermissionError("busy")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", busy_once)
    res = bridge.save_item_edits(iid, None, "overwrite")
    if substitute:
        assert not res["ok"] and len(attempts) == 1
        assert epub.read_bytes() == b"foreign"
        assert not item.get("native_overwrite_sha256")
    else:
        assert res["ok"] and len(attempts) == 2
        assert zipfile.is_zipfile(epub)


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


def test_save_projection_rejects_corrupt_xml_and_keeps_unrelated_part(tmp_path):
    work = tmp_path / "book.fb2"
    work.write_text("<FictionBook/>", encoding="utf-8")
    foreign_part = tmp_path / "book.fb2.part"
    foreign_part.write_bytes(b"foreign")
    assert output.save_projection(work, "<broken") is False
    assert work.read_text(encoding="utf-8") == "<FictionBook/>"
    assert foreign_part.read_bytes() == b"foreign"


def test_locked_target_preserves_old_epub_and_confirmed_work_and_allows_retry_after_restart(tmp_path, monkeypatch):
    from app.server.state import StudioService

    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FB2_STUDIO_NO_WEB", "1")
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    src = make_epub(tmp_path / "lock_test.epub")

    svc = StudioService()
    svc.save_settings({"library_dir": str(lib_dir), "epub_native": True, "output_format": "epub"})
    iid, item = _process(svc, src, save_mode="sidecar")
    target = Path(item["save_target"])
    work = Path(item["work_path"])
    draft = output.draft_projection_path(work)
    old_epub = target.read_bytes()
    old_work = work.read_text(encoding="utf-8")
    foreign_part = target.with_name(target.name + ".part")
    foreign_part.write_bytes(b"keep-me")

    modified = item["editor_xml"].replace("Обычный абзац.", "Черновая правка.")
    real_replace = os.replace

    def fail_target_replace(src_p, dst_p, *a, **kw):
        if win_long_path(dst_p) == win_long_path(target):
            raise PermissionError("target locked")
        return real_replace(src_p, dst_p, *a, **kw)

    monkeypatch.setattr(output.os, "replace", fail_target_replace)
    res_fail = svc.save_item_edits(iid, modified, "sidecar")
    assert res_fail["ok"] is False
    assert target.read_bytes() == old_epub
    assert work.read_text(encoding="utf-8") == old_work
    assert draft.is_file() and "Черновая правка." in draft.read_text(encoding="utf-8")
    assert foreign_part.read_bytes() == b"keep-me"

    # Имитация перезапуска + Retry без повторного ИИ
    monkeypatch.setattr(output.os, "replace", real_replace)
    svc2 = StudioService()
    svc2.save_settings({"library_dir": str(lib_dir), "epub_native": True, "output_format": "epub"})
    reopened = svc2.open_from_library(item["library_id"])
    assert reopened["ok"] is True
    rid = reopened["active_id"]
    assert "Черновая правка." in svc2._items_by_id[rid]["editor_xml"]
    svc2._items_by_id[rid]["status"] = "error"
    svc2._items_by_id[rid]["export_failed"] = True
    svc2._items_by_id[rid].setdefault("stats", {})["result_xml"] = ""
    retried = svc2.retry_item_save(rid)
    assert retried["ok"] is True, retried
    assert "Черновая правка." in zipfile.ZipFile(target).read("OEBPS/text/ch2.xhtml").decode("utf-8")
    assert "Черновая правка." in work.read_text(encoding="utf-8")
    assert not draft.exists()


def test_crash_between_target_replace_and_work_promote_recovers_draft_on_reopen(tmp_path, monkeypatch):
    from app.server.state import StudioService

    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FB2_STUDIO_NO_WEB", "1")
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    src = make_epub(tmp_path / "crash_between.epub")

    svc = StudioService()
    svc.save_settings({"library_dir": str(lib_dir), "epub_native": True, "output_format": "epub"})
    iid, item = _process(svc, src, save_mode="sidecar")
    target = Path(item["save_target"])
    work = Path(item["work_path"])
    draft = output.draft_projection_path(work)
    old_work = work.read_text(encoding="utf-8")
    modified = item["editor_xml"].replace("Обычный абзац.", "После падения.")

    real_replace = os.replace

    def fail_work_promote(src_p, dst_p, *a, **kw):
        if win_long_path(dst_p) == win_long_path(work) and win_long_path(src_p) == win_long_path(draft):
            raise PermissionError("work locked")
        return real_replace(src_p, dst_p, *a, **kw)

    monkeypatch.setattr(output.os, "replace", fail_work_promote)
    res = svc.save_item_edits(iid, modified, "sidecar")
    assert res["ok"] is True
    assert "После падения." in zipfile.ZipFile(target).read("OEBPS/text/ch2.xhtml").decode("utf-8")
    assert work.read_text(encoding="utf-8") == old_work
    assert draft.is_file()

    # Перезапуск и открытие с полки: берёт свежую проекцию из .draft.fb2
    monkeypatch.setattr(output.os, "replace", real_replace)
    svc2 = StudioService()
    svc2.save_settings({"library_dir": str(lib_dir), "epub_native": True, "output_format": "epub"})
    reopened = svc2.open_from_library(item["library_id"])
    assert reopened["ok"] is True
    assert "После падения." in svc2._items_by_id[reopened["active_id"]]["editor_xml"]


def test_book_file_lock_normalizes_paths(tmp_path):
    from app.core.formats._staging import book_file_lock

    p = tmp_path / "sub" / "book.epub"
    dotdot = tmp_path / "sub" / ".." / "sub" / "book.epub"
    assert book_file_lock(p) is book_file_lock(dotdot)
    assert book_file_lock(p) is book_file_lock(win_long_path(p))
    if os.name == "nt":
        prefixed = "\\\\?\\" + os.path.abspath(p)
        assert book_file_lock(p) is book_file_lock(prefixed)


def test_concurrent_audit_read_and_epub_replace(bridge, epub):
    import threading
    from app.core import metadata_audit

    iid, item = _process(bridge, epub, save_mode="overwrite")
    eid = item["library_id"]
    stop = threading.Event()
    started = threading.Event()
    reads = []
    errors = []

    def audit_reader():
        started.set()
        while not stop.is_set():
            try:
                head = metadata_audit.read_book_head(epub)
                reads.append(head)
            except Exception as exc:
                errors.append(exc)

    t = threading.Thread(target=audit_reader, daemon=True)
    t.start()
    assert started.wait(timeout=2.0)
    try:
        base_xml = item["editor_xml"]
        assert "Обычный абзац." in base_xml
        for n in range(15):
            xml_n = base_xml.replace("Обычный абзац.", f"Прогон {n}.")
            res = bridge.save_item_edits(iid, xml_n, "overwrite")
            assert res["ok"], f"save #{n} failed: {res}"
            meta_res = bridge.edit_library_book_metadata(eid, {"title": f"Книга {n}"})
            assert meta_res["ok"] and meta_res["file_written"], f"meta #{n} failed: {meta_res}"
    finally:
        stop.set()
        t.join(timeout=5.0)

    assert not errors, errors
    assert reads and all(r["fmt"] == "epub" and r["text_head"] for r in reads)
    with zipfile.ZipFile(epub, "r") as archive:
        assert "Прогон 14." in archive.read("OEBPS/text/ch2.xhtml").decode("utf-8")
        assert any("Книга 14" in archive.read(n).decode("utf-8") for n in archive.namelist() if n.endswith(".opf"))
    # Ни один дескриптор не утёк: файл можно сразу переименовать и вернуть обратно.
    probe = epub.with_name("probe_unlocked.epub")
    os.replace(epub, probe)
    os.replace(probe, epub)
