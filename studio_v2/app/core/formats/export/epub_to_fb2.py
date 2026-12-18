"""Копия из готового EPUB. Читаем весь XHTML в порядке spine, включая сноски и рисунки."""

from __future__ import annotations

import base64
import posixpath
import re
from pathlib import Path

from lxml import etree, html

from ..epub_native.archive import EpubArchive, safe_xml_parser
from ..epub_native.opf import parse_opf
from ..epub_native.projection import _toc_labels, append_title_info
from ..epub_native.xhtml import decode_document
from ..fb2 import F, L_HREF, NS_FB2, NS_XLINK, CTRL_RE, HTML_SKIP_TAGS, XML_DECL_RE, _clean_description_text
from .images import normalize_image

_BLOCKS = frozenset("article aside blockquote dd div dl dt figcaption figure footer header li main "
                    "ol p pre section table td th tr ul".split())
_HEADINGS = frozenset("h1 h2 h3 h4 h5 h6".split())
_STYLES = {"b": "strong", "strong": "strong", "i": "emphasis", "em": "emphasis",
           "sub": "sub", "sup": "sup", "s": "strikethrough", "del": "strikethrough"}


def _chapter(body, data: bytes, label: str, image_id):
    text, _, _ = decode_document(data)
    text = CTRL_RE.sub("", XML_DECL_RE.sub("", text.lstrip("\ufeff"), count=1))
    try:
        root = etree.fromstring(text.encode(), safe_xml_parser())
    except etree.XMLSyntaxError:  # HTML, в том числе именованные сущности вроде &nbsp;
        root = html.fromstring(text, parser=html.HTMLParser(no_network=True))
    content = root.find(".//{*}body")
    section = None
    para = None

    def paragraph():
        nonlocal section, para
        if section is None:
            section = etree.SubElement(body, F + "section")
            if label:
                etree.SubElement(etree.SubElement(section, F + "title"), F + "p").text = label
        if para is None:
            para = etree.SubElement(section, F + "p")
        return para

    def add(value, style):
        if not value or (para is None and not value.strip()):
            return
        p = paragraph()
        value = re.sub(r"[ \t\r\n]+", " ", value)
        if style and value.strip():
            etree.SubElement(p, F + style).text = value
        elif len(p):
            p[-1].tail = (p[-1].tail or "") + value
        else:
            p.text = (p.text or "") + value

    def walk(el, style=None):
        nonlocal section, para
        if not isinstance(el.tag, str):
            return
        tag = el.tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1].lower()
        if tag in HTML_SKIP_TAGS or tag in ("noscript", "template"):
            return
        if tag in ("img", "image"):
            ref = image_id(el.get("src") or el.get(L_HREF) or el.get("xlink:href") or el.get("href") or "")
            if ref:
                etree.SubElement(paragraph(), F + "image").set(L_HREF, "#" + ref)
            else:
                add(el.get("alt"), style)
            return
        if tag in _HEADINGS:
            section = etree.SubElement(body, F + "section")
            para = etree.SubElement(etree.SubElement(section, F + "title"), F + "p")
        elif tag in _BLOCKS or tag == "br":
            para = None
        style = _STYLES.get(tag, style)
        add(el.text, style)
        for child in el:
            walk(child, style)
            add(child.tail, style)
        if tag in _BLOCKS or tag in _HEADINGS:
            para = None

    walk(content if content is not None else root)


def read_final_epub(source: Path):
    """Строит отдельное дерево FB2. Отсутствующая глава — ошибка, пропущенный рисунок — предупреждение."""
    with EpubArchive.open(source) as archive:
        opf = parse_opf(archive)
        if not opf.spine or any(i.code == "spine_item_missing" for i in opf.issues):
            raise ValueError("Incomplete EPUB spine")
        labels = _toc_labels(archive, opf)
        root = etree.Element(F + "FictionBook", nsmap={None: NS_FB2, "l": NS_XLINK})
        binaries = []
        ids = {}
        warnings = []

        def image_id(member, inline=False):
            if member in ids:
                return ids[member]
            if inline:
                try:
                    raw = base64.b64decode("".join(member.partition(",")[2].split()), validate=True)
                except ValueError:
                    raw = b""
            else:
                raw = archive.read(member) if member else b""
            image = normalize_image(raw)
            if not image:
                warnings.append("image")
                ids[member] = ""
                return ""
            data, mime, ext = image
            ref = f"img{len(binaries) + 1}.{ext}"
            binary = etree.Element(F + "binary", id=ref)
            binary.set("content-type", mime)
            binary.text = base64.b64encode(data).decode("ascii")
            binaries.append(binary)
            ids[member] = ref
            return ref

        cover = image_id(opf.cover_member) if opf.cover_member else ""
        ti = append_title_info(root, opf, source.stem, cover)
        annotation = ti.find(F + "annotation/" + F + "p")
        if annotation is not None:
            annotation.text = _clean_description_text(annotation)
        sequence = ti.find(F + "sequence")
        if sequence is not None and "." in sequence.get("number", ""):
            del sequence.attrib["number"]  # XSD FB2 допускает только целые номера
            warnings.append("series")
        body = etree.SubElement(root, F + "body")
        for item in opf.spine:
            base = posixpath.dirname(item.member)

            def resolve_image(href):
                if re.match(r"data:image/[^;,]+;base64,", href, re.I):
                    return image_id(href, inline=True)
                return image_id(archive.resolve(base, href))

            _chapter(body, archive.read(item.member), labels.get(item.member, ""), resolve_image)
        if not len(body):
            raise ValueError("Empty EPUB")
        root.extend(binaries)
        return root, tuple(warnings)
