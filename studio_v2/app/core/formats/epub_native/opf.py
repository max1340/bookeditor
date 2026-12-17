# -*- coding: utf-8 -*-
"""Разбор и точечная правка ``content.opf`` (manifest, spine, metadata)."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from lxml import etree

from .archive import EpubArchive, safe_xml_parser
from .errors import ERROR, WARNING, ImportIssue, NativeEpubError

HTML_TYPES = ("application/xhtml+xml", "text/html", "application/x-dtbook+xml")
_PLACEHOLDERS = {
    "", "unknown", "unknown author", "anonymous", "n/a", "none", "null", "untitled",
    "неизвестен", "неизвестный", "неизвестный автор", "автор неизвестен", "без названия", "без автора",
}


def is_placeholder(value: str) -> bool:
    return " ".join(str(value or "").split()).strip().lower() in _PLACEHOLDERS


def _txt(el) -> str:
    return " ".join("".join(el.itertext()).split()).strip() if el is not None else ""


@dataclass(frozen=True)
class OpfItem:
    id: str
    href: str
    member: str
    media_type: str
    properties: tuple[str, ...] = ()


@dataclass(frozen=True)
class Creator:
    text: str
    file_as: str = ""
    role: str = ""


@dataclass
class OpfMetadata:
    title: str = ""
    creators: list[Creator] = field(default_factory=list)
    description: str = ""
    language: str = ""
    identifier: str = ""


@dataclass
class OpfData:
    member: str
    version: str
    items: dict[str, OpfItem]
    spine: list[OpfItem]
    metadata: OpfMetadata
    cover_member: str = ""
    nav_member: str = ""
    ncx_member: str = ""
    issues: list[ImportIssue] = field(default_factory=list)


def parse_opf(archive: EpubArchive) -> OpfData:
    member = archive.opf_member
    try:
        root = etree.fromstring(archive.read(member), safe_xml_parser())
    except Exception as exc:
        raise NativeEpubError(ImportIssue("opf_unreadable", ERROR, member, type(exc).__name__)) from exc
    base = posixpath.dirname(member)
    issues: list[ImportIssue] = []

    items: dict[str, OpfItem] = {}
    for el in root.iter("{*}item"):
        iid, href = el.get("id") or "", el.get("href") or ""
        if not iid or not href:
            continue
        target = archive.resolve(base, href)
        items.setdefault(iid, OpfItem(
            iid, href, target or "", (el.get("media-type") or "").strip().lower(),
            tuple((el.get("properties") or "").lower().split()),
        ))

    spine: list[OpfItem] = []
    seen: set[str] = set()
    spine_el = next(iter(root.iter("{*}spine")), None)
    toc_id = (spine_el.get("toc") or "").strip() if spine_el is not None else ""
    if spine_el is not None:
        for ref in spine_el.iter("{*}itemref"):
            it = items.get(ref.get("idref") or "")
            if it is None or not it.href:
                issues.append(ImportIssue("spine_item_missing", WARNING, member, ref.get("idref") or ""))
                continue
            if not it.member:
                issues.append(ImportIssue("spine_item_missing", WARNING, it.href))
                continue
            if it.media_type and it.media_type not in HTML_TYPES:
                continue
            if it.member not in seen:
                seen.add(it.member)
                spine.append(it)
    if not spine:
        issues.append(ImportIssue("spine_empty", ERROR, member))

    meta = OpfMetadata()
    md = next(iter(root.iter("{*}metadata")), None)
    if md is not None:
        for el in md:
            if not isinstance(el.tag, str):
                continue
            ln = etree.QName(el).localname.lower()
            if ln == "title" and not meta.title:
                meta.title = _txt(el)
            elif ln == "creator":
                file_as = next((v for k, v in el.attrib.items() if etree.QName(k).localname == "file-as"), "")
                role = next((v for k, v in el.attrib.items() if etree.QName(k).localname == "role"), "")
                if _txt(el):
                    meta.creators.append(Creator(_txt(el), " ".join(file_as.split()), role))
            elif ln == "description" and not meta.description:
                meta.description = _txt(el)
            elif ln == "language" and not meta.language:
                meta.language = _txt(el)
            elif ln == "identifier" and not meta.identifier:
                meta.identifier = _txt(el)

    nav = next((i.member for i in items.values() if "nav" in i.properties and i.member), "")
    ncx = ""
    if toc_id and toc_id in items:
        ncx = items[toc_id].member
    if not ncx:
        ncx = next((i.member for i in items.values()
                    if i.member and (i.media_type == "application/x-dtbncx+xml" or i.href.lower().endswith(".ncx"))), "")

    cover = ""
    cover_meta = next((el.get("content") or "" for el in root.iter("{*}meta")
                       if (el.get("name") or "").strip().lower() == "cover"), "")
    cand = items.get(cover_meta) if cover_meta else None
    if cand is None:
        cand = next((i for i in items.values() if "cover-image" in i.properties), None)
    if cand is None:
        cand = next((i for i in items.values() if i.media_type.startswith("image/")
                     and ("cover" in i.id.lower() or "cover" in i.href.lower())), None)
    if cand is not None and cand.member:
        cover = cand.member

    return OpfData(
        member=member, version=(root.get("version") or "").strip(), items=items, spine=spine,
        metadata=meta, cover_member=cover, nav_member=nav, ncx_member=ncx, issues=issues,
    )


# ---------------------------------------------------------------------------
# Точечная правка метаданных
# ---------------------------------------------------------------------------

def _decode(raw: bytes) -> tuple[str, str] | None:
    m = re.match(rb'\s*<\?xml[^>]*encoding=["\']([\w.\-]+)["\']', raw)
    enc = m.group(1).decode("ascii") if m else "utf-8"
    if raw.startswith(b"\xef\xbb\xbf"):
        enc = "utf-8-sig"
    try:
        return raw.decode(enc), enc
    except (UnicodeDecodeError, LookupError):
        return None


def _element_re(name: str) -> re.Pattern:
    return re.compile(
        r"(<(?:[\w.\-]+:)?" + name + r"(?:\s[^>]*)?>)(.*?)(</(?:[\w.\-]+:)?" + name + r"\s*>)", re.S | re.I
    )


def patch_opf_metadata(
    opf_bytes: bytes, changes: dict[str, str], *, creators: list[str] | None = None
) -> tuple[bytes, list[str]]:
    """Меняет текст ``dc:title`` / ``dc:description`` / ``dc:creator`` и больше ничего.

    Пустые и шаблонные («Unknown», «Неизвестен») значения не пишутся и не затирают
    корректные; совпадающие со старыми — тоже. Возвращает (байты, записанные поля).
    """
    dec = _decode(opf_bytes)
    if dec is None:
        return opf_bytes, []
    text, enc = dec
    mblock = re.search(r"<(?:[\w.\-]+:)?metadata\b[^>]*>.*?</(?:[\w.\-]+:)?metadata\s*>", text, re.S | re.I)
    if not mblock:
        return opf_bytes, []
    head, block, tail = text[:mblock.start()], mblock.group(0), text[mblock.end():]
    written: list[str] = []

    def replace_nth(name: str, value: str, nth: int, field_name: str) -> None:
        nonlocal block
        value = " ".join(str(value or "").split())
        if is_placeholder(value):
            return
        matches = list(_element_re(name).finditer(block))
        if nth < len(matches):
            m = matches[nth]
            old = " ".join(re.sub(r"<[^>]+>", "", m.group(2)).split())
            if old == value:
                return
            block = block[:m.start(2)] + escape(value) + block[m.end(2):]
            written.append(field_name)
            return
        prefix_m = re.search(r"<([\w.\-]+):(?:title|creator|language|identifier)\b", block)
        prefix = prefix_m.group(1) if prefix_m else "dc"
        if f"xmlns:{prefix}" not in text:
            return
        close = re.search(r"</(?:[\w.\-]+:)?metadata\s*>\s*$", block, re.I)
        if close:
            ins = f"<{prefix}:{name}>{escape(value)}</{prefix}:{name}>\n  "
            block = block[:close.start()] + ins + block[close.start():]
            written.append(field_name)

    if "title" in changes:
        replace_nth("title", changes["title"], 0, "title")
    if "description" in changes:
        replace_nth("description", changes["description"], 0, "description")
    for idx, name in enumerate(creators or []):
        replace_nth("creator", name, idx, "author" if idx == 0 else f"author{idx + 1}")
        if "author" in written and idx == 0:
            m = _element_re("creator").search(block)
            if m and "file-as" in m.group(1) and " " in " ".join(str(name).split()):
                parts = " ".join(str(name).split()).rsplit(" ", 1)
                fa = f"{parts[1]}, {parts[0]}"
                opening = re.sub(r'(file-as\s*=\s*)(["\']).*?\2', lambda mm: f'{mm.group(1)}{mm.group(2)}{escape(fa)}{mm.group(2)}', m.group(1), count=1)
                block = block[:m.start(1)] + opening + block[m.end(1):]

    if not written:
        return opf_bytes, []
    out = (head + block + tail).encode(enc if enc != "utf-8-sig" else "utf-8")
    if enc == "utf-8-sig":
        out = b"\xef\xbb\xbf" + out
    return out, written
