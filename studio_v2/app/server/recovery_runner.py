# -*- coding: utf-8 -*-
"""Исполнитель вердиктов восстановления (этап 18 плана 2.16, DESIGN-2.16 §5–6).

Ядро (``app.core.recovery``) только классифицирует намерения; здесь вердикт выполняется:
индекс согласуется с файлами, незавершённые переносы довершаются, временные ``.part`` убираются.
Правила: файл на диске главнее индекса; повтор безопасен (каждый шаг сначала проверяет итог);
чужое изменение файла — конфликт с сохранёнными вариантами и явным выбором пользователя.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path

from app.core import diskspace, durable, i18n
from app.core import library as lib_store
from app.core import recovery as rec
from app.core.diagnostics import LOGGER_NAME, mask_secrets
from app.core.formats import registry as fmt_registry

_log = logging.getLogger(LOGGER_NAME)

PART_MAX_AGE_SEC = 24 * 3600
CHOICES = ("keep_disk", "use_saved")


class RecoveryRunner:
    """Работает поверх ``StudioService`` (``WebBridge``): ему принадлежат индекс, блокировки и паспорт."""

    def __init__(self, service):
        self.svc = service
        self.journal: rec.RecoveryJournal = service._recovery
        self.report: dict = self._empty_report()
        self.running = False

    @staticmethod
    def _empty_report() -> dict:
        return {"recovered": 0, "rolled_back": 0, "deferred": 0, "conflicts": 0, "closed": 0, "errors": 0,
                "other_instance": False, "parts_removed": 0}

    @property
    def _lib(self) -> lib_store.LibraryStore:
        return self.svc._library

    def probe(self) -> rec.DiskProbe:
        return rec.DiskProbe(self._lib)

    # ------------------------------------------------------------------ запуск при старте

    def has_pending(self) -> bool:
        try:
            return any(n.startswith("op-") and n.endswith(".json") for n in os.listdir(self.journal.dir))
        except OSError:
            return False

    def run(self) -> dict:
        """Порядок: блокировка → индекс → служебные ``.part`` → намерения от старых к новым → отчёт."""
        self.running = True
        report = self.report = self._empty_report()
        try:
            if not self.journal.acquire():
                report["other_instance"] = True  # работает другой экземпляр: журнал только читаем
                return report
            try:
                try:
                    idx = self._lib.recover_index()
                    if idx.get("source") not in ("intact", "absent"):
                        report["recovered"] += 1
                except Exception as exc:
                    _log.warning("Восстановление индекса не удалось: %s", type(exc).__name__)
                    report["errors"] += 1
                report["parts_removed"] += self.cleanup_service_parts()
                intents = self.journal.pending()
                # переносы папок — первыми (индекс получает новые пути), пакетное слияние — после паспортов
                # отдельных книг; дочерние намерения раньше родителя
                order = {"relocate": 0, "author_merge": 2}
                intents.sort(key=lambda i: (order.get(i.op, 1), 0 if i.doc.get("parent") else 1, i.path.name))
                for intent in intents:
                    self.settle(intent, report)
            finally:
                self.journal.release()
        except Exception as exc:  # восстановление не должно мешать запуску приложения
            _log.warning("Восстановление после сбоя прервано: %s", type(exc).__name__)
            report["errors"] += 1
        finally:
            self.running = False
            if any(report[k] for k in ("recovered", "rolled_back", "deferred", "conflicts", "errors", "closed")):
                _log.info("Восстановление после сбоя: %s", {k: v for k, v in report.items() if v})
        return report

    def cleanup_service_parts(self) -> int:
        """``.studio-*.part`` старше суток в служебных папках приложения (папки пользователя не сканируются)."""
        removed = 0
        cutoff = time.time() - PART_MAX_AGE_SEC
        data = Path(self._lib.data_dir)
        for sub in ("work", "baselines", "sessions", "recovery"):
            d = data / sub
            try:
                names = os.listdir(d)
            except OSError:
                continue
            for name in names:
                if not (name.startswith(".studio-") and name.endswith(".part")):
                    continue
                p = d / name
                try:
                    if p.is_file() and p.stat().st_mtime < cutoff:
                        p.unlink()
                        removed += 1
                except OSError:
                    pass
        return removed

    # ------------------------------------------------------------------ вердикты

    def settle(self, intent: rec.Intent, report: dict | None = None) -> rec.Verdict:
        report = report if report is not None else self.report
        verdict = rec.classify(intent, self.probe())
        try:
            if verdict.kind == rec.V_DONE:
                intent.done()
                report["closed"] += 1
            elif verdict.kind == rec.V_DEFER:
                report["deferred"] += 1
            elif verdict.kind == rec.V_CONFLICT:
                self.to_conflict(intent, verdict)
                report["conflicts"] += 1
            elif verdict.kind == rec.V_ROLL_BACK:
                self.roll_back(intent)
                intent.done()
                report["rolled_back"] += 1
            elif verdict.kind == rec.V_ROLL_FORWARD:
                intent.bump_attempt()
                durable.crash_point("recovery.mid_action")
                if self.roll_forward(intent):
                    intent.done()
                    report["recovered"] += 1
                else:
                    report["deferred"] += 1
        except Exception as exc:
            _log.warning("Намерение %s (%s) не исполнено: %s", intent.op_id, intent.op,
                         mask_secrets(f"{type(exc).__name__}: {exc}")[:200])
            report["errors"] += 1
        return verdict

    # -- откат

    def roll_back(self, intent: rec.Intent) -> None:
        """Убирает незавершённые временные файлы этой операции; готовые файлы и исходники не трогает."""
        since = float(intent.doc.get("created_at") or 0) / 1000.0 - 5.0
        dirs: set[Path] = set()
        for p in intent.file_paths():
            dirs.add(Path(p).parent)
        for pair in (intent.args.get("targets") or []):
            if pair:
                dirs.add(Path(str(pair[0])).parent)
        for d in dirs:
            self._discard_parts(d, since)
        if intent.op == "add_format":
            self._roll_back_add_format(intent)

    @staticmethod
    def _discard_parts(directory: Path, since: float) -> None:
        try:
            names = os.listdir(directory)
        except OSError:
            return
        for name in names:
            if not (name.startswith(".studio-") and name.endswith(".part")):
                continue
            p = directory / name
            try:
                if p.is_file() and p.stat().st_mtime >= since:
                    p.unlink()
            except OSError:
                pass

    def _roll_back_add_format(self, intent: rec.Intent) -> None:
        new_id = str(intent.args.get("new_id") or "")
        if not new_id or self._lib.get_entry(new_id) is not None:
            return
        self._lib._remove_work_copy(new_id)  # только служебные work/<новый id>.fb2 и .draft.fb2
        book_dir = str(intent.args.get("book_dir") or "")
        if book_dir:
            try:
                Path(book_dir).rmdir()  # только пустая папка книги
            except OSError:
                pass

    # -- накат

    def roll_forward(self, intent: rec.Intent) -> bool:
        """True — намерение исполнено и его можно закрыть; False — отложено."""
        op = intent.op
        if op in ("finalize", "convert"):
            return self._forward_patch(intent)
        if op == "passport":
            return self._forward_passport(intent)
        if op == "relocate":
            return self._forward_relocate(intent)
        if op == "author_merge":
            return self._forward_merge(intent)
        if op == "add_format":
            return self._forward_add_format(intent)
        return True  # version_output / batch_finalize: файл уже опубликован, действий нет

    def _file(self, intent: rec.Intent, role: str) -> dict | None:
        return next((f for f in intent.files if str(f.get("role")) == role), None)

    def _promote_draft(self, intent: rec.Intent) -> None:
        """N2: нативный EPUB заменён, а черновик ещё не стал рабочей копией — переносим его."""
        a = intent.args
        work = str(a.get("work_path") or "")
        draft_f = self._file(intent, "draft")
        if not (a.get("native") and work and draft_f):
            return
        draft = Path(str(draft_f["path"]))
        if draft.is_file() and durable.sha256_file(draft) == str(draft_f.get("after_sha") or "-"):
            os.replace(draft, work)

    def _forward_patch(self, intent: rec.Intent) -> bool:
        eid = intent.entry_id
        entry = self._lib.get_entry(eid)
        self._promote_draft(intent)
        if entry is None:
            _log.warning("Запись %s не найдена: файл оставлен как есть (будет виден в проверке целостности)", eid)
            return True
        patch = dict(intent.args.get("patch") or {})
        out_f = self._file(intent, "output")
        out_path = str(intent.args.get("output_path") or (out_f or {}).get("path") or "")
        probe = self.probe()
        out_new = bool(out_f and out_f.get("after_sha") and probe.sha256(out_f["path"]) == out_f["after_sha"])
        if not out_new and intent.args.get("derive_output"):
            if not self._rebuild_output_from_work(intent):
                # собрать готовый файл заново не вышло: рабочая копия цела, книга остаётся «Не сохранено»
                self._lib.patch_entry(eid, {"unsaved": True})
                return True
            out_new = True
        if out_new and out_path:
            sha = probe.sha256(out_path)
            patch.update(output_sha256=sha, output_size=int(probe.size(out_path)), size_bytes=int(probe.size(out_path)))
        elif not out_new:
            patch = {"unsaved": True}
        if intent.op == "convert" and out_new and not intent.args.get("work_path"):
            self._lib._remove_work_copy(eid)
        self._lib.patch_entry(eid, patch)
        return True

    def _rebuild_output_from_work(self, intent: rec.Intent) -> bool:
        """Готовый EPUB/AZW3 собирается заново из рабочего FB2 (детерминированно). Не вышло — ничего не меняется."""
        a = intent.args
        out_path, work_path = str(a.get("output_path") or ""), str(a.get("work_path") or "")
        out_f, work_f = self._file(intent, "output"), self._file(intent, "work")
        if not (a.get("derive_output") and out_path and work_path and work_f):
            return False
        probe = self.probe()
        work_new = probe.sha256(work_f["path"]) == str(work_f.get("after_sha") or "-")
        out_new = bool(out_f and probe.sha256(out_f["path"]) == str(out_f.get("after_sha") or "-"))
        if not work_new or out_new:
            return False
        from app.core.formats import output as fmt_output

        fmt = fmt_registry.normalize_output_format(a.get("out_format"),
                                                   default=fmt_registry.format_from_output_path(out_path))
        entry = self._lib.get_entry(intent.entry_id) or {}
        return bool(fmt_output.convert_file(work_path, out_path, fmt,
                                            fallback_title=str(entry.get("title") or "")).ok)

    def _forward_passport(self, intent: rec.Intent) -> bool:
        eid = intent.entry_id
        entry = self._lib.get_entry(eid)
        if entry is None:
            return True
        prop = dict(intent.args.get("prop") or {})
        parts = prop.get("author_parts")
        if isinstance(parts, list):
            prop["author_parts"] = tuple(parts)
        # Старые намерения могли указывать на исходник или файл рядом с ним.
        if (entry.get("output_path") == intent.args.get("output_path")
                and not lib_store.protected_output(entry)):
            self._rebuild_output_from_work(intent)
        with self.svc._book_save_lock:
            res = self.svc._apply_book_metadata_locked(
                eid, prop, verified=bool(intent.args.get("verified", True)),
                book_saved=bool(intent.args.get("book_saved")),
            )
        if res.get("code") == "processing":
            return False
        # Если метаданные уже лежали в файле (после passport.after_file), _apply_book_metadata_locked
        # видит changed=False и не обновляет output_sha256/output_size в индексе — дописываем по факту.
        out_f = self._file(intent, "output")
        after_sha = str((out_f or {}).get("after_sha") or "")
        cur_entry = self._lib.get_entry(eid)
        if res.get("ok") and cur_entry is not None and after_sha:
            cur_out = str(cur_entry.get("output_path") or "")
            if cur_out and durable.sha256_file(cur_out) == after_sha:
                cur_size = int(Path(cur_out).stat().st_size)
                if cur_entry.get("output_sha256") != after_sha or int(cur_entry.get("output_size") or 0) != cur_size:
                    self._lib.patch_entry(eid, {"output_sha256": after_sha, "output_size": cur_size, "size_bytes": cur_size})
        return True

    def _forward_relocate(self, intent: rec.Intent) -> bool:
        args = intent.args
        eid = intent.entry_id
        old_dir, new_dir = str(args.get("old") or ""), str(args.get("new") or "")
        if args.get("case_only"):
            tmp = str(args.get("tmp") or "")
            if tmp and os.path.exists(tmp) and not os.path.exists(new_dir) and not _same_path(tmp, new_dir):
                os.rename(tmp, new_dir)
        else:
            for m in intent.moves:
                src, dst = str(m["src"]), str(m["dst"])
                if os.path.exists(src) and not os.path.exists(dst):
                    Path(dst).parent.mkdir(parents=True, exist_ok=True)
                    os.rename(src, dst)
        entry = self._lib.get_entry(eid)
        if entry is None or not old_dir or not new_dir:
            return True
        patch = {}
        for key in ("output_path", "backup_path", "book_dir"):
            cur = str(entry.get(key) or "")
            if not cur:
                continue
            mapped = _map_prefix(cur, old_dir, new_dir)
            if mapped != cur:
                if os.path.exists(mapped) or key == "book_dir":
                    patch[key] = mapped
                elif key == "output_path":
                    # имя готового файла могло быть переименовано под новую папку
                    fmt = fmt_registry.normalize_output_format(
                        entry.get("out_format"), default=fmt_registry.format_from_output_path(cur))
                    alt = Path(new_dir) / fmt_registry.result_name(Path(new_dir).name, fmt)
                    if alt.is_file():
                        patch[key] = str(alt)
        if patch:
            sess = self._lib.load_session(eid)
            self._lib.patch_entry(eid, patch, session_payload=self.svc._sync_session_paths(sess, patch))
        return True

    def _forward_merge(self, intent: rec.Intent) -> bool:
        a = intent.args
        res = self.svc.merge_authors(list(a.get("sources") or []), str(a.get("into") or ""),
                                     mark_verified=bool(a.get("mark_verified", True)), _resume=intent)
        # «Эти авторы уже объединены» — тоже конец: нечего довершать
        return bool(res.get("ok")) or not res.get("failed")

    def _forward_add_format(self, intent: rec.Intent) -> bool:
        a = intent.args
        new_id = str(a.get("new_id") or "")
        entry = a.get("entry")
        out_f = self._file(intent, "output")
        if not new_id or not isinstance(entry, dict) or out_f is None:
            return True
        if self._lib.get_entry(new_id) is not None:
            return True
        path = Path(out_f["path"])
        entry = dict(entry)
        entry.update(id=new_id, output_path=str(path), source_path=str(path),
                     output_sha256=str(out_f.get("after_sha") or ""), output_size=int(out_f.get("size") or 0))
        try:
            entry["size_bytes"] = int(path.stat().st_size)
        except OSError:
            pass
        self._lib.upsert_entry(entry)
        return True

    # ------------------------------------------------------------------ конфликты

    def to_conflict(self, intent: rec.Intent, verdict: rec.Verdict) -> None:
        """Ничего не удаляется и не выбирается за пользователя: варианты копируются, ждём явного выбора."""
        if intent.state == rec.STATE_CONFLICT and intent.doc.get("conflict", {}).get("variants") is not None:
            return
        variants = []
        vdir = self.journal.variants_dir(intent.op_id)
        for f in intent.files:
            if str(f.get("role")) not in rec.CRITICAL_ROLES:
                continue
            p = Path(str(f.get("path") or ""))
            try:
                if not p.is_file():
                    continue
                size = p.stat().st_size
                if (diskspace.free_bytes(vdir if vdir.exists() else vdir.parent.parent) or 0) < size * 1.1 + 16 * 1024 * 1024:
                    continue  # нет подтверждённого места (этап 16): вариант не копируем
                sha = durable.sha256_file(p)
                dst = vdir / f"{f.get('role')}.{sha[:8]}{p.suffix}"
                if not dst.is_file():
                    durable.copy_verified(p, dst, sha)
                variants.append({"role": f.get("role"), "source": str(p), "variant": str(dst), "sha256": sha})
            except OSError as exc:
                _log.warning("Вариант не сохранён (%s): %s", intent.op_id, type(exc).__name__)
        intent.mark_conflict(reason=verdict.reason, detail=verdict.detail, variants=variants)

    def conflicts(self) -> list[dict]:
        out = []
        for intent in self.journal.pending():
            if intent.state != rec.STATE_CONFLICT:
                continue
            entry = None
            try:
                entry = self._lib.get_entry(intent.entry_id) if intent.entry_id else None
            except Exception:
                entry = None
            c = intent.doc.get("conflict") or {}
            out.append({
                "op_id": intent.op_id, "op": intent.op, "entry_id": intent.entry_id,
                "title": str((entry or {}).get("title") or ""), "author": str((entry or {}).get("author") or ""),
                "reason": str(c.get("reason") or ""), "paths": intent.file_paths(),
                "variants": [v.get("variant") for v in c.get("variants") or []],
                "created_at": int(intent.doc.get("created_at") or 0),
            })
        return out

    def resolve(self, op_id: str, choice: str, lang: str = "ru") -> dict:
        """Явный выбор пользователя. Повтор с тем же выбором идемпотентен (намерение уже закрыто)."""
        if choice not in CHOICES:
            return {"ok": False, "code": "bad_choice", "message": i18n.tr("recovery.bad_choice", lang)}
        intent = next((i for i in self.journal.pending() if i.op_id == str(op_id)), None)
        if intent is None:
            return {"ok": True, "already": True}
        if intent.state != rec.STATE_CONFLICT:
            return {"ok": False, "code": "not_conflict", "message": i18n.tr("recovery.not_conflict", lang)}
        eid = intent.entry_id
        entry = self._lib.get_entry(eid) if eid else None
        keep_variants = False
        if entry is not None and intent.op in ("finalize", "passport", "convert"):
            patch: dict = {"unsaved": True}  # наши правки остаются в сессии/черновике и ждут сохранения
            if choice == "keep_disk":
                out_f = self._file(intent, "output")
                path = str((out_f or {}).get("path") or entry.get("output_path") or "")
                if path and Path(path).is_file():
                    patch.update(output_sha256=durable.sha256_file(path), output_size=int(Path(path).stat().st_size),
                                 file_saved=True)
            else:
                keep_variants = True  # следующее «Сохранить» заменит файл: прежний остаётся в recovery/variants
            self._lib.patch_entry(eid, patch)
        intent.done()
        if not keep_variants:
            shutil.rmtree(self.journal.variants_dir(intent.op_id), ignore_errors=True)
        return {"ok": True, "choice": choice, "kept_variants": keep_variants}


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _map_prefix(path: str, old: str, new: str) -> str:
    p = os.path.normcase(os.path.abspath(path))
    o = os.path.normcase(os.path.abspath(old))
    if p == o:
        return new
    if p.startswith(o + os.sep):
        return str(Path(new) / os.path.relpath(os.path.abspath(path), os.path.abspath(old)))
    return path
