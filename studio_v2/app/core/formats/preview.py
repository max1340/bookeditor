# -*- coding: utf-8 -*-
"""Чистые функции FB2 preview/diff (без Tkinter GUI)."""

from __future__ import annotations

import difflib
import io
import re
from pathlib import Path

from lxml import etree


NS_FB2 = "http://www.gribuser.ru/xml/fictionbook/2.0"
NS_XLINK = "http://www.w3.org/1999/xlink"
F = f"{{{NS_FB2}}}"
L_HREF = f"{{{NS_XLINK}}}href"

BINARY_PLACEHOLDER_PREFIX = "__FB2_BINARY_"
_BINARY_TAG_RE = re.compile(r"(<binary\b[^>]*>)(.*?)(</binary>)", re.DOTALL | re.IGNORECASE)
_XML_DECL_RE = re.compile(r"^\ufeff?\s*<\?xml[^>]*\?>", re.IGNORECASE)


def _lname(tag) -> str:
    if isinstance(tag, str):
        return tag.split("}")[-1].lower()
    return ""


_TITLE_NO_SPACE_BEFORE = set(",.;:!?…»)]}%")
_TITLE_NO_SPACE_AFTER = set("([«„")


def _append_title_text(parts: list[str], text: str) -> None:
    """Добавляет текстовый фрагмент, не склеивая соседние inline-элементы."""
    if not text:
        return
    if parts:
        prev = parts[-1]
        if prev and not prev[-1].isspace() and not text[0].isspace():
            if text[0] not in _TITLE_NO_SPACE_BEFORE and prev[-1] not in _TITLE_NO_SPACE_AFTER:
                parts.append(" ")
    parts.append(text)


def _title_part_text(element: etree._Element) -> str:
    """Собирает текст одного абзаца заголовка с пробелами на границах тегов."""
    parts: list[str] = []

    def walk(node: etree._Element) -> None:
        if node.text:
            _append_title_text(parts, node.text)
        for child in node:
            walk(child)
            if child.tail:
                _append_title_text(parts, child.tail)

    walk(element)
    return " ".join("".join(parts).split())


def extract_title_text(title_el: etree._Element | None, separator: str = " — ") -> str:
    """Возвращает читаемый заголовок главы без склейки соседних абзацев.

    Абзацы внутри ``<title>`` соединяются через ``separator``, а переносы
    строк и повторные пробелы внутри одного абзаца нормализуются.
    """
    if title_el is None:
        return ""
    paragraphs = [ch for ch in title_el if _lname(ch.tag) == "p"]
    if paragraphs:
        parts = [_title_part_text(p) for p in paragraphs]
        lead = " ".join((title_el.text or "").split())
        if lead:
            parts.insert(0, lead)
    else:
        parts = [_title_part_text(title_el)]
    return separator.join(part for part in parts if part)


# ---------------------------------------------------------------------------
# Чистые функции: подмена <binary>, валидация XML, метаданные, рендер, дифф
# ---------------------------------------------------------------------------

def strip_binaries_for_editor(xml_text: str) -> tuple[str, dict[str, str]]:
    """Заменяет тяжёлые Base64-блоки <binary> на компактные плейсхолдеры для редактора."""
    bin_map: dict[str, str] = {}
    counter = 0

    def repl(match: re.Match) -> str:
        nonlocal counter
        open_tag, inner, close_tag = match.group(1), match.group(2), match.group(3)
        if inner.strip().startswith(BINARY_PLACEHOLDER_PREFIX):
            return match.group(0)
        key = f"{BINARY_PLACEHOLDER_PREFIX}{counter}__"
        counter += 1
        bin_map[key] = inner
        kb = len(inner.strip()) * 0.75 / 1024.0
        placeholder = f"{key} (base64, {kb:.1f} КБ — сохраняется автоматически)"
        return f"{open_tag}{placeholder}{close_tag}"

    stripped = _BINARY_TAG_RE.sub(repl, xml_text)
    return stripped, bin_map


def restore_binaries_from_editor(editor_xml: str, bin_map: dict[str, str]) -> str:
    """Возвращает исходные Base64-потоки <binary> обратно вместо плейсхолдеров."""
    out = editor_xml
    for key, original_inner in bin_map.items():
        pattern = re.compile(re.escape(key) + r"[^<]*")
        out = pattern.sub(lambda _m, val=original_inner: val, out)
    return out


def validate_fb2_xml(xml_text: str) -> tuple[bool, str, etree._Element | None]:
    """Проверяет XML строго; при ошибке возвращает текст ошибки и дерево recover=True."""
    text = (xml_text or "").strip()
    if not text:
        return False, "Пустой документ XML", None

    # Парсим как UTF-8 байты, приводя encoding в декларации к utf-8 для корректной работы lxml
    normalized = _XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', text, count=1)
    raw_bytes = normalized.encode("utf-8")

    try:
        strict_parser = etree.XMLParser(recover=False, resolve_entities=False)
        root = etree.parse(io.BytesIO(raw_bytes), strict_parser).getroot()
        if root is None:
            return False, "Пустое XML-дерево", None
        return True, "XML валиден", root
    except etree.XMLSyntaxError as exc:
        line, col = getattr(exc, "position", (1, 1)) or (1, 1)
        msg_raw = str(exc).split(", line ")[0].strip()
        if len(msg_raw) > 90:
            msg_raw = msg_raw[:87] + "…"
        err_msg = f"Ошибка XML (стр. {line}, кол. {col}): {msg_raw}"
        try:
            rec_parser = etree.XMLParser(recover=True, resolve_entities=False)
            rec_root = etree.parse(io.BytesIO(raw_bytes), rec_parser).getroot()
        except Exception:
            rec_root = None
        return False, err_msg, rec_root
    except Exception as exc:
        return False, f"Ошибка разбора: {exc}", None


def _find_first_local(root: etree._Element | None, name: str) -> etree._Element | None:
    if root is None:
        return None
    target = name.lower()
    for el in root.iter():
        if _lname(el.tag) == target:
            return el
    return None


def _find_direct_local(parent: etree._Element, name: str) -> etree._Element | None:
    target = name.lower()
    for ch in parent:
        if _lname(ch.tag) == target:
            return ch
    return None


def extract_metadata(root: etree._Element | None) -> dict[str, str]:
    """Извлекает название, имя/фамилию автора и аннотацию из <title-info>."""
    meta = {"title": "", "first_name": "", "last_name": "", "annotation": ""}
    ti = _find_first_local(root, "title-info")
    if ti is None:
        return meta

    bt = _find_direct_local(ti, "book-title")
    if bt is not None:
        meta["title"] = "".join(bt.itertext()).strip()

    au = _find_direct_local(ti, "author")
    if au is not None:
        fn = _find_direct_local(au, "first-name")
        ln = _find_direct_local(au, "last-name")
        meta["first_name"] = "".join(fn.itertext()).strip() if fn is not None else ""
        meta["last_name"] = "".join(ln.itertext()).strip() if ln is not None else ""

    ann = _find_direct_local(ti, "annotation")
    if ann is not None:
        meta["annotation"] = " ".join("".join(ann.itertext()).split())
    return meta


def apply_metadata_to_xml(xml_text: str, title: str, first_name: str, last_name: str) -> str:
    """Обновляет <book-title> и <author> в XML и возвращает отформатированный UTF-8 XML."""
    normalized = _XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', xml_text.strip(), count=1)
    parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
    root = etree.parse(io.BytesIO(normalized.encode("utf-8")), parser).getroot()
    if root is None:
        raise ValueError("Не удалось разобрать XML для обновления метаданных")

    ns_prefix = F if (isinstance(root.tag, str) and root.tag.startswith(F)) else ""

    desc = _find_direct_local(root, "description")
    if desc is None:
        desc = etree.Element(f"{ns_prefix}description")
        root.insert(0, desc)

    ti = _find_direct_local(desc, "title-info")
    if ti is None:
        ti = etree.SubElement(desc, f"{ns_prefix}title-info")

    bt = _find_direct_local(ti, "book-title")
    if bt is None:
        bt = etree.SubElement(ti, f"{ns_prefix}book-title")
    bt.text = title.strip()

    au = _find_direct_local(ti, "author")
    if au is None:
        au = etree.SubElement(ti, f"{ns_prefix}author")

    fn = _find_direct_local(au, "first-name")
    if first_name.strip():
        if fn is None:
            fn = etree.Element(f"{ns_prefix}first-name")
            au.insert(0, fn)
        fn.text = first_name.strip()
    elif fn is not None:
        fn.text = ""

    ln = _find_direct_local(au, "last-name")
    if last_name.strip():
        if ln is None:
            ln = etree.SubElement(au, f"{ns_prefix}last-name")
        ln.text = last_name.strip()
    elif ln is not None:
        ln.text = ""

    out_xml = etree.tostring(
        root.getroottree(),
        encoding="utf-8",
        xml_declaration=True,
        pretty_print=True,
    ).decode("utf-8")
    out_xml = _XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', out_xml, count=1)
    return out_xml


def _emit_inline(el: etree._Element, out: list[tuple[str, tuple[str, ...]]], base_tag: str = "p") -> None:
    """Рекурсивно извлекает инлайн-разметку внутри <p> или <v>."""
    if el.text:
        out.append((el.text, (base_tag,)))
    for ch in el:
        tag = _lname(ch.tag)
        if tag in ("strong", "b"):
            _emit_inline(ch, out, "p_bold")
        elif tag in ("emphasis", "i"):
            _emit_inline(ch, out, "p_italic")
        elif tag == "a":
            _emit_inline(ch, out, "p_link")
        elif tag == "code":
            _emit_inline(ch, out, "p_code")
        elif tag == "image":
            href = ch.get(L_HREF) or ch.get("href") or "изображение"
            out.append((f"[{href.lstrip('#')}]", ("image_badge",)))
        else:
            _emit_inline(ch, out, base_tag)
        if isinstance(ch.tail, str) and ch.tail:
            out.append((ch.tail, (base_tag,)))


def _walk_fb2_container(
    container: etree._Element,
    out: list[tuple[str, tuple[str, ...]]],
    depth: int = 0,
) -> None:
    for ch in container:
        tag = _lname(ch.tag)
        if tag == "section":
            _walk_fb2_container(ch, out, depth + 1)
        elif tag == "title":
            h_tag = "h1" if depth <= 1 else ("h2" if depth == 2 else "h3")
            txt = extract_title_text(ch)
            if txt:
                out.append((txt + "\n", (h_tag,)))
        elif tag == "subtitle":
            txt = " ".join("".join(ch.itertext()).split())
            if txt:
                out.append((txt + "\n", ("h3",)))
        elif tag in ("epigraph", "cite"):
            for sub in ch:
                st = _lname(sub.tag)
                if st in ("p", "text-author"):
                    txt = " ".join("".join(sub.itertext()).split())
                    if txt:
                        out.append((txt + "\n", ("cite",)))
        elif tag == "poem":
            for stz in ch:
                st_name = _lname(stz.tag)
                if st_name == "stanza":
                    for v in stz:
                        if _lname(v.tag) == "v":
                            txt = " ".join("".join(v.itertext()).split())
                            if txt:
                                out.append((txt + "\n", ("cite",)))
                    out.append(("\n", ("spacer",)))
                elif st_name == "title":
                    txt = extract_title_text(stz)
                    if txt:
                        out.append((txt + "\n", ("h3",)))
        elif tag == "p":
            _emit_inline(ch, out, "p")
            out.append(("\n", ("p",)))
        elif tag == "empty-line":
            out.append(("\n", ("spacer",)))
        elif tag == "image":
            href = ch.get(L_HREF) or ch.get("href") or "обложка"
            out.append((f"[Иллюстрация: {href.lstrip('#')}]\n", ("image_badge",)))
        elif tag == "note":
            nid = ch.get("id") or ""
            if nid:
                out.append((f"[{nid}] ", ("note_hdr",)))
            _walk_fb2_container(ch, out, depth)


def render_fb2_blocks(root: etree._Element | None) -> list[tuple[str, tuple[str, ...]]]:
    """Преобразует дерево FB2 в список стилизованных фрагментов для ридера."""
    if root is None:
        return [("Невозможно отобразить предпросмотр: XML пуст или повреждён.", ("meta_muted",))]

    out: list[tuple[str, tuple[str, ...]]] = []
    meta = extract_metadata(root)
    if meta["title"]:
        out.append((meta["title"] + "\n", ("book_title",)))
    author_full = " ".join(p for p in (meta["first_name"], meta["last_name"]) if p).strip()
    if author_full:
        out.append((author_full + "\n", ("author",)))
    if meta["annotation"]:
        out.append(("Аннотация\n", ("meta_muted",)))
        out.append((meta["annotation"] + "\n", ("annotation",)))
    if out:
        out.append(("\n", ("spacer",)))

    bodies = [el for el in root if _lname(el.tag) == "body"]
    if not bodies:
        bodies = [el for el in root.iter() if _lname(el.tag) == "body"]

    for idx, body in enumerate(bodies):
        bname = (body.get("name") or "").strip().lower()
        if bname == "notes" or idx > 0:
            out.append(("Примечания и сноски\n", ("note_hdr",)))
        _walk_fb2_container(body, out, depth=0)

    if not out:
        out.append(("В книге пока нет содержимого в <body>.", ("meta_muted",)))
    return out


def build_unified_diff(
    before_xml: str,
    after_xml: str,
    filename: str = "book.fb2",
) -> tuple[list[tuple[str, str]], int, int]:
    """Строит построчный unified-diff с тегами подсветки и счётчиками +/-."""
    before_norm = (before_xml or "").replace("\r\n", "\n")
    after_norm = (after_xml or "").replace("\r\n", "\n")
    if before_norm == after_norm:
        return [("Изменений нет — текст совпадает с исходным.", "meta_muted")], 0, 0

    diff_lines = list(
        difflib.unified_diff(
            before_norm.splitlines(),
            after_norm.splitlines(),
            fromfile=f"До: {filename}",
            tofile=f"После: {filename}",
            n=2,
            lineterm="",
        )
    )
    tagged: list[tuple[str, str]] = []
    added = 0
    removed = 0
    for line in diff_lines:
        if line.startswith("---") or line.startswith("+++"):
            tagged.append((line, "diff_hdr"))
        elif line.startswith("@@"):
            tagged.append((line, "diff_hunk"))
        elif line.startswith("+"):
            added += 1
            tagged.append((line, "diff_add"))
        elif line.startswith("-"):
            removed += 1
            tagged.append((line, "diff_del"))
        else:
            tagged.append((line, "diff_ctx"))
    return tagged, added, removed
