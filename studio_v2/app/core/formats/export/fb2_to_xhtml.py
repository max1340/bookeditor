# -*- coding: utf-8 -*-
"""FB2 → ``EbookPackage``: метаданные, обложка, главы в XHTML, сноски, оглавление.

Таблица соответствия разметки:

==========================  =====================================================
FB2                         XHTML
==========================  =====================================================
section / title             ``<section>`` / ``<h1>…<h6>`` по глубине вложенности
epigraph, cite              ``<blockquote class="epigraph|cite">``
poem / stanza / v           ``<div class="poem">`` / ``<div class="stanza">`` / ``<p class="v">``
subtitle, text-author       ``<p class="subtitle|text-author">``
empty-line                  ``<p class="empty-line">``
image (блок / в тексте)     ``<div class="image"><img/></div>`` / ``<img class="inline"/>``
table (tr/th/td)            ``<table>`` с colspan, rowspan и выравниванием классом
strong/emphasis/…           ``strong``, ``em``, ``s``, ``sub``, ``sup``, ``code``
a (внутренняя / внешняя)    ссылка с пересчётом пути между файлами / как есть
a type="note"               ``<a epub:type="noteref">`` на ``<aside epub:type="footnote">``
body name="notes"           отдельный файл «Примечания» из ``<aside>``
==========================  =====================================================

Модуль чистый (lxml + Pillow), работает с корнем FB2 или с текстом/байтами файла.
"""

from __future__ import annotations

import base64
import hashlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from lxml import etree

from .images import normalize_image
from .package import (
    Author,
    Chapter,
    EbookPackage,
    Resource,
    TocEntry,
    relative_href,
)

# Глава длиннее этого числа символов, у которой есть вложенные разделы, режется на файлы по разделам.
SPLIT_CHARS = 120_000

_CTRL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_WS_RE = re.compile(r"[ \t\r\n]+")
_ID_BAD_RE = re.compile(r"[^A-Za-z0-9_.\-]")
_DATE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_EXT_LINK_RE = re.compile(r"^(https?|mailto|ftp):", re.IGNORECASE)
_XML_DECL_RE = re.compile(r"^﻿?\s*<\?xml[^>]*\?>", re.IGNORECASE)

_INLINE_TAGS = {
    "strong": "strong",
    "emphasis": "em",
    "strikethrough": "s",
    "sub": "sub",
    "sup": "sup",
    "code": "code",
}

_LABELS = {
    "ru": {"annotation": "Аннотация", "notes": "Примечания", "comments": "Комментарии", "cover": "Обложка"},
    "en": {"annotation": "Annotation", "notes": "Notes", "comments": "Comments", "cover": "Cover"},
}

DEFAULT_CSS = """\
body { margin: 0; padding: 0; line-height: 1.35; }
p { margin: 0; text-indent: 1.5em; text-align: justify; }
h1, h2, h3, h4, h5, h6 { text-align: center; text-indent: 0; font-weight: bold; margin: 1.4em 0 0.8em 0; page-break-after: avoid; }
h1 { font-size: 1.6em; }
h2 { font-size: 1.4em; }
h3 { font-size: 1.2em; }
h4, h5, h6 { font-size: 1.05em; }
h1 + p, h2 + p, h3 + p, h4 + p, h5 + p, h6 + p, .subtitle + p, .empty-line + p, .image + p { text-indent: 0; }
.empty-line { height: 1em; margin: 0; text-indent: 0; }
.subtitle { text-align: center; text-indent: 0; font-weight: bold; margin: 1.2em 0 0.6em 0; }
.text-author { text-align: right; text-indent: 0; font-style: italic; margin-top: 0.4em; }
.epigraph { margin: 1em 0 1em 20%; font-style: italic; }
.epigraph p { text-indent: 0; text-align: left; }
.cite { margin: 1em 2em; }
.cite p { text-indent: 0; }
.poem { margin: 1em 0 1em 8%; }
.poem-title { text-align: left; text-indent: 0; font-weight: bold; margin-bottom: 0.6em; }
.stanza { margin: 0 0 1em 0; }
.v { text-indent: 0; text-align: left; margin: 0; }
.date { text-align: right; text-indent: 0; font-style: italic; }
.image { text-align: center; text-indent: 0; margin: 1em 0; }
img { max-width: 100%; height: auto; }
img.inline { vertical-align: middle; }
table.fb2table { border-collapse: collapse; margin: 1em auto; }
table.fb2table td, table.fb2table th { border: 1px solid #888888; padding: 0.2em 0.5em; text-indent: 0; }
th { font-weight: bold; text-align: center; }
.al-left { text-align: left; }
.al-right { text-align: right; }
.al-center { text-align: center; }
.al-justify { text-align: justify; }
a.noteref { font-size: 0.75em; vertical-align: super; text-decoration: none; }
aside.note { margin: 0.8em 0; }
aside.note p { text-indent: 0; }
.note-title { font-weight: bold; }
.cover { text-align: center; text-indent: 0; margin: 0; padding: 0; }
.cover img { max-width: 100%; max-height: 100%; }
"""


# ---------------------------------------------------------------------------
# Вспомогательные функции разбора
# ---------------------------------------------------------------------------


def _ln(el) -> str:
    """Локальное имя элемента; для комментариев и инструкций — пустая строка."""
    tag = getattr(el, "tag", None)
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _href(el) -> str:
    for key, val in el.attrib.items():
        if key == "href" or key.endswith("}href"):
            return str(val).strip()
    return ""


def _child(parent, name: str):
    for ch in parent:
        if _ln(ch) == name:
            return ch
    return None


def _children(parent, name: str) -> list:
    return [ch for ch in parent if _ln(ch) == name]


def _text(el) -> str:
    if el is None:
        return ""
    return _WS_RE.sub(" ", _CTRL_RE.sub("", "".join(el.itertext()))).strip()


def _t(s: str) -> str:
    """ткранированный текст с нормализацией пробелов (на границах узлов пробел сохраняется)."""
    return escape(_WS_RE.sub(" ", _CTRL_RE.sub("", s or "")))


def _text_len(el) -> int:
    return sum(len(s) for s in el.itertext())


def _parse_source(source) -> etree._Element:
    if isinstance(source, etree._Element):
        return source
    if isinstance(source, etree._ElementTree):
        return source.getroot()
    if isinstance(source, Path):
        raw = source.read_bytes()
    elif isinstance(source, str):
        raw = _XML_DECL_RE.sub("", source, count=1).encode("utf-8")
    else:
        raw = bytes(source)
    parser = etree.XMLParser(recover=True, resolve_entities=False, huge_tree=True)
    root = etree.fromstring(raw, parser)
    if root is None or _ln(root) != "FictionBook":
        raise ValueError("аайл не является книгой FB2 (корневой элемент не FictionBook)")
    return root


def _dedupe_ids(root: etree._Element) -> etree._Element:
    """В реальных FB2 встречаются повторяющиеся id. Ссылки ведут на первый, остальным даём новые.

    Исходное дерево не меняется: при повторах работаем с копией.
    """
    seen: set[str] = set()
    dups: list[etree._Element] = []
    for el in root.iter():
        oid = el.get("id") if isinstance(el.tag, str) else None
        if not oid:
            continue
        if oid in seen:
            dups.append(el)
        seen.add(oid)
    if not dups:
        return root
    import copy

    clone = copy.deepcopy(root)
    seen.clear()
    n = 0
    taken = {el.get("id") for el in clone.iter() if isinstance(el.tag, str) and el.get("id")}
    for el in clone.iter():
        oid = el.get("id") if isinstance(el.tag, str) else None
        if not oid:
            continue
        if oid in seen:
            while True:
                n += 1
                cand = f"{oid}__dup{n}"
                if cand not in taken:
                    break
            taken.add(cand)
            el.set("id", cand)
        else:
            seen.add(oid)
    return clone


# ---------------------------------------------------------------------------
# Контекст конвертации
# ---------------------------------------------------------------------------


@dataclass
class _Unit:
    name: str
    kind: str
    title: str
    items: list = field(default_factory=list)


class _Ctx:
    def __init__(self, lang: str):
        self.lang = lang
        self.warnings: list[str] = []
        self.binaries: dict[str, bytes] = {}
        self.images: dict[str, Resource | None] = {}
        self.resources: list[Resource] = []
        self.id_map: dict[str, str] = {}
        self.used_ids: set[str] = set()
        self.id_file: dict[str, str] = {}
        self.note_ids: set[str] = set()
        self.sec_ids: dict[etree._Element, str] = {}
        self.cur_file = ""
        self._img_n = 0
        self._gen_n = 0
        self._missing_links = 0

    # -- идентификаторы --------------------------------------------------
    def safe_id(self, orig: str) -> str:
        if orig in self.id_map:
            return self.id_map[orig]
        s = _ID_BAD_RE.sub("_", orig) or "id"
        if not re.match(r"[A-Za-z_]", s):
            s = "id_" + s
        base, n = s, 2
        while s in self.used_ids:
            s = f"{base}_{n}"
            n += 1
        self.used_ids.add(s)
        self.id_map[orig] = s
        return s

    def sec_anchor(self, sec) -> str:
        orig = sec.get("id")
        if orig:
            return self.safe_id(orig)
        if sec not in self.sec_ids:
            while True:
                self._gen_n += 1
                cand = f"sec{self._gen_n}"
                if cand not in self.used_ids:
                    break
            self.used_ids.add(cand)
            self.sec_ids[sec] = cand
        return self.sec_ids[sec]

    def id_attr(self, el) -> str:
        orig = el.get("id")
        return f' id="{self.safe_id(orig)}"' if orig else ""

    # -- картинки --------------------------------------------------------
    def image_resource(self, href: str, *, cover: bool = False) -> Resource | None:
        bid = href[1:] if href.startswith("#") else href
        if bid in self.images:
            return self.images[bid]
        res: Resource | None = None
        raw = self.binaries.get(bid)
        if raw is None:
            self.warnings.append(f"Картинка «{bid}» не найдена среди binary — пропущена")
        else:
            norm = normalize_image(raw)
            if norm is None:
                self.warnings.append(f"Картинку «{bid}» не удалось прочитать — пропущена")
            else:
                data, media, ext = norm
                if cover:
                    name = f"images/cover.{ext}"
                    rid = "cover-image"
                else:
                    self._img_n += 1
                    name = f"images/img{self._img_n:03d}.{ext}"
                    rid = f"img{self._img_n:03d}"
                res = Resource(rid, name, data, media, is_cover=cover)
                self.resources.append(res)
        self.images[bid] = res
        return res

    # -- ссылки ----------------------------------------------------------
    def rel(self, target_file: str) -> str:
        if target_file == self.cur_file:
            return ""
        return relative_href(self.cur_file, target_file)


# ---------------------------------------------------------------------------
# Инлайн
# ---------------------------------------------------------------------------


def _inline(el, ctx: _Ctx) -> str:
    parts: list[str] = []
    if el.text:
        parts.append(_t(el.text))
    for ch in el:
        parts.append(_inline_child(ch, ctx))
        if ch.tail:
            parts.append(_t(ch.tail))
    return "".join(parts)


def _inline_child(ch, ctx: _Ctx) -> str:
    tag = _ln(ch)
    if not tag:
        return ""
    if tag in _INLINE_TAGS:
        html_tag = _INLINE_TAGS[tag]
        return f"<{html_tag}{ctx.id_attr(ch)}>{_inline(ch, ctx)}</{html_tag}>"
    if tag == "style":
        name = _ID_BAD_RE.sub("-", str(ch.get("name") or "")).strip("-")
        inner = _inline(ch, ctx)
        return f'<span class="st-{name}">{inner}</span>' if name else inner
    if tag == "a":
        return _link(ch, ctx)
    if tag == "image":
        return _image_html(ch, ctx, inline=True)
    return _inline(ch, ctx)


def _link(el, ctx: _Ctx) -> str:
    href = _href(el)
    inner = _inline(el, ctx)
    if not href:
        return inner
    if href.startswith("#"):
        oid = href[1:]
        target = ctx.id_file.get(oid)
        if target is None:
            ctx._missing_links += 1
            return inner
        url = f"{ctx.rel(target)}#{ctx.safe_id(oid)}"
        if el.get("type") == "note" or oid in ctx.note_ids:
            return f'<a class="noteref" epub:type="noteref" href={quoteattr(url)}>{inner}</a>'
        return f"<a href={quoteattr(url)}>{inner}</a>"
    if _EXT_LINK_RE.match(href):
        return f"<a href={quoteattr(href)}>{inner}</a>"
    return inner


def _image_html(el, ctx: _Ctx, *, inline: bool) -> str:
    res = ctx.image_resource(_href(el))
    if res is None:
        oid = el.get("id")
        return f"<span{ctx.id_attr(el)}></span>" if oid else ""
    alt = str(el.get("alt") or el.get("title") or "")
    src = relative_href(ctx.cur_file, res.href)
    attrs = f"src={quoteattr(src)} alt={quoteattr(_CTRL_RE.sub('', alt))}"
    if inline:
        return f'<img class="inline" {attrs}{ctx.id_attr(el)}/>'
    return f'<div class="image"{ctx.id_attr(el)}><img {attrs}/></div>'


# ---------------------------------------------------------------------------
# Блоки
# ---------------------------------------------------------------------------


def _heading(title_el, ctx: _Ctx, depth: int) -> str:
    lines: list[str] = []
    has_p = False
    for ch in title_el:
        tag = _ln(ch)
        if tag == "p":
            has_p = True
            html = _inline(ch, ctx).strip()
            if html:
                lines.append(html)
    if not has_p:
        html = _inline(title_el, ctx).strip()
        if html:
            lines.append(html)
    if not lines:
        return ""
    level = min(max(depth, 1), 6)
    return f'<h{level} class="title">{"<br/>".join(lines)}</h{level}>'


def _p(el, ctx: _Ctx, cls: str = "") -> str:
    inner = _inline(el, ctx).strip()
    if not inner:
        return f"<div{ctx.id_attr(el)}></div>" if el.get("id") else ""
    c = f' class="{cls}"' if cls else ""
    return f"<p{c}{ctx.id_attr(el)}>{inner}</p>"


def _blocks(el, ctx: _Ctx, depth: int, skip: tuple[str, ...] = ()) -> str:
    out: list[str] = []
    for ch in el:
        tag = _ln(ch)
        if not tag or tag in skip:
            continue
        html = _block(ch, ctx, depth)
        if html:
            out.append(html)
    return "\n".join(out)


def _block(el, ctx: _Ctx, depth: int) -> str:
    tag = _ln(el)
    if tag == "p":
        return _p(el, ctx)
    if tag == "subtitle":
        return _p(el, ctx, "subtitle")
    if tag == "text-author":
        return _p(el, ctx, "text-author")
    if tag == "empty-line":
        return '<p class="empty-line">&#160;</p>'
    if tag == "image":
        return _image_html(el, ctx, inline=False)
    if tag == "title":
        return _heading(el, ctx, depth)
    if tag == "epigraph":
        return f'<blockquote class="epigraph"{ctx.id_attr(el)}>\n{_blocks(el, ctx, depth)}\n</blockquote>'
    if tag == "cite":
        return f'<blockquote class="cite"{ctx.id_attr(el)}>\n{_blocks(el, ctx, depth)}\n</blockquote>'
    if tag == "poem":
        return _poem(el, ctx, depth)
    if tag == "table":
        return _table(el, ctx)
    if tag == "section":
        return _section_html(el, ctx, depth)
    if tag == "date":
        return _p(el, ctx, "date")
    # Неизвестный блок: берём текст, чтобы ничего не потерять
    inner = _inline(el, ctx).strip()
    return f"<p>{inner}</p>" if inner else ""


def _poem(el, ctx: _Ctx, depth: int) -> str:
    out = [f'<div class="poem"{ctx.id_attr(el)}>']
    for ch in el:
        tag = _ln(ch)
        if tag == "title":
            inner = " ".join(
                h for h in (_inline(p, ctx).strip() for p in ch if _ln(p) == "p") if h
            )
            if inner:
                out.append(f'<p class="poem-title">{inner}</p>')
        elif tag == "stanza":
            out.append(f'<div class="stanza"{ctx.id_attr(ch)}>')
            for v in ch:
                vt = _ln(v)
                if vt == "v":
                    out.append(_p(v, ctx, "v") or '<p class="v">&#160;</p>')
                elif vt == "title":
                    inner = " ".join(
                        h for h in (_inline(p, ctx).strip() for p in v if _ln(p) == "p") if h
                    )
                    if inner:
                        out.append(f'<p class="subtitle">{inner}</p>')
                elif vt == "subtitle":
                    out.append(_p(v, ctx, "subtitle"))
            out.append("</div>")
        elif tag in ("epigraph", "text-author", "date"):
            out.append(_block(ch, ctx, depth))
    out.append("</div>")
    return "\n".join(x for x in out if x)


def _table(el, ctx: _Ctx) -> str:
    out = [f'<table class="fb2table"{ctx.id_attr(el)}>']
    for tr in el:
        if _ln(tr) != "tr":
            continue
        cells: list[str] = []
        for cell in tr:
            ctag = _ln(cell)
            if ctag not in ("td", "th"):
                continue
            attrs = ""
            for key in ("colspan", "rowspan"):
                val = str(cell.get(key) or "").strip()
                if val.isdigit() and int(val) > 1:
                    attrs += f' {key}="{int(val)}"'
            align = str(cell.get("align") or "").strip().lower()
            if align in ("left", "right", "center", "justify"):
                attrs += f' class="al-{align}"'
            cells.append(f"<{ctag}{attrs}>{_inline(cell, ctx).strip()}</{ctag}>")
        out.append("<tr>" + "".join(cells) + "</tr>")
    out.append("</table>")
    return "\n".join(out)


def _section_html(sec, ctx: _Ctx, depth: int) -> str:
    has_title = _child(sec, "title") is not None
    sid = f' id="{ctx.sec_anchor(sec)}"' if (sec.get("id") or has_title) else ""
    out = [f"<section{sid}>"]
    for ch in sec:
        tag = _ln(ch)
        if not tag:
            continue
        if tag == "title":
            h = _heading(ch, ctx, depth)
            if h:
                out.append(h)
        elif tag == "section":
            out.append(_section_html(ch, ctx, depth + 1))
        else:
            h = _block(ch, ctx, depth)
            if h:
                out.append(h)
    out.append("</section>")
    return "\n".join(out)


def _section_intro_html(sec, pre: list, ctx: _Ctx, depth: int) -> str:
    has_title = _child(sec, "title") is not None
    sid = f' id="{ctx.sec_anchor(sec)}"' if (sec.get("id") or has_title) else ""
    out = [f"<section{sid}>"]
    title = _child(sec, "title")
    if title is not None:
        h = _heading(title, ctx, depth)
        if h:
            out.append(h)
    for node in pre:
        h = _block(node, ctx, depth)
        if h:
            out.append(h)
    out.append("</section>")
    return "\n".join(out)


def _notes_html(body, ctx: _Ctx, heading: str) -> str:
    out = ['<section class="notes">']
    title = _child(body, "title")
    h = _heading(title, ctx, 1) if title is not None else ""
    out.append(h or f'<h1 class="title">{escape(heading)}</h1>')

    def emit(sec) -> None:
        # У группы свой якорь, а у каждой адресуемой сноски — собственный aside.
        # Анонимная вложенная секция с текстом остаётся частью родительской сноски.
        group = any(_ln(child) == "section" and child.get("id") for child in sec.iterdescendants())
        if not group and not sec.get("id") and _children(sec, "section"):
            group = all(_ln(c) in ("", "title", "section") for c in sec)
        anchor = ctx.id_attr(sec)
        out.append(f'<section{anchor}>' if group else f'<aside class="note" epub:type="footnote"{anchor}>')
        t = _child(sec, "title")
        if t is not None:
            label = _text(t)
            if label:
                out.append(f'<p class="note-title">{_t(label)}</p>')
        for c in sec:
            tag = _ln(c)
            if not tag or tag == "title":
                continue
            if tag == "section" and group:
                emit(c)
                continue
            html = _section_html(c, ctx, 2) if tag == "section" else _block(c, ctx, 2)
            if html:
                out.append(html)
        out.append("</section>" if group else "</aside>")

    for ch in body:
        tag = _ln(ch)
        if tag == "section":
            emit(ch)
        elif tag and tag != "title":
            html = _block(ch, ctx, 2)
            if html:
                out.append(html)
    out.append("</section>")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Планирование файлов и оглавления
# ---------------------------------------------------------------------------


def _title_text(sec) -> str:
    t = _child(sec, "title")
    if t is None:
        return ""
    paras = [_text(p) for p in t if _ln(p) == "p"]
    text = " ".join(p for p in paras if p) if paras else _text(t)
    return _WS_RE.sub(" ", text).strip()


class _Planner:
    def __init__(self, ctx: _Ctx):
        self.ctx = ctx
        self.units: list[_Unit] = []
        self._n = 0

    def new_unit(self, title: str, kind: str = "text", name: str = "") -> _Unit:
        if not name:
            self._n += 1
            name = f"text/ch{self._n:03d}.xhtml"
        unit = _Unit(name, kind, title)
        self.units.append(unit)
        return unit

    def collect_toc(self, sec, name: str, is_root: bool, toc_list: list[TocEntry]) -> None:
        title = _title_text(sec)
        target = toc_list
        if title:
            href = name if is_root else f"{name}#{self.ctx.sec_anchor(sec)}"
            entry = TocEntry(title, href)
            toc_list.append(entry)
            target = entry.children
        for c in sec:
            if _ln(c) == "section":
                self.collect_toc(c, name, False, target)

    def plan_section(self, sec, depth: int, toc_list: list[TocEntry]) -> None:
        title = _title_text(sec)
        elems = [c for c in sec if _ln(c)]
        kids = [c for c in elems if _ln(c) == "section"]
        if kids and _text_len(sec) > SPLIT_CHARS:
            unit = self.new_unit(title)
            target = toc_list
            if title:
                entry = TocEntry(title, unit.name)
                toc_list.append(entry)
                target = entry.children
            first = next(i for i, c in enumerate(elems) if _ln(c) == "section")
            pre = [c for c in elems[:first] if _ln(c) != "title"]
            unit.items.append(("intro", sec, depth, pre))
            run: list = []

            def flush_run() -> None:
                if run:
                    u = self.new_unit(title)
                    u.items.append(("blocks", list(run), None, depth))
                    run.clear()

            for c in elems[first:]:
                tag = _ln(c)
                if tag == "section":
                    flush_run()
                    self.plan_section(c, depth + 1, target)
                elif tag != "title":
                    run.append(c)
            flush_run()
        else:
            unit = self.new_unit(title)
            unit.items.append(("full", sec, depth))
            self.collect_toc(sec, unit.name, True, toc_list)

    def plan_body(self, body, toc_list: list[TocEntry]) -> None:
        title_el = _child(body, "title")
        pending: list = []
        first_flush = True

        def flush() -> None:
            nonlocal first_flush
            if pending or (first_flush and title_el is not None):
                u = self.new_unit("")
                u.items.append(("blocks", list(pending), title_el if first_flush else None, 1))
                pending.clear()
            first_flush = False

        for ch in body:
            tag = _ln(ch)
            if not tag or (tag == "title" and ch is title_el):
                continue
            if tag == "section":
                flush()
                self.plan_section(ch, 1, toc_list)
            else:
                pending.append(ch)
        flush()


def _register_ids(unit: _Unit, ctx: _Ctx) -> None:
    def reg(node, *, only_self: bool = False) -> None:
        nodes = [node] if only_self else node.iter()
        for el in nodes:
            oid = el.get("id") if hasattr(el, "get") else None
            if oid:
                ctx.id_file.setdefault(oid, unit.name)

    for item in unit.items:
        kind = item[0]
        if kind == "full":
            reg(item[1])
        elif kind == "intro":
            sec, pre = item[1], item[3]
            reg(sec, only_self=True)
            title = _child(sec, "title")
            if title is not None:
                reg(title)
            for node in pre:
                reg(node)
        elif kind == "blocks":
            nodes, title_el = item[1], item[2]
            if title_el is not None:
                reg(title_el)
            for node in nodes:
                reg(node)
        elif kind in ("notes", "annotation"):
            reg(item[1])


def _render_unit(unit: _Unit, ctx: _Ctx, labels: dict[str, str]) -> str:
    ctx.cur_file = unit.name
    parts: list[str] = []
    for item in unit.items:
        kind = item[0]
        if kind == "full":
            parts.append(_section_html(item[1], ctx, item[2]))
        elif kind == "intro":
            parts.append(_section_intro_html(item[1], item[3], ctx, item[2]))
        elif kind == "blocks":
            nodes, title_el, depth = item[1], item[2], item[3]
            if title_el is not None:
                h = _heading(title_el, ctx, 1)
                if h:
                    parts.append(h)
            for node in nodes:
                h = _block(node, ctx, depth)
                if h:
                    parts.append(h)
        elif kind == "notes":
            parts.append(_notes_html(item[1], ctx, item[2]))
        elif kind == "annotation":
            body = _blocks(item[1], ctx, 2)
            parts.append(
                f'<section class="annotation">\n<h1 class="title">{escape(labels["annotation"])}</h1>\n{body}\n</section>'
            )
    return "\n".join(p for p in parts if p)


# ---------------------------------------------------------------------------
# Метаданные
# ---------------------------------------------------------------------------


def _author(el) -> Author:
    return Author(
        first=_text(_child(el, "first-name")),
        middle=_text(_child(el, "middle-name")),
        last=_text(_child(el, "last-name")),
        nickname=_text(_child(el, "nickname")),
    )


def _decode_binary(el) -> bytes:
    raw = re.sub(r"\s+", "", "".join(el.itertext()))
    if not raw:
        return b""
    raw += "=" * (-len(raw) % 4)
    try:
        return base64.b64decode(raw, validate=False)
    except Exception:
        return b""


def _identifier(root, title: str, authors: list[Author], body_text: str) -> str:
    desc = _child(root, "description")
    di = _child(desc, "document-info") if desc is not None else None
    doc_id = _text(_child(di, "id")) if di is not None else ""
    if doc_id:
        seed = "fb2repair:docid:" + doc_id
    else:
        h = hashlib.sha1()
        h.update(title.encode("utf-8", "ignore"))
        h.update("|".join(a.display for a in authors).encode("utf-8", "ignore"))
        h.update(body_text[:4000].encode("utf-8", "ignore"))
        seed = "fb2repair:content:" + h.hexdigest()
    return "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, seed))


# ---------------------------------------------------------------------------
# Публичный вход
# ---------------------------------------------------------------------------


def fb2_to_package(
    source,
    *,
    fallback_title: str = "",
    modified: str | None = None,
) -> EbookPackage:
    """Строит ``EbookPackage`` из корня FB2, текста, байтов или пути к файлу.

    ``modified`` — значение dcterms:modified (ГГГГ-ММ-ДДTЧЧ:ММ:ССZ); по умолчанию «сейчас».
    Для воспроизводимого результата (тесты) передайте фиксированную строку.
    """
    root = _dedupe_ids(_parse_source(source))
    desc = _child(root, "description")
    ti = _child(desc, "title-info") if desc is not None else None
    if ti is None and desc is not None:
        ti = _child(desc, "src-title-info")

    title = _text(_child(ti, "book-title")) if ti is not None else ""
    title = title or fallback_title.strip() or "Без названия"
    authors = [a for a in (_author(e) for e in (_children(ti, "author") if ti is not None else [])) if a.display]
    translators = [
        a for a in (_author(e) for e in (_children(ti, "translator") if ti is not None else [])) if a.display
    ]
    lang_raw = _text(_child(ti, "lang")) if ti is not None else ""
    lang = re.sub(r"[^A-Za-z\-]", "", lang_raw)[:12] or "ru"
    labels = _LABELS["ru" if lang.lower().startswith("ru") else "en"]

    annotation_el = _child(ti, "annotation") if ti is not None else None
    series = series_no = ""
    seq = _child(ti, "sequence") if ti is not None else None
    if seq is not None:
        series = str(seq.get("name") or "").strip()
        series_no = str(seq.get("number") or "").strip()
    date = ""
    date_el = _child(ti, "date") if ti is not None else None
    if date_el is not None:
        cand = str(date_el.get("value") or _text(date_el)).strip()
        date = cand if _DATE_RE.match(cand) else ""
    pi = _child(desc, "publish-info") if desc is not None else None
    publisher = _text(_child(pi, "publisher")) if pi is not None else ""

    ctx = _Ctx(lang)
    for b in _children(root, "binary"):
        bid = str(b.get("id") or "").strip()
        if bid and bid not in ctx.binaries:
            ctx.binaries[bid] = _decode_binary(b)

    # Обложка (до остальных картинок, чтобы файл назывался cover.*)
    cover: Resource | None = None
    cp = _child(ti, "coverpage") if ti is not None else None
    if cp is not None:
        for img in cp:
            if _ln(img) == "image" and _href(img):
                cover = ctx.image_resource(_href(img), cover=True)
                break

    bodies = _children(root, "body")
    main_bodies = [b for b in bodies if not b.get("name")]
    note_bodies = [b for b in bodies if b.get("name")]
    if not main_bodies and note_bodies:
        main_bodies, note_bodies = note_bodies[:1], note_bodies[1:]
    if not main_bodies:
        raise ValueError("В FB2 нет основного текста (<body>)")

    for nb in note_bodies:
        for sec in nb.iter():
            if _ln(sec) == "section" and sec.get("id"):
                ctx.note_ids.add(sec.get("id"))

    planner = _Planner(ctx)
    toc: list[TocEntry] = []

    if annotation_el is not None and _text(annotation_el):
        planner.new_unit(labels["annotation"], "annotation", "text/annotation.xhtml").items.append(
            ("annotation", annotation_el)
        )
    n_front = len(planner.units)

    for mb in main_bodies:
        planner.plan_body(mb, toc)

    notes_toc: list[TocEntry] = []
    for i, nb in enumerate(note_bodies, 1):
        name = str(nb.get("name") or "").strip().lower()
        heading = labels.get(name) or (name.capitalize() if name else labels["notes"])
        unit_title = _title_text(nb) or heading
        unit = planner.new_unit(unit_title, "notes", f"text/notes{i}.xhtml")
        unit.items.append(("notes", nb, heading))
        notes_toc.append(TocEntry(unit_title, unit.name))

    for unit in planner.units:
        _register_ids(unit, ctx)

    body_text = _text(main_bodies[0])[:4000]

    chapters: list[Chapter] = []
    if cover is not None:
        cover_html = (
            f'<div class="cover"><img src={quoteattr(relative_href("text/cover.xhtml", cover.href))} '
            f'alt={quoteattr(labels["cover"])}/></div>'
        )
        chapters.append(Chapter("cover", "text/cover.xhtml", labels["cover"], cover_html, "cover"))

    for idx, unit in enumerate(planner.units):
        html = _render_unit(unit, ctx, labels)
        cid = unit.name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        chapters.append(Chapter(cid, unit.name, unit.title or title, html, unit.kind))

    # Оглавление: аннотация → основной текст → примечания
    full_toc: list[TocEntry] = []
    if n_front:
        full_toc.append(TocEntry(labels["annotation"], "text/annotation.xhtml"))
    full_toc.extend(toc)
    full_toc.extend(notes_toc)
    if not full_toc:
        first_text = next((c for c in chapters if c.kind == "text"), chapters[0] if chapters else None)
        if first_text is not None:
            full_toc.append(TocEntry(title, first_text.href))

    if modified is None:
        modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if ctx._missing_links:
        ctx.warnings.append(f"Ссылок на несуществующие места в тексте: {ctx._missing_links} — оставлен только текст")

    return EbookPackage(
        title=title,
        authors=authors,
        translators=translators,
        lang=lang,
        annotation=(
            "\n".join(t for t in (_text(c) for c in annotation_el if _ln(c)) if t)
            if annotation_el is not None else ""
        ),
        series=series,
        series_no=series_no,
        publisher=publisher,
        date=date,
        identifier=_identifier(root, title, authors, body_text),
        modified=modified,
        cover=cover,
        chapters=chapters,
        resources=list(ctx.resources),
        css=DEFAULT_CSS,
        toc=full_toc,
        warnings=list(ctx.warnings),
    )
