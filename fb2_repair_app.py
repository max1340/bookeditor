# -*- coding: utf-8 -*-
"""
FB2 Repair Studio — гибридная починка вёрстки и XML-разметки FictionBook 2.0.

Детерминированный слой (lxml) + локальная LLM через OpenAI-совместимый API
(Atomic Chat / LM Studio / Ollama). Обновлённый монохромный интерфейс на
customtkinter с плавными анимациями, интерактивным лайв-превью редактирования
и импортом FB2 / FB2.ZIP / TXT / HTML / EPUB / DOCX / RTF / OPF.
"""

from __future__ import annotations

import io
import json
import logging
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from tkinter import filedialog
from urllib.parse import urlsplit, urlunsplit

import charset_normalizer
import customtkinter as ctk
from lxml import etree, html as lxml_html
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    OpenAI,
    PermissionDeniedError,
)

from fb2_preview import LivePreviewPanel
from ui_components import (
    ACCENT,
    ACCENT_HOVER,
    BG_CARD,
    BG_MAIN,
    BG_SUBTLE,
    BORDER,
    BORDER_ACTIVE,
    DEFAULT_BASE_URL,
    ERR_BG,
    ERR_RED,
    INK_CHIP,
    NEUTRAL,
    NEUTRAL_HOVER,
    NEUTRAL_TEXT,
    OK_BG,
    OK_GREEN,
    SERVER_PRESETS,
    TXT_MAIN,
    TXT_SECOND,
    AnimatedProgressBar,
    AnimatedStatCard,
    GlobalProgressBanner,
    SettingsStore,
    StatusBadge,
    install_clipboard_support,
)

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
}

MONO_FONT = ("Consolas", 12)


def local_name(tag) -> str:
    """Локальное имя элемента без пространства имён."""
    if isinstance(tag, str) and tag.startswith(F):
        return tag[len(F):]
    return str(tag).split("}")[-1]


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
        return "auth", "Ошибка авторизации (401/403): проверьте API-ключ"

    if (
        isinstance(exc, (APIConnectionError, APITimeoutError))
        or any(tok in tname for tok in ("connection", "timeout"))
        or any(tok in msg_low for tok in ("connection", "timed out", "refused"))
    ):
        return "connection", "Сервер недоступен — режим lxml"

    if isinstance(exc, ValueError) and "модел" in msg_low:
        return "empty", str(exc)

    return "other", f"Ошибка сервера: {exc}"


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
        """Определяет кодировку: декларация XML, BOM, charset-normalizer, скоринг."""
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return "utf-16"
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
        if raw.startswith(b"\xef\xbb\xbf"):
            return "utf-8"
        try:
            raw.decode("utf-8")
            # Чистый ASCII/UTF-8 не отдаём эвристикам однобайтовых кодировок.
            return "utf-8"
        except UnicodeDecodeError:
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
        """Читает файл, чинит декларацию и управляющие символы, парсит lxml."""
        raw = Path(path).read_bytes()
        enc = self.detect_encoding(raw)
        text = raw.decode(enc if enc != "utf-8" else "utf-8-sig", errors="replace")

        if fix_encoding:
            text = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', text, count=1)
            if not text.lstrip().startswith("<?xml"):
                text = '<?xml version="1.0" encoding="utf-8"?>\n' + text
            removed = len(CTRL_RE.findall(text))
            if removed:
                self.info(f"Удалено запрещённых управляющих символов: {removed}")
                text = CTRL_RE.sub("", text)

        parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
        root = etree.parse(io.BytesIO(text.encode("utf-8")), parser).getroot()
        if root is None:
            raise ValueError("Документ не распознан как XML (recover не помог)")
        return root.getroottree(), enc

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
                self.warn("Модель вернула некорректные heading_indices — батч пропущен")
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
                self.warn("Модель вернула некорректные merge_pairs — батч пропущен")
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
                    title_txt = "".join(t.itertext()).strip() if t is not None else ""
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
                        self.error(f"{msg} — перехожу в режим lxml")
                    else:
                        self.warn(f"Сервер недоступен — только режим lxml ({e})")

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
                    self.warn("Не-FB2 источник нельзя перезаписать — сохраняю рядом как .fb2")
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
            stats["error"] = f"{type(e).__name__}: {e}"
            self.error(f"Ошибка при обработке {path.name}: {stats['error']}")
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
                    "error": f"{type(e).__name__}: {e}",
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
        p_el.text = text.strip() or "(пустой документ)"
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
    tag = (el.tag or "").lower() if isinstance(el.tag, str) else ""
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
    if tag == "h2":
        if text:
            _add_para(out, text)
        return
    own = " ".join((el.text or "").split())
    if own and not list(el):
        _add_para(out, own)
    for child in el:
        _blocks_from_element(child, out)
        tail = child.tail if isinstance(child.tail, str) else ""
        t = " ".join(tail.split())
        if t:
            _add_para(out, t)


def _html_to_sections(html_text: str) -> tuple[list[etree._Element], str | None]:
    """HTML → (секции, заголовок из <title>). Скрипты/стили отбрасываются."""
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
    zf = zipfile.ZipFile(io.BytesIO(raw))

    def read(name: str) -> bytes:
        return zf.read(name)

    opf_name = None
    if "META-INF/container.xml" in zf.namelist():
        try:
            cont = etree.fromstring(read("META-INF/container.xml"))
            for rf in cont.iter():
                v = rf.get("full-path")
                if v and v.lower().endswith(".opf"):
                    opf_name = v
                    break
        except Exception:
            pass
    names = zf.namelist()
    if not opf_name:
        cands = [n for n in names if n.lower().endswith(".opf")]
        opf_name = cands[0] if cands else None

    title = creator = None
    chapters: list[str] = []
    if opf_name and opf_name in names:
        try:
            opf = etree.fromstring(read(opf_name))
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
            base = str(Path(opf_name).parent)
            spine_dir = f"{base}/" if base and base != "." else ""
            for el in opf.iter():
                if local_name(el.tag) == "itemref":
                    href = href_map.get(el.get("idref") or "", "")
                    if href:
                        chapters.append(f"{spine_dir}{href}".replace("//", "/"))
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
    zf = zipfile.ZipFile(io.BytesIO(raw))
    doc_name = "word/document.xml" if "word/document.xml" in zf.namelist() else None
    if not doc_name:
        cands = [n for n in zf.namelist() if n.lower().endswith("document.xml")]
        doc_name = cands[0] if cands else None
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    sections: list[etree._Element] = []
    title = creator = None
    if doc_name:
        root = etree.fromstring(zf.read(doc_name))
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
    return t.strip()


def _normalize_fb2_raw(raw: bytes) -> str:
    """Декодирует сырые байты FB2 в нормализованный UTF-8 XML без декларации кодировки."""
    enc = FB2RepairEngine.detect_encoding(raw)
    text = raw.decode(enc if enc != "utf-8" else "utf-8-sig", errors="replace")
    text = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', text, count=1)
    if not text.lstrip().startswith("<?xml"):
        text = '<?xml version="1.0" encoding="utf-8"?>\n' + text
    text = CTRL_RE.sub("", text)
    parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
    root = etree.parse(io.BytesIO(text.encode("utf-8")), parser).getroot()
    if root is None:
        raise ValueError("Файл не распознан как FB2 XML")
    return etree.tostring(root.getroottree(), encoding="unicode", pretty_print=True)


def _fb2_zip_to_fb2(raw: bytes) -> str:
    """Извлекает первый .fb2-файл из ZIP-архива (.fb2.zip) и нормализует в UTF-8."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Повреждённый ZIP-архив: {exc}") from exc
    infos = [
        info for info in zf.infolist()
        if not info.is_dir()
        and info.filename.lower().endswith(".fb2")
        and "__MACOSX" not in Path(info.filename).parts
        and not Path(info.filename).name.startswith("._")
    ]
    if not infos:
        raise ValueError("ZIP-архив не содержит .fb2-файла")
    # Предпочитаем файл в корне, затем самый неглубокий; порядок детерминирован.
    infos.sort(key=lambda info: (len(Path(info.filename).parts), -info.file_size, info.filename.lower()))
    return _normalize_fb2_raw(zf.read(infos[0].filename))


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
        text = _rtf_to_text(raw)
        sections = _txt_to_body(text) if text else [_make_section()]
    elif ext == ".opf":
        try:
            root = etree.fromstring(raw)
            body = root.find(f".//{F}body")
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
# Слой 3. FB2RepairApp — графический интерфейс (customtkinter)
# ---------------------------------------------------------------------------

class FB2RepairApp(ctk.CTk):
    """Окно 1280x820 в обновлённой монохромной палитре с лайв-превью и анимациями."""

    def __init__(self, config_path: Path | None = DEFAULT_CONFIG_PATH):
        super().__init__()
        ctk.set_appearance_mode("light")
        self.title("FB2 Repair Studio — починка и редактирование FictionBook 2.0")
        self.geometry("1280x820")
        self.minsize(1060, 700)
        self.configure(fg_color=BG_MAIN)

        candidates = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "app_icon.ico")
        candidates.append(get_app_dir() / "app_icon.ico")
        for ico in candidates:
            if ico.is_file():
                try:
                    self.iconbitmap(str(ico))
                    break
                except Exception:
                    pass

        self._settings_store = SettingsStore(config_path)
        cfg = self._settings_store.load()

        # -- состояние и привязки ------------------------------------------------
        self.queue: list[dict] = []
        self.stop_event = threading.Event()
        self.running = False
        self.preview_item: dict | None = None
        self._selected_item: dict | None = None
        self._key_visible = False
        self._stat_cards: dict[str, AnimatedStatCard] = {}

        self.var_ai_on = ctk.BooleanVar(value=bool(cfg.get("use_ai", True)))
        self.var_fix_encoding = ctk.BooleanVar(value=True)
        self.var_fix_structure = ctk.BooleanVar(value=True)
        self.var_ai_metadata = ctk.BooleanVar(value=True)
        self.var_ai_headings = ctk.BooleanVar(value=True)
        self.var_ai_ocr = ctk.BooleanVar(value=True)
        self.var_save_mode = ctk.StringVar(value="sidecar")

        self._ui_queue: "queue.Queue" = queue.Queue()
        self._closing = False

        self._build_top_panel(cfg)
        self._build_left_column()
        self._build_right_tabs()
        install_clipboard_support(self)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(25, self._poll_ui)
        self.append_log(
            "Готово к работе. Добавьте книги (.fb2, .fb2.zip, TXT, HTML, EPUB, DOCX, RTF), "
            "при необходимости введите API-ключ для Atomic Chat и нажмите «Обновить» или «Запустить обработку»."
        )

    # -- потокобезопасное обновление UI -------------------------------------

    def _ui(self, fn, *args):
        """Безопасен из любого потока: ставит задачу в потокобезопасную очередь."""
        self._ui_queue.put((fn, args))

    def _poll_ui(self):
        if getattr(self, "_closing", False):
            return
        try:
            while True:
                fn, args = self._ui_queue.get_nowait()
                try:
                    fn(*args)
                except Exception as e:
                    log.warning(f"Ошибка UI-коллбэка: {e}")
        except queue.Empty:
            pass
        try:
            self.after(25, self._poll_ui)
        except Exception:
            pass

    def append_log(self, msg: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"{msg}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def set_progress(self, frac: float):
        clamped = max(0.0, min(1.0, float(frac)))
        self.progress_banner.set_progress(clamped)
        if self.running:
            self.run_btn.configure(text=f"Обработка · {int(round(clamped * 100))}%…")

    def _on_close(self):
        self._closing = True
        self.save_settings()
        self.stop_event.set()
        try:
            self.progress_banner.stop()
            self.status_badge.stop()
            self.live_preview.stop()
            for card in self._stat_cards.values():
                card.stop()
        except Exception:
            pass
        self.destroy()

    # -- хелперы стилей -----------------------------------------------------

    @staticmethod
    def _card(parent, **kw) -> ctk.CTkFrame:
        return ctk.CTkFrame(
            parent,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
            **kw,
        )

    @staticmethod
    def _label(parent, text, size=12, bold=False, color=TXT_MAIN):
        font = ("Segoe UI", size, "bold") if bold else ("Segoe UI", size)
        return ctk.CTkLabel(
            parent,
            text=text,
            text_color=color,
            anchor="w",
            justify="left",
            font=font,
        )

    @staticmethod
    def _btn_primary(parent, text, command=None, width=None):
        kw = {"command": command} if command else {}
        if width:
            kw["width"] = width
        return ctk.CTkButton(
            parent,
            text=text,
            **kw,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            corner_radius=8,
            font=("Segoe UI", 12, "bold"),
            height=34,
            border_width=0,
        )

    @staticmethod
    def _btn_neutral(parent, text, command=None, width=None):
        kw = {"command": command} if command else {}
        if width:
            kw["width"] = width
        return ctk.CTkButton(
            parent,
            text=text,
            **kw,
            fg_color=NEUTRAL,
            hover_color=NEUTRAL_HOVER,
            text_color=NEUTRAL_TEXT,
            corner_radius=8,
            font=("Segoe UI", 12),
            height=34,
            border_width=0,
        )

    @staticmethod
    def _entry(parent, placeholder: str = "", show: str = ""):
        kw = {"show": show} if show else {}
        return ctk.CTkEntry(
            parent,
            fg_color="#FFFFFF",
            text_color=TXT_MAIN,
            border_color=BORDER,
            corner_radius=8,
            font=("Segoe UI", 12),
            height=34,
            placeholder_text=placeholder,
            placeholder_text_color=TXT_SECOND,
            **kw,
        )

    @staticmethod
    def _textbox(parent, mono=False, wrap=None):
        effective_wrap = wrap if wrap is not None else ("none" if mono else "word")
        return ctk.CTkTextbox(
            parent,
            fg_color="#FFFFFF",
            text_color=TXT_MAIN,
            border_width=1,
            border_color=BORDER,
            corner_radius=8,
            font=("Consolas", 12) if mono else ("Segoe UI", 13),
            wrap=effective_wrap,
        )

    # -- верхняя панель подключения к ИИ (Atomic Chat / LM Studio / Ollama) --

    def _build_top_panel(self, cfg: dict):
        top = self._card(self)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", padx=16, pady=(14, 10))
        top.grid_columnconfigure(1, weight=3)
        top.grid_columnconfigure(2, weight=2)

        # Строка 0: адрес сервера, API-ключ, показать/скрыть, пресеты
        ctk.CTkLabel(
            top,
            text="СЕРВЕР ИИ",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, padx=(14, 10), pady=(10, 4), sticky="w")

        self.url_entry = self._entry(top, placeholder="http://127.0.0.1:1337/v1")
        self.url_entry.insert(0, cfg.get("base_url") or DEFAULT_BASE_URL)
        self.url_entry.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=(10, 4))
        self.url_entry.bind("<Return>", lambda _e: self.refresh_models())

        self.api_key_entry = self._entry(
            top,
            placeholder="API-ключ (нужен для Atomic Chat)",
            show="•",
        )
        if cfg.get("api_key"):
            self.api_key_entry.insert(0, str(cfg["api_key"]))
        self.api_key_entry.grid(row=0, column=2, sticky="ew", padx=(0, 6), pady=(10, 4))
        self.api_key_entry.bind("<Return>", lambda _e: self.refresh_models())

        key_btns = ctk.CTkFrame(top, fg_color="transparent")
        key_btns.grid(row=0, column=3, padx=(0, 8), pady=(10, 4))

        self.paste_key_btn = self._btn_neutral(
            key_btns,
            "Вставить",
            command=self.paste_api_key,
            width=74,
        )
        self.paste_key_btn.configure(font=("Segoe UI", 11))
        self.paste_key_btn.pack(side="left", padx=(0, 4))

        self.key_toggle_btn = self._btn_neutral(
            key_btns,
            "Показать",
            command=self.toggle_api_key_visibility,
            width=76,
        )
        self.key_toggle_btn.configure(font=("Segoe UI", 11))
        self.key_toggle_btn.pack(side="left")

        presets_box = ctk.CTkFrame(top, fg_color="transparent")
        presets_box.grid(row=0, column=4, padx=(0, 14), pady=(10, 4), sticky="e")
        self.preset_btns: list[ctk.CTkButton] = []
        for idx, (label, preset_url) in enumerate(SERVER_PRESETS):
            btn = ctk.CTkButton(
                presets_box,
                text=label,
                height=30,
                width=98 if idx == 0 else (106 if idx == 1 else 96),
                fg_color=BG_SUBTLE,
                hover_color=NEUTRAL_HOVER,
                text_color=TXT_MAIN,
                border_width=1,
                border_color=BORDER,
                corner_radius=999,
                font=("Segoe UI", 11),
                command=lambda u=preset_url: self.apply_server_preset(u),
            )
            btn.pack(side="left", padx=(0 if idx == 0 else 4, 0))
            self.preset_btns.append(btn)

        # Строка 1: модель, кнопка Обновить, переключатель ИИ, статус-бейдж
        ctk.CTkLabel(
            top,
            text="МОДЕЛЬ",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=1, column=0, padx=(14, 10), pady=(4, 10), sticky="w")

        saved_model = (cfg.get("model") or "").strip()
        initial_values = [saved_model] if saved_model else ["— модели не загружены —"]
        self.model_menu = ctk.CTkOptionMenu(
            top,
            values=initial_values,
            width=260,
            height=34,
            fg_color=NEUTRAL,
            text_color=TXT_MAIN,
            button_color="#D7DAE2",
            button_hover_color="#C7CBD4",
            dropdown_fg_color="#FFFFFF",
            dropdown_text_color=TXT_MAIN,
            corner_radius=8,
            font=("Segoe UI", 12),
        )
        self.model_menu.set(initial_values[0])
        self.model_menu.grid(row=1, column=1, sticky="ew", padx=(0, 8), pady=(4, 10))

        ctrl_mid = ctk.CTkFrame(top, fg_color="transparent")
        ctrl_mid.grid(row=1, column=2, columnspan=2, sticky="w", padx=(0, 8), pady=(4, 10))

        self.refresh_btn = self._btn_neutral(
            ctrl_mid,
            "Обновить",
            command=self.refresh_models,
            width=108,
        )
        self.refresh_btn.pack(side="left", padx=(0, 14))

        self.ai_switch = ctk.CTkSwitch(
            ctrl_mid,
            text="Локальный ИИ",
            variable=self.var_ai_on,
            progress_color=ACCENT,
            fg_color="#C7CBD2",
            button_color="#FFFFFF",
            button_hover_color="#F3F4F6",
            switch_width=44,
            switch_height=22,
            corner_radius=11,
            border_width=0,
            text_color=TXT_MAIN,
            font=("Segoe UI", 12),
            command=self.save_settings,
        )
        self.ai_switch.pack(side="left")

        self.status_badge = StatusBadge(top, text="Не подключено — режим lxml", state="idle")
        self.status_badge.grid(row=1, column=4, sticky="e", padx=(0, 14), pady=(4, 10))
        self.status_lbl = self.status_badge

    def toggle_api_key_visibility(self):
        self._key_visible = not self._key_visible
        self.api_key_entry.configure(show="" if self._key_visible else "•")
        self.key_toggle_btn.configure(text="Скрыть" if self._key_visible else "Показать")

    def paste_api_key(self) -> bool:
        """Вставляет API-ключ из буфера обмена с очисткой переводов строк и пробелов."""
        try:
            raw = self.clipboard_get()
        except Exception:
            self.append_log("[WARNING] Буфер обмена пуст или не содержит текста")
            return False
        key = (raw or "").replace("\r", "").replace("\n", "").strip()
        if not key:
            self.append_log("[WARNING] Буфер обмена не содержит API-ключа")
            return False
        self.api_key_entry.delete(0, "end")
        self.api_key_entry.insert(0, key)
        self.api_key_entry.configure(show="" if self._key_visible else "•")
        self.api_key_entry.focus_set()
        self.save_settings()
        self.append_log("[INFO] API-ключ вставлен из буфера обмена")
        return True

    def apply_server_preset(self, preset_url: str):
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, preset_url)
        self.save_settings()
        self.refresh_models()

    def save_settings(self):
        chosen = self.model_menu.get() if hasattr(self, "model_menu") else ""
        model_val = "" if chosen.startswith("—") else chosen
        self._settings_store.save({
            "base_url": normalize_base_url(self.url_entry.get()),
            "api_key": self.api_key_entry.get().strip(),
            "model": model_val,
            "use_ai": bool(self.var_ai_on.get()),
        })

    # -- левая колонка: импорт, очередь, настройки -------------------------

    def _build_left_column(self):
        left = ctk.CTkFrame(self, fg_color="transparent")
        left.grid(row=1, column=0, sticky="nsew", padx=(16, 8), pady=(0, 14))
        left.grid_rowconfigure(2, weight=1)
        left.grid_columnconfigure(0, weight=1)

        # карточка импорта
        imp = self._card(left)
        imp.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        for i in range(4):
            imp.grid_columnconfigure(i, weight=1, uniform="imp")
        self._label(imp, "ИМПОРТ И ОЧЕРЕДЬ", size=10, bold=True, color=TXT_SECOND).grid(
            row=0, column=0, columnspan=4, sticky="w", padx=12, pady=(10, 6)
        )
        self._btn_neutral(imp, "Файлы…", command=self.add_files).grid(
            row=1, column=0, sticky="ew", padx=(12, 3), pady=(0, 12)
        )
        self._btn_neutral(imp, "Папка…", command=self.add_folder).grid(
            row=1, column=1, sticky="ew", padx=3, pady=(0, 12)
        )
        self._btn_primary(imp, "Импорт книги…", command=self.import_book).grid(
            row=1, column=2, sticky="ew", padx=3, pady=(0, 12)
        )
        self._btn_neutral(imp, "Очистить", command=self.clear_queue).grid(
            row=1, column=3, sticky="ew", padx=(3, 12), pady=(0, 12)
        )

        # заголовок очереди + счётчик
        qhead = ctk.CTkFrame(left, fg_color="transparent")
        qhead.grid(row=1, column=0, sticky="ew", pady=(2, 4))
        qhead.grid_columnconfigure(0, weight=1)
        self._label(qhead, "ОЧЕРЕДЬ ФАЙЛОВ", size=10, bold=True, color=TXT_SECOND).grid(
            row=0, column=0, sticky="w"
        )
        self.queue_count_lbl = ctk.CTkLabel(
            qhead, text="0 файлов", text_color=TXT_SECOND, font=("Segoe UI", 11)
        )
        self.queue_count_lbl.grid(row=0, column=1, sticky="e", padx=(8, 2))

        # прокручиваемая очередь
        self.queue_frame = ctk.CTkScrollableFrame(
            left,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
        )
        self.queue_frame.grid(row=2, column=0, sticky="nsew", pady=(0, 8))
        self.empty_queue_lbl = ctk.CTkLabel(
            self.queue_frame,
            text="Очередь пуста.\nДобавьте .fb2, .fb2.zip, EPUB, DOCX, TXT, HTML или RTF.",
            text_color=TXT_SECOND,
            font=("Segoe UI", 11),
            justify="center",
            wraplength=340,
        )
        self.empty_queue_lbl.pack(fill="x", padx=16, pady=28)

        # карточка задач (чекбоксы с переносом строк)
        tasks = self._card(left)
        tasks.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        tasks.grid_columnconfigure(0, weight=1)
        self._label(tasks, "ЗАДАЧИ", size=10, bold=True, color=TXT_SECOND).grid(
            row=0, column=0, sticky="w", padx=12, pady=(10, 4)
        )
        checks = (
            ("Исправить кодировку (UTF-8) и удалить управляющие символы", self.var_fix_encoding),
            ("Починить абзацы (<p>, <br/>, вложенность, сноски)", self.var_fix_structure),
            ("ИИ: восстановить пустые метаданные и аннотацию", self.var_ai_metadata),
            ("ИИ: найти скрытые заголовки глав и разбить на <section>", self.var_ai_headings),
            ("ИИ: склеить разорванные при OCR строки", self.var_ai_ocr),
        )
        for r, (text, var) in enumerate(checks, start=1):
            cb = ctk.CTkCheckBox(
                tasks,
                text=text,
                variable=var,
                fg_color=ACCENT,
                hover_color=ACCENT_HOVER,
                checkmark_color="#FFFFFF",
                border_color=BORDER,
                text_color=TXT_MAIN,
                font=("Segoe UI", 12),
            )
            cb.grid(row=r, column=0, sticky="w", padx=12, pady=3)
        ctk.CTkFrame(tasks, fg_color="transparent", height=6).grid(row=len(checks) + 1, column=0)

        # карточка режима сохранения (компактно в 2 колонки)
        save_box = self._card(left)
        save_box.grid(row=4, column=0, sticky="ew", pady=(0, 8))
        save_box.grid_columnconfigure(0, weight=1)
        save_box.grid_columnconfigure(1, weight=1)
        self._label(save_box, "РЕЖИМ СОХРАНЕНИЯ", size=10, bold=True, color=TXT_SECOND).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=12, pady=(10, 4)
        )
        ctk.CTkRadioButton(
            save_box,
            text="Рядом (_fixed.fb2)",
            variable=self.var_save_mode,
            value="sidecar",
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            border_color=BORDER,
            text_color=TXT_MAIN,
            font=("Segoe UI", 12),
        ).grid(row=1, column=0, sticky="w", padx=(12, 4), pady=2)
        ctk.CTkRadioButton(
            save_box,
            text="Перезаписать (.bak)",
            variable=self.var_save_mode,
            value="overwrite",
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            border_color=BORDER,
            text_color=TXT_MAIN,
            font=("Segoe UI", 12),
        ).grid(row=1, column=1, sticky="w", padx=(4, 12), pady=2)
        ctk.CTkLabel(
            save_box,
            text="для импортированных форматов всегда сохраняется рядом",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10),
            anchor="w",
        ).grid(row=2, column=0, columnspan=2, sticky="w", padx=12, pady=(2, 8))

        # кнопки запуска / остановки
        run_box = self._card(left)
        run_box.grid(row=5, column=0, sticky="ew")
        run_box.grid_columnconfigure(0, weight=3)
        run_box.grid_columnconfigure(1, weight=2)
        self.run_btn = self._btn_primary(run_box, "Запустить обработку", command=self.run_processing)
        self.run_btn.configure(height=40)
        self.run_btn.grid(row=0, column=0, sticky="ew", padx=(12, 5), pady=10)
        self.stop_btn = ctk.CTkButton(
            run_box,
            text="Остановить",
            height=40,
            fg_color="#FFFFFF",
            hover_color=NEUTRAL_HOVER,
            text_color=TXT_MAIN,
            border_width=1,
            border_color=BORDER,
            corner_radius=8,
            font=("Segoe UI", 12),
            state="disabled",
            command=self.stop_processing,
        )
        self.stop_btn.grid(row=0, column=1, sticky="ew", padx=(5, 12), pady=10)

    # -- карточки очереди ---------------------------------------------------

    def _update_queue_count(self):
        n = len(self.queue)
        word = (
            "файлов"
            if n % 10 == 0 or 5 <= n % 10 <= 9 or 11 <= n % 10 <= 14
            else ("файл" if n % 10 == 1 else "файла")
        )
        self.queue_count_lbl.configure(text=f"{n} {word}")
        if hasattr(self, "empty_queue_lbl"):
            if n == 0:
                self.empty_queue_lbl.pack(fill="x", padx=16, pady=28)
            else:
                self.empty_queue_lbl.pack_forget()

    def _highlight_selected_item(self, target_item: dict | None):
        self._selected_item = target_item
        for it in self.queue:
            try:
                if it["card"].winfo_exists():
                    it["card"].configure(
                        border_color=BORDER_ACTIVE if it is target_item else BORDER,
                        border_width=2 if it is target_item else 1,
                    )
            except Exception:
                pass

    def _add_item(self, path_str: str):
        p = Path(path_str)
        if any(item["path"] == str(p) for item in self.queue):
            return None
        card = ctk.CTkFrame(
            self.queue_frame,
            fg_color="#FFFFFF",
            border_width=1,
            border_color=BORDER,
            corner_radius=8,
        )
        card.pack(fill="x", padx=6, pady=3)
        card.grid_columnconfigure(1, weight=1)

        ext_tag = (p.suffix.lstrip(".") or "FILE").upper()[:5]
        fmt_chip = ctk.CTkLabel(
            card,
            text=ext_tag,
            fg_color=BG_SUBTLE,
            text_color=TXT_SECOND,
            corner_radius=6,
            font=("Segoe UI", 9, "bold"),
            width=42,
            height=22,
        )
        fmt_chip.grid(row=0, column=0, padx=(8, 6), pady=(8, 0))

        name_lbl = ctk.CTkLabel(
            card,
            text=p.name,
            text_color=TXT_MAIN,
            anchor="w",
            font=("Segoe UI", 12, "bold"),
        )
        name_lbl.grid(row=0, column=1, sticky="ew", padx=(0, 6), pady=(8, 0))

        prev_btn = ctk.CTkButton(
            card,
            text="Превью",
            width=68,
            fg_color="#FFFFFF",
            hover_color=NEUTRAL_HOVER,
            text_color=TXT_MAIN,
            border_width=1,
            border_color=BORDER,
            corner_radius=6,
            font=("Segoe UI", 10),
            height=24,
        )
        prev_btn.grid(row=0, column=2, padx=(0, 4), pady=(8, 0))

        status_chip = ctk.CTkLabel(
            card,
            text="Ожидает",
            fg_color=NEUTRAL,
            text_color=TXT_SECOND,
            corner_radius=999,
            font=("Segoe UI", 10, "bold"),
            width=78,
            height=24,
        )
        status_chip.grid(row=0, column=3, padx=(0, 4), pady=(8, 0))

        rm_btn = ctk.CTkButton(
            card,
            text="×",
            width=24,
            height=24,
            fg_color="transparent",
            hover_color=ERR_BG,
            text_color=TXT_SECOND,
            corner_radius=6,
            font=("Segoe UI", 12, "bold"),
        )
        rm_btn.grid(row=0, column=4, padx=(0, 8), pady=(8, 0))

        enc_lbl = ctk.CTkLabel(
            card, text="кодировка: —", text_color=TXT_SECOND, anchor="w", font=("Segoe UI", 11)
        )
        enc_lbl.grid(row=1, column=0, columnspan=5, sticky="ew", padx=10, pady=(2, 0))

        ed_lbl = ctk.CTkLabel(
            card, text="правок: —", text_color=TXT_SECOND, anchor="w", font=("Segoe UI", 11)
        )
        ed_lbl.grid(row=2, column=0, columnspan=5, sticky="ew", padx=10, pady=(0, 8))

        item = {
            "path": str(p),
            "card": card,
            "name_lbl": name_lbl,
            "enc_lbl": enc_lbl,
            "status_chip": status_chip,
            "edits_lbl": ed_lbl,
            "stats": None,
        }
        prev_btn.configure(command=lambda it=item: self.show_preview(it))
        rm_btn.configure(command=lambda it=item: self._remove_item(it))
        for clickable in (card, fmt_chip, name_lbl, enc_lbl, ed_lbl):
            clickable.bind("<Button-1>", lambda _e, it=item: self.open_item_live_preview(it, switch_tab=True))

        self.queue.append(item)
        self._update_queue_count()
        return item

    def _remove_item(self, item: dict):
        if self.running:
            self.append_log("Нельзя удалять элементы во время обработки")
            return
        if item in self.queue:
            self.queue.remove(item)
        try:
            item["card"].destroy()
        except Exception:
            pass
        if self._selected_item is item:
            self._selected_item = None
        if self.preview_item is item:
            self.preview_item = None
        self._update_queue_count()
        self._update_counter_cards()

    def _set_item_status(self, item, text: str):
        """Статус-чипы: Ожидает / В работе… / Готово / Ошибка."""
        try:
            if not item["card"].winfo_exists():
                return
        except Exception:
            return
        chip = item["status_chip"]
        if text == "В работе…":
            chip.configure(text=text, fg_color=INK_CHIP, text_color="#FFFFFF")
        elif text == "Ошибка":
            chip.configure(text=text, fg_color=ERR_BG, text_color=ERR_RED)
        elif text == "Готово":
            chip.configure(text=text, fg_color=OK_BG, text_color=OK_GREEN)
        else:
            chip.configure(text=text, fg_color=NEUTRAL, text_color=TXT_SECOND)

    def _set_item_edits(self, item, stats: dict):
        total = (
            stats.get("paragraphs_fixed", 0)
            + stats.get("headings_found", 0)
            + stats.get("ocr_merged", 0)
            + stats.get("broken_links_removed", 0)
            + stats.get("metadata_restored", 0)
        )
        item["edits_lbl"].configure(
            text=f"правок: {total}   (абзацы {stats.get('paragraphs_fixed', 0)}, "
            f"главы {stats.get('headings_found', 0)}, OCR {stats.get('ocr_merged', 0)}, "
            f"ссылки {stats.get('broken_links_removed', 0)})"
        )

    # -- правая колонка: вкладки «Лог и статистика», «Лайв-превью», «Структура и XML» --

    def _build_right_tabs(self):
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, minsize=412, weight=0)
        self.grid_columnconfigure(1, weight=1)

        right_col = ctk.CTkFrame(self, fg_color="transparent")
        right_col.grid(row=1, column=1, sticky="nsew", padx=(8, 16), pady=(0, 14))
        right_col.grid_rowconfigure(1, weight=1)
        right_col.grid_columnconfigure(0, weight=1)

        self.progress_banner = GlobalProgressBanner(right_col)
        self.progress_banner.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.progress_bar = self.progress_banner.progress_bar

        tabs = ctk.CTkTabview(
            right_col,
            fg_color="#FFFFFF",
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
            segmented_button_fg_color=BG_SUBTLE,
            segmented_button_selected_color=ACCENT,
            segmented_button_selected_hover_color=ACCENT_HOVER,
            segmented_button_unselected_color="#5D626C",
            segmented_button_unselected_hover_color="#464A54",
            text_color="#FFFFFF",
        )
        tabs.grid(row=1, column=0, sticky="nsew")
        self.xml_tabs = tabs

        # --- вкладка 1: «Лог и статистика» -----------------------------------
        tab_log = tabs.add("Лог и статистика")
        tab_log.grid_rowconfigure(1, weight=1)
        for c in range(4):
            tab_log.grid_columnconfigure(c, weight=1, uniform="stat")

        cards_data = (
            ("cnt_par", "Исправлено\nабзацев"),
            ("cnt_head", "Найдено\nглав"),
            ("cnt_ocr", "Склеено\nOCR-строк"),
            ("cnt_links", "Удалено\nбитых ссылок"),
        )
        for col, (attr, caption) in enumerate(cards_data):
            card = AnimatedStatCard(tab_log, caption=caption)
            card.grid(row=0, column=col, sticky="nsew", padx=5, pady=(12, 12))
            self._stat_cards[attr] = card
            setattr(self, attr, card.value_lbl)

        self.log_box = self._textbox(tab_log, mono=True, wrap="word")
        self.log_box.configure(state="disabled")
        self.log_box.grid(row=1, column=0, columnspan=4, sticky="nsew", padx=14, pady=(0, 14))

        # --- вкладка 2: «Лайв-превью» ---------------------------------------
        tab_live = tabs.add("Лайв-превью")
        tab_live.grid_rowconfigure(0, weight=1)
        tab_live.grid_columnconfigure(0, weight=1)

        self.live_preview = LivePreviewPanel(
            tab_live,
            on_saved=self._on_live_preview_saved,
            on_open_folder=self._open_path_folder,
            on_log=self.append_log,
        )
        self.live_preview.grid(row=0, column=0, sticky="nsew")

        # --- вкладка 3: «Структура и XML» ------------------------------------
        tab_xml = tabs.add("Структура и XML")
        tab_xml.grid_rowconfigure(3, weight=1)
        tab_xml.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            tab_xml,
            text="ДЕРЕВО ГЛАВ ВЫБРАННОГО ФАЙЛА",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(12, 4))
        self.tree_box = self._textbox(tab_xml)
        self.tree_box.configure(state="disabled", height=120)
        self.tree_box.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))

        bottom = ctk.CTkFrame(tab_xml, fg_color="transparent")
        bottom.grid(row=2, column=0, sticky="ew", padx=14)
        bottom.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            bottom,
            text="ПРЕДПРОСМОТР ОЧИЩЕННОГО XML (150 СТРОК)",
            text_color=TXT_SECOND,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, sticky="w")
        self.open_folder_btn = ctk.CTkButton(
            bottom,
            text="Открыть папку с файлом",
            width=185,
            fg_color="#FFFFFF",
            hover_color=NEUTRAL_HOVER,
            text_color=TXT_MAIN,
            border_width=1,
            border_color=BORDER,
            corner_radius=8,
            font=("Segoe UI", 12),
            height=30,
            command=self._open_preview_folder,
        )
        self.open_folder_btn.grid(row=0, column=1, padx=(8, 0))

        self.xml_box = self._textbox(tab_xml, mono=True)
        self.xml_box.configure(state="disabled")
        self.xml_box.grid(row=3, column=0, sticky="nsew", padx=14, pady=(6, 14))

    # -- предпросмотр структуры, XML и лайв-редактор -------------------------

    def open_item_live_preview(self, item: dict, switch_tab: bool = True) -> None:
        """Открывает любой файл очереди (до или после обработки) в лайв-превью."""
        self.preview_item = item
        self._highlight_selected_item(item)
        stats = item.get("stats")

        if stats and stats.get("result_xml"):
            orig_xml = stats.get("original_xml") or stats["result_xml"]
            self.live_preview.load_document(
                item["path"],
                stats["result_xml"],
                original_xml=orig_xml,
                stage="Готово",
                save_target=stats.get("fixed_path") or item["path"],
            )
        else:
            try:
                xml_text, enc = load_file_as_fb2_xml(Path(item["path"]))
                item["enc_lbl"].configure(text=f"кодировка: {enc}")
                target = stats.get("fixed_path") if stats else None
                if not target:
                    p = Path(item["path"])
                    stem = p.stem[:-4] if p.name.lower().endswith(".fb2.zip") else p.stem
                    target = str(p if p.suffix.lower() in FB2_EXTS else p.with_name(f"{stem}_fixed.fb2"))
                self.live_preview.load_document(
                    item["path"],
                    xml_text,
                    original_xml=xml_text,
                    stage="Исходник",
                    save_target=target,
                )
            except Exception as exc:
                self.append_log(f"[WARNING] Не удалось открыть «{item['path']}» в лайв-превью: {exc}")
                return

        if switch_tab:
            try:
                self.xml_tabs.set("Лайв-превью")
            except Exception:
                pass

    def _on_live_preview_saved(self, target_path: str, full_xml: str, root) -> None:
        item = self._selected_item or self.preview_item
        if not item:
            return
        stats = item.get("stats") or {
            "path": item["path"],
            "name": Path(item["path"]).name,
            "status": "done",
            "paragraphs_fixed": 0,
            "headings_found": 0,
            "ocr_merged": 0,
            "broken_links_removed": 0,
            "metadata_restored": 0,
        }
        stats["fixed_path"] = target_path
        stats["result_xml"] = full_xml
        stats["preview_lines"] = full_xml.splitlines()[:150]
        if root is not None:
            stats["tree"] = FB2RepairEngine.build_structure(root)
        item["stats"] = stats
        self._render_structure_tab(stats)

    def _render_structure_tab(self, stats: dict) -> None:
        tree_lines = []
        for node in stats.get("tree", []):
            indent = "    " * int(node.get("depth", 0))
            tree_lines.append(f"{indent}§ {node.get('title', '')}")
        if not tree_lines:
            tree_lines = ["(в книге нет секций <section>)"]
        preview = "\n".join(stats.get("preview_lines", [])) or "(пусто)"

        self.tree_box.configure(state="normal")
        self.tree_box.delete("1.0", "end")
        self.tree_box.insert("1.0", "\n".join(tree_lines))
        self.tree_box.configure(state="disabled")

        self.xml_box.configure(state="normal")
        self.xml_box.delete("1.0", "end")
        self.xml_box.insert("1.0", preview)
        self.xml_box.configure(state="disabled")

    def show_preview(self, item: dict):
        """Открывает «Структура и XML» и загружает файл в лайв-превью."""
        self.preview_item = item
        self._highlight_selected_item(item)
        stats = item.get("stats")
        if not stats:
            self.open_item_live_preview(item, switch_tab=True)
            self.append_log(f"«{Path(item['path']).name}» открыт в лайв-превью (до обработки)")
            return
        self.open_item_live_preview(item, switch_tab=False)
        try:
            self.xml_tabs.set("Структура и XML")
        except Exception:
            pass
        self._render_structure_tab(stats)

    def _open_path_folder(self, path: str | None) -> None:
        if not path:
            return
        folder = str(Path(path).parent)
        try:
            if os.name == "nt":
                os.startfile(folder)
            else:
                log.info(f"Папка с файлом: {folder}")
        except Exception as e:
            self.append_log(f"Не удалось открыть папку: {e}")

    def _open_preview_folder(self):
        item = getattr(self, "preview_item", None) or (self.queue[-1] if self.queue else None)
        path = None
        if item and item.get("stats"):
            path = item["stats"].get("fixed_path") or item["stats"].get("path")
        elif item:
            path = item["path"]
        self._open_path_folder(path)

    # -- обработчики очереди и импорта -------------------------------------

    def import_paths(self, paths, open_preview: bool = True, switch_tab: bool = False) -> list[dict]:
        """Добавляет список файлов (.fb2 и импортируемых) в очередь и открывает первый в превью."""
        added_items: list[dict] = []
        for raw_p in paths or []:
            p = Path(raw_p)
            if p.suffix.lower() not in ALL_EXTS:
                self.append_log(f"[WARNING] Формат «{p.suffix or p.name}» не поддерживается")
                continue
            item = self._add_item(str(p))
            if item is not None:
                added_items.append(item)

        skipped = len(paths or []) - len(added_items)
        if added_items:
            fb2_count = sum(1 for it in added_items if Path(it["path"]).suffix.lower() in FB2_EXTS)
            conv_count = len(added_items) - fb2_count
            parts = []
            if fb2_count:
                parts.append(f"FB2: {fb2_count}")
            if conv_count:
                parts.append(f"импорт с конвертацией: {conv_count}")
            msg = f"Добавлено книг ({', '.join(parts)})"
            if skipped > 0:
                msg += f", пропущено: {skipped}"
            self.append_log(msg)
            if open_preview:
                self.open_item_live_preview(added_items[0], switch_tab=switch_tab)
        elif paths:
            self.append_log("Выбранные файлы уже находятся в очереди или не поддерживаются")
        return added_items

    def add_files(self):
        paths = filedialog.askopenfilenames(
            title="Выберите файлы",
            filetypes=[
                ("Книги (FB2 + импорт)", " ".join(f"*{e}" for e in sorted(ALL_EXTS))),
                ("Все файлы", "*.*"),
            ],
        )
        if paths:
            self.import_paths(paths, open_preview=True, switch_tab=False)

    def import_book(self):
        """Импорт книги: принимает как FB2 / FB2.ZIP, так и TXT / HTML / EPUB / DOCX / RTF."""
        paths = filedialog.askopenfilenames(
            title="Импорт книги (FB2, FB2.ZIP, EPUB, DOCX, TXT, HTML, RTF)",
            filetypes=[
                ("Все поддерживаемые книги", " ".join(f"*{e}" for e in sorted(ALL_EXTS))),
                ("FictionBook 2.0 (*.fb2, *.zip)", "*.fb2 *.zip"),
                (
                    "Книги для конвертации",
                    " ".join(f"*{e}" for e in sorted(IMPORT_EXTS - {".zip"})),
                ),
                ("Все файлы", "*.*"),
            ],
        )
        if not paths:
            return
        self.import_paths(paths, open_preview=True, switch_tab=True)

    def add_folder(self):
        folder = filedialog.askdirectory(title="Выберите папку с книгами")
        if not folder:
            return
        try:
            found = sorted(
                p for p in Path(folder).rglob("*")
                if p.is_file() and p.suffix.lower() in ALL_EXTS
            )
        except OSError as e:
            self.append_log(f"Ошибка обхода папки: {e}")
            return
        added = sum(1 for p in found if self._add_item(str(p)))
        self.append_log(f"В папке найдено книг: {len(found)}, добавлено в очередь: {added}")
        if added and self.queue:
            self.open_item_live_preview(self.queue[0], switch_tab=False)

    def clear_queue(self):
        if self.running:
            self.append_log("Очередь нельзя очистить во время обработки")
            return
        for item in list(self.queue):
            try:
                item["card"].destroy()
            except Exception:
                pass
        self.queue.clear()
        self.preview_item = None
        self._selected_item = None
        self._update_queue_count()
        self.progress_banner.reset()
        self._update_counter_cards()

    def refresh_models(self):
        """Асинхронно запрашивает client.models.list() с поддержкой API-ключа."""
        url = normalize_base_url(self.url_entry.get())
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, url)
        api_key = self.api_key_entry.get().strip()
        self.save_settings()

        self.refresh_btn.configure(state="disabled", text="Поиск…")
        self.status_badge.set_status("Подключение к серверу…", "loading")
        if not self.running:
            self.progress_bar.set_indeterminate(True)

        engine = FB2RepairEngine(on_log=lambda msg: self._ui(self.append_log, msg))

        def worker():
            try:
                client = engine.make_client(url, api_key=api_key, timeout=15.0)
                models = engine.list_models(client)
                if not models:
                    raise ValueError("сервер вернул пустой список моделей")

                def ok():
                    current = self.model_menu.get()
                    target = current if current in models else models[0]
                    self.model_menu.configure(values=models)
                    self.model_menu.set(target)
                    self.status_badge.set_status(
                        f"Подключено ({len(models)}): {target}", "ok"
                    )
                    self.refresh_btn.configure(state="normal", text="Обновить")
                    if not self.running:
                        self.progress_bar.set_indeterminate(False)
                    self.save_settings()
                    self.append_log(f"[INFO] Подключено к {url}; доступно моделей: {len(models)}")

                self._ui(ok)
            except Exception as e:
                kind, msg = classify_api_error(e)

                def fail():
                    state = "error" if kind == "auth" else ("warn" if kind == "empty" else "idle")
                    self.status_badge.set_status(msg, state)
                    self.refresh_btn.configure(state="normal", text="Обновить")
                    if not self.running:
                        self.progress_bar.set_indeterminate(False)

                self._ui(fail)
                if kind == "auth":
                    engine.error(msg)
                else:
                    engine.warn(f"Не удалось получить список моделей: {e}")

        threading.Thread(target=worker, daemon=True).start()

    # -- запуск и остановка обработки ---------------------------------------

    def run_processing(self):
        if self.running:
            return
        if not self.queue:
            self.append_log("Очередь пуста — добавьте книги (.fb2, .fb2.zip и др.)")
            return
        pending = list(self.queue)
        total = len(pending)
        self.running = True
        self.stop_event.clear()
        self.run_btn.configure(state="disabled", text="Обработка · 0%…")
        self.stop_btn.configure(
            state="normal",
            border_color=ERR_RED,
            text_color=ERR_RED,
            hover_color=ERR_BG,
        )
        self.progress_bar.set_indeterminate(False)

        use_ai = bool(self.var_ai_on.get())
        base_url = normalize_base_url(self.url_entry.get())
        api_key = self.api_key_entry.get().strip()
        chosen = self.model_menu.get()
        model = "" if chosen.startswith("—") else chosen
        self.save_settings()

        if use_ai and not model:
            self.append_log("ИИ включён, но модель не выбрана — обработка пойдёт в режиме lxml")
        save_mode = self.var_save_mode.get()
        flags = {
            "fix_encoding": self.var_fix_encoding.get(),
            "fix_structure": self.var_fix_structure.get(),
            "ai_metadata": self.var_ai_metadata.get(),
            "ai_headings": self.var_ai_headings.get(),
            "ai_ocr": self.var_ai_ocr.get(),
        }

        enabled_stages = {"encoding", "save"}
        if flags["fix_structure"]:
            enabled_stages.add("structure")
        if use_ai and model:
            if flags["ai_metadata"]:
                enabled_stages.add("metadata")
            if flags["ai_headings"]:
                enabled_stages.add("headings")
            if flags["ai_ocr"]:
                enabled_stages.add("ocr")

        self.progress_banner.start_run(Path(pending[0]["path"]).name, enabled_stages)
        self.live_preview.clear_activity()

        def worker():
            totals = {
                "paragraphs_fixed": 0,
                "headings_found": 0,
                "ocr_merged": 0,
                "broken_links_removed": 0,
            }
            saw_auth_error = False

            for idx, item in enumerate(pending):
                if self.stop_event.is_set():
                    break

                def prep_item(it=item):
                    self._set_item_status(it, "В работе…")
                    self._highlight_selected_item(it)
                    self.progress_banner.set_file(Path(it["path"]).name, enabled_stages)
                    it["edits_lbl"].configure(text="подготовка файла…")
                    if (
                        not self.live_preview._file_path
                        or Path(self.live_preview._file_path) != Path(it["path"])
                    ):
                        self.open_item_live_preview(it, switch_tab=False)

                self._ui(prep_item)

                def on_stage_preview(stage, xml_text, st, highlight_text="", it=item):
                    def apply_stage():
                        if it is self._selected_item or it is self.preview_item or total == 1:
                            if (
                                not self.live_preview._file_path
                                or Path(self.live_preview._file_path) != Path(it["path"])
                            ):
                                self.live_preview.load_document(
                                    it["path"],
                                    xml_text,
                                    original_xml=st.get("original_xml") or xml_text,
                                    stage=stage,
                                    save_target=st.get("fixed_path") or it["path"],
                                )
                            else:
                                self.live_preview.update_live_stage(
                                    xml_text,
                                    stage,
                                    st,
                                    highlight_text=highlight_text,
                                )

                    self._ui(apply_stage)

                def on_engine_event(ev: dict, it=item):
                    def handle_ev():
                        etype = ev.get("type")
                        if etype == "stage":
                            sid = ev.get("stage_id", "")
                            st_val = ev.get("state", "pending")
                            detail = ev.get("detail", "")
                            self.progress_banner.set_stage(sid, st_val, detail)
                            if st_val == "active":
                                it["edits_lbl"].configure(text=f"этап: {sid}…")
                        elif etype == "batch":
                            lbl = ev.get("stage_label", "")
                            bi = int(ev.get("batch_idx", 0))
                            bt = int(ev.get("batch_total", 1))
                            det = ev.get("detail", "")
                            self.progress_banner.set_batch(lbl, bi, bt, det)
                            it["edits_lbl"].configure(text=f"ИИ: {lbl} · батч {bi}/{bt}")
                            self.live_preview.push_activity("batch", f"{lbl} · батч {bi}/{bt}: {det}")
                            self.live_preview.set_activity_hint(f"{lbl}: батч {bi}/{bt}")
                        elif etype == "stream":
                            tps = float(ev.get("tok_per_sec", 0.0))
                            toks = int(ev.get("tokens", 0))
                            thk = bool(ev.get("thinking", False))
                            self.progress_banner.set_stream_speed(tps, toks, thk)
                            self.live_preview.set_activity_hint(
                                f"⚡ {tps:.1f} ток/с · {toks} ток. · {ev.get('stage', '')}"
                            )
                        elif etype == "edit":
                            self.live_preview.push_activity(
                                ev.get("kind", "edit"),
                                ev.get("summary", ""),
                                ev.get("search_text", ""),
                            )
                        elif etype == "stats":
                            st_d = ev.get("stats") or {}
                            live_totals = {
                                k: totals[k] + int(st_d.get(k, 0) or 0)
                                for k in totals
                            }
                            self._update_counter_cards(live_totals)
                            self.progress_banner.update_mini_stats(live_totals)
                            self._set_item_edits(it, st_d)

                    self._ui(handle_ev)

                engine = FB2RepairEngine(
                    on_log=lambda msg: self._ui(self.append_log, msg),
                    on_progress=(lambda frac, i=idx: self._ui(self.set_progress, (i + frac) / total)),
                    stop_event=self.stop_event,
                    on_preview=on_stage_preview,
                    on_event=on_engine_event,
                )
                try:
                    stats = engine.process_file(
                        item["path"],
                        use_ai=use_ai,
                        base_url=base_url,
                        api_key=api_key,
                        model=model,
                        save_mode=save_mode,
                        **flags,
                    )
                except Exception as e:
                    stats = {
                        "status": "error",
                        "paragraphs_fixed": 0,
                        "headings_found": 0,
                        "ocr_merged": 0,
                        "broken_links_removed": 0,
                        "fixed_path": None,
                    }
                    self._ui(self.append_log, f"[ERROR] Не удалось обработать {item['path']}: {e}")

                if engine.auth_error:
                    saw_auth_error = True
                item["stats"] = stats

                enc = stats.get("encoding_in")
                if enc:
                    self._ui(lambda it=item, e=enc: it["enc_lbl"].configure(text=f"кодировка: {e}"))
                st = stats.get("status")
                if st == "done":
                    label = "Готово"
                    self.preview_item = item
                    if stats.get("result_xml"):
                        self._ui(
                            lambda it=item, s=stats: self.live_preview.load_document(
                                it["path"],
                                s["result_xml"],
                                original_xml=s.get("original_xml") or s["result_xml"],
                                stage="Готово",
                                save_target=s.get("fixed_path") or it["path"],
                            )
                        )
                elif st == "error":
                    label = "Ошибка"
                else:
                    label = "Остановлено"
                self._ui(self._set_item_status, item, label)
                if stats.get("fixed_path"):
                    self._ui(self._set_item_edits, item, stats)
                for k in totals:
                    totals[k] += int(stats.get(k, 0) or 0)
                snapshot = dict(totals)
                self._ui(self._update_counter_cards, snapshot)
                self._ui(self.progress_banner.update_mini_stats, snapshot)

            def finish():
                self.running = False
                stopped = self.stop_event.is_set()
                self.run_btn.configure(state="normal", text="Запустить обработку")
                self.stop_btn.configure(
                    state="disabled",
                    border_color=BORDER,
                    text_color=TXT_MAIN,
                    hover_color=NEUTRAL_HOVER,
                )
                self.progress_banner.finish_run(stopped=stopped)
                if saw_auth_error:
                    self.status_badge.set_status(
                        "Ошибка авторизации (401/403): проверьте API-ключ", "error"
                    )
                if not stopped:
                    self.set_progress(1.0)
                    self.live_preview.set_activity_hint("Обработка завершена ✓")
                else:
                    self.live_preview.set_activity_hint("Остановлено пользователем")
                self.append_log(
                    "Очередь остановлена пользователем."
                    if stopped
                    else "Обработка очереди завершена."
                )

            self._ui(finish)

        threading.Thread(target=worker, daemon=True).start()

    def stop_processing(self):
        if self.running:
            self.stop_event.set()
            self.append_log("Запрошена остановка — завершаю текущий шаг...")

    # -- карточки-счётчики --------------------------------------------------

    def _update_counter_cards(self, totals: dict | None = None):
        if totals is None:
            totals = {
                "paragraphs_fixed": 0,
                "headings_found": 0,
                "ocr_merged": 0,
                "broken_links_removed": 0,
            }
            for item in self.queue:
                s = item.get("stats") or {}
                for k in totals:
                    totals[k] += int(s.get(k, 0) or 0)
        mapping = (
            ("cnt_par", totals["paragraphs_fixed"]),
            ("cnt_head", totals["headings_found"]),
            ("cnt_ocr", totals["ocr_merged"]),
            ("cnt_links", totals["broken_links_removed"]),
        )
        for attr, val in mapping:
            card = self._stat_cards.get(attr)
            if card is not None:
                card.set_value(int(val), animate=not self._closing)


def _run_self_test(report_path: str | None = None) -> int:
    """Самопроверка собранного приложения (GUI, движок, лайв-превью, API-клиент)."""
    checks: list[str] = []
    app = None
    result = {
        "ok": False,
        "frozen": bool(getattr(sys, "frozen", False)),
        "app_dir": str(get_app_dir()),
        "checks": checks,
        "error": None,
    }
    try:
        ctk.set_appearance_mode("light")
        app = FB2RepairApp(config_path=None)
        app.update()
        assert str(app.cget("fg_color")).upper().lstrip("#") == BG_MAIN.lstrip("#").upper()
        assert hasattr(app, "live_preview") and hasattr(app, "progress_bar") and hasattr(app, "status_badge")
        checks.append("gui_init_ok")

        sample_xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
            'xmlns:l="http://www.w3.org/1999/xlink">\n'
            '  <description><title-info><book-title>Тест EXE</book-title></title-info></description>\n'
            '  <body>\n'
            '    <section><title><p>Глава 1</p></title>\n'
            '      <p><p>Вложенный текст</p> и <a l:href="#missing">ссылка</a>.</p>\n'
            '    </section>\n'
            '    <binary id="c.png" content-type="image/png">QUJD</binary>\n'
            '  </body>\n'
            '</FictionBook>\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src = tmp_dir / "probe.fb2"
            src.write_text(sample_xml, encoding="utf-8")

            eng = FB2RepairEngine()
            stats = eng.process_file(src, use_ai=False, save_mode="sidecar")
            assert stats["status"] == "done", f"unexpected status: {stats}"
            assert stats["broken_links_removed"] == 1
            out_txt = Path(stats["fixed_path"]).read_text(encoding="utf-8")
            assert "#missing" not in out_txt and "QUJD" in out_txt
            checks.append("engine_repair_ok")

            app.live_preview.load_document(
                str(src),
                out_txt,
                original_xml=out_txt,
                stage="Готово",
                save_target=str(tmp_dir / "live_saved.fb2"),
            )
            app.live_preview.meta_title_entry.delete(0, "end")
            app.live_preview.meta_title_entry.insert(0, "Обновлённый заголовок")
            app.live_preview.meta_apply_btn.invoke()
            app.update()
            saved_ok, saved_path = app.live_preview.save_changes()
            assert saved_ok, f"live save failed: {saved_path}"
            saved_txt = Path(saved_path).read_text(encoding="utf-8")
            assert "Обновлённый заголовок" in saved_txt and "QUJD" in saved_txt
            checks.append("live_preview_save_ok")

        assert normalize_base_url("127.0.0.1:1337") == "http://127.0.0.1:1337/v1"
        client = FB2RepairEngine().make_client("http://127.0.0.1:1337/v1", api_key="test-key")
        assert client is not None
        checks.append("api_client_ok")

        app.clipboard_clear()
        app.clipboard_append("  atomic-exe-key\n")
        app.update()
        assert app.paste_api_key() is True
        assert app.api_key_entry.get() == "atomic-exe-key"
        assert app.api_key_entry.cget("show") == "•"
        checks.append("clipboard_paste_ok")

        result["ok"] = True
        return 0
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return 1
    finally:
        if app is not None:
            try:
                app._on_close()
            except Exception:
                pass
        if report_path:
            try:
                Path(report_path).write_text(
                    json.dumps(result, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass


def main():
    args = sys.argv[1:]
    if args and args[0] == "--self-test":
        report = args[1] if len(args) > 1 else None
        sys.exit(_run_self_test(report))
    ctk.set_appearance_mode("light")
    app = FB2RepairApp()
    app.mainloop()


if __name__ == "__main__":
    main()
