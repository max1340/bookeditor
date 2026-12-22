# -*- coding: utf-8 -*-
"""Мост между экранами на Kotlin и движком Studio.

Kotlin вызывает ``call(method, path, body)`` с теми же маршрутами ``/api/*``, что и настольный
интерфейс, но без HTTP-сервера: запрос идёт прямо в ``routes.dispatch``. События движка
забираются через ``wait_events``.

Здесь же правила телефона: только облачный ИИ, ключи ИИ в защищённом хранилище Android и список
импортированных, но ещё не обработанных книг. Очередь движка живёт в памяти, а Android может закрыть
приложение в любой момент.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

CLOUD_PROVIDERS = ("openrouter", "google", "custom")
DEFAULT_PROVIDER = "openrouter"

# Настольные действия: Проводник, диалоги Windows и обновление через установщик.
_DESKTOP_ONLY = re.compile(
    r"^/api/(updates/|logs/open|clipboard/|books/pick-|library/(pick-|open-root)|"
    r"library/[^/]+/open-(folder|file)|items/[^/]+/open-(folder|file)|library/integrity/reveal)"
)
# События, которые нужны экранам телефона. Остальные (каждая правка, порция, журнал) не передаём.
_EVENTS = frozenset({
    "import_done", "queue_dropped", "queue_updated", "queue_item_meta", "library_error",
    "run_start", "file_start", "file_done", "run_done", "progress", "native_notify", "native_open_file",
})
# Тяжёлые поля событий: очередь и полку Kotlin перечитывает сам.
_HEAVY = ("library", "preview", "queue", "item")
# Остановленная книга уже записана в библиотеку, но продолжить её можно только из очереди.
_UNFINISHED = ("stopped", "paused", "running", "pending")
# Правки книги для экранов телефона: у движка полный список приходит вместе с текстом всей книги.
_BOOK_EDITS = re.compile(r"^/api/mobile/books/([^/]+)/(edits|decide|save|close|again)$")
# Черновик и отчёт лежат внутри приложения: на телефоне их не открыть, поэтому про них не пишем.
_DRAFT_NOTE = re.compile(r"\s*(Черновик и отчёт|A draft and report).*", re.S)
_MARK = re.compile(r"(<mark[^>]*>.*?</mark>)", re.S)
_TAG = re.compile(r"<[^>]+>")
_CONTEXT = 220
_REMOVE_ITEM = re.compile(r"^/api/items/([^/]+)/remove$")

_lock = threading.RLock()
_service = None
_inbox: "Inbox | None" = None


class AndroidBridge:
    """Замена NativeBridge: вместо вызовов Windows кладёт событие, его показывает Kotlin."""

    window = None

    def __init__(self):
        self.foreground = True
        self.push = lambda ev: None

    def window_is_active(self) -> bool:
        return self.foreground

    def notify(self, title: str, body: str, *, sound: bool = False) -> None:
        self.push({"type": "native_notify", "title": str(title), "body": str(body), "sound": bool(sound)})

    def open_file(self, target) -> None:
        self.push({"type": "native_open_file", "path": str(target)})

    def pick_files(self, lang: str = "ru"):
        return None

    def pick_folder(self):
        return None

    def pick_library_dir(self):
        return None

    def read_clipboard_text(self) -> dict:
        return {"ok": False, "text": ""}


class Inbox:
    """Импортированные книги, которых ещё нет в библиотеке; переживает закрытие приложения."""

    def __init__(self, path: Path):
        self._path = path

    def paths(self) -> list[str]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [p for p in raw if isinstance(p, str)] if isinstance(raw, list) else []

    def save(self, paths: list[str]) -> None:
        part = self._path.with_suffix(".part")
        part.write_text(json.dumps(paths, ensure_ascii=False), encoding="utf-8")
        os.replace(part, self._path)

    def sync(self, service) -> None:
        """Запоминает книги очереди, которые ещё не обработаны до конца."""
        in_library = {
            str(e.get("source_path") or "") for e in service._library.list_entries()
            if e.get("status") not in _UNFINISHED
        }
        with service._queue_lock:
            queued = [str(it.get("path") or "") for it in service._queue]
        pending = [p for p in queued if p and p not in in_library]
        if pending != self.paths():
            self.save(pending)


def seal_keys(store, vault) -> None:
    """Ключи ИИ — в ``vault`` (Android Keystore), в settings.json они не попадают.

    Без ``vault`` ключ живёт только в памяти: записать его открытым текстом нельзя ни при каких условиях.
    """
    write = store._write
    saved = _read_keys(vault)

    def _write(data: dict) -> None:
        nonlocal saved
        providers = data.get("providers") or {}
        keys = {pid: p["api_key"] for pid, p in providers.items() if p.get("api_key")}
        if vault is not None and keys != saved:
            vault.save(json.dumps(keys))
            saved = keys
        write({**data, "api_key": "", "providers": {pid: {**p, "api_key": ""} for pid, p in providers.items()}})

    store._write = _write


def _read_keys(vault) -> dict[str, str]:
    try:
        raw = json.loads(vault.load() or "{}") if vault is not None else {}
    except ValueError:
        return {}
    return {k: v for k, v in raw.items() if k in CLOUD_PROVIDERS and isinstance(v, str) and v}


_bridge = AndroidBridge()


def link_by_copy(src, dst) -> None:
    """Замена ``os.link``: Android запрещает приложениям жёсткие ссылки.

    Движок публикует так готовые файлы под свободным именем, поэтому главное свойство сохранено:
    существующий ``dst`` не перезаписывается, вызов падает с ``FileExistsError``.
    """
    os.close(os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    part = f"{os.fspath(dst)}.link"
    try:
        shutil.copyfile(src, part)
        with open(part, "rb+") as fh:
            os.fsync(fh.fileno())
        os.replace(part, dst)
    except BaseException:
        for leftover in (part, dst):
            try:
                os.unlink(leftover)
            except OSError:
                pass
        raise


def start(files_dir: str, lang: str = "ru", vault=None) -> str:
    """Поднимает движок один раз за процесс и возвращает начальное состояние (JSON).

    ``vault`` — объект Kotlin с методами ``load()`` и ``save(text)`` для ключей ИИ.
    """
    global _service, _inbox
    with _lock:
        if _service is None:
            # До импорта app.*: пути данных движок берёт из APPDATA.
            # /data/user/0 — ссылка на /data/data: с ней движок считает свою папку чужой и не сохраняет.
            files_dir = os.path.realpath(files_dir)
            os.environ["APPDATA"] = files_dir
            if hasattr(sys, "getandroidapilevel"):
                os.link = link_by_copy
            data = Path(files_dir) / "FB2RepairStudio"
            data.mkdir(parents=True, exist_ok=True)

            from app.server.state import WebBridge

            settings = data / "settings.json"
            first_run = not settings.exists()
            service = WebBridge(config_path=settings, library_data_dir=data / "library", native_bridge=_bridge)
            _bridge.push = service._push_event

            keys = _read_keys(vault)
            seal_keys(service._store, vault)
            patch: dict = {}
            active = service._settings.get("active_provider")
            if active not in CLOUD_PROVIDERS:
                active = patch["active_provider"] = DEFAULT_PROVIDER
            patch["providers"] = {pid: {"api_key": key} for pid, key in keys.items()}
            patch["api_key"] = keys.get(active, "")
            if first_run:
                patch["use_ai"] = False  # пока ИИ не подключён, книгу можно починить и без него
            # Язык сообщений движка всегда совпадает с языком экранов.
            ui_lang = "en" if str(lang).lower().startswith("en") else "ru"
            if service._settings.get("ui_lang") != ui_lang:
                patch["ui_lang"] = ui_lang
            # По умолчанию движок пишет в «Документы»; на телефоне готовые книги лежат внутри приложения.
            # Пишем всегда: до первой записи в файл движок держит эту папку только в памяти.
            patch["library_dir"] = str(data / "library_books")
            service.save_settings(patch)

            inbox = Inbox(data / "inbox.json")
            waiting = [p for p in inbox.paths() if Path(p).is_file()]
            stopped = {
                str(e.get("source_path") or ""): str(e.get("id") or "")
                for e in service._library.list_entries() if e.get("status") in _UNFINISHED
            }
            fresh = [p for p in waiting if p not in stopped]
            if fresh:
                service.add_paths(fresh, source="restore")
            for path in waiting:
                if path in stopped:  # встаёт в очередь с сохранённым ходом вычитки
                    service.open_from_library(stopped[path])
            _service, _inbox = service, inbox
        return call("GET", "/api/state", "")


def call(method: str, path: str, body: str = "") -> str:
    """Выполняет маршрут движка. Ответ — JSON с полем ``http_status``."""
    from app.server import routes

    payload = json.loads(body) if body else {}
    refusal = _refuse(path, payload)
    if refusal is not None:
        return _dump(refusal)
    if _service is None:
        return _dump({"ok": False, "code": "not_started", "http_status": 503})
    book = _BOOK_EDITS.match(path)
    if book is not None:
        return _dump({"http_status": 200, **_BOOK_ACTIONS[book[2]](book[1], payload)})
    status, result = routes.dispatch(_service, method, path, payload)
    if path == "/api/processing/start" and result.get("reason") == "source_choices":
        # Одна книга в FB2 и EPUB: на телефоне не спрашиваем, чиним оба файла как отдельные.
        payload["options"]["source_choices"] = {g["id"]: "separate" for g in result["groups"]}
        status, result = routes.dispatch(_service, method, path, payload)
    if path == "/api/books/add-paths" or path == "/api/queue/clear" or _REMOVE_ITEM.match(path):
        _inbox.sync(_service)
    return _dump({**_for_screens(result), "http_status": status})


def wait_events(timeout: float = 20.0) -> str:
    """Ждёт события движка. Без обработки опрашивает реже, чтобы не тратить батарею."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        events = _service.poll_events() if _service is not None else []
        if events:
            if any(e.get("type") in ("file_done", "run_done") for e in events):
                _inbox.sync(_service)
            events = [_light(e) for e in events if e.get("type") in _EVENTS]
            if events:
                return _dump(events)
        left = deadline - time.monotonic()
        if left <= 0:
            return "[]"
        time.sleep(min(left, 0.08 if _service is not None and _service._running else 0.3))


def set_foreground(value: bool) -> None:
    """Виден ли интерфейс: от этого зависит, нужно ли системное уведомление о завершении."""
    _bridge.foreground = bool(value)


def flush() -> None:
    """Дописывает отложенные записи: вызывается, когда приложение уходит в фон."""
    if _service is not None:
        _service.flush_background_writes()


# -- правки книги -----------------------------------------------------------------------


def _open_edits(entry_id: str) -> tuple[dict, dict | None]:
    """Открывает книгу для проверки правок: (ответ движка, книга или None)."""
    opened = _service.open_from_library(entry_id, review_only=True, stream_only=True)
    return opened, _service._items_by_id.get(opened.get("id")) if opened.get("ok") else None


def _edits(entry_id: str, payload: dict) -> dict:
    opened, item = _open_edits(entry_id)
    if item is None:
        return opened
    with _service._edits_lock:
        return {"ok": True, "edits": [_edit_for_screen(c) for c in item.get("edits") or []]}


def _decide(entry_id: str, payload: dict) -> dict:
    """Записывает решения ``{id правки: accepted | rejected | pending}``: и новые, и возврат прежних."""
    opened, item = _open_edits(entry_id)
    if item is None:
        return opened
    wanted = dict(payload.get("decisions") or {})
    locked = {str(c.get("id")) for c in item.get("edits") or [] if _is_locked(c)}
    result = _service.restore_decisions_batch(item["id"], {k: v for k, v in wanted.items() if k not in locked})
    result.pop("library", None)
    return result


def _save_book(entry_id: str, payload: dict) -> dict:
    opened, item = _open_edits(entry_id)
    if item is None:
        return opened
    result = _service.finalize_item(item["id"], str(payload.get("pending_action") or ""))
    if opened.get("created"):
        _close_edits(entry_id, {})
    return {k: result[k] for k in ("ok", "code", "message", "pending", "finalized") if k in result}


def _close_edits(entry_id: str, payload: dict) -> dict:
    """Освобождает память: открытая на проверку книга держит весь свой текст."""
    held = [i for i in _service._items_by_id.values() if i.get("library_id") == entry_id and i.get("_detached_review")]
    if held and _service.flush_background_writes():
        for item in held:
            if not _service._session_outdated(item) and not item.get("_xml_dirty_decisions"):
                _service._items_by_id.pop(item["id"], None)
    return {"ok": True}


def _repair_again(entry_id: str, payload: dict) -> dict:
    """Ставит книгу с полки в очередь: следующий запуск начнёт её с исходного файла."""
    opened, item = _open_edits(entry_id)
    if item is None:
        return opened
    with _service._queue_lock:
        if item.pop("_detached_review", False):
            _service._queue.append(item)
    return {"ok": True, "id": item["id"]}


_BOOK_ACTIONS = {
    "edits": _edits, "decide": _decide, "save": _save_book, "close": _close_edits, "again": _repair_again,
}


def _is_locked(card: dict) -> bool:
    """Правку структуры (глава, ссылка) нельзя отменить отдельно от остальных."""
    return bool(card.get("native_skipped")) or not (card.get("revertible") and card.get("p_idx") is not None)


def _edit_for_screen(card: dict) -> dict:
    old, new = card.get("sentence_before_html") or "", card.get("sentence_after_html") or ""
    if old or new:
        parts = _merge_diff(old, new)
    else:
        from app.core.formats.fb2 import render_inline_word_diff

        parts = _join_changes(_merge_diff(
            *render_inline_word_diff(str(card.get("before") or ""), str(card.get("after") or ""))))
    skipped = card.get("native_skipped")
    kind = str(card.get("kind") or "edit")
    out = {
        "id": str(card.get("id") or ""),
        "kind": kind,
        "group": str(card.get("group_key") or "") or f"{kind}:{card.get('category') or ''}",
        "reason": str((skipped.get("reason_text") if isinstance(skipped, dict) else "")
                      or card.get("reason") or card.get("summary") or ""),
        "chapter": str(card.get("chapter") or ""),
        "decision": str(card.get("decision") or "accepted"),
        "locked": _is_locked(card),
        "parts": parts,
    }
    if out["decision"] == "pending":  # соседний текст нужен только там, где предстоит решать
        out["lead"] = _tail(str(card.get("context_before") or ""))
        out["next"] = _head(str(card.get("context_after") or ""))
    return out


def _head(text: str) -> str:
    return text if len(text) <= _CONTEXT else text[:_CONTEXT].rsplit(" ", 1)[0] + "…"


def _tail(text: str) -> str:
    return text if len(text) <= _CONTEXT else "…" + text[-_CONTEXT:].split(" ", 1)[-1]


def _merge_diff(old: str, new: str) -> list[list]:
    """Сводит разметку «Было» и «Стало» в один список: [0, общий текст], [-1, удалено], [1, добавлено]."""
    before, after = _pieces(old), _pieces(new)
    out: list[list] = []
    while before or after:
        if before and before[0][0]:
            out.append([-1, before.pop(0)[1]])
        elif after and after[0][0]:
            out.append([1, after.pop(0)[1]])
        else:
            a, b = before[0][1] if before else "", after[0][1] if after else ""
            size = min(len(a), len(b))
            if not size or a[:size] != b[:size]:  # разметка не совпала: показываем стороны целиком
                sides = ((-1, _plain(old)), (1, _plain(new)))
                return [[op, text] for op, text in sides if text]
            if out and out[-1][0] == 0:
                out[-1][1] += a[:size]
            else:
                out.append([0, a[:size]])
            for side, text in ((before, a), (after, b)):
                if len(text) > size:
                    side[0] = (False, text[size:])
                else:
                    side.pop(0)
    return out


def _join_changes(parts: list[list]) -> list[list]:
    """Соседние замены через пробел — одна замена: «Обычный абзац» → «Заголовок главы», а не вперемешку."""
    out: list[list] = []
    i = 0
    while i < len(parts):
        run = i
        while run < len(parts) and (parts[run][0] or (
                run > i and not parts[run][1].strip() and run + 1 < len(parts) and parts[run + 1][0])):
            run += 1
        if run == i:
            out.append(parts[i])
            i += 1
            continue
        for op in (-1, 1):
            text = "".join(text for kind, text in parts[i:run] if kind in (0, op)).strip()
            if text:
                out.append([op, text])
        i = run
    return out


def _pieces(markup: str) -> list[tuple[bool, str]]:
    return [(piece.startswith("<mark"), _plain(piece)) for piece in _MARK.split(markup) if piece]


def _plain(markup: str) -> str:
    return html.unescape(_TAG.sub("", markup))


def _refuse(path: str, payload) -> dict | None:
    if _DESKTOP_ONLY.match(path):
        return {"ok": False, "code": "desktop_only", "http_status": 404}
    for url in _base_urls(payload):
        if not _is_cloud_url(url):
            return {"ok": False, "code": "cloud_only", "http_status": 400, "message": _cloud_only_text()}
    if path.startswith("/api/providers/local/") or _asks_local(payload):
        return {"ok": False, "code": "cloud_only", "http_status": 400, "message": _cloud_only_text()}
    return None


def _is_cloud_url(url: str) -> bool:
    from app.core.providers import catalog

    # Ключ уходит на этот адрес, поэтому нужен HTTPS. Адрес без схемы движок сам дополнит до https.
    return not catalog.is_local_url(url) and ("://" not in url or url.lower().startswith("https://"))


def _asks_local(node) -> bool:
    if isinstance(node, dict):
        if node.get("active_provider") == "local" or node.get("provider_id") == "local":
            return True
        return any(_asks_local(v) for v in node.values())
    return False


def _base_urls(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "base_url" and isinstance(value, str) and value.strip():
                yield value.strip()
            else:
                yield from _base_urls(value)


def _cloud_only_text() -> str:
    if _service is not None and _service._lang() == "en":
        return "Only cloud AI works on the phone. Enter a server address that starts with https://."
    return "На телефоне работает только облачный ИИ. Укажите адрес сервера, который начинается с https://."


def _light(event: dict) -> dict:
    out = {k: v for k, v in event.items() if k not in _HEAVY}
    if event.get("type") == "progress" and _service is not None:
        item = _service._items_by_id.get(event.get("item_id")) or {}
        out["stage_detail"] = item.get("stage_detail") or ""
    return out


def _for_screens(result: dict) -> dict:
    """Убирает из ответа локальные серверы и ключи: экрану достаточно знать, что ключ есть."""
    clean = dict(result)
    if isinstance(clean.get("provider_defs"), list):
        clean["provider_defs"] = [d for d in clean["provider_defs"] if d.get("id") in CLOUD_PROVIDERS]
        clean.pop("presets", None)
    if isinstance(clean.get("queue"), list):
        clean["queue"] = [
            {**i, "stage_detail": _DRAFT_NOTE.sub("", str(i.get("stage_detail") or ""))} for i in clean["queue"]
        ]
    settings = clean.get("settings")
    if isinstance(settings, dict):
        providers = {
            pid: {"base_url": p.get("base_url"), "model": p.get("model"), "has_key": bool(p.get("api_key"))}
            for pid, p in (settings.get("providers") or {}).items() if pid in CLOUD_PROVIDERS
        }
        clean["settings"] = {**settings, "api_key": "", "providers": providers}
    return clean


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
