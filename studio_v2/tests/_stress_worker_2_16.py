# -*- coding: utf-8 -*-
"""Дочерний воркер для стресс-тестов этапа 19 (план 2.16).

Запускается родительским тестом в отдельном процессе на изолированном профиле:
``python3.13.exe _stress_worker_2_16.py <action> <payload.json>``.
При срабатывании ``durable.crash_point`` завершается через ``os._exit(86)``.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import sys
import time
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
STUDIO_DIR = TESTS_DIR.parent
for _p in (str(STUDIO_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.core import diskspace, durable, integrity  # noqa: E402
from app.core import library as lib_store  # noqa: E402
from app.core import recovery as rec  # noqa: E402
from app.core.pipeline import engine as bc  # noqa: E402
from app.server.state import StudioService  # noqa: E402


def _fb2(title: str = "Песок", first: str = "Хью", last: str = "Хауи") -> str:
    paras = "".join(
        f"<p>Обычный абзац номер {i} книги с достаточным количеством слов для проверки.</p>" for i in range(6)
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">\n'
        f"  <description><title-info><book-title>{title}</book-title>"
        f"<author><first-name>{first}</first-name><last-name>{last}</last-name></author>"
        "<lang>ru</lang></title-info></description>\n"
        f"  <body><section><title><p>Глава 1</p></title>{paras}</section></body>\n"
        "</FictionBook>\n"
    )


def _paths(profile: Path) -> tuple[Path, Path, Path]:
    return profile / "cfg.json", profile / "lib", profile / "Books"


def _service(profile: Path, **settings) -> StudioService:
    cfg, lib_dir, books_dir = _paths(profile)
    svc = StudioService(config_path=cfg, library_data_dir=lib_dir)
    cur = dict(svc._settings)
    cur["library_dir"] = str(books_dir)
    cur["save_mode"] = "library"
    cur["metadata_review_on_save"] = "off"
    cur["epub_native"] = True
    cur.update(settings)
    svc._settings = svc._store.save(cur)
    if not svc.wait_recovery(30):
        raise RuntimeError("recovery timeout")
    return svc


def _process_sync(svc: StudioService, src: Path, *, save_mode: str = "library", **extra) -> tuple[str, dict]:
    added = svc.add_paths([str(src)])
    item_id = next(q["id"] for q in added["queue"] if svc._items_by_id[q["id"]]["path"] == str(src))
    if src.suffix.lower() == ".epub":
        svc._items_by_id[item_id]["output_format"] = "epub"  # нативный EPUB → EPUB: выбор формата книги
    if extra:
        svc._items_by_id[item_id].update(extra)
    res = svc.start_processing({"use_ai": False, "save_mode": save_mode, "item_id": item_id})
    if not res.get("ok"):
        raise RuntimeError(f"start_processing failed: {res}")
    deadline = time.time() + 60
    while svc._running and time.time() < deadline:
        time.sleep(0.02)
    if svc._running:
        raise RuntimeError("processing timeout")
    item = svc._items_by_id[item_id]
    if item.get("status") != "done":
        raise RuntimeError(f"item failed: {item.get('error_detail') or item}")
    return item_id, item


def _act_recover(profile: Path, payload: dict) -> dict:
    cfg, lib_dir, books_dir = _paths(profile)
    unavail = {rec.norm_path(p) for p in (payload.get("simulate_unavailable_paths") or [])}
    if unavail:
        orig_avail = rec.DiskProbe.available

        def _fake_avail(self, path):
            if rec.norm_path(path) in unavail:
                return False
            return orig_avail(self, path)

        rec.DiskProbe.available = _fake_avail  # type: ignore[method-assign]
    svc = _service(profile)
    svc.flush_background_writes(timeout=None)
    rep = integrity.run_integrity_check(lib_dir, library_dir=books_dir, lang="ru")
    return {
        "ok": True,
        "recovery_status": svc.recovery_status(),
        "entries": svc._library.list_entries(checkpoint_pct_fn=bc.get_proofread_checkpoint_pct),
        "conflicts": svc.recovery_conflicts().get("conflicts") or [],
        "aliases": svc._library.author_aliases.aliases(),
        "batches": svc._library.author_aliases.batches(),
        "integrity_summary": rep.get("summary") or {},
        "integrity_books": rep.get("books") or [],
        "integrity_extras": rep.get("extras") or [],
        "integrity_intents": rep.get("intents") or [],
    }


def _act_setup_fb2_draft(profile: Path, payload: dict) -> dict:
    src_dir = profile / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    name = str(payload.get("filename") or "book.fb2")
    src = src_dir / name
    src.write_text(
        _fb2(
            title=str(payload.get("title") or "Песок"),
            first=str(payload.get("first") or "Хью"),
            last=str(payload.get("last") or "Хауи"),
        ),
        encoding="utf-8",
    )
    svc = _service(profile, **dict(payload.get("settings") or {}))
    iid, item = _process_sync(svc, src, save_mode="library")
    fin_res = None
    if payload.get("finalize"):
        fin_res = svc.finalize_item(iid)
        if not fin_res.get("ok"):
            raise RuntimeError(f"finalize failed: {fin_res}")
    svc.flush_background_writes(timeout=None)
    lid = str(item["library_id"])
    entry = svc._library.get_entry(lid) or {}
    return {
        "ok": True,
        "item_id": iid,
        "library_id": lid,
        "source_path": str(src),
        "output_path": str(entry.get("output_path") or ""),
        "work_path": str(svc._library.work_copy_path(lid)),
        "entry": entry,
        "finalize": fin_res,
    }


def _act_setup_native_epub_draft(profile: Path, payload: dict) -> dict:
    from test_epub_native import CH1, CH2, make_epub

    src_dir = profile / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    src = src_dir / str(payload.get("filename") or "native.epub")
    make_epub(
        src,
        ch1=payload.get("ch1") or CH1,
        ch2=payload.get("ch2") or CH2,
    )
    svc = _service(profile, epub_native=True, **dict(payload.get("settings") or {}))
    iid, item = _process_sync(svc, src, save_mode="library")
    fin_res = None
    if payload.get("finalize"):
        fin_res = svc.finalize_item(iid)
        if not fin_res.get("ok"):
            raise RuntimeError(f"native finalize failed: {fin_res}")
    svc.flush_background_writes(timeout=None)
    lid = str(item["library_id"])
    entry = svc._library.get_entry(lid) or {}
    work = svc._library.work_copy_path(lid)
    draft = work.with_name(work.stem + ".draft.fb2")
    return {
        "ok": True,
        "item_id": iid,
        "library_id": lid,
        "source_path": str(src),
        "output_path": str(entry.get("output_path") or ""),
        "work_path": str(work),
        "draft_path": str(draft),
        "baseline_path": str(svc._library.baseline_path(lid)),
        "native_sha256": str(entry.get("native_sha256") or ""),
        "entry": entry,
        "finalize": fin_res,
    }


def _act_finalize_entry(profile: Path, payload: dict) -> dict:
    svc = _service(profile)
    eid = str(payload["entry_id"])
    opened = svc.open_from_library(eid)
    if not opened.get("ok"):
        raise RuntimeError(f"open_from_library failed: {opened}")
    iid = str(opened["review_item"]["id"])
    edit_rep = payload.get("edit_replace")
    if isinstance(edit_rep, (list, tuple)) and len(edit_rep) == 2:
        old_s, new_s = str(edit_rep[0]), str(edit_rep[1])
        cur_xml = str(svc._items_by_id[iid].get("editor_xml") or "")
        if old_s not in cur_xml:
            raise RuntimeError(f"edit_replace target not found: {old_s!r}")
        res = svc.save_item_edits(iid, cur_xml.replace(old_s, new_s, 1), save_mode="library")
    else:
        res = svc.finalize_item(iid, save_mode="library")
    svc.flush_background_writes(timeout=None)
    return {"ok": bool(res.get("ok")), "result": res, "entry": svc._library.get_entry(eid)}


def _act_batch_finalize(profile: Path, payload: dict) -> dict:
    svc = _service(profile, epub_native=True)
    res = svc.finalize_all_ready(save_mode="library")
    svc.flush_background_writes(timeout=None)
    return {"ok": bool(res.get("ok", True)), "result": res, "entries": svc._library.list_entries()}


def _act_apply_passport(profile: Path, payload: dict) -> dict:
    svc = _service(profile)
    eid = str(payload["entry_id"])
    prop = dict(payload["prop"])
    if isinstance(prop.get("author_parts"), list):
        prop["author_parts"] = tuple(prop["author_parts"])
    with svc._book_save_lock:
        res = svc._apply_book_metadata_locked(eid, prop, verified=bool(payload.get("verified", True)))
    svc.flush_background_writes(timeout=None)
    return {"ok": bool(res.get("ok")), "result": res, "entry": svc._library.get_entry(eid)}


def _act_relocate_dir(profile: Path, payload: dict) -> dict:
    svc = _service(profile)
    eid = str(payload["entry_id"])
    entry = svc._library.get_entry(eid)
    if not entry:
        raise RuntimeError(f"entry not found: {eid}")
    books_dir = Path(svc._settings["library_dir"])
    old_dir = Path(entry.get("book_dir") or Path(entry["output_path"]).parent)
    if payload.get("case_only"):
        new_dir = old_dir.with_name(str(payload["title"]))
    else:
        new_dir, _, _ = lib_store.resolve_library_book_paths(
            books_dir, author=str(payload["author"]), title=str(payload["title"]),
            source_path=entry.get("source_path") or entry.get("output_path") or "", create=False,
        )
    res = lib_store.relocate_book_dir(
        books_dir,
        old_dir,
        new_dir,
        output_path=entry.get("output_path") or "",
        backup_path=entry.get("backup_path") or "",
        protected_paths=payload.get("protected_paths") or (),
        on_plan=lambda plan: svc._begin_relocate_intent(eid, plan),
    )
    patch = {k: res[k] for k in ("book_dir", "output_path", "backup_path") if res.get(k)}
    if patch:
        sess = svc._library.load_session(eid)
        svc._library.patch_entry(eid, patch, session_payload=svc._sync_session_paths(sess, patch))
    svc._close_reloc_intent()
    svc.flush_background_writes(timeout=None)
    return {"ok": bool(res.get("ok")), "result": res, "entry": svc._library.get_entry(eid)}


def _act_merge_authors(profile: Path, payload: dict) -> dict:
    svc = _service(profile)
    res = svc.merge_authors(
        list(payload["sources"]),
        str(payload["into"]),
        mark_verified=bool(payload.get("mark_verified", True)),
    )
    svc.flush_background_writes(timeout=None)
    return {"ok": bool(res.get("ok")), "result": res}


def _act_add_format(profile: Path, payload: dict) -> dict:
    svc = _service(profile)
    res = svc.export_library_copy(str(payload["entry_id"]), str(payload["fmt"]), "", managed=True)
    svc.flush_background_writes(timeout=None)
    return {"ok": bool(res.get("ok")), "result": res}


def _act_convert_format(profile: Path, payload: dict) -> dict:
    svc = _service(profile)
    res = svc.convert_library_entry(str(payload["entry_id"]), str(payload["fmt"]))
    svc.flush_background_writes(timeout=None)
    return {"ok": bool(res.get("ok")), "result": res, "entry": svc._library.get_entry(str(payload["entry_id"]))}


def _act_version_output(profile: Path, payload: dict) -> dict:
    adj_dir = profile / "adjacent"
    adj_dir.mkdir(parents=True, exist_ok=True)
    src = adj_dir / str(payload.get("filename") or "book.fb2")
    if not src.is_file():
        src.write_text(_fb2(title=str(payload.get("title") or "Версия")), encoding="utf-8")
    existing = adj_dir / str(payload.get("existing_name") or "book_fixed.fb2")
    if payload.get("create_existing") and not existing.is_file():
        existing.write_text(_fb2(title="Первая версия"), encoding="utf-8")
    eng = bc.FB2RepairEngineV2()
    res = eng.process_file(
        src,
        use_ai=False,
        ai_metadata=False,
        ai_headings=True,
        ai_ocr=False,
        ai_proofread=False,
        save_mode="sidecar",
        write_output=True,
        preserve_version_outputs=True,
        output_format="fb2",
        checkpoint_dir=profile / "lib" / "checkpoints",
        work_dir=profile / "lib" / "work",
    )
    return {"ok": res.get("status") == "done", "fixed_path": res.get("fixed_path"), "stats": {"status": res.get("status")}}


def _act_fault_op(profile: Path, payload: dict) -> dict:
    fault = str(payload["fault"])
    op = str(payload["op"])
    op_payload = dict(payload.get("op_payload") or {})

    if fault == "enospc_precheck":
        from collections import namedtuple
        Usage = namedtuple("Usage", "total used free")
        diskspace._disk_usage = lambda _p: Usage(1024 * 1024, 1024 * 1024 - 1024, 1024)
    elif fault == "enospc_mid_write":
        real_fsync = os.fsync
        skip_lib = str((profile / "lib" / "recovery").resolve()).lower()
        calls = {"n": 0}

        def fail_fsync(fd):
            # Срываем только запись книги, не запись намерения recovery.
            calls["n"] += 1
            if calls["n"] >= int(payload.get("fail_on_call", 2)):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_fsync(fd)

        def fail_replace(src, dst, *a, **kw):
            s_dst = os.fspath(dst).lower()
            if skip_lib not in s_dst and "\\recovery\\" not in s_dst:
                raise OSError(errno.ENOSPC, "No space left on device")
            return _orig_replace(src, dst, *a, **kw)

        _orig_replace = os.replace
        if payload.get("fail_at") == "replace":
            os.replace = fail_replace  # type: ignore[assignment]
        else:
            os.fsync = fail_fsync  # type: ignore[assignment]
    elif fault == "permission_error":
        _orig_replace = os.replace
        skip_lib = str((profile / "lib" / "recovery").resolve()).lower()

        def fail_perm(src, dst):
            s_dst = os.fspath(dst).lower()
            if skip_lib not in s_dst and "\\recovery\\" not in s_dst and not s_dst.endswith("library.json"):
                raise PermissionError(13, "Access is denied")
            return _orig_replace(src, dst)

        os.replace = fail_perm  # type: ignore[assignment]
    elif fault == "unavailable_vol":
        orig_vol = diskspace._volume_of
        target_sub = str(payload.get("unavailable_prefix") or "Books").lower()

        def fail_vol(path):
            s = str(path or "").lower()
            if target_sub in s:
                return diskspace.VolumeRef(key="drv:Z:", label="Z:", probe="")
            return orig_vol(path)

        diskspace._volume_of = fail_vol
    else:
        raise ValueError(f"Unknown fault: {fault}")

    handlers = {
        "finalize_entry": _act_finalize_entry,
        "apply_passport": _act_apply_passport,
        "add_format": _act_add_format,
        "convert_format": _act_convert_format,
        "merge_authors": _act_merge_authors,
    }
    return handlers[op](profile, op_payload)


def _act_corrupt_index_write_refused(profile: Path, _payload: dict) -> dict:
    _, lib_dir, _ = _paths(profile)
    store = lib_store.LibraryStore(lib_dir)
    store._quarantine_corrupt_index = lambda _exc: None  # type: ignore[method-assign]
    entries = store.list_entries()
    refused = False
    try:
        store.upsert_entry({"id": "new_bad", "title": "ShouldFail", "status": "done"})
    except lib_store.IndexDamagedError:
        refused = True
    return {"ok": refused, "refused": refused, "entries_count": len(entries)}


def _act_resolve_conflict(profile: Path, payload: dict) -> dict:
    svc = _service(profile)
    res = svc.recovery_resolve(str(payload["op_id"]), str(payload["choice"]))
    svc.flush_background_writes(timeout=None)
    return {"ok": bool(res.get("ok")), "result": res, "conflicts": svc.recovery_conflicts().get("conflicts") or []}


ACTIONS = {
    "recover": _act_recover,
    "setup_fb2_draft": _act_setup_fb2_draft,
    "setup_native_epub_draft": _act_setup_native_epub_draft,
    "finalize_entry": _act_finalize_entry,
    "batch_finalize": _act_batch_finalize,
    "apply_passport": _act_apply_passport,
    "relocate_dir": _act_relocate_dir,
    "merge_authors": _act_merge_authors,
    "add_format": _act_add_format,
    "convert_format": _act_convert_format,
    "version_output": _act_version_output,
    "fault_op": _act_fault_op,
    "corrupt_index_write_refused": _act_corrupt_index_write_refused,
    "resolve_conflict": _act_resolve_conflict,
}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    if len(sys.argv) < 3:
        sys.stderr.write("usage: _stress_worker_2_16.py <action> <payload.json>\n")
        return 2
    action = sys.argv[1]
    payload_path = Path(sys.argv[2])
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    profile = Path(os.environ["FB2RS_TEST_PROFILE"])
    if action not in ACTIONS:
        raise ValueError(f"Unknown action: {action}")
    out = ACTIONS[action](profile, payload)
    sys.stdout.write(json.dumps(out, ensure_ascii=False, default=str))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
