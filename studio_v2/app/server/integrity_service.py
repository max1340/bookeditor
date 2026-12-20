from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from app.core import diagnostics as diag, i18n, integrity as lib_integrity
from app.core import integrity_cleanup as lib_integrity_cleanup, library as lib_store

_log = logging.getLogger(__name__)


class IntegrityService:
    # ------------------------------------------------------------------ проверка целостности (этап 17)

    def start_integrity_check(self, ids: list | None = None) -> dict:
        """Запускает фоновую read-only проверку библиотеки (повторный вызов во время работы возвращает текущее состояние)."""
        lang = self._lang()
        wanted = [str(x).strip() for x in ids if str(x).strip()] if isinstance(ids, list) and ids else None
        with self._integrity_lock:
            if self._integrity_state.get("running"):
                return {"ok": True, **lib_integrity.localize_report(self._integrity_state, lang)}
            self._integrity_seq += 1
            seq = self._integrity_seq
            cancel_ev = threading.Event()
            self._integrity_cancel = cancel_ev
            snap = lib_integrity.empty_state(lang)
            snap["running"] = True
            snap["phase"] = "books"
            snap["started_at"] = time.time()
            self._integrity_state = snap
            th = threading.Thread(
                target=self._integrity_worker,
                args=(seq, cancel_ev, wanted),
                daemon=True,
                name=f"integrity-check-{seq}",
            )
            self._integrity_thread = th
        th.start()
        return {"ok": True, **lib_integrity.localize_report(snap, lang)}

    def get_integrity_check(self) -> dict:
        """Возвращает текущий снимок проверки целостности без дискового IO."""
        lang = self._lang()
        with self._integrity_lock:
            snap = dict(self._integrity_state)
        return {"ok": True, **lib_integrity.localize_report(snap, lang)}

    def _integrity_dirs(self) -> tuple[Path, Path | None]:
        lib = self._settings.get("library_dir") or lib_store.get_default_library_output_dir()
        return Path(self._library.data_dir), (Path(lib) if lib else None)

    def integrity_cleanup(self, paths: list | None = None) -> dict:
        """Убирает в корзину лишние файлы, найденные проверкой целостности (после повторной проверки каждого пути)."""
        if self._running:
            return {"ok": False, "message": i18n.tr("state.integrity_busy_processing", self._lang())}
        wanted = [str(x) for x in paths if str(x).strip()] if isinstance(paths, list) else []
        if not wanted:
            return {"ok": False, "message": i18n.tr("state.integrity_no_selection", self._lang())}
        with self._integrity_lock:
            if self._integrity_state.get("running"):
                return {"ok": False, "message": i18n.tr("state.integrity_still_running", self._lang())}
        data_dir, lib_dir = self._integrity_dirs()
        res = lib_integrity_cleanup.cleanup(data_dir, lib_dir, wanted, lang=self._lang())
        _log.info("Уборка по проверке целостности: в корзину %d, пропущено %d, ошибок %d",
                  len(res["moved"]), len(res["skipped"]), len(res["errors"]))
        return {"ok": True, **res}

    def integrity_reveal(self, path: str) -> dict:
        data_dir, lib_dir = self._integrity_dirs()
        target = lib_integrity_cleanup.revealable(data_dir, lib_dir, str(path or ""), self._lang())
        if target is None:
            return {"ok": False, "message": i18n.tr("state.file_not_found", self._lang())}
        ok, msg = self._open_path_in_explorer(target, select_file=True)
        return {"ok": bool(ok), "message": msg}

    def cancel_integrity_check(self) -> dict:
        """Запрашивает отмену активной проверки целостности."""
        lang = self._lang()
        with self._integrity_lock:
            if self._integrity_cancel is not None and self._integrity_state.get("running"):
                self._integrity_cancel.set()
                self._integrity_state = {**self._integrity_state, "cancelling": True}
            snap = dict(self._integrity_state)
        return {"ok": True, **lib_integrity.localize_report(snap, lang)}

    def _integrity_worker(self, seq: int, cancel_event: threading.Event, ids: list[str] | None) -> None:
        started_at = time.time()
        last_emit = 0.0
        library_dir = self._settings.get("library_dir") or lib_store.get_default_library_output_dir()
        data_dir = self._library.data_dir

        def on_progress(snap: dict) -> None:
            nonlocal last_emit
            with self._integrity_lock:
                if self._integrity_seq != seq:
                    return
                updated = dict(snap)
                updated["started_at"] = started_at
                if not updated.get("running"):
                    updated["finished_at"] = time.time()
                self._integrity_state = updated
            now = time.monotonic()
            if updated.get("running") and (now - last_emit >= 0.15 or updated.get("done") == updated.get("total")):
                last_emit = now
                self._push_event({
                    "type": "integrity_progress",
                    "done": int(updated.get("done") or 0),
                    "total": int(updated.get("total") or 0),
                    "phase": str(updated.get("phase") or "books"),
                    "cancelling": bool(updated.get("cancelling")),
                })

        try:
            final = lib_integrity.run_integrity_check(
                data_dir,
                library_dir,
                entry_ids=ids,
                cancel_event=cancel_event,
                on_progress=on_progress,
                lang=self._lang(),
            )
            with self._integrity_lock:
                if self._integrity_seq != seq:
                    return
                final["started_at"] = started_at
                final["finished_at"] = time.time()
                self._integrity_state = final
            summ = final.get("summary") or {}
            _log.info(
                "Проверка целостности завершена (cancelled=%s, total=%s, ok=%s, warn=%s, err=%s, unavail=%s, extras=%s, intents=%s)",
                bool(final.get("cancelled")),
                summ.get("total", 0),
                summ.get("ok", 0),
                summ.get("warning", 0),
                summ.get("error", 0),
                summ.get("unavailable", 0),
                summ.get("extras", 0),
                summ.get("intents", 0),
            )
            self._push_event({
                "type": "integrity_done",
                "cancelled": bool(final.get("cancelled")),
                "summary": dict(summ),
            })
        except Exception as exc:
            _log.warning("Ошибка проверки целостности: %s", exc)
            with self._integrity_lock:
                if self._integrity_seq != seq:
                    return
                cur = dict(self._integrity_state)
                cur["running"] = False
                cur["cancelling"] = False
                cur["phase"] = "error"
                cur["error"] = diag.mask_secrets(f"{type(exc).__name__}: {exc}")
                cur["finished_at"] = time.time()
                self._integrity_state = cur
            self._push_event({"type": "integrity_done", "cancelled": False, "error": cur["error"]})
