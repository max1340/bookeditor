# -*- coding: utf-8 -*-
"""Проекция EPUB в FB2-подобное дерево для пайплайна и экрана правок.

Пайплайн по-прежнему правит дерево ``<p>``; каждый абзац несёт ``native:ref``
(``<документ>.<блок>``), по которому изменённый текст возвращается в XHTML.
"""

from __future__ import annotations

import base64
import hashlib
import posixpath
import re
import textwrap
from dataclasses import dataclass, field

from lxml import etree

from .archive import EpubArchive, safe_xml_parser
from .errors import WARNING, ImportIssue
from .opf import OpfData, _fmt_index as _series_number, creator_name, pick_creator_name
from .xhtml import Block, decode_document, extract_blocks

EXTRACTOR_VERSION = 1
NATIVE_NS = "urn:fb2repair:native"
ATTR_REF = f"{{{NATIVE_NS}}}ref"
ATTR_MERGED = f"{{{NATIVE_NS}}}merged"
ATTR_SIG = f"{{{NATIVE_NS}}}sig"      # на корне проекции: подпись разбора исходного EPUB

NS_FB2 = "http://www.gribuser.ru/xml/fictionbook/2.0"
NS_XLINK = "http://www.w3.org/1999/xlink"
F = f"{{{NS_FB2}}}"
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def make_sig(source_sha256: str) -> str:
    return hashlib.sha256(f"{source_sha256}|native-epub|{EXTRACTOR_VERSION}".encode()).hexdigest()


@dataclass
class DocInfo:
    index: int
    member: str
    label: str
    blocks: int


@dataclass
class NativeProjection:
    tree: etree._ElementTree
    baseline: dict[str, str]
    sig: str
    docs: list[DocInfo]
    issues: list[ImportIssue] = field(default_factory=list)
    cover: tuple[bytes, str] | None = None


def make_ref(doc_idx: int, ordinal: int) -> str:
    return f"{doc_idx}.{ordinal}"


def projectable(block: Block) -> bool:
    return not _BAD_XML.search(block.text)


# ---------------------------------------------------------------------------
# Подписи глав из NCX / nav
# ---------------------------------------------------------------------------

def _toc_labels(archive: EpubArchive, opf: OpfData) -> dict[str, str]:
    labels: dict[str, str] = {}

    def put(member: str | None, label: str) -> None:
        label = " ".join(label.split())
        if member and label and member not in labels:
            labels[member] = label[:120]

    if opf.ncx_member:
        try:
            root = etree.fromstring(archive.read(opf.ncx_member), safe_xml_parser())
            base = posixpath.dirname(opf.ncx_member)
            for nav_point in root.iter("{*}navPoint"):
                text = nav_point.find("{*}navLabel/{*}text")
                content = nav_point.find("{*}content")
                if text is not None and content is not None:
                    put(archive.resolve(base, content.get("src") or ""), "".join(text.itertext()))
        except Exception:
            pass
    if opf.nav_member:
        try:
            root = etree.fromstring(archive.read(opf.nav_member), etree.XMLParser(recover=True, resolve_entities=False, no_network=True))
            base = posixpath.dirname(opf.nav_member)
            for nav in root.iter("{*}nav"):
                kind = " ".join(v for k, v in nav.attrib.items() if etree.QName(k).localname == "type")
                if "toc" not in kind.split():
                    continue
                for a in nav.iter("{*}a"):
                    put(archive.resolve(base, a.get("href") or ""), "".join(a.itertext()))
        except Exception:
            pass
    return labels


# ---------------------------------------------------------------------------
# Метаданные title-info
# ---------------------------------------------------------------------------

def _root_series(ti) -> tuple[str, str]:
    seq = ti.find(f"{F}sequence")
    if seq is None:
        return ("", "")
    return (" ".join((seq.get("name") or "").split()), _series_number(seq.get("number") or ""))


def projected_authors(opf: OpfData, *, include_other_roles: bool = False) -> list[str]:
    from ..fb2 import parse_author_name

    authors: list[str] = []
    for cr in opf.metadata.creators:
        raw_name = pick_creator_name(cr.text, cr.file_as) if include_other_roles else creator_name(cr)
        if not raw_name:
            continue
        f, m, l = parse_author_name(raw_name)
        authors.append(" ".join(x for x in (f, m, l) if x))
    return authors


def opf_meta_view(opf: OpfData, fallback_title: str = "") -> dict:
    """Метаданные OPF так, как их видит проекция: именно с ними сравнивается итог."""
    return {
        "title": " ".join((opf.metadata.title or fallback_title or "Книга").split()),
        "authors": projected_authors(opf),
        "annotation": " ".join(_BAD_XML.sub("", opf.metadata.description or "").split()),
        "series": (" ".join((opf.metadata.series or "").split()), _series_number(opf.metadata.series_index)),
    }


def creator_changes(opf: OpfData, base: list[str], wanted: list[str]) -> list[str] | None:
    """Сопоставляет видимых авторов с физическими позициями dc:creator для обоих путей записи."""
    if not wanted or wanted == base:
        return None
    changes = [""] * len(opf.metadata.creators)
    old = new = 0
    for i, creator in enumerate(opf.metadata.creators):
        if new == len(wanted):
            break
        if creator_name(creator):
            if wanted[new] != base[old]:
                changes[i] = wanted[new]
            old += 1
            new += 1
        elif creator.can_fill:
            # До настоящего соавтора занимаем заглушку только при добавлении
            # имени перед ним. При переименовании сохраняем его собственный id.
            extra = (len(wanted) - new) - (len(base) - old)
            if old == len(base) or (extra > 0 and wanted[new] != base[old]
                                    and base[old] in wanted[new + 1:new + extra + 1]):
                changes[i] = wanted[new]
                new += 1
    changes.extend(wanted[new:])
    return changes if any(changes) else None


def root_meta_view(root) -> dict:
    ti = next(iter(root.iter(f"{F}title-info")), None)
    if ti is None:
        return {"title": "", "authors": [], "annotation": "", "series": ("", "")}
    authors: list[str] = []
    for au in ti.findall(f"{F}author"):
        parts = [(au.findtext(f"{F}{n}") or "").strip() for n in ("first-name", "middle-name", "last-name")]
        name = " ".join(p for p in parts if p)
        if not name:
            name = (au.findtext(f"{F}nickname") or "").strip()
        if name:
            authors.append(name)
    ann = ti.find(f"{F}annotation")
    ann_text = " ".join("".join(ann.itertext()).split()) if ann is not None else ""
    return {
        "title": " ".join((ti.findtext(f"{F}book-title") or "").split()),
        "authors": authors,
        "annotation": ann_text,
        "series": _root_series(ti),
    }


# ---------------------------------------------------------------------------
# Построение проекции
# ---------------------------------------------------------------------------

def append_title_info(fb2, opf: OpfData, fallback_title: str, cover_id: str):
    """Паспорт из OPF, общий для проекции и самостоятельной книги FB2."""
    from ..fb2 import parse_author_name

    desc = etree.SubElement(fb2, f"{F}description")
    ti = etree.SubElement(desc, f"{F}title-info")

    authors = [name for cr in opf.metadata.creators if (name := creator_name(cr))] or [""]
    for name in authors:
        au = etree.SubElement(ti, f"{F}author")
        first, middle, last = parse_author_name(name)
        if first:
            etree.SubElement(au, f"{F}first-name").text = first
        if middle:
            etree.SubElement(au, f"{F}middle-name").text = middle
        if last or not (first or middle):
            etree.SubElement(au, f"{F}last-name").text = last
    etree.SubElement(ti, f"{F}book-title").text = opf.metadata.title or fallback_title or "Книга"
    if opf.metadata.description:
        ann = etree.SubElement(ti, f"{F}annotation")
        etree.SubElement(ann, f"{F}p").text = _BAD_XML.sub("", opf.metadata.description)

    if cover_id:
        cp = etree.SubElement(ti, f"{F}coverpage")
        etree.SubElement(cp, f"{F}image").set(f"{{{NS_XLINK}}}href", f"#{cover_id}")
    lang = (opf.metadata.language or "").split("-")[0].split("_")[0].strip().lower()
    if lang.isalpha() and 2 <= len(lang) <= 3:
        etree.SubElement(ti, f"{F}lang").text = lang
    if opf.metadata.series:
        seq = etree.SubElement(ti, f"{F}sequence")
        seq.set("name", " ".join(opf.metadata.series.split()))
        num = _series_number(opf.metadata.series_index)
        if num:
            seq.set("number", num)
    return ti


def build_projection(archive: EpubArchive, opf: OpfData, *, fallback_title: str = "") -> NativeProjection:
    from ..fb2 import _detect_image_mime_and_ext

    issues: list[ImportIssue] = list(archive.issues) + list(opf.issues)
    toc = _toc_labels(archive, opf)
    fb2 = etree.Element("FictionBook", nsmap={None: NS_FB2, "l": NS_XLINK, "n": NATIVE_NS})
    fb2.set(ATTR_SIG, make_sig(archive.sha256))
    cover: tuple[bytes, str] | None = None
    cover_id = ""
    if opf.cover_member:
        try:
            data = archive.read(opf.cover_member)
            info = _detect_image_mime_and_ext(data, opf.cover_member, None)
            if info:
                mime, ext = info
                cover_id = f"cover.{ext}"
                cover = (data, mime)
        except Exception:
            cover = None
    append_title_info(fb2, opf, fallback_title, cover_id)

    body = etree.SubElement(fb2, f"{F}body")
    baseline: dict[str, str] = {}
    docs: list[DocInfo] = []
    for idx, item in enumerate(opf.spine):
        try:
            text, _enc, enc_issues = decode_document(archive.read(item.member))
            issues.extend(ImportIssue(i.code, i.severity, item.member, i.detail) for i in enc_issues)
            blocks = [b for b in extract_blocks(text) if projectable(b)]
        except Exception as exc:
            issues.append(ImportIssue("doc_unreadable", WARNING, item.member, type(exc).__name__))
            docs.append(DocInfo(idx, item.member, "", 0))
            continue
        if not blocks:
            docs.append(DocInfo(idx, item.member, "", 0))
            continue
        label = toc.get(item.member) or next((b.text for b in blocks if b.tag in ("h1", "h2", "h3")), "") \
            or posixpath.splitext(posixpath.basename(item.member))[0]
        docs.append(DocInfo(idx, item.member, label, len(blocks)))
        sec = etree.SubElement(body, f"{F}section")
        title = etree.SubElement(sec, f"{F}title")
        etree.SubElement(title, f"{F}p").text = _BAD_XML.sub("", label)[:120]
        for b in blocks:
            ref = make_ref(idx, b.ordinal)
            p = etree.SubElement(sec, f"{F}p")
            p.set(ATTR_REF, ref)
            p.text = b.text
            baseline[ref] = b.text

    if not baseline:
        from .errors import ERROR, NativeEpubError
        raise NativeEpubError(ImportIssue("empty_book", ERROR))

    if cover and cover_id:
        b64 = base64.b64encode(cover[0]).decode("ascii")
        binary = etree.SubElement(fb2, f"{F}binary", id=cover_id)
        binary.set("content-type", cover[1])
        binary.text = "\n" + "\n".join(textwrap.wrap(b64, 76)) + "\n"

    return NativeProjection(
        tree=etree.ElementTree(fb2), baseline=baseline, sig=make_sig(archive.sha256),
        docs=docs, issues=issues, cover=cover,
    )
