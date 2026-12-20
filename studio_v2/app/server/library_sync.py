"""Состояние черновика, отложенные сессии и синхронизация полки."""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from app.core import diagnostics as diag, library as lib_store, messages as msg_catalog, metadata_fix as mfix
from app.core.formats import registry as fmt_registry
from app.core.languages.base import get_language_profile
from app.core.pipeline import engine as bc

_log = logging.getLogger(__name__)

# Переоткрытие книги в другом экземпляре сервиса может завершить отложенную запись.
_PENDING_SESSION_FLUSH: dict[str, dict] = {}
_PENDING_SESSION_LOCK = threading.Lock()


def _language_fields(source: dict) -> dict:
    """Keep the source language distinct from the user-selected processing profile."""
    language = str(source.get("language") or "").strip().lower()
    override = str(source.get("language_override") or "")
    code = override or source.get("language_profile")
    if not code and language:
        code = get_language_profile(language).code
    return {"language": language, "language_override": override, "language_profile": code or ""}


class LibrarySyncService:
    def _has_unsaved_changes(self) -> bool:
        """Есть правки, которых нет ни в итоговом файле, ни в сохранённом черновике приложения.

        Черновик (обработан, ещё не «Сохранить книгу») хранится в ``sessions/`` + ``work/`` и
        переживает перезапуск и обновление — он не мешает установке обновления, если отложенная
        запись его сессии уже выполнена (её сбрасывает ``_cancel_all_lib_sync_timers(flush=True)``).
        """
        return any(
            isinstance(it, dict) and (self._session_outdated(it) or
                                     (it.get("_unsaved") and not self._is_persisted_draft(it)))
            for it in list(self._items_by_id.values())
        )

    def _is_persisted_draft(self, item: dict) -> bool:
        """Черновик книги целиком лежит в служебной папке (сессия записана, отложенных записей нет)."""
        if item.get("status") != "done" or item.get("finalized") is not False:
            return False
        entry_id = str(item.get("library_id") or "")
        if self._session_outdated(item):
            return False
        if not entry_id or item.get("_xml_dirty_decisions"):
            return False
        if str(item.get("id") or "") in self._lib_sync_timers:
            return False
        with _PENDING_SESSION_LOCK:
            if entry_id in _PENDING_SESSION_FLUSH:
                return False
        try:
            return (self._library.sessions_dir / f"{entry_id}.json.gz").is_file() and \
                self._library.get_entry(entry_id) is not None
        except Exception:
            return False

    def _cancel_lib_sync_timer(self, item_id: str, *, flush: bool = False) -> None:
        t = self._lib_sync_timers.pop(item_id, None)
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass
        if flush:
            item = self._items_by_id.get(item_id)
            if item is not None and (item.get("_xml_dirty_decisions") or self._session_outdated(item)):
                try:
                    self._materialize_pending_xml_decisions(item)
                    self._sync_library_if_tracked(item)
                except Exception:
                    pass

    def _cancel_all_lib_sync_timers(self, *, flush: bool = False) -> None:
        ids = list(self._lib_sync_timers.keys())
        for iid in ids:
            self._cancel_lib_sync_timer(iid)
        if flush:
            # Отложенные записи сессии (таймеры и индекс без gzip) тоже сбрасываются: правки
            # черновика должны пережить закрытие окна и установку обновления.
            with _PENDING_SESSION_LOCK:
                pending_eids = set(_PENDING_SESSION_FLUSH.keys())
            for it in list(self._items_by_id.values()):
                if (
                    it.get("_xml_dirty_decisions")
                    or self._session_outdated(it)
                    or str(it.get("id") or "") in ids
                    or str(it.get("library_id") or "") in pending_eids
                ):
                    if self._is_item_in_current_run(str(it.get("id") or "")):
                        continue
                    try:
                        self._materialize_pending_xml_decisions(it)
                        self._sync_library_if_tracked(it)
                    except Exception:
                        pass

    def _schedule_lib_sync(self, item: dict, delay: float = 1.0) -> None:
        item_id = str(item.get("id") or "")
        if not item_id:
            return
        self._cancel_lib_sync_timer(item_id)

        def _bg():
            try:
                if self._lib_sync_timers.get(item_id) is not timer:
                    return
                self._lib_sync_timers.pop(item_id, None)
                if self._is_item_in_current_run(item_id):
                    return
                try:
                    self._materialize_pending_xml_decisions(item)
                    self._sync_library_if_tracked(item, return_library=False)
                except Exception:
                    pass
            finally:
                with self._lib_sync_active_lock:
                    self._lib_sync_active.discard(timer)

        timer = threading.Timer(delay, _bg)
        timer.daemon = True
        with self._lib_sync_active_lock:
            self._lib_sync_active = {t for t in self._lib_sync_active if t.is_alive()}
            self._lib_sync_active.add(timer)
        self._lib_sync_timers[item_id] = timer
        timer.start()

    def flush_background_writes(self, timeout: float | None = 10.0) -> bool:
        """Сбрасывает отложенные записи библиотеки и дожидается уже идущих фоновых записей.

        Отложенные таймеры отменяются, их данные пишутся сразу (как при закрытии окна), а таймер,
        который уже выполняется, дожидается завершения. После возврата ни одна отложенная запись
        ``library.json``/сессии этого сервиса больше не придёт. ``False`` — не дождались за ``timeout``;
        ``timeout=None`` — без ограничения (закрытие окна и установка обновления).
        """
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        self._cancel_all_lib_sync_timers(flush=True)
        with self._lib_sync_active_lock:
            active = list(self._lib_sync_active)
        for t in active:
            if t is threading.current_thread():
                continue
            t.join(None if deadline is None else max(0.0, deadline - time.monotonic()))
        with self._lib_sync_active_lock:
            self._lib_sync_active = {t for t in self._lib_sync_active if t.is_alive()}
            return not self._lib_sync_active and not any(
                self._session_outdated(it) for it in list(self._items_by_id.values())
            )

    def _is_app_service_path(self, path_s: str) -> bool:
        """Путь внутри служебной папки библиотеки (work/, baselines/, sessions/) — не файл книги."""
        data_dir = Path(self._library.data_dir)
        try:
            return any(
                lib_store.LibraryStore._is_strictly_within(Path(path_s), data_dir / sub)
                for sub in ("work", "baselines", "sessions")
            )
        except Exception:
            return False

    def _item_finalized(self, item: dict, *, file_saved: bool | None = None, entry_id: str = "") -> bool:
        """Записан ли итоговый файл книги по «Сохранить» (а не только черновик в служебной папке).

        Флаг книги ставит обработка (черновик → ``False``) и сохранение (``True``). Если флага нет
        (книга из старой версии), берётся запись библиотеки; у старых записей без поля —
        «готовый файл существует».
        """
        if "finalized" in item:
            return bool(item.get("finalized"))
        eid = str(entry_id or item.get("library_id") or "")
        if eid:
            try:
                prev = self._library.get_entry(eid)
            except Exception:
                prev = None
            if prev is not None and "finalized" in prev:
                return bool(prev.get("finalized"))
        if item.get("status") != "done":
            return False  # книга очереди до обработки: save_target — лишь будущий путь (часто сам исходник)
        if file_saved is None:
            out_s = str(item.get("save_target") or (item.get("stats") or {}).get("fixed_path") or "")
            file_saved = bool(out_s and not self._is_app_service_path(out_s) and Path(out_s).is_file())
        return bool(file_saved)

    def _prior_final_output(self, item: dict) -> str:
        """Готовый файл книги от прошлого «Сохранить» («» — его нет).

        Флаг ``finalized`` после первой повторной обработки уже ``False``, поэтому прежний файл
        подтверждается и записью библиотеки: её ``output_path`` принадлежит только этой книге.
        Путь очереди до первой обработки (часто сам исходник) готовым файлом не считается.
        """
        cur = str(item.get("save_target") or "")
        if not cur or self._is_app_service_path(cur):
            return ""
        try:
            if not Path(cur).is_file():
                return ""
        except OSError:
            return ""
        if self._item_finalized(item):
            return cur
        eid = str(item.get("library_id") or "")
        if not eid:
            return ""
        try:
            owned = self._library.exclusive_output(eid)
        except Exception:
            return ""
        if owned is None:
            return ""
        same = os.path.normcase(os.path.abspath(str(owned))) == os.path.normcase(os.path.abspath(cur))
        return cur if same else ""

    def _save_item_to_library(
        self, item: dict, *, model: str = "", write_session: bool = True,
        extra_fields: dict | None = None,
    ) -> dict | None:
        revision = item.get("_edit_revision", 0)
        src_s = str(item.get("path") or "")
        if not src_s:
            return None
        src = Path(src_s)
        entry_id = str(item.get("library_id") or lib_store.make_entry_id(src))
        item["library_id"] = entry_id

        st = item.get("stats") or {}
        out_path = str(item.get("save_target") or st.get("fixed_path") or "")
        if out_path and self._is_app_service_path(out_path):
            out_path = ""  # рабочая копия черновика — не итоговый файл книги
        file_saved = bool(out_path and Path(out_path).is_file())
        unsaved = bool(item.get("_unsaved"))
        finalized = self._item_finalized(item, file_saved=file_saved, entry_id=entry_id)
        saved_current = bool(finalized and file_saved and not unsaved)
        bak_path = str(item.get("backup_path") or st.get("backup_path") or "")
        book_dir = str(item.get("book_dir") or st.get("book_dir") or (Path(out_path).parent if out_path else ""))
        edits_list = item.get("edits") or []
        counts = self._get_decision_counts(item)
        accepted_cnt = counts["accepted"]
        pending_cnt = counts["pending"]
        rejected_cnt = counts["rejected"]

        size_bytes = int(item.get("size_bytes") or 0)
        if out_path and Path(out_path).is_file():
            try:
                size_bytes = int(Path(out_path).stat().st_size)
            except OSError:
                pass

        item_pct = self._unified_item_pct(item)
        status = str(item.get("status") or "done")
        if status != "done" and bc.get_proofread_checkpoint_pct(src) is not None:
            status = "stopped"

        title = str(item.get("book_title") or st.get("book_title") or "").strip() or src.stem
        author = str(item.get("book_author") or st.get("book_author") or "").strip()
        # Повторное сохранение (в т.ч. после нового прогона) не должно откатывать исправление названия
        prev_entry = None
        try:
            prev_entry = self._library.get_entry(entry_id)
            prev_fix = (prev_entry or {}).get("metadata_fix")
            if isinstance(prev_fix, dict) and prev_fix.get("state") == mfix.STATE_APPLIED:
                orig = prev_fix.get("original") or {}
                applied = prev_fix.get("applied") or {}
                if title == str(orig.get("title") or "") or title == src.stem:
                    title = str(applied.get("title") or title)
                if not author or author == str(orig.get("author") or ""):
                    author = str(applied.get("author") or author)
        except Exception:
            pass
        totals_clean = {
            k: int(st.get(k, 0) or 0)
            for k in (
                "paragraphs_fixed",
                "headings_found",
                "ocr_merged",
                "broken_links_removed",
                "metadata_restored",
                "typography_fixed",
                "text_corrected",
            )
        }
        summary = self._build_book_stats_summary(item) or {}
        # Синхронизация черновика не меняет принадлежность прежнего результата.
        eff_save_mode = "library"
        if prev_entry and out_path and Path(prev_entry.get("output_path") or "") == Path(out_path):
            eff_save_mode = prev_entry.get("save_mode") or "library"
        eff_model = model or str(summary.get("model") or st.get("ai_model_used") or item.get("model") or "")
        entry = {
            **_language_fields(item),
            "id": entry_id,
            "source_path": src_s,
            "output_path": out_path,
            "book_dir": book_dir,
            "backup_path": bak_path,
            "title": title,
            "author": author,
            "ext": str(item.get("ext") or "FB2"),
            "out_format": fmt_registry.normalize_output_format(
                item.get("out_format") or st.get("out_format"),
                default=fmt_registry.format_from_output_path(out_path),
            ),
            "work_path": str(item.get("work_path") or st.get("work_path") or ""),
            # Нативный EPUB → EPUB: режим и SHA-256 исходного архива (по ним находят основу при сохранении).
            "pipeline_mode": fmt_registry.normalize_pipeline_mode(
                item.get("pipeline_mode") or st.get("pipeline_mode")
            ),
            "native_sha256": str(item.get("native_sha256") or st.get("native_sha256") or ""),
            "native_overwrite_sha256": str(item.get("native_overwrite_sha256") or ""),
            "size_bytes": size_bytes,
            "cover_url": str(item.get("cover_url") or ""),
            "file_saved": file_saved,
            # Жизненный цикл: «черновик» (обработана, итоговый файл не записан или устарел) →
            # «финализирована» (файл записан по «Сохранить книгу» / «Сохранить все готовые»).
            "finalized": finalized,
            "unsaved": unsaved,
            "saved_current": saved_current,
            "status": status if status in ("done", "stopped", "error") else "done",
            "checkpoint_pct": item_pct,
            "item_pct": item_pct,
            "progress_pct": item_pct,
            "save_mode": eff_save_mode,
            "model": eff_model,
            "used_ai": bool(summary.get("used_ai") or st.get("used_ai") or item.get("used_ai")),
            "provider_id": str(summary.get("provider_id") or ""),
            "provider_label": str(summary.get("provider_label") or ""),
            "proofread_mode": str(summary.get("proofread_mode") or ""),
            "fast_no_think": bool(summary.get("fast_no_think", True)),
            "elapsed_sec": round(float(summary.get("elapsed_sec") or 0.0), 1),
            "finished_at": float(summary.get("finished_at") or time.time()),
            "ai_usage": summary.get("ai_usage") or st.get("ai_usage") or item.get("ai_usage"),
            "excluded_auto_terms": list(item.get("excluded_auto_terms") or []),
            "completed_stages": list(item.get("completed_stages") or []),
            "stage_states": dict(item.get("stage_states") or {}),
            "enabled_stages": list(item.get("enabled_stages") or []),
            "edits_total": len(edits_list),
            "accepted_count": accepted_cnt,
            "pending_review_count": pending_cnt,
            "rejected_count": rejected_cnt,
            "totals": totals_clean,
            "updated_at": time.time(),
        }
        # Синхронизация редактора сама не пишет итоговый файл. Даже при новом размере
        # на диске сохраняем последний подтверждённый хеш для проверки конфликта.
        # При записи самой книги extra_fields ниже передаёт новый хеш.
        if (prev_entry and prev_entry.get("output_sha256") and out_path
                and Path(prev_entry.get("output_path") or "") == Path(out_path)):
            entry.update({k: prev_entry[k] for k in lib_store.OUTPUT_FINGERPRINT_FIELDS if k in prev_entry})
        if item.get("work_id") and not (prev_entry or {}).get("work_id"):
            entry["work_id"] = item["work_id"]
        # При первом сохранении берём серию из текущего XML, а не из имени файла или
        # исходного EPUB. При повторном upsert сохраняет уже отредактированные поля.
        if not prev_entry or ("series" not in prev_entry and "series_no" not in prev_entry):
            root = self._editor_root(item)
            if root is not None:
                entry["series"], entry["series_no"] = self._series_from_xml(root)
            elif "book_series" in item:
                entry.update(series=item["book_series"], series_no=item.get("book_series_no"))
        if extra_fields:
            # Диалог метаданных: поля записи (название, автор, серия, исправление) одной записью индекса
            entry.update(extra_fields)
        session_payload = None
        if write_session:
            session_payload = {
                "edits": edits_list,
                "baseline_editor_xml": str(item.get("baseline_editor_xml") or ""),
                "editor_xml": str(item.get("editor_xml") or ""),
                "stats": {
                    k: v for k, v in st.items()
                    if k not in ("original_xml", "result_xml", "preview_lines")
                },
                "language_profile": item.get("language_profile"),
                "book_proper_nouns": list(item.get("book_proper_nouns") or []),
                "excluded_auto_terms": list(item.get("excluded_auto_terms") or []),
                "completed_stages": list(item.get("completed_stages") or []),
                "stage_states": dict(item.get("stage_states") or {}),
                "enabled_stages": list(item.get("enabled_stages") or []),
                "log_entries": list(item.get("log_entries") or [])[-200:],
            }
        try:
            result = self._library.upsert_entry(entry, session_payload=session_payload)
        except Exception as exc:
            if write_session:
                item["_session_error"] = True
            msg = diag.mask_secrets(str(exc))
            _log.warning("Не удалось сохранить книгу в библиотеку (%s): %s", entry_id, msg)
            self._push_event({
                "type": "library_error",
                "item_id": str(item.get("id") or ""),
                "entry_id": entry_id,
                "code": "library_save_failed",
                "message": msg_catalog.describe("library_save_failed", lang=self._lang())["message"],
                "hint": msg_catalog.describe("library_save_failed", lang=self._lang())["hint"],
                "detail": msg,
                "error": msg_catalog.describe("library_save_failed", lang=self._lang())["message"],
            })
            return None
        # Явное сохранение или новая обработка снова связывает книгу с полкой.
        item.pop("_library_detached", None)
        item.pop("_detached_id", None)
        if write_session:
            item["_session_revision"] = revision
            item.pop("_session_error", None)
            with _PENDING_SESSION_LOCK:
                _PENDING_SESSION_FLUSH.pop(entry_id, None)
        self._maybe_auto_merge_authors()
        return result

    def _sync_library_if_tracked(self, item: dict, *, write_session: bool = True, return_library: bool = True) -> list[dict] | None:
        # Удаление и отложенная запись не могут обогнать друг друга. Отмена таймера
        # сама по себе не останавливает уже начавшуюся материализацию XML.
        with self._book_save_lock:
            if item.get("_library_detached"):
                return None
            if not (item.get("library_id") or item.get("status") in ("done", "stopped")):
                return None
            self._save_item_to_library(item, write_session=write_session)
            if not return_library:
                return None
            return self._list_library(reuse_checkpoints=not write_session)

    def _sync_library_index_if_tracked(self, item: dict) -> list[dict] | None:
        """Синхронно обновляет только запись индекса (счётчики), без gzip-записи сессии."""
        res = self._sync_library_if_tracked(item, write_session=False)
        if res is not None:
            eid = str(item.get("library_id") or "")
            if eid:
                with _PENDING_SESSION_LOCK:
                    _PENDING_SESSION_FLUSH[eid] = item
        return res

    def _flush_pending_session(self, entry_id: str) -> None:
        """Сбрасывает отложенную gzip-сессию книги перед чтением с диска."""
        eid = str(entry_id or "")
        if not eid:
            return
        with _PENDING_SESSION_LOCK:
            item = _PENDING_SESSION_FLUSH.pop(eid, None)
        if item is None:
            return
        try:
            self._materialize_pending_xml_decisions(item)
            self._sync_library_if_tracked(item)
        except Exception:
            pass

    @staticmethod
    def _session_outdated(item: dict) -> bool:
        return bool(item.get("_session_error") or (
            item.get("library_id") and item.get("_edit_revision", 0) != item.get("_session_revision", 0)
        ))

    @staticmethod
    def _mark_unsaved(item: dict) -> None:
        # Новая правка после удаления с полки снова нуждается в автосохранении.
        item.pop("_library_detached", None)
        item["_unsaved"] = True
        item["_edit_revision"] = item.get("_edit_revision", 0) + 1
