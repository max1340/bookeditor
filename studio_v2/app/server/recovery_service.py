from __future__ import annotations

import contextlib
import threading

from app.core import i18n, recovery as rec
from app.core.formats._staging import watch_replacements


class RecoveryService:
    RECOVERY_GATE_TIMEOUT_SEC = 30.0

    def _start_recovery(self) -> None:
        """Разбор журнала намерений в фоне; интерфейс открывается сразу, чтение полки не блокируется."""
        if not self._recovery_runner.has_pending():
            self._recovery_ready.set()
            return

        def _run() -> None:
            self._recovery_thread_ident = threading.get_ident()
            try:
                self._recovery_runner.run()
            finally:
                self._recovery_ready.set()

        threading.Thread(target=_run, name="recovery", daemon=True).start()

    def wait_recovery(self, timeout: float | None = None) -> bool:
        return self._recovery_ready.wait(timeout)

    def _recovery_gate(self) -> dict | None:
        """None — записывать можно. Иначе понятная ошибка «идёт проверка после сбоя» (таймаут 30 с)."""
        if self._recovery_ready.is_set() or threading.get_ident() == self._recovery_thread_ident:
            return None
        if self._recovery_ready.wait(self.RECOVERY_GATE_TIMEOUT_SEC):
            return None
        return {"ok": False, "code": "recovery_busy", "message": i18n.tr("recovery.busy", self._lang())}

    def _begin_relocate_intent(self, entry_id: str, plan: dict) -> None:
        """План переноса папки записывается до первого переименования (``relocate_book_dir(on_plan=…)``)."""
        self._close_reloc_intent()
        # Файлы, которые другое намерение этой книги уже записало в переносимой папке, после переноса
        # лежат по новому пути: запоминаем соответствие, чтобы восстановление нашло их и там, и там.
        for other in list(self._live_intents.values()):
            if other.entry_id == str(entry_id or "") and other.op != "relocate":
                other.append_arg("relocated", {"old": plan.get("old"), "new": plan.get("new")})
        self._reloc_intent = self._begin_intent(
            "relocate", entry_id, moves=plan.get("moves") or (),
            args={k: plan.get(k) for k in ("old", "new", "case_only", "shared", "tmp")},
        )

    def _begin_intent(self, op: str, entry_id: str, *, targets=(), args: dict | None = None,
                      moves=()) -> rec.Intent:
        """Записывает намерение ДО первого необратимого шага. ``OSError`` — шаг начинать нельзя.

        Прежние живые намерения той же операции над той же книгой завершены в этом процессе
        (повтор после сбоя) и заменяются новым, иначе позднее восстановление принимало бы
        новый файл за чужое изменение."""
        eid = str(entry_id or "")
        for oid, old in list(self._live_intents.items()):
            if old.op == op and old.entry_id == eid:
                self._finish_intent(old)
        intent = self._recovery.begin(
            op, eid, args={**(args or {}), "targets": [[str(p), r] for p, r in targets]}, moves=moves,
        )
        self._live_intents[intent.op_id] = intent
        return intent

    @contextlib.contextmanager
    def _watch_intent(self, intent: rec.Intent, targets=()):
        """Пока открыт блок, каждая замена файла в этом потоке записывается в намерение до замены."""
        roles = {rec.norm_path(p): r for p, r in targets}

        def observer(dst, before, after, size):
            intent.record_file(dst, before, after, size, roles.get(rec.norm_path(dst), "aux"))

        with watch_replacements(observer):
            yield intent

    def _finish_intent(self, intent: rec.Intent | None) -> None:
        if intent is None:
            return
        intent.done()
        self._live_intents.pop(intent.op_id, None)

    def _abandon_intent_if_untouched(self, intent: rec.Intent) -> None:
        """После исключения: если ни один файл ещё не заменён, намерению нечего восстанавливать."""
        if not any(str(f.get("role")) in rec.CRITICAL_ROLES for f in intent.files):
            self._finish_intent(intent)

    @contextlib.contextmanager
    def _intent(self, op: str, entry_id: str, *, targets=(), args: dict | None = None):
        """Намерение на весь блок: закрывается при нормальном выходе, остаётся при исключении (если
        что-то уже заменено)."""
        intent = self._begin_intent(op, entry_id, targets=targets, args=args)
        try:
            with self._watch_intent(intent, targets):
                yield intent
        except BaseException:
            self._abandon_intent_if_untouched(intent)
            raise
        self._finish_intent(intent)

    def _close_reloc_intent(self) -> None:
        intent, self._reloc_intent = self._reloc_intent, None
        self._finish_intent(intent)

    def _quiesce_writes(self, timeout: float | None = 30.0) -> bool:
        """Перед закрытием и установкой обновления: отложенные записи сброшены, активная запись завершена."""
        if not self.flush_background_writes(timeout=None):
            return False
        if not self._book_save_lock.acquire(timeout=-1 if timeout is None else max(0.0, float(timeout))):
            return False
        self._book_save_lock.release()
        return True

    def close_recovery(self) -> None:
        self._recovery.release()

    def recovery_status(self) -> dict:
        conflicts = self._recovery_runner.conflicts() if self._recovery_ready.is_set() else []
        return {"ok": True, "ready": self._recovery_ready.is_set(), "running": self._recovery_runner.running,
                "report": dict(self._recovery_runner.report), "conflicts": len(conflicts)}

    def recovery_conflicts(self) -> dict:
        return {"ok": True, "conflicts": self._recovery_runner.conflicts()}

    def recovery_resolve(self, op_id: str, choice: str) -> dict:
        with self._book_save_lock:
            res = self._recovery_runner.resolve(str(op_id or ""), str(choice or ""), self._lang())
        if res.get("ok"):
            res["library"] = self._list_library()
            res["conflicts"] = self._recovery_runner.conflicts()
        return res
