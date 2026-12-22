# -*- coding: utf-8 -*-
"""Локальная XSD-валидация FictionBook и безопасная запись итогового FB2.

Готовым считается только документ, прошедший официальную схему после
консервативного детерминированного автофикса. Если исправить документ не
удалось, исходный файл не перезаписывается: кандидат сохраняется с суффиксом
``_invalid`` рядом с подробным отчётом XSD.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from lxml import etree

from .. import diskspace

NS_FB2 = "http://www.gribuser.ru/xml/fictionbook/2.0"
NS_XLINK = "http://www.w3.org/1999/xlink"
NS_XML = "http://www.w3.org/XML/1998/namespace"
F = f"{{{NS_FB2}}}"
XLINK_HREF = f"{{{NS_XLINK}}}href"
XLINK_TYPE = f"{{{NS_XLINK}}}type"
XML_LANG = f"{{{NS_XML}}}lang"
XML_DECL_RE = re.compile(r"^\ufeff?\s*<\?xml[^>]*\?>", re.IGNORECASE)
DATE_VALUE_RE = re.compile(r"^-?\d{4}-\d{2}-\d{2}(Z|[+-]\d{2}:\d{2})?$")
SCHEMA_FILES = (
    "FictionBook.xsd",
    "FictionBookGenres.xsd",
    "FictionBookLang.xsd",
    "FictionBookLinks.xsd",
)

_SCHEMA = None
_SCHEMA_ERROR = None
_GENRE_VALUES = None

_KNOWN_ELEMENTS = {
    "FictionBook", "stylesheet", "description", "title-info", "src-title-info",
    "document-info", "publish-info", "custom-info", "output", "body", "binary",
    "author", "first-name", "middle-name", "last-name", "nickname", "home-page",
    "email", "id", "genre", "book-title", "annotation", "keywords", "date",
    "coverpage", "image", "lang", "src-lang", "translator", "sequence",
    "program-used", "src-url", "src-ocr", "version", "history", "publisher",
    "city", "year", "isbn", "book-name", "part", "output-document-class",
    "epigraph", "title", "section", "p", "subtitle", "poem", "stanza", "v",
    "cite", "empty-line", "table", "tr", "th", "td", "text-author", "strong",
    "emphasis", "style", "a", "strikethrough", "sub", "sup", "code",
}

_INLINE_ELEMENTS = {
    "strong", "emphasis", "style", "a", "strikethrough", "sub", "sup", "code", "image",
}

_TEXTFIELD_ELEMENTS = {
    "first-name", "middle-name", "last-name", "nickname", "book-title", "keywords",
    "program-used", "src-ocr", "home-page",
}

_ALLOWED_ATTRS = {
    "FictionBook": set(),
    "stylesheet": {"type"},
    "description": set(),
    "title-info": set(),
    "src-title-info": set(),
    "document-info": set(),
    "publish-info": set(),
    "custom-info": {"info-type"},
    "output": {"mode", "include-all", "price", "currency"},
    "binary": {"id", "content-type"},
    "author": set(),
    "genre": {"match"},
    "annotation": {"id", XML_LANG},
    "date": {"value", XML_LANG},
    "coverpage": set(),
    "lang": set(),
    "src-lang": set(),
    "sequence": {"name", "number", XML_LANG},
    "version": set(),
    "id": set(),
    "year": set(),
    "isbn": set(),
    "book-name": set(),
    "publisher": set(),
    "city": set(),
    "part": {XLINK_TYPE, XLINK_HREF, "include"},
    "output-document-class": {"name", "create", "price"},
    "section": {"id", XML_LANG},
    "title": {XML_LANG},
    "epigraph": {"id"},
    "poem": {"id", XML_LANG},
    "stanza": {XML_LANG},
    "cite": {"id", XML_LANG},
    "p": {"id", "style", XML_LANG},
    "subtitle": {"id", "style", XML_LANG},
    "v": {"id", "style", XML_LANG},
    "text-author": {"id", "style", XML_LANG},
    "empty-line": set(),
    "table": {"id", "style"},
    "tr": {"align"},
    "td": {"id", "style", "colspan", "rowspan", "align", "valign", XML_LANG},
    "th": {"id", "style", "colspan", "rowspan", "align", "valign", XML_LANG},
    "style": {"name", XML_LANG},
    "a": {XLINK_TYPE, XLINK_HREF, "type"},
    "strong": {XML_LANG},
    "emphasis": {XML_LANG},
    "strikethrough": {XML_LANG},
    "sub": {XML_LANG},
    "sup": {XML_LANG},
    "code": {XML_LANG},
}

_ORDER_ROOT = {"stylesheet": 0, "description": 1, "body": 2, "binary": 3}
_ORDER_DESCRIPTION = {
    "title-info": 0, "src-title-info": 1, "document-info": 2, "publish-info": 3,
    "custom-info": 4, "output": 5,
}
_ORDER_TITLE_INFO = {
    "genre": 0, "author": 1, "book-title": 2, "annotation": 3, "keywords": 4,
    "date": 5, "coverpage": 6, "lang": 7, "src-lang": 8, "translator": 9,
    "sequence": 10,
}
_ORDER_DOCUMENT_INFO = {
    "author": 0, "program-used": 1, "date": 2, "src-url": 3, "src-ocr": 4,
    "id": 5, "version": 6, "history": 7, "publisher": 8,
}
_ORDER_PUBLISH_INFO = {
    "book-name": 0, "publisher": 1, "city": 2, "year": 3, "isbn": 4, "sequence": 5,
}
_ORDER_AUTHOR = {
    "first-name": 0, "middle-name": 1, "last-name": 2, "nickname": 3,
    "home-page": 4, "email": 5, "id": 6,
}
_SECTION_HEADER = {"title", "epigraph", "image", "annotation"}


@dataclass
class Fb2SaveResult:
    ok: bool
    valid: bool
    path: Path | None
    target_path: Path
    report_path: Path | None = None
    errors: tuple[str, ...] = ()
    fixed: bool = False
    xml_text: str = ""
    message: str = ""
    actions: list[str] = field(default_factory=list)
    empty_content: bool = False
    error_kind: str = ""  # "no_space" | "unavailable": запись не удалась из-за места или пропавшего тома


def get_schema_dir() -> Path:
    """Находит локальные XSD в исходниках или в PyInstaller ``_MEIPASS``."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.extend([Path(meipass) / "schemas", Path(meipass) / "studio_v2" / "schemas"])
    candidates.append(Path(__file__).resolve().parent / "schemas")
    candidates.append(Path(__file__).resolve().parents[3] / "schemas")
    for cand in candidates:
        if (cand / "FictionBook.xsd").is_file():
            return cand
    return candidates[-1]


def load_schema():
    """Загружает и кэширует схему; связанные XSD разрешаются локально."""
    global _SCHEMA, _SCHEMA_ERROR
    if _SCHEMA is not None or _SCHEMA_ERROR is not None:
        if _SCHEMA_ERROR is not None:
            raise _SCHEMA_ERROR
        return _SCHEMA
    try:
        schema_path = get_schema_dir() / "FictionBook.xsd"
        if not schema_path.is_file():
            raise FileNotFoundError(f"Не найдена локальная XSD-схема FictionBook: {schema_path}")
        parser = etree.XMLParser(resolve_entities=False, recover=False)
        schema_doc = etree.parse(str(schema_path), parser)
        _SCHEMA = etree.XMLSchema(schema_doc)
        return _SCHEMA
    except Exception as exc:  # fail closed: без схемы успешную запись не объявляем
        _SCHEMA_ERROR = exc
        raise


def _local_name(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _namespace(tag) -> str:
    if isinstance(tag, str) and tag.startswith("{"):
        return tag[1:].split("}", 1)[0]
    return ""


def _q(name: str) -> str:
    return f"{F}{name}"


def _children(el, name: str | None = None) -> list:
    out = [c for c in el if isinstance(c.tag, str)]
    if name is not None:
        out = [c for c in out if _local_name(c.tag) == name.lower()]
    return out


def _first(el, name: str):
    name = name.lower()
    for c in el:
        if isinstance(c.tag, str) and _local_name(c.tag) == name:
            return c
    return None


def _ensure_child(parent, name: str, *, text: str | None = None, pos: int | None = None):
    child = _first(parent, name)
    if child is None:
        child = etree.Element(_q(name))
        if text is not None:
            child.text = text
        if pos is None or pos < 0 or pos >= len(parent):
            parent.append(child)
        else:
            parent.insert(pos, child)
    elif text is not None and not (child.text or "").strip():
        child.text = text
    return child


def _sort_children(parent, ranks: dict[str, int]) -> None:
    children = list(parent)
    ordered = sorted(enumerate(children), key=lambda pair: (ranks.get(_local_name(pair[1].tag), 999), pair[0]))
    for child in children:
        parent.remove(child)
    for _, child in ordered:
        parent.append(child)


def _append_text_to_previous(parent, idx: int, text: str) -> None:
    if not text:
        return
    if idx > 0:
        prev = parent[idx - 1]
        prev.tail = (prev.tail or "") + text
    else:
        parent.text = (parent.text or "") + text


def _unwrap_element(el) -> bool:
    parent = el.getparent()
    if parent is None:
        return False
    idx = parent.index(el)
    if el.text:
        _append_text_to_previous(parent, idx, el.text)
    children = list(el)
    for offset, child in enumerate(children):
        el.remove(child)
        parent.insert(idx + offset, child)
    if el.tail:
        if children:
            last = children[-1]
            last.tail = (last.tail or "") + el.tail
        else:
            _append_text_to_previous(parent, idx, el.tail)
    el.tail = None
    parent.remove(el)
    return True


def _text_of(el) -> str:
    if el is None:
        return ""
    return "".join(el.itertext()).strip()


def _set_text(el, value: str) -> None:
    for child in list(el):
        el.remove(child)
    el.text = value


def _genre_values() -> set[str]:
    global _GENRE_VALUES
    if _GENRE_VALUES is not None:
        return _GENRE_VALUES
    values = {"prose_classic"}
    try:
        doc = etree.parse(str(get_schema_dir() / "FictionBookGenres.xsd"))
        ns = {"xs": "http://www.w3.org/2001/XMLSchema"}
        for node in doc.findall(".//xs:enumeration", ns):
            val = str(node.get("value") or "").strip()
            if val:
                values.add(val)
    except Exception:
        pass
    _GENRE_VALUES = values
    return values


def _detect_lang(root) -> str:
    from ..languages.base import detect_body_language
    return detect_body_language(root)


def _make_author(first: str = "Unknown", last: str = "Unknown"):
    author = etree.Element(_q("author"))
    fn = etree.SubElement(author, _q("first-name"))
    fn.text = first or "Unknown"
    ln = etree.SubElement(author, _q("last-name"))
    ln.text = last or "Unknown"
    return author


def _dedupe_children(parent, names: set[str]) -> None:
    for name in names:
        els = _children(parent, name)
        if len(els) <= 1:
            continue
        keep = next((el for el in els if _text_of(el)), els[0])
        for el in els:
            if el is keep:
                continue
            if not _text_of(keep) and _text_of(el):
                keep.text = el.text
            parent.remove(el)


def _fix_author(author, actions: list[str]) -> None:
    _dedupe_children(author, {"first-name", "middle-name", "last-name", "nickname", "id"})
    first = _first(author, "first-name")
    middle = _first(author, "middle-name")
    last = _first(author, "last-name")
    nickname = _first(author, "nickname")
    has_first = first is not None and bool(_text_of(first))
    has_middle = middle is not None and bool(_text_of(middle))
    has_last = last is not None and bool(_text_of(last))
    has_nick = nickname is not None and bool(_text_of(nickname))

    if has_nick and not has_first and not has_middle and not has_last:
        # Ветка authorType с одним <nickname>: пустые first/middle/last нарушают XSD.
        for empty_el in (first, middle, last):
            if empty_el is not None:
                author.remove(empty_el)
                actions.append("Удалён пустой элемент имени автора при наличии псевдонима")
    else:
        # Ветка authorType (first-name, [middle-name], last-name, [nickname], ...):
        # всегда переиспользуем существующие теги, чтобы не плодить дубли.
        if not has_first and not has_last and not has_nick:
            if first is None:
                first = etree.Element(_q("first-name"))
                author.insert(0, first)
            first.text = "Unknown"
            if last is None:
                last = etree.Element(_q("last-name"))
                author.append(last)
            last.text = "Unknown"
            actions.append("Восстановлено обязательное имя автора")
        else:
            if not has_first:
                if first is None:
                    first = etree.Element(_q("first-name"))
                    author.insert(0, first)
                first.text = "Unknown"
                actions.append("Добавлено обязательное имя автора")
            if not has_last:
                if last is None:
                    last = etree.Element(_q("last-name"))
                    author.append(last)
                last.text = "Unknown"
                actions.append("Добавлена обязательная фамилия автора")
    _sort_children(author, _ORDER_AUTHOR)


def _fix_title_info(ti, root, fallback_title: str, actions: list[str]) -> None:
    genres = _children(ti, "genre")
    if not genres:
        genre = etree.Element(_q("genre"))
        genre.text = "prose_classic"
        ti.insert(0, genre)
        genres = [genre]
        actions.append("Добавлен обязательный жанр")
    valid_genres = _genre_values()
    for genre in genres:
        value = _text_of(genre).strip().lower().replace("-", "_").replace(" ", "_")
        if value not in valid_genres:
            low = value
            if "poet" in low or "verse" in low:
                value = "foreign_poetry"
            elif "detect" in low:
                value = "detective"
            elif "child" in low:
                value = "children"
            elif "fantas" in low:
                value = "foreign_fantasy"
            elif "prose" in low or "classic" in low:
                value = "prose_classic"
            else:
                value = "prose_classic"
            genre.text = value
            actions.append("Исправлено недопустимое значение жанра")
        if genre.get("match") is not None and not str(genre.get("match")).strip().lstrip("-").isdigit():
            del genre.attrib["match"]

    authors = _children(ti, "author")
    if not authors:
        ti.append(_make_author())
        actions.append("Добавлен обязательный автор")
    else:
        for author in authors:
            _fix_author(author, actions)

    _dedupe_children(ti, {"book-title", "annotation", "keywords", "date", "coverpage", "lang", "src-lang"})
    bt = _ensure_child(ti, "book-title", text=fallback_title or "Без названия")
    if not _text_of(bt):
        bt.text = fallback_title or "Без названия"
        actions.append("Добавлено обязательное название книги")

    coverpage = _first(ti, "coverpage")
    if coverpage is not None:
        for child in list(coverpage):
            if not isinstance(child.tag, str) or _local_name(child.tag) != "image":
                coverpage.remove(child)
        if not _children(coverpage, "image"):
            ti.remove(coverpage)
            actions.append("Удалён пустой блок coverpage")

    lang = _ensure_child(ti, "lang", text=_detect_lang(root))
    if not _text_of(lang):
        lang.text = _detect_lang(root)
        actions.append("Добавлен обязательный язык книги")

    for translator in _children(ti, "translator"):
        _fix_author(translator, actions)

    _sort_children(ti, _ORDER_TITLE_INFO)


def _fix_document_info(di, title_info, fallback_title: str, actions: list[str]) -> dict[str, str]:
    authors = _children(di, "author")
    title_author_first = ""
    title_author_last = ""
    if title_info is not None:
        for author in _children(title_info, "author"):
            title_author_first = _text_of(_first(author, "first-name"))
            title_author_last = _text_of(_first(author, "last-name"))
            break
    if authors:
        for author in authors:
            _fix_author(author, actions)
    else:
        di.append(_make_author(title_author_first or "Unknown", title_author_last or "Unknown"))
        actions.append("Добавлена обязательная информация об авторе документа")

    _dedupe_children(di, {"program-used", "date", "src-ocr", "id", "version", "history"})
    date_el = _ensure_child(di, "date")
    if not _text_of(date_el):
        date_el.text = str(date_el.get("value") or date.today().isoformat())
        actions.append("Добавлена обязательная дата документа")
    if date_el.get("value") and not DATE_VALUE_RE.match(date_el.get("value").strip()):
        del date_el.attrib["value"]

    id_el = _ensure_child(di, "id")
    if not _text_of(id_el):
        seed = f"{fallback_title}|{title_author_first}|{title_author_last}"
        id_el.text = "fb2-repair-" + hashlib.sha256(seed.encode("utf-8", errors="ignore")).hexdigest()[:20]
        actions.append("Добавлен обязательный идентификатор документа")

    version = _ensure_child(di, "version", text="1.0")
    try:
        float(_text_of(version))
    except ValueError:
        version.text = "1.0"
        actions.append("Исправлена версия документа")

    for pub in _children(di, "publisher"):
        _fix_author(pub, actions)

    _sort_children(di, _ORDER_DOCUMENT_INFO)
    return {
        "first": title_author_first,
        "last": title_author_last,
        "id": _text_of(id_el),
    }


_GYEAR_RE = re.compile(r"^-?\d{4}(?:Z|[+-]\d{2}:\d{2})?$")


def _fix_publish_info(pi, actions: list[str]) -> None:
    _dedupe_children(pi, {"book-name", "publisher", "city", "year", "isbn"})
    year_el = _first(pi, "year")
    if year_el is not None:
        raw_year = _text_of(year_el)
        if not _GYEAR_RE.match(raw_year):
            m = re.search(r"\b(\d{4})\b", raw_year)
            if m:
                _set_text(year_el, m.group(1))
                actions.append("Исправлен формат года издания в publish-info")
            else:
                pi.remove(year_el)
                actions.append("Удалён некорректный год издания в publish-info")
    _sort_children(pi, _ORDER_PUBLISH_INFO)


def _fix_metadata(root, fallback_title: str, actions: list[str]) -> None:
    description = _first(root, "description")
    if description is None:
        description = etree.Element(_q("description"))
        stylesheets = _children(root, "stylesheet")
        root.insert(len(stylesheets), description)
        actions.append("Добавлен обязательный блок description")
    # В схеме допустим один description: переносим недостающие блоки из лишних и убираем дубли.
    for extra in _children(root, "description"):
        if extra is description:
            continue
        for child in list(extra):
            extra.remove(child)
            description.append(child)
        root.remove(extra)
        actions.append("Объединены повторные блоки description")

    _dedupe_children(description, {"title-info", "src-title-info", "document-info", "publish-info"})

    ti = _first(description, "title-info")
    if ti is None:
        ti = etree.Element(_q("title-info"))
        description.insert(0, ti)
        actions.append("Добавлен обязательный title-info")
    _fix_title_info(ti, root, fallback_title, actions)

    sti = _first(description, "src-title-info")
    if sti is not None:
        _fix_title_info(sti, root, fallback_title, actions)

    di = _first(description, "document-info")
    if di is None:
        di = etree.Element(_q("document-info"))
        description.append(di)
        actions.append("Добавлен обязательный document-info")
    _fix_document_info(di, ti, fallback_title, actions)

    pi = _first(description, "publish-info")
    if pi is not None:
        _fix_publish_info(pi, actions)

    _sort_children(description, _ORDER_DESCRIPTION)


def _fix_body_strays(body, actions: list[str]) -> None:
    # Оборачиваем контентные прогоны вне <section> в секции, сохраняя порядок.
    changed = True
    guard = 0
    while changed and guard < 10:
        changed = False
        guard += 1
        children = list(body)
        seen_section = False
        idx = 0
        while idx < len(children):
            child = children[idx]
            name = _local_name(child.tag)
            if name == "section":
                seen_section = True
                idx += 1
                continue
            if not seen_section and name in {"image", "title", "epigraph"}:
                idx += 1
                continue
            sec = etree.Element(_q("section"))
            body.insert(idx, sec)
            while idx + 1 < len(body):
                nxt = body[idx + 1]
                nxt_name = _local_name(nxt.tag)
                if nxt_name == "section":
                    break
                if not seen_section and nxt_name in {"image", "title", "epigraph"}:
                    break
                body.remove(nxt)
                sec.append(nxt)
            actions.append("Контент вне секции обёрнут в <section>")
            changed = True
            children = list(body)
            seen_section = True
            idx += 2


def _fix_bodies(root, fallback_title: str, actions: list[str], errors: list[str] | None = None) -> None:
    bodies = _children(root, "body")
    if not bodies:
        # Не подменяем отсутствующий контент фиктивным текстом: помечаем ошибку.
        if errors is not None:
            errors.append("empty_content")
        actions.append("Отсутствует body: контент книги пуст (empty_content)")
        return
    if len(bodies) > 2:
        main_notes = bodies[1]
        for extra in bodies[2:]:
            for child in list(extra):
                extra.remove(child)
                if _local_name(child.tag) == "section":
                    main_notes.append(child)
            root.remove(extra)
        bodies = _children(root, "body")
        actions.append("Лишние body объединены со сносками")
    for i, body in enumerate(bodies):
        if i == 0:
            body.attrib.pop("name", None)
        else:
            body.set("name", "notes")
        _fix_body_strays(body, actions)
        preamble = [c for c in _children(body) if _local_name(c.tag) in {"image", "title", "epigraph"}]
        rest = [c for c in _children(body) if _local_name(c.tag) == "section"]
        # Дубли image/title вне схемы оставляем последующему валидатору: безопасно переносить нечего.
        for child in preamble + rest:
            body.remove(child)
        ranks = {"image": 0, "title": 1, "epigraph": 2}
        for child in sorted(preamble, key=lambda c: ranks.get(_local_name(c.tag), 9)):
            body.append(child)
        for child in rest:
            body.append(child)
    has_content = False
    for body in bodies:
        if _text_of(body):
            has_content = True
            break
        if any(
            _local_name(el.tag) in {"image", "table"}
            for el in body.iter()
            if isinstance(el.tag, str)
        ):
            has_content = True
            break
    if not has_content:
        if errors is not None:
            errors.append("empty_content")
        actions.append("Пустой body: контент книги отсутствует (empty_content)")


def _fix_binaries(root, actions: list[str]) -> None:
    binaries = [el for el in root.iter() if _local_name(el.tag) == "binary"]
    for binary in binaries:
        parent = binary.getparent()
        if parent is not None and parent is not root:
            parent.remove(binary)
            root.append(binary)
            actions.append("Binary перенесён в корень документа")
        compact = "".join((binary.text or "").split())
        if not compact:
            if binary.getparent() is not None:
                binary.getparent().remove(binary)
                actions.append("Удалён пустой binary")
            continue
        padded = compact + ("=" * (-len(compact) % 4))
        try:
            raw = base64.b64decode(padded, validate=True)
        except Exception:
            if binary.getparent() is not None:
                binary.getparent().remove(binary)
                actions.append("Удалён binary с недопустимым Base64")
            continue
        binary.text = compact
        if not (binary.get("id") or "").strip():
            binary.set("id", "binary-" + hashlib.sha256(raw).hexdigest()[:12])
            actions.append("Binary получил отсутствующий id")
        if not (binary.get("content-type") or "").strip():
            if raw.startswith(b"\x89PNG"):
                ctype = "image/png"
            elif raw.startswith(b"\xff\xd8\xff"):
                ctype = "image/jpeg"
            elif raw.startswith((b"GIF87a", b"GIF89a")):
                ctype = "image/gif"
            elif raw.startswith(b"RIFF"):
                ctype = "image/webp"
            elif raw.lstrip().startswith(b"<svg"):
                ctype = "image/svg+xml"
            else:
                ctype = "application/octet-stream"
            binary.set("content-type", ctype)
            actions.append("Binary получил отсутствующий content-type")


def _fix_attributes(root, actions: list[str]) -> None:
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        name = _local_name(el.tag)
        # Обычные href/type в ссылках и картинках приводим к xlink-атрибутам схемы.
        if name in {"a", "image", "part"}:
            plain_href = el.get("href")
            if plain_href is not None:
                if el.get(XLINK_HREF) is None:
                    el.set(XLINK_HREF, plain_href)
                del el.attrib["href"]
                actions.append("href ссылки приведён к xlink:href")
            if name in {"image", "part"}:
                plain_type = el.get("type")
                if plain_type is not None:
                    if el.get(XLINK_TYPE) is None:
                        el.set(XLINK_TYPE, plain_type)
                    del el.attrib["type"]
        if el.get(XLINK_TYPE) is not None and el.get(XLINK_TYPE) != "simple":
            el.set(XLINK_TYPE, "simple")

        if name == "image":
            parent = el.getparent()
            parent_name = _local_name(parent.tag) if parent is not None and isinstance(parent.tag, str) else ""
            if parent_name in {"body", "section"}:
                allowed = {XLINK_TYPE, XLINK_HREF, "alt", "title", "id"}
            else:
                allowed = {XLINK_TYPE, XLINK_HREF, "alt"}
        elif name in {"strong", "emphasis", "style", "strikethrough", "sub", "sup", "code"} and any(
            _local_name(a.tag) == "a" for a in el.iterancestors()
        ):
            # Внутри <a> схема использует styleLinkType — без xml:lang и без style/@name.
            allowed = set()
        elif name == "body":
            allowed = {XML_LANG, "name"}
        elif name in _TEXTFIELD_ELEMENTS:
            allowed = {XML_LANG}
        else:
            allowed = set(_ALLOWED_ATTRS.get(name, set()))
        for attr in list(el.attrib.keys()):
            if attr not in allowed:
                del el.attrib[attr]
                actions.append(f"Удалён неподдерживаемый атрибут {attr} у <{name}>")

        if name == "stylesheet" and not (el.get("type") or "").strip():
            el.set("type", "text/css")
        elif name == "style" and "name" in allowed and not (el.get("name") or "").strip():
            el.set("name", "emphasis")
        elif name == "sequence":
            if not (el.get("name") or "").strip():
                el.set("name", "Book series")
            if el.get("number") is not None and not el.get("number").strip().lstrip("-").isdigit():
                del el.attrib["number"]
        elif name == "custom-info" and not (el.get("info-type") or "").strip():
            el.set("info-type", "custom")
        elif name == "output":
            if el.get("mode") not in {"free", "paid"}:
                el.set("mode", "free")
            if el.get("include-all") not in {"require", "allow", "deny"}:
                el.set("include-all", "allow")
        elif name == "part" and el.get("include") not in {"require", "allow", "deny"}:
            el.set("include", "allow")
        elif name == "output-document-class" and not (el.get("name") or "").strip():
            el.set("name", "document")
        elif name == "date" and el.get("value") and not DATE_VALUE_RE.match(el.get("value").strip()):
            del el.attrib["value"]
        elif name == "tr" and el.get("align") not in {None, "left", "right", "center"}:
            del el.attrib["align"]
        elif name in {"td", "th"}:
            if el.get("align") not in {None, "left", "right", "center"}:
                del el.attrib["align"]
            if el.get("valign") not in {None, "top", "middle", "bottom"}:
                del el.attrib["valign"]
            for dim in ("colspan", "rowspan"):
                if el.get(dim) is not None and not el.get(dim).strip().isdigit():
                    del el.attrib[dim]


def _valid_ncname(value: str) -> bool:
    if not value or any(ch.isspace() for ch in value):
        return False
    first = value[0]
    return not (first.isdigit() or first in "-.:")


def _fix_ids_and_links(root, actions: list[str]) -> dict[str, str]:
    seen: dict[str, int] = {}
    renames: dict[str, str] = {}
    for el in list(root.iter()):
        if not isinstance(el.tag, str) or "id" not in el.attrib:
            continue
        old = el.get("id") or ""
        new = old.strip()
        if not _valid_ncname(new):
            base = re.sub(r"[^A-Za-z0-9_.-]+", "-", new).strip("-._") or "id"
            if base and (base[0].isdigit() or base[0] in "-.:"):
                base = "fb2-" + base
            new = base or "fb2-id"
        count = seen.get(new, 0) + 1
        seen[new] = count
        if count > 1:
            new = f"{new}-{count}"
            seen[new] = 1
        if new != old:
            el.set("id", new)
            actions.append("Исправлен недопустимый или повторяющийся id")
            if old not in renames:
                renames[old] = new
    if renames:
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            href = el.get(XLINK_HREF)
            if href and href.startswith("#") and href[1:] in renames:
                el.set(XLINK_HREF, "#" + renames[href[1:]])

    ids = {el.get("id") for el in root.iter() if isinstance(el.tag, str) and el.get("id")}
    # Вложенные <a> схема запрещает: внутреннюю ссылку разворачиваем в текст.
    for el in list(root.iter()):
        if _local_name(el.tag) == "a" and any(_local_name(a.tag) == "a" for a in el.iterancestors()):
            _unwrap_element(el)
            actions.append("Развёрнута вложенная ссылка")
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        name = _local_name(el.tag)
        if name == "a":
            href = el.get(XLINK_HREF)
            if not href:
                _unwrap_element(el)
                actions.append("Развёрнута ссылка без адреса")
            elif href.startswith("#") and href[1:] not in ids:
                _unwrap_element(el)
                actions.append("Битый внутренний якорь заменён обычным текстом")
        elif name == "image":
            href = el.get(XLINK_HREF) or ""
            if href.startswith("#") and href[1:] not in ids:
                el.attrib.pop(XLINK_HREF, None)
                el.attrib.pop(XLINK_TYPE, None)
                actions.append("Убрана ссылка картинки на отсутствующий binary")
            elif href and not href.startswith("#") and href in ids:
                el.set(XLINK_HREF, "#" + href)
    return renames


def _wrap_stray_text(parent, wrapper_name: str, actions: list[str], *, tag_for_text: str | None = None) -> None:
    if parent.text and parent.text.strip():
        wrapper = etree.Element(_q(tag_for_text or wrapper_name))
        wrapper.text = parent.text
        parent.text = None
        parent.insert(0, wrapper)
        actions.append(f"Свободный текст обёрнут в <{wrapper_name}>")
    for child in list(parent):
        if child.tail and child.tail.strip():
            wrapper = etree.Element(_q(tag_for_text or wrapper_name))
            wrapper.text = child.tail
            child.tail = None
            parent.insert(parent.index(child) + 1, wrapper)
            actions.append(f"Свободный текст обёрнут в <{wrapper_name}>")


def _fix_nested_paragraphs(root, actions: list[str]) -> None:
    changed = True
    guard = 0
    while changed and guard < 20:
        changed = False
        guard += 1
        for p in [el for el in root.iter() if _local_name(el.tag) == "p"]:
            for child in list(p):
                if _local_name(child.tag) == "p":
                    _unwrap_element(child)
                    actions.append("Вложенный абзац развёрнут в родительский")
                    changed = True


def _fix_tables(root, actions: list[str]) -> None:
    for table in [el for el in root.iter() if _local_name(el.tag) == "table"]:
        _wrap_stray_text(table, "tr", actions)
        for child in list(table):
            if _local_name(child.tag) == "tr":
                continue
            td = etree.Element(_q("td"))
            tr = etree.Element(_q("tr"))
            tr.append(td)
            idx = table.index(child)
            table.insert(idx, tr)
            if _local_name(child.tag) == "p":
                td.text = child.text
                for sub in list(child):
                    child.remove(sub)
                    td.append(sub)
                if child.tail:
                    td.tail = child.tail
                    child.tail = None
                table.remove(child)
            else:
                table.remove(child)
                td.append(child)
            actions.append("Контент таблицы обёрнут в строку и ячейку")
        if not _children(table, "tr"):
            parent = table.getparent()
            if parent is not None:
                parent.remove(table)
                actions.append("Удалена пустая таблица")
            continue
        for tr in _children(table, "tr"):
            _wrap_stray_text(tr, "td", actions)
            for child in list(tr):
                if _local_name(child.tag) in {"th", "td"}:
                    continue
                td = etree.Element(_q("td"))
                idx = tr.index(child)
                tr.insert(idx, td)
                if _local_name(child.tag) == "p":
                    td.text = child.text
                    for sub in list(child):
                        child.remove(sub)
                        td.append(sub)
                    if child.tail:
                        td.tail = child.tail
                        child.tail = None
                else:
                    td.append(child)
                tr.remove(child)
                actions.append("Контент строки таблицы обёрнут в ячейку")
            if not _children(tr):
                table.remove(tr)
                actions.append("Удалена пустая строка таблицы")
        if not _children(table, "tr"):
            parent = table.getparent()
            if parent is not None:
                parent.remove(table)
                actions.append("Удалена пустая таблица")


def _fix_special_blocks(root, actions: list[str]) -> None:
    _fix_tables(root, actions)
    # <td>/<th> по схеме не содержат <p>: разворачиваем такие абзацы, сохраняя содержимое.
    for cell in [el for el in root.iter() if _local_name(el.tag) in {"td", "th"}]:
        for child in list(cell):
            if _local_name(child.tag) == "p":
                _unwrap_element(child)
                actions.append("Абзац в ячейке таблицы развёрнут в её текст")
        if cell.text and cell.text.strip():
            pass  # прямой текст в mixed td допустим

    for subtitle in [el for el in root.iter() if _local_name(el.tag) == "subtitle"]:
        for child in list(subtitle):
            if _local_name(child.tag) == "p":
                _unwrap_element(child)
                actions.append("Вложенный абзац в subtitle развёрнут")

    for title in [el for el in root.iter() if _local_name(el.tag) == "title"]:
        _wrap_stray_text(title, "p", actions)
        for child in list(title):
            if _local_name(child.tag) not in {"p", "empty-line"}:
                _unwrap_element(child)
                actions.append("Неподдерживаемый элемент заголовка развёрнут")

    for stanza in [el for el in root.iter() if _local_name(el.tag) == "stanza"]:
        _wrap_stray_text(stanza, "v", actions)
        for child in list(stanza):
            name = _local_name(child.tag)
            if name == "p":
                child.tag = _q("v")
                actions.append("Абзац строфы приведён к <v>")
            elif name not in {"title", "subtitle", "v"}:
                _unwrap_element(child)
        ordered = []
        ordered.extend(_children(stanza, "title")[:1])
        ordered.extend(_children(stanza, "subtitle"))
        ordered.extend([c for c in _children(stanza) if _local_name(c.tag) == "v"])
        ordered.extend([c for c in _children(stanza) if _local_name(c.tag) not in {"title", "subtitle", "v"}])
        for child in list(stanza):
            stanza.remove(child)
        for child in ordered:
            stanza.append(child)
        if not _children(stanza, "v"):
            parent = stanza.getparent()
            if parent is not None:
                parent.remove(stanza)
                actions.append("Удалена пустая строфа стихотворения")

    for poem in [el for el in root.iter() if _local_name(el.tag) == "poem"]:
        _wrap_stray_text(poem, "v", actions)
        children = list(poem)
        rebuilt: list = []
        rebuilt.extend([c for c in children if _local_name(c.tag) == "title"][:1])
        rebuilt.extend([c for c in children if _local_name(c.tag) == "epigraph"])
        middle = [
            c for c in children
            if _local_name(c.tag) not in {"title", "epigraph", "text-author", "date"}
        ]
        run: list = []

        def flush_run() -> None:
            if not run:
                return
            stanza = etree.Element(_q("stanza"))
            for item in run:
                if _local_name(item.tag) == "p":
                    item.tag = _q("v")
                stanza.append(item)
            rebuilt.append(stanza)
            actions.append("Строки стихотворения обёрнуты в <stanza>")
            run.clear()

        for child in middle:
            name = _local_name(child.tag)
            if name in {"v", "p"}:
                run.append(child)
            elif name in {"subtitle", "stanza"}:
                flush_run()
                rebuilt.append(child)
            else:
                flush_run()
                rebuilt.append(child)
        flush_run()
        rebuilt.extend([c for c in children if _local_name(c.tag) == "text-author"])
        rebuilt.extend([c for c in children if _local_name(c.tag) == "date"])
        for child in list(poem):
            poem.remove(child)
        for child in rebuilt:
            poem.append(child)
        if not any(_local_name(c.tag) in {"stanza", "subtitle"} for c in _children(poem)):
            parent = poem.getparent()
            if parent is not None:
                parent.remove(poem)
                actions.append("Удалено пустое стихотворение")

    for container_name in ("cite", "epigraph", "annotation"):
        for container in [el for el in root.iter() if _local_name(el.tag) == container_name]:
            _wrap_stray_text(container, "p", actions)
            for child in list(container):
                if _local_name(child.tag) == "section":
                    _unwrap_element(child)
                    actions.append("Секция внутри цитаты/эпиграфа развёрнута")
            if container_name == "annotation":
                for ta in _children(container, "text-author"):
                    ta.tag = _q("p")
                    actions.append("text-author внутри annotation приведён к <p>")
            else:
                authors = _children(container, "text-author")
                others = [c for c in _children(container) if _local_name(c.tag) != "text-author"]
                for child in list(container):
                    container.remove(child)
                for child in others + authors:
                    container.append(child)


def _epigraph_to_cite(block, actions: list[str]) -> None:
    """Эпиграф или аннотация посреди текста: по схеме им место только в начале секции.

    Переставлять нельзя: эпиграф оказался бы раньше подзаголовков, после которых его поставил автор.
    Цитата допустима в любом месте и сохраняет и текст, и порядок.
    """
    for inner in _children(block, "cite"):  # цитата в цитате по схеме недопустима
        for author in _children(inner, "text-author"):
            author.tag = _q("p")
        _unwrap_element(inner)
    name = _local_name(block.tag)
    block.tag = _q("cite")
    actions.append(f"<{name}> посреди секции оформлен как цитата")


def _fix_sections(root, actions: list[str]) -> None:
    for sec in [el for el in root.iter() if _local_name(el.tag) == "section"]:
        _wrap_stray_text(sec, "p", actions)
        # Прямые inline-элементы и <code> на уровне секции по схеме недопустимы;
        # блочный <image> на уровне <section> допустим (imageType) и не должен оборачиваться в <p>.
        for child in list(sec):
            name = _local_name(child.tag)
            if name == "code":
                p = etree.Element(_q("p"))
                idx = sec.index(child)
                sec.remove(child)
                p.append(child)
                sec.insert(idx, p)
                actions.append("Блочный <code> помещён в абзац")
            elif name in _INLINE_ELEMENTS and name != "image":
                p = etree.Element(_q("p"))
                idx = sec.index(child)
                sec.remove(child)
                p.append(child)
                sec.insert(idx, p)
                actions.append("Inline-элемент секции обёрнут в абзац")
        # Дубли title превращаем в subtitle с плоским текстом.
        titles = _children(sec, "title")
        for extra in titles[1:]:
            sub = etree.Element(_q("subtitle"))
            sub.text = _text_of(extra)
            idx = sec.index(extra)
            sec.remove(extra)
            sec.insert(idx, sub)
            actions.append("Повторный заголовок секции приведён к subtitle")

        children = list(sec)
        preamble: list = []
        rest: list = []
        in_preamble = True
        for child in children:
            name = _local_name(child.tag)
            if in_preamble and name in _SECTION_HEADER:
                preamble.append(child)
            else:
                in_preamble = False
                if name in {"epigraph", "annotation"}:
                    _epigraph_to_cite(child, actions)
                rest.append(child)
        header_images = [c for c in preamble if _local_name(c.tag) == "image"]
        if len(header_images) > 1:
            extras = header_images[1:]
            for extra in extras:
                preamble.remove(extra)
                rest.insert(0, extra)
        ranks = {"title": 0, "epigraph": 1, "image": 2, "annotation": 3}
        preamble.sort(key=lambda c: ranks.get(_local_name(c.tag), 9))
        for child in list(sec):
            sec.remove(child)
        for child in preamble:
            sec.append(child)
        if rest and not any(_local_name(c.tag) == "section" for c in rest):
            # Обычная глава без вложенных секций: лишний уровень ей не нужен.
            if _local_name(rest[0].tag) == "image":  # по схеме текст секции не может начинаться с картинки
                rest.insert(0, etree.Element(_q("p")))
            for child in rest:
                sec.append(child)
            continue
        # Прогоны контента между вложенными секциями оборачиваем в свои секции.
        run: list = []

        def flush_run() -> None:
            if not run:
                return
            first_name = _local_name(run[0].tag)
            if first_name == "image":
                if not any(_local_name(c.tag) == "image" for c in preamble):
                    img = run.pop(0)
                    preamble.append(img)
                    sec.insert(len(preamble) - 1, img)
                    actions.append("Первая картинка секции перенесена в её заголовок")
                    if not run:
                        return
                else:
                    placeholder = etree.Element(_q("p"))
                    run.insert(0, placeholder)
            wrapper = etree.Element(_q("section"))
            for item in run:
                wrapper.append(item)
            sec.append(wrapper)
            actions.append("Контент между вложенными секциями обёрнут в <section>")
            run.clear()

        for child in rest:
            if _local_name(child.tag) == "section":
                flush_run()
                sec.append(child)
            else:
                run.append(child)
        flush_run()
        # Если первая картинка была перенесена в preamble, порядок заголовка восстановим.
        children_now = list(sec)
        preamble_now = [c for c in children_now if _local_name(c.tag) in _SECTION_HEADER]
        others_now = [c for c in children_now if _local_name(c.tag) not in _SECTION_HEADER]
        if preamble_now:
            for child in list(sec):
                sec.remove(child)
            for child in sorted(preamble_now, key=lambda c: ranks.get(_local_name(c.tag), 9)) + others_now:
                sec.append(child)
            if not others_now:
                # По XSD секция с заголовком/преамбулой обязана содержать хотя бы один контентный элемент.
                etree.SubElement(sec, _q("empty-line"))
                actions.append("Добавлена пустая строка в секцию без текста")


def _remove_empty_sections(root, actions: list[str]) -> None:
    referenced = set()
    for el in root.iter():
        href = el.get(XLINK_HREF) if isinstance(el.tag, str) else None
        if href and href.startswith("#"):
            referenced.add(href[1:])
    bodies = _children(root, "body")
    for sec in reversed([el for el in root.iter() if _local_name(el.tag) == "section"]):
        parent = sec.getparent()
        if parent is None:
            continue
        if parent is not None and _local_name(parent.tag) == "body":
            if sum(1 for c in parent if _local_name(c.tag) == "section") <= 1:
                continue
        sec_id = sec.get("id")
        if sec_id and sec_id in referenced:
            continue
        has_media = any(_local_name(e.tag) in {"image", "table", "binary"} for e in sec.iter() if isinstance(e.tag, str))
        if not has_media and not _text_of(sec):
            parent.remove(sec)
            actions.append("Удалена пустая секция")


def autofix_tree(root, fallback_title: str = "", errors: list[str] | None = None) -> list[str]:
    """Детерминированно исправляет только безопасные структурные проблемы."""
    actions: list[str] = []
    if root is None or _local_name(root.tag) != "fictionbook":
        return actions

    # Комментарии/PI и элементы не из FB2-пространства разрушают строгую схему.
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            parent = el.getparent()
            if parent is not None:
                parent.remove(el)
            continue
        ns = _namespace(el.tag)
        name = _local_name(el.tag)
        if el is not root and (ns not in {"", NS_FB2} or (ns == NS_FB2 and name not in _KNOWN_ELEMENTS)):
            _unwrap_element(el)
            actions.append(f"Развёрнут неподдерживаемый элемент <{name}>")
        elif ns == "":
            el.tag = _q(name)
    if _namespace(root.tag) == "":
        root.tag = _q("FictionBook")

    _fix_binaries(root, actions)
    _fix_metadata(root, fallback_title, actions)
    _fix_bodies(root, fallback_title, actions, errors)
    _fix_nested_paragraphs(root, actions)
    _fix_special_blocks(root, actions)
    _fix_sections(root, actions)
    _fix_attributes(root, actions)
    _fix_ids_and_links(root, actions)
    _remove_empty_sections(root, actions)
    # После удаления вложенных пустых секций родительская <section> может остаться
    # только с <title>/преамбулой (или пустая по id-ссылке) — по XSD нужен контент.
    for sec in [el for el in root.iter() if _local_name(el.tag) == "section"]:
        if not any(_local_name(c.tag) not in _SECTION_HEADER for c in sec):
            etree.SubElement(sec, _q("empty-line"))
            actions.append("Добавлена пустая строка в пустую или заголовочную секцию")

    _sort_children(root, _ORDER_ROOT)
    description = _first(root, "description")
    if description is not None:
        _sort_children(description, _ORDER_DESCRIPTION)
    return actions


def _schema_errors(root) -> list[str]:
    schema = load_schema()
    try:
        valid = schema.validate(root.getroottree())
    except Exception as exc:
        return [f"Ошибка XSD-валидации: {exc}"]
    if valid:
        return []
    errors = []
    for err in schema.error_log:
        path = getattr(err, "path", "") or ""
        suffix = f" [{path}]" if path else ""
        errors.append(f"строка {err.line}, колонка {err.column}: {err.message}{suffix}")
    return errors or ["Документ не соответствует XSD FictionBook"]


def _parse_xml_bytes(data: bytes):
    parser = etree.XMLParser(recover=False, resolve_entities=False, load_dtd=False, no_network=True)
    return etree.fromstring(data, parser)


def _serialize_root(root) -> str:
    text = etree.tostring(root.getroottree(), encoding="utf-8", xml_declaration=True, pretty_print=True).decode("utf-8")
    text = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', text, count=1)
    if not text.startswith("<?xml"):
        text = '<?xml version="1.0" encoding="utf-8"?>\n' + text
    return text


def parse_xml_text(xml_text: str):
    normalized = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', str(xml_text or ""), count=1)
    if not normalized.lstrip().startswith("<?xml"):
        normalized = '<?xml version="1.0" encoding="utf-8"?>\n' + normalized
    return _parse_xml_bytes(normalized.encode("utf-8"))


def validate_or_fix_xml(xml_data, *, fallback_title: str = "") -> tuple[bool, str, tuple[str, ...], bool, list[str]]:
    """Возвращает ``(valid, xml_text, errors, fixed, actions)`` без записи на диск."""
    actions: list[str] = []
    try:
        if isinstance(xml_data, (etree._Element, etree._ElementTree)):
            root_source = xml_data.getroottree().getroot() if isinstance(xml_data, etree._ElementTree) else xml_data
            root = copy.deepcopy(root_source)
        elif isinstance(xml_data, bytes):
            text = xml_data.decode("utf-8-sig")
            root = parse_xml_text(text)
        else:
            root = parse_xml_text(str(xml_data or ""))
    except Exception as exc:
        original = xml_data.decode("utf-8", errors="replace") if isinstance(xml_data, bytes) else str(xml_data or "")
        return False, original, (f"Некорректный XML: {exc}",), False, actions

    before_errors = _schema_errors(root) if _local_name(root.tag) == "fictionbook" else ["Корневой элемент не является FictionBook"]
    if not before_errors:
        return True, _serialize_root(root), (), False, actions
    fix_errors: list[str] = []
    actions = autofix_tree(root, fallback_title=fallback_title, errors=fix_errors)
    fixed_text = _serialize_root(root)
    after_errors = _schema_errors(root)
    combined_errors = list(fix_errors)
    for err in after_errors:
        if err not in combined_errors:
            combined_errors.append(err)
    valid = not after_errors and "empty_content" not in fix_errors
    return valid, fixed_text, tuple(combined_errors), True, actions


def _atomic_write_bytes(path: Path, data: bytes, *, track: bool = True,
                        crash_before: str = "", crash_after: str = "") -> None:
    """Запись готового файла через ``.part`` + fsync + замену (см. ``app.core.durable``)."""
    from .. import durable

    durable.write_bytes(path, data, track=track, crash_before=crash_before, crash_after=crash_after)


def _unique_invalid_path(target: Path) -> Path:
    candidate = target.with_name(f"{target.stem}_invalid{target.suffix or '.fb2'}")
    if not candidate.exists():
        return candidate
    for idx in range(2, 1000):
        candidate = target.with_name(f"{target.stem}_invalid{idx}{target.suffix or '.fb2'}")
        if not candidate.exists():
            return candidate
    return candidate


def write_fb2_file(xml_data, target_path: Path, *, fallback_title: str = "") -> Fb2SaveResult:
    """Валидирует/исправляет XML и атомарно записывает только валидный FB2."""
    target = Path(target_path)
    if target.suffix.lower() != ".fb2":
        target = target.with_name(target.name + ".fb2")
    try:
        valid, xml_text, errors, fixed, actions = validate_or_fix_xml(xml_data, fallback_title=fallback_title)
    except Exception as exc:
        errors = (f"Не удалось выполнить XSD-валидацию: {exc}",)
        xml_text = xml_data if isinstance(xml_data, str) else ""
        return Fb2SaveResult(
            ok=False, valid=False, path=None, target_path=target, errors=errors,
            xml_text=xml_text, message="Не удалось проверить структуру книги. Файл не сохранён.",
        )

    empty_content = "empty_content" in errors
    if valid:
        try:
            _atomic_write_bytes(target, xml_text.encode("utf-8"),
                                crash_before="finalize.before_replace", crash_after="finalize.after_replace")
        except OSError as exc:
            return Fb2SaveResult(
                ok=False, valid=True, path=None, target_path=target, errors=(str(exc),),
                fixed=fixed, xml_text=xml_text, actions=actions,
                empty_content=empty_content,
                message="Не удалось записать файл книги. Проверьте свободное место и доступ к папке.",
                error_kind=diskspace.error_kind(exc),
            )
        return Fb2SaveResult(
            ok=True, valid=True, path=target, target_path=target, fixed=fixed,
            xml_text=xml_text, actions=actions, empty_content=empty_content,
            message=f"Сохранено в {target.name}",
        )

    invalid_path = _unique_invalid_path(target)
    report_path = invalid_path.with_name(invalid_path.name + ".xsd-errors.txt")
    report_lines = [
        "FB2 Repair Studio: итоговый документ не прошёл XSD-валидацию FictionBook.",
        f"Целевой файл: {target}",
        f"Черновик сохранён как: {invalid_path}",
        "",
        "Ошибки после автоматического исправления структуры:",
    ]
    report_lines.extend(f"- {err}" for err in errors)
    if actions:
        report_lines.extend(["", "Выполненные автоматические исправления:"])
        report_lines.extend(f"- {action}" for action in actions)
    try:
        _atomic_write_bytes(invalid_path, xml_text.encode("utf-8"), track=False)
        _atomic_write_bytes(report_path, ("\n".join(report_lines) + "\n").encode("utf-8"), track=False)
    except OSError as exc:
        return Fb2SaveResult(
            ok=False, valid=False, path=None, target_path=target, errors=errors + (str(exc),),
            fixed=fixed, xml_text=xml_text, actions=actions, empty_content=empty_content,
            message="Структура книги нарушена, и черновик сохранить не удалось. Проверьте свободное место и доступ к папке.",
            error_kind=diskspace.error_kind(exc),
        )
    return Fb2SaveResult(
        ok=False, valid=False, path=invalid_path, target_path=target, report_path=report_path,
        errors=errors, fixed=fixed, xml_text=xml_text, actions=actions,
        empty_content=empty_content,
        message=(
            "Автоматически исправить структуру книги не удалось. Исходный файл не изменён. "
            f"Черновик и отчёт об ошибках сохранены рядом: {invalid_path.name}."
        ),
    )
