from __future__ import annotations

from pathlib import Path

from app.core import i18n, library as lib_store
from app.core.library_trash import RestoreConflict
from app.core.pipeline import engine as bc
from app.server.library_sync import _PENDING_SESSION_FLUSH, _PENDING_SESSION_LOCK


class LibraryRemovalService:
    def _trash_failure(self, code="trash_failed"):
        return {"ok": False, "code": code, "message": i18n.tr("state." + code, self._lang())}

    def library_trash(self, action="list", token="") -> dict:
        trash = self._library.trash
        try:
            with self._book_save_lock:
                if action == "list":
                    return {"ok": True, "items": trash.list_items()}
                if self._running:
                    return self._trash_failure("cannot_clear_lib_running")
                gate = self._recovery_gate()
                if gate is not None:
                    return gate
                if action == "restore":
                    eid = trash.restore(token)
                    for item in list(self._items_by_id.values()):
                        if item.get("_detached_id") == eid:
                            item["library_id"] = eid
                            item.pop("_library_detached", None)
                            item.pop("_detached_id", None)
                elif action == "discard":
                    trash.discard(token)
                else:
                    return self._trash_failure()
                return {"ok": True, "items": trash.list_items(), "library": self._list_library()}
        except RestoreConflict:
            return self._trash_failure("trash_conflict")
        except (OSError, ValueError, TypeError, KeyError):
            return self._trash_failure()

    def _detach_library_items_locked(self, entry_ids: set[str]) -> None:
        with _PENDING_SESSION_LOCK:
            for eid in entry_ids:
                _PENDING_SESSION_FLUSH.pop(eid, None)
        for item in list(self._items_by_id.values()):
            if item.get("library_id") in entry_ids:
                self._cancel_lib_sync_timer(item["id"])
                item["_detached_id"] = item.pop("library_id")
                item.pop("_session_error", None)
                item["_library_detached"] = True

    def remove_library_entry(self, entry_id: str, delete_files: bool = False) -> dict:
        with self._book_save_lock:
            try:
                return self._remove_library_entry_locked(entry_id.strip(), delete_files)
            except (OSError, ValueError):
                return self._trash_failure()

    def _remove_library_entry_locked(self, entry_id: str, delete_files: bool) -> dict:
        entry = self._library.get_entry(entry_id, checkpoint_pct_fn=bc.get_proofread_checkpoint_pct)
        if entry is not None and self._processing_entry_match(
            entry_id, str(entry.get("source_path") or "")
        ) is not None:
            return {
                "ok": False,
                "message": i18n.tr("state.cannot_remove_lib_running", self._lang()),
            }
        lib_root = Path(self._settings.get("library_dir") or lib_store.get_default_library_output_dir())
        res = self._library.delete_entry(
            entry_id,
            delete_files=bool(delete_files),
            library_dir=lib_root,
        )
        if res.get("draft_blocked"):
            return {"ok": False, "code": "draft_protected", "message": i18n.tr("state.draft_protected", self._lang())}
        if res.get("removed"):
            self._detach_library_items_locked({entry_id})
        if delete_files and entry is not None and entry.get("source_path"):
            try:
                bc.clear_proofread_checkpoint(Path(str(entry["source_path"])))
            except Exception:
                pass
        return {
            "ok": True,
            "removed": bool(res.get("removed")),
            "delete_files": bool(delete_files),
            "deleted_files": res.get("deleted_files", []),
            "deleted_dirs": res.get("deleted_dirs", []),
            "skipped_outside": res.get("skipped_outside", []),
            "skipped_files": res.get("skipped_files", []),
            "errors": res.get("errors", []),
            "library": self._list_library(),
        }

    def clear_library(self, delete_files: bool = False) -> dict:
        with self._book_save_lock:
            try:
                return self._clear_library_locked(delete_files)
            except (OSError, ValueError):
                return self._trash_failure()

    def _clear_library_locked(self, delete_files: bool) -> dict:
        if self._running:
            return {
                "ok": False,
                "message": i18n.tr("state.cannot_clear_lib_running", self._lang()),
            }
        lib_root = Path(self._settings.get("library_dir") or lib_store.get_default_library_output_dir())
        entries = self._library.list_entries()
        res = self._library.clear_library(
            delete_files=bool(delete_files),
            library_dir=lib_root,
        )
        if res.get("draft_blocked"):
            return {"ok": False, "code": "draft_protected", "message": i18n.tr("state.draft_protected", self._lang())}
        self._detach_library_items_locked({e["id"] for e in entries})
        if delete_files:
            for entry in entries:
                src_s = str(entry.get("source_path") or "").strip()
                if src_s:
                    try:
                        bc.clear_proofread_checkpoint(Path(src_s))
                    except Exception:
                        pass
        with self._author_ai_lock:
            self._author_ai["seq"] += 1
            self._author_ai.update({
                "running": False,
                "done": 0,
                "total": 0,
                "groups": [],
                "error": "",
                "model": "",
                "checked": False,
                "checked_names": set(),
            })
        try:
            self._library.author_ai_cache.clear()
        except Exception:
            pass
        return {
            "ok": True,
            "removed_count": int(res.get("removed_count", 0)),
            "delete_files": bool(delete_files),
            "deleted_files": res.get("deleted_files", []),
            "deleted_dirs": res.get("deleted_dirs", []),
            "skipped_outside": res.get("skipped_outside", []),
            "skipped_files": res.get("skipped_files", []),
            "errors": res.get("errors", []),
            "library_dir": str(lib_root),
            "library": self._list_library(),
        }
