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

import functools
import html
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl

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
_BOOK_EDITS = re.compile(r"^/api/mobile/books/([^/]+)/(edits|decide|save|close|again|resume|paragraph|rewrite|read)$")
# Черновик и отчёт лежат внутри приложения: на телефоне их не открыть, поэтому про них не пишем.
_DRAFT_NOTE = re.compile(r"\s*(Черновик и отчёт|A draft and report).*", re.S)
_MARK = re.compile(r"(<mark[^>]*>.*?</mark>)", re.S)
_TAG = re.compile(r"<[^>]+>")
_CONTEXT = 220
_REF = "{urn:fb2repair:native}ref"  # метка абзаца EPUB в рабочем тексте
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

            from app.core import diagnostics, integrity_cleanup
            from app.server.state import WebBridge

            # Корзины, куда ПК убирает лишние файлы, на телефоне нет: экран об этом предупреждает.
            integrity_cleanup.cleanup = functools.partial(integrity_cleanup.cleanup, recycle=os.unlink)

            diagnostics.setup_file_logging(data / "logs")  # для «Сообщить о проблеме»; ключи движок из него убирает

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

    path, _, query = path.partition("?")
    payload = json.loads(body) if body else {}
    refusal = _refuse(path, payload)
    if refusal is not None:
        return _dump(refusal)
    if _service is None:
        return _dump({"ok": False, "code": "not_started", "http_status": 503})
    book = _BOOK_EDITS.match(path)
    if book is not None:
        return _dump({"http_status": 200, **_BOOK_ACTIONS[book[2]](book[1], payload)})
    status, result = routes.dispatch(_service, method, path, payload, dict(parse_qsl(query)))
    if path == "/api/processing/start" and result.get("reason") == "source_choices":
        # Одна книга в FB2 и EPUB: на телефоне не спрашиваем, чиним оба файла как отдельные.
        payload["options"]["source_choices"] = {g["id"]: "separate" for g in result["groups"]}
        status, result = routes.dispatch(_service, method, path, payload)
    if path == "/api/books/add-paths" or path == "/api/queue/clear" or _REMOVE_ITEM.match(path):
        _inbox.sync(_service)
    if path.startswith(("/api/library/authors/", "/api/library/metadata-")):
        result.pop("library", None)  # ответ запрашивают по два раза в секунду, а полку экраны перечитывают сами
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
    item = _service._items_by_id.get(opened.get("id")) if opened.get("ok") else None
    if opened.get("created") and item["status"] == "stopped" \
            and (_service._library.get_entry(entry_id) or {}).get("status") == "done":
        # ИИ проверил не всю книгу. Движок открывает её как остановленную, и сохранить черновик было бы нельзя.
        item["status"] = "done"
    return opened, item


def _edits(entry_id: str, payload: dict) -> dict:
    opened, item = _open_edits(entry_id)
    if item is None:
        return opened
    with _service._edits_lock:
        covered = _covered(item)
        return {"ok": True, "edits": [_edit_for_screen(c, str(c.get("id")) in covered) for c in _in_order(item)]}


def _in_order(item: dict) -> list[dict]:
    """Ручную правку движок дописывает в конец, а в списке ей место рядом с правками того же абзаца."""
    out: list[dict] = []
    for card in item.get("edits") or []:
        near = [i for i, c in enumerate(out) if c.get("id") in card["covers"]] if card.get("covers") else []
        out.insert(near[-1] + 1 if near else len(out), card)
    return out


def _decide(entry_id: str, payload: dict) -> dict:
    """Записывает решения ``{id правки: accepted | rejected | pending}``: и новые, и возврат прежних."""
    opened, item = _open_edits(entry_id)
    if item is None:
        return opened
    wanted = dict(payload.get("decisions") or {})
    covered = _covered(item)
    locked = {str(c.get("id")) for c in item.get("edits") or [] if _is_locked(c) or str(c.get("id")) in covered}
    for card in item.get("edits") or []:
        # Вернуть отменённую ручную правку можно, только пока абзац такой же, каким был до неё.
        if card.get("covers") and card.get("decision") == "rejected" and wanted.get(card["id"]) == "accepted" \
                and _service._resolve_paragraph_for_card(_paragraphs(item), card, card.get("before")) is None:
            return {"ok": False, "message": _text("moved")}
    result = _service.restore_decisions_batch(item["id"], {k: v for k, v in wanted.items() if k not in locked})
    if any(c.get("covers") for c in item.get("edits") or []):
        # Несколько правок одного абзаца применимы только по порядку решений: движок, накопив их, идёт по списку.
        _service._materialize_pending_xml_decisions(item)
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


def _resume_ai(entry_id: str, payload: dict) -> dict:
    """Заканчивает прерванную вычитку с ИИ, в том числе после закрытия приложения.

    ``reason`` в отказе — почему ИИ недоступен: книга тогда остаётся на полке, а не в очереди.
    """
    opened, item = _open_edits(entry_id)
    if item is None:
        return opened
    shelved = bool(item.get("_detached_review"))
    _repair_again(entry_id, payload)
    check = _service.preflight_check({"use_ai": True})  # при пустой очереди движок связь не проверяет
    if not check.get("ready"):
        _back_to_shelf(item, shelved)
        return {"ok": False, "reason": str(check.get("reason") or "")}
    # Как в retry_ai движка: после запуска он вернёт прежние решения по этим ключам.
    item["_retry_decisions"] = {
        _service._edit_stable_key(c): str(c.get("decision") or "accepted") for c in item.get("edits") or []
    }
    result = _service.start_processing({
        "item_ids": [item["id"]], "checkpoint_action": "resume", "use_ai": True, "ai_proofread": True,
        # С другим режимом вычитки движок начал бы книгу сначала.
        "proofread_mode": item.get("proofread_mode") or "full",
    })
    if not result.get("ok"):
        item.pop("_retry_decisions", None)
        _back_to_shelf(item, shelved)
    return {k: result[k] for k in ("ok", "code", "message") if k in result}


def _back_to_shelf(item: dict, shelved: bool) -> None:
    if shelved:
        with _service._queue_lock:
            _service._queue[:] = [it for it in _service._queue if it is not item]
            item["_detached_review"] = True


# -- чтение -----------------------------------------------------------------------------


def _read(entry_id: str, payload: dict) -> dict:
    """Текст книги для экрана чтения, вместе с ещё не сохранёнными решениями. ``dir`` — папка для картинок."""
    import reader
    from app.core.formats import preview as pv
    from app.core.formats import registry

    folder = Path(payload["dir"])
    opened, item = _open_edits(entry_id)
    if item is None:
        return _read_file(entry_id, folder, opened)
    try:
        paras = _paragraphs(item)
        if _service._item_pipeline_mode(item) == registry.PIPELINE_NATIVE_EPUB:
            source = _service._native_baseline_path(item)
            if source is None:
                return _read_file(entry_id, folder, {"ok": False, "message": _text("unreadable")})
            book = reader.from_epub(source, folder, item["editor_xml"], [(p.get(_REF), "".join(p.itertext())) for p in paras])
        else:
            places = _Places(paras)  # до чтения: заголовок книги оно вынимает из дерева
            book = reader.from_fb2(paras[0].getroottree().getroot() if paras else _tree(item), folder, paras)
            return {**book, "spots": reader.spots(book["blocks"], _spots(item, places))}
        return {**book, "spots": reader.spots(book["blocks"], _spots(item, _Places(paras)))}
    finally:
        if opened.get("created"):
            _close_edits(entry_id, {})


def _spots(item: dict, places: "_Places") -> list[dict]:
    """Правки, которые можно показать в тексте: где они и какие слова спорные."""
    out = []
    with _service._edits_lock:
        covered = _covered(item)
        for card in item.get("edits") or []:
            if _is_locked(card) or str(card.get("id")) in covered:
                continue
            number = places.of(card)
            if number is None:
                continue
            spot = {"id": str(card.get("id")), "p": number, "now": "", "other": "", "at": 0}
            if card.get("decision") == "pending":
                whole, now, other = _words(card.get("before")), _words(card.get("span_before")), _words(card.get("span_after"))
                if not now or now not in places.texts[number]:
                    now, other = whole, _words(card.get("after"))
                spot.update(now=now, other=other, at=max(whole.find(now), 0))
            out.append(spot)
    return out


def _read_file(entry_id: str, folder: Path, refusal: dict) -> dict:
    """Рабочей копии книги нет: читаем готовый файл, если он на месте."""
    import reader
    from app.core.formats import preview as pv
    from app.core.formats.fb2 import FB2Document

    path = Path(str((_service._library.get_entry(entry_id) or {}).get("output_path") or ""))
    kind = path.suffix.lower()
    if kind in (".epub", ".fb2") and path.is_file():
        try:
            if kind == ".epub":
                return reader.from_epub(path, folder)
            return reader.from_fb2(pv.validate_fb2_xml(FB2Document.load(path).xml_with_encoding()[0])[2], folder)
        except Exception:  # файл испорчен: остаётся отказ движка
            pass
    return {k: refusal[k] for k in ("ok", "message") if k in refusal}


# -- ручная правка абзаца ---------------------------------------------------------------


def _tree(item: dict):
    """Дерево книги с уже применёнными решениями."""
    from app.core.formats import preview as pv

    _service._ensure_item_loaded(item)
    _service._materialize_pending_xml_decisions(item)
    return pv.validate_fb2_xml(pv.restore_binaries_from_editor(item["editor_xml"], item["bin_map"]))[2]


def _paragraphs(item: dict) -> list:
    """Абзацы книги, которые можно править."""
    from app.core.formats import fb2

    return fb2.iter_editable_paragraphs(_tree(item))


def _words(text) -> str:
    return " ".join(str(text or "").split())


def _paragraph_text(p) -> str:
    return _words("".join(p.itertext()))


class _Places:
    """Находит абзацы правок."""

    def __init__(self, paras: list):
        self.texts = [_paragraph_text(p) for p in paras]
        self._refs = {p.get(_REF): i for i, p in enumerate(paras) if p.get(_REF)}

    def of(self, card: dict) -> int | None:
        """Номер абзаца, к которому относится правка; None — уверенно найти его нельзя."""
        ref = str(card.get("native_ref") or "")
        if ref:
            return self._refs.get(ref)
        side = "after" if (card.get("decision") or "accepted") == "accepted" else "before"
        span, whole, idx = _words(card.get(f"span_{side}")), _words(card.get(side)), card.get("p_idx")
        if isinstance(idx, int) and 0 <= idx < len(self.texts):
            text = self.texts[idx]
            if text == whole or (span and span in text):
                return idx
        found = [i for i, text in enumerate(self.texts) if whole and text == whole]
        return min(found, key=lambda i: abs(i - (idx or 0)), default=None)


def _suggested(card: dict, current: str) -> str:
    """Текст абзаца, если принять спорную правку."""
    old, new = _words(card.get("span_before")), _words(card.get("span_after"))
    return current.replace(old, new, 1) if old and new and current.count(old) == 1 else _words(card.get("after"))


def _place(entry_id: str, payload: dict):
    """Абзац, к которому относится правка: (отказ, книга, правка, абзацы, номер абзаца).

    Абзац без правки задают номером ``p``. ``was`` — каким его видел человек: если текст уже другой, это не тот абзац.
    """
    opened, item = _open_edits(entry_id)
    if item is None:
        return opened, None, None, [], 0
    if isinstance(payload.get("p"), int):
        paras, idx = _paragraphs(item), payload["p"]
        if 0 <= idx < len(paras) and payload.get("was") in (None, _paragraph_text(paras[idx])):
            return None, item, None, paras, idx
        return {"ok": False, "message": _text("moved")}, None, None, [], 0
    wanted = str(payload.get("id") or "")
    card = next((c for c in item.get("edits") or [] if str(c.get("id")) == wanted), None)
    if card is not None and not _is_locked(card) and wanted not in _covered(item):
        paras = _paragraphs(item)
        idx = _Places(paras).of(card)
        if idx is not None:
            return None, item, card, paras, idx
    return {"ok": False, "message": _text("moved")}, None, None, [], 0


def _paragraph(entry_id: str, payload: dict) -> dict:
    """Текст абзаца для ручной правки. Если её начали со спорной правки, та уже учтена: обычно её хотят уточнить.

    ``pending`` — в абзаце есть другие спорные правки: после ручной они будут решены по её тексту.
    """
    refusal, item, card, paras, idx = _place(entry_id, payload)
    if refusal:
        return refusal
    places = _Places(paras)
    text = places.texts[idx]
    left = any(c is not card and c.get("decision") == "pending" and not _is_locked(c) and places.of(c) == idx
               for c in item.get("edits") or [])
    return {"ok": True, "text": _suggested(card, text) if card and card.get("decision") == "pending" else text, "pending": left}


def _rewrite(entry_id: str, payload: dict) -> dict:
    """Записывает абзац, исправленный человеком.

    ``manual`` — id новой правки (пусто, если текст совпал с тем, что было или что предложено),
    ``decisions`` — решения по спорным правкам этого абзаца: отдельно о них больше не спрашиваем.
    """
    text = _words(payload.get("text"))
    if not text:
        return {"ok": False, "message": _text("empty")}
    refusal, item, card, paras, idx = _place(entry_id, payload)
    if refusal:
        return refusal
    places = _Places(paras)
    current = places.texts[idx]
    earlier = [c for c in item["edits"] if not _is_locked(c)
               and (card and c.get("p_idx") == card.get("p_idx") or places.of(c) == idx)]
    if card and card.get("decision") == "pending" and text in (current, _suggested(card, current)):
        decisions = {str(card["id"]): "rejected" if text == current else "accepted"}
    else:
        decisions = {str(c["id"]): "accepted" if _words(c.get("span_after") or c.get("after")) in text else "rejected"
                     for c in earlier if c.get("decision") == "pending"}
    if decisions:
        result = _service.restore_decisions_batch(item["id"], decisions)
        if not result.get("ok"):
            return {k: result[k] for k in ("ok", "message") if k in result}
        paras = _paragraphs(item)
    if _paragraph_text(paras[idx]) == text:
        return {"ok": True, "manual": "", "decisions": decisions}
    known = {str(c.get("id")) for c in item["edits"]}
    result = _service.edit_paragraph(item["id"], idx, text)
    if not result.get("ok"):
        return {k: result[k] for k in ("ok", "message") if k in result}
    with _service._edits_lock:
        added = item["edits"][-1]
        if added["id"] in known:
            added["id"] = f"manual_{len(item['edits'])}"
        added["covers"] = [str(c["id"]) for c in earlier]
        added["summary"] = ""  # вид правки экран называет сам
        _service._bump_edits_version(item)
    _service._sync_library_if_tracked(item)
    return {"ok": True, "manual": str(added["id"]), "decisions": decisions}


def _covered(item: dict) -> set[str]:
    """Правки абзацев, которые потом исправили вручную: отменить их можно только после ручной."""
    return {i for c in item.get("edits") or [] if c.get("decision") != "rejected" for i in c.get("covers") or ()}


_TEXTS = {
    "unreadable": ("Не получилось открыть текст книги.", "Couldn’t open the text of the book."),
    "empty": ("Абзац не может быть пустым.", "The paragraph can’t be empty."),
    "moved": ("Этот абзац уже изменился. Откройте последнюю правку в этом месте.",
              "This paragraph has already changed. Open the latest edit in this place."),
}


def _text(key: str) -> str:
    return _TEXTS[key][_service._lang() == "en"]


_BOOK_ACTIONS = {
    "edits": _edits, "decide": _decide, "save": _save_book, "close": _close_edits, "again": _repair_again,
    "resume": _resume_ai, "paragraph": _paragraph, "rewrite": _rewrite, "read": _read,
}


def _is_locked(card: dict) -> bool:
    """Правку структуры (глава, ссылка) нельзя отменить отдельно от остальных."""
    return bool(card.get("native_skipped")) or not (card.get("revertible") and card.get("p_idx") is not None)


def _edit_for_screen(card: dict, covered: bool = False) -> dict:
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
        "locked": covered or _is_locked(card),
        "covered": covered,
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
        sides = [(op, "".join(text for kind, text in parts[i:run] if kind in (0, op))) for op in (-1, 1)]
        sides = [(op, text) for op, text in sides if text.strip()]
        # Пробел у замены лишний, а у вставки и удаления он отделяет соседние слова.
        out += [[op, text.strip() if len(sides) == 2 else text] for op, text in sides]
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
