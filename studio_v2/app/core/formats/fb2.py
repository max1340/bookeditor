# -*- coding: utf-8 -*-
"""FB2-формат: константы, legacy-движок, конвертеры импорта и V2-хелперы.

Чистый Python без GUI: Tkinter-окно старой версии осталось в корневом
``fb2_repair_app.py`` и импортирует движок отсюда.
"""

from __future__ import annotations

import base64
import copy
import difflib
import email.utils
import html
import io
import json
import logging
import os
import posixpath
import re
import shutil
import sys
import tempfile
import textwrap
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

import charset_normalizer
from lxml import etree
from lxml import html as lxml_html
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    OpenAI,
    PermissionDeniedError,
)
from PIL import Image

DEFAULT_BASE_URL = "http://127.0.0.1:1337/v1"

from . import preview as pv
from .base import BookDocument, ParagraphInfo, ValidationResult
from .. import diagnostics as diag
from .. import messages as msg_catalog
from ..library import normalize_author_display


# ---------------------------------------------------------------------------
# Константы и пространства имён FictionBook 2.0
# ---------------------------------------------------------------------------

NS_FB2 = "http://www.gribuser.ru/xml/fictionbook/2.0"
NS_XLINK = "http://www.w3.org/1999/xlink"
F = f"{{{NS_FB2}}}"
L_HREF = f"{{{NS_XLINK}}}href"

OCR_PROTECTED_ANCESTORS = {
    "poem", "stanza", "v", "table", "binary", "subtitle", "code",
    "epigraph", "cite",
}


def _is_ocr_protected(el) -> bool:
    if local_name(el.tag) in OCR_PROTECTED_ANCESTORS:
        return True
    for anc in el.iterancestors():
        if local_name(anc.tag) in OCR_PROTECTED_ANCESTORS:
            return True
        if local_name(anc.tag) == "body" and (anc.get("name") or "").strip().lower() == "notes":
            return True
    return False


def get_app_dir() -> Path:
    """Возвращает каталог рядом с EXE (в frozen-режиме) или со скриптом."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


DEFAULT_CONFIG_PATH = get_app_dir() / "settings.json"

# Форматы, принимаемые приложением (FB2 + конвертируемые форматы + FB2.ZIP)
FB2_EXTS = {".fb2"}
IMPORT_EXTS = {
    ".txt", ".text", ".md", ".rtf", ".html", ".htm", ".xhtml",
    ".docx", ".epub", ".opf", ".zip",
}
ALL_EXTS = FB2_EXTS | IMPORT_EXTS

# Запрещённые в XML 1.0 управляющие символы (кроме \t \n \r)
CTRL_RE = re.compile("[\x00-\x08\x0B\x0C\x0E-\x1F]")
XML_DECL_RE = re.compile(r"^\ufeff?\s*<\?xml[^>]*\?>", re.IGNORECASE)

KEEP_TAGS = {
    f"{F}p", f"{F}title", f"{F}section", f"{F}image", f"{F}empty-line",
    f"{F}binary", f"{F}epigraph", f"{F}cite", f"{F}code", f"{F}poem",
    f"{F}table", f"{F}textauthor", f"{F}date", f"{F}keyword", f"{F}note",
    f"{F}subtitle",
}

MONO_FONT = ("Consolas", 12)


def local_name(tag) -> str:
    """Локальное имя элемента без пространства имён."""
    if isinstance(tag, str) and tag.startswith(F):
        return tag[len(F):]
    return str(tag).split("}")[-1]


def _parse_fb2_root(raw: bytes, *, log=None) -> tuple[etree._ElementTree, str]:
    """Единый загрузчик FB2: декодирует, чистит и проверяет корень FictionBook.

    Всегда удаляет запрещённые управляющие символы и нормализует XML-декларацию
    в UTF-8 (текст уже перекодирован в UTF-8, поэтому старая декларация
    недопустима). Возвращает дерево lxml и определённую кодировку источника.
    """
    enc = FB2RepairEngine.detect_encoding(raw)
    text = raw.decode(enc if enc != "utf-8" else "utf-8-sig", errors="replace")
    text = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', text, count=1)
    if not text.lstrip().startswith("<?xml"):
        text = '<?xml version="1.0" encoding="utf-8"?>\n' + text
    removed = len(CTRL_RE.findall(text))
    if removed:
        if log is not None:
            log(f"Удалено запрещённых управляющих символов: {removed}")
        text = CTRL_RE.sub("", text)
    parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
    root = etree.parse(io.BytesIO(text.encode("utf-8")), parser).getroot()
    if root is None:
        raise ValueError("Документ не читается как XML — файл повреждён")
    root_name = local_name(root.tag)
    if root_name != "FictionBook":
        raise ValueError(f"Это не книга FB2: корневой элемент файла — {root_name}")
    return root.getroottree(), enc


KEEP_LOCAL = {local_name(t) for t in KEEP_TAGS} | {"p"}


def strip_code_fences(text: str) -> str:
    """Убирает <think>…</think> и обёртки ```json ... ``` из ответа LLM перед json.loads."""
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL | re.IGNORECASE).strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.DOTALL | re.IGNORECASE)
    if m:
        t = m.group(1).strip()
    return t


def _tail_str(tail) -> str:
    """Безопасный доступ к tail: у комментариев/processing-instruction он bytes."""
    return tail if isinstance(tail, str) else ""


def normalize_base_url(url: str) -> str:
    """Приводит адрес OpenAI-совместимого сервера к виду http(s)://host:port/v1."""
    raw = (url or "").strip()
    if not raw:
        return DEFAULT_BASE_URL
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = "http://" + raw.lstrip("/")
    parts = urlsplit(raw)
    path = (parts.path or "").rstrip("/")
    if not path:
        path = "/v1"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def classify_api_error(exc: Exception) -> tuple[str, str]:
    """Различает ошибку авторизации (401/403), недоступность сервера и пустой ответ."""
    status_code = getattr(exc, "status_code", None)
    msg_low = str(exc).lower()
    tname = type(exc).__name__.lower()

    if (
        isinstance(exc, (AuthenticationError, PermissionDeniedError))
        or (isinstance(exc, APIStatusError) and status_code in (401, 403))
        or status_code in (401, 403)
        or any(tok in msg_low for tok in ("401", "unauthorized", "invalid_api_key", "invalid api key"))
    ):
        return "auth", msg_catalog.full_text("ai_auth")

    if (
        isinstance(exc, (APIConnectionError, APITimeoutError))
        or any(tok in tname for tok in ("connection", "timeout"))
        or any(tok in msg_low for tok in ("connection", "timed out", "refused"))
    ):
        return "connection", msg_catalog.full_text("ai_unreachable")

    if isinstance(exc, ValueError) and "модел" in msg_low:
        return "empty", str(exc)

    return "other", msg_catalog.full_text("ai_unknown")


if sys.stderr is None:
    logging.basicConfig(level=logging.INFO, handlers=[logging.NullHandler()])
else:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("fb2repair")


# ---------------------------------------------------------------------------
# Слой 1. FB2RepairEngine — чистая бизнес-логика без GUI
# ---------------------------------------------------------------------------

class StopRequested(Exception):
    """Внутренний сигнал остановки обработки."""


class ServerUnavailable(Exception):
    """Сервер LLM недоступен/таймаут — мягкая деградация до режима lxml."""


class QuotaExhausted(ServerUnavailable):
    """Суточный лимит бесплатной модели / квота / кредиты исчерпаны: повторы бессмысленны.

    Наследник ``ServerUnavailable``: книга мягко деградирует (частично/без ИИ), а чекпоинт
    остаётся для «Повторить с ИИ». ``kind`` — ``daily`` | ``credits``; ``reset_in`` — секунды до сброса, если известны.
    """

    def __init__(self, message: str = "", *, kind: str = "daily", reset_in: float | None = None):
        super().__init__(message)
        self.kind = kind
        self.reset_in = reset_in


class AuthFailed(Exception):
    """Ошибка авторизации на сервере LLM (401/403)."""


class FB2RepairEngine:
    """Гибридная починка одного файла: детерминированный lxml + опциональная LLM."""

    def __init__(
        self,
        on_log=None,
        on_progress=None,
        stop_event: threading.Event | None = None,
        on_preview=None,
        on_event=None,
    ):
        self._on_log = on_log or (lambda msg: None)
        self._on_progress = on_progress or (lambda frac: None)
        self._on_preview = on_preview
        self._on_event = on_event
        self.stop_event = stop_event or threading.Event()
        self._bin_holders: list[tuple] = []
        self.server_ok: bool | None = None
        self.auth_error: bool = False

    # -- инфраструктура ------------------------------------------------------

    def _log(self, level: str, msg: str):
        getattr(log, level)(msg)
        try:
            self._on_log(f"[{level.upper()}] {msg}")
        except Exception:
            pass

    def info(self, msg):  self._log("info", msg)
    def warn(self, msg):  self._log("warning", msg)
    def error(self, msg): self._log("error", msg)

    def _progress(self, frac: float):
        try:
            self._on_progress(max(0.0, min(1.0, frac)))
        except Exception:
            pass

    def _check_stop(self):
        if self.stop_event.is_set():
            raise StopRequested()

    def _emit_event(self, payload: dict):
        if not self._on_event:
            return
        try:
            self._on_event(payload)
        except Exception:
            pass

    def _emit_preview(self, stage: str, tree, stats: dict, highlight_text: str = ""):
        if not self._on_preview:
            return
        try:
            xml_text = etree.tostring(
                tree, encoding="utf-8", xml_declaration=True, pretty_print=True
            ).decode("utf-8")
            xml_text = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', xml_text, count=1)
            try:
                self._on_preview(stage, xml_text, dict(stats), highlight_text)
            except TypeError:
                self._on_preview(stage, xml_text, dict(stats))
        except Exception:
            pass

    # -- детерминированный этап ----------------------------------------------

    @staticmethod
    def detect_encoding(raw: bytes) -> str:
        """Определяет кодировку: BOM UTF-16, UTF-8, декларация XML, charset-normalizer, скоринг."""
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return "utf-16"
        if raw.startswith(b"\xef\xbb\xbf"):
            return "utf-8"
        # UTF-8 проверяем раньше XML-декларации: ошибочная декларация windows-1251
        # на UTF-8-файле не должна приводить к mojibake. NUL-байты исключают
        # ложное срабатывание на UTF-16 без BOM.
        if b"\x00" not in raw:
            try:
                raw.decode("utf-8")
                # Чистый ASCII/UTF-8 не отдаём эвристикам однобайтовых кодировок.
                return "utf-8"
            except UnicodeDecodeError:
                pass
        head = raw[:4096]
        decl = re.search(br"encoding\s*=\s*[\"']([^\"']+)[\"']", head, re.IGNORECASE)
        if decl:
            declared = decl.group(1).decode("ascii", errors="ignore").strip().lower().replace("_", "-")
            aliases = {
                "utf8": "utf-8",
                "utf-8-sig": "utf-8",
                "cp1251": "windows-1251",
                "windows1251": "windows-1251",
                "cp1252": "cp1252",
                "windows1252": "cp1252",
                "iso-8859-1": "cp1252",
                "latin1": "cp1252",
                "koi8r": "koi8-r",
                "koi8-r": "koi8-r",
                "ascii": "utf-8",
            }
            enc = aliases.get(declared, declared)
            try:
                raw.decode(enc)
                return enc
            except Exception:
                pass
        try:
            best = charset_normalizer.from_bytes(raw).best()
            if best and best.encoding:
                enc = best.encoding.lower().replace("_", "-")
                aliases = {
                    "utf-8-sig": "utf-8",
                    "cp1251": "windows-1251",
                    "ascii": "utf-8",
                    "iso-8859-1": "cp1252",
                    "iso8859-1": "cp1252",
                    "windows-1258": "cp1252",
                }
                enc = aliases.get(enc, enc)
                # charset-normalizer не различает надёжно cp1252 и windows-1251
                # для коротких фрагментов: проверяем характерные байты/буквы ниже.
                if enc in {"windows-1251", "cp1252"}:
                    scored = FB2RepairEngine._score_single_byte_encoding(raw)
                    if scored:
                        return scored
                if enc not in {"utf-8", "utf-16", "windows-1251", "koi8-r", "cp1252"}:
                    scored = FB2RepairEngine._score_single_byte_encoding(raw)
                    if scored:
                        return scored
                    if len(raw) <= 20000:
                        return "windows-1251"
                return enc
        except Exception:
            pass
        return FB2RepairEngine._score_single_byte_encoding(raw) or "windows-1251"

    @staticmethod
    def _score_single_byte_encoding(raw: bytes) -> str | None:
        """Выбирает между windows-1251, koi8-r и cp1252 без сети и внешних данных."""
        sample = raw[:262144]
        common = (
            " и ", " в ", " не ", " на ", " что ", " он ", " с ", " к ", " у ", " по ",
            " была ", " был ", " были ", " когда ", " очень ", " после ", " перед ",
        )
        results: list[tuple[int, str]] = []
        for enc in ("windows-1251", "koi8-r", "cp1252"):
            try:
                text = sample.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
            score = 0
            for word in common:
                score += text.lower().count(word) * 30
            cyr = sum(1 for ch in text if "\u0400" <= ch <= "\u04ff")
            latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
            score += cyr // 20 + latin // 20
            bad_chars = sum(
                1 for ch in text
                if ch in "\ufffd" or ("\ue000" <= ch <= "\uf8ff") or (ch.isalpha() and not (ch.isascii() or "\u0400" <= ch <= "\u04ff" or "\u00c0" <= ch <= "\u024f"))
            )
            score -= bad_chars * 5
            # Буквы из верхней половины KOI8 при неверной windows-кодировке дают
            # много редких символов; cp1252 имеет специфичную пунктуацию.
            if enc == "cp1252":
                score += sum(text.count(ch) for ch in "“”‘’«»—–") * 8
                if cyr > max(20, latin):
                    score -= 60
            results.append((score, enc))
        if not results:
            return None
        results.sort(reverse=True)
        return results[0][1] if results[0][0] > 0 else None

    def load_and_clean(self, path: Path, fix_encoding: bool = True) -> tuple[etree._ElementTree, str]:
        """Читает файл, чинит декларацию и управляющие символы, парсит lxml.

        ``fix_encoding`` сохранён для обратной совместимости сигнатуры: декларация
        и управляющие символы нормализуются всегда, так как текст перекодируется
        в UTF-8.
        """
        raw = Path(path).read_bytes()
        return _parse_fb2_root(raw, log=self.info)

    def extract_binaries(self, root):
        """Выносит все <binary> (Base64-обложки/иллюстрации) до обработки body."""
        binaries = root.findall(f".//{F}binary")
        for b in binaries:
            parent = b.getparent()
            if parent is None:
                continue
            self._bin_holders.append((b, parent))
            parent.remove(b)
        if binaries:
            self.info(f"Извлечено <binary> на время обработки: {len(binaries)}")

    def restore_binaries(self):
        """Возвращает <binary> в конец их исходных контейнеров без изменений."""
        restored = 0
        for b, parent in getattr(self, "_bin_holders", []):
            try:
                parent.append(b)
                restored += 1
            except Exception:
                pass
        self._bin_holders = []
        if restored:
            self.info(f"<binary> возвращены без изменений: {restored}")

    def unwrap_nested_p(self, root) -> int:
        """Разворачивает вложенные <p><p>...</p></p> до полного исчезновения вложенности."""
        fixed = 0
        changed = True
        while changed:
            changed = False
            for p in list(root.iter(f"{F}p")):
                inner_ps = [c for c in p if local_name(c.tag) == "p"]
                if not inner_ps:
                    continue
                parent = p.getparent()
                if parent is None:
                    continue
                idx = parent.index(p)
                pieces = []
                cur_np = None

                def ensure_cur():
                    nonlocal cur_np
                    if cur_np is None:
                        cur_np = etree.Element(f"{F}p")
                        pieces.append(cur_np)
                    return cur_np

                outer_raw = p.text or ""
                if outer_raw.strip():
                    ensure_cur().text = outer_raw
                for ch in list(p):
                    if local_name(ch.tag) == "p":
                        kids = list(ch)
                        lead, tail = ch.text or "", _tail_str(ch.tail)
                        if not (lead.strip() or kids or tail.strip()):
                            continue
                        np_ip = etree.Element(f"{F}p")
                        np_ip.text = lead
                        for k in kids:
                            np_ip.append(k)
                        if kids and tail:
                            last = kids[-1]
                            last.tail = (last.tail or "") + tail
                        elif not kids and tail.strip():
                            np_ip.text = (np_ip.text or "") + tail
                        pieces.append(np_ip)
                        cur_np = None
                        fixed += 1
                        continue
                    ensure_cur().append(ch)
                for j, node in enumerate(pieces):
                    parent.insert(idx + j, node)
                parent.remove(p)
                changed = True
        return fixed

    @staticmethod
    def _prepend_text(parent, index: int, txt: str):
        """Добавляет текстовый фрагмент перед элементом с индексом (через tail/текст)."""
        if not txt.strip():
            return
        if index > 0:
            prev = parent[index - 1]
            t = _tail_str(prev.tail)
            prev.tail = (t.rstrip() + " " + txt) if t.strip() else ((" " + txt) if t else txt)
        else:
            t = parent.text or ""
            parent.text = (t.rstrip() + " " + txt) if t.strip() else txt

    def wrap_orphan_text(self, root) -> int:
        """Оборачивает бесхозный текст и голые инлайн-теги внутри <section>/<body> в <p>."""
        fixed = 0
        for container in list(root.iter()):
            if local_name(container.tag) not in ("body", "section"):
                continue
            fixed += self._wrap_one_level(container)
        return fixed

    def _wrap_one_level(self, container) -> int:
        fixed = 0
        head = (container.text or "").strip()
        if head and len(list(container)):
            p = etree.Element(f"{F}p")
            p.text = head
            container.insert(0, p)
            container.text = None
            fixed += 1

        for child in list(container):
            name = local_name(child.tag)
            if name not in KEEP_LOCAL:
                tail_txt = _tail_str(child.tail)
                wrap = etree.Element(f"{F}p")
                idx = container.index(child)
                container.remove(child)
                container.insert(idx, wrap)
                wrap.append(child)
                fixed += 1
                if tail_txt.strip():
                    orphan = etree.Element(f"{F}p")
                    orphan.text = tail_txt.strip()
                    child.tail = None
                    container.insert(container.index(wrap) + 1, orphan)
                continue
            tail = _tail_str(child.tail).strip()
            if tail:
                p = etree.Element(f"{F}p")
                p.text = tail
                idx = container.index(child) + 1
                container.insert(idx, p)
                child.tail = None
                fixed += 1
        return fixed

    def split_paragraphs(self, root) -> int:
        """Разбивает <p> с <br/> или пустыми строками на отдельные абзацы."""
        fixed = 0
        for p in list(root.iter(f"{F}p")):
            if self._split_one_p(p):
                fixed += 1
        return fixed

    def _split_one_p(self, p) -> bool:
        """Разбивает один <p> на несколько по границам <br/> и пустых строк."""
        parent = p.getparent()
        if parent is None:
            return False
        segments: list[list[tuple]] = []
        cur: list[tuple] = []

        def flush():
            nonlocal cur
            if cur:
                segments.append(cur)
                cur = []

        def add_text(txt):
            if not txt:
                return
            parts = re.split(r"\n[ \t]*\n", txt)
            for i, part in enumerate(parts):
                if i > 0:
                    flush()
                if part.strip():
                    cur.append(("T", part))

        add_text(p.text)
        for child in list(p):
            if local_name(child.tag) == "br":
                tail = _tail_str(child.tail)
                flush()
                add_text(tail)
                continue
            cur.append(("E", child))
            add_text(_tail_str(child.tail))
        flush()

        meaningful = [s for s in segments if any(k == "T" and v.strip() or k == "E" for k, v in s)]
        if len(meaningful) < 2:
            return False

        idx = parent.index(p)
        new_ps = []
        for seg in meaningful:
            np_ = etree.Element(f"{F}p")
            prev_el = None
            for kind, val in seg:
                if kind == "T":
                    s = val.strip()
                    if not s:
                        continue
                    if prev_el is None:
                        np_.text = f"{np_.text} {s}".strip() if np_.text else s
                    else:
                        t = _tail_str(prev_el.tail).strip()
                        prev_el.tail = f"{t} {s}" if t else s
                else:
                    np_.append(val)
                    prev_el = val
            new_ps.append(np_)

        for j, np_ in enumerate(new_ps):
            parent.insert(idx + 1 + j, np_)
        parent.remove(p)
        return True

    def remove_empty_paragraphs(self, root) -> int:
        """Удаляет пустые <p> (без текста и без значимых детей)."""
        removed = 0
        for p in list(root.iter(f"{F}p")):
            text = "".join(p.itertext()).strip()
            has_media = any(local_name(c.tag) in ("image", "a") for c in p)
            if not text and not has_media:
                par = p.getparent()
                if par is not None:
                    par.remove(p)
                    removed += 1
        return removed

    def collapse_empty_lines(self, root) -> int:
        """Схлопывает 2+ подряд идущих <empty-line/> в один."""
        collapsed = 0
        for container in list(root.iter(f"{F}body", f"{F}section")):
            prev_el = None
            for child in list(container):
                if local_name(child.tag) == "empty-line":
                    if prev_el is not None and local_name(prev_el.tag) == "empty-line":
                        container.remove(child)
                        collapsed += 1
                        continue
                prev_el = child
        return collapsed

    def fix_broken_links(self, root) -> int:
        """Заменяет <a l:href="#id"> на несуществующий id внутренним текстом."""
        ids = {el.get("id") for el in root.iter() if el.get("id")}
        removed = 0
        for a in list(root.iter(f"{F}a")):
            href = a.get(L_HREF) or ""
            if not href.startswith("#"):
                continue
            target = href[1:]
            if target and target in ids:
                continue
            inner_text = "".join(a.itertext())
            parent = a.getparent()
            if parent is None:
                continue
            idx = parent.index(a)
            tail_txt = _tail_str(a.tail)
            parent.remove(a)
            merged = inner_text + tail_txt
            if idx > 0:
                prev = parent[idx - 1]
                prev.tail = (_tail_str(prev.tail) or "") + merged
            else:
                parent.text = (parent.text or "") + merged
            removed += 1
            snippet = inner_text.strip()[:60]
            self.info(f"Битая ссылка {href or '(пусто)'} заменена текстом: «{snippet}»")
            self._emit_event({
                "type": "edit",
                "kind": "link",
                "summary": f"Битая ссылка {href or '(пусто)'} → «{snippet}»",
                "search_text": snippet,
            })
        return removed

    def fix_footnotes(self, root) -> int:
        """Нормализация сносок: текст внутри <note> оборачивается в <p>, пустые удаляются."""
        fixed = 0
        for note in list(root.iter(f"{F}note")):
            ps = [c for c in note if local_name(c.tag) == "p"]
            head = (note.text or "").strip()
            has_inline = any(local_name(c.tag) != "p" for c in note)
            if not ps and head:
                p_el = etree.Element(f"{F}p")
                p_el.text = head
                note.insert(0, p_el)
                note.text = None
                fixed += 1
            elif not ps and not head and not has_inline:
                par = note.getparent()
                if par is not None:
                    par.remove(note)
        return fixed

    def deterministic_pass(self, root, stats: dict):
        """Полный детерминированный прогон по дереву."""
        self._check_stop()
        stats["paragraphs_fixed"] += self.unwrap_nested_p(root)
        self._progress(0.15)
        stats["paragraphs_fixed"] += self.wrap_orphan_text(root)
        self._check_stop()
        stats["paragraphs_fixed"] += self.split_paragraphs(root)
        self._progress(0.25)
        stats["empty_removed"] = self.remove_empty_paragraphs(root)
        stats["paragraphs_fixed"] += stats["empty_removed"]
        stats["paragraphs_fixed"] += self.collapse_empty_lines(root)
        self._check_stop()
        stats["broken_links_removed"] = self.fix_broken_links(root)
        stats["paragraphs_fixed"] += self.fix_footnotes(root)

    # -- этап ИИ через OpenAI-совместимый API ---------------------------------

    def make_client(self, base_url: str, api_key: str = "", timeout: float = 60.0) -> OpenAI:
        url = normalize_base_url(base_url)
        key = (api_key or "").strip() or "not-needed"
        return OpenAI(base_url=url, api_key=key, timeout=timeout, max_retries=0)

    def list_models(self, client) -> list[str]:
        models = client.models.list()
        data = getattr(models, "data", None)
        if data is None and isinstance(models, dict):
            data = models.get("data")
        names: list[str] = []
        for item in data or []:
            mid = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
            if mid:
                names.append(str(mid))
        return sorted(set(names))

    @staticmethod
    def _parse_json_response(text: str) -> dict:
        data = json.loads(strip_code_fences(text))
        if not isinstance(data, dict):
            raise ValueError("LLM вернул не JSON-объект")
        return data

    def _ask_llm(
        self,
        client,
        model: str,
        system: str,
        user: str,
        stage_label: str = "",
    ) -> dict | None:
        """Запрос к модели со стримингом и замером скорости (ток/с); различает auth и connection."""
        last_err = ""
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        for attempt in (1, 2):
            self._check_stop()
            try:
                t0 = time.perf_counter()
                chunks_n = 0
                usage_tokens = 0
                content_parts: list[str] = []
                last_emit = 0.0
                thinking = False
                in_think_tag = False

                try:
                    resp = client.chat.completions.create(
                        model=model,
                        temperature=0.1,
                        messages=messages,
                        stream=True,
                    )
                except Exception as stream_exc:
                    kind, msg = classify_api_error(stream_exc)
                    if kind == "auth":
                        raise AuthFailed(msg) from stream_exc
                    if kind == "connection":
                        raise ServerUnavailable(str(stream_exc)) from stream_exc
                    resp = client.chat.completions.create(
                        model=model,
                        temperature=0.1,
                        messages=messages,
                    )

                if hasattr(resp, "choices"):
                    content = ""
                    if getattr(resp, "choices", None):
                        content = resp.choices[0].message.content or ""
                    dt = max(time.perf_counter() - t0, 0.001)
                    tok_est = max(1, len(content) // 4) if content else 0
                    if tok_est:
                        self._emit_event({
                            "type": "stream",
                            "tokens": tok_est,
                            "tok_per_sec": round(tok_est / dt, 1),
                            "elapsed": round(dt, 1),
                            "thinking": False,
                            "stage": stage_label,
                        })
                    return self._parse_json_response(content)

                for chunk in resp:
                    self._check_stop()
                    usage = getattr(chunk, "usage", None)
                    if usage is not None:
                        ct = getattr(usage, "completion_tokens", None)
                        if isinstance(ct, int) and ct > 0:
                            usage_tokens = ct

                    choices = getattr(chunk, "choices", None)
                    if choices is None and isinstance(chunk, dict):
                        choices = chunk.get("choices")
                    if not choices:
                        continue
                    ch0 = choices[0]
                    delta = getattr(ch0, "delta", None)
                    if delta is None and isinstance(ch0, dict):
                        delta = ch0.get("delta")
                    if delta is None:
                        continue

                    rc = delta.get("reasoning_content") if isinstance(delta, dict) else getattr(delta, "reasoning_content", None)
                    cc = delta.get("content") if isinstance(delta, dict) else getattr(delta, "content", None)
                    if rc:
                        chunks_n += 1
                        thinking = True
                    if cc:
                        chunks_n += 1
                        content_parts.append(cc)
                        if "<think>" in cc.lower():
                            in_think_tag = True
                        if "</think>" in cc.lower():
                            in_think_tag = False
                        thinking = in_think_tag

                    now = time.perf_counter()
                    if chunks_n and (now - last_emit) >= 0.12:
                        last_emit = now
                        dt = max(now - t0, 0.001)
                        toks = usage_tokens or chunks_n
                        self._emit_event({
                            "type": "stream",
                            "tokens": toks,
                            "tok_per_sec": round(toks / dt, 1),
                            "elapsed": round(dt, 1),
                            "thinking": thinking,
                            "stage": stage_label,
                        })

                full_content = "".join(content_parts)
                dt = max(time.perf_counter() - t0, 0.001)
                toks = usage_tokens or chunks_n or (max(1, len(full_content) // 4) if full_content else 0)
                if toks:
                    self._emit_event({
                        "type": "stream",
                        "tokens": toks,
                        "tok_per_sec": round(toks / dt, 1),
                        "elapsed": round(dt, 1),
                        "thinking": False,
                        "stage": stage_label,
                    })
                return self._parse_json_response(full_content)
            except (StopRequested, ServerUnavailable, AuthFailed):
                raise
            except json.JSONDecodeError as e:
                last_err = f"невалидный JSON: {e}"
                self.warn(f"{last_err} (попытка {attempt})")
            except Exception as e:
                kind, msg = classify_api_error(e)
                if kind == "auth":
                    raise AuthFailed(msg) from e
                if kind == "connection":
                    raise ServerUnavailable(str(e)) from e
                last_err = str(e)
                self.warn(f"Ошибка модели (попытка {attempt}): {last_err}")
        return None

    @staticmethod
    def _body_sample(root, limit: int) -> str:
        body = root.find(f".//{F}body")
        if body is None:
            return ""
        text = re.sub(r"\s+", " ", "".join(body.itertext())).strip()
        return text[:limit]

    def restore_metadata(self, root, client, model) -> int:
        """Заполняет пустые <book-title>/<author> (и аннотацию) по первым ~1500 символам."""
        ti = root.find(f".//{F}title-info")
        if ti is None:
            return 0
        bt = ti.find(f"{F}book-title")
        authors = ti.findall(f"{F}author")
        has_author = any(
            ((a.findtext(f"{F}first-name") or "").strip() or
             (a.findtext(f"{F}last-name") or "").strip())
            for a in authors
        )
        need_title = bt is None or not (bt.text or "").strip()
        if not need_title and has_author:
            return 0
        sample = self._body_sample(root, 1500)
        system = (
            "Ты заполняешь метаданные электронной книги FictionBook 2.0. "
            'Ответь СТРОГО JSON-объектом вида {"title": "...", '
            '"first_name": "...", "last_name": "...", "annotation": "..."}. '
            "Без какого-либо другого текста."
        )
        user = (
            f"Фрагмент начала книги:\n{sample}"
            if sample
            else "Метаданные пусты, фрагмент недоступен. Предложи правдоподобные значения."
        )
        data = self._ask_llm(client, model, system, user, stage_label="Метаданные")
        if not data:
            return 0
        fixed = 0
        title = str(data.get("title") or "").strip()
        if need_title and title:
            if bt is None:
                bt = etree.SubElement(ti, f"{F}book-title")
            bt.text = title
            fixed += 1
            self._emit_event({
                "type": "edit",
                "kind": "metadata",
                "summary": f"Название: «{title[:60]}»",
                "search_text": title,
            })
        first = str(data.get("first_name") or "").strip()
        last = str(data.get("last_name") or "").strip()
        if not has_author and (first or last):
            a = authors[0] if authors else etree.SubElement(ti, f"{F}author")
            fn, ln = a.find(f"{F}first-name"), a.find(f"{F}last-name")
            if first:
                if fn is None:
                    fn = etree.Element(f"{F}first-name")
                    a.insert(0, fn)
                fn.text = first
            if last:
                if ln is None:
                    ln = etree.SubElement(a, f"{F}last-name")
                ln.text = last
            fixed += 1
            author_s = f"{first} {last}".strip()
            self._emit_event({
                "type": "edit",
                "kind": "metadata",
                "summary": f"Автор: {author_s}",
                "search_text": author_s,
            })
        ann = ti.find(f"{F}annotation")
        ann_text = str(data.get("annotation") or "").strip()
        if ann_text and (ann is None or not "".join(ann.itertext()).strip()):
            if ann is None:
                ann = etree.Element(f"{F}annotation")
                ti.append(ann)
            for c in list(ann):
                ann.remove(c)
            p_el = etree.SubElement(ann, f"{F}p")
            p_el.text = ann_text[:600]
            fixed += 1
            self._emit_event({
                "type": "edit",
                "kind": "metadata",
                "summary": "Восстановлена аннотация книги",
                "search_text": ann_text[:50],
            })
        if fixed:
            self.info(f"ИИ восстановил поля метаданных: {fixed}")
        return fixed

    # -- ИИ: заголовки глав и разбиение на <section> --------------------------

    def collect_heading_candidates(self, root) -> list[tuple]:
        """Короткие абзацы-кандидаты в заголовки внутри <body>: (элемент <p>, текст)."""
        cands = []
        skip_ancestors = {f"{F}title", f"{F}annotation", f"{F}epigraph", f"{F}cite", f"{F}note"}
        for body in root.findall(f".//{F}body"):
            if (body.get("name") or "").strip().lower() == "notes":
                continue
            for p in body.iter(f"{F}p"):
                if any(a.tag in skip_ancestors for a in p.iterancestors()):
                    continue
                txt = "".join(p.itertext()).strip()
                if not txt or len(txt) > 110:
                    continue
                if list(p):
                    continue
                if txt[-1] in ",;:-–—…":
                    continue
                cands.append((p, txt))
        return cands

    def detect_headings(
        self,
        root,
        client,
        model,
        *,
        apply_live: bool = False,
        tree=None,
        stats: dict | None = None,
        progress_range: tuple[float, float] | None = None,
    ) -> list:
        """Батчи по 25 абзацев; при apply_live=True применяет главы в дерево сразу после каждого батча."""
        cands = self.collect_heading_candidates(root)
        if not cands:
            return []
        system = (
            "Ты — литературный редактор. Среди пронумерованных абзацев найди те, "
            "которые являются заголовками глав или разделов (а не предложениями текста). "
            'Ответь СТРОГО JSON: {"heading_indices": [номера]}. Без другого текста.'
        )
        confirmed = []
        batch_size = 25
        total_batches = (len(cands) + batch_size - 1) // batch_size
        for b_idx, start in enumerate(range(0, len(cands), batch_size), start=1):
            self._check_stop()
            batch = cands[start:start + batch_size]
            self._emit_event({
                "type": "batch",
                "stage_id": "headings",
                "stage_label": "Главы",
                "batch_idx": b_idx,
                "batch_total": total_batches,
                "detail": f"Анализ {len(batch)} абзацев…",
            })
            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * ((b_idx - 1) / max(total_batches, 1)))

            listing = "\n".join(f"{i}|{txt}" for i, (_, txt) in enumerate(batch))
            data = self._ask_llm(
                client,
                model,
                system,
                f"Абзацы:\n{listing}",
                stage_label=f"Главы ({b_idx}/{total_batches})",
            )
            if not data:
                continue
            try:
                idxs = [int(i) for i in (data.get("heading_indices") or [])]
            except (TypeError, ValueError):
                self.warn("ИИ вернул неверный список заголовков — эта порция пропущена")
                continue

            batch_confirmed = []
            last_txt = ""
            for i in idxs:
                if 0 <= i < len(batch):
                    el, txt = batch[i]
                    if el not in confirmed:
                        confirmed.append(el)
                        batch_confirmed.append((el, txt))
                        last_txt = txt

            if apply_live and batch_confirmed:
                made = self.apply_headings(root, [el for el, _ in batch_confirmed])
                if stats is not None:
                    stats["headings_found"] += len(batch_confirmed)
                    stats["paragraphs_fixed"] += made
                    self._emit_event({"type": "stats", "stats": dict(stats)})
                for _, txt in batch_confirmed:
                    self._emit_event({
                        "type": "edit",
                        "kind": "heading",
                        "summary": f"Глава: «{txt[:60]}»",
                        "search_text": txt,
                    })
                if tree is not None and stats is not None:
                    self._emit_preview(
                        f"В работе: главы ({b_idx}/{total_batches})",
                        tree,
                        stats,
                        highlight_text=last_txt,
                    )

            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * (b_idx / max(total_batches, 1)))
        return confirmed

    def apply_headings(self, root, confirmed_ps: list) -> int:
        """Подтверждённые заголовки → <title><p>…</p></title>, текст делится на <section>."""
        if not confirmed_ps:
            return 0
        # Поддерживаем как плоский список элементов [el, ...], так и [(el, txt), ...]
        targets = {hp[0] if isinstance(hp, tuple) else hp for hp in confirmed_ps}
        made = 0
        containers = [root.find(f".//{F}body")]
        containers += list(root.iter(f"{F}section"))
        for container in containers:
            if container is None:
                continue
            plan = []
            cur = None
            for ch in list(container):
                if local_name(ch.tag) == "p" and ch in targets:
                    cur = (ch, [])
                    plan.append(cur)
                elif cur is not None:
                    cur[1].append(ch)
            for hp, elems in reversed(plan):
                parent = hp.getparent()
                if parent is None:
                    continue
                idx = parent.index(hp)
                sec = etree.Element(f"{F}section")
                title_el = etree.SubElement(sec, f"{F}title")
                tp = etree.SubElement(title_el, f"{F}p")
                tp.text = (hp.text or "").strip()
                for ch in list(hp):
                    hp.remove(ch)
                    tp.append(ch)
                tail_txt = _tail_str(hp.tail).strip()
                parent.remove(hp)
                parent.insert(idx, sec)
                if tail_txt:
                    orphan = etree.Element(f"{F}p")
                    orphan.text = tail_txt
                    sec.insert(1, orphan)
                for el in elems:
                    sec.append(el)
                made += 1
        if made:
            self.info(f"ИИ-заголовки оформлены как <section>: {made}")
        return made

    # -- ИИ: склейка OCR-разрывов ----------------------------------------------

    def collect_ocr_pairs(self, root) -> list[tuple]:
        """Соседние текстовые <p>: первый кончается строчной/запятой, второй начинается со строчной."""
        pairs = []
        for container in root.iter():
            if local_name(container.tag) not in ("body", "section") or _is_ocr_protected(container):
                continue
            ps = [
                c for c in container
                if local_name(c.tag) == "p"
                and not list(c)
                and not _is_ocr_protected(c)
                and not any(a.tag == f"{F}title" for a in c.iterancestors())
            ]
            for a, b in zip(ps, ps[1:]):
                ta = "".join(a.itertext()).strip()
                tb = "".join(b.itertext()).strip()
                if not ta or not tb:
                    continue
                if (ta[-1].islower() or ta[-1] == ",") and tb[0].islower():
                    pairs.append((a, b))
        return pairs

    def merge_ocr_pairs(
        self,
        root,
        client,
        model,
        *,
        apply_live: bool = False,
        tree=None,
        stats: dict | None = None,
        progress_range: tuple[float, float] | None = None,
    ) -> int:
        """Склеивает подтверждённые моделью пары через пробел (при apply_live — сразу по батчам)."""
        pairs = self.collect_ocr_pairs(root)
        if not pairs:
            return 0
        system = (
            "Часть абзацев была разорвана при OCR. Среди пронумерованных пар реши, "
            "какие из них на самом деле одно предложение, разорванное надвое. "
            'Ответь СТРОГО JSON: {"merge_pairs": [номера пар]}. Без другого текста.'
        )
        confirmed = set()
        merged = 0
        batch_size = 25
        total_batches = (len(pairs) + batch_size - 1) // batch_size

        def _merge_one(a, b) -> str:
            pa, pb = a.getparent(), b.getparent()
            if pa is None or pb is None or pa is not pb or _is_ocr_protected(a) or _is_ocr_protected(b):
                return ""
            ta = "".join(a.itertext()).strip()
            tb = "".join(b.itertext()).strip()
            joined = f"{ta} {tb}"
            a.text = joined
            pb.remove(b)
            return joined

        for b_idx, start in enumerate(range(0, len(pairs), batch_size), start=1):
            self._check_stop()
            batch = pairs[start:start + batch_size]
            self._emit_event({
                "type": "batch",
                "stage_id": "ocr",
                "stage_label": "OCR",
                "batch_idx": b_idx,
                "batch_total": total_batches,
                "detail": f"Проверка {len(batch)} OCR-пар…",
            })
            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * ((b_idx - 1) / max(total_batches, 1)))

            lines = []
            for i, (a, b) in enumerate(batch):
                ta = "".join(a.itertext()).strip()
                tb = "".join(b.itertext()).strip()
                lines.append(f"{i}|{ta}||{tb}")
            data = self._ask_llm(
                client,
                model,
                system,
                "Пары абзацев:\n" + "\n".join(lines),
                stage_label=f"OCR ({b_idx}/{total_batches})",
            )
            if not data:
                continue
            try:
                idxs = [int(i) for i in (data.get("merge_pairs") or [])]
            except (TypeError, ValueError):
                self.warn("ИИ вернул неверный список склеек абзацев — эта порция пропущена")
                continue

            batch_global = []
            for i in idxs:
                if 0 <= i < len(batch):
                    g = start + i
                    if g not in confirmed:
                        confirmed.add(g)
                        batch_global.append(g)

            if apply_live and batch_global:
                last_snippet = ""
                for g in sorted(batch_global, reverse=True):
                    a, b = pairs[g]
                    snippet = _merge_one(a, b)
                    if snippet:
                        merged += 1
                        last_snippet = snippet
                        self._emit_event({
                            "type": "edit",
                            "kind": "ocr",
                            "summary": f"OCR: «{snippet[:55]}…»",
                            "search_text": snippet[:55],
                        })
                if stats is not None and merged:
                    stats["ocr_merged"] = merged
                    self._emit_event({"type": "stats", "stats": dict(stats)})
                if tree is not None and stats is not None and last_snippet:
                    self._emit_preview(
                        f"В работе: OCR ({b_idx}/{total_batches})",
                        tree,
                        stats,
                        highlight_text=last_snippet,
                    )

            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * (b_idx / max(total_batches, 1)))

        if not apply_live:
            for i in sorted(confirmed, reverse=True):
                a, b = pairs[i]
                if _merge_one(a, b):
                    merged += 1

        if merged:
            self.info(f"Склеено OCR-разрывов строк: {merged}")
        return merged

    @staticmethod
    def build_structure(root) -> list[dict]:
        """Дерево глав для вкладки «Структура и XML»: [{depth, title}]."""
        out: list[dict] = []

        def walk(el, depth):
            for ch in el:
                if local_name(ch.tag) == "section":
                    t = ch.find(f"{F}title")
                    title_txt = pv.extract_title_text(t)
                    out.append({"depth": depth, "title": (title_txt[:120] or "(без заголовка)")})
                    walk(ch, depth + 1)

        body = root.find(f".//{F}body")
        if body is not None:
            walk(body, 0)
        return out

    # -- оркестрация --------------------------------------------------------------

    def _run_pipeline(
        self,
        path: Path,
        tree,
        source_enc: str,
        *,
        fix_encoding,
        fix_structure,
        ai_metadata,
        ai_headings,
        ai_ocr,
        use_ai,
        base_url,
        api_key="",
        model,
        save_mode,
    ) -> dict:
        """Общий конвейер для FB2 и импортированных (конвертированных) файлов."""
        stats = {
            "path": str(path),
            "name": path.name,
            "status": "running",
            "error": None,
            "encoding_in": source_enc,
            "paragraphs_fixed": 0,
            "headings_found": 0,
            "ocr_merged": 0,
            "broken_links_removed": 0,
            "empty_removed": 0,
            "metadata_restored": 0,
            "fixed_path": None,
            "backup_path": None,
            "converted_from": None,
            "tree": [],
            "preview_lines": [],
            "original_xml": "",
            "result_xml": "",
        }
        self.server_ok = None
        self.auth_error = False
        try:
            self._progress(0.02)
            self._emit_event({"type": "stage", "stage_id": "encoding", "state": "active", "detail": source_enc})
            if self._on_preview:
                try:
                    orig_xml = etree.tostring(
                        tree, encoding="utf-8", xml_declaration=True, pretty_print=True
                    ).decode("utf-8")
                    stats["original_xml"] = XML_DECL_RE.sub(
                        '<?xml version="1.0" encoding="utf-8"?>', orig_xml, count=1
                    )
                except Exception:
                    pass

            root = tree.getroot()
            self.extract_binaries(root)
            self._emit_event({"type": "stage", "stage_id": "encoding", "state": "done"})

            if fix_structure:
                self._emit_event({"type": "stage", "stage_id": "structure", "state": "active"})
                self.deterministic_pass(root, stats)
                self._emit_event({"type": "stats", "stats": dict(stats)})
                self._emit_preview("В работе: очистка XML", tree, stats)
                self._emit_event({"type": "stage", "stage_id": "structure", "state": "done"})
            else:
                self._emit_event({"type": "stage", "stage_id": "structure", "state": "skipped"})
            self._progress(0.45)

            # -- этап ИИ (если включён и сервер доступен) ------------------------
            client = None
            ai_alive = bool(use_ai and model.strip())
            if use_ai and not ai_alive:
                self.warn("ИИ включён, но модель не выбрана — работаю в режиме lxml")
            if ai_alive:
                try:
                    client = self.make_client(base_url, api_key=api_key)
                    models = self.list_models(client)
                    self.server_ok = True
                    if models and model not in models:
                        self.warn(f"Модели '{model}' нет в списке сервера — пробую как есть")
                except StopRequested:
                    raise
                except Exception as e:
                    ai_alive = False
                    self.server_ok = False
                    kind, msg = classify_api_error(e)
                    if kind == "auth":
                        self.auth_error = True
                        self.error(f"{msg} Продолжаю без ИИ.")
                    else:
                        self.warn(f"Сервер ИИ не отвечает, продолжаю без ИИ. Причина: {e}")

            if ai_alive and client is not None:
                try:
                    if ai_metadata:
                        self._emit_event({"type": "stage", "stage_id": "metadata", "state": "active"})
                        stats["metadata_restored"] += self.restore_metadata(root, client, model)
                        self._emit_event({"type": "stats", "stats": dict(stats)})
                        self._emit_preview("В работе: ИИ-метаданные", tree, stats)
                        self._emit_event({"type": "stage", "stage_id": "metadata", "state": "done"})
                        self._progress(0.55)
                    else:
                        self._emit_event({"type": "stage", "stage_id": "metadata", "state": "skipped"})

                    if ai_headings:
                        self._emit_event({"type": "stage", "stage_id": "headings", "state": "active"})
                        self.detect_headings(
                            root,
                            client,
                            model,
                            apply_live=True,
                            tree=tree,
                            stats=stats,
                            progress_range=(0.55, 0.78),
                        )
                        self._emit_event({"type": "stage", "stage_id": "headings", "state": "done"})
                    else:
                        self._emit_event({"type": "stage", "stage_id": "headings", "state": "skipped"})

                    if ai_ocr:
                        self._emit_event({"type": "stage", "stage_id": "ocr", "state": "active"})
                        self.merge_ocr_pairs(
                            root,
                            client,
                            model,
                            apply_live=True,
                            tree=tree,
                            stats=stats,
                            progress_range=(0.78, 0.94),
                        )
                        self._emit_event({"type": "stage", "stage_id": "ocr", "state": "done"})
                    else:
                        self._emit_event({"type": "stage", "stage_id": "ocr", "state": "skipped"})
                except AuthFailed as e:
                    self.server_ok = False
                    self.auth_error = True
                    self.error(f"{e} — завершаю в режиме lxml")
                except ServerUnavailable as e:
                    self.server_ok = False
                    self.warn(f"Связь с ИИ потеряна — завершаю в режиме lxml ({e})")
            else:
                for sid in ("metadata", "headings", "ocr"):
                    self._emit_event({"type": "stage", "stage_id": sid, "state": "skipped"})

            # -- сериализация и сохранение ---------------------------------------
            self._emit_event({"type": "stage", "stage_id": "save", "state": "active"})
            self.restore_binaries()
            xml_text = etree.tostring(
                tree, encoding="utf-8", xml_declaration=True, pretty_print=True
            ).decode("utf-8")
            xml_text = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', xml_text, count=1)
            if not xml_text.startswith("<?xml"):
                xml_text = '<?xml version="1.0" encoding="utf-8"?>\n' + xml_text
            stats["tree"] = self.build_structure(root)
            stats["preview_lines"] = xml_text.splitlines()[:150]
            stats["result_xml"] = xml_text

            suffix = path.suffix.lower()
            stem = path.stem[:-4] if path.name.lower().endswith(".fb2.zip") else path.stem
            if save_mode == "overwrite":
                if suffix in FB2_EXTS:
                    bak = path.with_name(path.name + ".bak")
                    shutil.copy2(path, bak)
                    stats["backup_path"] = str(bak)
                    out_path = path
                else:
                    self.warn("Исходный файл не FB2 и не перезаписывается — результат сохранён рядом как .fb2")
                    out_path = path.with_name(f"{stem}_fixed.fb2")
            else:
                out_path = path.with_name(f"{stem}_fixed.fb2")

            out_path.write_bytes(xml_text.encode("utf-8"))
            stats["fixed_path"] = str(out_path)
            self._emit_event({"type": "stage", "stage_id": "save", "state": "done"})
            self._progress(1.0)
            stats["status"] = "done"
            self._emit_preview("Готово", tree, stats)
            self.info(f"Файл обработан → {out_path.name}")
        except StopRequested:
            stats["status"] = "stopped"
            self.warn("Обработка остановлена по запросу пользователя")
        except Exception as e:
            stats["status"] = "error"
            stats["error"] = msg_catalog.full_text("internal")
            stats["error_detail"] = diag.mask_secrets(f"{type(e).__name__}: {e}")
            self.error(f"Ошибка при обработке {path.name}: {stats['error_detail']}")
        finally:
            if getattr(self, "_bin_holders", None):
                try:
                    self.restore_binaries()
                except Exception:
                    pass
        return stats

    def process_file(
        self,
        path,
        *,
        fix_encoding: bool = True,
        fix_structure: bool = True,
        ai_metadata: bool = True,
        ai_headings: bool = True,
        ai_ocr: bool = True,
        use_ai: bool = False,
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        save_mode: str = "sidecar",
    ) -> dict:
        """Полный цикл обработки одного файла; возвращает словарь статистики."""
        path = Path(path)
        suffix = path.suffix.lower()
        if suffix not in ALL_EXTS:
            raise ValueError(f"Неподдерживаемый формат «{suffix or 'без расширения'}»")

        tree = source_enc = None
        if suffix in FB2_EXTS:
            try:
                tree, source_enc = self.load_and_clean(path, fix_encoding=fix_encoding)
            except StopRequested:
                raise
            except Exception as e:
                return {
                    "path": str(path),
                    "name": path.name,
                    "status": "error",
                    "error": msg_catalog.full_text("load_failed"),
                    "error_detail": diag.mask_secrets(f"{type(e).__name__}: {e}"),
                    "encoding_in": "",
                    "paragraphs_fixed": 0,
                    "headings_found": 0,
                    "ocr_merged": 0,
                    "broken_links_removed": 0,
                    "empty_removed": 0,
                    "metadata_restored": 0,
                    "fixed_path": None,
                    "backup_path": None,
                    "converted_from": None,
                    "tree": [],
                    "preview_lines": [],
                    "original_xml": "",
                    "result_xml": "",
                }
        else:
            raw = path.read_bytes()
            fb2_text = convert_to_fb2(raw, path.name)
            parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
            root = etree.parse(io.BytesIO(fb2_text.encode("utf-8")), parser).getroot()
            if root is None:
                raise ValueError(f"Не удалось сконвертировать {path.name} в FB2")
            tree, source_enc = root.getroottree(), "(импорт)"

        stats = self._run_pipeline(
            path,
            tree,
            source_enc,
            fix_encoding=fix_encoding,
            fix_structure=fix_structure,
            ai_metadata=ai_metadata,
            ai_headings=ai_headings,
            ai_ocr=ai_ocr,
            use_ai=use_ai,
            base_url=base_url,
            api_key=api_key,
            model=model,
            save_mode=save_mode,
        )
        if suffix not in FB2_EXTS:
            stats["converted_from"] = suffix
        return stats


# ---------------------------------------------------------------------------
# Слой импорта: конвертация форматов в FB2 (включая .fb2 и .fb2.zip)
# ---------------------------------------------------------------------------

def _make_section(title: str | None = None) -> etree._Element:
    sec = etree.Element(f"{F}section")
    if title:
        t_el = etree.SubElement(sec, f"{F}title")
        p_el = etree.SubElement(t_el, f"{F}p")
        p_el.text = title
    return sec


def _txt_to_body(text: str) -> list[etree._Element]:
    """TXT → список <section>: заголовки — короткие строки без терминальной пунктуации."""
    text = CTRL_RE.sub("", text)
    if not text.strip():
        raise ValueError("Файл не содержит текста")
    paras = [p.strip() for p in re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n")) if p.strip()]
    sections: list[etree._Element] = []

    def ensure_sec():
        if not sections:
            sec = _make_section()
            sections.append(sec)
        return sections[-1]

    for para in paras:
        lines = [l.strip() for l in para.splitlines() if l.strip()]
        if len(lines) == 1 and len(para) <= 80 and not re.search(r"[.!?…:;]$", para):
            sec = _make_section(para)
            sections.append(sec)
            continue
        p_el = etree.SubElement(ensure_sec(), f"{F}p")
        p_el.text = re.sub(r"[ \t]+", " ", para.replace("\n", " ")).strip()
    if not sections:
        sec = _make_section()
        p_el = etree.SubElement(sec, f"{F}p")
        p_el.text = text.strip()
        sections.append(sec)
    return sections


HTML_SKIP_TAGS = {"script", "style", "head", "meta", "link", "title"}


def _add_para(out: list, text: str):
    """Добавляет абзац в последнюю секцию (создавая безымянную при необходимости)."""
    if not out:
        out.append(_make_section())
    p_el = etree.SubElement(out[-1], f"{F}p")
    p_el.text = text


def _blocks_from_element(el, out: list):
    """HTML-элемент → блоки FB2: h1 → новая секция; p/li/blockquote/h2 → абзацы."""
    if not isinstance(el.tag, str):
        return  # комментарий или инструкция: у них нет текста абзаца, а itertext() падает
    tag = (el.tag or "").lower()
    if tag in HTML_SKIP_TAGS:
        return
    text = " ".join("".join(el.itertext()).split())
    if tag == "h1":
        out.append(_make_section(text or None))
        return
    if tag in ("p", "li", "blockquote"):
        if text:
            _add_para(out, text)
        return
    if tag in ("h2", "h3", "h4", "h5", "h6"):
        if text:
            _add_para(out, text)
        return
    own = " ".join((el.text or "").split())
    if own:
        _add_para(out, own)
    for child in el:
        _blocks_from_element(child, out)
        tail = child.tail if isinstance(child.tail, str) else ""
        t = " ".join(tail.split())
        if t:
            _add_para(out, t)


def _html_to_sections(html_text: str) -> tuple[list[etree._Element], str | None]:
    """HTML → (секции, заголовок из <title>). Скрипты/стили отбрасываются."""
    html_text = XML_DECL_RE.sub("", html_text, count=1)
    html_text = re.sub(r"<br\s*/?>", " ", html_text, flags=re.IGNORECASE)
    try:
        root = lxml_html.fromstring(html_text)
    except Exception:
        parser = etree.HTMLParser(recover=True)
        root = etree.parse(io.BytesIO(html_text.encode("utf-8", "replace")), parser).getroot()

    def find_local(name: str):
        return next(
            (e for e in root.iter() if isinstance(e.tag, str) and local_name(e.tag) == name),
            None,
        )

    title_el = find_local("title")
    page_title = (
        (" ".join("".join(title_el.itertext()).split()) or None)
        if title_el is not None
        else None
    )
    body = find_local("body")
    if body is None:
        body = root
    out: list[etree._Element] = []
    _blocks_from_element(body, out)
    return (out or [_make_section()]), page_title


def _epub_to_fb2(raw: bytes) -> tuple[str | None, str | None, list[etree._Element]]:
    """EPUB (zip-архив) → метаданные и секции по главам из spine."""
    from app.core.formats.epub_native.archive import (
        _names_are_unflagged_utf8,
        check_archive_size,
        check_epub_drm,
        is_unsafe_name,
        safe_xml_parser,
    )
    from app.core.formats.epub_native.errors import NativeEpubError

    zf = zipfile.ZipFile(io.BytesIO(raw))
    if _names_are_unflagged_utf8(zf):
        zf.close()
        zf = zipfile.ZipFile(io.BytesIO(raw), metadata_encoding="utf-8")
    check_archive_size(zf)
    try:
        check_epub_drm(zf)
    except NativeEpubError as exc:
        raise ValueError("EPUB защищён от копирования (DRM)") from exc

    def read(name: str) -> bytes:
        return zf.read(name)

    names = [n for n in zf.namelist() if not is_unsafe_name(n)]
    exact_names = set(names)
    lower_groups: dict[str, list[str]] = {}
    for n in names:
        lower_groups.setdefault(n.lower(), []).append(n)

    opf_name = None
    cont_cands = lower_groups.get("meta-inf/container.xml", [])
    if len(cont_cands) == 1:
        try:
            cont = etree.fromstring(read(cont_cands[0]), parser=safe_xml_parser())
            for rf in cont.iter():
                v = rf.get("full-path")
                if v and v.lower().endswith(".opf"):
                    cand = _resolve_zip_member("", v, exact_names, lower_groups)
                    if cand:
                        opf_name = cand
                        break
        except Exception:
            pass
    if not opf_name:
        cands = [n for n in names if n.lower().endswith(".opf")]
        opf_name = cands[0] if cands else None

    title = creator = None
    chapters: list[str] = []
    if opf_name and opf_name in exact_names:
        try:
            opf = etree.fromstring(read(opf_name), parser=safe_xml_parser())
            for el in opf.iter():
                ln = local_name(el.tag)
                if ln == "title" and title is None:
                    t = (el.text or "").strip()
                    if t:
                        title = t
                elif ln == "creator" and creator is None:
                    c = (el.text or "").strip()
                    if c:
                        creator = c
            href_map = {}
            for el in opf.iter():
                if local_name(el.tag) == "item":
                    href_map[el.get("id") or ""] = el.get("href") or ""
            opf_dir = posixpath.dirname(opf_name)
            for el in opf.iter():
                if local_name(el.tag) == "itemref":
                    href = href_map.get(el.get("idref") or "", "")
                    if href:
                        resolved = _resolve_zip_member(opf_dir, href, exact_names, lower_groups)
                        if resolved:
                            chapters.append(resolved)
        except Exception:
            pass
    if not chapters:
        chapters = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))

    sections: list[etree._Element] = []
    for ch_name in chapters:
        try:
            data = read(ch_name)
        except KeyError:
            continue
        secs, _pt = _html_to_sections(data.decode("utf-8", "replace"))
        sections.extend(secs)
    if not sections:
        sections = [_make_section()]
    return title, creator, sections


def _docx_to_fb2(raw: bytes) -> tuple[str | None, str | None, list[etree._Element]]:
    """DOCX → секции по абзацам; заголовки — стили Heading* или короткие строки."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Повреждённый DOCX-файл (архив ZIP не читается): {exc}") from exc
    except (RuntimeError, OSError) as exc:
        raise ValueError(f"Не удалось открыть DOCX-файл: {exc}") from exc
    names = zf.namelist()
    doc_name = "word/document.xml" if "word/document.xml" in names else None
    if not doc_name:
        cands = [n for n in names if n.lower().endswith("document.xml")]
        doc_name = cands[0] if cands else None
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    sections: list[etree._Element] = []
    title = creator = None
    if "docProps/core.xml" in names:
        try:
            core = etree.fromstring(zf.read("docProps/core.xml"))
            for el in core.iter():
                ln = local_name(el.tag)
                if ln == "title" and title is None:
                    t = (el.text or "").strip()
                    if t:
                        title = t
                elif ln == "creator" and creator is None:
                    c = (el.text or "").strip()
                    if c:
                        creator = c
        except Exception:
            pass
    if doc_name:
        try:
            root = etree.fromstring(zf.read(doc_name))
        except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
            raise ValueError(f"Не удалось прочитать DOCX-файл: {exc}") from exc
        except etree.XMLSyntaxError as exc:
            raise ValueError(f"Повреждённый XML внутри DOCX: {exc}") from exc
        for p_el in [e for e in root.iter() if local_name(e.tag) == "p"]:
            style = ""
            for ps in p_el.iter():
                if local_name(ps.tag) == "pStyle":
                    style = ps.get(f"{W}val") or ""
                    break
            text = " ".join(
                "".join(t.itertext())
                for t in [e for e in p_el.iter() if local_name(e.tag) == "t"]
            )
            text = re.sub(r"\s+", " ", text).strip()
            is_heading = style.lower().startswith(("heading", "заголовок"))
            if (
                not is_heading
                and text
                and len(text) <= 80
                and not re.search(r"[.!?…:;]$", text)
                and sections
            ):
                is_heading = True
            if is_heading and text:
                sections.append(_make_section(text))
            elif text:
                if not sections:
                    sections.append(_make_section())
                pe = etree.SubElement(sections[-1], f"{F}p")
                pe.text = text
    if not sections:
        sections = [_make_section()]
    return title, creator, sections


def _rtf_to_text(raw: bytes) -> str:
    r"""Грубая очистка RTF до текста: hex-escape \'XX' (cp1251/koi8-r), \uNNNN, \par."""
    t = raw.decode("latin-1", errors="replace")

    def hex_repl(m):
        try:
            b = bytes.fromhex(m.group(1))
        except ValueError:
            return "?"
        for enc in ("cp1251", "koi8-r", "utf-8"):
            try:
                return b.decode(enc)
            except UnicodeDecodeError:
                continue
        return b.decode("latin-1", errors="replace")

    t = re.sub(r"\\'([0-9a-fA-F]{2})", hex_repl, t)
    t = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m.group(1)) & 0xFFFF), t)
    t = re.sub(r"\\par[d]?", "\n\n", t)
    t = re.sub(r"\\[a-zA-Z]+-?\d*\s?", "", t)
    t = t.replace("\\{", "{").replace("\\}", "}")
    t = re.sub(r"[{}]", "", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    t = CTRL_RE.sub("", t).strip()
    if not t:
        raise ValueError("Файл не содержит текста")
    return t


def _normalize_fb2_raw(raw: bytes) -> str:
    """Декодирует сырые байты FB2 в нормализованный UTF-8 XML без декларации кодировки."""
    tree, _enc = _parse_fb2_root(raw)
    return etree.tostring(tree, encoding="unicode", pretty_print=True)


def _fb2_zip_to_fb2(raw: bytes) -> str:
    """Извлекает первый .fb2-файл из ZIP-архива (.fb2.zip) и нормализует в UTF-8."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Повреждённый ZIP-архив: {exc}") from exc
    except (RuntimeError, OSError) as exc:
        raise ValueError(f"Не удалось открыть ZIP-архив: {exc}") from exc

    def _norm(name: str) -> str:
        return name.replace("\\", "/")

    infos = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        norm = _norm(info.filename)
        parts = [p for p in norm.split("/") if p]
        if not norm.lower().endswith(".fb2"):
            continue
        if "__MACOSX" in parts:
            continue
        if parts and parts[-1].startswith("._"):
            continue
        infos.append((info, norm, parts))
    if not infos:
        raise ValueError("ZIP-архив не содержит .fb2-файла")
    # Предпочитаем файл в корне, затем самый неглубокий; порядок детерминирован.
    infos.sort(key=lambda item: (len(item[2]), -item[0].file_size, item[1].lower()))
    target = infos[0][0]
    try:
        data = zf.read(target.filename)
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        raise ValueError(f"Не удалось прочитать .fb2 из ZIP-архива: {exc}") from exc
    return _normalize_fb2_raw(data)


def convert_to_fb2(raw: bytes, filename: str) -> str:
    """Конвертирует исходные байты любого поддерживаемого формата (вкл. FB2/FB2.ZIP) в FB2."""
    ext = Path(filename).suffix.lower()
    title = creator = None
    sections: list[etree._Element] | None = None

    if ext == ".fb2":
        return _normalize_fb2_raw(raw)
    if ext == ".zip":
        return _fb2_zip_to_fb2(raw)
    if ext in (".txt", ".text", ".md"):
        enc = FB2RepairEngine.detect_encoding(raw)
        text = raw.decode(enc if enc != "utf-8" else "utf-8-sig", errors="replace")
        sections = _txt_to_body(text)
    elif ext in (".html", ".htm", ".xhtml"):
        enc = FB2RepairEngine.detect_encoding(raw)
        html_text = raw.decode(enc if enc != "utf-8" else "utf-8-sig", errors="replace")
        sections, title = _html_to_sections(html_text)
    elif ext == ".epub":
        title, creator, sections = _epub_to_fb2(raw)
    elif ext == ".docx":
        title, creator, sections = _docx_to_fb2(raw)
    elif ext == ".rtf":
        sections = _txt_to_body(_rtf_to_text(raw))
    elif ext == ".opf":
        try:
            root = etree.fromstring(raw)
            body = root.find(f".//{F}body")
            if body is None:
                body = next(
                    (e for e in root.iter() if isinstance(e.tag, str) and local_name(e.tag) == "body"),
                    None,
                )
            if body is not None and local_name(root.tag) == "FictionBook":
                return etree.tostring(root.getroottree(), encoding="unicode", pretty_print=True)
        except Exception:
            pass
        title = creator = None
        sections = [_make_section()]
    else:
        raise ValueError(f"Неподдерживаемый формат импорта: {ext}")

    fb2 = etree.Element("FictionBook", nsmap={None: NS_FB2, "l": NS_XLINK})
    desc = etree.SubElement(fb2, f"{F}description")
    ti = etree.SubElement(desc, f"{F}title-info")
    bt = etree.SubElement(ti, f"{F}book-title")
    bt.text = title or Path(filename).stem
    au = etree.SubElement(ti, f"{F}author")
    if creator:
        c_str = creator.strip()
        if "," in c_str:
            last_name, first_name = [x.strip() for x in c_str.split(",", 1)]
        else:
            parts = c_str.split(None, 1)
            if len(parts) > 1:
                first_name, last_name = parts[0], parts[1]
            else:
                first_name, last_name = "", parts[0]
        if first_name:
            fn = etree.SubElement(au, f"{F}first-name")
            fn.text = first_name
        if last_name:
            ln = etree.SubElement(au, f"{F}last-name")
            ln.text = last_name
    body_el = etree.SubElement(fb2, f"{F}body")
    for sec in sections or []:
        body_el.append(sec)
    return etree.tostring(etree.ElementTree(fb2), encoding="unicode", pretty_print=True)


def load_file_as_fb2_xml(path: Path) -> tuple[str, str]:
    """Читает любой поддерживаемый файл и возвращает (XML в UTF-8, кодировка)."""
    p = Path(path)
    raw = p.read_bytes()
    if p.suffix.lower() in FB2_EXTS:
        enc = FB2RepairEngine.detect_encoding(raw)
        body_xml = _normalize_fb2_raw(raw)
    else:
        enc = "(импорт)"
        body_xml = convert_to_fb2(raw, p.name)
    if not body_xml.lstrip().startswith("<?xml"):
        body_xml = '<?xml version="1.0" encoding="utf-8"?>\n' + body_xml
    return body_xml, enc




# ---------------------------------------------------------------------------
# Импорт EPUB v2 (ФИО, обложка, аннотация, язык, toc.ncx) и нормализация FB2
# ---------------------------------------------------------------------------

_CONTENT_BLOCK_TAGS = {"p", "poem", "subtitle", "cite", "empty-line", "table"}
_SEC_HEADER_TAGS = {"title", "epigraph", "annotation"}

_STRUCTURAL_HEADING_RE = re.compile(
    r"^(?:(?:глава|часть|книга|том|раздел|пролог|эпилог|примечани\w*|интерлюдия|"
    r"шаг|акт|сцена|предисловие|послесловие|введение|заключение|от\s+автора|"
    r"chapter|part|book|prologue|epilogue)\b|"
    r"\d+[.)](?:\s|$)|"
    r"[IVXLC]{1,6}[.)](?:\s|$))",
    re.IGNORECASE,
)


_PATRONYMIC_RE = re.compile(r"(?:ович|евич|ич|овна|евна|ична)$", re.IGNORECASE)
_AUTHOR_PLACEHOLDERS = {
    "unknown", "unknown author", "anonymous", "неизвестен", "неизвестный", "неизвестно",
    "неизвестная", "неизвестный автор", "автор неизвестен", "автор не указан",
    "без автора", "n/a", "none", "null",
}


def _is_placeholder_author(name: str) -> bool:
    """True для пустых и шаблонных имён автора (Unknown, Неизвестный и т.п.)."""
    norm = " ".join(str(name or "").split()).strip().lower()
    if not norm or norm in _AUTHOR_PLACEHOLDERS:
        return True
    if "," in norm:
        parts = [p.strip() for p in norm.split(",") if p.strip()]
        if not parts or all(p in _AUTHOR_PLACEHOLDERS for p in parts):
            return True
    return False


def parse_author_name(creator: str) -> tuple[str, str, str]:
    """Разбирает строку автора в кортеж (first_name, middle_name, last_name)."""
    raw = " ".join(str(creator or "").split()).strip()
    if not raw:
        return "", "", ""
    if "," in raw:
        last_part, rest = [x.strip() for x in raw.split(",", 1)]
        rest = rest.replace(",", " ")
        words = rest.split()
        if not words:
            return "", "", last_part
        if len(words) == 1:
            return words[0], "", last_part
        return words[0], " ".join(words[1:]), last_part
    words = raw.split()
    if len(words) == 1:
        return "", "", words[0]
    if len(words) == 2:
        return words[0], "", words[1]
    if _PATRONYMIC_RE.search(words[1]):
        return words[0], " ".join(words[1:-1]), words[-1]
    if _PATRONYMIC_RE.search(words[-1]):
        return words[1], " ".join(words[2:]), words[0]
    return words[0], " ".join(words[1:-1]), words[-1]


def _local_name(tag) -> str:
    return etree.QName(tag).localname.lower() if isinstance(tag, str) else ""


def _resolve_zip_member(
    base_dir: str,
    href: str,
    exact_names: set[str],
    lower_map: dict[str, str | list[str]],
) -> str | None:
    """Нормализует относительный путь внутри ZIP EPUB и находит реальное имя файла."""
    from app.core.formats.epub_native.archive import is_unsafe_name

    raw_href = (href or "").split("#", 1)[0].split("?", 1)[0]
    clean = unquote(raw_href).strip().replace("\\", "/")
    if not clean or "://" in clean or clean.startswith(("data:", "mailto:")) or (len(clean) > 1 and clean[1] == ":"):
        return None
    if clean.startswith("/"):
        joined = posixpath.normpath(clean.lstrip("/"))
    elif base_dir and base_dir != ".":
        joined = posixpath.normpath(posixpath.join(base_dir, clean))
    else:
        joined = posixpath.normpath(clean)
    if joined == ".." or joined.startswith("../") or is_unsafe_name(joined):
        return None
    joined = joined.lstrip("/")
    if not joined:
        return None
    if joined in exact_names:
        return joined
    cand = lower_map.get(joined.lower())
    if isinstance(cand, list):
        return cand[0] if len(cand) == 1 else None
    return cand


def _split_container_by_targets(container: etree._Element, targets: list[etree._Element]) -> int:
    """Преобразует указанные <p> в заголовки <section><title><p>…</p></title>…"""
    if not targets:
        return 0
    target_set = set(targets)
    plan: list[tuple[etree._Element, list[etree._Element]]] = []
    cur: tuple[etree._Element, list[etree._Element]] | None = None
    for ch in list(container):
        if _local_name(ch.tag) == "p" and ch in target_set:
            cur = (ch, [])
            plan.append(cur)
        elif cur is not None:
            cur[1].append(ch)
    if not plan:
        return 0

    made = 0
    first_hp = plan[0][0]
    parent_tag = _local_name(container.tag)
    first_idx = container.index(first_hp)
    leading = [
        ch for ch in list(container)[:first_idx]
        if _local_name(ch.tag) in _CONTENT_BLOCK_TAGS
    ]

    for hp, elems in reversed(plan):
        idx = container.index(hp)
        sec = etree.Element(f"{F}section")
        title_el = etree.SubElement(sec, f"{F}title")
        tp = etree.SubElement(title_el, f"{F}p")
        tp.text = (hp.text or "").strip()
        for sub in list(hp):
            hp.remove(sub)
            tp.append(sub)
        tail_txt = (hp.tail or "").strip() if isinstance(hp.tail, str) else ""
        container.remove(hp)
        container.insert(idx, sec)
        if tail_txt:
            orphan = etree.Element(f"{F}p")
            orphan.text = tail_txt
            sec.append(orphan)
        for el in elems:
            sec.append(el)
        made += 1

    # Если перед первой выделенной главой внутри parent-секции остались <p>, изолируем их в <section>
    if parent_tag == "section" and leading and any(_local_name(c.tag) == "section" for c in container):
        pre_sec = etree.Element(f"{F}section")
        insert_pos = container.index(leading[0])
        for el in leading:
            container.remove(el)
            pre_sec.append(el)
        container.insert(insert_pos, pre_sec)
    return made


def _is_section_truly_empty(sec: etree._Element) -> bool:
    if any(ch.tag and _local_name(ch.tag) in ("image", "table") for ch in sec.iter()):
        return False
    return not "".join(sec.itertext()).strip()


def normalize_fb2_sections(root: etree._Element | None) -> int:
    """Приводит дерево секций <body> к строгой схеме FB2 2.0 без потери текста."""
    if root is None:
        return 0
    bodies = [el for el in root if _local_name(el.tag) == "body"]
    if not bodies:
        bodies = [el for el in root.iter() if _local_name(el.tag) == "body"]

    changes = 0
    for body in bodies:
        for _ in range(10):
            pass_changed = False

            # 1. Удаление полностью пустых <section> (оставляем минимум 1 в <body>)
            for sec in list(body.iter(f"{F}section")):
                parent = sec.getparent()
                if parent is None:
                    continue
                if parent is body and sum(1 for c in body if _local_name(c.tag) == "section") <= 1:
                    continue
                if _is_section_truly_empty(sec):
                    parent.remove(sec)
                    changes += 1
                    pass_changed = True

            # 2. Разворачивание пустых обёрток <section><section>...</section></section>
            for sec in list(body.iter(f"{F}section")):
                parent = sec.getparent()
                if parent is None or sec.get("id"):
                    continue
                children = list(sec)
                if not children:
                    continue
                tags = [_local_name(c.tag) for c in children]
                if not any(t in _SEC_HEADER_TAGS for t in tags) and all(t == "section" for t in tags):
                    idx = parent.index(sec)
                    for sub in children:
                        sec.remove(sub)
                        parent.insert(idx, sub)
                        idx += 1
                    parent.remove(sec)
                    changes += 1
                    pass_changed = True

            # 3. Устранение смешивания <p>/блоков и <section> внутри одного <section>
            for sec in list(body.iter(f"{F}section")):
                children = list(sec)
                has_sec = any(_local_name(c.tag) == "section" for c in children)
                has_block = any(_local_name(c.tag) in _CONTENT_BLOCK_TAGS for c in children)
                if not (has_sec and has_block):
                    continue

                header_elems: list[etree._Element] = []
                rest: list[etree._Element] = []
                in_header = True
                for ch in children:
                    tn = _local_name(ch.tag)
                    if in_header and (tn in _SEC_HEADER_TAGS or tn == "image"):
                        header_elems.append(ch)
                    else:
                        in_header = False
                        rest.append(ch)

                new_children: list[etree._Element] = list(header_elems)
                run_buf: list[etree._Element] = []
                for ch in rest:
                    if _local_name(ch.tag) == "section":
                        if run_buf:
                            sub = etree.Element(f"{F}section")
                            for b in run_buf:
                                sec.remove(b)
                                sub.append(b)
                            new_children.append(sub)
                            run_buf.clear()
                        sec.remove(ch)
                        new_children.append(ch)
                    else:
                        run_buf.append(ch)
                if run_buf:
                    sub = etree.Element(f"{F}section")
                    for b in run_buf:
                        sec.remove(b)
                        sub.append(b)
                    new_children.append(sub)

                for h in header_elems:
                    sec.remove(h)
                for item in new_children:
                    sec.append(item)
                changes += 1
                pass_changed = True

            # 4. Оборачивание прямых блоков <p>/... в <body> внутрь <section>
            b_children = list(body)
            need_wrap = any(_local_name(c.tag) in _CONTENT_BLOCK_TAGS for c in b_children)
            if need_wrap:
                rebuilt: list[etree._Element] = []
                run_buf = []
                in_header = True
                for ch in b_children:
                    tn = _local_name(ch.tag)
                    if in_header and (tn in _SEC_HEADER_TAGS or tn == "image"):
                        body.remove(ch)
                        rebuilt.append(ch)
                        continue
                    in_header = False
                    if tn == "section":
                        if run_buf:
                            sub = etree.Element(f"{F}section")
                            for b in run_buf:
                                body.remove(b)
                                sub.append(b)
                            rebuilt.append(sub)
                            run_buf.clear()
                        body.remove(ch)
                        rebuilt.append(ch)
                    else:
                        run_buf.append(ch)
                if run_buf:
                    sub = etree.Element(f"{F}section")
                    for b in run_buf:
                        body.remove(b)
                        sub.append(b)
                    rebuilt.append(sub)
                for item in rebuilt:
                    body.append(item)
                changes += 1
                pass_changed = True

            # 5. Склейка хвостовых безымянных плоских <section> к предыдущей озаглавленной плоской <section>
            containers = [body] + list(body.iter(f"{F}section"))
            for cont in containers:
                secs = [c for c in cont if _local_name(c.tag) == "section"]
                if len(secs) < 2:
                    continue
                prev_sec: etree._Element | None = None
                for cur in secs:
                    cur_tags = {_local_name(c.tag) for c in cur}
                    cur_is_flat_untitled = (
                        not cur.get("id")
                        and not (cur_tags & _SEC_HEADER_TAGS)
                        and "section" not in cur_tags
                    )
                    if cur_is_flat_untitled and prev_sec is not None:
                        prev_tags = {_local_name(c.tag) for c in prev_sec}
                        prev_eligible = (
                            "title" in prev_tags
                            and "section" not in prev_tags
                            and bool(prev_tags & _CONTENT_BLOCK_TAGS)
                        )
                        if prev_eligible:
                            for ch in list(cur):
                                cur.remove(ch)
                                prev_sec.append(ch)
                            cont.remove(cur)
                            changes += 1
                            pass_changed = True
                            continue
                    prev_sec = cur

            if not pass_changed:
                break
    return changes


def _clean_description_text(el: etree._Element) -> str:
    raw_txt = CTRL_RE.sub("", "".join(el.itertext()).strip())
    if "<" in raw_txt and ">" in raw_txt:
        try:
            doc = lxml_html.fromstring(raw_txt)
            raw_txt = " ".join("".join(doc.itertext()).split())
        except Exception:
            pass
    raw_txt = CTRL_RE.sub("", raw_txt)
    return re.sub(r"\s+", " ", raw_txt).strip()


def _detect_image_mime_and_ext(
    img_bytes: bytes,
    fallback_href: str = "",
    warnings: list[str] | None = None,
) -> tuple[str, str] | None:
    href_l = (fallback_href or "").lower()
    head = img_bytes[:512].lstrip()
    if href_l.endswith(".svg") or b"<svg" in head[:300].lower():
        return "image/svg+xml", "svg"
    try:
        im = Image.open(io.BytesIO(img_bytes))
        fmt = (im.format or "").upper()
        im.verify()
    except Exception:
        if warnings is not None:
            warnings.append(
                f"Обложка отброшена: не удалось распознать изображение ({fallback_href or 'без имени'})"
            )
        return None
    mapping = {
        "JPEG": ("image/jpeg", "jpg"),
        "PNG": ("image/png", "png"),
        "GIF": ("image/gif", "gif"),
        "WEBP": ("image/webp", "webp"),
    }
    if fmt in mapping:
        return mapping[fmt]
    ext = Path(fallback_href).suffix.lower().lstrip(".")
    if ext == "png":
        return "image/png", "png"
    return "image/jpeg", "jpg"


def _epub_to_fb2_v2(
    raw: bytes,
    fallback_title: str = "Книга",
    warnings: list[str] | None = None,
    report: list[str] | None = None,
) -> str:
    """Улучшенный конвертер EPUB -> FB2 2.0 с обложкой, аннотацией, языком, ФИО и toc.ncx."""
    warn_sink: list[str] | None = warnings if warnings is not None else report

    def _warn(msg: str) -> None:
        if warnings is not None and msg not in warnings:
            warnings.append(msg)
        if report is not None and report is not warnings and msg not in report:
            report.append(msg)

    from app.core.formats.epub_native.archive import (
        _names_are_unflagged_utf8,
        check_archive_size,
        check_epub_drm,
        is_unsafe_name,
        safe_xml_parser,
    )
    from app.core.formats.epub_native.errors import NativeEpubError

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
        if _names_are_unflagged_utf8(zf):
            zf.close()
            zf = zipfile.ZipFile(io.BytesIO(raw), metadata_encoding="utf-8")
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError(f"Повреждённый архив EPUB (ZIP не читается): {exc}") from exc

    check_archive_size(zf)
    names = [n for n in zf.namelist() if not is_unsafe_name(n)]
    exact_names = set(names)
    lower_map: dict[str, list[str]] = {}
    for n in names:
        lower_map.setdefault(n.lower(), []).append(n)

    try:
        check_epub_drm(zf, names_lower=lower_map)
    except NativeEpubError as exc:
        raise ValueError("EPUB защищён от копирования (DRM)") from exc

    def read_zip(name: str) -> bytes:
        return zf.read(name)

    opf_name = None
    cont_cands = lower_map.get("meta-inf/container.xml", [])
    container_member = cont_cands[0] if len(cont_cands) == 1 else None
    if container_member:
        try:
            cont = etree.fromstring(read_zip(container_member), parser=safe_xml_parser())
            for rf in cont.iter():
                v = rf.get("full-path")
                if v and v.lower().endswith(".opf"):
                    opf_name = _resolve_zip_member("", v, exact_names, lower_map)
                    if opf_name:
                        break
        except Exception as exc:
            _warn(f"Не удалось разобрать META-INF/container.xml: {exc}")
    if not opf_name:
        opf_cands = [n for n in names if n.lower().endswith(".opf")]
        opf_name = opf_cands[0] if opf_cands else None

    title = description = lang = None
    creators: list[str] = []
    cover_bytes: bytes | None = None
    cover_href = ""
    chapters: list[str] = []
    ncx_path: str | None = None
    items_by_id: dict[str, dict] = {}
    opf_dir = ""

    if opf_name and opf_name in exact_names:
        opf_dir = posixpath.dirname(opf_name)
        try:
            opf = etree.fromstring(read_zip(opf_name), parser=safe_xml_parser())
            cover_meta_id = ""
            for el in opf.iter():
                ln = _local_name(el.tag)
                if ln == "title" and title is None:
                    t = " ".join("".join(el.itertext()).split()).strip()
                    if t:
                        title = t
                elif ln == "creator":
                    from app.core.formats.epub_native.opf import pick_creator_name

                    c = " ".join("".join(el.itertext()).split()).strip()
                    file_as = ""
                    for attr_name, attr_val in el.attrib.items():
                        if _local_name(attr_name) == "file-as" and attr_val:
                            file_as = " ".join(str(attr_val).split()).strip()
                            break
                    chosen = pick_creator_name(c, file_as)
                    if chosen:
                        creators.append(chosen)
                elif ln == "description" and description is None:
                    d = _clean_description_text(el)
                    if d:
                        description = d
                elif ln == "language" and lang is None:
                    l_txt = " ".join("".join(el.itertext()).split()).strip()
                    if l_txt:
                        base_l = l_txt.split("-")[0].split("_")[0].strip().lower()
                        if base_l.isalpha() and 2 <= len(base_l) <= 3:
                            lang = base_l
                elif ln == "meta" and (el.get("name") or "").strip().lower() == "cover":
                    cover_meta_id = (el.get("content") or "").strip()
                elif ln == "item":
                    iid = el.get("id") or ""
                    items_by_id[iid] = {
                        "id": iid,
                        "href": el.get("href") or "",
                        "media_type": (el.get("media-type") or "").strip().lower(),
                        "properties": (el.get("properties") or "").strip().lower(),
                    }

            # Порядок spine
            spine_el = next((e for e in opf.iter() if _local_name(e.tag) == "spine"), None)
            if spine_el is not None:
                toc_id = (spine_el.get("toc") or "").strip()
                if toc_id and toc_id in items_by_id:
                    ncx_path = _resolve_zip_member(opf_dir, items_by_id[toc_id]["href"], exact_names, lower_map)
                for ir in spine_el:
                    if _local_name(ir.tag) != "itemref":
                        continue
                    idref = (ir.get("idref") or "").strip()
                    it = items_by_id.get(idref)
                    if it and it["href"]:
                        resolved = _resolve_zip_member(opf_dir, it["href"], exact_names, lower_map)
                        if resolved:
                            if resolved not in chapters:
                                chapters.append(resolved)
                        else:
                            _warn(
                                f"Глава не найдена в архиве EPUB: {it['href']} (idref={idref or 'без id'})"
                            )

            if not ncx_path:
                for it in items_by_id.values():
                    if it["media_type"] == "application/x-dtbncx+xml" or it["href"].lower().endswith(".ncx"):
                        ncx_path = _resolve_zip_member(opf_dir, it["href"], exact_names, lower_map)
                        if ncx_path:
                            break

            # Приоритет выбора обложки: (a) meta cover, (b) cover-image property, (c) image с cover в id/href
            cover_item = items_by_id.get(cover_meta_id) if cover_meta_id else None
            if not cover_item:
                cover_item = next(
                    (it for it in items_by_id.values() if "cover-image" in it["properties"].split()),
                    None,
                )
            if not cover_item:
                cover_item = next(
                    (
                        it for it in items_by_id.values()
                        if it["media_type"].startswith("image/")
                        and ("cover" in it["id"].lower() or "cover" in it["href"].lower())
                    ),
                    None,
                )
            if cover_item:
                cov_member = _resolve_zip_member(opf_dir, cover_item["href"], exact_names, lower_map)
                if cov_member:
                    cover_bytes = read_zip(cov_member)
                    cover_href = cov_member
        except Exception as exc:
            _warn(f"Не удалось разобрать OPF-манифест {opf_name}: {exc}")

    # Fallback для обложки: единственная картинка в архиве
    if cover_bytes is None:
        img_members = [n for n in names if n.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp"))]
        if len(img_members) == 1:
            cover_bytes = read_zip(img_members[0])
            cover_href = img_members[0]
        else:
            cov_cand = next((n for n in img_members if "cover" in Path(n).stem.lower()), None)
            if cov_cand:
                cover_bytes = read_zip(cov_cand)
                cover_href = cov_cand

    cover_info: tuple[str, str] | None = None
    if cover_bytes:
        cover_info = _detect_image_mime_and_ext(cover_bytes, cover_href, warn_sink)
        if cover_info is None:
            cover_bytes = None
            _warn(f"Обложка отброшена: не удалось распознать изображение ({cover_href or 'без имени'})")

    if not chapters:
        chapters = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))

    # Разбор toc.ncx
    if not ncx_path:
        ncx_cands = [n for n in names if n.lower().endswith(".ncx")]
        ncx_path = ncx_cands[0] if ncx_cands else None

    toc_labels_by_file: dict[str, list[str]] = {}
    if ncx_path and ncx_path in exact_names:
        ncx_dir = posixpath.dirname(ncx_path)
        try:
            ncx_root = etree.fromstring(read_zip(ncx_path), parser=safe_xml_parser())
            for np_el in ncx_root.findall(".//{*}navPoint"):
                nl = np_el.find("{*}navLabel")
                ct = np_el.find("{*}content")
                if nl is None or ct is None:
                    continue
                lbl = " ".join("".join(nl.itertext()).split()).strip()
                src = ct.get("src") or ""
                target_file = _resolve_zip_member(ncx_dir, src, exact_names, lower_map)
                if lbl and target_file:
                    bucket = toc_labels_by_file.setdefault(target_file, [])
                    if not bucket or bucket[-1] != lbl:
                        bucket.append(lbl)
        except Exception:
            pass

    sections: list[etree._Element] = []
    total_ch = len(chapters)
    for ch_idx, ch_name in enumerate(chapters):
        try:
            data = read_zip(ch_name)
        except KeyError:
            _warn(f"Глава не найдена в архиве EPUB: {ch_name}")
            continue
        enc = FB2RepairEngine.detect_encoding(data)
        ch_text = data.decode(enc if enc != "utf-8" else "utf-8-sig", errors="replace")
        secs, _pt = _html_to_sections(ch_text)
        secs = [s for s in secs if not _is_section_truly_empty(s)]
        if not secs:
            continue

        tmp_wrap = etree.Element(f"{F}body")
        for s in secs:
            tmp_wrap.append(s)

        expected = list(toc_labels_by_file.get(ch_name, []))
        # Собираем <p>, не входящие в <title>, с нормализованным текстом
        all_ps = [
            p for p in tmp_wrap.iter(f"{F}p")
            if not any(_local_name(a.tag) == "title" for a in p.iterancestors())
        ]
        existing_titles = {
            " ".join("".join(t.itertext()).split()).casefold()
            for t in tmp_wrap.iter(f"{F}title")
        }

        targets: list[etree._Element] = []
        cursor = 0
        for lbl in expected:
            key = lbl.casefold()
            if key in existing_titles:
                continue
            for idx_p in range(cursor, len(all_ps)):
                ptxt = " ".join("".join(all_ps[idx_p].itertext()).split()).casefold()
                if ptxt == key:
                    targets.append(all_ps[idx_p])
                    cursor = idx_p + 1
                    break

        # В конце книги первый абзац «Примечания» / «Примечания и сноски» также считаем заголовком
        if ch_idx >= max(0, total_ch - 3) and all_ps:
            first_p = all_ps[0]
            first_txt = " ".join("".join(first_p.itertext()).split()).casefold()
            if first_txt in ("примечания", "примечания и сноски") and first_p not in targets and first_txt not in existing_titles:
                targets.append(first_p)

        if targets:
            for container in [tmp_wrap] + list(tmp_wrap.iter(f"{F}section")):
                _split_container_by_targets(container, targets)

        sections.extend(list(tmp_wrap))

    if not sections:
        raise ValueError("В EPUB нет текста — книга пустая")

    # Сборка <FictionBook> в порядке строгой схемы FB2 2.0
    fb2 = etree.Element("FictionBook", nsmap={None: NS_FB2, "l": NS_XLINK})
    desc = etree.SubElement(fb2, f"{F}description")
    ti = etree.SubElement(desc, f"{F}title-info")

    valid_creators = [c for c in creators if not _is_placeholder_author(c)]
    if not valid_creators:
        valid_creators = [""]
    for cr in valid_creators:
        au = etree.SubElement(ti, f"{F}author")
        first_n, middle_n, last_n = parse_author_name(cr)
        if first_n:
            etree.SubElement(au, f"{F}first-name").text = first_n
        if middle_n:
            etree.SubElement(au, f"{F}middle-name").text = middle_n
        if last_n or not (first_n or middle_n):
            etree.SubElement(au, f"{F}last-name").text = last_n

    etree.SubElement(ti, f"{F}book-title").text = title or fallback_title

    if description:
        ann = etree.SubElement(ti, f"{F}annotation")
        etree.SubElement(ann, f"{F}p").text = CTRL_RE.sub("", description)

    cover_id = ""
    if cover_bytes and cover_info:
        mime, ext = cover_info
        cover_id = f"cover.{ext}"
        cp = etree.SubElement(ti, f"{F}coverpage")
        im_el = etree.SubElement(cp, f"{F}image")
        im_el.set(L_HREF, f"#{cover_id}")

    if lang:
        etree.SubElement(ti, f"{F}lang").text = lang

    body_el = etree.SubElement(fb2, f"{F}body")
    for sec in sections:
        body_el.append(sec)

    normalize_fb2_sections(fb2)

    if cover_bytes and cover_info and cover_id:
        mime, _ext = cover_info
        b64_raw = base64.b64encode(cover_bytes).decode("ascii")
        b64_wrapped = "\n" + "\n".join(textwrap.wrap(b64_raw, 76)) + "\n"
        bin_el = etree.SubElement(fb2, f"{F}binary", id=cover_id)
        bin_el.set("content-type", mime)
        bin_el.text = b64_wrapped

    return etree.tostring(etree.ElementTree(fb2), encoding="unicode", pretty_print=True)


def convert_to_fb2_v2(raw: bytes, filename: str) -> str:
    """Конвертер Studio v2: для EPUB использует _epub_to_fb2_v2, иначе core.convert_to_fb2."""
    if Path(filename).suffix.lower() == ".epub":
        return _epub_to_fb2_v2(raw, fallback_title=Path(filename).stem)
    return convert_to_fb2(raw, filename)


def load_file_as_fb2_xml_v2(path: Path) -> tuple[str, str]:
    """Читает любой поддерживаемый файл для Studio v2 (XML UTF-8, кодировка)."""
    from app.core.formats._staging import win_long_path

    p = Path(path)
    raw = win_long_path(p).read_bytes()
    if p.suffix.lower() in FB2_EXTS:
        enc = FB2RepairEngine.detect_encoding(raw)
        body_xml = _normalize_fb2_raw(raw)
    else:
        enc = "(импорт)"
        body_xml = convert_to_fb2_v2(raw, p.name)
    if not body_xml.lstrip().startswith("<?xml"):
        body_xml = '<?xml version="1.0" encoding="utf-8"?>\n' + body_xml
    return body_xml, enc




_PROTECTED_ANCESTORS = {"poem", "stanza", "v", "table", "binary", "subtitle", "code"}
_NON_EDITABLE_P_ANCESTORS = {"title", "description"} | _PROTECTED_ANCESTORS
_PROOFREAD_SKIP_ANCESTORS = {
    "title", "description", "annotation", "epigraph", "cite", "note",
} | _PROTECTED_ANCESTORS
_TYPOGRAPHY_SKIP_ANCESTORS = {"epigraph", "cite", "note"} | _PROTECTED_ANCESTORS


def _is_protected_paragraph(p) -> bool:
    """True для абзацев внутри стихов, таблиц и прочих защищённых структур."""
    return any(_local_name(a.tag) in _PROTECTED_ANCESTORS for a in p.iterancestors())

_TOKEN_RE = re.compile(r"[А-Яа-яЁёA-Za-z0-9]+(?:-[А-Яа-яЁёA-Za-z0-9]+)*[,.;:!?…»)\"”]*|[^\w\s]+|\s+")


def get_section_title(el: etree._Element | None) -> str:
    """Возвращает заголовок ближайшей секции для группировки правок."""
    if el is None:
        return "Общее"
    for anc in el.iterancestors():
        ln = _local_name(anc.tag)
        if ln == "section":
            for ch in anc:
                if _local_name(ch.tag) == "title":
                    txt = pv.extract_title_text(ch)
                    if txt:
                        return txt[:80]
        elif ln == "description":
            return "Метаданные"
        elif ln == "body":
            b_name = (anc.get("name") or "").strip().lower()
            if b_name == "notes":
                return "Примечания"
            return "Вступление"
    return "Общее"


def build_paragraph_context_map(root: etree._Element | None) -> dict[etree._Element, dict]:
    """Строит карту p_idx, заголовка главы и соседних строк для каждого редактируемого <p>."""
    if root is None:
        return {}
    paras = iter_editable_paragraphs(root)
    chapters = [get_section_title(p) for p in paras]
    texts = [" ".join("".join(p.itertext()).split()).strip() for p in paras]
    total = len(paras)
    ctx_map: dict[etree._Element, dict] = {}
    for idx, p in enumerate(paras):
        ch = chapters[idx]
        prev_txt = texts[idx - 1][:140] if idx > 0 and chapters[idx - 1] == ch else ""
        next_txt = texts[idx + 1][:140] if idx + 1 < total and chapters[idx + 1] == ch else ""
        ctx_map[p] = {
            "p_idx": idx,
            "chapter": ch,
            "context_before": prev_txt,
            "context_after": next_txt,
            "native_ref": p.get("{urn:fb2repair:native}ref") or "",
        }
    return ctx_map


def iter_editable_paragraphs(root: etree._Element | None) -> list[etree._Element]:
    """Возвращает чистые текстовые <p> внутри <body> (без title/description/code и вложенных тегов)."""
    if root is None:
        return []
    out: list[etree._Element] = []
    bodies = [el for el in root if _local_name(el.tag) == "body"]
    if not bodies:
        bodies = [el for el in root.iter() if _local_name(el.tag) == "body"]
    for body in bodies:
        for p in body.iter(f"{F}p"):
            if list(p):
                continue
            if any(_local_name(a.tag) in _NON_EDITABLE_P_ANCESTORS for a in p.iterancestors()):
                continue
            out.append(p)
    return out


_DIFF_WS_MARKERS = {
    " ": ("·", "ws-space", "Пробел"),
    "\t": ("⇥", "ws-tab", "Табуляция"),
    "\n": ("↵", "ws-newline", "Перевод строки"),
    "\u00a0": ("⍽", "ws-nbsp", "Неразрывный пробел"),
}


def _render_diff_segment(text: str, mark_class: str) -> str:
    """Экранирует изменённый фрагмент и делает пробельные символы видимыми."""
    if not text:
        return ""
    out: list[str] = []
    buf: list[str] = []
    # Одиночный обычный пробел внутри изменённого текста со словами — норма,
    # маркер «·» на каждом слове превращает абзац в шум. Помечаем пробел,
    # только если сегмент состоит из одних пробелов или пробелов подряд ≥ 2.
    has_words = any(not c.isspace() for c in text)
    chars = [c for c in text if c != "\r"]

    def flush() -> None:
        if buf:
            out.append(html.escape("".join(buf)))
            buf.clear()

    for pos, ch in enumerate(chars):
        marker = _DIFF_WS_MARKERS.get(ch)
        if marker is not None and ch == " " and has_words:
            prev_sp = pos > 0 and chars[pos - 1] == " "
            next_sp = pos + 1 < len(chars) and chars[pos + 1] == " "
            if not (prev_sp or next_sp):
                marker = None
        if marker is None:
            buf.append(ch)
            continue
        flush()
        glyph, cls, title = marker
        out.append(
            f'<span class="diff-ws {cls}" title="{title}" aria-label="{title}">{glyph}</span>'
        )
        if ch == "\n":
            out.append("\n")
    flush()
    body = "".join(out)
    return f'<mark class="{mark_class}">{body}</mark>' if body else ""


def render_inline_word_diff(old_text: str, new_text: str) -> tuple[str, str]:
    """Строит безопасный экранированный HTML с пословной подсветкой <mark class='w-del'/'w-ins'>."""
    old_toks = _TOKEN_RE.findall(old_text or "")
    new_toks = _TOKEN_RE.findall(new_text or "")
    sm = difflib.SequenceMatcher(None, old_toks, new_toks, autojunk=False)
    b_parts: list[str] = []
    a_parts: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        old_raw = "".join(old_toks[i1:i2])
        new_raw = "".join(new_toks[j1:j2])
        if tag == "equal":
            b_parts.append(html.escape(old_raw))
            a_parts.append(html.escape(new_raw))
        elif tag == "replace":
            if old_raw:
                b_parts.append(_render_diff_segment(old_raw, "w-del"))
            if new_raw:
                a_parts.append(_render_diff_segment(new_raw, "w-ins"))
        elif tag == "delete" and old_raw:
            b_parts.append(_render_diff_segment(old_raw, "w-del"))
        elif tag == "insert" and new_raw:
            a_parts.append(_render_diff_segment(new_raw, "w-ins"))
    return "".join(b_parts), "".join(a_parts)


# ---------------------------------------------------------------------------
# HTML-рендер книги и обложки для WebView2
# ---------------------------------------------------------------------------

def _lname(tag) -> str:
    return tag.split("}")[-1].lower() if isinstance(tag, str) else ""


def extract_cover_data_url(root: etree._Element | None) -> str | None:
    """Извлекает обложку книги из <coverpage>/<binary> как data-URL для <img>."""
    if root is None:
        return None
    target_id = ""
    cp = pv._find_first_local(root, "coverpage")
    if cp is not None:
        for el in cp.iter():
            if _lname(el.tag) == "image":
                href = el.get(L_HREF) or el.get("href") or ""
                if href:
                    target_id = href.lstrip("#")
                    break

    binaries = [el for el in root.iter() if _lname(el.tag) == "binary"]
    chosen = None
    for b in binaries:
        bid = (b.get("id") or "").strip()
        if target_id and bid == target_id:
            chosen = b
            break
    if chosen is None and binaries:
        for b in binaries:
            ct = (b.get("content-type") or "").lower()
            if ct.startswith("image/"):
                chosen = b
                break
    if chosen is None:
        return None

    b64 = re.sub(r"\s+", "", "".join(chosen.itertext()))
    if not b64 or b64.startswith(pv.BINARY_PLACEHOLDER_PREFIX):
        return None
    mime = (chosen.get("content-type") or "image/jpeg").strip()
    if not mime.startswith("image/"):
        mime = "image/jpeg"
    return f"data:{mime};base64,{b64}"


def _render_inline_html(el: etree._Element) -> str:
    parts: list[str] = []
    if el.text:
        parts.append(html.escape(el.text))
    for ch in el:
        tag = _lname(ch.tag)
        inner = _render_inline_html(ch)
        if tag in ("strong", "b"):
            parts.append(f"<strong>{inner}</strong>")
        elif tag in ("emphasis", "i"):
            parts.append(f"<em>{inner}</em>")
        elif tag == "code":
            parts.append(f"<code>{inner}</code>")
        elif tag == "a":
            parts.append(f'<span class="book-link">{inner}</span>')
        elif tag == "image":
            href = (ch.get(L_HREF) or ch.get("href") or "иллюстрация").lstrip("#")
            parts.append(f'<span class="img-chip">[{html.escape(href)}]</span>')
        else:
            parts.append(inner)
        if isinstance(ch.tail, str) and ch.tail:
            parts.append(html.escape(ch.tail))
    return "".join(parts)


def _walk_html(
    container: etree._Element,
    chunks: list[str],
    depth: int = 0,
    editable_map: dict[int, int] | None = None,
) -> None:
    for ch in container:
        tag = _lname(ch.tag)
        if tag == "section":
            _walk_html(ch, chunks, depth + 1, editable_map)
        elif tag == "title":
            h_lvl = "h2" if depth <= 1 else ("h3" if depth == 2 else "h4")
            raw_txt = pv.extract_title_text(ch)
            if raw_txt:
                ds = html.escape(raw_txt[:55], quote=True)
                chunks.append(f'<{h_lvl} class="book-h" data-search="{ds}">{html.escape(raw_txt)}</{h_lvl}>')
        elif tag == "subtitle":
            raw_txt = " ".join("".join(ch.itertext()).split())
            if raw_txt:
                ds = html.escape(raw_txt[:55], quote=True)
                chunks.append(f'<h4 class="book-sub" data-search="{ds}">{html.escape(raw_txt)}</h4>')
        elif tag in ("epigraph", "cite"):
            inner_p = []
            for sub in ch:
                if _lname(sub.tag) in ("p", "text-author"):
                    txt = " ".join("".join(sub.itertext()).split())
                    if txt:
                        p_idx = editable_map.get(sub) if editable_map and _lname(sub.tag) == "p" else None
                        p_attr = f' data-p-idx="{p_idx}" class="cmp-editable"' if p_idx is not None else ""
                        inner_p.append(f"<p{p_attr}>{html.escape(txt)}</p>")
            if inner_p:
                chunks.append(f'<blockquote class="book-quote">{"".join(inner_p)}</blockquote>')
        elif tag == "poem":
            lines = []
            for stz in ch:
                if _lname(stz.tag) == "stanza":
                    st_lines = []
                    for v in stz:
                        if _lname(v.tag) == "v":
                            t = " ".join("".join(v.itertext()).split())
                            if t:
                                st_lines.append(html.escape(t))
                    if st_lines:
                        lines.append("<br>".join(st_lines))
            if lines:
                chunks.append(f'<div class="book-poem">{"<div class=stanza-gap></div>".join(lines)}</div>')
        elif tag == "p":
            raw_txt = " ".join("".join(ch.itertext()).split())
            ds = html.escape(raw_txt[:55], quote=True)
            p_idx = editable_map.get(ch) if editable_map else None
            p_attr = f' data-p-idx="{p_idx}"' if p_idx is not None else ""
            cls = "book-p cmp-editable" if p_idx is not None else "book-p"
            chunks.append(f'<p class="{cls}"{p_attr} data-search="{ds}">{_render_inline_html(ch)}</p>')
        elif tag == "empty-line":
            chunks.append('<div class="book-spacer"></div>')
        elif tag == "image":
            href = (ch.get(L_HREF) or ch.get("href") or "иллюстрация").lstrip("#")
            chunks.append(f'<div class="book-img-placeholder">Иллюстрация: {html.escape(href)}</div>')
        elif tag == "note":
            nid = (ch.get("id") or "").strip()
            chunks.append('<div class="book-note">')
            if nid:
                chunks.append(f'<span class="note-id">[{html.escape(nid)}]</span> ')
            _walk_html(ch, chunks, depth, editable_map)
            chunks.append("</div>")


def render_fb2_html(root: etree._Element | None) -> str:
    """Рендерит дерево FB2 в безопасный HTML для читалки WebView2."""
    if root is None:
        return '<p class="book-muted">Невозможно отобразить предпросмотр: XML пуст или повреждён.</p>'

    editable_map = {p: idx for idx, p in enumerate(iter_editable_paragraphs(root))}
    chunks: list[str] = []
    meta = pv.extract_metadata(root)
    cover_url = extract_cover_data_url(root)
    author_full = " ".join(p for p in (meta["first_name"], meta["last_name"]) if p).strip()
    author_display = normalize_author_display(author_full) if author_full else ""

    if cover_url or meta["title"] or author_display or meta["annotation"]:
        chunks.append('<header class="book-header">')
        if cover_url:
            chunks.append(f'<img class="book-cover" src="{cover_url}" alt="Обложка">')
        chunks.append('<div class="book-header-meta">')
        if meta["title"]:
            ds = html.escape(meta["title"][:55], quote=True)
            chunks.append(f'<h1 class="book-title" data-search="{ds}">{html.escape(meta["title"])}</h1>')
        if author_display:
            ds = html.escape(author_display[:55], quote=True)
            chunks.append(f'<div class="book-author" data-search="{ds}">{html.escape(author_display)}</div>')
        if meta["annotation"]:
            ds = html.escape(meta["annotation"][:50], quote=True)
            chunks.append(
                f'<div class="book-annotation" data-search="{ds}">{html.escape(meta["annotation"])}</div>'
            )
        chunks.append("</div></header>")

    bodies = [el for el in root if _lname(el.tag) == "body"]
    if not bodies:
        bodies = [el for el in root.iter() if _lname(el.tag) == "body"]

    for idx, body in enumerate(bodies):
        bname = (body.get("name") or "").strip().lower()
        if bname == "notes" or idx > 0:
            chunks.append('<h3 class="book-notes-hdr">Примечания и сноски</h3>')
        _walk_html(body, chunks, depth=0, editable_map=editable_map)

    if not chunks:
        return '<p class="book-muted">В книге пока нет содержимого в &lt;body&gt;.</p>'
    return "\n".join(chunks)


def _extract_compare_blocks(
    root: etree._Element | None,
    editable_map: dict,
) -> list[tuple[str, str, int | None]]:
    """Извлекает линейную последовательность блоков (kind, text, editable_p_idx) для сравнения До/После."""
    if root is None:
        return []
    blocks: list[tuple[str, str, int | None]] = []
    meta = pv.extract_metadata(root)
    ti = root.find(f".//{F}title-info")
    mid = ""
    if ti is not None:
        au = ti.find(f"{F}author")
        if au is not None:
            mid = (au.findtext(f"{F}middle-name") or "").strip()
    author_full = " ".join(p for p in (meta["first_name"], mid, meta["last_name"]) if p).strip()
    if meta["title"]:
        blocks.append(("h-title", meta["title"], None))
    if author_full:
        blocks.append(("sub", normalize_author_display(author_full), None))
    if meta["annotation"]:
        blocks.append(("quote", meta["annotation"], None))

    def walk_cmp(container: etree._Element) -> None:
        for ch in container:
            tag = _lname(ch.tag)
            if tag == "section":
                walk_cmp(ch)
            elif tag == "title":
                txt = pv.extract_title_text(ch)
                if txt:
                    blocks.append(("h", txt, None))
            elif tag == "subtitle":
                txt = " ".join("".join(ch.itertext()).split())
                if txt:
                    blocks.append(("sub", txt, None))
            elif tag in ("epigraph", "cite"):
                for sub in ch:
                    if _lname(sub.tag) in ("p", "text-author"):
                        txt = " ".join("".join(sub.itertext()).split())
                        if txt:
                            blocks.append(("quote", txt, editable_map.get(sub)))
            elif tag == "poem":
                lines = []
                for v in ch.iter():
                    if _lname(v.tag) == "v":
                        t = " ".join("".join(v.itertext()).split())
                        if t:
                            lines.append(t)
                if lines:
                    blocks.append(("poem", " / ".join(lines), None))
            elif tag == "p":
                txt = " ".join("".join(ch.itertext()).split())
                if txt:
                    blocks.append(("p", txt, editable_map.get(ch)))
            elif tag == "note":
                nid = (ch.get("id") or "").strip()
                ntxt = " ".join("".join(ch.itertext()).split())
                if ntxt:
                    lbl = f"[{nid}] {ntxt}" if nid else ntxt
                    blocks.append(("note", lbl, None))

    bodies = [el for el in root if _lname(el.tag) == "body"]
    if not bodies:
        bodies = [el for el in root.iter() if _lname(el.tag) == "body"]
    for b in bodies:
        walk_cmp(b)
    return blocks


def _plural_paragraphs_ru(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "абзац"
    if 2 <= (n % 10) <= 4 and not (12 <= (n % 100) <= 14):
        return "абзаца"
    return "абзацев"


def _plural_lines_ru(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "строка"
    if 2 <= (n % 10) <= 4 and not (12 <= (n % 100) <= 14):
        return "строки"
    return "строк"


def _cmp_norm(text: str) -> str:
    """Только буквы и цифры в нижнем регистре: сравнение «с точностью до склейки»."""
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


_GLUE_MAX_LINES = 40
_GLUE_VISIBLE_LINES = 6


def _find_glue_group(olds: list, start: int, new_block) -> int | None:
    """Если новый абзац — склейка ≥2 подряд идущих старых, вернуть конец группы."""
    target = _cmp_norm(new_block[1])
    if len(target) < 2:
        return None
    acc = ""
    limit = min(len(olds), start + _GLUE_MAX_LINES)
    for k in range(start, limit):
        if olds[k][0] != "p":
            return None
        acc += _cmp_norm(olds[k][1])
        if k == start:
            continue
        if acc == target:
            return k + 1
        if len(acc) > len(target) + max(6, len(target) // 20):
            return None
        if abs(len(acc) - len(target)) <= max(6, len(target) // 20) and len(target) <= 4000:
            sm = difflib.SequenceMatcher(None, acc, target, autojunk=False)
            if sm.real_quick_ratio() >= 0.96 and sm.quick_ratio() >= 0.96 and sm.ratio() >= 0.96:
                return k + 1
    return None


def _render_glue_left(lines: list[str]) -> str:
    """Склеенные строки столбиком, на стыках маркер ↵; длинные группы сворачиваются."""
    marker = '<span class="cmp-join" title="Перевод строки">↵</span>'

    def one(text: str, last: bool) -> str:
        return f'<span class="cmp-line">{html.escape(text)}{"" if last else marker}</span>'

    n = len(lines)
    if n <= _GLUE_VISIBLE_LINES:
        return "".join(one(t, i == n - 1) for i, t in enumerate(lines))
    head, tail = lines[:3], lines[-2:]
    hidden = n - len(head) - len(tail)
    parts = [one(t, False) for t in head]
    parts.append(f'<span class="cmp-more">… ещё {hidden} {_plural_lines_ru(hidden)} …</span>')
    parts.extend(one(t, i == len(tail) - 1) for i, t in enumerate(tail))
    return "".join(parts)


def build_book_compare_html(
    orig_root: etree._Element | None,
    curr_root: etree._Element | None,
    *,
    live_light: bool = False,
) -> dict:
    """Строит синхронное построчное сравнение «Старая книга (До) / Новая книга (После)»."""
    if curr_root is None:
        return {"html": "", "changed_count": 0, "total_rows": 0, "is_light": False}
    if orig_root is None:
        orig_root = curr_root

    editable_map = {p: idx for idx, p in enumerate(iter_editable_paragraphs(curr_root))}
    orig_blocks = _extract_compare_blocks(orig_root, {})
    curr_blocks = _extract_compare_blocks(curr_root, editable_map)

    orig_texts = [b[1] for b in orig_blocks]
    curr_texts = [b[1] for b in curr_blocks]
    sm = difflib.SequenceMatcher(None, orig_texts, curr_texts, autojunk=False)

    # Элемент: (старый блок, новый блок, склеенные старые блоки | None).
    aligned: list[tuple] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                aligned.append((orig_blocks[i1 + k], curr_blocks[j1 + k], None))
        elif tag == "replace":
            olds = orig_blocks[i1:i2]
            oi = 0
            for nb in curr_blocks[j1:j2]:
                if oi >= len(olds):
                    aligned.append((None, nb, None))
                    continue
                k_end = _find_glue_group(olds, oi, nb)
                if k_end is not None:
                    group = olds[oi:k_end]
                    aligned.append((group[0], nb, group))
                    oi = k_end
                else:
                    aligned.append((olds[oi], nb, None))
                    oi += 1
            for ob in olds[oi:]:
                aligned.append((ob, None, None))
        elif tag == "delete":
            for k in range(i1, i2):
                aligned.append((orig_blocks[k], None, None))
        elif tag == "insert":
            for k in range(j1, j2):
                aligned.append((None, curr_blocks[k], None))

    n_rows = len(aligned)
    changed_flags = []
    for old_b, new_b, _glue in aligned:
        if old_b is None or new_b is None:
            changed_flags.append(True)
        elif old_b[0] != new_b[0] or old_b[1] != new_b[1]:
            changed_flags.append(True)
        else:
            changed_flags.append(False)

    changed_indices = [idx for idx, fl in enumerate(changed_flags) if fl]
    changed_count = len(changed_indices)

    context_flags = [False] * n_rows
    for ci in changed_indices:
        for nb in range(max(0, ci - 2), min(n_rows, ci + 3)):
            if not changed_flags[nb]:
                context_flags[nb] = True

    is_light = bool(live_light and n_rows > 400 and changed_count > 0)
    out: list[str] = []
    chg_seq = 0
    hidden_run = 0

    def _flush_gap(always_show: bool) -> None:
        nonlocal hidden_run
        if hidden_run > 0:
            cls = "cmp-gap is-live-gap" if always_show else "cmp-gap"
            out.append(
                f'<div class="{cls}" title="Нажмите, чтобы показать всю книгу">'
                f'··· {hidden_run} {_plural_paragraphs_ru(hidden_run)} без изменений ···</div>'
            )
            hidden_run = 0

    def _cell_cls(kind: str) -> str:
        if kind in ("h", "h-title"):
            return "cmp-k-h"
        if kind == "sub":
            return "cmp-k-sub"
        if kind == "quote":
            return "cmp-k-quote"
        if kind == "poem":
            return "cmp-k-poem"
        if kind == "note":
            return "cmp-k-note"
        return "cmp-k-p"

    for row_idx, (old_b, new_b, glue) in enumerate(aligned):
        is_chg = changed_flags[row_idx]
        is_ctx = context_flags[row_idx]
        if not is_chg and not is_ctx:
            hidden_run += 1
            if is_light:
                continue
        else:
            _flush_gap(always_show=is_light)

        # Полный пропуск только для is_light (когда отфильтрованы unchanged без контекста)
        if old_b is not None and new_b is not None:
            o_kind, o_txt, _ = old_b
            n_kind, n_txt, p_idx = new_b
            badge = '<span class="cmp-badge">Заголовок главы</span> ' if (o_kind != n_kind and n_kind == "h") else ""
            if glue:
                left_inner = _render_glue_left([g[1] for g in glue])
                joined = " ".join(g[1] for g in glue)
                if _cmp_norm(joined) == _cmp_norm(n_txt):
                    right_inner = html.escape(n_txt)
                else:
                    _lh, right_inner = render_inline_word_diff(joined, n_txt)
                badge += (
                    f'<span class="cmp-badge cmp-badge-glue">'
                    f'Склеено {len(glue)} {_plural_lines_ru(len(glue))}</span> '
                )
            elif o_txt != n_txt:
                left_inner, right_inner = render_inline_word_diff(o_txt, n_txt)
            else:
                left_inner = html.escape(o_txt)
                right_inner = html.escape(n_txt)
            left_cls = f"cmp-cell cmp-left {_cell_cls(o_kind)}"
            right_cls = f"cmp-cell cmp-right {_cell_cls(n_kind)}"
            search_src = n_txt[:55]
        elif old_b is not None:
            o_kind, o_txt, _ = old_b
            p_idx = None
            left_inner = f'<mark class="w-del">{html.escape(o_txt)}</mark>'
            right_inner = '<span class="cmp-empty">— удалено / склеено —</span>'
            badge = ""
            left_cls = f"cmp-cell cmp-left {_cell_cls(o_kind)}"
            right_cls = "cmp-cell cmp-right cmp-empty-cell"
            search_src = o_txt[:55]
        else:
            assert new_b is not None
            n_kind, n_txt, p_idx = new_b
            left_inner = '<span class="cmp-empty">— добавлено —</span>'
            right_inner = f'<mark class="w-ins">{html.escape(n_txt)}</mark>'
            badge = '<span class="cmp-badge">Заголовок главы</span> ' if n_kind == "h" else ""
            left_cls = "cmp-cell cmp-left cmp-empty-cell"
            right_cls = f"cmp-cell cmp-right {_cell_cls(n_kind)}"
            search_src = n_txt[:55]

        ds = html.escape(search_src, quote=True)
        p_attr = f' data-p-idx="{p_idx}"' if p_idx is not None else ""
        if p_idx is not None:
            right_cls += " cmp-editable"

        if is_chg:
            row_cls = "cmp-row is-changed"
            chg_attr = f' data-change-idx="{chg_seq}"'
            chg_seq += 1
        elif is_ctx:
            row_cls = "cmp-row is-unchanged is-context"
            chg_attr = ""
        else:
            row_cls = "cmp-row is-unchanged"
            chg_attr = ""

        out.append(
            f'<div class="{row_cls}"{chg_attr}>'
            f'<div class="{left_cls}">{left_inner}</div>'
            f'<div class="{right_cls}"{p_attr} data-search="{ds}">{badge}{right_inner}</div>'
            f'</div>'
        )

    _flush_gap(always_show=is_light)
    return {
        "html": "".join(out),
        "changed_count": changed_count,
        "total_rows": n_rows,
        "is_light": is_light,
    }


# ---------------------------------------------------------------------------
# Адаптер BookDocument для FB2 / .fb2.zip / импортируемых форматов
# ---------------------------------------------------------------------------

from . import xsd as _xsd


class FB2Document(BookDocument):
    """Документ книги поверх текущего lxml-дерева FB2 (поведение не меняется)."""

    format_id = "fb2"

    def __init__(self, source_path, xml_text: str, root, source_encoding: str = ""):
        self.path = Path(source_path)
        self._xml_text = str(xml_text or "")
        self._root = root
        self.source_encoding = str(source_encoding or "")

    @classmethod
    def load(cls, path) -> "FB2Document":
        xml_text, enc = load_file_as_fb2_xml_v2(Path(path))
        parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
        root = etree.parse(io.BytesIO(str(xml_text).encode("utf-8")), parser).getroot()
        if root is None:
            raise ValueError("Документ не читается как XML — файл повреждён")
        root_name = local_name(root.tag)
        if root_name != "FictionBook":
            raise ValueError(f"Это не книга FB2: корневой элемент файла — {root_name}")
        return cls(Path(path), str(xml_text), root, enc)

    @property
    def root(self):
        return self._root

    def xml_with_encoding(self) -> tuple[str, str]:
        return self._xml_text, self.source_encoding

    @property
    def xml_text(self) -> str:
        return self._xml_text

    def to_xml(self) -> str:
        text = etree.tostring(
            self._root.getroottree(), encoding="utf-8", xml_declaration=True, pretty_print=True
        ).decode("utf-8")
        text = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', text, count=1)
        if not text.startswith("<?xml"):
            text = '<?xml version="1.0" encoding="utf-8"?>\n' + text
        return text

    def metadata(self) -> dict[str, str]:
        meta = dict(pv.extract_metadata(self._root))
        lang_el = None
        for el in self._root.iter():
            if _local_name(el.tag) == "lang":
                lang_el = el
                break
        meta["lang"] = " ".join("".join(lang_el.itertext()).split()).strip() if lang_el is not None else ""
        meta.setdefault("title", "")
        meta.setdefault("first_name", "")
        meta.setdefault("last_name", "")
        meta.setdefault("annotation", "")
        return meta

    def iter_paragraphs(self) -> list[ParagraphInfo]:
        ctx_map = build_paragraph_context_map(self._root)
        out: list[ParagraphInfo] = []
        for el, info in sorted(ctx_map.items(), key=lambda kv: kv[1].get("p_idx", 0)):
            out.append(
                ParagraphInfo(
                    index=int(info.get("p_idx", len(out))),
                    text=" ".join("".join(el.itertext()).split()).strip(),
                    chapter=str(info.get("chapter") or ""),
                )
            )
        return out

    def apply_edits(self, edits) -> int:
        paras = iter_editable_paragraphs(self._root)
        applied = 0
        for edit in edits or []:
            if hasattr(edit, "to_dict"):
                edit = edit.to_dict()
            if not isinstance(edit, dict):
                continue
            p_idx = edit.get("p_idx")
            if p_idx is None:
                continue
            try:
                p_idx = int(p_idx)
            except (TypeError, ValueError):
                continue
            if not (0 <= p_idx < len(paras)):
                continue
            el = paras[p_idx]
            before = str(edit.get("span_before") or edit.get("before") or "")
            after = str(edit.get("span_after") or edit.get("after") or "")
            new_text = str(edit.get("new_text") or edit.get("text") or "")
            cur = "".join(el.itertext()) if list(el) else (el.text or "")
            if before and cur.count(before) == 1 and after:
                if list(el):
                    continue
                el.text = cur.replace(before, after, 1)
                applied += 1
            elif new_text and not list(el):
                el.text = new_text
                applied += 1
        if applied:
            self._xml_text = self.to_xml()
        return applied

    def validate(self) -> ValidationResult:
        ok, xml_text, errors, fixed, _actions = _xsd.validate_or_fix_xml(
            self.to_xml(), fallback_title=self.metadata().get("title", "")
        )
        return ValidationResult(ok=bool(ok), errors=tuple(errors or ()), fixed=bool(fixed))

    def save(self, target):
        result = _xsd.write_fb2_file(
            self.to_xml(), Path(target), fallback_title=self.metadata().get("title", "")
        )
        if getattr(result, "xml_text", ""):
            self._xml_text = str(result.xml_text)
        return result
